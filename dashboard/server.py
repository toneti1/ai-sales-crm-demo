"""Lightweight CRM dashboard HTTP router for the AI Sales Assistant.

Delegates persistence and activity history to SQLite (LeadRepository), input
validation to validation.py, and live streaming pipeline runs to PipelineService.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(ROOT_DIR))

from dashboard.pipeline_service import PipelineService  # noqa: E402
from dashboard.repository import LeadRepository, atomic_write_json  # noqa: E402
from dashboard.validation import (  # noqa: E402
    MAX_PLACE_ID_LEN,
    validate_lead_updates,
    validate_run_inputs,
)

GENERATED_PAGES_DIR = ROOT_DIR / "generated_landing_pages"
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"

UNIFIED_LEADS_FILE = Path(os.environ.get("LEADS_DB", ROOT_DIR / "unified_leads.json"))
STAGING_LEADS_FILE = Path(os.environ.get("STAGING_LEADS_DB", ROOT_DIR / "lead-finder" / "leads.json"))

MAX_BODY_BYTES = 64 * 1024
RATE_LIMIT_PER_MINUTE = 60

_local_hosts = {"127.0.0.1", "localhost", "::1"}
ALLOW_REMOTE = os.environ.get("DASHBOARD_ALLOW_REMOTE") == "1"
_rate_windows: Dict[str, List[float]] = {}
_rate_lock = threading.Lock()

# Optional shared-token auth. Dynamically read by DashboardHandler so tests can
# monkeypatch dashboard.server.DASHBOARD_TOKEN without restarting.
DASHBOARD_TOKEN = os.environ.get("DASHBOARD_TOKEN", "")
AUTH_COOKIE = "dashboard_token"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 3600
AUTH_MAX_FAILURES_PER_MINUTE = 5
_auth_failures: Dict[str, List[float]] = {}

_repository = LeadRepository()
_pipeline_service = PipelineService(ROOT_DIR)


def _rate_limited(client_ip: str) -> bool:
    """Return True when the client exceeded the per-minute request budget."""
    now = time.monotonic()
    with _rate_lock:
        if len(_rate_windows) > 1000:
            stale = [ip for ip, win in _rate_windows.items() if not win or now - win[-1] >= 60]
            for ip in stale:
                _rate_windows.pop(ip, None)
        window = [t for t in _rate_windows.get(client_ip, []) if now - t < 60]
        if len(window) >= RATE_LIMIT_PER_MINUTE:
            _rate_windows[client_ip] = window
            return True
        window.append(now)
        _rate_windows[client_ip] = window
    return False


def _auth_throttled(client_ip: str) -> bool:
    """Return True when the client exceeded the failed-auth budget."""
    now = time.monotonic()
    with _rate_lock:
        window = [t for t in _auth_failures.get(client_ip, []) if now - t < 60]
        if window:
            _auth_failures[client_ip] = window
        else:
            _auth_failures.pop(client_ip, None)
        return len(window) >= AUTH_MAX_FAILURES_PER_MINUTE


def _record_auth_failure(client_ip: str) -> None:
    """Register a failed auth attempt for throttling."""
    now = time.monotonic()
    with _rate_lock:
        if len(_auth_failures) > 1000:
            stale = [ip for ip, win in _auth_failures.items() if not win or now - win[-1] >= 60]
            for ip in stale:
                _auth_failures.pop(ip, None)
        window = [t for t in _auth_failures.get(client_ip, []) if now - t < 60]
        window.append(now)
        _auth_failures[client_ip] = window


def _remove_from_staging(place_id: str) -> None:
    """Drop a lead from the scraper staging file so it cannot be re-added."""
    if not STAGING_LEADS_FILE.exists():
        return
    try:
        payload = json.loads(STAGING_LEADS_FILE.read_text(encoding="utf-8"))
        leads = payload.get("leads", [])
        kept = [lead for lead in leads if lead.get("placeId") != place_id]
        if len(kept) != len(leads):
            payload["leads"] = kept
            atomic_write_json(STAGING_LEADS_FILE, payload)
    except Exception:
        pass


def _clear_staging() -> None:
    """Empty the scraper staging file so deleted leads never come back."""
    if not STAGING_LEADS_FILE.exists():
        return
    try:
        atomic_write_json(
            STAGING_LEADS_FILE,
            {
                "schemaVersion": 1,
                "generatedAt": datetime.now(timezone.utc).isoformat(),
                "query": {},
                "leads": [],
            },
        )
    except Exception:
        pass


def _normalize_path_sep(path: str) -> str:
    return path.replace("\\", "/")


class DashboardHandler(BaseHTTPRequestHandler):
    """HTTP request handler for dashboard API, SSE stream, and static files."""

    timeout = 10

    def version_string(self) -> str:
        return "BaseHTTP/0.6"

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin") or self.headers.get("Referer")
        if not origin:
            return True
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        if parsed.hostname in _local_hosts:
            return True
        if ALLOW_REMOTE:
            host_header = self.headers.get("Host", "").strip().lower()
            return bool(host_header and parsed.netloc.lower() == host_header)
        return False

    def _client_ip(self) -> str:
        ip = self.client_address[0]
        if ip in _local_hosts:
            forwarded = self.headers.get("CF-Connecting-IP")
            if forwarded:
                return forwarded.strip()
        return ip

    def _check_auth(self) -> int:
        if not DASHBOARD_TOKEN:
            return 0
        client_ip = self._client_ip()
        if _auth_throttled(client_ip):
            return 429
        provided = self.headers.get("X-Dashboard-Token")
        from_query = False
        if provided is None:
            provided = parse_qs(urlparse(self.path).query).get("token", [None])[0]
            from_query = provided is not None
        if provided is None:
            cookie_header = self.headers.get("Cookie", "")
            match = re.search(rf"(?:^|;\s*){AUTH_COOKIE}=([^;]*)", cookie_header)
            if match:
                provided = match.group(1)
        if provided is not None and hmac.compare_digest(provided, DASHBOARD_TOKEN):
            if from_query:
                self._set_auth_cookie = True
            return 0
        _record_auth_failure(client_ip)
        return 401

    def _send_auth_cookie_if_needed(self) -> None:
        if getattr(self, "_set_auth_cookie", False):
            is_secure = (
                self.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"
                or bool(self.headers.get("CF-Connecting-IP"))
            )
            secure_flag = "; Secure" if is_secure else ""
            self.send_header(
                "Set-Cookie",
                f"{AUTH_COOKIE}={DASHBOARD_TOKEN}; Path=/; "
                f"Max-Age={AUTH_COOKIE_MAX_AGE}; SameSite=Strict; HttpOnly{secure_flag}",
            )
            self._set_auth_cookie = False

    def _send_security_headers(self, *, frame_options: str = "DENY") -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", frame_options)
        self.send_header("Referrer-Policy", "no-referrer")

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self._send_auth_cookie_if_needed()
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, message: str, status: int = 400) -> None:
        self._send_json({"error": message}, status)

    def _send_file(
        self,
        file_path: Path,
        content_type: str,
        extra_headers: Optional[Dict[str, str]] = None,
        frame_options: str = "DENY",
    ) -> None:
        if not file_path.exists():
            self._send_error("Not found", 404)
            return
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers(frame_options=frame_options)
        self._send_auth_cookie_if_needed()
        if extra_headers:
            for header_name, header_val in extra_headers.items():
                self.send_header(header_name, header_val)
        self.end_headers()
        self.wfile.write(data)

    def _parse_content_length(self) -> int:
        raw = self.headers.get("Content-Length", "0")
        try:
            val = int(raw)
            return val if val >= 0 else -1
        except (TypeError, ValueError):
            return -1

    def _read_json_body(self) -> tuple[Optional[Dict[str, Any]], Optional[tuple[str, int]]]:
        if _rate_limited(self._client_ip()):
            return None, ("Too many requests", 429)
        if not self._origin_allowed():
            return None, ("Origin not allowed", 403)
        content_type = self.headers.get("Content-Type", "")
        if "application/json" not in content_type.lower():
            return None, ("Content-Type must be application/json", 415)
        length = self._parse_content_length()
        if length < 0:
            return None, ("Invalid Content-Length", 400)
        if length > MAX_BODY_BYTES:
            return None, ("Request body too large", 413)
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return None, ("Invalid JSON body", 400)
        if not isinstance(data, dict):
            return None, ("Body must be a JSON object", 400)
        return data, None

    @staticmethod
    def _content_type(path: Path) -> str:
        suffix = path.suffix.lower()
        return {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".ico": "image/x-icon",
            ".json": "application/json; charset=utf-8",
            ".woff2": "font/woff2",
        }.get(suffix, "application/octet-stream")

    def _handle_sse_stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._send_security_headers()
        self._send_auth_cookie_if_needed()
        self.end_headers()
        try:
            for snap in _pipeline_service.subscribe():
                chunk = f"data: {json.dumps(snap, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_GET(self) -> None:  # noqa: N802
        auth_status = self._check_auth()
        if auth_status:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status,
            )
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            index = FRONTEND_DIST / "index.html"
            if index.exists():
                self._send_file(index, "text/html; charset=utf-8")
            else:
                self._send_file(DASHBOARD_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path == "/api/health":
            self._send_json(_repository.health_stats(UNIFIED_LEADS_FILE))
            return

        if path == "/api/pipeline/status":
            self._send_json(_pipeline_service.snapshot())
            return

        if path == "/api/pipeline/stream":
            self._handle_sse_stream()
            return

        if path == "/api/leads":
            payload = _repository.get_all(UNIFIED_LEADS_FILE)
            for item in payload.get("leads", []):
                saved = item.get("savedHtmlPath")
                if saved:
                    item["savedHtmlPath"] = _normalize_path_sep(saved)
            self._send_json(payload)
            return

        events_match = re.match(r"^/api/leads/([^/]+)/events$", path)
        if events_match:
            place_id = unquote(events_match.group(1))
            if len(place_id) > MAX_PLACE_ID_LEN:
                self._send_error("Invalid placeId", 400)
                return
            events = _repository.get_events(UNIFIED_LEADS_FILE, place_id)
            self._send_json({"placeId": place_id, "events": events})
            return

        email_match = re.match(r"^/api/leads/([^/]+)/email$", path)
        if email_match:
            place_id = unquote(email_match.group(1))
            if len(place_id) > MAX_PLACE_ID_LEN:
                self._send_error("Invalid placeId", 400)
                return
            item = _repository.get_one(UNIFIED_LEADS_FILE, place_id)
            if not item:
                self._send_error("Lead not found", 404)
                return
            cold_email = item.get("coldEmail", {})
            self._send_json({
                "placeId": place_id,
                "companyName": item.get("lead", {}).get("companyName"),
                "subject": cold_email.get("subject"),
                "body": cold_email.get("body"),
            })
            return

        # Generated landing pages allow same-origin iframe previews inside LeadModal.
        pages_match = re.match(r"^/pages/(.+)$", path)
        if pages_match:
            relative = pages_match.group(1).replace("/", os.sep).replace("\\", os.sep)
            file_path = GENERATED_PAGES_DIR / relative
            try:
                file_path = file_path.resolve()
                if file_path.is_relative_to(GENERATED_PAGES_DIR.resolve()):
                    csp = (
                        "default-src 'none'; style-src 'unsafe-inline'; "
                        "img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                        "frame-ancestors 'self'"
                    )
                    self._send_file(
                        file_path,
                        "text/html; charset=utf-8",
                        extra_headers={"Content-Security-Policy": csp},
                        frame_options="SAMEORIGIN",
                    )
                    return
            except Exception:
                pass
            self._send_error("Not found", 404)
            return

        # Serve the built frontend (SPA fallback).
        if FRONTEND_DIST.exists():
            relative = path.lstrip("/").replace("/", os.sep)
            candidate = (FRONTEND_DIST / relative).resolve()
            try:
                if candidate.is_relative_to(FRONTEND_DIST.resolve()):
                    if candidate.is_file():
                        self._send_file(candidate, self._content_type(candidate))
                        return
                    index = FRONTEND_DIST / "index.html"
                    if index.exists():
                        self._send_file(index, "text/html; charset=utf-8")
                        return
            except Exception:
                pass

        self._send_error("Not found", 404)

    def do_POST(self) -> None:  # noqa: N802
        auth_status = self._check_auth()
        if auth_status:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status,
            )
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/pipeline":
            updates, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert updates is not None
            invalid = validate_run_inputs(
                updates.get("city"), updates.get("sector"), updates.get("max")
            )
            if invalid:
                self._send_error(invalid, 400)
                return
            if not _pipeline_service.start(updates["city"], updates["sector"], updates["max"]):
                self._send_error("A pipeline run is already in progress", 409)
                return
            self._send_json({"status": "started"})
            return

        if path == "/api/pipeline/demo":
            updates, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert updates is not None
            city = updates.get("city") or "Málaga"
            sector = updates.get("sector") or "dentistas"
            invalid = validate_run_inputs(city, sector, 2)
            if invalid:
                self._send_error(invalid, 400)
                return
            started = _pipeline_service.start_demo_simulation(
                upsert_fn=lambda items: _repository.upsert_items(UNIFIED_LEADS_FILE, items),
                generated_pages_dir=GENERATED_PAGES_DIR,
                city=city,
                sector=sector,
            )
            if not started:
                self._send_error("A pipeline run is already in progress", 409)
                return
            self._send_json({"status": "started"})
            return

        match = re.match(r"^/api/leads/([^/]+)$", path)
        if not match:
            self._send_error("Not found", 404)
            return

        place_id = unquote(match.group(1))
        if len(place_id) > MAX_PLACE_ID_LEN:
            self._send_error("Invalid placeId", 400)
            return

        updates, err = self._read_json_body()
        if err:
            self._send_error(err[0], err[1])
            return
        invalid = validate_lead_updates(updates)
        if invalid:
            self._send_error(invalid, 400)
            return
        assert updates is not None

        updated = _repository.update_lead(UNIFIED_LEADS_FILE, place_id, updates)
        if not updated:
            self._send_error("Lead not found", 404)
            return

        self._send_json({
            "ok": True,
            "placeId": place_id,
            "lead": updated.get("lead", {}),
            "coldEmail": updated.get("coldEmail"),
            "followUpEmail": updated.get("followUpEmail"),
        })

    def do_DELETE(self) -> None:  # noqa: N802
        auth_status = self._check_auth()
        if auth_status:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status,
            )
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/leads":
            if _rate_limited(self._client_ip()):
                self._send_error("Too many requests", 429)
                return
            if not self._origin_allowed():
                self._send_error("Origin not allowed", 403)
                return
            deleted = _repository.delete_all(UNIFIED_LEADS_FILE)
            _clear_staging()
            self._send_json({"ok": True, "deleted": deleted})
            return

        match = re.match(r"^/api/leads/([^/]+)$", path)
        if not match:
            self._send_error("Not found", 404)
            return

        if _rate_limited(self._client_ip()):
            self._send_error("Too many requests", 429)
            return
        if not self._origin_allowed():
            self._send_error("Origin not allowed", 403)
            return

        place_id = unquote(match.group(1))
        if len(place_id) > MAX_PLACE_ID_LEN:
            self._send_error("Invalid placeId", 400)
            return
        if not _repository.delete_lead(UNIFIED_LEADS_FILE, place_id):
            self._send_error("Lead not found", 404)
            return
        _remove_from_staging(place_id)
        self._send_json({"ok": True, "deleted": True, "placeId": place_id})


def run_server(port: int = 8000) -> None:
    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    if host != "127.0.0.1" and not DASHBOARD_TOKEN:
        print(f"WARNING: dashboard has no authentication; binding to {host} exposes "
              "read/write/delete access to anyone who can reach the port.")
    if ALLOW_REMOTE and not DASHBOARD_TOKEN:
        print("WARNING: DASHBOARD_ALLOW_REMOTE=1 without DASHBOARD_TOKEN - public "
              "demo mode, no authentication. Anyone with the URL can edit and "
              "delete leads.")
    if DASHBOARD_TOKEN:
        print("Token auth enabled (DASHBOARD_TOKEN).")
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"Dashboard running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()


def main() -> int:
    port = int(os.environ.get("DASHBOARD_PORT", "8000"))
    if len(sys.argv) > 1:
        port = int(sys.argv[1])
    run_server(port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
