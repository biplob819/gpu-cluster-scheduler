#!/bin/sh
# Role: ctld | node <NodeName> <gpus>. The munge key is made at start-up in the shared volume (never in the image
# or the repo) and copied into each container. Compute nodes get placeholder device nodes /dev/simgpu<i> for
# gres.conf: SIMULATED GPUs, nothing behind them.
set -eu
role="$1"
mkdir -p /run/munge /var/log/slurm /var/spool/slurmctld /var/spool/slurmd /shared/ev
if [ "$role" = ctld ] && [ ! -s /shared/munge.key ]; then
  dd if=/dev/urandom of=/shared/munge.key.tmp bs=1024 count=1 2>/dev/null
  mv /shared/munge.key.tmp /shared/munge.key
fi
i=0; while [ ! -s /shared/munge.key ]; do i=$((i + 1)); [ $i -gt 120 ] && exit 1; sleep 0.5; done
install -o munge -g munge -m 0400 /shared/munge.key /etc/munge/munge.key
chown munge:munge /run/munge
runuser -u munge -- /usr/sbin/munged
case "$role" in
  ctld)
    exec /usr/sbin/slurmctld -D -i ;;
  node)
    name="$2"; gpus="$3"; g=0
    while [ $g -lt "$gpus" ]; do [ -e /dev/simgpu$g ] || mknod /dev/simgpu$g c 195 $g; g=$((g + 1)); done
    exec /usr/sbin/slurmd -D -N "$name" ;;
  *) echo "usage: ctld | node <name> <gpus>" >&2; exit 2 ;;
esac
