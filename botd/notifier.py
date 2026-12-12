"""Pluggable notifications. macOS works now; phone channels are stubs on purpose.

Delivery is deduplicated in the store: the same job+level+summary is sent at
most once per job.notify_cooldown_minutes (an hourly patrol that keeps seeing
the same fault does not buzz every hour).
"""
import hashlib
import logging
import subprocess
import sys

log = logging.getLogger("botd.notify")


class Notifier:
    channel = "base"

    def send(self, title, body):  # pragma: no cover - interface
        """Deliver or raise."""
        raise NotImplementedError


class LogNotifier(Notifier):
    channel = "log"

    def __init__(self):
        self.sent = []

    def send(self, title, body):
        self.sent.append((title, body))
        log.warning("通知：%s — %s", title, body)


def _applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MacOSNotifier(Notifier):
    """Notification Center via osascript. Clicking it does nothing; open the dashboard."""
    channel = "macos"

    def __init__(self, sound="Glass"):
        self.sound = sound

    def send(self, title, body):
        if sys.platform != "darwin":
            raise RuntimeError("macOS 通知只能在 Mac 上用")
        script = (f"display notification {_applescript_string(body[:230])} "
                  f"with title {_applescript_string(title[:80])}")
        if self.sound:
            script += f" sound name {_applescript_string(self.sound)}"
        subprocess.run(["osascript", "-e", script], check=True, timeout=15,
                       capture_output=True)


class PhoneNotifier(Notifier):
    """TODO: phone channel (Bark / ntfy / 钉钉机器人 / 邮件…) — not chosen yet."""
    channel = "phone"

    def send(self, title, body):
        raise NotImplementedError("手机通知渠道还没定，见 README「待定」")


class MultiNotifier(Notifier):
    channel = "multi"

    def __init__(self, notifiers):
        self.notifiers = notifiers

    def send(self, title, body):
        errors = []
        for n in self.notifiers:
            try:
                n.send(title, body)
            except Exception as exc:  # one channel failing must not hide the others
                errors.append(f"{n.channel}: {exc}")
        if errors and len(errors) == len(self.notifiers):
            raise RuntimeError("; ".join(errors))


def make_notifier(spec):
    kinds = (spec or {}).get("kind", "log")
    if isinstance(kinds, str):
        kinds = [kinds]
    built = []
    for kind in kinds:
        if kind == "macos":
            built.append(MacOSNotifier(spec.get("sound", "Glass")))
        elif kind == "log":
            built.append(LogNotifier())
        elif kind == "phone":
            built.append(PhoneNotifier())
        else:
            raise ValueError(f"未知 notify.kind: {kind}")
    return built[0] if len(built) == 1 else MultiNotifier(built)


def dedupe_key(job, level, summary):
    digest = hashlib.sha256((summary or "").encode("utf-8")).hexdigest()[:16]
    return f"{job}:{level}:{digest}"


def notify(store, notifier, *, run_id, job, level, title, body, cooldown_minutes):
    """Send once per cooldown window. Returns 'sent', 'deduped' or 'failed'."""
    key = dedupe_key(job, level, body)
    if store.recently_notified(key, cooldown_minutes):
        return "deduped"
    try:
        notifier.send(title, body)
    except Exception as exc:
        log.error("通知失败：%s", exc)
        store.log_notification(run_id=run_id, dedupe_key=key, title=title, body=body,
                               delivered=False, channel=notifier.channel, error=str(exc))
        return "failed"
    store.log_notification(run_id=run_id, dedupe_key=key, title=title, body=body,
                           delivered=True, channel=notifier.channel)
    return "sent"
