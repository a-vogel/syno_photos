"""Read DSM scheduler state and verify explicitly requested changes."""

import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass

from .common import SynoPhotosError
from .exit_codes import ExitCode

SCHEDULER = "/usr/syno/bin/synoschedtask"
WEBAPI = "/usr/syno/bin/synowebapi"
TIMEOUT = 5


class SchedulerError(SynoPhotosError):
    """Report only controlled diagnostics, never DSM task contents."""

    def __init__(self, message):
        super().__init__(message, ExitCode.ERROR_SCHEDULER)


@dataclass(frozen=True)
class Task:
    """Identity and state observed under the application lock."""

    name: str
    task_id: int
    enabled: bool


def _run(args, deadline=None):
    timeout = TIMEOUT if deadline is None else deadline - time.monotonic()
    if timeout <= 0:
        raise SchedulerError("Scheduler verification timed out.")
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            check=False,
            timeout=timeout,
            env=dict(os.environ, LC_ALL="C"),
            encoding="utf-8",
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        raise SchedulerError("Cannot read DSM scheduler response.") from exc
    # synowebapi prints diagnostics even on successful requests.
    if result.returncode or (args[0] == SCHEDULER and result.stderr.strip()):
        raise SchedulerError("DSM scheduler command failed.")
    return result.stdout


def _blocks(text):
    """Only parse the DSM header. Script bodies may contain field-like lines."""
    for block in re.split(r"\n[ \t]*\n(?=[ \t]*User:)", text.strip()):
        if not block.strip():
            continue
        fields = {}
        for line in block.splitlines():
            if re.match(r"^\s*(Command|CmdArgv):", line):
                break
            match = re.fullmatch(r"\s*(User|ID|Name|State|Owner):\s*\[(.*)\]\s*", line)
            if match:
                key, value = match.groups()
                if key in fields:
                    raise SchedulerError("Duplicate scheduler field.")
                fields[key] = value
        if fields:
            yield fields


def _read(name, deadline=None, task_id=None):
    args = [SCHEDULER, "--get"]
    if task_id is not None:
        args.append(f"id={task_id}")
    blocks = _blocks(_run(args, deadline))
    matches = [item for item in blocks if item.get("Name") == name]
    if len(matches) != 1:
        raise SchedulerError(f"Expected one scheduled task named '{name}'.")
    item = matches[0]
    if (
        item.get("User") != "root"
        or item.get("Owner") != "root"
        or not re.fullmatch(r"[1-9][0-9]{0,18}", item.get("ID", ""))
        or item.get("State") not in ("enabled", "disabled")
    ):
        raise SchedulerError("Invalid task identity, owner, user or state.")
    return Task(name, int(item["ID"]), item["State"] == "enabled")


def _webapi(method, version, *args, deadline=None):
    output = _run(
        [
            WEBAPI,
            "--exec-fastwebapi",
            "api=SYNO.Core.TaskScheduler",
            f"method={method}",
            f"version={version}",
            *args,
        ],
        deadline,
    )
    try:
        response = json.loads(output)
    except ValueError as exc:
        raise SchedulerError("Invalid scheduler JSON response.") from exc
    if not isinstance(response, dict) or response.get("success") is not True:
        raise SchedulerError("DSM scheduler API request failed.")
    return response.get("data")


def _api_state(task, deadline=None):
    data = _webapi("list", 3, "offset=0", "limit=1000", deadline=deadline)
    items = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(t, dict) for t in items):
        raise SchedulerError("Invalid scheduler list.")
    if data.get("total", len(items)) != len(items):
        raise SchedulerError("Incomplete scheduler API list.")
    matches = [
        t for t in items if t.get("name") == task.name or t.get("id") == task.task_id
    ]
    if len(matches) != 1:
        raise SchedulerError("Missing or ambiguous scheduler API entry.")
    entry = matches[0]
    if (
        not isinstance(entry.get("id"), int)
        or isinstance(entry["id"], bool)
        or entry["id"] != task.task_id
        or entry.get("name") != task.name
    ):
        raise SchedulerError("Unexpected scheduler API identity.")
    if (
        entry.get("owner") != "root"
        or entry.get("real_owner") != "root"
        or entry.get("type") != "script"
        or not isinstance(entry.get("enable"), bool)
    ):
        raise SchedulerError("Unexpected scheduler API identity or state.")
    return entry["enable"]


def get_task(name):
    """Require an idle task. An empty running list alone never proves identity."""
    task = _read(name)
    running = _run([SCHEDULER, "--get", "running=true"])
    blocks = list(_blocks(running))
    if running.strip() and not blocks:
        raise SchedulerError("Invalid scheduler running list.")
    for item in blocks:
        if not item.get("ID") or not item.get("Name"):
            raise SchedulerError("Incomplete running task information.")
        if item["ID"] == str(task.task_id) or item["Name"] == name:
            raise SchedulerError("Scheduled task is running. Retry after it finishes.")
    return task


def _verify(task, enabled):
    deadline = time.monotonic() + TIMEOUT
    while True:
        current = _read(task.name, deadline, task.task_id)
        if current.task_id != task.task_id:
            raise SchedulerError("Task identity changed during verification.")
        state = _api_state(current, deadline)
        if current.enabled == state == enabled:
            return current
        if time.monotonic() >= deadline:
            raise SchedulerError("Scheduler state change not confirmed.")
        time.sleep(0.2)


def change(task, enabled):
    """Write once. Even after an API error, check the actual state without retrying."""
    if (
        task.enabled == enabled
        or get_task(task.name) != task
        or _api_state(task) != task.enabled
    ):
        raise SchedulerError("Scheduler state changed. Check DSM before continuing.")
    payload = [{"id": task.task_id, "real_owner": "root", "enable": enabled}]
    try:
        _webapi("set_enable", 2, "runner=SYSTEM_ADMIN", "status=" + json.dumps(payload))
    except SchedulerError as exc:
        try:
            _verify(task, enabled)
        except SchedulerError as error:
            raise SchedulerError(
                "Scheduler update uncertain. Check the task in DSM."
            ) from error
        raise SchedulerError(
            f"API error despite observed enable={enabled}. Check the task in DSM."
        ) from exc
    current = _verify(task, enabled)
    logging.info(
        "Scheduled task '%s' %s.", task.name, "enabled" if enabled else "disabled"
    )
    return current
