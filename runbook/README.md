# Real-VM runbook: one rented GPU, set up by hand

Everything else in this repo runs on SIMULATED GPUs on a laptop. This runbook is the one real machine: a rented
1-GPU Ubuntu 24.04 VM on Google Cloud Compute Engine where the NVIDIA driver, the CUDA toolkit, the NVIDIA Container
Toolkit and the DCGM exporter are installed by hand. Then one synthetic training job and one inference service run
while the exporter is scraped once a second, and the captured metrics are compared with what the simulated exporter
(`gcs.simgpu`) predicts for the same two jobs.

- **Status:** written and tested on a laptop with no GPU (every script's `--dry-run`, the checks against fake tools).
  The paid run has not happened yet. It needs the owner's go for the GCP session (D-25).
- **Provider:** Google Cloud (D-25, the owner's call of 2026-12-08: "Now - I want to use GCP instead of AWS, guide step
  by step"). The earlier AWS plan (D-16) is kept below as history and a fallback only.
- **Budget:** at most $10 for this repo. The plan below costs about $1.81 and Google Cloud deletes the VM by $2.90.
- **Pins:** every version is in [`versions.env`](versions.env), with where it came from. Decisions: D-25 (provider
  and cost), D-16 (the superseded AWS plan), D-17 (design) in [`docs/decisions.md`](../docs/decisions.md). Spec:
  [`specs/N5.1-realvm/spec.md`](../specs/N5.1-realvm/spec.md).

Each script is idempotent (re-running it after it succeeded changes nothing), stops at the first error
(`set -euo pipefail`), never prints secrets (none are needed), and has `--dry-run`, which prints every command and
runs none. `make runbook-dry-run` shows the whole runbook on any machine.

## The plan and its cost (D-25)

Prices are on-demand list prices in USD, read from Google's own pricing pages on 2026-12-08 (fetched 2026-12-08; the
pages show no "last updated" date). `cloud.google.com/compute/gpus-pricing` and `/compute/vm-instance-pricing` now
redirect to `cloud.google.com/products/compute/pricing`; the G2 table is on the accelerator-optimized page below, with
Iowa (us-central1) as the region it shows first.

| Item | Choice | Price | Source (fetched 2026-12-08) |
| --- | --- | --- | --- |
| VM | Compute Engine `g2-standard-4` (1x NVIDIA L4 24 GB, 4 vCPU, 16 GB), us-central1 (zone us-central1-a, -b or -c), standard (on-demand) provisioning | $0.706832276/h, the L4 included (used as $0.7068/h) | https://cloud.google.com/products/compute/pricing/accelerator-optimized : "The GPU-accelerated machines are billed for their attached GPUs, predefined vCPU, memory ...", g2-standard-4 row, Iowa (us-central1) |
| Disk | 100 GiB Balanced Persistent Disk (`pd-balanced`) boot disk, auto-deleted with the VM | $0.000136986 per GiB-hour = $0.0137/h | same page, "Disk pricing", Balanced provisioned space, Iowa (us-central1). G2 does not support `pd-standard`: https://cloud.google.com/compute/docs/accelerator-optimized-machines (G2 limitations) |
| External IPv4 | one ephemeral address while the VM runs | $0.005/h ("Static and ephemeral IP addresses in use on standard VM instances"; one hour a month is free per account) | https://cloud.google.com/vpc/network-pricing , External IP address pricing. An ephemeral address is released, and no longer billed, when the VM stops or is deleted |
| Data out | results copied back: well under 1 GiB | $0: Premium Tier internet data transfer out from us-central1 to North America, Europe and Asia (excluding Korea and Indonesia) is free for the first 1 GiB a month, then $0.12/GiB; data in is free | https://cloud.google.com/vpc/network-pricing , Internet data transfer rates, Premium Tier |
| Image | Canonical Ubuntu 24.04 LTS (`ubuntu-os-cloud`, family `ubuntu-2404-lts-amd64`), the plain image | no image charge (Ubuntu Pro would add a per-GPU licence fee; this is not Ubuntu Pro) | https://cloud.google.com/compute/docs/images/os-details ; Ubuntu Pro GPU licence rates on the accelerator-optimized page above |
| Network, firewall rule | one VPC network, one subnet, one ingress rule for SSH | $0 (VPC firewall rules are Cloud NGFW Essentials, "offered at no cost") | https://cloud.google.com/firewall/pricing |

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

**Cost:** $0.7068 + $0.0137 + $0.005 = **$0.7255/h** all in. About 2.5 h x $0.7255 = **about $1.81**. Google Cloud
itself deletes the VM, and its auto-delete boot disk with it, 4 h after the VM started running (`--max-run-duration=4h`
with `--instance-termination-action=DELETE`; "automatic termination can take up to 30 seconds longer"): 4 x $0.7255 =
**$2.90** for the worst case of one session. Two sessions (one failed and repeated) cost at most $5.80. The $10 cap
leaves room for both.

**Safeguards (D-25):**
1. **Cloud-side hard cap (the one that ends billing):** the VM is created with `--max-run-duration=4h
   --instance-termination-action=DELETE` (supported for standard, on-demand VMs: "Otherwise (default), the
   `--instance-termination-action` flag is required"; https://cloud.google.com/compute/docs/instances/limit-vm-runtime).
   Compute Engine deletes the VM 4 h after it entered RUNNING, and `--boot-disk-auto-delete` ("Automatically delete
   boot disks when their instances are deleted") takes the disk with it. A reboot from inside the VM (step 1) keeps
   the termination time ("if you reset or reboot the VM, then the VM keeps its allocated resources and its
   termination timestamp doesn't change"); a stop removes it and a restart sets a new one, which is why the VM is
   never stopped and restarted during the session, and why it is created with `--no-restart-on-failure`.
2. **Host maintenance:** GPU VMs cannot live-migrate ("Instances with attached GPUs" terminate during host events;
   https://cloud.google.com/compute/docs/instances/host-maintenance-overview), so the VM is created with
   `--maintenance-policy=TERMINATE`. With `--no-restart-on-failure`, a host event leaves it stopped instead of
   restarting it with a fresh 4 h; only its disk is then billed, until step 7 deletes it.
3. **In-VM backstop:** `00-safeguard.sh` writes an absolute deadline (240 min after you first log in, so after the
   cloud cap) to `/var/lib/gcs-runbook/deadline` and arms an OS power-off at it. Re-run after the reboot in step 1, it
   re-arms to the same deadline; it never moves the deadline later. **On Google Cloud an OS power-off only STOPS the
   VM** ("To stop the compute instance from within its guest OS ... sudo shutdown -h now";
   https://cloud.google.com/compute/docs/instances/stop-start-instance): GPU and vCPU billing ends and the ephemeral
   IP is released, but "you continue to incur charges for any disks ... that remain attached". The stopped VM's
   100 GiB disk costs $0.0137/h (about $0.33 a day, about $10 a month) until it is deleted. This backstop matters only
   if the cloud cap was not set; step 7 deletes the VM either way.
4. **Budget alerts:** a $5 Cloud Billing budget on the project with e-mail alerts at 50%, 80% and 100%. It is an
   alerts-only budget: it "doesn't automatically cap Google Cloud ... usage or spending"
   (https://cloud.google.com/billing/docs/how-to/budgets). Spend-cap budgets exist but not for Compute Engine (eligible:
   Gemini API, Agent Platform/Vertex AI, Cloud Run, Cloud Run functions;
   https://cloud.google.com/billing/docs/how-to/budgets-spend-caps), and they do not stop persistent resources anyway.
5. `05-workloads.sh` refuses to start unless an auto-shutdown is scheduled, and step 8 checks the step-0 evidence.
6. Right after launch, the laptop check below confirms the cap is set (`DELETE`, `14400` s, `TERMINATE`); if not,
   delete the VM at once and launch again.

**Other providers checked (history and fallback; not the plan):**

| Provider, type | GPU | On-demand $/h | Source | Status |
| --- | --- | --- | --- | --- |
| AWS `g6.xlarge`, us-east-1 | L4 24 GB | 0.8048 | AWS public price list for us-east-1 Linux on-demand, publication date 2026-12-03, fetched 2026-12-06: https://b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/US%20East%20(N.%20Virginia)/Linux/index.json | The D-16 plan (all in $0.8208/h, $2.05 planned, $3.28 cap), superseded by D-25 on 2026-12-08. Its launch and teardown steps are in this file's history (commit 9cdebfe). A session there needs a new decision and the owner's go; the landing tool accepts only the D-25 session |
| AWS `g4dn.xlarge`, us-east-1 | T4 16 GB | 0.526 | same AWS price list | T4: no simulated node is a T4 |
| Azure `NC4as_T4_v3` | T4 16 GB | 0.526 | https://instances.vantage.sh/azure/vm/nc4ast4-v3 (aggregator, region not stated, fetched 2026-12-06) | T4, and the price needs confirming per region |
| Lambda 1x A10 | A10 24 GB | 1.29 | https://lambda.com/pricing (fetched 2026-12-06) | Dearest, and its images ship the driver stack preinstalled, which defeats installing it by hand |

## Before the session (laptop and console, no money spent)

1. **The owner's go** for this GCP session, recorded in RUN-STATE.md (workspace rule: paid GPU time needs the go each
   time). The go of 2026-12-06 was for one AWS session and is superseded.
2. **Pre-run review (L-9):** a fresh reviewer reads `versions.env`, the scripts and this README against the vendors'
   current docs before any money is spent.
3. **A paid Cloud Billing account.** While a billing account is a Free Trial account "you can't ... Add GPUs to your
   VM instances ... Request a quota increase" (https://cloud.google.com/free/docs/free-cloud-features). Upgrade it to
   a paid billing account first (console: Billing, then the upgrade button on the Free Trial banner or the account
   overview). After the upgrade, "Your remaining credit is available for use on products and services covered by the
   Free Trial, but they must be consumed within the original 90 days period from your sign-up date", and "Your payment
   method is charged for any usage that exceeds your remaining credit". Whether the remaining credit pays for this GPU
   VM is not stated there: **owner to confirm** on the billing report after the session. Plan as if it is paid in cash.
4. **A project and the Compute Engine API:** pick or create a project for this run only, then on the laptop
   `gcloud config set project <project-id>` and `gcloud services enable compute.googleapis.com`.
5. **GPU quota** (IAM and admin, Quotas and system limits; https://cloud.google.com/compute/resource-usage#gpu_quota):
   request **"GPUs (all regions)"** (the global GPU quota; the console's metric name for it is GPUS_ALL_REGIONS,
   **owner to confirm** the exact name shown) of at least 1, and the standard L4 quota **`GPU_FAMILY:NVIDIA_L4`** in
   **us-central1** of at least 1 (not the `COMMITTED_`, `PREEMPTIBLE_` or `_VWS_` ones). G2 needs no CPU quota ("To
   create ... G2 VMs, you only need to have the required ... L4 GPU quotas"). Free, but it can take hours to days, and
   "If your project has an established billing history, it will receive quota automatically after you submit the
   request" (https://cloud.google.com/compute/docs/gpus/create-vm-with-gpus). Do it first.
6. **Budget alert:** Billing, Budgets and alerts, Create budget: scope this project, amount $5, threshold rules 50%,
   80% and 100% of actual spend (the defaults are 50%, 90% and 100%: change 90 to 80), e-mail to billing admins. Under
   Savings, leave credits out of the calculation if you want the alerts to track gross spend while credit remains.
7. **gcloud on the laptop** (`gcloud auth login`, the project set as above). Its credentials stay on the laptop: the
   VM is created with no service account (`--no-service-account --no-scopes`), so no cloud credential exists on it.
   Never copy gcloud credentials, GitHub tokens or a `.env` to it.
8. **A network that only your IP can reach.** The `default` network's pre-populated `default-allow-ssh` rule allows
   SSH from 0.0.0.0/0 (https://cloud.google.com/firewall/docs/firewalls), so the VM gets its own network instead:
   ```
   MYIP=$(curl -fsS https://ifconfig.me)   # your public IPv4; check it looks right
   gcloud compute networks create gcs-n51-net --subnet-mode=custom
   gcloud compute networks subnets create gcs-n51-subnet --network=gcs-n51-net --region=us-central1 --range=10.10.0.0/24
   gcloud compute firewall-rules create gcs-n51-ssh --network=gcs-n51-net --direction=INGRESS --action=ALLOW \
     --rules=tcp:22 --source-ranges="$MYIP/32" --target-tags=gcs-n51
   ```
   Nothing else is opened: the DCGM exporter and vLLM listen on 127.0.0.1 only. If your IP changes mid-session,
   `gcloud compute firewall-rules update gcs-n51-ssh --source-ranges=<new-ip>/32`.

## Launch

G2 (L4) machines are offered in us-central1-a, us-central1-b and us-central1-c, not us-central1-f
(https://cloud.google.com/compute/docs/gpus/gpu-regions-zones). Zones differ in how much L4 capacity they have on the
day: if creation fails for lack of resources, try the next zone (and use that zone in every command below).

The gcloud way (laptop, your own credentials):

```
gcloud compute instances create gcs-n51 \
  --zone=us-central1-a \
  --machine-type=g2-standard-4 \
  --provisioning-model=STANDARD \
  --maintenance-policy=TERMINATE --no-restart-on-failure \
  --max-run-duration=4h --instance-termination-action=DELETE \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=100GB --boot-disk-type=pd-balanced --boot-disk-auto-delete \
  --network=gcs-n51-net --subnet=gcs-n51-subnet --tags=gcs-n51 \
  --no-service-account --no-scopes
```

What the flags do (each from the `gcloud compute instances create` reference,
https://cloud.google.com/sdk/gcloud/reference/compute/instances/create, last updated 2026-11-10):
- `--machine-type=g2-standard-4`: the L4 comes with the machine type, so there is no `--accelerator` flag.
- `--provisioning-model=STANDARD`: on demand, the default ("full control over your VM instances' runtime"), not Spot.
- `--maintenance-policy=TERMINATE`: required for GPU VMs (no live migration); Google's G2 example uses it too
  (https://cloud.google.com/compute/docs/gpus/create-gpu-vm-g-series). `--no-restart-on-failure`: a VM that Compute
  Engine stops stays stopped instead of coming back with a fresh 4 h.
- `--max-run-duration=4h --instance-termination-action=DELETE`: the cloud-side cap (safeguard 1). Format "the number
  of days, hours, minutes, and seconds followed by d, h, m, and s"; DELETE "Permanently delete the VM".
- `--image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud`: the plain Canonical Ubuntu 24.04 LTS image,
  not a Deep Learning VM image (which ships the driver, and which G2 cannot boot from anyway: "You can't use Deep
  Learning VM Images as boot disks for instances that use the G2 machine type").
- `--boot-disk-size=100GB --boot-disk-type=pd-balanced --boot-disk-auto-delete`: auto-delete is the default; it is
  written out so nobody turns it off.
- No `--shielded-secure-boot`: "On Shielded VM instances, Secure Boot is not enabled by default". The Ubuntu image is
  a Shielded VM image, so vTPM and integrity monitoring are on, and that is fine; Secure Boot must stay off, because
  the driver's DKMS kernel module is unsigned and Secure Boot VMs "require all kernel modules to have a trusted
  certificate signature" (https://cloud.google.com/compute/docs/gpus/install-drivers-gpu). `01-driver.sh` stops if it
  finds Secure Boot on.
- No `--network-interface nic-type=GVNIC`: gVNIC is required on G2 only for 50 to 100 Gbps networking, Arm or
  Confidential VMs (https://cloud.google.com/compute/docs/networking/using-gvnic); g2-standard-4 tops out at 10 Gbps,
  so the image's default interface is kept.
- The L4 pins hold on Google's own support table: G2 (L4) needs driver branch R580 or later (Linux 580.95.05 or later)
  and CUDA 13.0 or later (https://cloud.google.com/compute/docs/gpus/install-drivers-gpu); the runbook pins driver
  620.70.10 and CUDA 13.5.

The console way: Compute Engine, VM instances, Create instance. Name `gcs-n51`; region us-central1, zone
us-central1-a (or -b, -c). Machine configuration: GPUs, GPU type NVIDIA L4, 1 GPU, machine type `g2-standard-4`. OS
and storage: Change, Public images, Ubuntu, Ubuntu 24.04 LTS x86/64 (not Ubuntu Pro, not a Deep Learning image),
Balanced persistent disk, 100 GB, the disk deleted with the instance. Networking: network `gcs-n51-net`, subnet
`gcs-n51-subnet`, network tag `gcs-n51`, an ephemeral external IPv4. Security: no service account; Shielded VM with
Secure Boot left unticked. Advanced, availability policies: VM provisioning model Standard; on host maintenance
terminate the VM; automatic restart off; expand "VM provisioning model advanced settings", select "Set a time limit
for the VM", time limit type By hours, 4, and in the "On VM termination" list select **Delete** (the default is Stop,
which would leave the disk billed). Create. (The time-limit labels are quoted from limit-vm-runtime above; the other
console labels are **owner to confirm** on the day: the console changes more often than the flags.)

**Check the cap is set** (laptop, straight after creating it):

```
gcloud compute instances describe gcs-n51 --zone=us-central1-a \
  --format="yaml(creationTimestamp,status,scheduling,shieldedInstanceConfig,resourceStatus.scheduling.terminationTimestamp)"
```
Expected: `scheduling` shows `automaticRestart: false`, `instanceTerminationAction: DELETE`,
`maxRunDuration: seconds: '14400'`, `onHostMaintenance: TERMINATE`, `provisioningModel: STANDARD`;
`shieldedInstanceConfig` shows `enableSecureBoot: false`; `resourceStatus.scheduling.terminationTimestamp` is about
4 h after `creationTimestamp` (field names from https://cloud.google.com/compute/docs/reference/rest/v1/instances). If
any differs, delete the VM now (step 7) and launch again.

`creationTimestamp` is the launch time for step 8 (it is printed with a time-zone offset, which step 8 accepts as it
is). Keep it.

## Copy the repo to the VM (laptop)

No push needed: copy the committed tree. The first `gcloud compute ssh` or `scp` makes an SSH key for you and adds
its public half to the project's metadata (https://cloud.google.com/sdk/gcloud/reference/compute/ssh); you log in
as your laptop user name.

```
ZONE=us-central1-a VM=gcs-n51
SRC="$(mktemp -d)/gcs-src.tgz"
git archive --format=tar.gz -o "$SRC" HEAD
gcloud compute scp --zone=$ZONE "$SRC" $VM:gcs-src.tgz
gcloud compute ssh $VM --zone=$ZONE --command="mkdir -p gcs && tar -xzf gcs-src.tgz -C gcs && echo $(git rev-parse HEAD) > gcs/CODE_SHA"
gcloud compute ssh $VM --zone=$ZONE
cd gcs
```
(Plain `ssh` to the VM's external IP works too once a key is in the metadata; the firewall rule lets only your IP in.)

## Step 0: the auto-shutdown (first thing, and again after every reboot)

```
sudo bash runbook/00-safeguard.sh
```
This is the in-VM backstop under the cloud-side cap (safeguard 3): on Google Cloud the power-off it arms only stops
the VM, so the disk stays billed until step 7 deletes it. The script says so each time it arms.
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

If the script stops on "Secure Boot is enabled", the VM was created with Secure Boot on: delete it (step 7) and launch
again without `--shielded-secure-boot` (Launch).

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
screen). The values are the D-25 session; step 8 checks them, so a session elsewhere lands as not passing.

```
tmux new -s gcs          # if the connection drops: ssh back in, then  tmux attach -t gcs
cd ~/gcs
export GCS_PROVIDER=gcp GCS_INSTANCE_TYPE=g2-standard-4 GCS_REGION=us-central1 GCS_HOURLY_USD=0.7068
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

Pack the run folder and the step-0 evidence into one archive on the VM, copy that one file into a **fresh, empty
folder** on the laptop, and do not unpack it: nothing from the VM is trusted until step 8 has checked it (the landing
tool reads the archive itself).
```
gcloud compute ssh $VM --zone=$ZONE --command='cd gcs/results/real-vm && ls -d realvm-* && tar -czf ~/session.tgz realvm-* -C ~ step0-safeguard.txt'
IN=$(mktemp -d)
gcloud compute scp --zone=$ZONE $VM:session.tgz "$IN/"
ls -A "$IN"
```
Expected: the `ls -d` on the VM lists exactly one `realvm-gcp-g2-standard-4-<time>` folder (if a retried step 5 left
two, name the one to land in place of `realvm-*`), and the laptop folder holds `session.tgz`. Copying the folder
itself (`gcloud compute scp --recurse`) works too; step 8 takes a folder, a `.tgz` or a `.zip`. The fresh comparison
check (`python -m gcs.realvm compare --run ... --check`) is part of step 8.

## Step 7: teardown (laptop)

```
gcloud compute instances delete gcs-n51 --zone=$ZONE --delete-disks=all --quiet
date -u +%Y-%m-%dT%H:%M:%SZ     # the deletion time: END for step 8
gcloud compute instances list
gcloud compute disks list
gcloud compute addresses list
gcloud compute snapshots list
gcloud compute images list --no-standard-images
gcloud compute firewall-rules delete gcs-n51-ssh --quiet
gcloud compute networks subnets delete gcs-n51-subnet --region=us-central1 --quiet
gcloud compute networks delete gcs-n51-net --quiet
```
- [ ] Results are on the laptop (step 6 done).
- [ ] The instance is deleted, not just stopped: `instances list` no longer shows `gcs-n51` (a stopped VM shows as
      `TERMINATED` and still bills its disk). `--delete-disks=all` deletes the disk whatever its auto-delete flag says.
- [ ] `disks list`, `addresses list` (static IPs: this runbook reserves none), `snapshots list` and
      `images list --no-standard-images` show nothing from this session.
- [ ] The firewall rule, subnet and network are deleted (the network last; it cannot go while the rule or subnet
      exists).
- [ ] Note the deletion time. If the cloud cap deleted the VM first, `instances delete` says it was not found; read
      the deletion time from
      `gcloud compute operations list --filter="targetLink~instances/gcs-n51" --format="table(operationType,status,insertTime,endTime)"`
      (that the automatic deletion is listed there is **owner to confirm**; the project's activity log shows it too).
- [ ] The next day: Billing, Reports, this project, grouped by SKU: the G2 and disk charges match the hours x price.

## Step 8: record it (laptop)

The launch time is the `creationTimestamp` from the launch check, the end the deletion time from step 7:
```
make land-vm DIR="$IN/session.tgz" START=2026-12-09T06:03:12.000-08:00 END=2026-12-09T16:20:00Z
```
The tool treats the archive (or folder) as untrusted (it refuses symlinks, absolute paths, `..`, special files,
oversize content and any other layout, and never runs anything in it), checks the session against everything the
GC-05 contract test and this runbook read (the D-17 pins, vectorAdd's success output, the renamed ratio and byte DCGM
metrics, the synthetic workloads, `gcp` / `g2-standard-4` / `us-central1` at $0.7068/h, the session times, and the
step-0 auto-shutdown evidence), and prints `PASS` or every problem it found. A passing session lands in
`results/real-vm/<run_id>/`. A failed or partial one still lands, labelled, in `results/real-vm/not-passing/<run_id>/`
(published pass or fail). It never overwrites a session: the same results again change nothing, different results
under the same run id are refused.

It then prints the session cost (hours x $0.7255/h: the D-25 price plus disk and IPv4) against the plan (about
$1.81), the one-session cap ($2.90) and this repo's $10 cap, with a loud warning to check the Google Cloud console if
the cost is over the plan or there is no deletion time (leave END out and it says so). It drafts the compute-log row
and the exact next commands. It commits nothing and edits no file outside `results/real-vm/`:
the row is not committed.

Then, by hand:
- Append the printed row to `docs/compute-log.md` (date, `GCP g2-standard-4 us-central1`, `1x NVIDIA L4`, hours, cost
  in USD, what ran, the run id; the contract test allows 5% or $0.05 around hours x the hourly price in run.json).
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
