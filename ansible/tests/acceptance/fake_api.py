#!/usr/bin/env python3
"""A fake PolyStrata API for the acceptance of the activation transaction.

The acceptance of the activation has to observe a real *failure after a
successful compilation*, which means that the service has to answer the
health endpoint, the models endpoint and the authenticated completion
requests, and that one of them has to fail on demand.

The server here is that fake. It is deliberately small and it answers
exactly the endpoints that the service role uses:

* ``GET /health`` answers the model and the state of the API key.
* ``GET /v1/models`` answers the OpenAI-compatible model listing.
* ``POST /v1/chat/completions`` answers a completion, and it refuses a
  request without the key or with a wrong key.

The behaviour is driven by the files in the *control directory*, so that
the acceptance play can change it while the play runs:

* ``mode`` holds one of ``ok``, ``unauthenticated``, ``broken`` or
  ``invalid``. The ``unauthenticated`` mode answers the health endpoint
  without an API key, the ``broken`` mode answers a completion with an
  empty content, which is the failure that the activation has to roll
  back, and the ``invalid`` mode answers a completion that carries no
  content at all, which is the negative control of the acceptance: a
  reply without an answer has to be refused.
* ``model`` holds the name of the model that the server claims to run.
* ``key`` holds the API key that the server accepts.

The server writes the number of the requests it answered into
``requests``, so that the acceptance can assert that the authenticated
request really reached the restored service.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class FakePolyStrata:
    """The behaviour of the fake API, read from the control directory."""

    def __init__(self, control: Path) -> None:
        self.control = control

    def _read(self, name: str, default: str) -> str:
        path = self.control / name
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return default

    @property
    def mode(self) -> str:
        return self._read("mode", "ok")

    @property
    def model(self) -> str:
        return self._read("model", "old-model")

    @property
    def key(self) -> str:
        return self._read("key", "test-key")

    def count_request(self) -> None:
        counter = self.control / "requests"
        try:
            current = int(counter.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            current = 0
        counter.write_text(f"{current + 1}\n", encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    """The request handler of the fake API."""

    api: FakePolyStrata

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        """Keep the acceptance transcript free of the request log."""

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        return header == f"Bearer {self.api.key}"

    def do_GET(self) -> None:  # noqa: N802
        self.api.count_request()
        if self.path == "/health":
            has_key = self.api.mode != "unauthenticated"
            self._send(
                200,
                {
                    "status": "ok",
                    "model": self.api.model,
                    "loaded": True,
                    "api_key": has_key,
                },
            )
            return
        if self.path == "/v1/models":
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            self._send(200, {"object": "list", "data": [{"id": self.api.model}]})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        self.api.count_request()
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if self.path != "/v1/chat/completions":
            self._send(404, {"error": "not found"})
            return
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        if self.api.mode == "broken":
            # The model came up and answers, but the answer is empty. The
            # activation has to treat that as a failed activation and has
            # to roll back to the previous model.
            self._send(
                200,
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": ""},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 9000,
                        "completion_tokens": 0,
                        "total_tokens": 9000,
                    },
                },
            )
            return
        if self.api.mode == "invalid":
            # The model answers with a reply that carries no content at
            # all. The acceptance uses this mode as a negative control:
            # a completion that does not carry an answer has to be
            # refused, and the acceptance has to observe that refusal.
            self._send(
                200,
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 9000,
                        "completion_tokens": 12,
                        "total_tokens": 9012,
                    },
                },
            )
            return
        if body.get("tools"):
            # The request carries the schema of a tool, so the answer
            # carries the call that the role checks against the schema.
            self._send(
                200,
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_acceptance_1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_weather",
                                            "arguments": json.dumps(
                                                {
                                                    "city": "Saint Petersburg",
                                                    "unit": "celsius",
                                                }
                                            ),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 9000,
                        "completion_tokens": 300,
                        "total_tokens": 9300,
                    },
                },
            )
            return
        self._send(
            200,
            {
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "PolyStrata P40 OK",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 9000,
                    "completion_tokens": 300,
                    "total_tokens": 9300,
                },
                "timings": {
                    "prompt_n": 9000,
                    "prompt_ms": 9000.0,
                    "prompt_per_second": 1000.0,
                    "predicted_n": 300,
                    "predicted_ms": 21000.0,
                    "predicted_per_second": 14.3,
                },
            },
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()

    control = Path(args.control)
    control.mkdir(parents=True, exist_ok=True)

    handler = type("BoundHandler", (Handler,), {"api": FakePolyStrata(control)})
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
