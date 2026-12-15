#!/bin/sh
# The tests put this script on a subprocess's PATH as "sudo". The system sudo is unchanged.
# It simulates cgroup operations without root access. $1 is -n and $2 is the command.
case "$2" in
  mktemp) printf "%s/cgroup\n" "$RUNNER_TEMP";;
  tee) cat >/dev/null;;
  cat)
    case "$3" in
      */memory.peak) [ -n "$MEMORY_PEAK" ] || exit 1; printf "%s\n" "$MEMORY_PEAK";;
      *) printf "oom %s\noom_kill %s\n" "$OOM" "$OOM_KILL";;
    esac;;
  rmdir) exit 0;;
  *) exit 1;;
esac
