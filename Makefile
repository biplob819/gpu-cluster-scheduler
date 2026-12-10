# Laptop cluster with SIMULATED GPUs (N1.1). Docker comes from whatever DOCKER_CONTEXT / DOCKER_HOST you
# export; `make docker-info` prints which daemon kind will use. CLUSTER=<name> (default gcs) reaches kind, kubectl
# (context kind-<name>), patch-gpus and the integration tests.
CLUSTER ?= gcs
KCTX := kind-$(CLUSTER)
KUBECTL := kubectl --context $(KCTX)
PY := uv run python
# Replay settings (N2.1). REPLAY_IMAGE must match gcs.replay.IMAGE; `make images` pre-pulls it on every kind node.
REPLAY_IMAGE := busybox:1.37.0
POLICY ?= default
TRACE ?= synthetic-v1-seed42
SEED ?= 42
SPEEDUP ?= 30
REPEATS ?= 3
# SLURM comparison (N4.1). SLURM_IMAGE must match gcs.slurm.IMAGE; slurm/etc/*.conf come from `make slurm-conf`.
SLURM_IMAGE := gcs-slurm:24.11.5-1
SLURM_COMPOSE := docker compose -f slurm/docker-compose.yml
SUBSET ?= trainexp-synthetic-v1-seed42

.PHONY: help docker-info cluster kind-up gpus images monitoring kind-config trace replay report test test-integration clean-cluster \
	policy smoke test-integration-policy \
	trace-subset slurm-conf slurm-image slurm-up slurm-replay slurm-down test-integration-slurm

help:
	@echo "make cluster           kind cluster '$(CLUSTER)' + SIMULATED GPUs + replay image + Prometheus/Grafana"
	@echo "make trace             write the SYNTHETIC trace traces/$(TRACE) from SEED=$(SEED)"
	@echo "make replay            replay TRACE under POLICY at SPEEDUP x, REPEATS times -> results/raw/"
	@echo "make report            re-derive every result from its events; rebuild summaries + manifest"
	@echo "make test              unit tests (the normal suite, also run by CI)"
	@echo "make test-integration  live-cluster tests (needs make cluster)"
	@echo "make clean-cluster     delete the kind cluster"
	@echo "make policy P=<p>      install policy P (gang, pack, spread, timeslice, quota-preempt) on a fresh cluster"
	@echo "make test-integration-policy P=<p>  one SMOKE replay of a trace slice under the installed policy (not a result)"
	@echo "make trace-subset      write traces/$(SUBSET), the train + exp jobs of traces/$(TRACE) (SLURM comparison)"
	@echo "make slurm-up          SLURM in containers: slurmctld + 3 slurmd nodes with 4, 4, 8 SIMULATED GPUs"
	@echo "make slurm-replay      replay traces/$(SUBSET) on SLURM at SPEEDUP x, REPEATS times -> results/raw/"
	@echo "make slurm-down        remove the SLURM containers, network and volume"
	@echo "make land-vm DIR=<folder|.tgz|.zip> START=<UTC> [END=<UTC>]  check and land the real-VM session (README step 8)"

docker-info:
	@docker context show
	@docker info --format 'docker daemon: {{.Name}} ({{.OperatingSystem}})'

cluster: docker-info kind-up gpus images monitoring

kind-up:
	@kind get clusters | grep -qx $(CLUSTER) || kind create cluster --name $(CLUSTER) --config cluster/kind.yaml --wait 180s

gpus:
	$(PY) -m gcs.cluster patch-gpus --cluster $(CLUSTER)

images:
	for n in $$(kind get nodes --name $(CLUSTER)); do docker exec $$n crictl pull $(REPLAY_IMAGE) >/dev/null || exit 1; done

