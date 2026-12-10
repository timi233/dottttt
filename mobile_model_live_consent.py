"""Trusted app-local authorization for one model-enabled device/thread scope.

No route, provider, assistant history, session-cookie issuance or publication.
The HTTPS boundary must preserve exact Origin multiplicity and supply its
pinned listener object, never a listener derived from a client or proxy header.
A consent reference identifies a particular owner decision; it is not an
authorization factor. Neither construction nor grant sends anything to a phone.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest, digest as hmac_digest
import sqlite3

from mobile_grants import MobileGrantStore, _ID, _match
from mobile_readonly_protocol import TrustedMobileEndpoint
from mobile_sessions import IDLE_SESSION_TTL_S, _TOKEN, _digest, _valid


MODEL_CONSENT_TTL_S = 15 * 60
MAX_MODEL_CONSENTS_PER_DEVICE = 8


def _key(value):
    return type(value) is bytes and len(value) == 32


@dataclass(frozen=True, repr=False)
class LocalModelConsentReceipt:
    """Local owner only. A generation reference is never a bearer credential."""
    reference: str
    expires_at: int


@dataclass(frozen=True, repr=False, eq=False)
class MobileModelAuthority:
    """Internal lease identity only; do not serialize or keep across restart."""
    _issuer: object
    _device_id: str
    _thread_id: str
    _session_digest: bytes
    _generation: int
    expires_at: int
    origin_binding: bytes


class MobileModelLiveConsent:
    """A single trusted scope, key and listener; model authority is off by default.

    For admission/claim/context/fenced completion, use the context manager
    spanning just the short local store operation. SQLite serializes it with
    revocation even if a different store connection performs revocation. Use
    lock order mobile DB -> assistant DB. Never run provider work, wait for a
    client or perform network I/O inside the scope. After returning from the
    provider, revalidate again in the same short section as publication.
    """

    def __init__(self, grants, *, endpoint, binding_key, enabled=False):
        if type(grants) is not MobileGrantStore or type(endpoint) is not TrustedMobileEndpoint or not _key(binding_key):
            raise ValueError("fixed local grants, HTTPS endpoint and binding key required")
        self._grants = grants
        self._sessions = grants._sessions
        self._workspace = grants._workspace
        self._endpoint = endpoint
        self._binding_key = binding_key
        self._issuer = object()
        self._enabled = enabled is True
        if self._enabled:
            with self._sessions._tx() as db:
                if not grants._bound(db):
                    raise ValueError("wrong fixed workspace")
                # AUTOINCREMENT is deliberate: revoking and immediately
                # regranting exact resources cannot reissue the same generation.
                db.execute("""CREATE TABLE IF NOT EXISTS mobile_model_send_consent(
                    generation INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL, UNIQUE(device_id,thread_id))""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_model_thread_cleanup
                    AFTER DELETE ON mobile_object_grant WHEN OLD.kind='thread' BEGIN
                      DELETE FROM mobile_model_send_consent
                        WHERE device_id=OLD.device_id AND thread_id=OLD.object_id;
                    END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_model_device_cleanup
                    AFTER DELETE ON mobile_device BEGIN
                      DELETE FROM mobile_model_send_consent WHERE device_id=OLD.device_id;
                    END""")
                db.execute("""DELETE FROM mobile_model_send_consent WHERE NOT EXISTS (
                    SELECT 1 FROM mobile_object_grant g
                    JOIN mobile_device d ON d.device_id=g.device_id
                    WHERE g.device_id=mobile_model_send_consent.device_id
                      AND g.kind='thread' AND g.object_id=mobile_model_send_consent.thread_id)""")

    def _now(self, db):
        if not self._grants._bound(db):
            return None
        return self._sessions._checked_time(db)

    def _hmac(self, tag, device, thread, row, generation):
        # Each field is fixed/canonical or length-framed. A pairing token or
        # CSRF proof is never persisted by or directly encoded in this module.
        fields = (self._workspace.encode("ascii"), self._endpoint.origin.encode("ascii"),
                  bytes.fromhex(device), bytes.fromhex(thread), row["session_digest"],
                  row["csrf_digest"], generation.to_bytes(8, "big"))
        payload = b"".join(len(item).to_bytes(2, "big") + item for item in fields)
        return hmac_digest(self._binding_key, b"dot.mobile.model.v1\0" + tag + b"\0" + payload,
                           sha256)

    @staticmethod
    def _device(db, device_id, thread, now):
        return db.execute("""SELECT d.* FROM mobile_device d
            JOIN mobile_object_grant g ON g.device_id=d.device_id
            WHERE d.device_id=? AND g.kind='thread' AND g.object_id=?
              AND d.absolute_expires_at>? AND d.idle_expires_at>?""",
                          (device_id, thread, now, now)).fetchone()

    @staticmethod
    def _consent(db, device_id, thread, now):
        return db.execute("""SELECT generation,expires_at FROM mobile_model_send_consent
                   WHERE device_id=? AND thread_id=? AND expires_at>?""",
                          (device_id, thread, now)).fetchone()

    def grant_send(self, device_id, thread_id, *, confirmed=False):
        """Native owner only, after explicitly approving model use on this thread."""
        if (not self._enabled or confirmed is not True or not _match(_ID, device_id)
                or not _match(_ID, thread_id)):
            return None
        try:
            with self._sessions._tx() as db:
                now = self._now(db)
                device = self._device(db, device_id, thread_id, now) if now is not None else None
                if device is None:
                    return None
                db.execute("DELETE FROM mobile_model_send_consent WHERE device_id=? AND expires_at<=?",
                           (device_id, now))
                current = self._consent(db, device_id, thread_id, now)
                count = db.execute("SELECT count(*) FROM mobile_model_send_consent WHERE device_id=?",
                                   (device_id,)).fetchone()[0]
                if current is None and count >= MAX_MODEL_CONSENTS_PER_DEVICE:
                    return None
                db.execute("DELETE FROM mobile_model_send_consent WHERE device_id=? AND thread_id=?",
                           (device_id, thread_id))
                expiry = min(now + MODEL_CONSENT_TTL_S, device["absolute_expires_at"])
                generation = db.execute("""INSERT INTO mobile_model_send_consent
                    (device_id,thread_id,expires_at) VALUES(?,?,?)""",
                                        (device_id, thread_id, expiry)).lastrowid
                reference = self._hmac(b"decision-ref", device_id, thread_id, device, generation).hex()
                return LocalModelConsentReceipt(reference, expiry)
        except (sqlite3.Error, ValueError, TypeError, OverflowError):
            return None

    def revoke_send(self, device_id, thread_id):
        """Native owner only: delete exactly the model permission, not read scope."""
        if not self._enabled or not _match(_ID, device_id) or not _match(_ID, thread_id):
            return False
        try:
            with self._sessions._tx() as db:
                return self._grants._bound(db) and db.execute("""DELETE FROM mobile_model_send_consent
                    WHERE device_id=? AND thread_id=?""", (device_id, thread_id)).rowcount == 1
        except sqlite3.Error:
            return False

    @contextmanager
    def _checked_section(self, check):
        # Normalize DB entry/check failures only. Do not swallow caller
        # exceptions or a commit failure from inside the customer's section.
        with ExitStack() as stack:
            try:
                db = stack.enter_context(self._sessions._tx())
                result = check(db)
            except (sqlite3.Error, ValueError, TypeError, OverflowError):
                stack.close()
                yield None
                return
            yield result

    @contextmanager
    def submission(self, *, received_on, origin, session_secret, csrf_secret,
                   thread_id, consent_reference):
        """Yield an internal authority for only a short, explicit submission.

        Consent reference must be the exact accepted generation, not a value
        recalculated for the request after an owner revokes or regrants.
        The caller must independently enforce the narrow request method/path and
        exact raw Host, Origin multiplicity, JSON framing and size policy.
        """
        if (not self._enabled or received_on is not self._endpoint or type(origin) is not str
                or origin != self._endpoint.origin or not _match(_ID, thread_id)
                or type(consent_reference) is not str or len(consent_reference) != 64
                or any(c not in "0123456789abcdef" for c in consent_reference)
                or not _valid(_TOKEN, session_secret) or not _valid(_TOKEN, csrf_secret)):
            yield None
            return
        session_digest, csrf_digest = _digest("session", session_secret), _digest("csrf", csrf_secret)

        def check(db):
            now = self._now(db)
            if now is None:
                return None
            row = db.execute("SELECT device_id FROM mobile_device WHERE session_digest=?",
                             (session_digest,)).fetchone()
            if row is None:
                return None
            device_id = row["device_id"]
            device = self._device(db, device_id, thread_id, now)
            consent = self._consent(db, device_id, thread_id, now)
            if device is None or consent is None or not compare_digest(csrf_digest, device["csrf_digest"]):
                return None
            gen = consent["generation"]
            expected = self._hmac(b"decision-ref", device_id, thread_id, device, gen).hex()
            if not compare_digest(expected, consent_reference):
                return None
            # Only accepted interactive writes renew idle time. Internal
            # probes/completion never keep a user's session alive.
            db.execute("UPDATE mobile_device SET idle_expires_at=? WHERE device_id=?",
                       (min(device["absolute_expires_at"], now + IDLE_SESSION_TTL_S), device_id))
            binding = self._hmac(b"storage-binding", device_id, thread_id, device, gen)
            return MobileModelAuthority(self._issuer, device_id, thread_id, session_digest,
                                        gen, consent["expires_at"], binding)

        with self._checked_section(check) as authority:
            yield authority

    @contextmanager
    def revalidate(self, authority):
        """Yield the same exact live authority through a short local operation."""
        if (not self._enabled or type(authority) is not MobileModelAuthority
                or authority._issuer is not self._issuer or not _key(authority.origin_binding)):
            yield None
            return

        def check(db):
            now = self._now(db)
            if now is None or authority.expires_at <= now:
                return None
            device_id, thread_id = authority._device_id, authority._thread_id
            device = self._device(db, device_id, thread_id, now)
            consent = self._consent(db, device_id, thread_id, now)
            if (device is None or consent is None or consent["generation"] != authority._generation
                    or consent["expires_at"] != authority.expires_at
                    or not compare_digest(device["session_digest"], authority._session_digest)):
                return None
            expected = self._hmac(b"storage-binding", device_id, thread_id, device, consent["generation"])
            return authority if compare_digest(authority.origin_binding, expected) else None

        with self._checked_section(check) as current:
            yield current

    def probe(self, authority):
        """Short liveness check, suitable for a model-call gate; not publication."""
        with self.revalidate(authority) as current:
            return current.origin_binding if current is not None else None
