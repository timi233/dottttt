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
case " $* " in
    *' update '*)
        case " $* " in *' -o APT::Update::Error-Mode=any '*) ;; *) exit 96 ;; esac
        case " $* " in
            *' -o Acquire::http::No-Cache=true -o Acquire::http::Max-Age=0 -o Acquire::https::No-Cache=true -o Acquire::https::Max-Age=0 '*)
                echo refresh >>"$TMP_APT_TEST/trace"
                if [ "$SCENARIO" = bad_refresh ]; then echo 'E: Invalid archive signature' >&2; exit 100; fi
                ;;
            *) echo update >>"$TMP_APT_TEST/trace"
                if [ "$SCENARIO" = bad_update ]; then echo 'E: Invalid archive signature' >&2; exit 100; fi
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
        if [ "$SCENARIO" != repeat ]; then exit 0; fi ;;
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
