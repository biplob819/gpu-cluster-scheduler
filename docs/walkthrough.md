# Walkthrough

![Walkthrough: make cluster, the SIMULATED GPU nodes, a SMOKE replay, make report and the dashboard](assets/walkthrough.gif)

`docs/assets/walkthrough.gif` was recorded on 2026-12-10 on the laptop, with no GPU and no cloud resource: a kind
cluster on the Docker daemon of the colima profile `gcs` (Docker context `colima-gcs`). Everything in it is
SIMULATED GPUs and a SYNTHETIC trace. Its five scenes:

1. `make cluster`: kind creates the cluster `gcs`, the three workers are patched to advertise SIMULATED
   `nvidia.com/gpu` (4, 4 and 8), and the simulated exporter, Prometheus and Grafana roll out.
2. `kubectl get nodes`: each worker's GPU count, its simulated product label and `gcs.simulated/gpu=true`.
3. A SMOKE replay of trace jobs 20 to 32 under the default scheduler (`python -m gcs.replay smoke`), written to a
   scratch folder outside the repo. A SMOKE replay checks that the replay path works; its numbers are not results
   and are not committed, so its measured values (utilisation, wait p95, makespan, wall time) are hidden behind
   solid blocks in the GIF, and every number left visible traces to a committed file.
4. `make report`: every published summary, comparison and verdict re-derived from the committed events (it left
   the tree unchanged).
5. `make site`: the top of the static dashboard (`site/index.html`), built from committed results only.

How it was made: each command's output was captured to a text file as it ran, and the frames were drawn from those
files with Pillow. Lines are shown unchanged, except the SMOKE run's
measured values, hidden as above (2026-12-11, verifier minor); long stretches of `make cluster` output (kind's progress lines and
the `kubectl apply` lines) are cut and marked `...`. The smoke command's scratch path is shown as `<scratch>`. The
last frame is a headless-browser screenshot of `site/index.html`. The kind cluster was deleted afterwards.
