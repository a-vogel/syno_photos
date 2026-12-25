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

## Logs and log rotation

For regular runs, the script writes its application log to `log_file` (template value `/volume1/custom/log/synology-photos.log`). Dry runs write to the console and do not open the log file. Leftover journal temporary files are reported with a `WARN` marker; the files are left untouched for manual review.

Console output is split by severity. Informational messages, including `UPLOAD COPY` and the final exit code, go to standard output. Warnings and errors go to standard error. The log file includes both streams of application log messages. The severity column is left-aligned:

```text
2025-01-01 03:00:00,000 INFO  syno_photos.py
2025-01-01 03:00:01,000 WARN  No album configurations found.
2025-01-01 03:00:02,000 ERROR ABORTED: Album configuration not found: Summerof69
```

**Log rotation is not handled by `syno_photos.py`.** Rotation and retention are managed independently by the configured system task or a separate log-rotation script.

See [exit codes](Exit-codes.md) for warning and failure categories.

[Wiki home](Home.md)
