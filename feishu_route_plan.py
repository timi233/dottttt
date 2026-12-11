"""Match a separately reviewed receive-only pilot plan. No tenant/SDK/network access."""
import json

from feishu_intake import MAX_FILE_BYTES, TYPES
from inbox import MAX_FILES
from feishu_live import ConfigurationError

PLAN_LIMIT = 8192
EVENT = "im.message.receive_v1"
DM_SCOPE = "im:message.p2p_msg:readonly"
FILE_SCOPE = "im:message:readonly"
PLAN_FIELDS = frozenset(("version", "platform", "app_id", "tenant_key", "owner_open_id",
                         "chat_id", "delivery", "chat_type", "events", "scopes"))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate property")
        result[key] = value
    return result


def check_route_plan(settings, stream):
    """Compare operator-supplied JSON against the very settings used for this run.

    No command-line IDs or secrets, no enrollment by observing the first event.
    A matching declaration does not attest live permissions or authorize launch.
    """
    if stream is None or stream.isatty():
        raise ConfigurationError("Supply the independently reviewed JSON plan on standard input")
    try:
        raw = stream.read(PLAN_LIMIT + 1)
        if type(raw) is not bytes or not 0 < len(raw) <= PLAN_LIMIT:
            raise ValueError("size")
        plan = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise ConfigurationError("Invalid route plan: supply one UTF-8 JSON object of at most 8192 bytes") from None
    if (type(plan) is not dict or set(plan) != PLAN_FIELDS or type(plan["version"]) is not int
            or plan["version"] != 1):
        raise ConfigurationError("Invalid route plan schema; do not include secrets or extra fields")
    if (plan["delivery"] != "sdk-websocket" or plan["chat_type"] != "p2p"
            or plan["events"] != [EVENT]):
        raise ConfigurationError("Plan must select only the supported P2P event and SDK WebSocket")
    scopes = plan["scopes"]
    if (type(scopes) is not list or len(scopes) != 2 or any(type(v) is not str for v in scopes)
            or set(scopes) != {DM_SCOPE, FILE_SCOPE}):
        raise ConfigurationError("Plan must list only im:message.p2p_msg:readonly and im:message:readonly")
    route = settings.route
    if any(plan[field] != expected for field, expected in (
            ("platform", settings.platform), ("app_id", route.app_id), ("tenant_key", route.tenant_key),
            ("owner_open_id", route.owner_open_id), ("chat_id", route.chat_id))):
        raise ConfigurationError("Configured platform, app, tenant, owner or DM differs from the reviewed plan")


def report(out):
    print("Offline plan match: one configured application, tenant, owner and private bot conversation.", file=out)
    print(f"Event {EVENT} -> {DM_SCOPE}; authenticated message-resource GET -> {FILE_SCOPE}.", file=out)
    print(f"Supported: /collect N instruction (1..{MAX_FILES}), then files "
          f"({', '.join(sorted(TYPES))}, UTF-8, <= {MAX_FILE_BYTES} bytes per file).", file=out)
    print("No SDK, network or database opened. No messages sent. This is not a permission grant, "
          "a tenant verification, or a connection test.", file=out)
