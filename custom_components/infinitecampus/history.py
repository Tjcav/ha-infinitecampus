"""Private, bounded school-data history, independent of HA Recorder."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import timedelta
from typing import Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

RETENTION_DAYS = 400
MAX_EVENTS = 10000


def _record_key(section: str, item: dict[str, Any]) -> str:
    """Prefer source IDs; otherwise use documented identity fields, not scores."""
    source_id = next(
        (
            item[key]
            for key in ("assignment_id", "messageID", "noticeID", "userNoticeID")
            if item.get(key) is not None
        ),
        None,
    )
    if section == "grades":
        identity = [item.get("section_id")]
    elif source_id is not None:
        identity = [item.get("section_id"), source_id]
    elif section == "assignments" or section == "recent_grade_updates":
        identity = [
            item.get(key)
            for key in (
                "section_id",
                "course",
                "assignment",
                "assigned_date",
                "term_ids",
            )
        ]
        # Repeated names without an assigned date cannot be matched reliably.
        if not item.get("assigned_date"):
            identity.append(item.get("due_date"))
    elif section == "documents":
        identity = [item.get(key) for key in ("name", "type", "moduleLabel", "endYear")]
    else:
        identity = [
            item.get(key)
            for key in ("name", "title", "subject", "date", "startDate", "studentName")
        ]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[
        :24
    ]


def _index(section: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in json.loads(json.dumps(rows)):
        key = _record_key(section, row)
        groups.setdefault(key, []).append(row)
    indexed = {}
    for key, group in groups.items():
        for row in group:
            if len(group) == 1:
                indexed[key] = row
            else:
                # Ambiguous records need order-independent keys. Do not claim a
                # score/comment edit is the same item when source identity collides.
                suffix = hashlib.sha256(
                    json.dumps(row, sort_keys=True).encode()
                ).hexdigest()[:12]
                indexed[f"{key}:{suffix}"] = row
    return indexed


class SchoolHistory:
    """Latest successful collections plus first observations and field changes."""

    def __init__(self, hass: Any, entry_id: str) -> None:
        self._store = Store(
            hass,
            1,
            f"infinitecampus_history.{entry_id}",
            private=True,
            atomic_writes=True,
        )
        self.data: dict[str, Any] = {
            "collections": {},
            "events": [],
            "pruned_events": 0,
            "last_observed_at": None,
        }
        self.available = True

    async def async_load(self) -> None:
        saved = await self._store.async_load()
        if saved is not None:
            if (
                not isinstance(saved, dict)
                or not isinstance(saved.get("collections"), dict)
                or not isinstance(saved.get("events"), list)
            ):
                raise ValueError("Invalid school history file; refusing to overwrite")
            self.data.update(saved)

    async def async_record_message(self, message: dict[str, Any]) -> None:
        """Save explicitly opened message text; keep the other saved bodies."""
        scope = "account/message_bodies"
        previous = self.data["collections"].get(scope, {}).get("records", {})
        rows = [
            row
            for row in previous.values()
            if row.get("messageID") != message["messageID"]
        ]
        rows.append(message)
        self.record_collections({scope: ("inbox", rows)}, dt_util.utcnow().isoformat())
        await self._store.async_save(self.data)
        self.available = True

    async def async_record(self, snapshots: dict[int, Any]) -> None:
        """Only compare successful complete collections, never an errored endpoint."""
        observed_at = dt_util.utcnow().isoformat()
        collections: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        for student_id, snapshot in snapshots.items():
            prefix = f"student/{student_id}"
            features = snapshot.portal_data.get("features", {}).get("items", {})
            if features.get("assignments") is not False:
                collections[f"{prefix}/assignments"] = (
                    "assignments",
                    snapshot.all_assignments_list,
                )
            grades = [
                {
                    "section_id": grade.section_id,
                    "course": grade.course_name,
                    "current_term": grade.current_term_seq,
                    "term_grades": grade.term_grades,
                    "final_grade": grade.final_grade,
                }
                for grade in snapshot.course_grades.values()
            ]
            if features.get("grades") is not False:
                collections[f"{prefix}/grades"] = ("grades", grades)
            for section in ("documents", "inbox", "announcements"):
                source = snapshot.portal_data.get(section, {})
                if source.get("status") != "ok":
                    continue
                scope = "account" if source["scope"] == "account" else prefix
                collections[f"{scope}/{section}"] = (section, source["items"])
        self.record_collections(collections, observed_at)
        await self._store.async_save(self.data)
        self.available = True

    def record_collections(
        self, collections: dict[str, tuple[str, list[dict[str, Any]]]], observed_at: str
    ) -> None:
        """Compute deterministic deltas. Observation time is not teacher edit time."""
        for scope, (section, rows) in collections.items():
            current = _index(section, rows)
            previous_collection = self.data["collections"].get(scope)
            previous = previous_collection["records"] if previous_collection else {}
            for key in sorted(previous.keys() | current.keys()):
                before, after = previous.get(key), current.get(key)
                if before == after:
                    continue
                kind = (
                    "baseline"
                    if previous_collection is None
                    else (
                        "added"
                        if before is None
                        else "no_longer_returned"
                        if after is None
                        else "changed"
                    )
                )
                changes = {
                    field: {
                        "before": (before or {}).get(field),
                        "after": (after or {}).get(field),
                    }
                    for field in sorted((before or {}).keys() | (after or {}).keys())
                    if (before or {}).get(field) != (after or {}).get(field)
                }
                self.data["events"].append(
                    {
                        "observed_at": observed_at,
                        "scope": scope,
                        "record_id": key,
                        "kind": kind,
                        "changes": deepcopy(changes),
                    }
                )
            self.data["collections"][scope] = {
                "observed_at": observed_at,
                "records": deepcopy(current),
            }
        self.data["last_observed_at"] = observed_at
        cutoff = dt_util.parse_datetime(observed_at) - timedelta(days=RETENTION_DAYS)
        old_count = len(self.data["events"])
        self.data["events"] = [
            event
            for event in self.data["events"]
            if dt_util.parse_datetime(event["observed_at"]) >= cutoff
        ][-MAX_EVENTS:]
        self.data["pruned_events"] += old_count - len(self.data["events"])

    def query(
        self,
        *,
        student_id: int | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return newest-first changes, with explicit bounds and retention status."""
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        cutoff = dt_util.parse_datetime(since) if since else None
        if since and (cutoff is None or cutoff.tzinfo is None):
            raise ValueError("since must be an ISO timestamp with a timezone")
        prefix = f"student/{student_id}/" if student_id is not None else None
        events = [
            event
            for event in reversed(self.data["events"])
            if (prefix is None or event["scope"].startswith(prefix))
            and (
                cutoff is None or dt_util.parse_datetime(event["observed_at"]) >= cutoff
            )
        ]
        return {
            "events": deepcopy(events[:limit]),
            "has_more": len(events) > limit,
            "total_events": len(events),
            "last_observed_at": self.data["last_observed_at"],
            "retention_days": RETENTION_DAYS,
            "max_events": MAX_EVENTS,
            "pruned_events": self.data["pruned_events"],
            "storage_available": self.available,
        }
