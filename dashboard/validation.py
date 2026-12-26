"""Runtime input validation schemas for dashboard API routes."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Optional

ALLOWED_CRM_FIELDS = {
    "status",
    "priority",
    "notes",
    "tags",
    "emailSentAt",
    "coldEmail",
    "followUpEmail",
}
STATUS_VALUES = {"new", "contacted", "follow-up-sent", "replied", "declined", "won"}
PRIORITY_VALUES = {"low", "medium", "high"}

MAX_TAGS = 20
MAX_TAG_LEN = 30
MAX_NOTES_LEN = 2000
MAX_EMAIL_SUBJECT_LEN = 200
MAX_EMAIL_BODY_LEN = 8000
MAX_PLACE_ID_LEN = 200
MAX_PIPELINE_RESULTS = 50

_RUN_FIELD_RE = re.compile(r"^[\w\s.\-,'()áéíóúüñÁÉÍÓÚÜÑ]+$")


def validate_run_inputs(city: Any, sector: Any, max_results: Any) -> Optional[str]:
    """Validate pipeline run arguments (frontier validation, no shell)."""
    if not isinstance(city, str) or not 1 <= len(city) <= 80:
        return "city must be a string of 1-80 characters"
    if not _RUN_FIELD_RE.match(city):
        return "city contains invalid characters"
    if not isinstance(sector, str) or not 1 <= len(sector) <= 80:
        return "sector must be a string of 1-80 characters"
    if not _RUN_FIELD_RE.match(sector):
        return "sector contains invalid characters"
    if (
        not isinstance(max_results, int)
        or isinstance(max_results, bool)
        or max_results < 1
        or max_results > MAX_PIPELINE_RESULTS
    ):
        return f"max must be an integer between 1 and {MAX_PIPELINE_RESULTS}"
    return None


def _validate_email_draft(field_name: str, value: Any) -> Optional[str]:
    if not isinstance(value, dict):
        return f"{field_name} must be an object with subject and body"
    unknown = set(value.keys()) - {"subject", "body"}
    if unknown:
        return f"{field_name} has unknown keys: {', '.join(sorted(unknown))}"
    subject = value.get("subject")
    body = value.get("body")
    if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= MAX_EMAIL_SUBJECT_LEN:
        return f"{field_name}.subject must be a string of 1-{MAX_EMAIL_SUBJECT_LEN} characters"
    if not isinstance(body, str) or not 1 <= len(body.strip()) <= MAX_EMAIL_BODY_LEN:
        return f"{field_name}.body must be a string of 1-{MAX_EMAIL_BODY_LEN} characters"
    return None


def validate_lead_updates(updates: Any) -> Optional[str]:
    """Validate CRM and outreach draft updates sent to POST /api/leads/<id>."""
    if not isinstance(updates, dict):
        return "Body must be a JSON object"

    unknown = set(updates.keys()) - ALLOWED_CRM_FIELDS
    if unknown:
        return f"Unknown fields: {', '.join(sorted(unknown))}"

    if "status" in updates and updates["status"] not in STATUS_VALUES:
        return f"Invalid status. Allowed: {', '.join(sorted(STATUS_VALUES))}"

    if "priority" in updates and updates["priority"] not in PRIORITY_VALUES:
        return f"Invalid priority. Allowed: {', '.join(sorted(PRIORITY_VALUES))}"

    if "tags" in updates:
        tags = updates["tags"]
        if not isinstance(tags, list):
            return "tags must be a list"
        if len(tags) > MAX_TAGS:
            return f"tags limited to {MAX_TAGS} items"
        if not all(isinstance(tag, str) and 0 < len(tag) <= MAX_TAG_LEN for tag in tags):
            return f"each tag must be a string of at most {MAX_TAG_LEN} characters"

    if "notes" in updates:
        notes = updates["notes"]
        if notes is not None and not isinstance(notes, str):
            return "notes must be a string"
        if isinstance(notes, str) and len(notes) > MAX_NOTES_LEN:
            return f"notes limited to {MAX_NOTES_LEN} characters"

    if "emailSentAt" in updates and updates["emailSentAt"] is not None:
        sent_at = updates["emailSentAt"]
        if not isinstance(sent_at, str) or len(sent_at) > 40:
            return "emailSentAt must be a valid ISO-8601 string"
        try:
            datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
        except ValueError:
            return "emailSentAt must be a valid ISO-8601 string"

    for email_field in ("coldEmail", "followUpEmail"):
        if email_field in updates:
            err = _validate_email_draft(email_field, updates[email_field])
            if err:
                return err

    return None
