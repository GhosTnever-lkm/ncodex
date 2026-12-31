# Public v2.2.2 tests restored in the local correction candidate

Six previously missing public tests were read from the exact resolved v2.2.2 tag; source blobs and initial logs are retained separately in the audit QA directory. Five copied tests are byte-for-byte public tag fixtures. `test_r2_file_perf.py` is a separately adapted compatibility fixture (original SHA256 464f5976e3b7e777e13354e38aeae33749e896afa30b24455717b1568821cdee; adapted SHA256 4bfd56f67b59eef4ee1fd7b7f8903cbf7e4f0213d5ccc84903b49f2e0c551c41). Its six read AST mocks were missing descriptor fstat support after safe bounded descriptor reads changed. They were replaced by real temporary file descriptors and count actual decoded lines, preserving other assertions and explicit count_total behavior. The unmodified upstream originals on final code pass 53/59 (all except those six fixture API mismatches). With the adapted real equivalent read fixture and five unchanged tests, 59/59 pass; do not call this unmodified upstream pass. Related-test semantic label was restored in actual Smart Context source and passes the exact published retrieval test 7/7. No code was weakened to satisfy fixture assumptions. CI runs these tests from current source, not a downloaded old installer.

## Repository integration (2.3.0 development candidate)

The integration starts from the public v2.2.2 commit
`4f7c7a79662ffbf88d658d58e301a0202ef551c5`. All upstream-only files, release history,
translations and the newer public Web3D view are retained. The audited application
changes are imported; integration-only changes are documentation, test fixtures
and restoring inherited CI checks. No private machine configuration or binaries
are part of this source update.

Additional inherited R2 fixtures were updated only where the new contract makes
the old assumptions invalid:

- Transport AST fixture imports the hashing dependency and verifies six distinct
  session identities. Concurrent-call, revision and 1,000-sequence assertions remain.
- Cropped screen observation asserts one scoped capture; an explicit crop must
  not trigger an unrequested full-window OCR capture.
- Relay response-timeout fixture asserts one request and its associated cancel
  control with the same ID (no request replay); the epoch fixture supplies
  monotonic time to exercise the new deadline guard.
- Personal-path test checks generic account/staging patterns rather than a
  real development account name. The path-leak check remains enabled.

These adapted inherited R2 tests pass 70/70 locally; the unchanged public UI
accessibility suite and four Node activity/RAM fixtures also pass. The exact
v2.2.2 tests remain reproducible from the public tag; the coverage changes are
visible in the Git diff. The CI workflow continues to run both inherited and
new contract tests and verifies a newly built installer, not a downloaded old
release. Release publication still requires a version tag; opening this PR
does not publish 2.3.0.

Limitations: full cross-provider interoperability, complete physical removal
of old private index content, whole-system resource stress, native clean-system
installation and rollback still need additional validation. The lookup
benchmarks measured exact evidence, response size and timing, not model
billing or subscription limits.
