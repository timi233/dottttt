#!/usr/bin/env bash
# Run package QA inside an already isolated Linux network and mount namespace.
set -euo pipefail
umask 077
ulimit -c 0

fail() { printf 'private X11 fixture: %s\n' "$1" >&2; exit 1; }

[[ "$#" -gt 0 ]] || fail "a QA command is required"
[[ ${DOT_TEST_PARENT_NETNS-} =~ ^net:\[[0-9]+\]$ ]] || fail "missing parent network namespace"
[[ ${DOT_TEST_PARENT_MNTNS-} =~ ^mnt:\[[0-9]+\]$ ]] || fail "missing parent mount namespace"
[[ "$(readlink /proc/self/ns/net)" != "$DOT_TEST_PARENT_NETNS" ]] || fail "network namespace not isolated"
[[ "$(readlink /proc/self/ns/mnt)" != "$DOT_TEST_PARENT_MNTNS" ]] || fail "mount namespace not isolated"
[[ "$(awk -F: 'NR > 2 {gsub(/[[:space:]]/, "", $1); print $1}' /proc/self/net/dev)" == lo ]] || fail "more than the loopback network interface"
[[ "$(wc -l < /proc/self/net/route)" -eq 1 ]] || fail "unexpected IPv4 routes"
! awk 'NF && $NF != "lo" {bad=1} END {exit !bad}' /proc/self/net/ipv6_route || fail "unexpected IPv6 routes"

scratch="$(mktemp -d /tmp/dottttt-display.XXXXXX)"
pid=
cleanup() {
  if [[ -n "$pid" ]]; then
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  rm -f -- "$scratch/Xauthority" "$scratch/xvfb.log"
  rmdir -- "$scratch" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# The caller allocated private mounts or a fresh container. Preserve any
# existing socket; don't delete display locks or change directory permissions.
number=$((160 + RANDOM % 260))
[[ ! -e "/tmp/.X11-unix/X$number" && ! -L "/tmp/.X11-unix/X$number" && ! -e "/tmp/.X$number-lock" ]] ||
  fail "temporary display number already reserved"
auth="$scratch/Xauthority"
: > "$auth"
xauth -q -f "$auth" add ":$number" MIT-MAGIC-COOKIE-1 "$(openssl rand -hex 16)"
Xvfb ":$number" -screen 0 1280x860x24 -nolisten tcp -noreset -auth "$auth" >"$scratch/xvfb.log" 2>&1 &
pid=$!
for _ in {1..60}; do
  if ! kill -0 "$pid" 2>/dev/null; then
    tail -12 "$scratch/xvfb.log" >&2
    fail "Xvfb exited before a window could open"
  fi
  if [[ -S "/tmp/.X11-unix/X$number" ]] &&
     DISPLAY=":$number" XAUTHORITY="$auth" xdpyinfo -display ":$number" >/dev/null 2>&1; then
    export DISPLAY=":$number" XAUTHORITY="$auth" DOTTTTT_TEST_PRIVATE_UNIX_X11=1
    "$@"
    exit 0
  fi
  sleep .1
done
fail "private authenticated display did not become ready"
