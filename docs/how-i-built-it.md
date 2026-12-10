# How I built it

This is how GPU Cluster Scheduler was built, from the repo's own records: the
[changelog](../changelog.md), the [decisions](decisions.md), the [lessons](lessons.md), the node specs under
[specs/](../specs/) and the [compute log](compute-log.md). The cluster's GPUs are simulated and its trace is
synthetic; one real GPU VM checked the monitoring path. Nothing here is production scale.

## The plan: seven nodes, in dependency order

The work was split into nodes with [Build Harness](https://github.com/biplob819/build-harness). The
[build graph](graph/graph.md) mirrors the milestones of the Tech Spec, and a node could start only when the nodes it
depends on were finished and verified.

| Node | What it built | Depends on |
| --- | --- | --- |
| W0.1 | The repository, CI, the harness's own gates, the PRD, the Tech Spec and the pre-registration | nothing |
| N1.1 | A kind cluster whose nodes advertise simulated GPUs, a simulated DCGM-style exporter, Prometheus and Grafana | W0.1 |
| N2.1 | The synthetic trace, the replayer, the event collector and the default-scheduler baseline | N1.1 |
| N3.1 | Five scheduling policies on the same trace, read against the pre-registered thresholds | N2.1 |
| N4.1 | SLURM in containers on the trace's training and experiment jobs, beside Kubernetes | N2.1 |
| N5.1 | A runbook that sets up one real GPU VM by hand, and a checked landing of its results | N1.1 |
| N6.1 | The dashboard, the Grafana JSON for the real-VM metrics, the README, diagrams, walkthrough and this page | N3.1, N4.1, N5.1 |

## The same steps for every node

1. **Spec and criteria first.** Each node has a spec, acceptance criteria, a task list and a running log of what
   happened (`specs/<node>/`). A start check refused to begin a node whose dependencies were not finished.
2. **Tests first.** A failing test was written before the code it covers. A capability was marked done only when
   each of its proofs cited a real test that ran and passed, never a skipped one. The gates at the end of a node ran
   the linter, the full test suite and the cited proofs themselves; a proof that skipped at run time failed the gate.
3. **Thresholds before measurements.** The owner set the thresholds on 2026-12-05, before any measured run:
   +10 utilisation points over the default scheduler, a 30% cut in training p95 wait with gang scheduling, inference
   p95 under 1000 ms with preemption, and repeats within 5%. The replayer refuses to run while the pre-registration
   is unfilled. Every result is published as it came out: two of the three thresholds failed and say so.
4. **Every number from a file.** Results are raw events in `results/raw/`, and one report step rebuilds every
   summary, comparison and verdict from them. The README, the dashboard and the project page quote only numbers in
   committed files, and tests look each one up.
5. **Independent verification.** When the builder finished a node, a verifier started fresh and tried to refute
   every claim: it re-derived numbers, changed code to see whether a test noticed (mutation testing), and re-ran
   live checks. A node was finished only after a verifier pass. Its findings were fixed, tests first, and the
   decisions and lessons logs record them.
6. **Decisions and lessons are written down.** Every design call went into the decisions log before it was relied
   on, and a recorded decision binds later work. Every mistake that reached review became a lesson, and where it
   could be checked by a machine, a new test or gate.

## Node by node

**The harness (W0.1).** The first lessons were about the gates themselves. A test of the pre-push hook
first accepted a hook that could never run, and the proof gate missed tests skipped at run time; later rounds made
the gate check each cited test by name, pin the test command and its config, pin every test configuration file, and
turn off pytest's plugin autoloading, so installed plugins could not change a test run.

**The simulated cluster (N1.1).** Three kind workers advertise 16 GPUs that do not exist, by patching the node
status rather than faking a device plugin. A simulated exporter reports per-GPU utilisation and memory from the pods
that hold each GPU, and every metric it emits is named and labelled as simulated. Live checks against the cluster
sit outside the default suite and fail, rather than skip, when no cluster is running.

**Replay and baseline (N2.1).** The synthetic trace of 40 jobs is generated from a seed and committed; every row says
it is synthetic. The replayer submits each job at its own arrival time, 30x faster, and the collector records every
pod's events. The baseline first passed its repeat rule; the verifier showed the pass was fragile (a fourth run made
two of four possible triples fail), and that context was published with it. When the inference latency model was
approved later, the baseline's verdict was re-derived from the same events and changed from pass to fail, with a
dated note.

**Policies (N3.1).** Gang (Volcano), pack and spread (a second kube-scheduler scoring GPUs only), time-slicing and
team quotas with preemption (Kueue), each on a fresh cluster with 3 repeats. Smoke replays on a slice of the trace
caught install and naming faults before any measured run, and mutation testing caught 58 of 58 changes. The
results: +4.54 utilisation points where +10 was needed (fail), a 0.59% cut in training wait where 30% was needed
(fail), and 548.1 ms inference p95 under the 1000 ms bar (pass). A re-review found that a per-job metric stopped
counting gangs that were placed again after preemption; it was corrected from the committed events and the change
was published.

**SLURM (N4.1).** SLURM 24.11.5 ran in containers on the trace's 29 training and experiment jobs. The first set ran
while the laptop was under heavy load, so the owner decided to run a second set and publish both side by side,
never pooled, with a replay-validity label on every run.

**The real VM (N5.1).** The runbook takes one rented Google Cloud VM with an NVIDIA L4 from a bare Ubuntu image to a
pinned driver, CUDA, the container toolkit and the DCGM exporter. Because this part costs money, it went through
several rounds of review before any paid session, each finding fixed with tests against fake cloud tools: a
compiler the driver build needed but the image lacked, a cloud command that would have been rejected, and an
unattended capacity retry that needed a guard to delete a VM nobody was using.

**Dashboard and docs (N6.1).** A static dashboard built only from committed results, in which a test resolves every
number back to its file; a Grafana dashboard for the real-VM metrics; the README, diagrams, the walkthrough and the
project page. The verifier found that the docs number check matched fragments of published numbers; it now matches
whole numbers only.

## The real-VM session

Paid GPU time was capped at $10 for this repo and each session needed the owner's go. Three sessions were paid for,
$3.91 in total. In the first two, the VM came up while no one was attending it, so nothing ran: the cloud's 4 h cap
deleted the first ($2.90), and the idle guard, added after the first, deleted the second ($0.26). The guard deletes
any VM that has not started the runbook's first step within 20 minutes.

The third session, on 2026-12-10, took about an hour and cost $0.75. Step 1 failed: the image booted a newer
kernel, and the pinned driver would not build for it. The kernel was changed by hand during the session, without a
review, and the run went on. A synthetic training job and a vLLM service ran on the GPU, all 1344 DCGM scrapes
succeeded, and the landing check passed. The comparison showed the simulator's utilisation close to the real one
and its memory model wrong. Afterwards the kernel became a pin of its own, with its own step and checks, and the
hand fix was recorded as a deviation. Those new steps have been tested on the laptop but have not run on a VM, so
another paid session needs a fresh review first.

## What the process caught

- Failures reported as failures: two of three thresholds failed and are published that way, beside the one pass.
- Published numbers corrected in the open: a verdict that changed when its model was approved, and a metric that
  undercounted re-admitted gangs, each with the old and new values dated.
- Money protected by design rather than by attention: a cloud-side delete cap on every paid VM, an idle guard, and
  a rule against leaving a paid VM unattended while it is being created.
