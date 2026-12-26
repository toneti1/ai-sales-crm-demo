"""Hardened CRM dashboard HTTP router: SQLite accounts, RBAC, CSRF, SSE, GDPR."""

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

from dashboard.auth import (  # noqa: E402
    SESSION_TTL_HOURS,
    AuthPrincipal,
    AuthService,
    validate_login_input,
    validate_registration_input,
)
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
RATE_LIMIT_PER_MINUTE = 120
AUTH_MAX_ATTEMPTS_PER_MINUTE = 5
MAX_SSE_PER_IP = 4

_local_hosts = {"127.0.0.1", "localhost", "::1"}
ALLOW_REMOTE = os.environ.get("DASHBOARD_ALLOW_REMOTE") == "1"
REQUIRE_USER_AUTH = os.environ.get("DASHBOARD_REQUIRE_AUTH") == "1"

_rate_windows: Dict[str, List[float]] = {}
_rate_lock = threading.Lock()
_sse_counts: Dict[str, int] = {}
_sse_lock = threading.Lock()

# Optional shared-token auth (kept for backward compatibility & API clients).
DASHBOARD_TOKEN = os.environ.get("DASHBOARD_TOKEN", "")
AUTH_COOKIE = "dashboard_token"
SESSION_COOKIE = "crm_session"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 3600
AUTH_MAX_FAILURES_PER_MINUTE = 5
_auth_failures: Dict[str, List[float]] = {}
_auth_attempts: Dict[str, List[float]] = {}

_repository = LeadRepository()
_auth_service = AuthService()
_pipeline_service = PipelineService(ROOT_DIR)

_APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; img-src 'self' data:; connect-src 'self'; "
    "frame-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def _prune_windows(store: Dict[str, List[float]], now: float) -> None:
    if len(store) > 1000:
        stale = [k for k, win in store.items() if not win or now - win[-1] >= 60]
        for k in stale:
            store.pop(k, None)


def _rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    with _rate_lock:
        _prune_windows(_rate_windows, now)
        window = [t for t in _rate_windows.get(client_ip, []) if now - t < 60]
        if len(window) >= RATE_LIMIT_PER_MINUTE:
            _rate_windows[client_ip] = window
            return True
        window.append(now)
        _rate_windows[client_ip] = window
    return False


def _auth_throttled(client_ip: str) -> bool:
    now = time.monotonic()
    with _rate_lock:
        window = [t for t in _auth_failures.get(client_ip, []) if now - t < 60]
        if window:
            _auth_failures[client_ip] = window
        else:
            _auth_failures.pop(client_ip, None)
        return len(window) >= AUTH_MAX_FAILURES_PER_MINUTE


