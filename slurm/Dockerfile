# SLURM in containers for the N4.1 comparison. SIMULATED GPUs: gres.conf points at placeholder device nodes made
# by entrypoint.sh; no GPU exists. Base image pinned by digest, SLURM and munge pinned by Debian package version.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      slurmctld=24.11.5-4+deb13u1 slurmd=24.11.5-4+deb13u1 slurm-client=24.11.5-4+deb13u1 \
      munge=0.5.16-1.1~deb13u1 python3=3.13.5-1 \
 && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /usr/local/bin/gcs-slurm-entrypoint
RUN chmod 755 /usr/local/bin/gcs-slurm-entrypoint
LABEL org.opencontainers.image.title="gcs-slurm" gcs.simulated="true"
ENTRYPOINT ["/usr/local/bin/gcs-slurm-entrypoint"]
