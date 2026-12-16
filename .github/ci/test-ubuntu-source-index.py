"""Offline classification tests; never invoke APT or access the network."""
from pathlib import Path
import runpy
import unittest


eligible = runpy.run_path(str(Path(__file__).with_name("ubuntu-source-index.py")))["eligible"]
DETAIL = """File has unexpected size (1549324 != 1549340). Mirror sync in progress? [IP: 192.0.2.10 443]
Hashes of expected file:
- Filesize:1549340 [weak]
- SHA256:9830cf2209fe3bd3df163135e61745eb196c0caa4effb4e48da9231de3def4ff
- SHA1:802300d7a1011fb06da230866a760014d3f118ee [weak]
- MD5Sum:45107692660f4667dd86c385115dd372 [weak]
Release file created at: Wed, 16 Dec 2026 15:39:10 +0000"""
URL = "https://archive.ubuntu.com/ubuntu/dists/noble-updates/main/binary-amd64/Packages.xz"
LOG = f"""Get:1 https://security.ubuntu.com/ubuntu noble-security InRelease [126 kB]
Ign:16 https://archive.ubuntu.com/ubuntu noble-updates/main amd64 Packages
Err:16 https://archive.ubuntu.com/ubuntu noble-updates/main amd64 Packages
{DETAIL}
Fetched 29.5 MB in 41s (716 kB/s)
Reading package lists...
E: Failed to fetch {URL}  {DETAIL}
E: Some index files failed to download. They have been ignored, or old ones used instead.
"""


class IndexHint(unittest.TestCase):
    def test_one_signed_archive_size_diagnostic(self):
        self.assertTrue(eligible(LOG))

    def test_foreign_or_immutable_path(self):
        for old, new in (("https:", "http:"), ("ubuntu.com", "ubuntu.com.invalid"),
                         ("noble-updates", "noble-security"), ("binary-amd64", "binary-arm64"),
                         ("Packages.xz", "Packages.gz"), ("Packages.xz", "by-hash/SHA256/abcd")):
            self.assertFalse(eligible(LOG.replace(URL, URL.replace(old, new))))

    def test_partial_or_inconsistent_evidence(self):
        for original, replacement in (
            ("1549324", "1549340"), ("Filesize:1549340", "Filesize:1"),
            ("- SHA256:", "- SHA1:"), ("9830cf", "9820cf"),
            ("Release file created at:", "No release:"),
            ("File has unexpected size", "Hash Sum mismatch"),
            ("E: Some index files", "E: Invalid index files"),
        ):
            self.assertFalse(eligible(LOG.replace(original, replacement, 1)))
            if original != "9830cf":
                self.assertFalse(eligible(LOG.replace(original, replacement)))

    def test_mixed_failures(self):
        for other in ("W: GPG error NO_PUBKEY", "E: BADSIG", "N: Expired release",
                      "Hash Sum mismatch", "Err:2 Connection failed", "401 Unauthorized",
                      "Certificate verification failed", "Could not resolve host", LOG):
            self.assertFalse(eligible(other + "\n" + LOG))
            self.assertFalse(eligible(LOG + other + "\n"))


if __name__ == "__main__":
    unittest.main()
