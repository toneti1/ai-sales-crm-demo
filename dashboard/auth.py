"""SQLite account, session, RBAC, invite, and GDPR service (zero extra deps).

Uses argon2/bcrypt automatically if installed; otherwise uses Python stdlib
hashlib.scrypt (N=16384, r=8, p=1) with per-user random salt and constant-time compare.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SESSION_TTL_HOURS = 12
INVITE_TTL_HOURS = 24
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,24}$")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64
_SCRYPT_MAXMEM = 33554432

try:
    import argon2  # type: ignore[import-not-found]

    _ARGON2_HASHER = argon2.PasswordHasher()
except Exception:
    _ARGON2_HASHER = None

try:
    import bcrypt  # type: ignore[import-not-found]
except Exception:
    bcrypt = None  # type: ignore[assignment]


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _db_path_for(json_path: Path) -> Path:
    return json_path.with_suffix(".sqlite3")


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    """Hash a password using Argon2id/Bcrypt when installed, else salted scrypt."""
    if _ARGON2_HASHER is not None:
        return str(_ARGON2_HASHER.hash(password))
    if bcrypt is not None:
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
    # ponytail: stdlib scrypt avoids pip deps on Windows portable/macOS; upgrade to argon2-cffi if adding deps.
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )
    return f"$scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Verify a password against a stored salted hash in constant time."""
    if not password or not encoded:
        return False
    try:
        if encoded.startswith("$argon2") and _ARGON2_HASHER is not None:
            return bool(_ARGON2_HASHER.verify(encoded, password))
        if encoded.startswith(("$2a$", "$2b$", "$2y$")) and bcrypt is not None:
            return bool(bcrypt.checkpw(password.encode("utf-8"), encoded.encode("utf-8")))
        if encoded.startswith("$scrypt$"):
            parts = encoded.split("$")
            if len(parts) != 7:
                return False
            _, _, n_s, r_s, p_s, salt_hex, expected_hex = parts
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(expected_hex)
            dk = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=int(n_s),
                r=int(r_s),
                p=int(p_s),
                maxmem=_SCRYPT_MAXMEM,
                dklen=len(expected),
            )
            return hmac.compare_digest(dk, expected)
    except Exception:
        return False
    return False


_DUMMY_PASSWORD_HASH = hash_password("DummyConstantTimeGuard2026!")


def validate_password_strength(password: Any, email: str = "") -> Optional[str]:
    if not isinstance(password, str):
        return "password must be a string"
    if len(password) < 10 or len(password) > 128:
        return "password must be 10-128 characters long"
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "password must include at least one letter and one number"
    local = email.split("@", 1)[0].strip().lower() if "@" in email else ""
    if local and password.strip().lower() == local:
        return "password must not match your email name"
    return None


def validate_registration_input(data: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    email = data.get("email")
    name = data.get("name")
    password = data.get("password")
    age_confirmed = data.get("ageConfirmed")
    privacy_accepted = data.get("privacyAccepted")
    invite_code = data.get("inviteCode")

    if not isinstance(email, str):
        return None, "email must be a string"
    email_norm = email.strip().lower()
    if len(email_norm) > 254 or not EMAIL_RE.match(email_norm):
        return None, "email must be a valid email address"

    if not isinstance(name, str):
        return None, "name must be a string"
    name_clean = CONTROL_CHAR_RE.sub("", name).strip()
    if not 1 <= len(name_clean) <= 80:
        return None, "name must be 1-80 characters"

    pw_err = validate_password_strength(password, email_norm)
    if pw_err:
        return None, pw_err

    if age_confirmed is not True:
        return None, "You must confirm you are 18 or older (COPPA/B2B compliance)"
    if privacy_accepted is not True:
        return None, "You must accept the privacy notice"

    clean_invite: Optional[str] = None
    if invite_code is not None and invite_code != "":
        if not isinstance(invite_code, str) or not 8 <= len(invite_code.strip()) <= 64:
            return None, "inviteCode format is invalid"
        clean_invite = invite_code.strip()

    return {
        "email": email_norm,
        "name": name_clean,
        "password": password,
        "inviteCode": clean_invite,
    }, None


def validate_login_input(data: Dict[str, Any]) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    email = data.get("email")
    password = data.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        return None, "email and password are required"
    email_norm = email.strip().lower()
    if not email_norm or len(email_norm) > 254 or not password or len(password) > 128:
        return None, "Invalid email or password"
    return {"email": email_norm, "password": password}, None


@dataclass
class AuthPrincipal:
    auth_via: str  # "session" | "token" | "local"
    workspace_id: str
    role: str
    user_id: Optional[str] = None
    email: Optional[str] = None
    name: Optional[str] = None
    csrf_token: Optional[str] = None

    def public_user(self) -> Optional[Dict[str, Any]]:
        if not self.user_id:
            return None
        return {
            "id": self.user_id,
            "email": self.email,
            "name": self.name,
            "role": self.role,
            "workspaceId": self.workspace_id,
        }


def init_auth_schema(conn: sqlite3.Connection) -> None:
    """Create account, session, invite, and GDPR suppression tables if missing."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            age_confirmed_at TEXT NOT NULL,
            privacy_accepted_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_users_workspace ON users (workspace_id);
        CREATE TABLE IF NOT EXISTS sessions (
            token_sha256 TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            csrf_token TEXT NOT NULL,
            ip_hash TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id);
        CREATE TABLE IF NOT EXISTS workspace_invites (
            code_sha256 TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            created_by TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_by TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS suppressed_emails (
            workspace_id TEXT NOT NULL,
            email_sha256 TEXT NOT NULL,
            reason TEXT NOT NULL,
            suppressed_at TEXT NOT NULL,
            PRIMARY KEY (workspace_id, email_sha256)
        );
        """
    )


