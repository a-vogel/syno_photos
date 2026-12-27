"""Read DSM scheduler state."""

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
