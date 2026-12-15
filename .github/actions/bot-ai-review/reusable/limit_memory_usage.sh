#!/usr/bin/env bash
# Limit the combined memory usage of OpenCode and its child processes:
# - Keep the runner and progress logs outside the limit.
# - Disable swap to avoid slowing the runner.
# - Kill the whole review if it exceeds the limit, so it can be retried.
# - Report the limit and peak memory usage, then remove the temporary cgroup.
set -euo pipefail

LIMIT=$1
OOM_FILE=$2
shift 2
# Create a unique cgroup directory. mktemp replaces the X characters with random ones.
CGROUP=$(sudo -n mktemp -d /sys/fs/cgroup/ai-review.XXXXXXXX)

# The EXIT trap removes the cgroup after success, setup errors, or cancellation.
# shellcheck disable=SC2329
cleanup() {
  # Tools can outlive OpenCode or run in a different process group.
  for _ in {1..20}; do
    printf '1\n' | sudo -n tee "$CGROUP/cgroup.kill" >/dev/null
    if sudo -n rmdir "$CGROUP" 2>/dev/null; then
      return
    fi
    sleep 0.1
  done
  echo "Could not remove the review cgroup" >&2
  exit 1
}
trap 'cleanup' EXIT
# Use the conventional exit codes for interruption (128 + SIGINT) and termination (128 + SIGTERM).
trap 'exit 130' INT
trap 'exit 143' TERM

printf '%s\n' "$LIMIT" | sudo -n tee "$CGROUP/memory.max" >/dev/null
# Disable swap to avoid slowing down the runner when memory runs low.
printf '0\n' | sudo -n tee "$CGROUP/memory.swap.max" >/dev/null
# If the kernel kills a tool for exceeding the limit, stop the whole review.
printf '1\n' | sudo -n tee "$CGROUP/memory.oom.group" >/dev/null
(
  # Enter the cgroup before starting OpenCode, keeping the command unprivileged.
  PID=$BASHPID
  printf '%s\n' "$PID" | sudo -n tee "$CGROUP/cgroup.procs" >/dev/null
  exec "$@"
) &
COMMAND=$!
STATUS=0
wait "$COMMAND" || STATUS=$?

# stdout contains OpenCode's JSON events, so diagnostics must go to stderr.
printf 'Review memory limit: %s MiB' "$((LIMIT / 1024 / 1024))" >&2
if PEAK=$(sudo -n cat "$CGROUP/memory.peak" 2>/dev/null); then
  printf ', peak: %s MiB' "$((PEAK / 1024 / 1024))" >&2
fi
printf '\n' >&2

# Report a review memory limit failure only when the review reaches its own limit
# and the kernel kills a process. A host-wide memory shortage can also kill OpenCode
# while the review is below its limit. In that case oom_kill increases but oom does not.
OOM=$(sudo -n cat "$CGROUP/memory.events.local" | awk '
  $1 == "oom" { oom = $2 }
  $1 == "oom_kill" { killed = $2 }
  END { if (oom && killed) print "yes" }
')
if [ "$OOM" = yes ]; then
  : >"$OOM_FILE"
  exit 1
fi
exit "$STATUS"
