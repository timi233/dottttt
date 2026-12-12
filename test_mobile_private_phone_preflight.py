"""Synthetic checks only. The TLS cases never create a DNS query or socket."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from mobile_private_phone_preflight import PrivatePhonePreflightError, preflight_private_phone_transport


_ADDRESS = "192.168.24.6"
_INTERFACES = (_ADDRESS + "/24",)
_HOSTNAME = "agent.home.arpa"
_ORIGIN = "https://" + _ADDRESS + ":8443"
_DNS_ORIGIN = "https://" + _HOSTNAME
_DNS_BINDING = (_HOSTNAME, (_ADDRESS,))
_OPENSSL = shutil.which("openssl")


def proposal(**changes):
    return preflight_private_phone_transport(**({
        "enabled": True, "address": _ADDRESS, "origin": _ORIGIN,
        "trusted_ipv4_interfaces": _INTERFACES,
    } | changes))


class PrivateRoutePolicyTests(unittest.TestCase):
    def denied(self, reason, **changes):
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^" + re.escape(reason) + "$"):
            proposal(**changes)

    def test_disabled_default_does_not_read_or_activate_anything(self):
        with patch("mobile_private_phone_preflight._asset_path",
                   side_effect=AssertionError("unexpected file access")):
            self.assertIsNone(preflight_private_phone_transport(address="8.8.8.8",
                                                                 key_file=object()))
            self.assertIsNone(proposal(enabled=1, key_file=object()))

    def test_non_phone_ipv4_is_not_accepted_as_a_private_interface(self):
        for address in ("127.0.0.1", "0.0.0.0", "255.255.255.255", "8.8.8.8", "100.64.0.2",
                        "169.254.8.2", "192.0.2.3", "224.0.0.1", "172.32.0.4"):
            with self.subTest(address=address):
                self.denied("rfc1918_address_required", address=address,
                            trusted_ipv4_interfaces=(address + "/24",))
        for address in ("[::1]", "::ffff:192.168.24.6", "192.168.024.006", "0xc0a81806",
                        "192.168.24", _ADDRESS + " ", "*"):
            with self.subTest(address=address):
                self.denied("numeric_private_ipv4_required", address=address)

    def test_interface_must_be_one_exact_assigned_host(self):
        for interfaces in (("192.168.24.7/24",), (_ADDRESS + "/24", _ADDRESS + "/25")):
            with self.subTest(interfaces=interfaces):
                self.denied("private_interface_missing_or_ambiguous",
                            trusted_ipv4_interfaces=interfaces)
        self.denied("trusted_ipv4_interfaces_required", trusted_ipv4_interfaces=())
        self.denied("invalid_trusted_interface", trusted_ipv4_interfaces=(_ADDRESS,))
        for address, prefix in ((_ADDRESS, 32), (_ADDRESS, 31), (_ADDRESS, 8),
                                ("192.168.24.0", 24), ("192.168.24.255", 24)):
            with self.subTest(address=address, prefix=prefix):
                self.denied("private_interface_not_phone_host_subnet", address=address,
                            trusted_ipv4_interfaces=(f"{address}/{prefix}",))

    def test_origin_requires_canonical_serialization_and_same_private_ip(self):
        for origin in ("http://" + _ADDRESS, _ORIGIN + "/", _ORIGIN + "#",
                       "https://user@" + _ADDRESS, "https://" + _ADDRESS + ":443",
                       "https://" + _ADDRESS + ":08443", "https://" + _ADDRESS + ":65536",
                       _ORIGIN.upper(), "https://[::1]", _ORIGIN + "\n"):
            with self.subTest(origin=origin):
                self.denied("canonical_https_origin_required", origin=origin)
        for origin in ("https://192.168.24.7", "https://127.0.0.1", "https://8.8.8.8"):
            self.denied("origin_ip_does_not_match_interface", origin=origin)
        self.denied("unexpected_name_binding_for_literal_ip", trusted_name_binding=_DNS_BINDING)

    def test_dns_must_be_unambiguous_and_exactly_owner_pinned(self):
        for host in ("localhost", "agent.localhost", "home", "192.168.024.006", "127.1",
                     "agent.123", "agent.0x123", "agent..arpa", "agent.home.arpa.", "-agent.test"):
            self.denied("unambiguous_dns_name_required", origin="https://" + host)
        for binding in (None, (_HOSTNAME, ()), (_HOSTNAME, ("192.168.24.7",)),
                        (_HOSTNAME, (_ADDRESS, "192.168.24.7")),
                        (_HOSTNAME, (_ADDRESS, _ADDRESS)),
                        ("different.home.arpa", (_ADDRESS,))):
            self.denied("exact_private_name_binding_required", origin=_DNS_ORIGIN,
                        trusted_name_binding=binding)


@unittest.skipUnless(_OPENSSL, "openssl is needed only to generate disposable certificates")
class PrivatePhoneTLSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="dot-private-phone-tls-")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.ca = cls.make_ca("own")
        cls.other_ca = cls.make_ca("other")
        cls.leaf, cls.key = cls.make_leaf("valid", "DNS:" + _HOSTNAME + ", IP:" + _ADDRESS, 10)
        cls.wild_leaf, cls.wild_key = cls.make_leaf("wild", "DNS:*.home.arpa", 20)
        cls.dns_leaf, cls.dns_key = cls.make_leaf("dns", "DNS:" + _HOSTNAME, 30)
        cls.cn_leaf, cls.cn_key = cls.make_leaf("cn", "", 40)
        cls.usage_leaf, cls.usage_key = cls.make_leaf("usage", "DNS:" + _HOSTNAME, 50,
                                                    purpose="clientAuth")

    @classmethod
    def openssl(cls, *args):
        subprocess.run([_OPENSSL, *args], cwd=cls.root, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=20)

    @classmethod
    def make_ca(cls, name):
        conf = cls.root / f"{name}-ca.cnf"
        conf.write_text("[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n"
                        "[dn]\nCN=Synthetic offline test CA " + name + "\n"
                        "[v3]\nbasicConstraints=critical,CA:TRUE\n"
                        "keyUsage=critical,keyCertSign,cRLSign\n"
                        "subjectKeyIdentifier=hash\n", encoding="ascii")
        cls.openssl("req", "-x509", "-new", "-nodes", "-days", "2", "-config", conf,
                    "-newkey", "rsa:2048", "-keyout", cls.root / f"{name}-ca.key",
                    "-out", cls.root / f"{name}-ca.pem")
        return cls.root / f"{name}-ca.pem"

    @classmethod
    def make_leaf(cls, name, san, serial, *, purpose="serverAuth"):
        key, req, leaf = (cls.root / f"{name}.{suffix}" for suffix in ("key", "csr", "pem"))
        conf = cls.root / f"{name}.cnf"
        conf.write_text("basicConstraints=critical,CA:FALSE\n"
                        "keyUsage=critical,digitalSignature,keyEncipherment\n"
                        "extendedKeyUsage=" + purpose + "\n"
                        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
                        + ("subjectAltName=" + san + "\n" if san else ""), encoding="ascii")
        cls.openssl("req", "-new", "-nodes", "-newkey", "rsa:2048", "-subj", "/CN=" + _HOSTNAME,
                    "-keyout", key, "-out", req)
        key.chmod(0o600)
        cls.openssl("x509", "-req", "-in", req, "-CA", cls.ca,
                    "-CAkey", cls.root / "own-ca.key", "-days", "2",
                    "-set_serial", str(serial), "-extfile", conf, "-out", leaf)
        return leaf, key

    def preflight(self, **changes):
        # The trusted verifier here is strictly a synthetic test stand-in,
        # never evidence of an actual Windows key ACL inspection.
        return proposal(**({
            "cert_file": self.leaf, "key_file": self.key, "ca_file": self.ca,
            "verify_private_key_file": lambda path: path.parent == self.root,
        } | changes))

    def test_exact_dns_and_ip_proof_opens_no_route_or_socket(self):
        der = ssl.PEM_cert_to_DER_cert(self.leaf.read_text(encoding="ascii"))
        with patch("socket.socket", side_effect=AssertionError("sockets forbidden")), \
                patch("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden")):
            literal = self.preflight()
            named = self.preflight(origin=_DNS_ORIGIN, trusted_name_binding=_DNS_BINDING)
        self.assertEqual((literal.address, literal.origin, literal.tls_hostname, literal.port),
                         (_ADDRESS, _ORIGIN, _ADDRESS, 8443))
        self.assertEqual((named.address, named.origin, named.tls_hostname, named.port),
                         (_ADDRESS, _DNS_ORIGIN, _HOSTNAME, 443))
        for result in (literal, named):
            self.assertIn(result.local_tls_version, ("TLSv1.2", "TLSv1.3"))
            self.assertEqual(sha256(der).hexdigest(), result.local_leaf_sha256)
            self.assertIs(result.current_loopback_listener_phone_reachable, False)
            self.assertIs(result.physical_phone_route_verified, False)
            self.assertIs(result.physical_phone_tls_trust_verified, False)

    def test_requires_exact_san_not_wildcard_or_common_name(self):
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^exact_tls_subject_alt_name_required$"):
            self.preflight(origin=_DNS_ORIGIN, trusted_name_binding=_DNS_BINDING,
                           cert_file=self.wild_leaf, key_file=self.wild_key)
        for leaf, key in ((self.cn_leaf, self.cn_key), (self.usage_leaf, self.usage_key)):
            with self.assertRaisesRegex(PrivatePhonePreflightError, "^local_tls_identity_not_verified$"):
                self.preflight(origin=_DNS_ORIGIN, trusted_name_binding=_DNS_BINDING,
                               cert_file=leaf, key_file=key)
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^local_tls_identity_not_verified$"):
            self.preflight(cert_file=self.dns_leaf, key_file=self.dns_key)

    def test_requires_client_trust_matching_key_and_exact_target(self):
        for changes in ({"ca_file": self.other_ca}, {"key_file": self.wild_key}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(PrivatePhonePreflightError, "^local_tls_identity_not_verified$"):
                    self.preflight(**changes)
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^local_tls_identity_not_verified$"):
            self.preflight(origin="https://different.home.arpa",
                           trusted_name_binding=("different.home.arpa", (_ADDRESS,)))
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^separate_tls_key_required$"):
            self.preflight(key_file=self.leaf)

    def test_invalid_paths_fail_closed_without_echoing_file_names(self):
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^absolute_local_tls_asset_required$"):
            self.preflight(cert_file=self.root / "sensitive-missing-name.pem")
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^absolute_local_tls_asset_required$"):
            self.preflight(cert_file="relative.pem")
        with self.assertRaisesRegex(PrivatePhonePreflightError, "^bounded_regular_tls_asset_required$"):
            self.preflight(cert_file=self.root)

    @unittest.skipIf(os.name == "nt", "POSIX mode and symlink ownership check")
    def test_key_must_be_owner_only_and_not_linked(self):
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            exported = Path(directory) / "export.key"
            exported.write_bytes(self.key.read_bytes())
            exported.chmod(0o644)
            with self.assertRaisesRegex(PrivatePhonePreflightError,
                                        "^tls_key_not_private_to_local_owner$"):
                self.preflight(key_file=exported)
            link = Path(directory) / "link.key"
            link.symlink_to(self.key)
            with self.assertRaisesRegex(PrivatePhonePreflightError, "^absolute_local_tls_asset_required$"):
                self.preflight(key_file=link)

    def test_unverified_windows_key_acl_fails_closed(self):
        with patch("mobile_private_phone_preflight._WINDOWS", True):
            for verifier in (None, lambda _: False, lambda _: 1):
                with self.assertRaisesRegex(PrivatePhonePreflightError,
                                            "^windows_private_tls_key_acl_not_verified$"):
                    self.preflight(verify_private_key_file=verifier)


if __name__ == "__main__":
    unittest.main()
