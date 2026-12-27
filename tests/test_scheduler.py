"""Simulate DSM command responses without accessing the system scheduler."""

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


def response(stdout="", stderr="", code=0):
    """Build a CLI response."""
    return subprocess.CompletedProcess([], code, stdout, stderr)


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
