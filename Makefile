# Laptop cluster with SIMULATED GPUs (N1.1). Docker comes from whatever DOCKER_CONTEXT / DOCKER_HOST you
# export; `make docker-info` prints which daemon kind will use. CLUSTER=<name> (default gcs) reaches kind, kubectl
# (context kind-<name>), patch-gpus and the integration tests.
CLUSTER ?= gcs
KCTX := kind-$(CLUSTER)
KUBECTL := kubectl --context $(KCTX)
PY := uv run python

.PHONY: help docker-info cluster kind-up gpus monitoring kind-config test test-integration clean-cluster

help:
	@echo "make cluster           kind cluster '$(CLUSTER)' + SIMULATED GPUs + Prometheus/Grafana"
	@echo "make test              unit tests (the normal suite, also run by CI)"
	@echo "make test-integration  live-cluster tests (needs make cluster)"
	@echo "make clean-cluster     delete the kind cluster"

docker-info:
	@docker context show
	@docker info --format 'docker daemon: {{.Name}} ({{.OperatingSystem}})'

cluster: docker-info kind-up gpus monitoring

kind-up:
	@kind get clusters | grep -qx $(CLUSTER) || kind create cluster --name $(CLUSTER) --config cluster/kind.yaml --wait 180s

gpus:
	$(PY) -m gcs.cluster patch-gpus --cluster $(CLUSTER)

monitoring:
	$(KUBECTL) apply -f cluster/monitoring/namespace.yaml
	$(KUBECTL) -n monitoring create configmap simgpu-code --from-file=simgpu.py=src/gcs/simgpu.py --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) -n monitoring create configmap grafana-dashboards --from-file=cluster/monitoring/dashboards --dry-run=client -o yaml | $(KUBECTL) apply -f -
	$(KUBECTL) apply -f cluster/monitoring/
	$(KUBECTL) -n monitoring rollout restart deploy/simgpu-exporter deploy/prometheus deploy/grafana
	$(KUBECTL) -n monitoring rollout status deploy/simgpu-exporter deploy/prometheus deploy/grafana --timeout=300s

kind-config:
	$(PY) -m gcs.cluster kind-config > cluster/kind.yaml

test:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts=

test-integration:
	GCS_CLUSTER=$(CLUSTER) PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -q -c pyproject.toml -o addopts= tests_integration -rA -s

clean-cluster:
	kind delete cluster --name $(CLUSTER)
