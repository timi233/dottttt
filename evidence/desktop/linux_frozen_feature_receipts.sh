#!/usr/bin/env bash
# Hosted, unprivileged verification only: the runtime container mounts /qa
# read-only and contains the installed package, not the checkout/build tree.
set -euo pipefail
umask 077
fail() { printf 'frozen feature receipt: %s\n' "$1" >&2; exit 1; }
[[ "$#" == 1 && "$1" =~ ^[0-9a-f]{64}$ ]] || fail 'expected one package executable SHA-256'
expected=$1
exe=/opt/dottttt/Dottttt
[[ "$(id -u)" != 0 && -d "${HOME:?}" && ! -L "$HOME" && "$(stat -c '%u:%a' "$HOME")" == "$(id -u):700" ]] ||
  fail 'requires a new private unprivileged home'
attest_exe() {
  [[ -f "$exe" && -x "$exe" && ! -L "$exe" && ! -w "$exe" && "$(realpath -e "$exe")" == "$exe" ]] &&
  [[ "$(od -An -N4 -tx1 "$exe" | tr -d ' \n')" == 7f454c46 ]] &&
  [[ "$(sha256sum "$exe" | awk '{print $1}')" == "$expected" ]] || fail 'installed ELF identity changed'
}
scenario() {
  local name=$1 driver=$2 receipt=$3 phasehome log
  shift 3
  phasehome="$(mktemp -d "$HOME/$name.XXXXXX")"
  log="$(mktemp "$HOME/$name-log.XXXXXX")"
  attest_exe
  # A different HOME/display is allocated for each scenario. Neither driver
  # can succeed by returning a skipped unittest or an analog/source receipt.
  (
    cd "$phasehome"
    export HOME="$phasehome"
    timeout -k 8s 150s bash /qa/linux_package_display.sh /usr/bin/python3 -IB "/qa/$driver" "$@" </dev/null
  ) | tee "$log"
  [[ "$(grep -Fxc -- "$receipt" "$log" || :)" == 1 ]] || fail "missing or duplicate $name installed-ELF proof"
  attest_exe
}
scenario archive frozen_archive_x11_acceptance.py 'PASS: installed frozen archive controls' --launch "$exe"
scenario text linux_native_one_shot_external.py 'PASS: installed frozen one-shot controls' "$exe"
