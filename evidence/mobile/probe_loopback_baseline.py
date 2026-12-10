"""Read-only baseline check; never opens sockets or imports/runs product code."""

import argparse
import ast
import json
from pathlib import Path


def definitions(tree, cls, name):
    code = tree.body
    if cls:
        code = next(n.body for n in code if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in code if isinstance(n, ast.FunctionDef) and n.name == name)


def named_calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == name]


def check(server_python, api_python):
    """Confirm the known guards persist. This does not prove network security."""
    server = ast.parse(server_python)
    api = ast.parse(api_python)
    start = definitions(server, None, "serve")
    handler = definitions(server, "Handler", "serve")
    person_api = definitions(api, "AssistantAPI", "handle")
    binds = named_calls(server, "ThreadingHTTPServer")
    route = ast.unparse(handler)
    remote_auth_markers = {
        token.value for node in (handler, person_api) for token in ast.walk(node)
        if isinstance(token, ast.Constant) and isinstance(token.value, str)
        and token.value.casefold() in {"authorization", "cookie", "set-cookie"}
    }
    return {
        "only_known_server_listener": len(binds) == 1 and binds == named_calls(start, "ThreadingHTTPServer"),
        "bind_is_loopback_ipv4": len(binds) == 1 and len(binds[0].args) >= 1
        and ast.unparse(binds[0].args[0]) == "('127.0.0.1', port)",
        "known_host_origin_and_fetch_guards": all(fragment in route for fragment in (
            "hosts = {f'{h}:{self.server.server_port}' for h in ('127.0.0.1', 'localhost')}",
            "len(self.headers.get_all('Host', [])) != 1 or host not in hosts",
            "origins and origins != ['http://' + host]",
            "self.headers.get('Sec-Fetch-Site') == 'cross-site'",
        )),
        # Evidence of this exact baseline, NOT proof there are no other auth paths.
        "no_session_header_marker_in_baseline_handlers": not remote_auth_markers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="known Personal Agent project checkout")
    repo = parser.parse_args().checkout
    result = check((repo / "server.py").read_text(encoding="utf-8"),
                   (repo / "assistant_api.py").read_text(encoding="utf-8"))
    print(json.dumps(result, sort_keys=True))
    return 0 if all(result.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
