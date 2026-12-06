"""Optional portal collections with explicit coverage and no raw payload storage."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from homeassistant.util import dt as dt_util

from .api import InfiniteCampusAuthError, InfiniteCampusError, InfiniteCampusHTTPError

INBOX_FIELDS = (
    "messageID",
    "date",
    "name",
    "sender",
    "messageType",
    "courseName",
    "studentName",
    "newMessage",
    "actionRequired",
    "dueDate",
    "url",
)
NOTICE_FIELDS = (
    "noticeID",
    "userNoticeID",
    "title",
    "name",
    "subject",
    "body",
    "message",
    "text",
    "description",
    "startDate",
    "endDate",
    "date",
    "schoolName",
)
DOCUMENT_FIELDS = ("name", "type", "url", "moduleLabel", "endYear")


def _public_link(value: str) -> str | None:
    """Drop credential-bearing URLs and authentication query parameters."""
    parsed = urlsplit(value)
    if parsed.username or parsed.password or parsed.scheme not in ("", "http", "https"):
        return None
    forbidden = ("token", "auth", "session", "password", "credential", "secret", "xsrf")
    query = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if not any(part in key.lower() for part in forbidden)
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _rows(payload: Any) -> list[dict[str, Any]]:
    """Accept a collection or a single record, never an error envelope as data."""
    if payload is None:
        return []
    if isinstance(payload, dict) and not payload:
        return []
    rows = payload if isinstance(payload, list) else [payload]
    if not all(
        isinstance(row, dict) and not ({"error", "errors"} & row.keys()) for row in rows
    ):
        raise ValueError("Unexpected collection shape")
    return rows


def pick_rows(payload: Any, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    """Only publish documented scalar fields; never copy arbitrary server data."""
    result = []
    for row in _rows(payload):
        selected = {
            key: row[key]
            for key in fields
            if key in row
            and (row[key] is None or isinstance(row[key], (str, int, float, bool)))
        }
        if not selected:
            raise ValueError("Unrecognized record shape")
        if isinstance(selected.get("url"), str):
            selected["url"] = _public_link(selected["url"])
        result.append(selected)
    return result


async def collect(
    fetch: Callable[[], Awaitable[Any]],
    normalize: Callable[[Any], Any],
    *,
    scope: str = "student",
    disabled: bool = False,
) -> dict[str, Any]:
    """Keep optional failures distinct from an empty, successful collection."""
    checked_at = dt_util.utcnow().isoformat()
    result: dict[str, Any] = {"scope": scope, "checked_at": checked_at, "items": []}
    if disabled:
        return {**result, "status": "disabled"}
    try:
        result["items"] = normalize(await fetch())
    except InfiniteCampusAuthError:
        # Real credential rejection must still trigger HA's existing reauth flow.
        raise
    except InfiniteCampusHTTPError as err:
        return {
            **result,
            "status": "unsupported" if err.status in (404, 405, 501) else "error",
            "http_status": err.status,
        }
    except (InfiniteCampusError, ValueError, TypeError, KeyError, TimeoutError):
        # Do not put response bodies, credentials or URLs in entity attributes/logs.
        return {**result, "status": "error"}
    return {**result, "status": "ok", "observed_at": checked_at}


async def collect_account(client: Any) -> dict[str, Any]:
    """Account collections are fetched once per refresh, not once per student."""
    inbox = await collect(
        client.async_get_inbox, lambda p: pick_rows(p, INBOX_FIELDS), scope="account"
    )
    announcements = await collect(
        client.async_get_announcements,
        lambda p: pick_rows(p, NOTICE_FIELDS),
        scope="account",
    )
    return {"inbox": inbox, "announcements": announcements}


async def collect_student(
    client: Any, student: dict[str, Any], normalize: Callable
) -> dict[str, Any]:
    """Fetch optional student endpoints without interpreting disabled modules as empty."""
    person_id = int(student["personID"])
    enrollments = student.get("enrollments") or []
    structure_id = enrollments[0].get("structureID") if enrollments else None
    features: dict[str, Any] = {"status": "unavailable", "items": {}}
    if structure_id is not None:
        features = await collect(
            lambda: client.async_get_display_options(person_id, int(structure_id)),
            _feature_flags,
        )
    flags = features["items"] if features["status"] == "ok" else {}
    documents = await collect(
        lambda: client.async_get_documents(person_id),
        lambda p: pick_rows(p, DOCUMENT_FIELDS),
        disabled=flags.get("documents") is False,
    )
    since = (dt_util.now().date() - timedelta(days=14)).isoformat()
    recent = await collect(
        lambda: client.async_get_recent_assignments(person_id, since),
        lambda p: normalize(_assignment_rows(p)),
        disabled=flags.get("assignments") is False,
    )
    recent["since"] = since
    return {
        "features": features,
        "documents": documents,
        "recent_grade_updates": recent,
    }


def _feature_flags(payload: Any) -> dict[str, bool]:
    if not isinstance(payload, dict) or {"error", "errors"} & payload.keys():
        raise ValueError("Unexpected feature flags")
    return {key: value for key, value in payload.items() if isinstance(value, bool)}


def _assignment_rows(payload: Any) -> list[dict[str, Any]]:
    rows = _rows(payload)
    if any("assignmentName" not in row for row in rows):
        raise ValueError("Unrecognized assignment shape")
    return rows
