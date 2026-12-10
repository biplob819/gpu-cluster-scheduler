# Case study: GPU Cluster Scheduler

Every number here comes from a committed results file or from the
[compute log](https://github.com/biplob819/gpu-cluster-scheduler/blob/main/docs/compute-log.md); the run ids are in
the [README](https://github.com/biplob819/gpu-cluster-scheduler/blob/main/README.md). The GPUs of the laptop cluster
are simulated (they do not exist) and its trace is synthetic (40 generated jobs). One real GPU checked the monitoring
path.

What the results show a platform owner, on this synthetic trace: quotas with preemption kept the inference services
placed (p95 548.1 ms, against 29,738.175 ms under the default scheduler; gang scheduling without preemption also got
548.1 ms); gang scheduling removed the GPU time held by half-started training jobs (4.719345 to 0.000225 GPU-hours)
but barely moved training waits (0.59% shorter); and neither moved utilisation the pre-registered 10 points (best
+4.54).

## What I built

A laptop Kubernetes cluster (kind, three workers) whose nodes advertise 16 simulated GPUs, with a simulated
DCGM-style exporter, Prometheus and Grafana. A replayer submits a synthetic trace of 40 jobs (multi-GPU training
gangs, inference services, short experiments) at its own arrival times, 30x faster, and a collector records every
pod's events and re-derives every metric from them. Five policies ran the same trace on a fresh
cluster with 3 repeats each against the default kube-scheduler: gang (Volcano), pack and spread (a second
kube-scheduler scoring GPUs only), timeslice (time-slicing on one node) and quota-preempt (Kueue team quotas with
preemption). SLURM 24.11.5 ran in containers on the same 29 training and experiment jobs. A runbook took one rented
Google Cloud VM with 1x NVIDIA L4 from a bare Ubuntu image to a pinned driver, CUDA, the container toolkit and the
DCGM exporter, ran a synthetic training and inference load, and compared the real DCGM metrics with what the
simulated exporter predicts. A static [dashboard](https://biplob819.github.io/gpu-cluster-scheduler/) shows all of it, built only from committed
results, with a test that traces each number to its file.

## Decisions and trade-offs

- **Simulated GPUs by a node-status patch**: no device plugin and no fake hardware, so the cluster runs on a
  laptop; the cost is that nothing about real GPU behaviour is measured there, and every metric says
  `simulated="true"`.
- **Thresholds before runs** (the [pre-registration](https://github.com/biplob819/gpu-cluster-scheduler/blob/main/docs/prereg.md)): +10 utilisation points, a 30% cut in training p95 wait with gang
  scheduling, inference p95 under 1000 ms with preemption, 5% between repeats. Results are published pass or fail.
- **Latency model for inference**: requests arrive from submit, one per trace second, and wait while their
  service is down. It runs on synthetic service times until measured ones exist.
- **Two SLURM sets, never pooled**: the first set ran under heavy host load, so a second set was run and
  both are published with a replay-validity label on every run.
- **MIG-style partitions cut**: they cannot mean anything on simulated GPUs, and time-slicing covers sharing.
- **The real-VM session moved to Google Cloud**, with a cloud-side 4 h delete cap, a landing check that needs the
  cloud's own launch record, and fallback regions.
- **The kernel became a pin** after the image's kernel broke the pinned driver's build.

## What failed

- **Two of three prereg thresholds failed.** The best policy, quota-preempt, gained +4.54 utilisation points where
  +10 was needed, and its useful utilisation fell 1.85 points because preemption threw away work that ran again.
  Gang scheduling cut the training p95 wait by 0.59% where 30% was needed, although it removed the GPU time held by
  partly started gangs (0.000225 GPU-hours against 4.719345). The inference threshold passed at 548.1 ms, but gang,
  without preemption, got the same, so it shows only that the services stayed up.
- **Repeats differ.** The 5% repeat rule failed for the default scheduler, pack, spread and quota-preempt.
  kube-scheduler breaks ties between equal nodes at random, and Kueue evicted work 10, 8 and 6 times in the three
  quota-preempt repeats.
- **The simulator's memory model is wrong.** On the real L4, GPU utilisation was close to the simulated 90%, but
  framebuffer use was 2158 MiB in training and 20162 MiB in inference against a simulated 11517 MiB for both.
- **Published numbers were corrected.** A baseline verdict changed from pass to fail once the latency model was
  approved, and partial-gang GPU time for quota-preempt was undercounted (median 0.34669 to 0.81453 GPU-hours) because
  re-admitted gangs were not counted again. Both corrections are dated in the README and changelog.
- **Two paid sessions were lost unused.** Each time the VM came up while no one was attending it, so nothing ran on
  it. The first sat idle until the cloud's 4 h cap deleted it ($2.90); the second was deleted by the new idle guard
  ($0.26). Now the idle guard deletes a VM that has not started the runbook's first step within 20 minutes, and
  nothing that would leave the VM unattended is started while a paid retry runs. The third session landed, but step 1 failed on the image's kernel `7.0.0-1021-gcp` and was
  fixed mid-session without a review.

## Cost and how to reproduce

Paid GPU time: $3.91 in three Google Cloud sessions ($2.90, $0.26 and $0.75), of a $10 cap. Every laptop run cost
$0.00. To reproduce the simulated results on a laptop with Docker, kind, kubectl and uv:

```bash
make cluster && make replay && make report   # the baseline; see the README for each policy and SLURM
make site                                    # the dashboard, from committed results only
make test                                    # the unit suite
```

The real-VM run follows the [runbook](https://github.com/biplob819/gpu-cluster-scheduler/blob/main/runbook/README.md) step by step. Its newest parts (step 1a, step 1's kernel check and the
latest fixes) have not run on a VM and need a fresh review before another paid session.
