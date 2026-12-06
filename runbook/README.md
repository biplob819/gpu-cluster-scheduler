# Real-VM runbook: one rented GPU, set up by hand

Everything else in this repo runs on SIMULATED GPUs on a laptop. This runbook is the one real machine: a rented
1-GPU Ubuntu 24.04 VM where the NVIDIA driver, the CUDA toolkit, the NVIDIA Container Toolkit and the DCGM exporter
are installed by hand. Then one synthetic training job and one inference service run while the exporter is scraped
once a second, and the captured metrics are compared with what the simulated exporter (`gcs.simgpu`) predicts for
the same two jobs.

- **Status:** written and tested on a laptop with no GPU (every script's `--dry-run`, the checks against fake tools).
  The paid run has not happened yet. It needs the owner's go (D-16).
- **Budget:** at most $10 for this repo. The plan below costs about $2.05 and stops itself by $3.28.
- **Pins:** every version is in [`versions.env`](versions.env), with where it came from. Decisions: D-16 (provider
  and cost), D-17 (design) in [`docs/decisions.md`](../docs/decisions.md). Spec:
  [`specs/N5.1-realvm/spec.md`](../specs/N5.1-realvm/spec.md).

Each script is idempotent (re-running it after it succeeded changes nothing), stops at the first error
(`set -euo pipefail`), never prints secrets (none are needed), and has `--dry-run`, which prints every command and
runs none. `make runbook-dry-run` shows the whole runbook on any machine.

## The plan and its cost (D-16)

| Item | Choice | Price | Source (fetched 2026-12-06) |
| --- | --- | --- | --- |
| VM | AWS EC2 `g6.xlarge` (1x NVIDIA L4 24 GB, 4 vCPU, 16 GiB), us-east-1, on-demand, Linux | $0.8048/h | AWS public price list for us-east-1 Linux on-demand, publication date 2026-12-03: https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/US%20East%20(N.%20Virginia)/Linux/index.json ; also https://instances.vantage.sh/aws/ec2/g6.xlarge |
| Disk | 100 GB gp3 root volume, deleted on termination | $0.08 per GB-month (about $0.011/h) | AWS public EBS price list, us-east-1, publication date 2026-12-03: https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ebs.json |
| Public IPv4 | one address while the VM runs | $0.005/h | AWS VPC pricing (not fetched today; owner to confirm): https://aws.amazon.com/vpc/pricing/ |
| Data out | results copied back: well under 1 GB | $0 (inside AWS's monthly free data-transfer-out allowance) | owner to confirm: https://aws.amazon.com/ec2/pricing/on-demand/ |

**Session time budget (estimates, not measured):**

| Step | Minutes |
| --- | --- |
| Launch, log in, copy the repo, step 0 | 10 |
| Step 1 driver + reboot + verify | 20 |
| Step 2 CUDA toolkit + samples | 20 |
| Step 3 Docker + container toolkit | 10 |
| Step 4 DCGM exporter | 5 |
| Step 5 prepare (uv, image pulls: vLLM is the big one, model) | 20 |
| Step 5 measured session (2 + 8 + 1 + about 2 + 8 + 1 min) | 22 |
| Step 6 copy back, step 7 teardown | 10 |
| Total | about 2 h, budget 2.5 h |

**Cost:** about 2.5 h x ($0.8048 + $0.011 + $0.005) = **about $2.05**. The auto-shutdown (step 0) ends the VM at 4 h
at the latest: 4 x $0.821 = **$3.28** for the worst case of one session. A second, failed-and-repeated session
stays under $6.60. The $10 cap leaves room for both.

**Safeguards:**
1. `00-safeguard.sh` writes an absolute deadline (240 min after you log in) to `/var/lib/gcs-runbook/deadline` and
   arms an OS power-off at it. Re-run after the reboot in step 1, it re-arms to the same deadline; it never moves the
   deadline later.
2. The VM is launched with **shutdown behaviour = Terminate**, so that power-off ends all billing (the instance
   and, with delete-on-termination, its disk). The price: anything not copied back is lost. That is why step 6
   (copy back) comes straight after step 5.
3. An AWS Budget of $5 with e-mail alerts at 50%, 80% and 100% (AWS Budgets: the first two budgets are free;
   owner to confirm on https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/).
4. `05-workloads.sh` refuses to start unless an auto-shutdown is scheduled.

**Other providers checked (2026-12-06):**

| Provider, type | GPU | On-demand $/h | Source | Why not first |
| --- | --- | --- | --- | --- |
| AWS `g4dn.xlarge`, us-east-1 | T4 16 GB | 0.526 | AWS price list above | Cheaper, but no simulated node is a T4. The L4 matches the simulator's `simulated-L4` nodes (23034 MiB), so the comparison is like for like. The fallback if no L4 quota |
| GCP `g2-standard-4`, us-central1 | L4 24 GB | 0.7068 | https://gcloud-compute.com/g2-standard-4.html (aggregator, updated 2026-12-06; Google's own pricing page did not render for the fetch, owner to confirm at https://cloud.google.com/compute/gpus-pricing) | About $0.10/h cheaper and the same GPU. New projects need a GPU quota request too, and free-trial accounts cannot attach GPUs. A good second choice |
| Azure `NC4as_T4_v3` | T4 16 GB | 0.526 | https://instances.vantage.sh/azure/vm/nc4ast4-v3 (aggregator, region not stated) | T4, and the price needs confirming per region |
| Lambda 1x A10 | A10 24 GB | 1.29 | https://lambda.com/pricing | Dearest, and its images ship the driver stack preinstalled, which defeats installing it by hand |

## Before the session (laptop, no money spent)

1. **The owner's go**, for this session, recorded in RUN-STATE.md (workspace rule: paid GPU time needs the go each
   time).
2. **Pre-run review (L-9):** a fresh reviewer reads `versions.env`, the scripts and this README against the vendors'
   current docs before any money is spent.
3. **GPU quota:** new AWS accounts often have 0 vCPUs for G instances. In the AWS console: Service Quotas -> Amazon
   EC2 -> "Running On-Demand G and VT instances" in us-east-1 -> request 4 or more. Free, but it can take hours to
   days. Do it first.
4. **Budget alert:** Billing -> Budgets -> a $5 cost budget, alerts at 50/80/100% to your e-mail.
5. **SSH key pair** in us-east-1, private key on the laptop only. No other credential goes on the VM: never copy
   AWS keys, GitHub tokens or a `.env` to it.

## Launch (AWS console)

EC2 -> Launch instance, in us-east-1:
- **AMI:** "Ubuntu Server 24.04 LTS" by Canonical, 64-bit (x86), the plain one (not a Deep Learning AMI, which has
  the driver preinstalled).
- **Instance type:** `g6.xlarge` (fallback `g4dn.xlarge`, same steps; the samples build for whatever GPU is there).
- **Key pair:** yours. **Network:** a security group allowing SSH (22) **from your IP only**; nothing else. The DCGM
  exporter and vLLM listen on 127.0.0.1 only.
- **Storage:** 100 GiB gp3, "Delete on termination" = Yes.
- **Advanced details:** Shutdown behavior = **Terminate**. Leave Secure Boot off (the default for this AMI; the
  driver's DKMS module is unsigned).

The same with the AWS CLI, if you prefer (run on the laptop with your own credentials):

```
aws ec2 run-instances --region us-east-1 --instance-type g6.xlarge --key-name <your-key> \
  --image-id resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
  --security-group-ids <sg-allowing-ssh-from-your-ip> --instance-initiated-shutdown-behavior terminate \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=100,VolumeType=gp3,DeleteOnTermination=true}' \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=gcs-n51}]'
```

Note the launch time (UTC): step 8 needs it, and the compute log needs the hours.

## Copy the repo to the VM (laptop)

No push needed: copy the committed tree.

```
VM=ubuntu@<public-ip>
git archive --format=tar HEAD | ssh $VM 'mkdir -p gcs && tar -x -C gcs'
ssh $VM "echo $(git rev-parse HEAD) > gcs/CODE_SHA"
ssh $VM
cd gcs
```

## Step 0: the auto-shutdown (first thing, and again after every reboot)

```
sudo bash runbook/00-safeguard.sh
```
The first run writes the session's absolute deadline (now + 240 min, epoch seconds) to
`/var/lib/gcs-runbook/deadline` and arms an OS power-off at it. A reboot clears systemd's schedule (it lives in
`/run`) but not the deadline file, so re-running this step re-arms the power-off to the **same** deadline. It never
moves the deadline later, and once the deadline has passed it powers off at once.
It never exits with nothing armed: if the deadline file is unreadable, or holds a deadline more than 240 min away (a
wrong clock or a bad file), it arms now + 240 min instead (earlier than any such stored deadline), says so, and
writes that back as the deadline. Leave the file alone; a re-run keeps the recorded deadline. A pending systemd schedule
counts only if it is a power-off (`MODE=poweroff`) at or before the deadline; a reboot or a later one is replaced.
With under a minute left it powers off at once.

**Keep the evidence.** Run step 0 this way, now and after every reboot, so what it printed and what it armed are
recorded in one file on the VM (`~/step0-safeguard.txt`, appended each time). Step 6 copies it back and step 8 checks
it: no file, or no `MODE=poweroff` at or before the deadline, and the session lands as not passing.
```
{ sudo bash runbook/00-safeguard.sh; echo "deadline=$(sudo cat /var/lib/gcs-runbook/deadline)"; echo "now=$(date +%s)"; sudo cat /run/systemd/shutdown/scheduled; } 2>&1 | tee -a ~/step0-safeguard.txt
```

Verify:
- `cat /var/lib/gcs-runbook/deadline; date +%s`. Expected: the deadline, about 14,400 s more than now on the first run.
- `cat /run/systemd/shutdown/scheduled`. Expected: a `USEC=` line (the power-off time in microseconds since 1970),
  at or before the deadline, and `MODE=poweroff`. Re-running prints "auto-shutdown already scheduled ... not
  extended".

## Step 1: NVIDIA driver 620.70.10 (open kernel modules)

```
sudo bash runbook/01-driver.sh
sudo reboot
```
After reconnecting, **re-run step 0 first**: the reboot cleared the scheduled power-off.
```
cd gcs && sudo bash runbook/00-safeguard.sh
```
Run it with the same evidence command as in step 0, so the second run is appended to `~/step0-safeguard.txt` too.
Expected: "deadline from /var/lib/gcs-runbook/deadline: ... not moved" and "auto-shutdown in N min", N being the
time left, not 240.

Verify the driver:
- `nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader`. Expected:
  `NVIDIA L4, 620.70.10, 23034 MiB` (memory as reported for an L4 by nvidia-smi; record what you see).
- `cat /proc/driver/nvidia/version`. Expected: a line with `NVIDIA UNIX Open Kernel Module` and `620.70.10`.
- `apt-cache policy nvidia-open | head -3`. Expected: `Installed: 620.70.10-1ubuntu1`.

## Step 2: CUDA toolkit 13.5 and the CUDA samples

```
sudo bash runbook/02-cuda.sh
```
Verify:
- `/usr/local/cuda-13.5/bin/nvcc --version | tail -2`. Expected: `Cuda compilation tools, release 13.5, ...`.
- `/opt/gcs-runbook/cuda-samples-build/deviceQuery | tail -1`. Expected: `Result = PASS`
  (source: https://github.com/NVIDIA/cuda-samples/blob/v13.5/cpp/1_Utilities/deviceQuery/deviceQuery.cpp#L331).
- `/opt/gcs-runbook/cuda-samples-build/vectorAdd`. Expected: `Unified Memory: CPU and GPU answers match`
  (source: https://github.com/NVIDIA/cuda-samples/blob/v13.5/cpp/0_Introduction/vectorAdd/vectorAdd.cu#L128; on a
  mismatch it prints `Unified Memory: Error - CPU and GPU answers do not match`, line 132). Older cuda-samples
  printed a different line, which is why every expected output here is taken from the source at the
  pinned tag (L-11).

## Step 3: Docker and the NVIDIA Container Toolkit 1.20.2

```
sudo bash runbook/03-container-toolkit.sh
```
Verify:
- `nvidia-ctk --version`. Expected: `NVIDIA Container Toolkit CLI version 1.20.2` (and a commit line).
- `sudo docker run --rm --gpus all ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 nvidia-smi -L`.
  Expected: `GPU 0: NVIDIA L4 (UUID: GPU-...)`.

## Step 4: DCGM exporter 4.10.0 (embedded DCGM 4.8.0)

```
sudo bash runbook/04-dcgm-exporter.sh
```
Verify (wait about 10 s):
- `curl -fsS http://127.0.0.1:9400/metrics | grep -E '^DCGM_FI_DEV_(GPU_UTIL_RATIO|FB_USED_BYTES)'`. Expected:
  two lines, `DCGM_FI_DEV_GPU_UTIL_RATIO{gpu="0",UUID="GPU-...",...} 0` and `DCGM_FI_DEV_FB_USED_BYTES{...} <n>`.
  Exporter 4.9.0 renamed the default metrics (ratios and bytes; D-17). If you see `DCGM_FI_DEV_GPU_UTIL` (percent)
  instead, the image is not the pinned one.
- `sudo make runbook-check`. Expected: four `PASS` lines and `ALL 4 CHECKS PASSED`.

## Step 5: the measured session (about 45 min with the preparation)

Run it inside tmux, so a dropped SSH connection does not kill the run (the script warns if it is not inside tmux or
screen). Use the price you are actually paying.

```
tmux new -s gcs          # if the connection drops: ssh back in, then  tmux attach -t gcs
cd ~/gcs
export GCS_PROVIDER=aws GCS_INSTANCE_TYPE=g6.xlarge GCS_REGION=us-east-1 GCS_HOURLY_USD=0.8048
sudo --preserve-env=GCS_PROVIDER,GCS_INSTANCE_TYPE,GCS_REGION,GCS_HOURLY_USD bash runbook/05-workloads.sh
```
It installs uv 0.11.21 (sha256-checked), runs `uv sync` (gcs and the pinned ibench v0.2.0), pulls the images,
downloads the model, runs `runbook-check` into the results, then the six phases while the capture runs:
idle 120 s, synthetic training 480 s, idle 60 s, vLLM start-up, ibench load for about 480 s, idle 60 s. At the end
it writes `run.json` and `comparison.json`.

Verify:
- `ls results/real-vm/realvm-*/`. Expected: `comparison.json dcgm-first-scrape.prom dcgm-labels.json dcgm.jsonl
  ibench ibench.log phases.jsonl run.json runbook-check.txt train.log`.
- `wc -l results/real-vm/realvm-*/dcgm.jsonl`. Expected: about 1,300 lines (one per second).
- `tail -1 results/real-vm/realvm-*/runbook-check.txt`. Expected: `ALL 4 CHECKS PASSED`.

## Step 6: copy the results back (laptop, straight away)

Copy into a **fresh, empty folder**, not into `results/`: nothing from the VM is trusted until step 8 has checked it.
```
IN=$(mktemp -d)
scp -r "$VM:gcs/results/real-vm/realvm-*" "$IN/"
scp "$VM:step0-safeguard.txt" "$IN/"
ls -A "$IN"
```
Expected: exactly one `realvm-aws-g6.xlarge-<time>` folder and `step0-safeguard.txt`. (A `.tgz` or `.zip` of that same
folder works too.) The fresh comparison check (`python -m gcs.realvm compare --run ... --check`) is part of step 8.

## Step 7: teardown (laptop or console)

- [ ] Results are on the laptop (step 6 done).
- [ ] EC2 -> Instances: the instance -> Instance state -> **Terminate**. Or
      `aws ec2 terminate-instances --region us-east-1 --instance-ids <id>`.
- [ ] EC2 -> Volumes: no volume left from this instance (delete-on-termination should have removed it).
- [ ] EC2 -> Elastic IPs: none allocated (this runbook uses none).
- [ ] EC2 -> Snapshots and AMIs: none created.
- [ ] Note the termination time: hours = termination - launch.
- [ ] The next day: Billing -> Bills, check the EC2 charge matches the hours x price.

## Step 8: record it (laptop)

Note the launch time (EC2 console, UTC) and the termination time (step 7, UTC), then:
```
make land-vm DIR="$IN" START=2026-12-07T14:03:00Z END=2026-12-07T16:20:00Z
```
The tool treats the folder as untrusted (it refuses symlinks, absolute paths, `..`, special files, oversize content
and any other layout, and never runs anything in it), checks the session against everything the GC-05 contract test
and this runbook read (the D-17 pins, vectorAdd's success output, the renamed ratio and byte DCGM metrics, the
synthetic workloads, `g6.xlarge`, the session times, and the step-0 auto-shutdown evidence), and prints `PASS` or every
problem it found. A passing session lands in `results/real-vm/<run_id>/`. A failed or partial one still lands, labelled,
in `results/real-vm/not-passing/<run_id>/` (published pass or fail). It never overwrites a session: the same results
again change nothing, different results under the same run id are refused.

It then prints the session cost (hours x the D-16 price, plus disk and IPv4) against the plan (about $2.05), the
one-session cap ($3.28) and this repo's $10 cap, with a loud warning to check the AWS console if the cost is over the
plan or there is no termination confirmation (leave END out and it says so). It drafts the compute-log row and the
exact next commands. It commits nothing and edits no file outside `results/real-vm/`: the row is not committed.

Then, by hand:
- Append the printed row to `docs/compute-log.md` (date, `AWS g6.xlarge us-east-1`, `1x NVIDIA L4`, hours, cost in USD,
  what ran, the run id; the contract test allows 5% or $0.05 around hours x the hourly price in run.json).
- Fill in "Failures and fixes" below with anything that went wrong, and how it was fixed.
- Run the commands the tool printed: the contract test, `python3 harness/node_converge.py N5.1`, then commit
  `results/real-vm/<run_id>/`, the compute log and this README.

## Failures and fixes

Part of the deliverable: every failure on the real machine, the fix, and which script changed. Empty until the run.

| Step | What failed | Fix |
| --- | --- | --- |

## What the comparison says, and what it cannot

- The simulated exporter reports a held GPU as 90% busy with half its memory used (its defaults), and a free GPU
  as 0 and 0. The comparison puts the real series beside those numbers for each phase: mean, p50, p95, min, max,
  and the share of seconds within 10 points (utilisation) or 10% of memory (framebuffer).
- Three simulated metrics have real counterparts (utilisation, framebuffer used, framebuffer free). Two do not:
  `gpu_allocated` (a scheduler fact; the phase log stands in) and `exporter_scrape_ok` (the capture's own HTTP
  result stands in). About two dozen real metrics have no simulated counterpart (clocks, temperatures, power, energy,
  PCIe, XID, profiling fields); the comparison lists them.
- One GPU, one session, two synthetic jobs. It checks whether the simulator's defaults are in the right range for
  these jobs. It does not validate the simulator for other jobs, GPUs or a cluster.
