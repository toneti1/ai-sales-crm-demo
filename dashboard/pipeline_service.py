"""Streaming pipeline execution service with Server-Sent Events (SSE) support."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

PIPELINE_TIMEOUT_SECONDS = 30 * 60
MAX_LOG_LINES = 200


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_log_line(line: str) -> Optional[str]:
    """Strip noisy debug output and local filesystem paths from user-facing logs."""
    stripped = line.strip()
    if not stripped:
        return None
    low = stripped.lower()
    if "[debug]" in low:
        return None
    if "cli.js" in low and "node" in low:
        return None
    if stripped.startswith("Database:"):
        return None
    cleaned = re.sub(r"[A-Za-z]:\\[^\s'\"]+", "<local>", stripped)
    return cleaned


def _summarize_failure(lines: List[str]) -> str:
    """Return a concise single-line failure message without dumping raw stdout."""
    for raw in reversed(lines):
        if any(tag in raw for tag in ("Pipeline failed:", "Fatal error:", "[error]")):
            cleaned = re.sub(r"[A-Za-z]:\\[^\s'\"]+", "<local>", raw).strip()
            return cleaned[:220]
    return "Lead search failed. Check the activity log above for details."


def _infer_stage(line: str, current_stage: str, current_progress: int) -> tuple[str, int]:
    low = line.lower()
    if "scraping leads" in low or "maps" in low:
        return "scraping", max(current_progress, 25)
    if "crawl" in low or "audit" in low or "enrich" in low:
        return "auditing", max(current_progress, 55)
    if "integrating" in low or "generating" in low:
        return "generating", max(current_progress, 85)
    return current_stage, current_progress


class PipelineService:
    """Manages pipeline subprocess runs, instant demo runs, and live SSE subscribers."""

    def __init__(self, root_dir: Path, demo_step_delay: float = 0.65) -> None:
        self.root_dir = root_dir
        self.demo_step_delay = demo_step_delay
        self._cond = threading.Condition()
        self._version = 0
        self._state: Dict[str, Any] = {
            "running": False,
            "stage": "idle",
            "progress": 0,
            "logs": [],
            "startedAt": None,
            "finishedAt": None,
            "result": None,
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._cond:
            return {
                "running": self._state["running"],
                "stage": self._state["stage"],
                "progress": self._state["progress"],
                "logs": list(self._state["logs"]),
                "startedAt": self._state["startedAt"],
                "finishedAt": self._state["finishedAt"],
                "result": self._state["result"],
            }

    def _emit_locked(
        self,
        *,
        stage: Optional[str] = None,
        progress: Optional[int] = None,
        log: Optional[str] = None,
        running: Optional[bool] = None,
        finished_at: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        if stage is not None:
            self._state["stage"] = stage
        if progress is not None:
            self._state["progress"] = max(0, min(100, progress))
        if log is not None:
            self._state["logs"].append(log.rstrip())
            if len(self._state["logs"]) > MAX_LOG_LINES:
                self._state["logs"] = self._state["logs"][-MAX_LOG_LINES:]
        if running is not None:
            self._state["running"] = running
        if finished_at is not None:
            self._state["finishedAt"] = finished_at
        if result is not None:
            self._state["result"] = result
        self._version += 1
        self._cond.notify_all()

    def subscribe(self, max_wait_seconds: float = 35 * 60) -> Iterator[Dict[str, Any]]:
        """Yield state snapshots whenever the pipeline emits progress until finished."""
        deadline = time.monotonic() + max_wait_seconds
        last_version = -1
        while time.monotonic() < deadline:
            with self._cond:
                if self._version == last_version and self._state["running"]:
                    self._cond.wait(timeout=1.0)
                snap = {
                    "running": self._state["running"],
                    "stage": self._state["stage"],
                    "progress": self._state["progress"],
                    "logs": list(self._state["logs"]),
                    "startedAt": self._state["startedAt"],
                    "finishedAt": self._state["finishedAt"],
                    "result": self._state["result"],
                }
                current_version = self._version
            if current_version != last_version:
                last_version = current_version
                yield snap
            if not snap["running"]:
                return

    def start(
        self,
        city: str,
        sector: str,
        max_results: int,
        upsert_fn: Optional[Callable[[List[Dict[str, Any]]], tuple[int, int]]] = None,
    ) -> bool:
        """Launch the real scraper pipeline in a streaming background thread."""
        with self._cond:
            if self._state["running"]:
                return False
            self._state["logs"] = []
            self._state["result"] = None
            self._state["startedAt"] = _now_iso()
            self._state["finishedAt"] = None
            self._emit_locked(
                running=True,
                stage="scraping",
                progress=10,
                log=f"Starting pipeline for '{sector}' in '{city}' (max {max_results})...",
            )

        threading.Thread(
            target=self._run_worker,
            args=(city, sector, max_results, upsert_fn),
            daemon=True,
        ).start()
        return True

    def _run_worker(
        self,
        city: str,
        sector: str,
        max_results: int,
        upsert_fn: Optional[Callable[[List[Dict[str, Any]]], tuple[int, int]]] = None,
    ) -> None:
        script = self.root_dir / "run_pipeline.py"
        if not script.exists():
            result = {
                "ok": False,
                "added": 0,
                "total": 0,
                "stdout": "",
                "stderr": (
                    "The pipeline (lead scraper) is not available in this demo "
                    "copy. Try Instant Demo Run instead."
                ),
            }
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="error",
                    progress=100,
                    finished_at=_now_iso(),
                    log=result["stderr"],
                    result=result,
                )
            return

        tmp_output: Optional[Path] = None
        if upsert_fn is not None:
            fd, tmp_name = tempfile.mkstemp(prefix="tenant-pipeline-", suffix=".json")
            os.close(fd)
            tmp_output = Path(tmp_name)
            tmp_output.unlink(missing_ok=True)

        cmd = [
            sys.executable,
            "-u",
            str(script),
            "--city",
            city,
            "--sector",
            sector,
            "--max",
            str(max_results),
            "--skip-build",
        ]
        if tmp_output is not None:
            cmd.extend(["--output", str(tmp_output)])
        clean_env = os.environ.copy()
        clean_env.pop("DASHBOARD_TOKEN", None)
        clean_env.pop("DASHBOARD_ALLOW_REMOTE", None)
        captured_lines: List[str] = []
        started = time.monotonic()

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.root_dir),
                env=clean_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.rstrip()
                if line:
                    captured_lines.append(line)
                    clean_line = _sanitize_log_line(line)
                    with self._cond:
                        next_stage, next_prog = _infer_stage(
                            line, self._state["stage"], self._state["progress"]
                        )
                        if clean_line is not None:
                            self._emit_locked(stage=next_stage, progress=next_prog, log=clean_line)
                        elif next_stage != self._state["stage"] or next_prog != self._state["progress"]:
                            self._emit_locked(stage=next_stage, progress=next_prog)
                if time.monotonic() - started > PIPELINE_TIMEOUT_SECONDS:
                    proc.kill()
                    raise subprocess.TimeoutExpired(cmd, PIPELINE_TIMEOUT_SECONDS)

            rc = proc.wait(timeout=30)
            stdout_text = "\n".join(captured_lines)
            added = total = 0
            ok = rc == 0
            if ok and upsert_fn is not None and tmp_output is not None and tmp_output.exists():
                scraped_payload = json.loads(tmp_output.read_text(encoding="utf-8"))
                added, total = upsert_fn(scraped_payload.get("leads", []))
            else:
                m_add = re.search(r"New leads added: (\d+)", stdout_text)
                if m_add:
                    added = int(m_add.group(1))
                m_tot = re.search(r"Total leads in database: (\d+)", stdout_text)
                if m_tot:
                    total = int(m_tot.group(1))
            result = {
                "ok": ok,
                "added": added,
                "total": total,
                "stdout": "\n".join(self._state["logs"][-40:]),
                "stderr": "" if ok else _summarize_failure(captured_lines),
            }
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="done" if ok else "error",
                    progress=100,
                    finished_at=_now_iso(),
                    result=result,
                )
        except subprocess.TimeoutExpired:
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="error",
                    progress=100,
                    finished_at=_now_iso(),
                    log="Pipeline timed out after 30 minutes.",
                    result={
                        "ok": False,
                        "added": 0,
                        "total": 0,
                        "stdout": "\n".join(captured_lines)[-4000:],
                        "stderr": "Pipeline timed out after 30 minutes.",
                    },
                )
        except Exception as exc:  # noqa: BLE001
            err_msg = f"Pipeline failed to start: {exc.__class__.__name__}"
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="error",
                    progress=100,
                    finished_at=_now_iso(),
                    log=err_msg,
                    result={
                        "ok": False,
                        "added": 0,
                        "total": 0,
                        "stdout": "",
                        "stderr": err_msg,
                    },
                )
        finally:
            if tmp_output is not None:
                tmp_output.unlink(missing_ok=True)

    def start_demo_simulation(
        self,
        upsert_fn: Callable[[List[Dict[str, Any]]], tuple[int, int]],
        generated_pages_dir: Path,
        city: str = "Málaga",
        sector: str = "dentistas",
    ) -> bool:
        """Run a fast simulated multi-stage pipeline emitting real SSE progress."""
        with self._cond:
            if self._state["running"]:
                return False
            self._state["logs"] = []
            self._state["result"] = None
            self._state["startedAt"] = _now_iso()
            self._state["finishedAt"] = None
            self._emit_locked(
                running=True,
                stage="scraping",
                progress=15,
                log=f"[demo] Searching Google Maps for '{sector}' in '{city}'...",
            )

        threading.Thread(
            target=self._run_demo_worker,
            args=(upsert_fn, generated_pages_dir, city, sector),
            daemon=True,
        ).start()
        return True

    def _run_demo_worker(
        self,
        upsert_fn: Callable[[List[Dict[str, Any]]], tuple[int, int]],
        generated_pages_dir: Path,
        city: str,
        sector: str,
    ) -> None:
        delay = max(0.01, self.demo_step_delay)
        try:
            gen_dir = self.root_dir / "generator"
            if str(gen_dir) not in sys.path:
                sys.path.insert(0, str(gen_dir))
            from sales_assistant_generator.generator import generate_personalized_package

            time.sleep(delay)
            with self._cond:
                self._emit_locked(
                    stage="scraping",
                    progress=35,
                    log=f"[demo] Found 2 candidate businesses matching '{sector}' in {city}.",
                )
            time.sleep(delay)
            with self._cond:
                self._emit_locked(
                    stage="auditing",
                    progress=60,
                    log="[demo] Running mobile, HTTPS, SEO & conversion checks...",
                )
            time.sleep(delay)
            with self._cond:
                self._emit_locked(
                    stage="generating",
                    progress=85,
                    log="[demo] Generating localized outreach emails and landing concepts...",
                )

            demo_inputs = [
                {
                    "placeId": f"demo-{re.sub(r'[^a-z0-9]+', '-', city.lower()).strip('-')}-1",
                    "companyName": f"Clínica Horizonte {city}",
                    "industry": sector if sector else "dentist",
                    "location": city,
                    "website": None,
                    "email": "contacto@clinicahorizonte.example",
                    "painPoints": [
                        "Sin web propia para captar pacientes desde Google",
                        "Sin formulario de cita online visible",
                    ],
                    "websiteScore": 28,
                    "companySize": "1-5 employees",
                    "priority": "high",
                    "segment": "A",
                    "scoreBreakdown": {
                        "https": 20,
                        "performance": 30,
                        "conversion": 20,
                        "mobile": 40,
                        "seo": 30,
                    },
                },
                {
                    "placeId": f"demo-{re.sub(r'[^a-z0-9]+', '-', city.lower()).strip('-')}-2",
                    "companyName": f"Estudio Central {city}",
                    "industry": sector if sector else "dentist",
                    "location": city,
                    "website": "https://estudiocentral.example",
                    "email": "info@estudiocentral.example",
                    "painPoints": [
                        "Tiempo de carga lento en móvil",
                        "Falta prueba social y reseñas destacadas",
                    ],
                    "websiteScore": 56,
                    "companySize": "6-20 employees",
                    "priority": "medium",
                    "segment": "B",
                    "scoreBreakdown": {
                        "https": 100,
                        "performance": 45,
                        "conversion": 55,
                        "mobile": 60,
                        "seo": 50,
                    },
                },
            ]

            generated_pages_dir.mkdir(parents=True, exist_ok=True)
            now = _now_iso()
            packages: List[Dict[str, Any]] = []
            for raw in demo_inputs:
                pkg = generate_personalized_package(raw)
                pkg["lead"].update(
                    {
                        "placeId": raw["placeId"],
                        "priority": raw["priority"],
                        "segment": raw["segment"],
                        "scoreBreakdown": raw["scoreBreakdown"],
                        "status": "new",
                        "notes": "",
                        "tags": ["demo"],
                        "emailSentAt": None,
                        "followUpDueAt": None,
                        "followUpCount": 0,
                        "createdAt": now,
                    }
                )
                slug = f"{pkg['websiteDraft']['page_slug']}-{raw['placeId'][-6:]}"
                html_file = generated_pages_dir / f"{slug}.html"
                html_file.write_text(pkg["generatedWebsiteHtml"], encoding="utf-8")
                pkg["savedHtmlPath"] = f"generated_landing_pages/{html_file.name}"
                packages.append(pkg)

            added, total = upsert_fn(packages)
            time.sleep(delay)
            summary = f"[demo] Completed. New leads added: {added}. Total leads in database: {total}."
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="done",
                    progress=100,
                    finished_at=_now_iso(),
                    log=summary,
                    result={
                        "ok": True,
                        "added": added,
                        "total": total,
                        "stdout": "\n".join(self._state["logs"]),
                        "stderr": "",
                    },
                )
        except Exception as exc:  # noqa: BLE001
            err_msg = f"[demo] Failed: {exc.__class__.__name__}: {exc}"
            with self._cond:
                self._emit_locked(
                    running=False,
                    stage="error",
                    progress=100,
                    finished_at=_now_iso(),
                    log=err_msg,
                    result={"ok": False, "added": 0, "total": 0, "stdout": "", "stderr": err_msg},
                )
