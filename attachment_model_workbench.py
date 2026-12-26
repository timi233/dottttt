"""Local owner desktop assembly for explicitly enabled attachment suggestions.

No HTTP route, model discovery, automatic execution or raw reply persistence.
The selected localhost service is the service the owner configured; its
identity beyond that address/configuration is not authenticated by this layer.
"""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import stat
from threading import Lock, current_thread, main_thread
from uuid import uuid4

from attachment_model_owner import AttachmentModelOwner, DesktopSelection
from attachment_model_transport import LocalModelConfig, prepare_grouped_request
from attachment_model_projection import project_reply
from attachment_typed_projection import project_typed_reply
from attachment_typed_sources import TypedSourceError
from desktop_local_model_settings import LocalModelPreferences


def _identity(path, *, directory=False):
    p = Path(path)
    if p.resolve(strict=True) != p:
        raise ValueError("local workspace identity changed")
    info = p.lstat()
    good = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not good or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("ordinary attachment review requires a private owned local workspace")
    return info.st_dev, info.st_ino


def _settings_stamp(db):
    p = db.parent / "model-preferences" / "startup-v1.json"
    _identity(p.parent, directory=True)
    result = _identity(p)
    s = p.lstat()
    return (*result, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


@dataclass(frozen=True, repr=False)
class ReviewResult:
    kind: str
    owner_text: str = ""


class ProductAttachmentBackend:
    """One ordinary native launch, exact owned workbench, no HTTP authority."""

    def __init__(self, workbench, db, prefs, *, assistant_port, live):
        if current_thread() is not main_thread() or not callable(live):
            raise ValueError("native attachment owner required")
        self._wb, self._db, self._prefs = workbench, Path(db), prefs
        if self._wb.db_path != self._db or type(prefs) is not LocalModelPreferences:
            raise ValueError("workspace binding mismatch")
        self._stamp = _identity(self._db)
        self._parent = _identity(self._db.parent, directory=True)
        self._live = live
        self._port = assistant_port
        self._lock = Lock()
        self._closed = self._retired_config = False
        self._selected = self._lease = None
        self._owner = None
        self._snapshot = prefs.load()
        self._config = self._config_stamp = self._generation = None
        chosen = self._snapshot.selection
        mode = getattr(chosen, "attachment_review_mode", "off")
        if chosen is not None and mode in ("json", "gbnf") and chosen.port != assistant_port:
            try:
                before = _settings_stamp(self._db)
                if prefs.load() != self._snapshot or _settings_stamp(self._db) != before:
                    raise ValueError("configuration changed")
                self._config_stamp = before
                self._config = LocalModelConfig(chosen.name, chosen.port, mode == "gbnf")
                self._generation = sha256((uuid4().hex + self._snapshot.revision + mode).encode()).hexdigest()
                self._owner = AttachmentModelOwner(self._wb, self._current_selection)
            except (OSError, ValueError, TypeError):
                self._config = self._owner = None

    def _alive(self):
        try:
            return (not self._closed and self._live() is True and not self._wb.stop.is_set()
                    and self._wb.db_path == self._db and _identity(self._db) == self._stamp
                    and _identity(self._db.parent, directory=True) == self._parent)
        except (OSError, ValueError, RuntimeError):
            return False

    def _configuration_current(self):
        if self._retired_config or self._config is None or not self._alive():
            return False
        try:
            before = _settings_stamp(self._db)
            return (before == self._config_stamp and self._prefs.load() == self._snapshot
                    and _settings_stamp(self._db) == before)
        except (OSError, ValueError, RuntimeError):
            return False

    def _current_selection(self):
        # Called from worker/consent boundaries: no Tk access. Never hold our
        # lock while invoking the workbench or owner.
        with self._lock:
            selection = self._selected
        if selection is None or not self._configuration_current():
            return None
        with self._lock:
            return selection if self._selected is selection and not self._closed else None

    def available(self):
        return self._config is not None and not self._retired_config and self._alive()

    def source_eligibility(self, thread, task, revision):
        # Metadata-only optional affordance: independent of model settings.
        # It does not create or replace an active owner lease.
        if current_thread() is not main_thread() or not self._alive():
            return "unavailable"
        from attachment_model_owner import source_eligibility
        try:
            return source_eligibility(self._wb, thread, task, revision)
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return "unavailable"

    def field_preview(self, thread, task, revision):
        self._field_offer = None
        if current_thread() is not main_thread() or not self._alive():
            return None
        from attachment_model_owner import native_field_preview
        try:
            self._field_offer = native_field_preview(self._wb, thread, task, revision)
            return self._field_offer
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return None

    def field_material(self, offer):
        # Only a field explicitly entered on this exact stock native view.
        # No HTTP, model permission or durable record, including on success.
        if (current_thread() is not main_thread() or offer is None or
                offer is not getattr(self, "_field_offer", None) or not self._alive()):
            return None
        self._field_offer = None
        from attachment_model_owner import native_field_material
        try:
            return native_field_material(self._wb, offer)
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return None

    def field_unchanged(self, offer, stamp):
        if current_thread() is not main_thread() or not self._alive():
            return False
        from attachment_model_owner import native_field_unchanged
        try:
            return native_field_unchanged(self._wb, offer, stamp)
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return False

    def setup_needed(self):
        return (self._alive() and self._config is None and not self._retired_config
                and self._snapshot.status in ("missing", "offline", "configured"))

    def retire_configuration(self):
        # Opening the real settings form invalidates this generation even if
        # the owner later restores an identical name/port. New settings apply
        # next launch only, never to an outstanding request.
        with self._lock:
            self._retired_config = True
            lease = self._lease
        if lease is not None:
            lease.close()

    def open(self, thread, task, revision):
        if current_thread() is not main_thread() or not self._configuration_current() or self._owner is None:
            return None
        with self._lock:
            previous = self._lease
        if previous is not None:
            previous.close()
        try:
            selected = DesktopSelection(thread, task, revision, self._config.model,
                                        self._config.port, self._generation, self._config.grammar)
            with self._lock:
                self._selected = selected
            review = self._owner.begin()
            if review is None or self._current_selection() is not selected:
                raise ValueError("stale selection")
            lease = _Lease(self, selected, review)
            with self._lock:
                if self._selected is not selected or self._closed:
                    raise ValueError("stale selection")
                self._lease = lease
            return lease
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            with self._lock:
                self._selected = None
            self._owner.revoke()
            return None

    def _retire(self, lease):
        with self._lock:
            if self._lease is not lease:
                return
            self._selected = self._lease = None
        self._owner.revoke()

    def close(self):
        with self._lock:
            self._closed = True
            self._selected = self._lease = None
        if self._owner is not None:
            self._owner.close()


class _Lease:
    def __init__(self, backend, selected, review):
        from ordinary_attachment_model_entry import AttachmentModelPreview
        self._backend, self._selected, self._review = backend, selected, review
        self._lock = Lock()
        self._permit = None
        self._closed = self._begun = False
        self.prior_status = review.prior_status
        self.preview = AttachmentModelPreview(review.question,
            tuple((n, h) for n, _size, h in review.sources),
            selected.model, selected.port, selected.grammar)

    def current(self):
        with self._lock:
            if self._closed:
                return False
        try:
            return (self._backend._current_selection() is self._selected
                    and self._backend._owner.current(self._review) is True)
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return False

    def approve(self):
        if current_thread() is not main_thread() or self.prior_status is not None or not self.current():
            return False
        with self._lock:
            if self._closed or self._permit is not None or self._begun:
                return False
        try:
            permit = self._backend._owner.allow(self._review, confirmed=True)
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            return False
        if permit is None or permit is False:
            return False
        with self._lock:
            if self._closed or self._permit is not None or self._begun:
                return False
            self._permit = permit
        return True

    def run_once(self):
        with self._lock:
            if self._closed or self._begun or self._permit is None:
                return ReviewResult("unavailable")
            permit = self._permit
            self._begun = True
        owner = self._backend._owner
        config = self._backend._config
        claimed = False
        outcome = "unavailable"
        projection = None
        failure = "unavailable"
        typed = any(n.lower().endswith((".docx", ".xlsx")) for n, _size, _digest in self._review.sources)
        try:
            def build(review, question, originals):
                nonlocal failure
                try:
                    return prepare_grouped_request(config, question, originals,
                        sealed_manifest=tuple((n,h) for n,_size,h in review.sources))
                except TypedSourceError:
                    failure = "unsupported_source"
                    raise
            prepared = owner.prepare(permit, build)
            if prepared is None:
                return ReviewResult(failure if self.current() else "revoked")

            def claim(intent):
                nonlocal claimed
                if prepared.claim_send(intent) is True:
                    claimed = True
                    return True
                return False

            response = prepared.request.send(claim)
            outcome = response.state if response.state in (
                "received", "incomplete", "deadline", "invalid_response", "unavailable") else "unavailable"
            failure = {"deadline": "timeout", "incomplete": "incomplete",
                        "invalid_response": "invalid_response", "unavailable": "connection_unavailable",
                        "not_authorized": "revoked", "already_used": "already_attempted"}.get(response.state, "unavailable")
            if response.state == "received" and claimed and type(response.raw_reply) is str:
                # A complete reply is not a connectivity failure. No result may
                # cross this boundary until the owner verifies the originals.
                failure = "withheld"
                def verify(review, question, originals):
                    project = project_typed_reply if typed else project_reply
                    return project(question.encode("utf-8"), originals, response.raw_reply,
                        sealed_manifest=tuple((n,h) for n,_size,h in review.sources),
                        question_sha256=sha256(question.encode("utf-8")).hexdigest())
                projection = owner.verify(permit, verify)
                if projection is None or projection.kind not in (
                        "source_excerpts", "literal_field_agreement", "candidate_insufficient"):
                    outcome = "withheld"
                    projection = None
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            if claimed:
                outcome = "withheld"
            projection = None
        finally:
            if claimed:
                try:
                    if owner.finish(permit, outcome) is False:
                        projection, failure = None, "unavailable"
                except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
                    projection, failure = None, "unavailable"
        if not self.current():
            return ReviewResult("revoked")
        if projection is not None and projection.kind in (
                "source_excerpts", "literal_field_agreement", "candidate_insufficient"):
            return ReviewResult(projection.kind, projection.owner_text)
        return ReviewResult(failure)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._permit = None
        self._backend._retire(self)


class NativeProductControls:
    """Mounted only by the ordinary private Unix native launcher."""
    def __init__(self, app, service, db):
        import tkinter as tk
        from ordinary_attachment_model_entry import install_product_attachment_entry
        self._app = app
        self._service = service
        server = service.server
        wb = server.workbench
        port = server.server_port
        self._dialog = None
        self._prefs = LocalModelPreferences(db.parent)

        def live():
            return (service.server is server and not service.finished.is_set()
                    and service.worker.is_alive() and server.workbench is wb
                    and server.server_address[0] == "127.0.0.1" and server.server_port == port)

        self._backend = ProductAttachmentBackend(wb, db, self._prefs, assistant_port=port, live=live)
        self._entry = install_product_attachment_entry(app, self._backend, open_settings=self.open_settings)
        if self._entry is None:
            self._backend.close()
            raise ValueError("could not bind ordinary local attachment controls")
        self._menu = tk.Menu(app.root)
        local = tk.Menu(self._menu, tearoff=False)
        local.add_command(label="本机模型设置…", command=self.open_settings)
        self._menu.add_cascade(label="本机服务", menu=local)
        app.root.configure(menu=self._menu)

    def open_settings(self):
        from desktop_local_model_settings import DEFAULT_MODEL_URL, ModelLaunch
        from desktop_local_model_dialog import LocalModelDialog
        self._backend.retire_configuration()
        self._entry.dismiss()
        if self._dialog is not None and self._dialog.window.winfo_exists():
            self._dialog.window.deiconify()
            self._dialog.window.lift()
            return
        # The ordinary chat remains offline; enabling an attachment capability
        # never enables chat history or text model use implicitly.
        self._dialog = LocalModelDialog(self._app.root, self._prefs,
                                        ModelLaunch(None, DEFAULT_MODEL_URL, "offline"),
                                        self._app.api.port, attachment_only=True)

    def close(self):
        # Retire all Tk references on the owning thread, before the loopback
        # service or a later native launch starts worker threads.
        if self._app is None:
            return
        entry, self._entry = self._entry, None
        backend, self._backend = self._backend, None
        app, self._app = self._app, None
        dialog, self._dialog = self._dialog, None
        menu, self._menu = self._menu, None
        self._service = None
        try:
            entry.close()
        finally:
            try:
                backend.close()
            finally:
                if dialog is not None:
                    dialog.close()
                if menu is not None and menu.winfo_exists():
                    app.root.configure(menu="")
                    menu.destroy()
