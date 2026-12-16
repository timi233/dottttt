#!/bin/sh
# Called only in the disposable, network-enabled Ubuntu CI dependency image.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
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

apt_ci -o APT::Update::Error-Mode=any update
if output=$(apt_ci --download-only install -y --no-install-recommends "$@" 2>&1); then
    printf '%s\n' "$output"
else
    status=$?
    printf '%s\n' "$output" >&2
    if [ "$status" -ne 100 ] || ! printf '%s\n' "$output" | only_official_archive_404; then
        exit "$status"
    fi
    printf '%s\n' 'Ubuntu archive returned an HTTP 404 for a package. Revalidating signed indexes once.' >&2
    apt_ci -o APT::Update::Error-Mode=any \
        -o Acquire::http::No-Cache=true -o Acquire::http::Max-Age=0 \
        -o Acquire::https::No-Cache=true -o Acquire::https::Max-Age=0 update
    apt_ci -o Acquire::http::No-Cache=true -o Acquire::https::No-Cache=true \
        --download-only install -y --no-install-recommends "$@"
fi
# No second package fetch (or dpkg retry). APT uses the same authenticated
# indexes and cached package objects for this only installation attempt.
apt_ci --no-download install -y --no-install-recommends "$@"