class AuthService:
    """Thread-safe account, session, invite, and GDPR erasure service."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._ip_salt = os.environ.get("IP_HASH_SALT") or secrets.token_hex(16)

    def _connect(self, json_path: Path) -> sqlite3.Connection:
        db_path = _db_path_for(json_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        init_auth_schema(conn)
        return conn

    def _hash_ip(self, client_ip: str) -> str:
        return hmac.new(
            self._ip_salt.encode("utf-8"),
            (client_ip or "").encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]

    def _create_session_unlocked(
        self, conn: sqlite3.Connection, user_id: str, client_ip: str
    ) -> Tuple[str, str, str]:
        raw_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(24)
        token_hash = _sha256_hex(raw_token)
        now = _now_utc()
        expires = (now + timedelta(hours=SESSION_TTL_HOURS)).isoformat()
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now.isoformat(),))
        conn.execute(
            "INSERT INTO sessions (token_sha256, user_id, csrf_token, ip_hash, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (token_hash, user_id, csrf_token, self._hash_ip(client_ip), now.isoformat(), expires),
        )
        return raw_token, csrf_token, expires

    def count_users(self, json_path: Path) -> int:
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
                return int(row["c"]) if row else 0
            finally:
                conn.close()

    def register_user(
        self,
        json_path: Path,
        *,
        email: str,
        name: str,
        password: str,
        invite_code: Optional[str],
        client_ip: str,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        pw_hash = hash_password(password)
        now = _now_iso()
        with self._lock:
            conn = self._connect(json_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone()
                if existing:
                    conn.execute("ROLLBACK")
                    return None, "An account with this email already exists"

                total_users = int(conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"])
                invite_hash: Optional[str] = None
                if total_users == 0:
                    role = "admin"
                    workspace_id = f"ws-{secrets.token_hex(8)}"
                elif invite_code:
                    invite_hash = _sha256_hex(invite_code)
                    inv = conn.execute(
                        "SELECT workspace_id, expires_at, used_by FROM workspace_invites "
                        "WHERE code_sha256 = ?",
                        (invite_hash,),
                    ).fetchone()
                    if not inv or inv["used_by"] or inv["expires_at"] <= now:
                        conn.execute("ROLLBACK")
                        return None, "Invalid or expired invite code"
                    role = "member"
                    workspace_id = str(inv["workspace_id"])
                else:
                    role = "member"
                    workspace_id = f"ws-{secrets.token_hex(8)}"

                user_id = f"usr-{secrets.token_hex(8)}"
                conn.execute(
                    "INSERT INTO users (id, email, name, password_hash, role, workspace_id, "
                    "age_confirmed_at, privacy_accepted_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, email, name, pw_hash, role, workspace_id, now, now, now),
                )
                if invite_hash:
                    conn.execute(
                        "UPDATE workspace_invites SET used_by = ? WHERE code_sha256 = ?",
                        (user_id, invite_hash),
                    )
                raw_token, csrf_token, expires = self._create_session_unlocked(conn, user_id, client_ip)
                conn.execute("COMMIT")
                return {
                    "user": {
                        "id": user_id,
                        "email": email,
                        "name": name,
                        "role": role,
                        "workspaceId": workspace_id,
                        "createdAt": now,
                    },
                    "sessionToken": raw_token,
                    "csrfToken": csrf_token,
                    "expiresAt": expires,
                }, None
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def login_user(
        self, json_path: Path, *, email: str, password: str, client_ip: str
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute(
                    "SELECT id, email, name, password_hash, role, workspace_id, created_at "
                    "FROM users WHERE email = ?",
                    (email,),
                ).fetchone()
                if not row:
                    verify_password(password, _DUMMY_PASSWORD_HASH)
                    return None
                if not verify_password(password, str(row["password_hash"])):
                    return None
                conn.execute("BEGIN IMMEDIATE")
                raw_token, csrf_token, expires = self._create_session_unlocked(
                    conn, str(row["id"]), client_ip
                )
                conn.execute("COMMIT")
                return {
                    "user": {
                        "id": str(row["id"]),
                        "email": str(row["email"]),
                        "name": str(row["name"]),
                        "role": str(row["role"]),
                        "workspaceId": str(row["workspace_id"]),
                        "createdAt": str(row["created_at"]),
                    },
                    "sessionToken": raw_token,
                    "csrfToken": csrf_token,
                    "expiresAt": expires,
                }
            finally:
                conn.close()

    def authenticate_session(self, json_path: Path, raw_token: str) -> Optional[AuthPrincipal]:
        if not raw_token or len(raw_token) > 256:
            return None
        token_hash = _sha256_hex(raw_token)
        now = _now_iso()
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute(
                    "SELECT s.csrf_token, s.expires_at, u.id, u.email, u.name, u.role, u.workspace_id "
                    "FROM sessions s JOIN users u ON u.id = s.user_id "
                    "WHERE s.token_sha256 = ?",
                    (token_hash,),
                ).fetchone()
                if not row:
                    return None
                if str(row["expires_at"]) <= now:
                    conn.execute("DELETE FROM sessions WHERE token_sha256 = ?", (token_hash,))
                    return None
                return AuthPrincipal(
                    auth_via="session",
                    workspace_id=str(row["workspace_id"]),
                    role=str(row["role"]),
                    user_id=str(row["id"]),
                    email=str(row["email"]),
                    name=str(row["name"]),
                    csrf_token=str(row["csrf_token"]),
                )
            finally:
                conn.close()

    def revoke_session(self, json_path: Path, raw_token: str) -> None:
        if not raw_token:
            return
        with self._lock:
            conn = self._connect(json_path)
            try:
                conn.execute("DELETE FROM sessions WHERE token_sha256 = ?", (_sha256_hex(raw_token),))
            finally:
                conn.close()

    def change_password(
        self,
        json_path: Path,
        *,
        user_id: str,
        current_password: str,
        new_password: str,
        client_ip: str,
    ) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute(
                    "SELECT email, password_hash FROM users WHERE id = ?", (user_id,)
                ).fetchone()
                if not row or not verify_password(current_password, str(row["password_hash"])):
                    return None, "Current password is incorrect"
                pw_err = validate_password_strength(new_password, str(row["email"]))
                if pw_err:
                    return None, pw_err
                new_hash = hash_password(new_password)
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user_id))
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                raw_token, csrf_token, expires = self._create_session_unlocked(conn, user_id, client_ip)
                conn.execute("COMMIT")
                return {
                    "sessionToken": raw_token,
                    "csrfToken": csrf_token,
                    "expiresAt": expires,
                }, None
            finally:
                conn.close()

    def create_invite(self, json_path: Path, *, workspace_id: str, created_by: str) -> Dict[str, str]:
        raw_code = f"INV-{secrets.token_urlsafe(12)}"
        code_hash = _sha256_hex(raw_code)
        now = _now_utc()
        expires = (now + timedelta(hours=INVITE_TTL_HOURS)).isoformat()
        with self._lock:
            conn = self._connect(json_path)
            try:
                conn.execute(
                    "INSERT INTO workspace_invites (code_sha256, workspace_id, created_by, expires_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (code_hash, workspace_id, created_by, expires, now.isoformat()),
                )
            finally:
                conn.close()
        return {"inviteCode": raw_code, "expiresAt": expires, "workspaceId": workspace_id}

    def get_user_export_profile(self, json_path: Path, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute(
                    "SELECT id, email, name, role, workspace_id, age_confirmed_at, privacy_accepted_at, created_at "
                    "FROM users WHERE id = ?",
                    (user_id,),
                ).fetchone()
                if not row:
                    return None
                return {
                    "id": str(row["id"]),
                    "email": str(row["email"]),
                    "name": str(row["name"]),
                    "role": str(row["role"]),
                    "workspaceId": str(row["workspace_id"]),
                    "ageConfirmedAt": str(row["age_confirmed_at"]),
                    "privacyAcceptedAt": str(row["privacy_accepted_at"]),
                    "createdAt": str(row["created_at"]),
                }
            finally:
                conn.close()

    def delete_user_account(
        self, json_path: Path, *, user_id: str, password: str
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Delete user & sessions. Returns (ok, error, workspace_to_purge)."""
        with self._lock:
            conn = self._connect(json_path)
            try:
                row = conn.execute(
                    "SELECT password_hash, workspace_id FROM users WHERE id = ?", (user_id,)
                ).fetchone()
                if not row:
                    return False, "Account not found", None
                if not verify_password(password, str(row["password_hash"])):
                    return False, "Password confirmation failed", None
                workspace_id = str(row["workspace_id"])
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                remaining = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM users WHERE workspace_id = ?",
                        (workspace_id,),
                    ).fetchone()["c"]
                )
                purge_ws = workspace_id if (remaining == 0 and workspace_id != "default") else None
                conn.execute("COMMIT")
                return True, None, purge_ws
            finally:
                conn.close()
