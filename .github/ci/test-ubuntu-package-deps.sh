#!/bin/sh
# Offline control-flow and policy tests; no real apt-get is invoked.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
export TMP_APT_TEST="$tmp"
mkdir "$tmp/bin"
cat >"$tmp/bin/apt-get" <<'STUB'
#!/bin/sh
set -eu
test "$LC_ALL:$DEBIAN_FRONTEND" = C:noninteractive
for option in Acquire::AllowInsecureRepositories=false Acquire::AllowDowngradeToInsecureRepositories=false APT::Get::AllowUnauthenticated=false APT::Get::Fix-Missing=false; do
    case " $* " in *" -o $option "*) ;; *) exit 96 ;; esac
done
index_error() {
    origin=archive.ubuntu.com
    path=/ubuntu/dists/noble-updates/main/binary-amd64/Packages.gz
    received=1915025
    expected=1915045
    case "$SCENARIO" in
        index_bad_host) origin=archive.ubuntu.com.invalid ;;
        index_wrong_path) path=/ubuntu/dists/noble-updates/main/binary-amd64/by-hash/SHA256/fake ;;
        index_wrong_arch) path=/ubuntu/dists/noble-updates/main/binary-arm64/Packages.gz ;;
        index_wrong_suite) path=/ubuntu/dists/focal-updates/main/binary-amd64/Packages.gz ;;
        index_same_sizes) received=1915045 ;;
        index_mixed_signature) echo 'W: GPG error: NO_PUBKEY deadbeef' >&2 ;;
        index_expired) echo 'E: Release file is expired' >&2 ;;
        index_mixed_hash) echo 'E: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/noble-updates/restricted/binary-amd64/Packages.gz  Hash Sum mismatch' >&2 ;;
        index_fake_marker) echo 'E: Mirror sync in progress?' >&2; exit 100 ;;
    esac
    echo "E: Failed to fetch http://$origin$path  File has unexpected size ($received != $expected). Mirror sync in progress? [IP: 91.189.91.82 80]" >&2
    echo '   Hashes of expected file:' >&2
    if [ "$SCENARIO" = index_bad_expected ]; then expected=1915010; fi
    echo "    - Filesize:$expected [weak]" >&2
    if [ "$SCENARIO" != index_no_hash ]; then
        echo '    - SHA256:c2eabc4d8ae86b5d217c1ebed8e8896bc9b80eb481bd770a232abd83c616c865' >&2
    fi
    echo '    - SHA1:4d54209261d63e542f455f6936ede0d319534512 [weak]' >&2
    echo '    - MD5Sum:a85449a9b256a2d42920c5888d819260 [weak]' >&2
    if [ "$SCENARIO" != index_no_release ]; then
        echo '   Release file created at: Wed, 16 Dec 2026 15:39:10 +0000' >&2
    fi
    echo 'E: Some index files failed to download. They have been ignored, or old ones used instead.' >&2
    if [ "$SCENARIO" = index_wrong_status ]; then exit 1; fi
    exit 100
}
case " $* " in
    *' update '*)
        case " $* " in *' -o APT::Update::Error-Mode=any '*) ;; *) exit 96 ;; esac
        case " $* " in
            *' -o Acquire::http::No-Cache=true -o Acquire::http::Max-Age=0 -o Acquire::https::No-Cache=true -o Acquire::https::Max-Age=0 '*)
                echo refresh >>"$TMP_APT_TEST/trace"
                case "$SCENARIO" in
                    bad_refresh|index_bad_refresh|builder_bad_refresh) echo 'E: Invalid archive signature' >&2; exit 100 ;;
                    index_repeat) index_error ;;
                esac
                ;;
            *) echo update >>"$TMP_APT_TEST/trace"
                case "$SCENARIO" in
                    bad_update) echo 'E: Invalid archive signature' >&2; exit 100 ;;
                    index_*) index_error ;;
                esac
                ;;
        esac
        exit 0 ;;
