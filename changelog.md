# Changelog

<!-- One entry per node, tagged with the node id: the records gate looks for [<node>]. -->

## [W0.1] Repository and harness

- Build Harness installed: graph, catalog, gates, specs, decisions and lessons.
- 2026-12-05: PRD, Tech Spec, build graph seeded from the Tech Spec milestones, prereg template, Apache-2.0 licence and project docs.
- 2026-12-05: Prereg thresholds set by the owner. Tests for the harness self-tests, the pre-push hook, a clean secret scan, CI running ruff and pytest, and an unconditional prereg check (carried over from inference-bench, L-2).
- 2026-12-05: L-4: the hook test now requires a runnable hook; new `proofs-run` gate fails runtime-skipped proofs; prereg pattern widened; CI checked for `shell:`/`PYTEST_ADDOPTS`; PRDs quote prereg values; DATA_CARD filled from the owner's data choices.
- 2026-12-05: L-5: the hook test runs the real hook; proofs-run overrides addopts and counts passes; the owner's thresholds are checked verbatim in prereg and PRD; LICENSE pinned; data-card rows need https, a known licence and no weights; CI bans GITHUB_ENV/defaults.
- 2026-12-05: L-6: proofs-run checks each cited test by name (JUnit); test command pinned to `-c pyproject.toml -o addopts=`; exact CI steps; exact licences.
- 2026-12-05: L-7: `conftest` gate pins every conftest.py by sha256; CI `runs-on` pinned; stricter licence notes.
- 2026-12-05: L-8: pytest plugin autoload off in every test command; pytest11 entry points banned.
- 2026-12-05: L-9 (pre-run review of GPU nodes; engine features set explicitly).
