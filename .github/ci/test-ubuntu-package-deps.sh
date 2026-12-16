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
                    bad_refresh|index_bad_refresh) echo 'E: Invalid archive signature' >&2; exit 100 ;;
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
case " $* " in *' install -y --no-install-recommends python3 xvfb '*) ;; *) exit 96 ;; esac
case " $* " in
    *' --no-download '*)
        echo install >>"$TMP_APT_TEST/trace"
        if [ "$SCENARIO" = dpkg ]; then echo 'E: Sub-process /usr/bin/dpkg returned an error code (1)' >&2; exit 100; fi
        exit 0 ;;
    *' -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true --download-only '*)
        echo redownload >>"$TMP_APT_TEST/trace"
        case "$SCENARIO" in repeat|index_404_after_sync) ;; *) exit 0 ;; esac ;;
    *' --download-only '*)
        echo download >>"$TMP_APT_TEST/trace"
        if [ "$SCENARIO" = ok ] || [ "$SCENARIO" = dpkg ]; then exit 0; fi ;;
    *) exit 96 ;;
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
    PATH="$tmp/bin:$PATH" sh "$here/ubuntu-package-deps.sh" python3 xvfb >"$tmp/output" 2>&1 || status=$?
    trace=$(tr '\n' ' ' <"$tmp/trace")
    if [ "$status" -ne "$expected_status" ] || [ "$trace" != "$expected_trace " ]; then
        printf '%s: expected (%s, %s), got (%s, %s)\n' "$1" "$expected_status" "$expected_trace" "$status" "$trace" >&2
        cat "$tmp/output" >&2
        exit 1
    fi
    case "$trace" in
        *refresh*) grep -Fq 'Revalidating signed indexes once.' "$tmp/output" ;;
        *) ! grep -Fq 'Revalidating signed indexes once.' "$tmp/output" ;;
    esac
    printf '%s: PASS\n' "$1"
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
