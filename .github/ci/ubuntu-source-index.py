"""Admit one HTTPS refresh hint, never authenticate an index here.

The Ubuntu source runner uses Packages.xz, unlike the container's .gz.
Only the observed mutable path qualifies. All other diagnostics fail closed.
"""
import re
import sys


PROGRESS = re.compile(
    r"(?:Get|Hit|Ign):[0-9]+ https://(?:archive\.ubuntu\.com/ubuntu noble(?:-updates)?"
    r"|security\.ubuntu\.com/ubuntu noble-security)"
    r"(?: InRelease|/(?:main|universe) (?:amd64 (?:Packages|c-n-f Metadata)|Translation-en))"
    r"(?: \[[0-9.]+ [kMG]?B\])?"
)
FAILURE = re.compile(
    r"Err:[0-9]+ https://archive\.ubuntu\.com/ubuntu noble-updates/main amd64 Packages\n"
    r"(?P<detail>File has unexpected size \((?P<got>0|[1-9][0-9]*) != (?P<want>[1-9][0-9]*)\)\. "
    r"Mirror sync in progress\? \[IP: [0-9a-fA-F.:]+ 443\]\n"
    r"Hashes of expected file:\n"
    r"- Filesize:(?P=want) \[weak\]\n"
    r"- SHA256:[0-9a-f]{64}\n"
    r"- SHA1:[0-9a-f]{40} \[weak\]\n"
    r"- MD5Sum:[0-9a-f]{32} \[weak\]\n"
    r"Release file created at: [A-Z][a-z]{2}, [ 0-9][0-9] [A-Z][a-z]{2} "
    r"[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} \+0000)\n"
    r"Fetched [0-9.]+ [kMG]?B in [0-9]+s \([0-9.]+ [kMG]?B/s\)\n"
    r"Reading package lists\.\.\.\n"
    r"E: Failed to fetch https://archive\.ubuntu\.com/ubuntu/dists/noble-updates/main/"
    r"binary-amd64/Packages\.xz  (?P=detail)\n"
    r"E: Some index files failed to download\. They have been ignored, or old ones used instead\."
)


def eligible(output):
    # Require the same size and digest evidence twice, with no mixed errors.
    # Do not discard unrecognized lines, including warnings or other targets.
    lines = [line.strip() for line in output.splitlines()]
    start = next((i for i, line in enumerate(lines) if not PROGRESS.fullmatch(line)), len(lines))
    match = FAILURE.fullmatch("\n".join(lines[start:]))
    return bool(match and match["got"] != match["want"])


if __name__ == "__main__":
    sys.exit(0 if eligible(sys.stdin.read()) else 1)
