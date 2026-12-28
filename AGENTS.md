# Ncodex contributor guide

Start with the project map and current source revision; check working-tree status
without changing it. Inspect only the relevant modules and tests. The tracked
source and installed source must be compared; a version string alone is not
sufficient to prove that they match.

- app/: Python bridge, transport, desktop control, tools and coordination.
- desktop/, overlay/: native Windows components.
- installer/, packaging/, scripts/: packaging and release.
- docs/: architecture, testing and release notes.
- tests/: regression, integration, end-to-end and benchmark fixtures.

## Rules for changes
Keep unrelated changes and owner data intact. Fix confirmed defects with
reproducible tests. Preserve tool contracts and schema compatibility unless a
migration is explicitly requested. Use isolated fixtures; never run GUI,
installation, update or destructive tests on an active user desktop.

## Safety and recovery
Genuine owner input takes priority. Preserve two physical Escape presses
within 500 ms, Pause/Break, STOP_WIN, and supported explicit stop paths.
Canceled work must never replay after reconnect or owner resume.
Do not weaken path restrictions, authentication, or clipboard ownership.
Treat unconfirmed input or network failure as unknown, not successful.
Use a verified rollback manifest before deployment; verify the exact new
instance without terminating unrelated processes.

## Completion
Record source hashes, changed files, isolated vs real-runtime tests,
limitations and remaining blockers. Do not claim a finding is fixed until
the corresponding candidate is tested. Do not publish or restart without
the applicable owner authorization.