esac
case "$SCENARIO" in
    builder_*) packages='python3-venv python3-tk binutils libpython3.12t64' ;;
    *) packages='python3 xvfb' ;;
esac
case " $* " in *" install -y --no-install-recommends $packages "*) ;; *) exit 96 ;; esac
case " $* " in
    *' --no-download '*)
        echo install >>"$TMP_APT_TEST/trace"
        if { [ "$SCENARIO" = dpkg ] || [ "$SCENARIO" = builder_dpkg ]; }; then echo 'E: Sub-process /usr/bin/dpkg returned an error code (1)' >&2; exit 100; fi
        exit 0 ;;
    *' -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true --download-only '*)
        echo redownload >>"$TMP_APT_TEST/trace"
        case "$SCENARIO" in repeat|index_404_after_sync|builder_repeat) ;; *) exit 0 ;; esac ;;
    *' --download-only '*)
        echo download >>"$TMP_APT_TEST/trace"
        case "$SCENARIO" in
            ok|dpkg|builder_ok|builder_dpkg) exit 0 ;;
            builder_no_index) echo 'E: Unable to locate package python3-venv' >&2; exit 100 ;;
        esac ;;
    *) exit 96 ;;
esac
case "$SCENARIO" in
    builder_*)
        if [ "$SCENARIO" = builder_mixed ]; then
            echo 'E: Failed to fetch http://security.ubuntu.com/ubuntu/pool/main/p/python3.12/libpython3.12t64_3.12.3-1ubuntu0.19_amd64.deb  Hash Sum mismatch' >&2
        else
            echo 'E: Failed to fetch http://security.ubuntu.com/ubuntu/pool/main/p/python3.12/libpython3.12t64_3.12.3-1ubuntu0.19_amd64.deb  404  Not Found [IP: 91.189.91.82 80]' >&2
        fi
        echo 'E: Failed to fetch http://security.ubuntu.com/ubuntu/pool/universe/p/python3.12/python3.12-venv_3.12.3-1ubuntu0.19_amd64.deb  404  Not Found [IP: 91.189.91.82 80]' >&2
        echo 'E: Unable to fetch some archives, maybe run apt-get update or try with --fix-missing?' >&2
        exit 100 ;;
esac
host=security.ubuntu.com
scheme=http
code=404
message='Not Found'
case "$SCENARIO" in
    other_host) host=security.ubuntu.com.evil.invalid ;;
    archive_https) host=archive.ubuntu.com; scheme=https ;;
    server_error) code=503; message='Service Unavailable' ;;
    signature) echo 'W: Invalid archive signature' >&2 ;;
    mixed) echo 'E: Failed to fetch http://security.ubuntu.com/ubuntu/pool/main/y/y_1_all.deb  403  Forbidden' >&2 ;;
esac
if [ "$SCENARIO" = wrong_path ]; then
    echo "E: Failed to fetch $scheme://$host/ubuntu/dists/noble/InRelease  $code  $message" >&2
elif [ "$SCENARIO" = no_fetch ]; then
    echo "E: Package not found (HTTP 404)" >&2
else
    echo "E: Failed to fetch $scheme://$host/ubuntu/pool/main/p/python3.12/libpython3.12-minimal_3.12.3-1ubuntu0.19_amd64.deb  $code  $message [IP: 91.189.91.82 80]" >&2
fi
echo 'E: Some files failed to download' >&2
if [ "$SCENARIO" = wrong_status ]; then exit 1; fi
exit 100
STUB
chmod 0755 "$tmp/bin/apt-get"

