"""Bounded, server-only client for operator-configured local chat-completions endpoints."""
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field


class ModelError(Exception):
    """Public-safe failure; never includes request data, a credential or upstream text."""


_SETUP_ERROR = "模型配置无效，请检查服务端的模型地址和名称。"
_UNAVAILABLE = "模型暂不可用，请稍后再试。"
_INVALID = "模型没有返回可用的结果。"
_PATH = "/v1/chat/completions"
_URL = re.compile(r"(https?)://(localhost|\[::1\]|[0-9.]+)(?::([1-9][0-9]{0,4}))?" + _PATH, re.ASCII)
_IMAGE = re.compile(r"data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/]+=*")
_PRIVATE = tuple(ipaddress.ip_network(s) for s in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


@dataclass(frozen=True)
class _Profile:
    scheme: str
    host: str
    port: int
    model: str
    key: str = field(repr=False)
    json_mode: bool = False


def _read_profile(env, kind):
    prefix = "WARDROBE_" + kind.upper()
    url, name, key = (env.get(prefix + "_" + k, "") for k in ("URL", "MODEL", "API_KEY"))
    mode = env.get(prefix + "_JSON_MODE", "")
    if mode not in ("", "0", "1"):
        raise ModelError(_SETUP_ERROR)
    if not (url or name or key):
        return None
    if not all(isinstance(x, str) for x in (url, name, key)):
        raise ModelError(_SETUP_ERROR)
    if (len(url) > 256 or not name or not name.isprintable() or name != name.strip() or len(name) > 256
            or (key and (len(key) > 2048 or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)))):
        raise ModelError(_SETUP_ERROR)
    match = _URL.fullmatch(url)
    if not match:
        raise ModelError(_SETUP_ERROR)
    scheme, host, port = match.groups()
    if host == "localhost":
        host = "127.0.0.1"
    elif host == "[::1]":
        host = "::1"
    else:
        try:
            addr = ipaddress.IPv4Address(host)
        except ValueError:
            raise ModelError(_SETUP_ERROR) from None
        if str(addr) != host or not any(addr in net for net in _PRIVATE):
            raise ModelError(_SETUP_ERROR)
    port = int(port) if port else (443 if scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise ModelError(_SETUP_ERROR)
    return _Profile(scheme, host, port, name, key, mode == "1")


def _request_bytes(model, kind, messages, limit, json_mode=False):
    if not isinstance(messages, list) or not 1 <= len(messages) <= 32:
        raise ModelError("模型输入无效。")
    for item in messages:
        if (not isinstance(item, dict) or set(item) != {"role", "content"}
                or item["role"] not in ("user", "assistant", "system")):
            raise ModelError("模型输入无效。")
        val = item["content"]
        if isinstance(val, str) and len(val) <= limit:
            continue
        if kind != "vision" or not isinstance(val, list) or not 1 <= len(val) <= 8:
            raise ModelError("模型输入无效。")
        for part in val:
            if not isinstance(part, dict):
                raise ModelError("模型输入无效。")
            if part.get("type") == "text" and set(part) == {"type", "text"} and isinstance(part["text"], str) and len(part["text"]) <= limit:
                continue
            if part.get("type") == "image_url" and set(part) == {"type", "image_url"}:
                pic = part["image_url"]
                if (isinstance(pic, dict) and set(pic) <= {"url", "detail"} and isinstance(pic.get("url"), str)
                        and len(pic["url"]) <= limit and _IMAGE.fullmatch(pic["url"])
                        and pic.get("detail", "auto") in ("auto", "high", "low")):
                    continue
            raise ModelError("模型输入无效。")
    request = {"model": model, "messages": messages, "stream": False, "max_tokens": 768}
    if json_mode:
        request["response_format"] = {"type": "json_object"}
    data = json.dumps(request, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > limit:
        raise ModelError("模型输入过大。")
    return data


def _answer(body):
    try:
        data = json.loads(body.decode("utf-8"))
        choices = data["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError()
        choice = choices[0]
        msg = choice["message"]
        if (choice.get("finish_reason") != "stop" or msg.get("role") != "assistant"
                or msg.get("tool_calls") or msg.get("function_call") or msg.get("refusal")):
            raise ValueError()
        value = msg["content"]
        if not isinstance(value, str) or not value.strip() or "<think>" in value.lower() or "</think>" in value.lower():
            raise ValueError()
        return value.strip()
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise ModelError(_INVALID) from None


class ModelTransport:
    """Construct once per server, so the two nonqueued slots are shared across requests."""
    SLOTS = 2
    DEADLINE = 18.0
    CONNECT_TIMEOUT = 4.0
    RESPONSE_LIMIT = 64 * 1024
    REQUEST_LIMIT = 1536 * 1024

    def __init__(self, profiles):
        self._profiles = profiles
        self._slots = threading.BoundedSemaphore(self.SLOTS)

    @classmethod
    def from_env(cls, environ=None, *, strict=True):
        env = os.environ if environ is None else environ
        profiles, invalid = {}, []
        for kind in ("text", "vision"):
            try:
                profiles[kind] = _read_profile(env, kind)
            except ModelError:
                if strict:
                    raise
                profiles[kind] = None
                invalid.append(kind)
        client = cls(profiles)
        client.invalid_profiles = tuple(invalid)
        return client

    def enabled(self, kind):
        return kind in ("text", "vision") and self._profiles.get(kind) is not None

    def complete(self, kind, messages):
        if not self.enabled(kind):
            raise ModelError("此模型尚未启用。")
        if not self._slots.acquire(blocking=False):
            raise ModelError("模型正忙，请稍后再试。")
        conn = timer = response = None
        try:
            end = time.monotonic() + self.DEADLINE
            profile = self._profiles[kind]
            body = _request_bytes(profile.model, kind, messages, self.REQUEST_LIMIT, profile.json_mode)
            timeout = min(self.CONNECT_TIMEOUT, end - time.monotonic())
            if timeout <= 0:
                raise TimeoutError()
            if profile.scheme == "https":
                conn = http.client.HTTPSConnection(profile.host, profile.port, timeout=timeout,
                                                   context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(profile.host, profile.port, timeout=timeout)
            # No proxy, redirects, hostnames, fallback providers, retries, or tool invocations.
            conn.connect()
            sock = conn.sock
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            sock.settimeout(remaining)

            def expire():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            # Also interrupt peers sending one byte at a time, including header reads.
            timer = threading.Timer(remaining, expire)
            timer.daemon = True
            timer.start()
            headers = {"Content-Type": "application/json", "Accept": "application/json", "Connection": "close"}
            if profile.key:
                headers["Authorization"] = "Bearer " + profile.key
            conn.request("POST", _PATH, body=body, headers=headers)
            response = conn.getresponse()
            if response.status != 200 or response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ModelError(_UNAVAILABLE)
            declared = response.getheader("Content-Length")
            if declared is not None and (not re.fullmatch(r"[0-9]{1,10}", declared) or int(declared) > self.RESPONSE_LIMIT):
                raise ModelError(_INVALID)
            answer = response.read(self.RESPONSE_LIMIT + 1)
            if len(answer) > self.RESPONSE_LIMIT or (declared is not None and len(answer) != int(declared)):
                raise ModelError(_INVALID)
            if time.monotonic() >= end:
                raise TimeoutError()
            return _answer(answer)
        except ModelError:
            raise
        except (OSError, ValueError, UnicodeError, http.client.HTTPException):
            raise ModelError(_UNAVAILABLE) from None
        finally:
            if timer:
                timer.cancel()
            try:
                if response:
                    response.close()
                if conn:
                    conn.close()
            finally:
                self._slots.release()

