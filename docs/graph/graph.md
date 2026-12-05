# Build graph

Source of truth for build-node dependencies. A node may start only when every node in its `Depends on` cell is green (all its rows in `catalog.tsv` are green). No cycles.

| Node | Title | Depends on | Verified by | Deliverable |
| --- | --- | --- | --- | --- |
| **W0.1** | Repository, harness and prereg | — | node_converge + verifier | Repo, CI, harness self-tests, LICENSE, PRD, Tech Spec, docs/prereg.md |
| **N1.1** | Cluster, simulated GPUs, monitoring | W0.1 | node_converge + verifier | kind/k3d with simulated nvidia.com/gpu nodes; Prometheus + Grafana with simulated metrics |
| **N2.1** | Replayer, collector, baseline | N1.1 | node_converge + verifier | Trace replay, job event collection, default-scheduler baseline |
| **N3.1** | Scheduling policies | N2.1 | node_converge + verifier | Gang, packing vs spreading, time-slicing, quota + preemption (KAI optional) |
| **N4.1** | SLURM comparison | N2.1 | node_converge + verifier | Same training subset on SLURM in containers |
| **N5.1** | Real-VM runbook | N1.1 | node_converge + verifier | Driver, CUDA, container toolkit, DCGM exporter installed by hand on one rented GPU VM (paid cap) |
| **N6.1** | Dashboard and docs | N3.1, N4.1, N5.1 | node_converge + verifier | Pages dashboard, Grafana JSON, README, walkthrough GIF, diagrams, portfolio.yml |

