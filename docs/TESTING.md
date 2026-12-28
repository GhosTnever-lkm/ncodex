# Testing Ncodex

Run regressions in a disposable workspace. Some legacy integration tests can
launch processes, access a desktop or use locally configured settings; do not
run them indiscriminately against an active installation.

## Fast, isolated regression suite

```bash
python -X utf8 -B -m unittest discover -s tests -p 'test_r2_*.py' -v
```

The fixtures extract relevant functions and replace Windows input, clipboard,
network or GUI backends with test doubles. File search tests launch their own
short-lived synthetic subprocesses. No actual user cursor, clipboard,
credentials, or AI provider is required. Node is used for JS/locale checks.

| Suite | Coverage |
|---|---|
| `test_r2_input_scope.py` | Physical input baseline, owner stop, stale preflight, double Escape/Pause |
| `test_r2_keyboard_candidate.py` | Key planning, layouts, exact mock events, cancellation |
| `test_r2_gui_perf_candidate.py` | Capture reuse and remaining macro time budget |
| `test_r2_transport_candidate.py` | Session vs group, active operations, invalid request ID, DELETE auth, 1,000 seeded sequences |
| `test_r2_relay_candidate.py` | Bounded requests, deadline phases, unique IDs, reconnect generation |
| `test_r2_file_perf.py` | Partial reads, search timeouts, subprocess cleanup |
| `test_r2_api_worker_status.py` | Busy status across completion, cancellation and replacement |
| `test_r2_ui_candidate.py` | Label semantics, JS syntax, all 12 locale key and placeholder sets |

## Additional checks

```bash
python -X utf8 -m unittest tests/test_i18n.py tests/test_cross_platform.py -v
```

The regular CI workflow builds from the checked-out revision, runs isolated
tests on Windows/Linux/macOS, validates each JavaScript file, and exercises the
installer in disposable runners. For a specific release, verify the commit,
artifact version and checksum coincide. Build instructions are in
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Evidence and limitations

At the R2 source update, the suite passed 70/70 isolated checks on Windows 11
and in a cloud Linux environment. The Windows service restarted and responded
to authenticated connector calls; a live Notepad physical-key test verified an
exact 16-character result on disk. A separate rapid Unicode test failed,
reproducing repeated/missing characters. Do not treat mock input results as
proof of real input fidelity.

The relay server is deployed independently. Updating the local relay source
does not change an existing hosted relay. Actual desktop latency, process
lifecycle across arbitrary applications, restore fault injection, and
third-party client compatibility require separate integration tests.

## Maintainer acceptance checklist

- Preserve owner priority, double Escape within 500 ms, Pause/Break, and
  existing explicit stop mechanisms. No automatic replay after stop/reconnect.
- Confirm authorized targeted window and exact resulting text before dispatching
  an action that commits or executes it.
- Test 1/3/6 lanes with independent and conflicting targets. Measure
  queue wait, verified action latency, throughput, errors, p50/p95 and memory
  (private bytes, not just working set) on identical fixture and hardware.
- Verify timeout/unknown-result behavior, no unrequested retry, and safe
  cancellation. For transport tests, use deterministic fakes or loopback.
- Test backup, move, partial undo, multi-file patch and rollback with injected
  I/O failure in a scratch workspace. Preserve external concurrent edits.
- Before replacing an installation, verify original and candidate hashes,
  prepare an exact rollback, use a graceful stop on an idle instance,
  and confirm the new process identity and health. Never force-close other apps.

Keep failures visible. Report mock results, actual OS checks, and live
application tests separately. A green CI job is not a guarantee that an
untested workflow works.
