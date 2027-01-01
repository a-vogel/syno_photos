# Exit codes

The setup script and the main commands share these exit codes. Warnings allow processing to continue. A non-zero exit can therefore mean that changes were committed. Check the log before retrying.

## Exit code ranges

| Range | Category |
| ---: | --- |
| 0 | Success |
| 10–19 | Warnings |
| 20–29 | Command-line, permission, configuration, locking and scheduler errors |
| 30–39 | Filesystem, data integrity and synchronization planning errors |
| 40–49 | Journal, transaction, recovery, cleanup and verification cache errors |
| 90–99 | Other application errors and unexpected internal exceptions |

## Individual exit codes

Only the codes listed below are currently assigned.

| Code | Meaning |
| ---: | --- |
| 0 | Completed without warnings or errors |
| 10 | Other warning |
| 11 | No album configurations found |
| 12 | Incomplete temporary copy ignored |
| 13 | Leftover temporary journal file detected |
| 14 | Could not inspect a temporary journal file |
| 15 | Interrupted transaction or quarantine recovery detected, attempted or pending |
| 16 | Deletion planned because a source or upload file disappeared |
| 17 | Conflicting modifications resolved by synchronization rules |
| 18 | Verification cache ignored or could not be saved |
| 20 | Invalid command-line arguments |
| 21 | Root privileges required |
| 22 | Installation settings or album configuration discovery or validation failed |
| 23 | Requested album missing or ambiguous |
| 24 | Could not acquire the process lock. Another run or [external log rotation](Scheduling.md#external-log-rotation) may hold it. |
| 25 | Configured scheduler task unavailable, running, still enabled or state change unverified. Check the task in DSM. |
| 30 | Other filesystem or I/O failure |
| 31 | Directory or path validation failed |
| 32 | Manifest validation, loading or saving failed |
| 33 | Inventory failed or required inventory data missing |
| 34 | Unresolved conflict during planning |
| 35 | File integrity or operation validation failed |
| 36 | Copy failed |
| 37 | Deletion failed |
| 40 | Invalid journal, journal I/O failure or pending transaction blocking a command. For a pending rename, follow [rename recovery](Recovery.md#interrupted-rename) |
| 41 | Transaction failed |
| 42 | Quarantine validation failed |
| 43 | Recovery failed or could not proceed |
| 44 | Rollback incomplete. Inspect the journal and backups before retrying |
| 45 | Cleanup or resource release failed |
| 46 | Unsafe verification cache storage or required invalidation failed |
| 90 | Other application error |
| 99 | Unexpected internal exception |

All warnings are logged. The highest warning code wins. Errors take precedence over warnings. When configuration validation reports several failures, the first failure determines the code. An incomplete rollback takes precedence over the original failure.

For codes 16 and 17, each warning includes the album name in brackets and the relative file path, even when the scheduler suppresses standard output.

[Wiki home](Home.md)
