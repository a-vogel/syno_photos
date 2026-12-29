# Synology Task Scheduler

In DSM, configure email delivery in **Control Panel → Notification**. In **Control Panel → Task Scheduler**, create or edit a scheduled **User-defined script**.

1. Select `root` under **General** and set the desired schedule.
2. Under **Task Settings**, enable **Send run details by email**, enter the recipient and enable **Send run details only when the script terminates abnormally**.
3. Enter this command in the script field:

```sh
umask 077
exec /bin/python3 /volume1/custom/scripts/sbin/syno_photos.py sync > /dev/null
```

The shell passes the Python exit status to DSM. The redirection discards informational output and leaves standard error available for the notification. Adding `2>&1` after this redirection would also discard warnings and errors.

A clean run exits with 0 and sends no email. A warning or failure should trigger an email with the diagnostic output from that run, including warnings preceding a failure. DSM adds task details and [limits emailed results to 1 MB](https://kb.synology.com/en-uk/DSM/help/DSM/AdminCenter/system_taskscheduler). For the full application log of a regular run, see [Logs and log rotation](#logs-and-log-rotation).

A scheduled run with warning code 13 (a leftover temporary journal file) delivered a DSM email containing the warning and the exit status. DSM may label a nonzero status as interrupted. Check the [exit code](Exit-codes.md) and log before retrying. Warnings can accompany a completed run.

## Optional scheduler management

Pause scheduled synchronization during album setup and renaming. By default you do this yourself. To let the script manage a task, set [`scheduler_task`](Configuration.md#optional-scheduler-settings) to its name.

Only live `create`, `init` and `rename` commands use these settings, including recovery with `init` or `rename --recover`. Dry runs, setup, `check` and `sync` leave the scheduler alone. Use a unique task name and run the task as root with root ownership. An unknown, ambiguous or running task prevents the operation. Exit code 25 indicates a scheduler problem.

- **Create.** If the task is enabled, the first confirmation covers both pausing it and creating the album configuration. Enter cancels both. After the copy preview, Enter **starts initialization**. Type `n` to defer.
- **Standalone initialization.** If the task is enabled, `init` asks separately for permission to pause it. Enter cancels the operation.
- **[Rename or roll back a rename](Renaming-albums.md).** One confirmation covers the operation and any temporary pause. Enter cancels both. After a successful rename or verified rollback, the script restores only a task it paused during that invocation. If reactivation fails, check the folder and task state before retrying. The rename may already have completed.
- **Manual control.** Disable the task yourself before starting if you want it to stay disabled. Only an interactive terminal can authorize a pause. An enabled task blocks non-interactive writes with exit code 25. If the task changes during confirmation, check DSM and restart the appropriate step.
- **After creation.** If you defer initialization or a conflict prevents it, keep the task disabled. Finish with `init` and check all albums before re-enabling it manually. A later invocation cannot restore a previous invocation's pause.
- **After successful initialization.** The script checks the manifests and confirms that no journal remains before restoring a task it paused itself. A failure before the new configuration is published can also restore the original state if there is no pending journal. If reactivation fails, check DSM before retrying. An album may already be fully initialized.

### Limitations

The process lock protects cooperating script instances. DSM's running-task query provides an additional check. Disabling a task is not a way to terminate a running process. Avoid concurrent manual edits and perform maintenance away from scheduled starts. DSM has no verified atomic check-and-set operation here. Missed runs, reactivation near a scheduled start and changes to a running task have not been tested.

The local DSM interface `SYNO.Core.TaskScheduler.set_enable` version 2 was tested on DSM 7.4.1-90080 Update 2 with idle test tasks using both a one-time schedule and an hourly schedule. Both the WebAPI and `synoschedtask` confirmed each change. The schedule, script and notification settings were preserved in both tests. Recheck compatibility after DSM upgrades. If the two interfaces disagree, inspect the task in DSM.

A crash, power loss or restart may leave the task disabled. No scheduler state is persisted by the script. After an interruption check DSM, follow [transaction recovery](Recovery.md) and verify all albums before resuming the schedule.

## Logs and log rotation

For regular runs, the script writes its application log to `log_file` (template value `/volume1/custom/log/synology-photos.log`). Dry runs write to the console and do not open the log file. Leftover journal temporary files are reported with a `WARN` marker; the files are left untouched for manual review.

Console output is split by severity. Informational messages, including `UPLOAD COPY` and the final exit code, go to standard output. Warnings and errors go to standard error. The log file includes both streams of application log messages. The severity column is left-aligned:

```text
2025-01-01 03:00:00,000 INFO  syno_photos.py
2025-01-01 03:00:01,000 WARN  No album configurations found.
2025-01-01 03:00:02,000 ERROR ABORTED: Album configuration not found: Summerof69
```

### External log rotation

Use a separate system task to rotate and retain logs. Rename the active file and create a replacement at the configured path with owner `root:root` and mode `0600`. Python's `WatchedFileHandler` checks the device and inode before each write and reopens the file when it detects a replacement. A single run can span two log files. Copying and truncating a file in place does not change its identity.

To avoid rotating during synchronization, have the rotation task acquire a nonblocking exclusive `flock` on the existing `syno_photos.flock` in `run_dir`. Open it without truncating it. Leave the file and its PID intact. If busy, skip this log and continue with other logs. Hold the lock through the rename and creation of the replacement, then release it before compression.

Schedule rotation away from sync start times. A `sync` that starts while maintenance holds the lock exits with [code 24](Exit-codes.md). The lock protects synchronization, but startup, shutdown and interactive prompts can log outside it. A rotation between the handler's check and write can still send a message to the previous file.

See [exit codes](Exit-codes.md) for warning and failure categories.

[Wiki home](Home.md)
