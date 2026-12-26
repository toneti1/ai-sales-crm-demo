"""Tests for the lightweight CRM dashboard server."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import unittest
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = ROOT_DIR / "dashboard"

_tmp_dir = TemporaryDirectory()
TEST_DB = Path(_tmp_dir.name) / "unified_leads.json"

def _reset_test_db():
    sample = {
        "updatedAt": "2026-10-15T12:00:00Z",
        "totalLeads": 1,
        "leads": [
            {
                "lead": {
                    "placeId": "ChIJtest123",
                    "companyName": "Test Corp",
                    "phone": "+34900000000",
                    "website": "https://example.com",
                    "address": "Calle Test 1",
                    "rating": 4.5,
                    "reviewCount": 10,
                    "status": "new",
                    "priority": "high",
                    "notes": "Initial note",
                    "tags": ["test"],
                    "auditScore": 75,
                    "email": "test@example.com",
                    "createdAt": "2026-10-15T10:00:00Z",
                },
                "coldEmail": {
                    "subject": "Test Subject",
                    "body": "Test Body",
                },
            }
        ],
    }
    TEST_DB.write_text(json.dumps(sample), encoding="utf-8")

_reset_test_db()
os.environ["LEADS_DB"] = str(TEST_DB)
os.environ["STAGING_LEADS_DB"] = str(Path(_tmp_dir.name) / "staging_leads.json")

sys.path.insert(0, str(DASHBOARD_DIR))
sys.path.insert(0, str(ROOT_DIR))

from dashboard import server as server_mod  # noqa: E402
from dashboard.server import DashboardHandler  # noqa: E402
from integrate import process_leads_file  # noqa: E402


def get_free_port() -> int:
    """Ask the OS for an ephemeral port."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DashboardServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Refresh the temp database from the real one before each test run.
        _reset_test_db()

        cls.server_port = get_free_port()
        cls.server = HTTPServer(("127.0.0.1", cls.server_port), DashboardHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server_port}"

        # Wait for the server to start listening.
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urlopen(cls.base_url, timeout=1):
                    break
            except Exception:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        # Refresh the temp database before each test method for test isolation.
        _reset_test_db()

    def _get(self, path: str) -> tuple[int, Any]:
        with urlopen(f"{self.base_url}{path}", timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _get_raw(self, path: str) -> tuple[int, bytes]:
        with urlopen(f"{self.base_url}{path}", timeout=10) as resp:
            return resp.status, resp.read()

    def _post(self, path: str, payload: dict) -> tuple[int, Any]:
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post_error(self, path: str, payload: dict) -> tuple[int, str]:
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_index_html_is_served(self):
        status, body = self._get_raw("/")
        self.assertEqual(status, 200)
        self.assertIn(b"AI Sales Assistant CRM", body)
        self.assertIn(b"<div id=\"root\">", body)

    def test_api_leads_returns_valid_json(self):
        status, data = self._get("/api/leads")
        self.assertEqual(status, 200)
        self.assertIn("leads", data)
        self.assertIsInstance(data["leads"], list)

    def test_api_lead_email_returns_email_fields(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available to test email endpoint")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, email = self._get(f"/api/leads/{place_id}/email")
        self.assertEqual(status, 200)
        self.assertEqual(email["placeId"], place_id)
        self.assertIn("subject", email)
        self.assertIn("body", email)

    def test_post_lead_updates_and_persists(self):
        _, before = self._get("/api/leads")
        if not before.get("leads"):
            self.skipTest("No leads available to test update endpoint")

        lead = before["leads"][0]["lead"]
        place_id = lead["placeId"]
        new_status = "contacted" if lead.get("status") != "contacted" else "follow-up-sent"

        status, body = self._post(
            f"/api/leads/{place_id}",
            {"status": new_status, "notes": "Test note", "tags": ["test"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body.get("ok"))
        self.assertEqual(body["lead"]["status"], new_status)
        self.assertEqual(body["lead"]["notes"], "Test note")
        self.assertEqual(body["lead"]["tags"], ["test"])

        # Verify persistence by reading the temp file directly.
        payload = json.loads(TEST_DB.read_text(encoding="utf-8"))
        updated = next(
            (l for l in payload.get("leads", []) if l.get("lead", {}).get("placeId") == place_id),
            None,
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["lead"]["status"], new_status)
        self.assertEqual(updated["lead"]["notes"], "Test note")
        self.assertEqual(updated["lead"]["tags"], ["test"])

    def test_post_lead_rejects_unknown_fields(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, body = self._post_error(
            f"/api/leads/{place_id}", {"unknownField": "value"}
        )
        self.assertEqual(status, 400)
        self.assertIn("Unknown fields", body)

    def test_post_lead_rejects_invalid_status(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, body = self._post_error(
            f"/api/leads/{place_id}", {"status": "not-a-status"}
        )
        self.assertEqual(status, 400)
        self.assertIn("Invalid status", body)

    def test_post_lead_rejects_invalid_priority(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, body = self._post_error(
            f"/api/leads/{place_id}", {"priority": "ultra-critical"}
        )
        self.assertEqual(status, 400)
        self.assertIn("Invalid priority", body)

    def test_post_lead_rejects_non_string_notes(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, body = self._post_error(
            f"/api/leads/{place_id}", {"notes": {"injected": "dict"}}
        )
        self.assertEqual(status, 400)
        self.assertIn("notes must be a string", body)

    def test_post_lead_rejects_invalid_email_sent_at(self):
        _, data = self._get("/api/leads")
        if not data.get("leads"):
            self.skipTest("No leads available")
        place_id = data["leads"][0]["lead"]["placeId"]
        status, body = self._post_error(
            f"/api/leads/{place_id}", {"emailSentAt": "not-a-date"}
        )
        self.assertEqual(status, 400)
        self.assertIn("emailSentAt must be a valid ISO-8601 string", body)

    def test_delete_lead_removes_it(self):
        _, before = self._get("/api/leads")
        if not before.get("leads"):
            self.skipTest("No leads available to delete")

        total_before = before["totalLeads"]
        place_id = before["leads"][0]["lead"]["placeId"]

        req = Request(
            f"{self.base_url}/api/leads/{place_id}",
            method="DELETE",
        )
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)

        _, after = self._get("/api/leads")
        self.assertEqual(after["totalLeads"], total_before - 1)
        self.assertNotIn(place_id, [l.get("lead", {}).get("placeId") for l in after["leads"]])

    def test_delete_decodes_url_encoded_place_id(self):
        # Seed the temp database with a lead whose placeId contains a colon.
        encoded_place_id = "abc%3Adef"
        raw_place_id = "abc:def"
        TEST_DB.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "leads": [
                        {
                            "lead": {
                                "companyName": "Encoded Lead",
                                "placeId": raw_place_id,
                                "status": "new",
                                "priority": "medium",
                                "tags": [],
                                "createdAt": "2026-08-02T00:00:00+00:00",
                            },
                            "audit": {},
                            "coldEmail": {},
                        }
                    ],
                    "totalLeads": 1,
                }
            ),
            encoding="utf-8",
        )

        req = Request(
            f"{self.base_url}/api/leads/{encoded_place_id}",
            method="DELETE",
        )
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)

        _, after = self._get("/api/leads")
        self.assertEqual(after["totalLeads"], 0)
        self.assertEqual(after["leads"], [])

    def test_leads_include_created_at(self):
        _, data = self._get("/api/leads")
        self.assertIn("leads", data)
        if not data["leads"]:
            self.skipTest("No leads available")
        for item in data["leads"]:
            self.assertIn("createdAt", item.get("lead", {}))

    def test_crm_fields_preserved_across_integration_rerun(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_file = tmp_path / "leads.json"
            output_file = tmp_path / "unified_leads.json"
            html_dir = tmp_path / "pages"

            input_file.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "generatedAt": "2026-07-30T00:00:00.000Z",
                        "query": {"city": "Test", "sector": "dentists"},
                        "leads": [
                            {
                                "placeId": "preserve-test-1",
                                "name": "Alpha Dental",
                                "category": "Dentist",
                                "city": "Test",
                                "website": "https://alpha.example",
                                "email": "a@alpha.example",
                                "size": "small",
                                "priority": "medium",
                                "segment": "B",
                                "facts": {
                                    "https": True,
                                    "loadTimeMs": 1000,
                                    "hasContactForm": True,
                                    "bookingEngine": False,
                                    "mobileOverflow": False,
                                    "siteDown": False,
                                },
                                "seoFails": [],
                                "audit": {"painPoints": []},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            result = process_leads_file(input_file, output_file, html_dir)
            self.assertEqual(result["newLeadsAdded"], 1)
            lead0 = result["leads"][0]["lead"]
            self.assertEqual(lead0["status"], "new")

            # Simulate dashboard edits.
            lead0["status"] = "contacted"
            lead0["notes"] = "Follow-up next week"
            lead0["tags"] = ["hot"]
            lead0["emailSentAt"] = "2026-07-30T10:00:00.000Z"
            output_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

            # Re-run integration with the same input.
            result2 = process_leads_file(input_file, output_file, html_dir)
            self.assertEqual(result2["newLeadsAdded"], 0)
            self.assertEqual(result2["totalLeads"], 1)

            lead_after = result2["leads"][0]["lead"]
            self.assertEqual(lead_after["status"], "contacted")
            self.assertEqual(lead_after["notes"], "Follow-up next week")
            self.assertEqual(lead_after["tags"], ["hot"])
            self.assertEqual(lead_after["emailSentAt"], "2026-07-30T10:00:00.000Z")


class TokenAuthTests(unittest.TestCase):
    """Auth behavior when DASHBOARD_TOKEN is configured."""

    TOKEN = "test-token"

    @classmethod
    def setUpClass(cls) -> None:
        cls.server_port = get_free_port()
        cls.server = HTTPServer(("127.0.0.1", cls.server_port), DashboardHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server_port}"
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urlopen(cls.base_url, timeout=1):
                    break
            except HTTPError:
                break  # 401 while token is patched still means the server is up
            except Exception:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        server_mod.DASHBOARD_TOKEN = self.TOKEN
        server_mod._auth_failures.clear()

    def tearDown(self) -> None:
        server_mod.DASHBOARD_TOKEN = ""
        server_mod._auth_failures.clear()

    def _status(self, path: str, token: str | None = None) -> int:
        headers = {"X-Dashboard-Token": token} if token else {}
        req = Request(f"{self.base_url}{path}", headers=headers)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status
        except HTTPError as exc:
            return exc.code

    def test_missing_token_returns_401(self):
        self.assertEqual(self._status("/api/leads"), 401)

    def test_wrong_token_returns_401(self):
        self.assertEqual(self._status("/api/leads", token="nope"), 401)

    def test_header_token_returns_200(self):
        self.assertEqual(self._status("/api/leads", token=self.TOKEN), 200)

    def test_query_token_returns_200(self):
        self.assertEqual(self._status(f"/api/leads?token={self.TOKEN}"), 200)

    def test_five_failures_then_429(self):
        for _ in range(5):
            self.assertEqual(self._status("/api/leads", token="bad"), 401)
        self.assertEqual(self._status("/api/leads", token="bad"), 429)
        # Even the correct token is throttled once the budget is spent.
        self.assertEqual(self._status("/api/leads", token=self.TOKEN), 429)

    def test_query_login_plants_cookie_and_cookie_authenticates(self):
        req = Request(f"{self.base_url}/api/leads?token={self.TOKEN}")
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            set_cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn(f"{server_mod.AUTH_COOKIE}={self.TOKEN}", set_cookie)

        req = Request(
            f"{self.base_url}/api/leads",
            headers={"Cookie": f"{server_mod.AUTH_COOKIE}={self.TOKEN}"},
        )
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)

    def test_security_headers_present(self):
        req = Request(f"{self.base_url}/api/leads", headers={"X-Dashboard-Token": self.TOKEN})
        with urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")

    def test_cookie_secure_flag_on_https(self):
        req = Request(
            f"{self.base_url}/api/leads?token={self.TOKEN}",
            headers={"X-Forwarded-Proto": "https"},
        )
        with urlopen(req, timeout=10) as resp:
            set_cookie = resp.headers.get("Set-Cookie", "")
            self.assertIn("; Secure", set_cookie)

    def test_socket_timeout_configured(self):
        self.assertEqual(DashboardHandler.timeout, 10)

    def test_oversized_place_id_rejected(self):
        long_id = "a" * 300
        req = Request(
            f"{self.base_url}/api/leads/{long_id}",
            data=b"{}",
            headers={"X-Dashboard-Token": self.TOKEN, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=10) as resp:
                self.fail(f"Expected 400, got {resp.status}")
        except HTTPError as exc:
            self.assertEqual(exc.code, 400)

    def test_remote_origin_host_matching(self):
        prev_remote = server_mod.ALLOW_REMOTE
        server_mod.ALLOW_REMOTE = True
        try:
            bad_req = Request(
                f"{self.base_url}/api/leads/some-id",
                data=b"{}",
                headers={
                    "X-Dashboard-Token": self.TOKEN,
                    "Content-Type": "application/json",
                    "Origin": "https://evil.example.com",
                },
                method="POST",
            )
            try:
                with urlopen(bad_req, timeout=10) as resp:
                    self.fail(f"Expected 403, got {resp.status}")
            except HTTPError as exc:
                self.assertEqual(exc.code, 403)
        finally:
            server_mod.ALLOW_REMOTE = prev_remote


class ArchitectureAndFeatureTests(unittest.TestCase):
    """Tests for SQLite WAL repository, activity timeline, editable emails, iframe preview, and SSE."""

    @classmethod
    def setUpClass(cls) -> None:
        _reset_test_db()
        cls.server_port = get_free_port()
        cls.server = HTTPServer(("127.0.0.1", cls.server_port), DashboardHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server_port}"
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urlopen(cls.base_url, timeout=1):
                    break
            except Exception:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        _reset_test_db()
        server_mod.DASHBOARD_TOKEN = ""
        server_mod._auth_failures.clear()

    def _get(self, path: str) -> tuple[int, object, dict[str, str]]:
        with urlopen(f"{self.base_url}{path}", timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)

    def _post(self, path: str, payload: dict) -> tuple[int, object]:
        req = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_health_endpoint_reports_sqlite_wal(self):
        status, data, _ = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["storage"], "sqlite-wal")
        self.assertIsInstance(data["totalLeads"], int)

    def test_sqlite_created_and_events_recorded_on_update(self):
        _, data, _ = self._get("/api/leads")
        place_id = data["leads"][0]["lead"]["placeId"]
        sqlite_file = TEST_DB.with_suffix(".sqlite3")
        self.assertTrue(sqlite_file.exists())

        status, _ = self._post(
            f"/api/leads/{place_id}",
            {"status": "contacted", "notes": "Llamado y enviado email"},
        )
        self.assertEqual(status, 200)

        ev_status, ev_data, _ = self._get(f"/api/leads/{place_id}/events")
        self.assertEqual(ev_status, 200)
        self.assertEqual(ev_data["placeId"], place_id)
        types = [e["eventType"] for e in ev_data["events"]]
        self.assertIn("status_changed", types)
        self.assertIn("notes_updated", types)

    def test_cold_email_edit_persists_and_validates(self):
        _, data, _ = self._get("/api/leads")
        place_id = data["leads"][0]["lead"]["placeId"]

        status, body = self._post(
            f"/api/leads/{place_id}",
            {"coldEmail": {"subject": "Nuevo asunto", "body": "Hola equipo demo"}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["coldEmail"]["subject"], "Nuevo asunto")

        _, email_data, _ = self._get(f"/api/leads/{place_id}/email")
        self.assertEqual(email_data["subject"], "Nuevo asunto")
        self.assertEqual(email_data["body"], "Hola equipo demo")

        bad_status, _ = self._post(
            f"/api/leads/{place_id}",
            {"coldEmail": {"subject": "", "body": "x"}},
        )
        self.assertEqual(bad_status, 400)

    def test_pages_allow_sameorigin_iframe_while_api_stays_deny(self):
        _, _, api_headers = self._get("/api/leads")
        self.assertEqual(api_headers.get("X-Frame-Options"), "DENY")

        pages_dir = server_mod.GENERATED_PAGES_DIR
        pages_dir.mkdir(parents=True, exist_ok=True)
        temp_page = pages_dir / "_tdd_iframe_check.html"
        temp_page.write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
        try:
            with urlopen(f"{self.base_url}/pages/_tdd_iframe_check.html", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
                self.assertIn("frame-ancestors 'self'", resp.headers.get("Content-Security-Policy", ""))
        finally:
            temp_page.unlink(missing_ok=True)

    def test_pipeline_demo_and_sse_stream(self):
        prev_delay = server_mod._pipeline_service.demo_step_delay
        prev_pages_dir = server_mod.GENERATED_PAGES_DIR
        server_mod._pipeline_service.demo_step_delay = 0.02
        server_mod.GENERATED_PAGES_DIR = Path(_tmp_dir.name) / "demo_pages"
        try:
            status, body = self._post(
                "/api/pipeline/demo",
                {"city": "Málaga", "sector": "dentistas"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["status"], "started")

            with urlopen(f"{self.base_url}/api/pipeline/stream", timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
                raw = resp.read().decode("utf-8")

            events = [
                json.loads(line[6:])
                for line in raw.splitlines()
                if line.startswith("data: ")
            ]
            self.assertGreaterEqual(len(events), 1)
            self.assertEqual(events[-1]["stage"], "done")
            self.assertFalse(events[-1]["running"])
            self.assertTrue(events[-1]["result"]["ok"])
        finally:
            server_mod._pipeline_service.demo_step_delay = prev_delay
            server_mod.GENERATED_PAGES_DIR = prev_pages_dir


class AccountSecurityAndPrivacyTests(unittest.TestCase):
    """TDD suite for SQLite accounts, RBAC, multi-tenancy, CSRF, rate-limits, and GDPR."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.acct_dir = TemporaryDirectory()
        cls.acct_db = Path(cls.acct_dir.name) / "acct_leads.json"
        cls.pages_dir = Path(cls.acct_dir.name) / "pages"
        cls.pages_dir.mkdir(parents=True, exist_ok=True)
        cls.server_port = get_free_port()
        cls.server = HTTPServer(("127.0.0.1", cls.server_port), DashboardHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server_port}"
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with urlopen(cls.base_url, timeout=1):
                    break
            except Exception:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.acct_dir.cleanup()

    def setUp(self) -> None:
        import dashboard.repository as repo_mod

        self._prev_db = server_mod.UNIFIED_LEADS_FILE
        self._prev_pages = server_mod.GENERATED_PAGES_DIR
        self._prev_token = server_mod.DASHBOARD_TOKEN
        self._prev_req_auth = getattr(server_mod, "REQUIRE_USER_AUTH", False)
        server_mod.UNIFIED_LEADS_FILE = self.acct_db
        server_mod.GENERATED_PAGES_DIR = self.pages_dir
        server_mod.DASHBOARD_TOKEN = ""
        server_mod.REQUIRE_USER_AUTH = True
        server_mod._auth_failures.clear()
        if hasattr(server_mod, "_auth_attempts"):
            server_mod._auth_attempts.clear()

        # Reset isolated JSON & SQLite files for every test
        for p in (
            self.acct_db,
            self.acct_db.with_suffix(".sqlite3"),
            self.acct_db.with_suffix(".sqlite3-wal"),
            self.acct_db.with_suffix(".sqlite3-shm"),
        ):
            p.unlink(missing_ok=True)

        sample_page = self.pages_dir / "alpha-demo.html"
        sample_page.write_text("<!doctype html><html><body>Alpha Page</body></html>", encoding="utf-8")
        sample = {
            "schemaVersion": 1,
            "totalLeads": 1,
            "leads": [
                {
                    "lead": {
                        "placeId": "admin-lead-1",
                        "companyName": "Alpha Clinic",
                        "industry": "dentist",
                        "location": "Málaga",
                        "email": "contact@alphaclinic.es",
                        "status": "new",
                        "priority": "high",
                        "notes": "Private admin note",
                        "tags": ["b2b"],
                        "websiteScore": 45,
                        "createdAt": "2026-12-01T10:00:00Z",
                    },
                    "audit": {"observed_pain_points": ["Sin reserva"]},
                    "coldEmail": {"subject": "Hola Alpha", "body": "Propuesta Alpha"},
                    "savedHtmlPath": "generated_landing_pages/alpha-demo.html",
                }
            ],
        }
        self.acct_db.write_text(json.dumps(sample), encoding="utf-8")
        self.assertIsNotNone(repo_mod)

    def tearDown(self) -> None:
        server_mod.UNIFIED_LEADS_FILE = self._prev_db
        server_mod.GENERATED_PAGES_DIR = self._prev_pages
        server_mod.DASHBOARD_TOKEN = self._prev_token
        server_mod.REQUIRE_USER_AUTH = self._prev_req_auth
        server_mod._auth_failures.clear()
        if hasattr(server_mod, "_auth_attempts"):
            server_mod._auth_attempts.clear()

    def _req(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        cookie: str | None = None,
        csrf: str | None = None,
    ) -> tuple[int, dict, dict[str, str]]:
        headers: dict[str, str] = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-CSRF-Token"] = csrf
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, (json.loads(raw) if raw.startswith("{") else {"raw": raw}), dict(resp.headers)
        except HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, (json.loads(raw) if raw.startswith("{") else {"raw": raw}), dict(exc.headers)

    @staticmethod
    def _extract_cookie(headers: dict[str, str], name: str = "crm_session") -> str | None:
        for k, v in headers.items():
            if k.lower() == "set-cookie" and f"{name}=" in v:
                return v.split(";", 1)[0]
        return None

    def _register(
        self,
        email: str,
        password: str = "StrongPass2026!",
        name: str = "Test User",
        invite_code: str | None = None,
        age_confirmed: bool = True,
        privacy_accepted: bool = True,
    ) -> tuple[int, dict, dict[str, str]]:
        body: dict = {
            "email": email,
            "name": name,
            "password": password,
            "ageConfirmed": age_confirmed,
            "privacyAccepted": privacy_accepted,
        }
        if invite_code is not None:
            body["inviteCode"] = invite_code
        return self._req("POST", "/api/auth/register", body)

    def test_unauthenticated_enforcement_and_security_headers(self):
        st, _, hdrs = self._req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("default-src 'self'", hdrs.get("Content-Security-Policy", ""))
        self.assertIn("camera=()", hdrs.get("Permissions-Policy", ""))

        me_st, me_body, me_hdrs = self._req("GET", "/api/auth/me")
        self.assertEqual(me_st, 200)
        self.assertFalse(me_body["authenticated"])
        self.assertTrue(me_body["authRequired"])
        self.assertEqual(me_hdrs.get("Cache-Control"), "no-store")

        leads_st, _, _ = self._req("GET", "/api/leads")
        self.assertEqual(leads_st, 401)
        demo_st, _, _ = self._req("POST", "/api/pipeline/demo", {"city": "Málaga", "sector": "dentistas"})
        self.assertEqual(demo_st, 401)
        page_st, _, _ = self._req("GET", "/pages/alpha-demo.html")
        self.assertEqual(page_st, 401)

    def test_registration_enforces_password_and_legal_consents(self):
        self.assertEqual(self._register("bad@example.com", password="123")[0], 400)
        self.assertEqual(self._register("not-an-email")[0], 400)
        self.assertEqual(self._register("kid@example.com", age_confirmed=False)[0], 400)
        self.assertEqual(self._register("noconsent@example.com", privacy_accepted=False)[0], 400)

    def test_first_user_is_admin_with_salted_scrypt_and_hashed_session(self):
        import hashlib
        import sqlite3

        st, body, hdrs = self._register("admin@acme.es", password="SuperSecret123!", name="Admin")
        self.assertEqual(st, 201)
        self.assertEqual(body["user"]["role"], "admin")
        self.assertTrue(body["user"]["workspaceId"].startswith("ws-"))
        self.assertTrue(body["csrfToken"])

        cookie = self._extract_cookie(hdrs)
        self.assertIsNotNone(cookie)
        # New admin CRM starts completely empty (does not inherit legacy default leads)
        _, admin_leads, _ = self._req("GET", "/api/leads", cookie=cookie)
        self.assertEqual(admin_leads["totalLeads"], 0)
        raw_token = cookie.split("=", 1)[1]
        set_cookie_val = hdrs.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie_val)
        self.assertIn("SameSite=Strict", set_cookie_val)

        # Verify DB stores only salted hash + SHA-256 of session token
        conn = sqlite3.connect(str(self.acct_db.with_suffix(".sqlite3")))
        try:
            pw_hash = conn.execute("SELECT password_hash FROM users WHERE email = ?", ("admin@acme.es",)).fetchone()[0]
            self.assertTrue(pw_hash.startswith(("$scrypt$", "$argon2id$", "$2b$")))
            self.assertNotIn("SuperSecret123!", pw_hash)

            tok_hash = conn.execute("SELECT token_sha256 FROM sessions").fetchone()[0]
            self.assertNotEqual(tok_hash, raw_token)
            self.assertEqual(tok_hash, hashlib.sha256(raw_token.encode("utf-8")).hexdigest())
        finally:
            conn.close()

    def test_csrf_required_on_session_mutations_and_actor_logged(self):
        _, admin_body, admin_hdrs = self._register("admin@acme.es")
        cookie = self._extract_cookie(admin_hdrs)
        csrf = admin_body["csrfToken"]
        admin_ws = admin_body["user"]["workspaceId"]
        server_mod._repository.upsert_items(
            self.acct_db,
            [
                {
                    "lead": {
                        "placeId": "admin-lead-1",
                        "companyName": "Alpha Clinic",
                        "email": "contact@alphaclinic.es",
                        "status": "new",
                    },
                    "coldEmail": {"subject": "Hola", "body": "Cuerpo"},
                    "savedHtmlPath": "generated_landing_pages/alpha-demo.html",
                }
            ],
            workspace_id=admin_ws,
        )

        # Without CSRF header -> 403
        no_csrf_st, _, _ = self._req("POST", "/api/leads/admin-lead-1", {"status": "contacted"}, cookie=cookie)
        self.assertEqual(no_csrf_st, 403)

        # With valid CSRF header -> 200 and actor recorded in timeline
        ok_st, _, _ = self._req("POST", "/api/leads/admin-lead-1", {"status": "contacted"}, cookie=cookie, csrf=csrf)
        self.assertEqual(ok_st, 200)
        ev_st, ev_body, _ = self._req("GET", "/api/leads/admin-lead-1/events", cookie=cookie)
        self.assertEqual(ev_st, 200)
        self.assertTrue(any(e.get("actorEmail") == "admin@acme.es" for e in ev_body["events"]))

    def test_multi_tenant_bola_isolation_and_team_invites(self):
        _, admin_body, admin_hdrs = self._register("admin@acme.es")
        admin_cookie = self._extract_cookie(admin_hdrs)
        admin_csrf = admin_body["csrfToken"]
        admin_ws = admin_body["user"]["workspaceId"]
        server_mod._repository.upsert_items(
            self.acct_db,
            [
                {
                    "lead": {
                        "placeId": "admin-lead-1",
                        "companyName": "Alpha Clinic",
                        "email": "contact@alphaclinic.es",
                        "status": "new",
                    },
                    "coldEmail": {"subject": "Hola", "body": "Cuerpo"},
                    "savedHtmlPath": "generated_landing_pages/alpha-demo.html",
                }
            ],
            workspace_id=admin_ws,
        )

        # Independent signup -> isolated empty workspace
        st2, body2, hdrs2 = self._register("user2@other.es")
        self.assertEqual(st2, 201)
        self.assertEqual(body2["user"]["role"], "member")
        self.assertNotEqual(body2["user"]["workspaceId"], admin_ws)
        cookie2 = self._extract_cookie(hdrs2)
        csrf2 = body2["csrfToken"]

        # user2 cannot list, read, edit, delete, or view page of admin's lead
        _, u2_leads, _ = self._req("GET", "/api/leads", cookie=cookie2)
        self.assertEqual(u2_leads["totalLeads"], 0)
        self.assertEqual(self._req("GET", "/api/leads/admin-lead-1/email", cookie=cookie2)[0], 404)
        self.assertEqual(self._req("POST", "/api/leads/admin-lead-1", {"status": "won"}, cookie=cookie2, csrf=csrf2)[0], 404)
        self.assertEqual(self._req("DELETE", "/api/leads/admin-lead-1", cookie=cookie2, csrf=csrf2)[0], 404)
        self.assertEqual(self._req("GET", "/pages/alpha-demo.html", cookie=cookie2)[0], 404)

        # Non-admin cannot create invites
        inv_forbidden, _, _ = self._req("POST", "/api/auth/invites", {}, cookie=cookie2, csrf=csrf2)
        self.assertEqual(inv_forbidden, 403)

        # Admin generates invite code -> user3 joins admin's workspace and sees team lead
        inv_st, inv_body, _ = self._req("POST", "/api/auth/invites", {}, cookie=admin_cookie, csrf=admin_csrf)
        self.assertEqual(inv_st, 201)
        st3, body3, hdrs3 = self._register("user3@acme.es", invite_code=inv_body["inviteCode"])
        self.assertEqual(st3, 201)
        self.assertEqual(body3["user"]["workspaceId"], admin_ws)
        cookie3 = self._extract_cookie(hdrs3)
        _, u3_leads, _ = self._req("GET", "/api/leads", cookie=cookie3)
        self.assertEqual(u3_leads["totalLeads"], 1)

    def test_login_generic_errors_and_rate_limit(self):
        self._register("admin@acme.es", password="CorrectPassword9!")

        st_email, body_email, _ = self._req("POST", "/api/auth/login", {"email": "nobody@acme.es", "password": "WrongPassword9!"})
        st_pw, body_pw, _ = self._req("POST", "/api/auth/login", {"email": "admin@acme.es", "password": "WrongPassword9!"})
        self.assertEqual(st_email, 401)
        self.assertEqual(st_pw, 401)
        self.assertEqual(body_email["error"], body_pw["error"])

        # Burn remaining budget and expect 429
        for _ in range(4):
            self._req("POST", "/api/auth/login", {"email": "admin@acme.es", "password": "WrongPassword9!"})
        st_rl, _, _ = self._req("POST", "/api/auth/login", {"email": "admin@acme.es", "password": "CorrectPassword9!"})
        self.assertEqual(st_rl, 429)

    def test_gdpr_suppress_export_and_account_erasure(self):
        import hashlib
        import sqlite3

        _, admin_body, admin_hdrs = self._register("admin@acme.es", password="AdminPassword9!")
        admin_cookie = self._extract_cookie(admin_hdrs)
        admin_csrf = admin_body["csrfToken"]
        admin_ws = admin_body["user"]["workspaceId"]
        server_mod._repository.upsert_items(
            self.acct_db,
            [
                {
                    "lead": {
                        "placeId": "admin-lead-1",
                        "companyName": "Alpha Clinic",
                        "email": "contact@alphaclinic.es",
                        "notes": "Private note",
                        "status": "new",
                    }
                }
            ],
            workspace_id=admin_ws,
        )

        # Art. 21 suppress lead email
        sup_st, sup_body, _ = self._req("POST", "/api/leads/admin-lead-1/suppress", {}, cookie=admin_cookie, csrf=admin_csrf)
        self.assertEqual(sup_st, 200)
        self.assertIsNone(sup_body["lead"]["email"])
        self.assertEqual(sup_body["lead"]["status"], "declined")
        self.assertEqual(sup_body["lead"]["notes"], "")

        conn = sqlite3.connect(str(self.acct_db.with_suffix(".sqlite3")))
        try:
            expected_sha = hashlib.sha256(b"contact@alphaclinic.es").hexdigest()
            row = conn.execute("SELECT email_sha256 FROM suppressed_emails").fetchone()
            self.assertEqual(row[0], expected_sha)
        finally:
            conn.close()

        # Re-upsert with suppressed email strips the email
        server_mod._repository.upsert_items(
            self.acct_db,
            [
                {
                    "lead": {
                        "placeId": "admin-lead-reimport",
                        "companyName": "Alpha Clinic New",
                        "email": "contact@alphaclinic.es",
                        "status": "new",
                    }
                }
            ],
            workspace_id=admin_ws,
        )
        reimp = server_mod._repository.get_one(self.acct_db, "admin-lead-reimport", workspace_id=admin_ws)
        self.assertIsNone(reimp["lead"]["email"])

        # Art. 20 export
        exp_st, exp_body, _ = self._req("GET", "/api/auth/export", cookie=admin_cookie)
        self.assertEqual(exp_st, 200)
        self.assertNotIn("password_hash", json.dumps(exp_body))
        self.assertEqual(exp_body["user"]["email"], "admin@acme.es")
        self.assertIn("leads", exp_body)
        self.assertIn("events", exp_body)

        # Art. 17 erase isolated second user
        _, u2_body, u2_hdrs = self._register("u2@other.es", password="UserTwoPass9!")
        u2_cookie = self._extract_cookie(u2_hdrs)
        u2_csrf = u2_body["csrfToken"]
        del_st, _, _ = self._req("DELETE", "/api/auth/account", {"password": "UserTwoPass9!"}, cookie=u2_cookie, csrf=u2_csrf)
        self.assertEqual(del_st, 200)
        _, after_me, _ = self._req("GET", "/api/auth/me", cookie=u2_cookie)
        self.assertFalse(after_me["authenticated"])


if __name__ == "__main__":
    unittest.main()
