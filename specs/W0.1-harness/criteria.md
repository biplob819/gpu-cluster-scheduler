# W0.1 acceptance criteria

<!-- Name every capability id of this node; node_start.py checks they all appear. -->

- HAR-01: `python3 harness/node_start.py --self-test`, `python3 harness/node_converge.py --self-test` and `python3 harness/secret_scan.py --self-test` all pass, and the pre-push hook is installed.
- GC-00: The PRD, Tech Spec, LICENSE (Apache-2.0), DATA_CARD.md and docs/prereg.md exist at their documented paths; docs/prereg.md contains no unfilled [X]-style placeholder before any measured run (a test checks this); CI runs ruff and pytest on every push.
