#!/bin/sh
# Called only in the disposable, network-enabled Ubuntu CI dependency image.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
use_runtime_indexes=false
if [ "${1-}" = --use-runtime-indexes ]; then
    # The build image derives from the already authenticated runtime image.
    use_runtime_indexes=true
    shift
fi
test "$#" -gt 0

apt_ci() {
    apt-get -o Acquire::AllowInsecureRepositories=false \
        -o Acquire::AllowDowngradeToInsecureRepositories=false \
        -o APT::Get::AllowUnauthenticated=false \
        -o APT::Get::Fix-Missing=false "$@"
}

only_official_archive_404() {
    # Exit status 100 is shared by every APT error. Require at least one
    # archive-fetch error, and reject mixed failures or warnings.
    awk '
        /^E: Failed to fetch / {
            if ($5 ~ /^https?:\/\/(security|archive)\.ubuntu\.com\/ubuntu\/pool\/[[:alnum:]\/%+_.~-]+\.deb$/ &&
                $6 == "404" && $7 == "Not" && $8 == "Found") missing = 1
            else other = 1
            next
        }
        /^E: Some files failed to download$/ { next }
        /^E: Unable to fetch some archives, maybe run apt-get update or try with --fix-missing\?$/ { next }
        /^[WE]:/ || /^WARNING:/ { other = 1 }
        END { exit !(missing && !other) }
    '
}

only_official_index_sync() {
    # APT's diagnostic is only a retry hint, not proof of mirror health.
    # Require the exact failure, expected size and SHA-256 from APT, and
    # no additional errors. Do not accept a by-hash object mismatch.
    awk '
        /^E: Failed to fetch / {
            if (pending) other = 1
            url = $5
            detail = $0
            sub(/^E: Failed to fetch [^[:space:]]+[[:space:]]+/, "", detail)
            if (url !~ /^https?:\/\/(archive\.ubuntu\.com\/ubuntu\/dists\/noble-updates|security\.ubuntu\.com\/ubuntu\/dists\/noble-security)\/(main|restricted|universe|multiverse)\/binary-amd64\/Packages\.gz$/ ||
                detail !~ /^File has unexpected size \([0-9]+ != [0-9]+\)\. Mirror sync in progress\?([[:space:]]+\[IP: [[:xdigit:].:]+ [0-9]+\])?$/) {
                other = 1
                next
            }
            seen = 1
            actual = $10
            wanted = $12
            sub(/^\(/, "", actual)
            sub(/\)\.$/, "", wanted)
            if (actual == wanted) other = 1
            pending = 1
            expected = size_ok = digest_ok = 0
            next
        }
        pending && /^[[:space:]]+Hashes of expected file:$/ {
            expected = 1
            next
        }
        pending && expected && /^[[:space:]]+- Filesize:[0-9]+ \[weak\]$/ {
            size_ok = (substr($2, 10) == wanted)
            next
        }
        pending && expected && /^[[:space:]]+- SHA256:[[:xdigit:]]+$/ {
            digest_ok = (length($2) == 71)
            next
        }
        pending && /^[[:space:]]+Release file created at: .+$/ {
            if (!(expected && size_ok && digest_ok)) other = 1
            pending = 0
            next
        }
        /^E: Some index files failed to download\. They have been ignored, or old ones used instead\.$/ {
            summary = 1
            next
        }
        /^[WEN]:/ || /^WARNING:/ || /Hash Sum mismatch|NO_PUBKEY|BADSIG|EXPKEYSIG/ { other = 1 }
        END { exit !(seen && summary && !pending && !other) }
    '
}

revalidate_signed_indexes() {
    apt_ci -o APT::Update::Error-Mode=any \
        -o Acquire::http::No-Cache=true -o Acquire::http::Max-Age=0 \
        -o Acquire::https::No-Cache=true -o Acquire::https::Max-Age=0 update
}

download_with_cache_revalidation() {
    apt_ci -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true \
        --download-only install -y --no-install-recommends "$@"
}

index_revalidated=false
if [ "$use_runtime_indexes" = true ]; then
    printf '%s\n' 'Using the signed indexes from the Ubuntu runtime dependency layer.'
elif output=$(apt_ci -o APT::Update::Error-Mode=any update 2>&1); then
    printf '%s\n' "$output"
else
    status=$?
    printf '%s\n' "$output" >&2
    if [ "$status" -ne 100 ] || ! printf '%s\n' "$output" | only_official_index_sync; then
        exit "$status"
    fi
    printf '%s\n' 'Ubuntu archive returned a package index size mismatch during sync. Revalidating signed indexes once.' >&2
    revalidate_signed_indexes
    index_revalidated=true
fi
# Both causes share one refresh budget in this image layer.
if [ "$index_revalidated" = true ]; then
    download_with_cache_revalidation "$@"
elif output=$(apt_ci --download-only install -y --no-install-recommends "$@" 2>&1); then
    printf '%s\n' "$output"
else
    status=$?
    printf '%s\n' "$output" >&2
    if [ "$status" -ne 100 ] || ! printf '%s\n' "$output" | only_official_archive_404; then
        exit "$status"
    fi
    printf '%s\n' 'Ubuntu archive returned an HTTP 404 for a package. Revalidating signed indexes once.' >&2
    revalidate_signed_indexes
    download_with_cache_revalidation "$@"
fi
# No second package fetch (or dpkg retry). APT uses the same authenticated
# indexes and cached package objects for this only installation attempt.
apt_ci --no-download install -y --no-install-recommends "$@"
