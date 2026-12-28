"""Simulate DSM command responses without accessing the system scheduler."""

import json
import subprocess
import unittest
from dataclasses import replace
from unittest.mock import patch

from _syno_photos import scheduler as dsm
from _syno_photos.exit_codes import ExitCode

ACTIVE = dsm.Task("Example", 42, True)
PAUSED = replace(ACTIVE, enabled=False)
HEADER = """   User: [root]
    ID: [42]
 Name: [Example]
 State: [enabled]
 Owner: [root]
 Command: [secret
 State: [disabled]]
 Status: [Success]"""
DISABLED = HEADER.replace("[enabled]", "[disabled]")
ENTRY = {
    "id": 42,
    "name": "Example",
    "owner": "root",
    "real_owner": "root",
    "type": "script",
    "enable": True,
}


def response(stdout="", stderr="", code=0):
    """Build a CLI response."""
    return subprocess.CompletedProcess([], code, stdout, stderr)


def api(**fields):
    """DSM may report successful requests on stdout with diagnostics on stderr."""
    return response(json.dumps({"success": True, **fields}), "Exec WebAPI")


def listing(**changes):
    """Return one task, with selected API fields overridden."""
    return api(data={"tasks": [dict(ENTRY, **changes)], "total": 1})


class SchedulerTests(unittest.TestCase):
    """Exercise all DSM calls via a mocked subprocess boundary."""

    def setUp(self):
        mocked = patch.object(dsm.subprocess, "run")
        self.run_dsm = mocked.start()
        self.addCleanup(mocked.stop)

    def test_idle_task(self):
        """Ignore unrelated records, command contents and the last run status."""
        other = HEADER.replace("Example", "Other").replace("42", "47")
        self.run_dsm.side_effect = [
            response(other + "\n\n" + DISABLED),
            response(other),
        ]
        self.assertEqual(dsm.get_task(ACTIVE.name), PAUSED)
        self.assertEqual(self.run_dsm.call_args.kwargs["env"]["LC_ALL"], "C")
        self.assertIn("running=true", self.run_dsm.call_args.args[0])

    def test_invalid_tasks(self):
        """Reject ambiguous, missing and malformed data without leaking commands."""
        for text in (
            "",
            HEADER + "\n\n" + HEADER,
            HEADER.replace("42", "?"),
            HEADER.replace("User: [root]", "User: [other]"),
            HEADER.replace("Owner: [root]", "Owner: [other]"),
            HEADER.replace("enabled", "unknown"),
            HEADER.replace(" State:", " Missing:"),
            HEADER.replace(" ID:", " ID: [42]\n ID:"),
        ):
            with self.subTest(text=text), self.assertRaises(
                dsm.SchedulerError
            ) as error:
                self.run_dsm.return_value = response(text)
                dsm.get_task(ACTIVE.name)
            self.assertEqual(error.exception.code, ExitCode.ERROR_SCHEDULER)
            self.assertNotIn("secret", str(error.exception))

    def test_running(self):
        """An active process blocks even an already disabled task."""
        for text in (DISABLED, "invalid"):
            self.run_dsm.side_effect = [response(DISABLED), response(text)]
            with self.assertRaises(dsm.SchedulerError):
                dsm.get_task(ACTIVE.name)

    def test_command_failure(self):
        """Do not propagate sensitive raw stderr or command output."""
        for result in (
            OSError(),
            subprocess.TimeoutExpired("DSM", 5),
            response(HEADER, "secret"),
            response(HEADER, code=1),
        ):
            self.run_dsm.side_effect = [result]
            with self.assertRaises(dsm.SchedulerError) as error:
                dsm.get_task(ACTIVE.name)
            self.assertNotIn("secret", str(error.exception))

    def test_api_mismatch(self):
        """Reject identity drift, ambiguous lists and coercible non-booleans."""
        for invalid in (
            response("invalid"),
            api(success=1),
            listing(id="42"),
            listing(real_owner="admin"),
            listing(enable=1),
            listing(enable=False),
            listing(name="New"),
            api(data={"tasks": [ENTRY, ENTRY]}),
            api(data={"total": 2, "tasks": [ENTRY]}),
        ):
            self.run_dsm.side_effect = [response(HEADER), response(), invalid]
            with self.assertRaises(dsm.SchedulerError):
                dsm.change(ACTIVE, False)
            self.assertIn("method=list", self.run_dsm.call_args.args[0])

    def test_round_trip(self):
        """Write one numeric ID and verify both directions over two read paths."""
        for before, after in ((ACTIVE, PAUSED), (PAUSED, ACTIVE)):
            self.run_dsm.reset_mock()
            self.run_dsm.side_effect = [
                response(HEADER if before.enabled else DISABLED),
                response(),
                listing(enable=before.enabled),
                api(httpd_restart=False),
                response(HEADER if after.enabled else DISABLED),
                listing(enable=after.enabled),
            ]
            self.assertEqual(dsm.change(before, after.enabled), after)
            command = self.run_dsm.call_args_list[3].args[0]
            self.assertIn("method=set_enable", command)
            self.assertIn("version=2", command)
            self.assertEqual(
                json.loads(command[-1].split("=", 1)[1]),
                [{"id": 42, "real_owner": "root", "enable": after.enabled}],
            )
            self.assertIn("id=42", self.run_dsm.call_args_list[4].args[0])

    def test_delayed(self):
        """A delayed transition repeats only the read calls."""
        self.run_dsm.side_effect = [
            response(HEADER),
            response(),
            listing(),
            api(),
            response(HEADER),
            listing(enable=False),
            response(DISABLED),
            listing(enable=False),
        ]
        with patch.object(dsm.time, "sleep") as sleep:
            self.assertEqual(dsm.change(ACTIVE, False), PAUSED)
        sleep.assert_called_once()
        self.assertEqual(
            sum("method=set_enable" in c.args[0] for c in self.run_dsm.call_args_list),
            1,
        )

    def test_uncertain_write(self):
        """Check actual state after failures but do not assume ownership or retry."""
        for result in (api(success=False), subprocess.TimeoutExpired("DSM", 5)):
            self.run_dsm.reset_mock()
            self.run_dsm.side_effect = [
                response(HEADER),
                response(),
                listing(),
                result,
                response(DISABLED),
                listing(enable=False),
            ]
            with self.assertRaisesRegex(dsm.SchedulerError, "Check the task"):
                dsm.change(ACTIVE, False)
            self.assertEqual(self.run_dsm.call_count, 6)
