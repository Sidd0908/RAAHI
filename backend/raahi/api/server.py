"""Local stdlib HTTP server for running the Person 2 RAAHI API."""

from __future__ import annotations

import argparse
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.api.router import dispatch_request  # noqa: E402
from raahi.api.service import RaahiApiService, get_default_service  # noqa: E402


def make_handler(service: RaahiApiService) -> type[BaseHTTPRequestHandler]:
    class RaahiRequestHandler(BaseHTTPRequestHandler):
        def _handle(self, method: str) -> None:
            parsed = urlparse(self.path)
            query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            resp = dispatch_request(
                method,
                parsed.path,
                query_params=query,
                body=body,
                service=service,
            )
            payload = b"" if resp.status_code == 204 else resp.to_json().encode("utf-8")
            self.send_response(resp.status_code)
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._handle("OPTIONS")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            sys.stderr.write(f"[raahi-api] {self.address_string()} - {format % args}\n")

    return RaahiRequestHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    service: RaahiApiService | None = None,
) -> ThreadingHTTPServer:
    svc = service or get_default_service()
    # Warm timetable and station indices once on startup.
    svc.get_stations()
    svc.get_timetable()
    return ThreadingHTTPServer((host, port), make_handler(svc))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run local Person 2 RAAHI API server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    server = create_server(host=args.host, port=args.port)
    print(f"RAAHI Person 2 API listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