run_case() {
    export SCENARIO="$1"
    expected_status=$2
    expected_trace=$3
    : >"$tmp/trace"
    status=0
    case "$SCENARIO" in
        builder_*) set -- --use-runtime-indexes python3-venv python3-tk binutils libpython3.12t64 ;;
        *) set -- python3 xvfb ;;
    esac
    PATH="$tmp/bin:$PATH" sh "$here/ubuntu-package-deps.sh" "$@" >"$tmp/output" 2>&1 || status=$?
    trace=$(tr '\n' ' ' <"$tmp/trace")
    if [ "$status" -ne "$expected_status" ] || [ "$trace" != "$expected_trace " ]; then
        printf '%s: expected (%s, %s), got (%s, %s)\n' "$SCENARIO" "$expected_status" "$expected_trace" "$status" "$trace" >&2
        cat "$tmp/output" >&2
        exit 1
    fi
    case "$trace" in
        *refresh*) grep -Fq 'Revalidating signed indexes once.' "$tmp/output" ;;
        *) ! grep -Fq 'Revalidating signed indexes once.' "$tmp/output" ;;
    esac
    printf '%s: PASS\n' "$SCENARIO"
}
run_case ok 0 'update download install'
run_case matched_404 0 'update download refresh redownload install'
run_case archive_https 0 'update download refresh redownload install'
run_case repeat 100 'update download refresh redownload'
run_case bad_refresh 100 'update download refresh'
run_case other_host 100 'update download'
run_case wrong_path 100 'update download'
run_case server_error 100 'update download'
run_case signature 100 'update download'
run_case mixed 100 'update download'
run_case no_fetch 100 'update download'
run_case wrong_status 1 'update download'
run_case bad_update 100 'update'
run_case dpkg 100 'update download install'
run_case index_sync 0 'update refresh redownload install'
run_case index_repeat 100 'update refresh'
run_case index_bad_refresh 100 'update refresh'
run_case index_404_after_sync 100 'update refresh redownload'
run_case index_mixed_signature 100 'update'
run_case index_mixed_hash 100 'update'
run_case index_expired 100 'update'
run_case index_bad_host 100 'update'
run_case index_wrong_path 100 'update'
run_case index_wrong_arch 100 'update'
run_case index_wrong_suite 100 'update'
run_case index_same_sizes 100 'update'
run_case index_no_hash 100 'update'
run_case index_bad_expected 100 'update'
run_case index_no_release 100 'update'
run_case index_fake_marker 100 'update'
run_case index_wrong_status 1 'update'
run_case builder_ok 0 'download install'
run_case builder_404 0 'download refresh redownload install'
run_case builder_repeat 100 'download refresh redownload'
run_case builder_bad_refresh 100 'download refresh'
run_case builder_mixed 100 'download'
run_case builder_no_index 100 'download'
run_case builder_dpkg 100 'download install'

# Guard the independent replay image, and the builder's stop-before-venv
# boundary: the mounted helper runs as a standalone command under set -e.
awk '
    /^FROM .* AS runtime$/ { stage = "runtime" }
    /^FROM runtime AS build$/ { stage = "build" }
    /^RUN --mount=type=bind,source=ubuntu-package-deps.sh,target=\/tmp\/ubuntu-package-deps.sh / {
        bind[stage]++
    }
    /^[[:space:]]+set -eux; / { errexit[stage]++ }
    /^[[:space:]]+sh \/tmp\/ubuntu-package-deps.sh / {
        called[stage]++
        if (stage == "build" && $0 !~ / --use-runtime-indexes python3-venv python3-tk binutils libpython3\.12t64;[[:space:]]*\\$/) bad = 1
    }
    stage == "runtime" && /--use-runtime-indexes|python3-venv|libpython3\.12t64|\/opt\/dot-build/ { bad = 1 }
    stage == "build" && /apt-get/ { bad = 1 }
    stage == "build" && /^[[:space:]]+test -s \/usr\/lib\/x86_64-linux-gnu\/libpython3\.12\.so\.1\.0 / { lib++ }
    END { exit !(bind["runtime"] == 1 && bind["build"] == 1 && errexit["build"] == 1 &&
                 called["runtime"] == 1 && called["build"] == 1 && lib == 1 && !bad) }
' "$here/linux-packages.Dockerfile"
printf '%s\n' 'runtime/build mount and fail-stop boundary: PASS'
