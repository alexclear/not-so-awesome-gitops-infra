#!/usr/bin/env python3
"""A fake API of NetBox for the acceptance of the provenance.

The acceptance of the file of the provenance reads the prefix of the
provenance from the API of NetBox, and it reads it **by the name** and
**by the role** of the prefix. The server here answers that request
with the prefix that the inventory of the laboratory declares:

    198.51.100.0/24  netbox-provenance  provenance

The server answers every request for the prefixes with that answer, and
it accepts the token of the integration as it is: the acceptance is not
about the authentication of the API, and the role of the security
proves that elsewhere.

The server writes the number of the requests that it answered into the
file that the control directory names, so that the acceptance can assert
that the role really read the prefix from the API.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PREFIX = {
    "prefix": "198.51.100.0/24",
    "description": "netbox-provenance",
    "status": {"value": "active"},
    "role": {"name": "provenance", "slug": "provenance"},
    "tenant": None,
    "scope": None,
    "scope_type": None,
}


def build_answer(count: int = 1) -> dict:
    """Return the answer of the API for the prefix of the provenance."""
    return {
        "count": count,
        "next": None,
        "previous": None,
        "results": [dict(PREFIX) for _ in range(count)],
    }


class Handler(BaseHTTPRequestHandler):
    """Answer the requests of the acceptance."""

    def do_GET(self) -> None:  # noqa: N802 - the name is the one of the base class
        """Answer a request for the prefixes."""
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length:
            self.rfile.read(length)
        answer = build_answer()
        body = json.dumps(answer).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self._count()

    def log_message(self, format: str, *arguments) -> None:
        """Say nothing: the acceptance reads the answer, not the log."""

    def _count(self) -> None:
        """Record that the server answered a request."""
        path = Path(self.server.control) / "requests"
        try:
            current = int(path.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            current = 0
        try:
            path.write_text(f"{current + 1}\n", encoding="utf-8")
        except OSError:
            pass


class Server(ThreadingHTTPServer):
    """The server of the fake API, with its control directory."""

    def __init__(self, address, handler, control: Path) -> None:
        super().__init__(address, handler)
        self.control = control


def main() -> int:
    parser = argparse.ArgumentParser(description="A fake API of NetBox.")
    parser.add_argument("--control", required=True)
    parser.add_argument("--port", type=int, required=True)
    arguments = parser.parse_args()

    control = Path(arguments.control)
    control.mkdir(parents=True, exist_ok=True)
    (control / "requests").write_text("0\n", encoding="utf-8")

    server = Server(("127.0.0.1", arguments.port), Handler, control)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
