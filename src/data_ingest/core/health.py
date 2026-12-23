"""The health page of a service that records: for Docker's healthcheck and
quant-platform's probe, which raises the alert.

    GET /health/<name>     200, or 503 when that check fails
    GET /health            every check

The checks read the files a service writes, not its own idea of how it is
doing. The page runs in a thread, so it answers when the recording is blocked.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Sequence, Tuple

logger = logging.getLogger("data_ingest.health")

#: For each check, whether all is well and a few words.
State = Dict[str, Tuple[bool, str]]


def health_server(names: Sequence[str], check: Callable[[datetime], State], port: int,
                  host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """The page of the checks `names`, whose state at a time `check` gives."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parts = [p for p in self.path.split("?")[0].split("/") if p]
            if parts[:1] != ["health"] or len(parts) > 2 or (len(parts) == 2 and parts[1] not in names):
                self.send_error(404)
                return
            try:
                state = check(datetime.now(timezone.utc))
            except Exception as exc:
                logger.exception("Health page")
                state = {name: (False, f"unreadable: {type(exc).__name__}") for name in names}
            if len(parts) == 2:
                state = {parts[1]: state[parts[1]]}
            body = json.dumps({name: {"ok": ok, "detail": text} for name, (ok, text) in state.items()}).encode()
            self.send_response(200 if all(ok for ok, _ in state.values()) else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass  # two probes a minute

    return ThreadingHTTPServer((host, port), Handler)