monitoring:
	$(KUBECTL) apply -f cluster/monitoring/namespace.yaml
	$(KUBECTL) -n monitoring create configmap simgpu-code --from-file=simgpu.py=src/gcs/simgpu.py --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) -n monitoring create configmap grafana-dashboards --from-file=cluster/monitoring/dashboards --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) apply -f cluster/monitoring/
	$(KUBECTL) -n monitoring rollout restart deploy/simgpu-exporter deploy/prometheus deploy/grafana
	$(KUBECTL) -n monitoring rollout status deploy/simgpu-exporter deploy/prometheus deploy/grafana --timeout=300s

kind-config:
	$(PY) -m gcs.cluster kind-config > cluster/kind.yaml

trace:
	$(PY) -m gcs.traces generate --seed $(SEED) --out traces/$(TRACE)

replay:
	$(PY) -m gcs.replay run --trace traces/$(TRACE) --policy $(POLICY) --speedup $(SPEEDUP) --repeats $(REPEATS) --cluster $(CLUSTER) --results results

report:
	$(PY) -m gcs.collect report --results results --traces traces

test:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts=

test-integration:
	GCS_CLUSTER=$(CLUSTER) PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts= tests_integration -rA -s

clean-cluster:
	kind delete cluster --name $(CLUSTER)

# N3.1 policies (D-20, D-21). One fresh cluster per policy: make clean-cluster cluster policy P=gang
P ?= default
policy:
	$(PY) -m gcs.policies install --policy $(P) --cluster $(CLUSTER)

test-integration-policy:
	GCS_CLUSTER=$(CLUSTER) GCS_POLICY=$(P) PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts= tests_integration_policies -rA -s

trace-subset:
	$(PY) -m gcs.traces subset --parent traces/$(TRACE) --kinds train,exp --out traces/$(SUBSET)

slurm-conf:
	$(PY) -m gcs.slurm conf

slurm-image:
	docker build -t $(SLURM_IMAGE) slurm

slurm-up: docker-info slurm-image
	$(SLURM_COMPOSE) up -d
	$(PY) -m gcs.slurm wait

slurm-replay:
	$(PY) -m gcs.slurm run --trace traces/$(SUBSET) --speedup $(SPEEDUP) --repeats $(REPEATS) --results results

slurm-down:
	$(SLURM_COMPOSE) down -v --remove-orphans

test-integration-slurm:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts= tests_integration_slurm -rA -s

# Real-VM runbook (N5.1). runbook-check runs on the rented GPU VM only and refuses elsewhere; runbook-dry-run prints
# every step's commands on any machine; realvm-compare RUN=results/real-vm/<run_id> rewrites that run's comparison.
.PHONY: runbook-check runbook-dry-run realvm-compare land-vm
runbook-check:
	bash runbook/runbook-check.sh

runbook-dry-run:
	for s in runbook/00-safeguard.sh runbook/01a-kernel.sh runbook/01-driver.sh runbook/02-cuda.sh \
	  runbook/03-container-toolkit.sh runbook/04-dcgm-exporter.sh runbook/05-workloads.sh runbook/runbook-check.sh; do \
	  bash $$s --dry-run || exit 1; done

realvm-compare:
	$(PY) -m gcs.realvm compare --run $(RUN)

# README step 8: check what step 6 copied back (untrusted), land it, draft the compute-log row. Never commits.
# make land-vm DIR=<incoming folder or .tgz/.zip> START=<launch, UTC ISO 8601> [END=<termination, UTC ISO 8601>]
land-vm:
	$(PY) -m gcs.landvm --input "$(DIR)" --start "$(START)" $(if $(END),--end "$(END)")

# N6.1 dashboard: site/index.html from committed results only (gcs.site); site-check fails on a stale page.
.PHONY: site site-check
site:
	$(PY) -m gcs.site build

site-check:
	$(PY) -m gcs.site check

# N6.1 diagrams: docs/assets/system-design.svg, architecture.svg and dataflow.svg from gcs.diagrams.
.PHONY: diagrams
diagrams:
	$(PY) -m gcs.diagrams build