def _record_auth_failure(client_ip: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        _prune_windows(_auth_failures, now)
        window = [t for t in _auth_failures.get(client_ip, []) if now - t < 60]
        window.append(now)
        _auth_failures[client_ip] = window


def _auth_endpoint_throttled(key: str) -> bool:
    now = time.monotonic()
    with _rate_lock:
        window = [t for t in _auth_attempts.get(key, []) if now - t < 60]
        if window:
            _auth_attempts[key] = window
        else:
            _auth_attempts.pop(key, None)
        return len(window) >= AUTH_MAX_ATTEMPTS_PER_MINUTE


def _record_auth_attempt(key: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        _prune_windows(_auth_attempts, now)
        window = [t for t in _auth_attempts.get(key, []) if now - t < 60]
        window.append(now)
        _auth_attempts[key] = window


def _remove_from_staging(place_id: str) -> None:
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


def _extract_cookie(cookie_header: str, name: str) -> Optional[str]:
    match = re.search(rf"(?:^|;\s*){re.escape(name)}=([^;]*)", cookie_header)
    return match.group(1) if match else None


class DashboardHandler(BaseHTTPRequestHandler):
    """Hardened HTTP request handler for dashboard API, auth, GDPR, SSE & SPA."""

    timeout = 10

    def version_string(self) -> str:
        return "BaseHTTP/0.6"

    def _is_secure_request(self) -> bool:
        return (
            self.headers.get("X-Forwarded-Proto", "").strip().lower() == "https"
            or bool(self.headers.get("CF-Connecting-IP"))
        )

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

    def _auth_required(self) -> bool:
        return REQUIRE_USER_AUTH or _auth_service.count_users(UNIFIED_LEADS_FILE) > 0

    def _resolve_principal(self) -> tuple[Optional[AuthPrincipal], int]:
        cookie_header = self.headers.get("Cookie", "")
        raw_session = _extract_cookie(cookie_header, SESSION_COOKIE)
        if raw_session:
            principal = _auth_service.authenticate_session(UNIFIED_LEADS_FILE, raw_session)
            if principal:
                return principal, 0

        if DASHBOARD_TOKEN:
            client_ip = self._client_ip()
            if _auth_throttled(client_ip):
                return None, 429
            provided = self.headers.get("X-Dashboard-Token")
            from_query = False
            if provided is None:
                provided = parse_qs(urlparse(self.path).query).get("token", [None])[0]
                from_query = provided is not None
            if provided is None:
                provided = _extract_cookie(cookie_header, AUTH_COOKIE)
            if provided is not None and hmac.compare_digest(provided, DASHBOARD_TOKEN):
                if from_query:
                    self._set_auth_cookie = True
                return AuthPrincipal(auth_via="token", workspace_id="default", role="admin"), 0
            _record_auth_failure(client_ip)
            return None, 401

        if self._auth_required():
            return None, 401

        return AuthPrincipal(auth_via="local", workspace_id="default", role="admin"), 0

    def _check_csrf(self, principal: AuthPrincipal) -> bool:
        if principal.auth_via != "session":
            return True
        provided = self.headers.get("X-CSRF-Token", "")
        return bool(
            provided and principal.csrf_token and hmac.compare_digest(provided, principal.csrf_token)
        )

    def _queue_session_cookie(self, token: str, max_age: int = SESSION_TTL_HOURS * 3600) -> None:
        self._pending_cookies = getattr(self, "_pending_cookies", [])
        secure_flag = "; Secure" if self._is_secure_request() else ""
        self._pending_cookies.append(
            f"{SESSION_COOKIE}={token}; Path=/; Max-Age={max_age}; SameSite=Strict; HttpOnly{secure_flag}"
        )

    def _send_pending_cookies(self) -> None:
        if getattr(self, "_set_auth_cookie", False):
            secure_flag = "; Secure" if self._is_secure_request() else ""
            self.send_header(
                "Set-Cookie",
                f"{AUTH_COOKIE}={DASHBOARD_TOKEN}; Path=/; "
                f"Max-Age={AUTH_COOKIE_MAX_AGE}; SameSite=Strict; HttpOnly{secure_flag}",
            )
            self._set_auth_cookie = False
        for cookie_val in getattr(self, "_pending_cookies", []):
            self.send_header("Set-Cookie", cookie_val)
        self._pending_cookies = []

    def _send_security_headers(self, *, frame_options: str = "DENY", cache_no_store: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", frame_options)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if self._is_secure_request():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if cache_no_store:
            self.send_header("Cache-Control", "no-store")

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers(cache_no_store=True)
        self._send_pending_cookies()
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
        self._send_pending_cookies()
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
        client_ip = self._client_ip()
        with _sse_lock:
            current = _sse_counts.get(client_ip, 0)
            if current >= MAX_SSE_PER_IP:
                self._send_error("Too many active streams", 429)
                return
            _sse_counts[client_ip] = current + 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._send_security_headers()
            self._send_pending_cookies()
            self.end_headers()
            for snap in _pipeline_service.subscribe():
                chunk = f"data: {json.dumps(snap, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            with _sse_lock:
                left = _sse_counts.get(client_ip, 1) - 1
                if left <= 0:
                    _sse_counts.pop(client_ip, None)
                else:
                    _sse_counts[client_ip] = left

    def _serve_spa_index(self) -> None:
        index = FRONTEND_DIST / "index.html"
        if index.exists():
            self._send_file(index, "text/html; charset=utf-8", extra_headers={"Content-Security-Policy": _APP_CSP})
        else:
            self._send_file(DASHBOARD_DIR / "index.html", "text/html; charset=utf-8")

    def _serve_static_asset(self, path: str) -> bool:
        if not FRONTEND_DIST.exists():
            return False
        relative = path.lstrip("/").replace("/", os.sep)
        candidate = (FRONTEND_DIST / relative).resolve()
        try:
            if candidate.is_relative_to(FRONTEND_DIST.resolve()) and candidate.is_file():
                self._send_file(candidate, self._content_type(candidate))
                return True
        except Exception:
            pass
        return False

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        # Public SPA shell & static assets so users can load the Login/Register UI.
        if path == "/" or path == "/index.html":
            self._serve_spa_index()
            return
        if path.startswith("/assets/") and self._serve_static_asset(path):
            return
        if path == "/api/auth/me":
            raw_session = _extract_cookie(self.headers.get("Cookie", ""), SESSION_COOKIE)
            principal = _auth_service.authenticate_session(UNIFIED_LEADS_FILE, raw_session) if raw_session else None
            has_users = _auth_service.count_users(UNIFIED_LEADS_FILE) > 0
            self._send_json({
                "authenticated": bool(principal),
                "authRequired": REQUIRE_USER_AUTH or has_users,
                "hasUsers": has_users,
                "user": principal.public_user() if principal else None,
                "csrfToken": principal.csrf_token if principal else None,
            })
            return

        principal, auth_status = self._resolve_principal()
        if auth_status or principal is None:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status or 401,
            )
            return

        if path == "/api/health":
            self._send_json(_repository.health_stats(UNIFIED_LEADS_FILE, workspace_id=principal.workspace_id))
            return

        if path == "/api/pipeline/status":
            self._send_json(_pipeline_service.snapshot())
            return

        if path == "/api/pipeline/stream":
            self._handle_sse_stream()
            return

        if path == "/api/auth/export":
            if principal.auth_via != "session" or not principal.user_id:
                self._send_error("Account session required", 401)
                return
            profile = _auth_service.get_user_export_profile(UNIFIED_LEADS_FILE, principal.user_id)
            leads_data = _repository.get_all(UNIFIED_LEADS_FILE, workspace_id=principal.workspace_id)
            events_data = _repository.get_workspace_events(UNIFIED_LEADS_FILE, workspace_id=principal.workspace_id)
            self._send_json({
                "exportedAt": datetime.now(timezone.utc).isoformat(),
                "legalBasis": "GDPR Art. 20 Data Portability",
                "user": profile,
                "leads": leads_data.get("leads", []),
                "events": events_data,
            })
            return

        if path == "/api/leads":
            if _rate_limited(self._client_ip()):
                self._send_error("Too many requests", 429)
                return
            payload = _repository.get_all(UNIFIED_LEADS_FILE, workspace_id=principal.workspace_id)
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
            events = _repository.get_events(UNIFIED_LEADS_FILE, place_id, workspace_id=principal.workspace_id)
            self._send_json({"placeId": place_id, "events": events})
            return

        email_match = re.match(r"^/api/leads/([^/]+)/email$", path)
        if email_match:
            place_id = unquote(email_match.group(1))
            if len(place_id) > MAX_PLACE_ID_LEN:
                self._send_error("Invalid placeId", 400)
                return
            item = _repository.get_one(UNIFIED_LEADS_FILE, place_id, workspace_id=principal.workspace_id)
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

        pages_match = re.match(r"^/pages/(.+)$", path)
        if pages_match:
            relative = pages_match.group(1).replace("/", os.sep).replace("\\", os.sep)
            file_path = GENERATED_PAGES_DIR / relative
            try:
                file_path = file_path.resolve()
                if file_path.is_relative_to(GENERATED_PAGES_DIR.resolve()):
                    # Enforce multi-tenant page ownership when account sessions are active.
                    if principal.auth_via == "session" and not _repository.can_access_page(
                        UNIFIED_LEADS_FILE, file_path.name, principal.workspace_id
                    ):
                        self._send_error("Not found", 404)
                        return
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

        if self._serve_static_asset(path):
            return
        if not path.startswith("/api/"):
            self._serve_spa_index()
            return
        self._send_error("Not found", 404)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        # Public auth endpoints (origin-checked, schema-validated, brute-force rate limited).
        if path == "/api/auth/register":
            client_ip = self._client_ip()
            if _auth_endpoint_throttled(f"reg:{client_ip}"):
                self._send_error("Too many attempts. Please wait a minute.", 429)
                return
            data, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert data is not None
            cleaned, val_err = validate_registration_input(data)
            if val_err or cleaned is None:
                _record_auth_attempt(f"reg:{client_ip}")
                self._send_error(val_err or "Invalid input", 400)
                return
            result, reg_err = _auth_service.register_user(
                UNIFIED_LEADS_FILE,
                email=cleaned["email"],
                name=cleaned["name"],
                password=cleaned["password"],
                invite_code=cleaned["inviteCode"],
                client_ip=client_ip,
            )
            if reg_err or result is None:
                _record_auth_attempt(f"reg:{client_ip}")
                self._send_error(reg_err or "Registration failed", 409)
                return
            self._queue_session_cookie(result["sessionToken"])
            self._send_json({"ok": True, "user": result["user"], "csrfToken": result["csrfToken"]}, 201)
            return

        if path == "/api/auth/login":
            client_ip = self._client_ip()
            if _auth_endpoint_throttled(f"login:{client_ip}"):
                self._send_error("Too many attempts. Please wait a minute.", 429)
                return
            data, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert data is not None
            cleaned, val_err = validate_login_input(data)
            if val_err or cleaned is None:
                _record_auth_attempt(f"login:{client_ip}")
                self._send_error("Invalid email or password", 401)
                return
            email_key = f"login-email:{cleaned['email']}"
            if _auth_endpoint_throttled(email_key):
                self._send_error("Too many attempts. Please wait a minute.", 429)
                return
            result = _auth_service.login_user(
                UNIFIED_LEADS_FILE,
                email=cleaned["email"],
                password=cleaned["password"],
                client_ip=client_ip,
            )
            if not result:
                _record_auth_attempt(f"login:{client_ip}")
                _record_auth_attempt(email_key)
                self._send_error("Invalid email or password", 401)
                return
            self._queue_session_cookie(result["sessionToken"])
            self._send_json({"ok": True, "user": result["user"], "csrfToken": result["csrfToken"]}, 200)
            return

        if path == "/api/auth/logout":
            if not self._origin_allowed():
                self._send_error("Origin not allowed", 403)
                return
            raw_session = _extract_cookie(self.headers.get("Cookie", ""), SESSION_COOKIE)
            if raw_session:
                principal = _auth_service.authenticate_session(UNIFIED_LEADS_FILE, raw_session)
                if principal and not self._check_csrf(principal):
                    self._send_error("CSRF token missing or invalid", 403)
                    return
                _auth_service.revoke_session(UNIFIED_LEADS_FILE, raw_session)
            self._queue_session_cookie("", max_age=0)
            self._send_json({"ok": True})
            return

        principal, auth_status = self._resolve_principal()
        if auth_status or principal is None:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status or 401,
            )
            return
        if not self._check_csrf(principal):
            self._send_error("CSRF token missing or invalid", 403)
            return

        if path == "/api/auth/password":
            if principal.auth_via != "session" or not principal.user_id:
                self._send_error("Account session required", 401)
                return
            client_ip = self._client_ip()
            if _auth_endpoint_throttled(f"pw:{principal.user_id}"):
                self._send_error("Too many attempts. Please wait a minute.", 429)
                return
            data, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert data is not None
            cur_pw = data.get("currentPassword")
            new_pw = data.get("newPassword")
            if not isinstance(cur_pw, str) or not isinstance(new_pw, str):
                self._send_error("currentPassword and newPassword are required", 400)
                return
            res, pw_err = _auth_service.change_password(
                UNIFIED_LEADS_FILE,
                user_id=principal.user_id,
                current_password=cur_pw,
                new_password=new_pw,
                client_ip=client_ip,
            )
            if pw_err or res is None:
                _record_auth_attempt(f"pw:{principal.user_id}")
                self._send_error(pw_err or "Password update failed", 400)
                return
            self._queue_session_cookie(res["sessionToken"])
            self._send_json({"ok": True, "csrfToken": res["csrfToken"]})
            return

        if path == "/api/auth/invites":
            if principal.role != "admin":
                self._send_error("Admin role required", 403)
                return
            invite = _auth_service.create_invite(
                UNIFIED_LEADS_FILE,
                workspace_id=principal.workspace_id,
                created_by=principal.user_id or "local",
            )
            self._send_json(invite, 201)
            return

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
            ws_id = principal.workspace_id
            actor = principal.email
            if not _pipeline_service.start(
                updates["city"],
                updates["sector"],
                updates["max"],
                upsert_fn=lambda items: _repository.upsert_items(
                    UNIFIED_LEADS_FILE, items, workspace_id=ws_id, actor_email=actor
                ),
            ):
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
            ws_id = principal.workspace_id
            actor = principal.email
            started = _pipeline_service.start_demo_simulation(
                upsert_fn=lambda items: _repository.upsert_items(
                    UNIFIED_LEADS_FILE, items, workspace_id=ws_id, actor_email=actor
                ),
                generated_pages_dir=GENERATED_PAGES_DIR,
                city=city,
                sector=sector,
            )
            if not started:
                self._send_error("A pipeline run is already in progress", 409)
                return
            self._send_json({"status": "started"})
            return

        suppress_match = re.match(r"^/api/leads/([^/]+)/suppress$", path)
        if suppress_match:
            if _rate_limited(self._client_ip()):
                self._send_error("Too many requests", 429)
                return
            if not self._origin_allowed():
                self._send_error("Origin not allowed", 403)
                return
            place_id = unquote(suppress_match.group(1))
            if len(place_id) > MAX_PLACE_ID_LEN:
                self._send_error("Invalid placeId", 400)
                return
            suppressed = _repository.suppress_lead(
                UNIFIED_LEADS_FILE,
                place_id,
                workspace_id=principal.workspace_id,
                actor_email=principal.email,
            )
            if not suppressed:
                self._send_error("Lead not found", 404)
                return
            self._send_json({"ok": True, "placeId": place_id, "lead": suppressed.get("lead", {})})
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

        updated = _repository.update_lead(
            UNIFIED_LEADS_FILE,
            place_id,
            updates,
            workspace_id=principal.workspace_id,
            actor_email=principal.email,
        )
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
        principal, auth_status = self._resolve_principal()
        if auth_status or principal is None:
            self._send_error(
                "Unauthorized" if auth_status == 401 else "Too many requests",
                auth_status or 401,
            )
            return
        if not self._check_csrf(principal):
            self._send_error("CSRF token missing or invalid", 403)
            return

        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/auth/account":
            if principal.auth_via != "session" or not principal.user_id:
                self._send_error("Account session required", 401)
                return
            if _auth_endpoint_throttled(f"del:{principal.user_id}"):
                self._send_error("Too many attempts. Please wait a minute.", 429)
                return
            data, err = self._read_json_body()
            if err:
                self._send_error(err[0], err[1])
                return
            assert data is not None
            pw = data.get("password")
            if not isinstance(pw, str) or not pw:
                self._send_error("password confirmation required", 400)
                return
            ok, del_err, purge_ws = _auth_service.delete_user_account(
                UNIFIED_LEADS_FILE, user_id=principal.user_id, password=pw
            )
            if not ok:
                _record_auth_attempt(f"del:{principal.user_id}")
                self._send_error(del_err or "Deletion failed", 403)
                return
            if purge_ws:
                _repository.purge_workspace(UNIFIED_LEADS_FILE, purge_ws)
            self._queue_session_cookie("", max_age=0)
            self._send_json({"ok": True, "deleted": True})
            return

        if path == "/api/leads":
            if _rate_limited(self._client_ip()):
                self._send_error("Too many requests", 429)
                return
            if not self._origin_allowed():
                self._send_error("Origin not allowed", 403)
                return
            deleted = _repository.delete_all(UNIFIED_LEADS_FILE, workspace_id=principal.workspace_id)
            if principal.workspace_id == "default":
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
        if not _repository.delete_lead(UNIFIED_LEADS_FILE, place_id, workspace_id=principal.workspace_id):
            self._send_error("Lead not found", 404)
            return
        if principal.workspace_id == "default":
            _remove_from_staging(place_id)
        self._send_json({"ok": True, "deleted": True, "placeId": place_id})


def run_server(port: int = 8000) -> None:
    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    if host != "127.0.0.1" and not (DASHBOARD_TOKEN or REQUIRE_USER_AUTH):
        print(f"WARNING: dashboard has no authentication; binding to {host} exposes access.")
    if ALLOW_REMOTE and not (DASHBOARD_TOKEN or REQUIRE_USER_AUTH):
        print("WARNING: DASHBOARD_ALLOW_REMOTE=1 without auth configured.")
    if REQUIRE_USER_AUTH:
        print("Account authentication enabled (SQLite scrypt/Argon2 + HttpOnly sessions + CSRF).")
    elif DASHBOARD_TOKEN:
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
