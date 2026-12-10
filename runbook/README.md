# Real-VM runbook: one rented GPU, set up by hand

Everything else in this repo runs on SIMULATED GPUs on a laptop. This runbook is the one real machine: a rented
1-GPU Ubuntu 24.04 VM on Google Cloud Compute Engine where the NVIDIA driver, the CUDA toolkit, the NVIDIA Container
Toolkit and the DCGM exporter are installed by hand. Then one synthetic training job and one inference service run
while the exporter is scraped once a second, and the captured metrics are compared with what the simulated exporter
(`gcs.simgpu`) predicts for the same two jobs.

- **Status:** written and tested on a laptop with no GPU (every script's `--dry-run`, the checks against fake tools),
  then run once on real hardware: the runbook as it was at 27a9580, plus the hand fix disclosed below, ran in the
  third paid session (2026-12-10, us-central1-a, owner's go of 2026-12-10T03:30Z) and landed
  `results/real-vm/realvm-gcp-g2-standard-4-20261210T084152Z` (`make land-vm`: PASS). Step 1 failed on the day's image
  kernel and was fixed in the session without a review (Failures and fixes, below). Step 1a and step 1's kernel check
  (d9425d3, D-28) came after that session and have not yet run on a VM. Neither have the minors that followed the
  verifier (6b0dd38, m1 to m4): step 1a's stricter `GRUB_DISABLE_SUBMENU` parsing, its check that the pinned entry
  sits inside the `Advanced options for Ubuntu` submenu, and the boot-id check after each reboot that needs a saved
  boot id. All of them are tested on the laptop only; another session needs a fresh review first.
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
| Step 1a pinned kernel + reboot + step 0 | 10 |
| Step 1 driver + reboot + verify | 20 |
| Step 2 CUDA toolkit + samples | 20 |
| Step 3 Docker + container toolkit | 10 |
| Step 4 DCGM exporter | 5 |
| Step 5 prepare (uv, image pulls: vLLM is the big one, model) | 20 |
| Step 5 measured session (2 + 8 + 1 + about 2 + 8 + 1 min) | 22 |
| Step 6 copy back, step 7 teardown | 10 |
| Total | about 2 h 10 min, budget 2.5 h |

**Cost:** $0.7068 + $0.0137 + $0.005 = **$0.7255/h** all in. About 2.5 h x $0.7255 = **about $1.81**. Google Cloud
itself deletes the VM, and its auto-delete boot disk with it, 4 h after the VM started running (`--max-run-duration=4h`
with `--instance-termination-action=DELETE`; "automatic termination can take up to 30 seconds longer"): 4 x $0.7255 =
**$2.90** for the worst case of one session. Two sessions (one failed and repeated) cost at most $5.80. The $10 cap
leaves room for both.

**Fallback regions (D-27, engineering manager, 2026-12-08):** us-central1 first. If all three of its G2 zones are out
of capacity (on 2026-12-08 every one returned `ZONE_RESOURCE_POOL_EXHAUSTED`), the next region in this order, each
costed at its own price. Prices read from Google's pricing pages on 2026-12-08 (fetched 2026-12-08): g2-standard-4
from https://cloud.google.com/products/compute/pricing/accelerator-optimized (the region list on that page), the
disk from the same page's "Disk pricing" table for that region ($/GiB-month; Google bills a month as 730 h), and the
external IPv4 at $0.005/h, one price for every region (https://cloud.google.com/vpc/network-pricing). Zones are those
that offer g2-standard-4 (read-only `gcloud compute machine-types list` check, 2026-12-08).

| Order | Region | Zones | g2-standard-4 listed | Used | pd-balanced 100 GiB | All in | Plan 2.5 h | 4 h cap |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 (the plan) | us-central1 (Iowa) | a, b, c | $0.706832276/h | 0.7068 | $0.10/GiB-month = $0.0137/h | $0.7255/h | $1.81 | $2.90 |
| 2 | us-east4 (Northern Virginia) | a, c | $0.704517824/h | 0.7045 | $0.11/GiB-month = $0.0151/h | $0.7246/h | $1.81 | $2.90 |
| 3 | us-east1 (South Carolina) | b, c, d | $0.706832276/h | 0.7068 | $0.10/GiB-month = $0.0137/h | $0.7255/h | $1.81 | $2.90 |
| 4 | us-west1 (Oregon) | a, b, c | $0.706832276/h | 0.7068 | $0.10/GiB-month = $0.0137/h | $0.7255/h | $1.81 | $2.90 |

The worst case of one session is $2.90 in every listed region, so two sessions (one failed and repeated) still cost
at most $5.80, and three $8.70, inside the $10 (a paid session with no landing is logged and counted the same way,
step 7). us-west4 also offers G2 but at $0.79610514/h, so it is not on the list. Google's zone table shows G2 in
us-east1-b and -c and us-west1-a and -b only; the machine-types check also lists us-east1-d and us-west1-c, which
the landing tool accepts because a VM can only be created where the machine type is offered.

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
   delete the VM at once and launch again. It saves gcloud's own record of the VM (`launch-check.yaml`), and step 8
   lands a session as not passing without it or if it differs from the plan (D-26).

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
   VM instances ... Request a quota increase" (https://cloud.google.com/free/docs/free-cloud-features, last updated
   2026-12-04, fetched 2026-12-08). Upgrade it to a paid billing account first: open the console's **Welcome page**,
   click **Activate** in its toolbar, then **Activate** again in the confirmation dialog (same page; if there is no
   Activate button, check that the account is a Free Trial account and that you are its Billing Account
   Administrator). After the upgrade, "Your remaining credit is available for use on products and services covered by the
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
   MYIP=$(curl -4 -fsS https://ifconfig.me)   # your public IPv4 (-4: a /32 rule needs IPv4); check it looks right
   gcloud compute networks create gcs-n51-net --subnet-mode=custom
   gcloud compute networks subnets create gcs-n51-subnet --network=gcs-n51-net --region=us-central1 --range=10.10.0.0/24
   gcloud compute firewall-rules create gcs-n51-ssh --network=gcs-n51-net --direction=INGRESS --action=ALLOW \
     --rules=tcp:22 --source-ranges="$MYIP/32" --target-tags=gcs-n51
   ```
   The subnet is regional. Only if us-central1 has no capacity (Launch, "Fallback region"), add one subnet in the
   fallback region on the same network, each with its own range (subnets on one network cannot overlap); the
   firewall rule is network-wide (it targets the tag), so it covers the new subnet too:
   ```
   gcloud compute networks subnets create gcs-n51-subnet-us-east4 --network=gcs-n51-net --region=us-east4 --range=10.10.1.0/24
   gcloud compute networks subnets create gcs-n51-subnet-us-east1 --network=gcs-n51-net --region=us-east1 --range=10.10.2.0/24
   gcloud compute networks subnets create gcs-n51-subnet-us-west1 --network=gcs-n51-net --region=us-west1 --range=10.10.3.0/24
   ```
   Nothing else is opened: the DCGM exporter and vLLM listen on 127.0.0.1 only. If your IP changes mid-session,
   `gcloud compute firewall-rules update gcs-n51-ssh --source-ranges=<new-ip>/32` (the retry checks the rule at its
   start and at `CREATED`: Retry for capacity, "The firewall rule").
   Leave the `default` network alone: this VM does not use it. Optional, the owner's choice: its `default-allow-ssh`
   rule is open to 0.0.0.0/0 for any other VM on that network, and if the project has no other use for it,
   `gcloud compute firewall-rules delete default-allow-ssh` removes it.

## Launch

**Keep one terminal.** Set these once, here, and run Launch and steps 6 to 8 in the **same shell**: every later
command uses them. `ZONE`, `VM`, `REGION`, `SUBNET` and `KEY_EXP` (the session's one ssh key expiry, 8 h ahead, for
every `gcloud compute ssh` and `scp`) are also written once to `~/gcs-n51-session.env` on the
laptop (not in `$IN`: the landing tool refuses any extra file there), with `IN` too; after every new shell, run
`source ~/gcs-n51-session.env` (every laptop command from the copy on starts with it). Never make a new `IN`: it holds
the launch record.

```
gcloud components update      # the gcloud CLI current before the launch (if it came from a package manager, update it there)
ZONE=us-central1-a VM=gcs-n51 REGION=us-central1 SUBNET=gcs-n51-subnet
KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"   # once per session (macOS BSD date); every ssh and scp passes it
IN="$(mktemp -d)"; echo "$IN"   # a fresh, empty folder: the launch record now, the results in step 6 (if RUN-STATE records a durable IN for this session, use that instead)
printf 'ZONE=%s\nVM=%s\nREGION=%s\nSUBNET=%s\nKEY_EXP=%s\nIN=%s\n' "$ZONE" "$VM" "$REGION" "$SUBNET" "$KEY_EXP" "$IN" > ~/gcs-n51-session.env
```

G2 (L4) machines are offered in us-central1-a, us-central1-b and us-central1-c, not us-central1-f
(https://cloud.google.com/compute/docs/regions-zones/gpu-regions-zones, last updated 2026-12-03, fetched 2026-12-08).
Zones differ in how much L4 capacity they have on the day: if creation fails for lack of resources, set `ZONE` to the
next zone and run the command again.

**Fallback region (D-27):** if all three us-central1 zones fail for lack of resources (`ZONE_RESOURCE_POOL_EXHAUSTED`
or a stockout), move to the next region in the D-27 table above, in order: us-east4, then us-east1, then us-west1.
For that region:
0. Stop any create retry in another zone or region first; `gcloud compute instances list --filter=name=gcs-n51` must
   list nothing before you create. (Two creates running at once could leave two paid VMs.) Killing a retry loop does
   not cancel an insert already sent to the server, so all three must hold:
   `pgrep -fl "compute instances [c]reate"` prints nothing (the `[c]` keeps the pattern from matching a command line
   that contains it, such as a `bash -c` running this check);
   `gcloud compute operations list --filter="operationType=insert AND status!=DONE"` lists nothing;
   `gcloud compute instances list --filter=name=gcs-n51` lists 0 items (an empty list may also print a harmless
   "filter keys were not present" warning). If a VM from the retry exists, it is the session: do not launch a fallback.
1. Set its values, in the same shell, and write them to the session file again (the region and the zone from the D-27
   table, the next zone if that one is out too; the range from Before the session, item 8: us-east4 `10.10.1.0/24`,
   us-east1 `10.10.2.0/24`, us-west1 `10.10.3.0/24`):
   ```
   VM=gcs-n51 REGION=us-east4 ZONE=us-east4-a RANGE=10.10.1.0/24
   SUBNET=gcs-n51-subnet-$REGION
   printf 'ZONE=%s\nVM=%s\nREGION=%s\nSUBNET=%s\nRANGE=%s\nKEY_EXP=%s\nIN=%s\n' "$ZONE" "$VM" "$REGION" "$SUBNET" "$RANGE" "$KEY_EXP" "$IN" > ~/gcs-n51-session.env
   ```
2. Check its L4 quota (quotas are per region; read-only):
   `gcloud compute regions describe $REGION --flatten=quotas --format="csv[no-heading](quotas.metric,quotas.limit,quotas.usage)" | grep '^NVIDIA_L4_GPUS,'`.
   Expected: `NVIDIA_L4_GPUS,1.0,0.0`; the second field must be at least 1 (else request it as in "Before the
   session", item 5).
3. Create its subnet (Before the session, item 8), unless you made it earlier:
   `gcloud compute networks subnets create gcs-n51-subnet-$REGION --network=gcs-n51-net --region=$REGION --range=$RANGE`.
4. Run the create command below unchanged.
5. In step 5, set `REGION` on the VM to the region you launched in; the case block there exports that region's
   values, and the script refuses a region that is not the VM's. Step 8 then costs the session at that region's
   price and checks the zone, the region and the price agree. Nothing else changes: the cap, the image and the
   checks are the same in every region.

Run read-only on 2026-12-09 (L-18): step 0 gave `Listed 0 items.` and step 2 gave `NVIDIA_L4_GPUS,1.0,0.0` in
us-east4, us-east1 and us-west1.

**The clock:** Google Cloud deletes the VM, and the results still on it, 4 h after it started. If 3 h 30 min have
passed since launch, do step 6 now, whatever step you are on.

The gcloud way is the one to use (laptop, your own credentials); the console way below is a fallback:

```
gcloud compute instances create $VM \
  --zone=$ZONE \
  --machine-type=g2-standard-4 \
  --provisioning-model=STANDARD \
  --maintenance-policy=TERMINATE --no-restart-on-failure \
  --max-run-duration=4h --instance-termination-action=DELETE \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=100GB --boot-disk-type=pd-balanced --boot-disk-auto-delete \
  --network=gcs-n51-net --subnet=$SUBNET --tags=gcs-n51 \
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
  of days, hours, minutes, and seconds followed by d, h, m, and s"; DELETE "Permanently delete the VM". A duration,
  not `--termination-time`: it counts from the moment the VM enters RUNNING, so it is the same 4 h window as the
  in-VM deadline, and there is no hand-typed RFC 3339 time to get wrong (`--termination-time` sets the termination
  timestamp "to your specified time"; https://cloud.google.com/compute/docs/instances/limit-vm-runtime, last updated
  2026-12-03, fetched 2026-12-08).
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
- No backup: the gcloud command attaches no snapshot schedule or backup plan. The project's default backup setting
  only "specifies which method is preselected by default when you create an instance in the Google Cloud console"
  (https://cloud.google.com/compute/docs/disks/default-backup, last updated 2026-12-03, fetched 2026-12-08).
- The L4 pins hold on Google's own support table: G2 (L4) needs driver branch R580 or later (Linux 580.95.05 or later)
  and CUDA 13.0 or later (https://cloud.google.com/compute/docs/gpus/install-drivers-gpu); the runbook pins driver
  620.70.10 and CUDA 13.5.

The console way (fallback only): Compute Engine, VM instances, Create instance. Name `gcs-n51`; region us-central1,
zone us-central1-a (or -b, -c), or in a D-27 fallback region that region and its zone from the D-27 table.
Machine configuration: GPUs, GPU type NVIDIA L4, 1 GPU, machine type `g2-standard-4`.
OS and storage: Change, Public images, Ubuntu, Ubuntu 24.04 LTS x86/64 (not Ubuntu Pro, not a Deep Learning image),
Balanced persistent disk, 100 GB, the disk deleted with the instance. **Data protection: in "Back up your data",
select "No backups".** The console preselects the project's default backup setting, which for a project that never
set one is a snapshot schedule (`default-schedule-1`: daily snapshots kept up to 14 days, billed as snapshot
storage) or a backup plan (https://cloud.google.com/compute/docs/disks/default-backup, fetched 2026-12-08); step 7
deletes any snapshot or schedule a console launch left. Networking: network `gcs-n51-net`, subnet `gcs-n51-subnet`
(in a D-27 fallback region, `gcs-n51-subnet-<region>`), network tag `gcs-n51`, an ephemeral external IPv4.
Security: no service account; Shielded VM with Secure Boot left unticked. Advanced, availability policies: VM provisioning model Standard; on host maintenance terminate the VM;
automatic restart off; expand "VM provisioning model advanced settings", select "Set a time limit for the VM", time
limit type By hours, 4, and in the "On VM termination" list select **Delete** (the default is Stop, which would leave
the disk billed). Create. (The time-limit labels are quoted from limit-vm-runtime above and the backup labels from
default-backup; the other console labels are **owner to confirm** on the day: the console changes more often than
the flags.)

**Check the cap is set** (laptop, straight after creating it). This also saves the cloud's own record of the VM into
`$IN`, which step 8 checks (D-26):

```
gcloud compute instances describe $VM --zone=$ZONE \
  --format="yaml(creationTimestamp,machineType,zone,status,scheduling.automaticRestart,scheduling.instanceTerminationAction,scheduling.maxRunDuration,scheduling.onHostMaintenance,scheduling.provisioningModel,shieldedInstanceConfig.enableSecureBoot,resourceStatus.scheduling.terminationTimestamp)" \
  | tee "$IN/launch-check.yaml"
```
Expected: `machineType` ends in `/machineTypes/g2-standard-4`; `zone` ends in `/zones/$ZONE` (us-central1-a, or the
fallback zone);
`scheduling` shows `automaticRestart: false`, `instanceTerminationAction: DELETE`, `maxRunDuration:` with
`seconds: '14400'`, `onHostMaintenance: TERMINATE`, `provisioningModel: STANDARD`; `shieldedInstanceConfig` shows
`enableSecureBoot: false`; `resourceStatus.scheduling.terminationTimestamp` is about 4 h after `creationTimestamp`
(field names from https://cloud.google.com/compute/docs/reference/rest/v1/instances). If any differs, delete the VM
now (step 7) and launch again. Leave `launch-check.yaml` as gcloud wrote it: the URLs in it carry the project id, so
step 8 lands only the checked fields (`launch-check.json`, names only) and never the file itself.

`creationTimestamp` is the launch time, START for step 8 (it is printed with a time-zone offset, which step 8 accepts
as it is).

## Retry for capacity (laptop, unattended)

When no D-27 zone has capacity, the retry is this script, never a hand-made loop (L-19: the first session's VM was
created by such a loop at 21:54Z on 2026-12-08, nobody acted on it, and the 4 h cap deleted it unused, about $2.90).
It needs the owner's go for one session, recorded in RUN-STATE under an "Owner's go" heading that carries the go's
UTC time as `YYYY-MM-DDTHH:MMZ`. Run it on the laptop, with bash, from the repo root, after Before the session is done
(all four subnets made), as a background task of the orchestrating session (`run_in_background`): the task's
completion is the orchestrator's `CREATED` signal (L-20). One line, for one Bash call (it makes the fresh, empty,
durable `IN` and prints it: record it in RUN-STATE; the `cd` is this laptop's clone, change it for another):
```
cd ~/"AI Inference/gpu-cluster-scheduler" && IN=~/gcs-n51-in-$(date -u +%Y%m%dT%H%M%SZ) && mkdir "$IN" && echo "IN=$IN" && caffeinate -is bash runbook/retry-create.sh --in "$IN" --every 15 --hours 8 --guard 20
```
Usage: `bash runbook/retry-create.sh --in DIR [--every MIN] [--hours H] [--guard MIN] [--new-go YYYY-MM-DDTHH:MMZ]`
(defaults 15, 8, 20). `caffeinate -is` keeps the laptop awake while the retry runs; the watchdog and the guard run
under their own `caffeinate -is`, and after `GUARD-RELEASED` the session watch does (below) until step 7 ends it or
the VM is gone: the orchestrating session can end or idle, and pmset sleeps the laptop after 30 min idle on AC, so
something must hold the laptop awake for the whole session, not only while a script runs (L-22). `-s` holds off
sleep only on AC power and closing the lid sleeps a laptop anyway, so the laptop stays open and on power until step
7.
- **Test hooks are refused in a real run.** The scripts read `GCS_*` variables that shorten every wait and move
  every file (`GCS_MINUTE_S`, `GCS_RUN_STATE`, `GCS_RETRY_LOG` and the like); only the test suite sets them, with
  `GCS_TEST_HOOKS=1`. If any `GCS_*` variable is set without it, both scripts stop with exit 2 before any gcloud call
  and name the variables (never their values); with it, the retry names them on its first line of stderr.

- **Never stop the retry task** (no TaskStop, no kill, no closing the session) while it runs: a create may be in
  flight, and killing gcloud does not cancel an insert the server already has. If it was stopped anyway, run the
  three checks at once (Launch, Fallback region, step 0: `pgrep -fl "compute instances [c]reate"`, the pending
  inserts, `instances list --filter=name=gcs-n51`) and delete any `gcs-n51` by hand (step 7). The script itself:
  from the moment it sends a create it notes a TERM, HUP or INT instead of dying; it stops the create, runs the
  2-minute check below, and then either adopts a VM that landed (`CREATED-AFTER-ERROR`, the guard, `CREATED`) or
  prints `CREATE-INTERRUPTED <zone>` and the MAYBE gate and exits 1. Each create also has a 10-minute time-out
  (then the same check). Once a create has been sent, a TERM, HUP or INT at any other time (during a check, between
  zones, between rounds) runs the hidden-VM check once (instances list and pending inserts): a `gcs-n51` made since
  the first create is adopted (`CREATED-AFTER-ERROR`), any other one or a pending insert writes the MAYBE gate, and
  with neither it stops (exit 3) with the go unused.
- **The watchdog.** Before the lock, the firewall check and the first create, the script starts a copy of itself as
  its watchdog
  (`--watchdog-for <the retry's pid>`, internal) by a double fork: perl forks, the child calls setsid and execs
  `caffeinate -is bash runbook/retry-create.sh --watchdog-for ...`, the parent exits at once. The watchdog is thus in
  its own session and reparented to launchd at once, so neither a process-group kill of the background task nor a
  walk of the retry's children by ppid reaches it; its output goes to `~/gcs-n51-watchdog-<UTC stamp>.log` and the
  retry log names its pid (`WATCHDOG-LAUNCHED pid=<pid> log=<file>`). A kill before the lock leaves none, and a kill
  after it leaves a lock the watchdog removes. Before each create the retry writes `~/.gcs-n51-inflight` (kept from
  `CREATED` until the `CREATED` line is printed too). The watchdog waits while the retry's pid still runs
  `retry-create.sh` (never a reused pid of another program). If the retry's pid is gone without its own exit
  (SIGKILL, a killed task), the watchdog takes over (`WATCHDOG-TAKEOVER <zone>`): with the in-flight record
  it runs the 2-minute check itself (also when the retry was killed inside its own check), with no create in flight
  but one sent it runs the hidden-VM check, and then it adopts a VM that landed (the guard, and the `CREATED` line in
  its own log) or writes the MAYBE gate; it removes the dead retry's lock. Killed at `CREATED` after the guard was
  launched (before `GUARD-START`, or during the firewall re-check), the guard already has the VM: the watchdog waits
  for `GUARD-START`, checks that the session file names the guard, checks the firewall again (`FIREWALL-WARNING` if
  it no longer fits or the check is cut off) and prints the `CREATED` line in its own log (`WATCHDOG-HANDOVER` in the
  retry log). So if the retry's task ends with none of `CREATED`, `NO-CAPACITY` or `STOPPED`, read the watchdog log. A copy killed together with its watchdog (the laptop
  off) leaves `~/.gcs-n51-inflight` behind: the next start checks it before the lock, turns it into the MAYBE gate,
  says a VM may exist UNGUARDED and stops (exit 3) before any gcloud call; while the watchdog still checks it, the
  next start says so and touches nothing.
- **Do not run this repo's test suite while a real retry runs.** The suite starts fake `gcloud compute instances
  create` processes, and the real retry's `pgrep -f 'compute instances [c]reate'` sees them and stops with exit 3.
- **One session per go.** Any `CREATED` uses the owner's one-session go, whatever follows. `IDLE-DELETED` (about $0.26
  typical, about $0.75 at worst) is that session, wasted; a VM the guard cannot delete runs to the $2.90 cap whenever
  the guard cannot delete it. Log it with step 7's nolanding row, still run step 7's cleanup, and do not run the
  script again without a new go recorded in RUN-STATE. The same applies to any guard exit after CREATED. After the
  retry has sent a create, any `STOPPED` that says UNGUARDED or names a VM uses the go, and so does any stop that
  prints `MAYBE-GATE`. The script enforces both: at `CREATED` it writes `~/.gcs-n51-created` (the zone, the
  `creationTimestamp` and the go's time: always the newest "Owner's go" heading time in RUN-STATE), and on every stop
  after a create was sent that may have left a VM (a create error that is not a stockout, a time-out, a signal, a VM
  or a pending insert seen afterwards, an instances check that fails afterwards) it writes the same file with
  `CREATED=MAYBE` and a `WHY=` line and prints `MAYBE-GATE <zone>`. It refuses to start (exit 3) while that file
  exists. `--new-go <YYYY-MM-DDTHH:MMZ>` overrides only if it is the time of the newest "Owner's go" heading in
  RUN-STATE (no other stamp, not even an older go heading's) and that time is newer than the go in the file, so a
  second go later the same day can pass, and a used go can never be named again; an "Owner's go" heading without such
  a time stops the script. Never delete the file to get round it. A clean stockout in every zone (`NO-CAPACITY`) and a
  stop before any create was sent leave the go unused.
- **The retry.** Each round tries the 11 D-27 zones in this order: us-central1-a, us-central1-b, us-central1-c,
  us-east4-a, us-east4-c, us-east1-b, us-east1-c, us-east1-d, us-west1-a, us-west1-b, us-west1-c. Each try is the
  Launch create command above, unchanged (every cost-guard flag: `--max-run-duration=4h
  --instance-termination-action=DELETE`, `--maintenance-policy=TERMINATE --no-restart-on-failure`,
  `--boot-disk-auto-delete`, `--no-service-account --no-scopes`), with the zone's subnet: `gcs-n51-subnet` in
  us-central1, `gcs-n51-subnet-<region>` elsewhere. Rounds are `--every` minutes apart, for up to `--hours` hours.
- **The firewall rule.** `gcs-n51-ssh` lets in one /32: the laptop's public IPv4 when the rule was made. At the start
  the script compares the rule's source ranges with `curl -4 https://ifconfig.me` and stops (exit 3) before any create
  if they differ or cannot be read; it prints neither address. At `CREATED` it compares again and prints
  `FIREWALL-WARNING: ...` (before the `CREATED` line) if they no longer fit: ssh would fail and the guard would delete
  the VM at 20 min. Then update the rule straight away:
  ```
  gcloud compute firewall-rules update gcs-n51-ssh --source-ranges="$(curl -4 -fsS --max-time 20 https://ifconfig.me)/32"
  ```
  This changes a cloud resource. The owner approved it in advance on 2026-12-09 (question "Firewall", answer
  "Yes, that rule only (Recommended)", option text: "Only gcs-n51-ssh, only its source range, only during this
  session. Recorded in the compute log and RUN-STATE."), so the orchestrator may run exactly this command on
  `FIREWALL-WARNING` and nothing wider: only the rule `gcs-n51-ssh`, only its `--source-ranges` (one /32, this
  laptop's IPv4), only during this session (from `CREATED` to step 7). Record each update, with its UTC time and
  never the address, in `docs/compute-log.md` and RUN-STATE. Any other change needs a new go.
- **Before each create** it stops (exit 3) if a `gcs-n51` instance exists before any create was sent (`gcloud compute
  instances list --filter=name=gcs-n51`; after a create was sent, a `gcs-n51` created since the first create began is
  adopted as `CREATED-AFTER-ERROR`, any other one stops it with the MAYBE gate), if an insert operation is not DONE
  (`gcloud compute operations list --filter="operationType=insert AND status!=DONE"`), if `pgrep -f 'compute instances
  [c]reate'` finds another create running (pgrep exit 0 stops with 3, 1 goes on, anything else stops with 1), or if
  another copy of the script holds its lock (`~/.gcs-n51-retry.lock`, with the holder's pid in it). Each list is cut
  off after 60 s (a hung list stops it before a create, and is retried inside the 2-minute check), and a signal
  noted while a check runs cuts the check short for the hidden-VM check. No concurrent command line may contain the
  literal phrase `compute instances create` (a watcher, a `bash -c`, a `grep`): `pgrep -f` would see that command line
  and stop the retry. Write such patterns as `compute instances [c]reate`, which matches the phrase without
  containing it.
- **Errors.** A stockout or resource-exhausted error (`ZONE_RESOURCE_POOL_EXHAUSTED`, `STOCKOUT`,
  `RESOURCE_EXHAUSTED`, "does not have enough resources available") moves on to the next zone, unless the message
  also matches `'QUOTA_EXCEEDED|[Qq]uota.*exceeded'`: a quota error stops it (exit 1) even when `RESOURCE_EXHAUSTED`
  is in it too. After any other error, a time-out or a signal it does not stop at once: an error can come back for an
  insert that still lands. For up to 2 min (never less: it ends past the last whole second) it polls `instances list`
  and the pending insert operations; if `gcs-n51` appears in that zone with a `creationTimestamp` after the try began
  (60 s allowed for clock skew), it logs `CREATED-AFTER-ERROR` and goes on as on success. Otherwise it stops (exit 1)
  with the MAYBE gate, and says UNGUARDED if a VM or a pending insert is left. Before `NO-CAPACITY` (exit 6) it runs
  the same instance check once more. It never runs two creates at once, and re-running it is safe: it stops before
  creating if a VM exists, and it refuses an `--in` folder that is not empty.
- **On success (`CREATED`)**, in this order: `~/.gcs-n51-created`; `~/gcs-n51-session.env` with ZONE, VM, REGION,
  SUBNET, the session's ssh key expiry, computed once as `KEY_EXP="$(date -u -v+8H +%Y-%m-%dT%H:%M:%SZ)"` (macOS BSD
  `date`), and IN; the new VM's `creationTimestamp` (up to 5 reads, 10 s apart, each cut off after 60 s); the launch
  check (`gcloud compute instances describe` in the format of "Check the cap is set") saved as
  `$IN/launch-check.yaml`, and one line: `LAUNCH-CHECK-OK` (it shows `instanceTerminationAction: DELETE` and `seconds:
  '14400'`) or `LAUNCH-CHECK-WRONG` (then delete the VM at once, step 7, and log the session with step 7's nolanding
  row). If no read gave the `creationTimestamp`, the guard gets the one in `launch-check.yaml`; if that is missing
  too, it gets `--created-before <the time the create returned or the VM was seen>` and deletes only a `gcs-n51` made
  by then (60 s for skew). Only with neither does it print `CREATED-NODELETE <zone>` and exit 1: delete the VM by
  hand. After a `CREATED-AFTER-ERROR` (the VM may still be booting) it waits up to 3 min for the VM to be `RUNNING`
  with an external IP (`VM-RUNNING`, or `VM-NOT-RUNNING` and it goes on; neither value is printed). Then one
  `gcloud compute ssh $VM ... --command=true` under a 90 s time-out (`KEY-PUSH`, or `KEY-PUSH-FAILED`
  if the VM is still booting, which is no stop): gcloud adds the session's key to the project metadata on the first
  ssh, so it is added once here, before the guard's first ssh and the orchestrator's first scp, and the two never push
  it at the same moment. Then it starts the idle guard, `runbook/idle-guard.sh`, by the same double fork as the
  watchdog (`nohup perl -MPOSIX -e '... fork ... POSIX::setsid() ... exec ...' -- caffeinate -is bash
  runbook/idle-guard.sh ... >>"$GUARD_LOG" 2>&1`), in its own session and process group and reparented to launchd at
  once, so that neither the script's exit, a process-group kill of the background task's shell nor a kill of its
  process tree by ppid reaches it, and it keeps the laptop awake. Its output goes to a fresh `~/gcs-n51-guard-<UTC
  stamp>.log`, named in the in-flight record before the fork. The fork's parent appends the guard's pid to the
  in-flight record before the guard may run (the child waits for it), so a kill at any point never leaves a guard
  the watchdog cannot see, and it never starts a second one. The guard appends its own GUARD_PID and GUARD_LOG to the
  session file at `GUARD-START` (`--guard-log`), so the file names the guard even if the retry was killed before it.
  Once the guard has logged `GUARD-START`, the script checks the firewall again, prints `CREATED <zone> IN=<dir>
  GUARD-PID=<pid> GUARD-LOG=<file>` and exits 0 straight away. If the guard did not start, it prints `CREATED-UNGUARDED <zone>` and exits 1: delete the VM by hand
  (step 7). A TERM while it records `CREATED` is noted and the guard is started first.
- **The stale session file.** A `~/gcs-n51-session.env` from an earlier session is still on the laptop until it is
  overwritten at `CREATED`, and it must not be sourced before then: its ZONE and KEY_EXP belong to the old VM.
- **Every command after `CREATED` reads the session file first.** Each of the orchestrator's Bash calls is a fresh
  shell with none of the session's values, so every command below (watcher, copy, the running check, steps 6 to 8)
  that uses `$VM`, `$ZONE`, `$IN`, `$KEY_EXP` or the guard's values starts with `source ~/gcs-n51-session.env &&`.
- **The orchestrator's watcher.** As soon as the retry's background task completes with a `CREATED` line, the
  orchestrator arms this watcher as another `run_in_background` task:
  ```
  source ~/gcs-n51-session.env && until grep -Eq '^(GUARD-RELEASED|IDLE-DELETED|GONE|GUARD-REFUSED|GUARD-DELETE-FAILED|GUARD-ABORTED)( |$)' "$GUARD_LOG" || ! kill -0 "$GUARD_PID" 2> /dev/null; do sleep 10; done; tail -n 5 "$GUARD_LOG"
  ```
  It exits on any terminal token in the guard log, or when the guard process is gone (gone without a token: treat it
  as `GUARD-ABORTED`). An empty `GUARD_LOG` or `GUARD_PID` is never `GUARD-ABORTED`: the watcher then ends at once
  (`grep: : No such file or directory`) because the session file does not name the guard yet, not because a guard
  ended. Before acting on it, read three things: `~/.gcs-n51-created` (a `CREATED=` stamp means a VM was made),
  the `GUARD-START` line in `~/gcs-n51-retry.log` (its `pid=` is the guard) and `ls ~/gcs-n51-guard-*.log` (the
  newest is its log); read the watchdog log for its `CREATED` line too. Since the review of 4a3bce3 the guard appends
  its own GUARD_PID and GUARD_LOG to the session file at `GUARD-START`, and the watchdog writes them if they are still
  missing, so once `GUARD-START` is logged the watcher, re-armed, works. GUARD-PID is the guard's own `bash` process: `caffeinate -is` runs the guard in its own pid and
  holds the sleep assertion from a helper on the guard's behalf, and the guard is the leader of its own session and
  process group. Its completion is the next event: read the token and act on it at once.
- **The idle guard** checks every 30 s for `--guard` minutes (default 20), over `gcloud compute ssh --quiet
  --ssh-key-expiration="$KEY_EXP"`, whether step 0's deadline file `/var/lib/gcs-runbook/deadline` (written by
  `00-safeguard.sh`) is on the VM. The ssh runs in the background of the guard's own shell, so a TERM is handled at
  once, not after a hung ssh. It ends with one terminal token in its log (and in `~/gcs-n51-retry.log`):
  - `GUARD-RELEASED <zone>`: the marker is there; it starts the session watch (below), then the session goes on
    (exit 0).
  - If it is not there by then, or ssh never worked in that time, it reads the VM's `creationTimestamp` again,
    retried on transport errors for up to 5 min (10 s apart, each cut off after 60 s). "was not found": `GONE <zone>`
    (exit 4), nothing to delete. Not the one saved at `CREATED` (or, with `--created-before`, made after that time),
    or still unreadable after 5 min: it deletes nothing, `GUARD-REFUSED <zone>` (exit 5). The same: it deletes the
    VM (`gcloud compute instances delete gcs-n51 --zone=<zone> --delete-disks=all --quiet`, up to 5 deletes over 10
    min, 2 min apart, each cut off after 4 min and confirmed with `instances list`), writes why in
    `~/gcs-n51-retry.log` and logs `IDLE-DELETED <zone>` (exit 4). If five deletes leave it listed, or the list cannot
    be read: `GUARD-DELETE-FAILED <zone>` (exit 1): delete it by hand now (step 7). Every doubt fails closed.
  - Any other exit while it is still guarding (TERM, HUP, INT, an error under `set -e`): its EXIT trap logs
    `GUARD-ABORTED zone=<zone>: VM is UNGUARDED, delete it by hand (README Step 7)`.
  An idle VM so costs about 21.5 min at $0.7255/h (the 20 min window, the boot and the delete): about $0.26 typical,
  about $0.75 at worst while the guard can delete it (about 62 min at most: the hand-off's timestamp reads, launch
  check and key push, about 9 min; the window and a last ssh time-out, 21.5 min; describes retried for 5 min, 6 min;
  5 deletes over 10 min with the last one's 4 min time-out and its list, 15 min; the boot and slack, the rest), and
  the $2.90 cap whenever the guard cannot delete it (`GUARD-REFUSED`, `GUARD-DELETE-FAILED`, `GUARD-ABORTED`). The VM's
  own 4 h cap stays the outer bound.
- **So, after `CREATED`, within 20 min:** copy the repo to the VM (next section; every line sources the session file,
  which holds IN) and run step 0 right after extracting, before stopping first-boot apt jobs or waiting on cloud-init,
  with step 0's laptop line (its `--command` in single quotes, so `$(...)` runs on the VM).
  The guard sees the marker and lets go. Every ssh and scp of the session passes `--quiet` and
  `--ssh-key-expiration="$KEY_EXP"`, the guard's own value from the session file.
- **After `GUARD-RELEASED`, the session watch.** Just before it logs `GUARD-RELEASED`, the guard starts
  `runbook/idle-guard.sh --session-watch` by the same double fork under `caffeinate -is` and adds WATCH_PID and
  WATCH_LOG (`~/gcs-n51-watch-<UTC stamp>.log`) to the session file. It logs `SESSION-WATCH-START <zone>`, keeps the
  laptop awake, and reads the VM's status every 60 s: a `TERMINATED`, `STOPPING`, `STOPPED`, `SUSPENDING` or
  `SUSPENDED` VM is deleted within one poll (the same creationTimestamp check and up to 5 deletes) with its boot disk
  kept: `gcloud compute instances delete gcs-n51 --zone=<zone> --keep-disks=boot --quiet` (`--keep-disks=boot` is in
  `gcloud compute instances delete --help`, gcloud 594.0.1). That is the owner's answer of 2026-12-09 (question
  "Stopped VM", answer "Keep its disk (Recommended)": "Delete the VM but keep its disk, so the results can still be
  copied off. Step 7 then deletes the disk. Extra cost: pennies."). Before the delete it appends the disk's name and
  zone to the session file as KEPT_DISK and KEPT_DISK_ZONE, and it logs `VM-STOPPED-DISK-KEPT <zone>` (else
  `SESSION-WATCH-REFUSED <zone>` or `SESSION-WATCH-DELETE-FAILED <zone>`: delete it by hand). The kept 100 GiB disk
  costs about $0.0137/h until step 7 deletes it. The VM's own deletion shows `STOPPING` too, so it is never taken
  for a stop once step 7 has begun (step 7's delete line first writes STEP7_AT to the session file) or the 4 h cap
  has passed (the creationTimestamp plus 4 h, 60 s for skew): then it logs `VM-GONE-EXPECTED <zone>` once, deletes
  nothing and watches on. It ends by itself with `VM-GONE <zone>` once the VM is gone, with `SESSION-WATCH-END
  <zone>` after 4.5 h, and with `SESSION-WATCH-STOPPED <zone>` when step 7 ends it (step 7's line after the delete).
- **After `VM-STOPPED-DISK-KEPT`:** the session is over (one go, one session), and the VM is gone. If step 6 has not
  copied the results and they are needed, copy them off the kept disk, only if needed and within the go (one small
  helper VM, the same cost guards, deleted straight after): either attach the kept disk to a cheap VM (`gcloud compute
  instances create gcs-n51-copy --zone=$KEPT_DISK_ZONE --machine-type=e2-small --max-run-duration=1h
  --instance-termination-action=DELETE --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud
  --network=gcs-n51-net --subnet=$SUBNET --tags=gcs-n51 --no-service-account --no-scopes
  --disk=name=$KEPT_DISK,mode=ro,auto-delete=no`, then mount it read-only and copy with `gcloud compute scp`), or create
  one from it (`--disk=name=$KEPT_DISK,boot=yes,auto-delete=no` instead of the image flags) and copy with step 6's
  lines. Delete the helper VM, then the disk in step 7. Or, with nothing to copy, just delete it in step 7.
- **After `GUARD-RELEASED`, the VM is checked on every poll too.** Nothing else watches the VM between the
  orchestrator's polls of each step's log (steps 0 to 6), and a host maintenance event stops a GPU VM
  (`--maintenance-policy=TERMINATE`, `--no-restart-on-failure`): a stopped VM has no 4 h cap any more (a stop clears
  the termination time) and its disk bills until it is deleted. So every poll runs this first:
  ```
  source ~/gcs-n51-session.env && gcloud compute instances describe $VM --zone=$ZONE --format="value(status)"
  ```
  Expected: `RUNNING`. `TERMINATED` (or `STOPPING`, `STOPPED`, `SUSPENDED`): the session is over and nothing more can
  be copied over ssh. The session watch deletes it within one poll and keeps its disk (`VM-STOPPED-DISK-KEPT`, above);
  if no session watch runs, do the same by hand (`gcloud compute instances delete $VM --zone=$ZONE --keep-disks=boot
  --quiet`, then append `KEPT_DISK=$VM` and `KEPT_DISK_ZONE=$ZONE` to the session file), run step 7's checks, and log
  the session (step 7's nolanding row if no run folder came back). "was not found" here, after `VM-STOPPED-DISK-KEPT`
  or the cap, means the VM is already deleted: go on with step 7.
- **No question while it runs:** the orchestrator asks the owner no question while a paid retry or guard runs (the
  owner's condition for the second session, 2026-12-09). A blocking question stops the orchestrator handling events;
  that is how the first session was lost. Ask before starting the script, or after the guard has ended. The second
  session was lost this way (L-24): on 2026-12-09 the orchestrator itself opened a question widget about another repo
  while the retry ran, the VM came at 18:32Z, and the guard deleted it unused at 20 min. So, the orchestrator's
  checklist before any question widget, including a follow-up to a question the owner asked for:
  ```
  cd ~/"AI Inference/gpu-cluster-scheduler" && bash runbook/question-check.sh
  ```
  It is read-only and free (the laptop's process table and whether `~/.gcs-n51-inflight` exists; no gcloud call).
  `QUESTION-FREE ...` (exit 3): a retry, its watchdog, the idle guard or the session watch runs, or a create may be
  in flight; it also fails closed if pgrep cannot answer. Then open no question widget: put the question in plain
  text in the reply and go on handling events. `QUESTIONS-OK` (exit 0): nothing paid runs. It does not see a VM that
  nobody guards (`CREATED-UNGUARDED`, `GUARD-ABORTED`, `GUARD-REFUSED`, `GUARD-DELETE-FAILED`); act on those at once
  (step 7), before any question.
- Exit codes, `retry-create.sh`: 0 `CREATED` (the guard runs on); 1 unexpected error (`CREATED-UNGUARDED` if the
  guard did not start; `CREATE-INTERRUPTED` after a signal mid-create); 2 usage, or a test hook in a real run; 3
  stopped before a create, or by a signal with no create in flight (a VM exists, an insert is pending, another create
  or copy runs, the firewall rule does not fit, an earlier create was left in flight, the watchdog is still checking
  one, or the go is used); 6 no capacity within `--hours` (prints `NO-CAPACITY`). `idle-guard.sh`: 0
  `GUARD-RELEASED`; 4 `IDLE-DELETED` or `GONE`; 5 `GUARD-REFUSED`; 1 `GUARD-DELETE-FAILED`; anything else with
  `GUARD-ABORTED`. The session watch: 0 `VM-GONE` or `SESSION-WATCH-END`; 4 `VM-STOPPED-DISK-KEPT`; 5
  `SESSION-WATCH-REFUSED`; 1 `SESSION-WATCH-DELETE-FAILED`.
- Tested on the laptop against a fake gcloud, pgrep, curl and caffeinate (`tests/test_n51_retry.py`). Run read-only
  against the project on 2026-12-09 (L-18): the `instances list` and `operations list` checks above (both accepted,
  both empty), `gcloud compute firewall-rules describe gcs-n51-ssh --format='value(sourceRanges)'` (one /32; it
  matched this laptop's IPv4; neither printed) and the running check's `instances describe ... --format="value(status)"`
  (accepted; "was not found", as no VM exists). Not run (they create, change or delete): the create, the guard's ssh,
  the delete and the firewall update; their flags were checked against `gcloud compute ssh --help`
  (`--ssh-key-expiration` is listed), `gcloud compute instances delete --help` (`--delete-disks`, and
  `--keep-disks=boot` for the session watch), `gcloud compute instances create --help`
  (`--disk=name=...,boot=...,mode=...,auto-delete=...` for the helper VM) and `gcloud compute firewall-rules update
  --help` (`--source-ranges`) (gcloud 594.0.1) instead.

## Copy the repo to the VM (laptop)

No push needed: copy the committed tree. The first `gcloud compute ssh` or `scp` makes an SSH key for you
(`~/.ssh/google_compute_engine`) and adds its public half to the project's metadata
(https://cloud.google.com/sdk/gcloud/reference/compute/ssh, last updated 2026-12-08, fetched 2026-12-08); with
`--ssh-key-expiration="$KEY_EXP"` (set once at Launch, or by the retry, in `~/gcs-n51-session.env`) the key stops
working by itself at that time, 8 h after it was set, and step 7 removes it from the metadata. Every ssh and scp of
the session passes the same value.

```
source ~/gcs-n51-session.env && SRC="$(mktemp -d)/gcs-src.tgz" && git archive --format=tar.gz -o "$SRC" HEAD && gcloud compute scp --quiet --zone=$ZONE --ssh-key-expiration="$KEY_EXP" "$SRC" "${VM}:gcs-src.tgz"
source ~/gcs-n51-session.env && gcloud compute ssh $VM --zone=$ZONE --quiet --ssh-key-expiration="$KEY_EXP" --command="mkdir -p gcs && tar -xzf gcs-src.tgz -C gcs && echo $(git rev-parse HEAD) > gcs/CODE_SHA"
source ~/gcs-n51-session.env && gcloud compute ssh $VM --zone=$ZONE --quiet --ssh-key-expiration="$KEY_EXP"
cd gcs
```
Each laptop line sources the session file itself (a fresh shell has none of the values; the orchestrator's Bash calls
are fresh shells). The last line is the interactive login a person uses; driven from a tool, run each step with
`--command` instead, detached on the VM with a log, and poll it (Retry for capacity, "After `GUARD-RELEASED`").
gcloud logs you in as your laptop user name and prints it in the prompt (`<user>@gcs-n51`). Plain `ssh` works too,
with the key gcloud made and the user name gcloud prints:
`ssh -i ~/.ssh/google_compute_engine <user>@<external IP>` (the IP from `gcloud compute instances list`; the firewall
rule lets only your IP in).

## Step 0: the auto-shutdown (first thing, and again after every reboot)

After a reboot, run it only once the boot-id check of step 1a or step 1 says `REBOOTED`.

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
From the laptop (a tool session, or the retry's `CREATED`), the same in one line. The `--command` is in single
quotes, so `$(...)` and `~` reach the VM unexpanded and run there: in double quotes the laptop would expand them and
the evidence would hold the laptop's clock and no deadline.
```
source ~/gcs-n51-session.env && gcloud compute ssh $VM --zone=$ZONE --quiet --ssh-key-expiration="$KEY_EXP" --command='cd gcs && { sudo bash runbook/00-safeguard.sh; echo "deadline=$(sudo cat /var/lib/gcs-runbook/deadline)"; echo "now=$(date +%s)"; sudo cat /run/systemd/shutdown/scheduled; } 2>&1 | tee -a ~/step0-safeguard.txt'
```

Verify:
- `cat /var/lib/gcs-runbook/deadline; date +%s`. Expected: the deadline, about 14,400 s more than now on the first run.
- `cat /run/systemd/shutdown/scheduled`. Expected: a `USEC=` line (the power-off time in microseconds since 1970),
  at or before the deadline, and `MODE=poweroff`. Re-running prints "auto-shutdown already scheduled ... not
  extended".

## Step 1a: the pinned kernel 6.8.0-1077-gcp (before step 1)

```
cat /proc/sys/kernel/random/boot_id > ~/boot-id-before
sudo bash runbook/01a-kernel.sh
sudo reboot
```
After reconnecting, first check the reconnect reached the rebooted system: a retried ssh can reach the old one for a
few seconds after `sudo reboot` (third session: `systemctl reboot` at 08:22:08Z, and the step-0 re-run at 08:22:36Z
ran on the old kernel):
```
[ -s ~/boot-id-before ] && [ "$(cat /proc/sys/kernel/random/boot_id)" != "$(cat ~/boot-id-before)" ] && echo REBOOTED; uname -r
```
Expected: `REBOOTED` and `6.8.0-1077-gcp`. Without `REBOOTED`, wait, reconnect and check again; run nothing else yet.
The `[ -s ~/boot-id-before ]` guard matters: without the saved id, `cat` prints nothing, the two ids differ and the
line would print `REBOOTED` for a system that never rebooted. No `REBOOTED` and no saved id: save it, reboot again.
Driven from the laptop, run the same line over `gcloud compute ssh ... --command` before step 0's laptop line.
Then **re-run step 0 first**, with the same evidence command as in step 0 (the reboot cleared the scheduled
power-off; the deadline does not move):
```
cd gcs && sudo bash runbook/00-safeguard.sh
```
Why (D-28, L-25): the image family boots whatever kernel Canonical last published. On 2026-12-10 that was
`7.0.0-1021-gcp`, and the pinned driver's DKMS module does not build for it (`nvidia-uvm/uvm_dmabuf_test.c:291`,
`dma_buf_move_notify` undeclared); 620.70.10 is the newest `nvidia-open` in NVIDIA's repository. The driver built and
ran on `6.8.0-1077-gcp` the same day, so that kernel is pinned in `versions.env` (`GCS_KERNEL_VERSION`,
`GCS_KERNEL_SERIES=6.8`). The script:
- stops before it installs anything if `GRUB_DISABLE_SUBMENU` is `y` or `true` in `/etc/default/grub` or a
  `/etc/default/grub.d/*.cfg` drop-in (the last assignment wins, as in GRUB; the files are read as the shell reads
  them, so an indented line, an `export` prefix and a trailing `# comment` count, a commented-out line does not):
  without the submenu the `GRUB_DEFAULT`
  below names no entry, and GRUB would boot its first entry, not the pinned kernel;
- purges a half-installed driver (`nvidia-open`, `nvidia-driver-open`, `nvidia-dkms-open`) if a failed step 1 left
  one: only the packages dpkg reports in a state other than `installed` (half-configured, unpacked, half-installed,
  triggers-awaited and the like), so a driver that installed cleanly stays;
- installs `linux-image-6.8.0-1077-gcp`, `linux-modules-6.8.0-1077-gcp` and `linux-headers-6.8.0-1077-gcp` with
  `--no-install-recommends` (it stops first if the archive no longer has the image package);
- holds `linux-image-gcp` (`apt-mark hold`), so no newer image kernel arrives mid-session, and nothing else;
- purges the `linux-gcp` and `linux-headers-gcp` meta packages and every other kernel's headers (on the day
  `linux-headers-7.0.0-1021-gcp` and `linux-gcp-7.0-headers-7.0.0-1021`), so DKMS builds for the pinned kernel only;
  the image's own kernel stays installed as a second GRUB entry;
- writes `GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux 6.8.0-1077-gcp"` to
  `/etc/default/grub.d/99-gcs-kernel.cfg`, runs `update-grub` and checks `/boot/grub/grub.cfg` has that entry, has
  the `submenu 'Advanced options for Ubuntu'`, and has the entry inside that submenu (`grub_entry_in_submenu` in
  `lib.sh`: from the submenu line to the next line starting with `}`, which is how `grub-mkconfig` writes the block)
  before it says REBOOT REQUIRED. Each check alone is not enough: Ubuntu's `grub.cfg` also has a top-level entry,
  and an entry for the pinned kernel outside the submenu would not be the one `GRUB_DEFAULT` names.
Re-run on the pinned kernel with nothing left to change, it says "nothing to do". If the VM already boots a 6.8
kernel, run it anyway: the pin is the kernel the session was measured on.

Verify (after the reboot and step 0):
- `uname -r`. Expected: `6.8.0-1077-gcp`.
- `cat /etc/default/grub.d/99-gcs-kernel.cfg`. Expected:
  `GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux 6.8.0-1077-gcp"`.
- `dpkg-query -W -f='${db:Status-Status} ${Package}\n' 'linux-headers-*' 'linux-*-headers-*' | grep '^installed'`.
  Expected: exactly `installed linux-gcp-headers-6.8.0-1077` and `installed linux-headers-6.8.0-1077-gcp` (the
  package names apt installed on 2026-12-10; this line itself has not been run on a VM yet, L-18).
- `apt-mark showhold`. Expected: `linux-image-gcp`.

## Step 1: NVIDIA driver 620.70.10 (open kernel modules)

```
cat /proc/sys/kernel/random/boot_id > ~/boot-id-before
sudo bash runbook/01-driver.sh
sudo reboot
```
After reconnecting, first check the reconnect reached the rebooted system: a retried ssh can reach the old one for a
few seconds after `sudo reboot` (third session: `systemctl reboot` at 08:22:08Z, and the step-0 re-run at 08:22:36Z
ran on the old kernel):
```
[ -s ~/boot-id-before ] && [ "$(cat /proc/sys/kernel/random/boot_id)" != "$(cat ~/boot-id-before)" ] && echo REBOOTED; uname -r
```
Expected: `REBOOTED` and `6.8.0-1077-gcp`. Without `REBOOTED`, wait, reconnect and check again; run nothing else yet.
The `[ -s ~/boot-id-before ]` guard matters: without the saved id, `cat` prints nothing, the two ids differ and the
line would print `REBOOTED` for a system that never rebooted. No `REBOOTED` and no saved id: save it, reboot again.
Driven from the laptop, run the same line over `gcloud compute ssh ... --command` before step 0's laptop line.
Then **re-run step 0 first**: the reboot cleared the scheduled power-off.
```
cd gcs && sudo bash runbook/00-safeguard.sh
```
Run it with the same evidence command as in step 0, so the second run is appended to `~/step0-safeguard.txt` too.
Expected: "deadline from /var/lib/gcs-runbook/deadline: ... not moved" and "auto-shutdown in N min", N being the
time left, not 240.

Before it installs anything, the script checks the kernel (D-28): it stops if the running kernel is outside the
6.8 series (`uname -r`), or if headers of a kernel outside it are installed (DKMS builds the module for every kernel
that has headers, and one failed build fails the install). Then run step 1a first
(`sudo bash runbook/01a-kernel.sh`). A dry run prints the same warning and goes on.

If the script stops on "Secure Boot is enabled", the VM was created with Secure Boot on: delete it (step 7) and launch
again without `--shielded-secure-boot` (Launch).

Before it says REBOOT REQUIRED, the script checks `dkms status -m nvidia -k $(uname -r)` shows the module
`installed` for the running kernel, and stops otherwise (do not reboot then: the VM would come back with no driver).
It installs `gcc` and `make` itself: NVIDIA's `dkms` package only Recommends a C compiler, and the script installs
with `--no-install-recommends` (L-17). If it stops there, the build log is under `/var/lib/dkms/nvidia/*/build/`
(`make.log`); a compiler other than the one the kernel was built with is the usual cause
(`grep CONFIG_CC_VERSION_TEXT /lib/modules/$(uname -r)/build/.config` names it).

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
screen). Export the values for the region you launched in (D-27); step 5 refuses a region that is not the VM's
(it compares `GCS_REGION` with the zone the metadata server reports), and step 8 checks them again. The shell on the
VM does not have the laptop's variables: set `REGION` here.

```
tmux new -s gcs          # if the connection drops: ssh back in, then  tmux attach -t gcs
cd ~/gcs
REGION=us-central1       # the region you launched in (Launch): us-central1, or a D-27 fallback region
case "$REGION" in
  us-central1) export GCS_PROVIDER=gcp GCS_INSTANCE_TYPE=g2-standard-4 GCS_REGION=us-central1 GCS_HOURLY_USD=0.7068 ;;
  us-east4) export GCS_PROVIDER=gcp GCS_INSTANCE_TYPE=g2-standard-4 GCS_REGION=us-east4 GCS_HOURLY_USD=0.7045 ;;
  us-east1) export GCS_PROVIDER=gcp GCS_INSTANCE_TYPE=g2-standard-4 GCS_REGION=us-east1 GCS_HOURLY_USD=0.7068 ;;
  us-west1) export GCS_PROVIDER=gcp GCS_INSTANCE_TYPE=g2-standard-4 GCS_REGION=us-west1 GCS_HOURLY_USD=0.7068 ;;
  *) unset GCS_REGION GCS_HOURLY_USD; echo "REGION=$REGION is not a D-27 region: nothing exported" >&2 ;;
esac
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

Copy the run folder and the step-0 evidence into `$IN`, the fresh folder made with `mktemp -d` at Launch, beside the
`launch-check.yaml` already there. Do not open or run anything in it: nothing from the VM is trusted until step 8 has
checked it.
```
source ~/gcs-n51-session.env && gcloud compute ssh $VM --zone=$ZONE --quiet --ssh-key-expiration="$KEY_EXP" --command='ls -d gcs/results/real-vm/realvm-*'
source ~/gcs-n51-session.env && test -n "$IN" && test -d "$IN" && test -n "$ZONE" && test -n "$VM" && RUN=realvm-gcp-g2-standard-4-<time> && gcloud compute scp --quiet --recurse --zone=$ZONE --ssh-key-expiration="$KEY_EXP" "${VM}:gcs/results/real-vm/$RUN" "$IN/" && gcloud compute scp --quiet --zone=$ZONE --ssh-key-expiration="$KEY_EXP" "${VM}:step0-safeguard.txt" "$IN/" && ls -A "$IN"
```
In the second line put the one folder the first listed in place of `realvm-gcp-g2-standard-4-<time>`. It copies
nothing if `IN`, `ZONE` or `VM` is empty or `IN` is not a folder (an empty `IN` would copy to `/`).
Expected: the `ls -d` on the VM lists exactly one `realvm-gcp-g2-standard-4-<time>` folder (if a retried step 5 left
two, copy the one to land), and `$IN` holds exactly `launch-check.yaml`, that run folder and `step0-safeguard.txt`.
Step 8 takes the folder (a `.tgz` or `.zip` of it also works). The fresh comparison check
(`python -m gcs.realvm compare --run ... --check`) is part of step 8.

## Step 7: teardown (laptop)

```
source ~/gcs-n51-session.env && echo "STEP7_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> ~/gcs-n51-session.env && gcloud compute instances delete $VM --zone=$ZONE --delete-disks=all --quiet
date -u +%Y-%m-%dT%H:%M:%SZ     # the deletion time: END for step 8
source ~/gcs-n51-session.env && if [ -n "${WATCH_PID:-}" ] && ps -p "$WATCH_PID" -o command= | grep -q 'idle-guard[.]sh --session-watch'; then kill "$WATCH_PID"; fi   # ends the session watch and its caffeinate
source ~/gcs-n51-session.env && if [ -n "${KEPT_DISK:-}" ]; then gcloud compute disks delete "$KEPT_DISK" --zone="$KEPT_DISK_ZONE" --quiet; fi
gcloud compute instances list
gcloud compute disks list --filter="name~^gcs-n51"
gcloud compute disks list
gcloud compute addresses list
gcloud compute snapshots list
gcloud compute snapshots delete <name> --quiet           # for each snapshot listed, if any
gcloud compute resource-policies list
gcloud compute resource-policies delete <name> --region=<its region> --quiet   # for each listed, if any
gcloud compute images list --no-standard-images
gcloud compute firewall-rules delete gcs-n51-ssh --quiet
gcloud compute networks subnets delete gcs-n51-subnet --region=us-central1 --quiet
gcloud compute networks subnets delete gcs-n51-subnet-us-east4 --region=us-east4 --quiet   # only if you made it
gcloud compute networks subnets delete gcs-n51-subnet-us-east1 --region=us-east1 --quiet   # only if you made it
gcloud compute networks subnets delete gcs-n51-subnet-us-west1 --region=us-west1 --quiet   # only if you made it
gcloud compute networks subnets list --network=gcs-n51-net   # nothing left before the network goes
gcloud compute networks delete gcs-n51-net --quiet
gcloud compute project-info describe --format="value(commonInstanceMetadata.items.ssh-keys)"
gcloud compute project-info remove-metadata --keys=ssh-keys
```
(The instance is `gcs-n51`: `gcloud compute instances delete gcs-n51` if the shell from Launch is gone.)
- [ ] Results are on the laptop (step 6 done).
- [ ] The instance is deleted, not just stopped: `instances list` no longer shows `gcs-n51` (a stopped VM shows as
      `TERMINATED` and still bills its disk). `--delete-disks=all` deletes the disk whatever its auto-delete flag says.
      The first line writes STEP7_AT to the session file before the delete, so the session watch takes the VM's
      `STOPPING` for its expected deletion (`VM-GONE-EXPECTED`), not for a stop.
- [ ] A disk the session watch kept (`VM-STOPPED-DISK-KEPT`, KEPT_DISK in the session file; about $0.0137/h until
      now) is deleted by the kept-disk line, and `disks list --filter="name~^gcs-n51"` lists no `gcs-n51` disk
      (`Listed 0 items.`). Delete any other one it lists by hand (`gcloud compute disks delete <name> --zone=<zone>
      --quiet`), then list again.
- [ ] `disks list`, `addresses list` (static IPs: this runbook reserves none), `snapshots list` and
      `images list --no-standard-images` show nothing from this session. A console launch with the default backup
      setting left on makes daily snapshots and a `default-schedule-1` snapshot schedule (a resource policy): delete
      every snapshot listed, then every resource policy `resource-policies list` shows (it lists all regions;
      https://cloud.google.com/sdk/gcloud/reference/compute/resource-policies/list, fetched 2026-12-08). A launch
      with the gcloud command makes neither.
- [ ] The firewall rule, every subnet (the us-central1 one and any D-27 fallback subnet; delete only those you made)
      and the network are deleted (the network last; it cannot go while the rule or a subnet exists).
- [ ] The SSH key: `project-info describe` shows the `ssh-keys` entry gcloud added. This project is for this run only
      (Before the session, item 4), so `remove-metadata --keys=ssh-keys` removes only your key; in a shared project,
      remove just your line in the console (Compute Engine, Metadata, SSH keys) instead.
- [ ] Note the deletion time. If the session watch (`VM-STOPPED-DISK-KEPT`: the VM is gone, its disk kept until the
      kept-disk line) or the cloud cap deleted the VM first, `instances delete` says it `was not found`: that is
      expected, not an error, and the rest of step 7 still runs. After the session watch, the deletion time is its
      `VM-STOPPED-DISK-KEPT` line in `~/gcs-n51-retry.log` (the kept disk's hours go in the same row at
      $0.0137/h). After the cap, read
      the deletion time from
      `gcloud compute operations list --filter="targetLink~instances/gcs-n51" --format="table(operationType,status,insertTime,endTime)"`
      (that the automatic deletion is listed there is **owner to confirm**; the project's activity log shows it too).
- [ ] A session that was paid for but has nothing to land (no run folder came back): it is still logged. Add a row to
      `docs/compute-log.md` with the hours from `creationTimestamp` to the deletion time at the region's all-in rate ($0.7255/h in us-central1; the D-27 table) and the run id
      `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` (the launch stamp as `YYYYMMDDTHHMMSSZ` in UTC), and
      commit it like any other row. Step 8 and the GC-05 contract test count it toward the $10 cap.
- [ ] The next day: Billing, Reports, this project, grouped by SKU: the G2 and disk charges match the hours x price.

## Step 8: record it (laptop)

The launch time is the `creationTimestamp` in `$IN/launch-check.yaml`, the end the deletion time from step 7:
```
source ~/gcs-n51-session.env && grep creationTimestamp "$IN/launch-check.yaml"
source ~/gcs-n51-session.env && make land-vm DIR="$IN" START=2026-12-09T06:03:12.000-08:00 END=2026-12-09T16:20:00Z
```
The tool treats the folder (or an archive of it) as untrusted (it refuses symlinks, absolute paths, `..`, special
files, oversize content and any other layout, and never runs anything in it), checks the session against everything
the GC-05 contract test and this runbook read (the D-17 pins, vectorAdd's success output, the renamed ratio and byte
DCGM metrics, the synthetic workloads, `gcp` / `g2-standard-4` / `us-central1` at $0.7068/h or a D-27 fallback
region at its own price, the session times, and
the step-0 auto-shutdown evidence), and the launch record (D-26): `g2-standard-4` in a zone of run.json's region (D-27),
STANDARD, DELETE after 14400 s, TERMINATE on host maintenance, no automatic restart, Secure Boot off, START within a
minute of `creationTimestamp`, and the machine type and zone the VM itself recorded in run.json against it. A
session with no `launch-check.yaml`, or one that differs, lands as not passing with the reason. It prints `PASS` or
every problem it found. A passing session lands in `results/real-vm/<run_id>/`. A failed or partial one still lands,
labelled, in `results/real-vm/not-passing/<run_id>/` (published pass or fail). It never overwrites a session: the
same results again change nothing, different results under the same run id are refused.

It then prints the session cost (hours x $0.7255/h in us-central1: the D-25 price plus disk and IPv4; a D-27
region's own all-in rate elsewhere) against the plan (about
$1.81), the one-session cap ($2.90, warned about only past 4 h plus 5 min) and this repo's $10 cap, with a loud
warning to check the Google Cloud console if the cost is over the plan or there is no deletion time (leave END out
and it says so). Every earlier compute-log row with a `realvm-` run id is counted toward the $10, a session logged
as `realvm-gcp-g2-standard-4-<launch UTC stamp>-nolanding` (step 7) included. It drafts the compute-log row and the
exact next commands. It commits nothing and edits no file outside `results/real-vm/`: the row is not committed.

Then, by hand:
- Append the printed row to `docs/compute-log.md` (date, `GCP g2-standard-4 <region>`, `1x NVIDIA L4`, hours, cost
  in USD, what ran, the run id; the contract test allows 5% or $0.05 around hours x the hourly price in run.json).
- Fill in "Failures and fixes" below with anything that went wrong, and how it was fixed.
- Run the commands the tool printed: the contract test, `python3 harness/node_converge.py N5.1`, then commit
  `results/real-vm/<run_id>/`, the compute log and this README.

## Failures and fixes

Part of the deliverable: every failure on the real machine, the fix, and which script changed. The first two paid
sessions were lost before step 0, with nothing measured; each is logged in `docs/compute-log.md` as a nolanding row.
The third ran every step and landed.

| Step | What failed | Fix |
| --- | --- | --- |
| Launch and retry (2026-12-08, us-central1-b) | A hand-made retry loop created `gcs-n51` at 21:54:34Z while the orchestrating session was blocked on an open question to the owner. Nobody ran step 0; the 4 h cap deleted the VM at 01:54:29Z. About $2.90, `realvm-gcp-g2-standard-4-20261208T215434Z-nolanding`. | `runbook/retry-create.sh` with the 20-minute idle guard `runbook/idle-guard.sh`, reviewed four times before use; the no-question rule (L-19 to L-23). |
| Retry, then the idle guard (2026-12-09, us-west1-c) | `retry-create.sh` worked as designed: capacity in round 11, `CREATED` at 18:32:48Z (creationTimestamp), `LAUNCH-CHECK-OK`, `KEY-PUSH`, `GUARD-START` at 18:33:34Z. The orchestrating session had itself opened a question widget about another repo at about 17:50Z, against the owner's condition, and was blocked until about 03:20Z on 2026-12-10. Nobody copied the repo or ran step 0. The guard found no marker after 20 min and deleted the VM with its disk (delete 18:53:46Z to 18:54:41Z, `IDLE-DELETED`, `GUARD-EXIT code=4`). $0.26, `realvm-gcp-g2-standard-4-20261209T183248Z-nolanding`. | The guard bounded the loss ($0.26, not $2.90). New `runbook/question-check.sh`: the orchestrator runs it before any question widget and asks in plain text while it says `QUESTION-FREE` (L-24). No change to the create, guard or delete logic. |
| Step 1, driver (2026-12-10, us-central1-a) | The `ubuntu-2404-lts-amd64` image of the day booted kernel `7.0.0-1021-gcp` (`linux-image-gcp` 7.0.0-1021.23~24.04.1). `01-driver.sh` installed the pinned driver, and the DKMS build of nvidia 620.70.10 for that kernel failed: `nvidia-uvm/uvm_dmabuf_test.c:291`, implicit declaration of `dma_buf_move_notify` (`-Werror`); dpkg left `nvidia-dkms-open`, `nvidia-driver-open` and `nvidia-open` unconfigured. 620.70.10 is the newest `nvidia-open` in NVIDIA's ubuntu2404 repository, so no newer pinned driver was there to try. The step's own dkms check stopped it before the reboot, as designed (L-17). | **Fixed mid-session by the orchestrating session, without a review**, a deviation from the runbook as reviewed: a script on the VM (purge the three half-installed nvidia packages; install `linux-image-6.8.0-1077-gcp`, `linux-modules-6.8.0-1077-gcp` and `linux-headers-6.8.0-1077-gcp` with `--no-install-recommends`; `apt-mark hold linux-image-gcp linux-headers-gcp linux-gcp`; a GRUB drop-in `/etc/default/grub.d/99-gcs-kernel.cfg` with `GRUB_DEFAULT="Advanced options for Ubuntu>Ubuntu, with Linux 6.8.0-1077-gcp"`; `update-grub`). Its line that purged the 7.0 headers named a package that does not exist (`linux-gcp-headers-7.0.0-1021`; the real one is `linux-gcp-7.0-headers-7.0.0-1021`), so apt purged nothing; by hand the session then unheld and purged `linux-gcp`, `linux-headers-gcp`, `linux-headers-7.0.0-1021-gcp` and `linux-gcp-7.0-headers-7.0.0-1021`, so DKMS would build for 6.8 only. Reboot into 6.8.0-1077-gcp, step 0 again (deadline not moved), step 1 OK (module installed for 6.8.0-1077-gcp), reboot, step 0 again, verify: `NVIDIA L4, 620.70.10, 23034 MiB`, Open Kernel Module 620.70.10. Steps 2 to 5 then ran unchanged. run.json records `kernel: 6.8.0-1077-gcp`. About 20 min of the session (08:16Z to 08:35Z). Runbook change after the session (tests first; not yet reviewed, and a fresh review is needed before any further session): the kernel is pinned (`GCS_KERNEL_VERSION=6.8.0-1077-gcp`, D-28); step 1 refuses a kernel outside the 6.8 series or headers of one; the new step 1a (`runbook/01a-kernel.sh`) runs the commands that worked, with the two faults removed (it purges only packages dpkg reports, and holds only `linux-image-gcp`) (L-25). |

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
