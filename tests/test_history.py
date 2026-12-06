"""School changes remain queryable after restart and survive optional failures."""

from copy import deepcopy
from datetime import UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.infinitecampus import history as module
from custom_components.infinitecampus.history import SchoolHistory


@pytest.fixture
def history():
    with patch.object(module, "Store") as store:
        store.return_value = AsyncMock()
        store.return_value.async_load.return_value = None
        yield SchoolHistory(None, "test-entry")


def assignment(**fields):
    return {
        "assignment_id": 11,
        "section_id": 21,
        "assignment": "Practice A",
        "missing": True,
        "score": "0",
        "comments": "Please complete both pages",
        **fields,
    }


def put(history, rows, timestamp="2026-02-01T12:00:00Z"):
    history.record_collections(
        {"student/101/assignments": ("assignments", rows)}, timestamp
    )


def test_unchanged_polls_create_no_events(history):
    put(history, [assignment()])
    put(history, [assignment()], "2026-02-01T12:15:00Z")
    assert history.query()["total_events"] == 1
    assert history.query()["events"][0]["kind"] == "baseline"


def test_score_comment_and_missing_flag_changes(history):
    put(history, [assignment()])
    put(
        history,
        [assignment(score="10", missing=False, comments="Received")],
        "2026-02-01T13:00:00Z",
    )
    event = history.query()["events"][0]
    assert event["kind"] == "changed"
    assert event["changes"]["comments"] == {
        "before": "Please complete both pages",
        "after": "Received",
    }
    assert event["changes"]["missing"] == {"before": True, "after": False}


def test_missing_record_is_not_called_completed(history):
    put(history, [assignment()])
    put(history, [], "2026-02-01T13:00:00Z")
    assert history.query()["events"][0]["kind"] == "no_longer_returned"


async def test_restart_does_not_generate_another_baseline(history):
    put(history, [assignment()])
    history._store.async_load.return_value = deepcopy(history.data)
    await history.async_load()
    put(history, [assignment()], "2026-02-01T14:00:00Z")
    assert history.query()["total_events"] == 1


def test_json_roundtrip_does_not_change_grade_keys(history):
    import json

    collections = {
        "student/101/grades": (
            "grades",
            [{"section_id": 21, "term_grades": {1: {"score": 90}}}],
        )
    }
    history.record_collections(collections, "2026-02-01T12:00:00Z")
    history.data = json.loads(json.dumps(history.data))
    history.record_collections(collections, "2026-02-01T13:00:00Z")
    assert history.query()["total_events"] == 1


async def test_failed_collection_preserves_last_good_documents(history):
    history.record_collections(
        {"student/101/documents": ("documents", [{"name": "Report", "type": "term"}])},
        "2026-02-01T12:00:00Z",
    )
    with patch.object(module.dt_util, "utcnow") as now:
        from datetime import datetime

        now.return_value = datetime(2026, 2, 1, 13, tzinfo=UTC)
        await history.async_record(
            {
                101: SimpleNamespace(
                    all_assignments_list=[],
                    course_grades={},
                    portal_data={"documents": {"status": "error", "items": []}},
                )
            }
        )
    assert history.data["collections"]["student/101/documents"]["records"]
    assert not any(e["kind"] == "no_longer_returned" for e in history.query()["events"])
    history._store.async_save.assert_awaited_once()


def test_filters_pagination_and_account_scope(history):
    put(history, [assignment()])
    history.record_collections(
        {"account/inbox": ("inbox", [{"messageID": 31, "name": "School notice"}])},
        "2026-02-01T13:00:00Z",
    )
    assert history.query(limit=1)["has_more"]
    assert history.query(student_id=101)["total_events"] == 1
    assert history.query(since="2026-02-01T12:30:00Z")["total_events"] == 1
    assert history.query(student_id=202)["events"] == []
    with pytest.raises(ValueError):
        history.query(since="2026-02-01")


def test_retention_and_event_cap_are_reported(history):
    put(history, [assignment()], "2024-01-01T00:00:00Z")
    with patch.object(module, "MAX_EVENTS", 2):
        put(history, [assignment(score="1")], "2026-02-01T12:00:00Z")
        put(history, [assignment(score="2")], "2026-02-01T13:00:00Z")
        put(history, [assignment(score="3")], "2026-02-01T14:00:00Z")
        result = history.query()
    assert result["total_events"] == 2
    assert result["pruned_events"] == 2


def test_grade_identity_and_duplicate_fallbacks(history):
    history.record_collections(
        {
            "student/101/grades": (
                "grades",
                [{"section_id": 21, "score": 90}, {"section_id": 22, "score": 80}],
            )
        },
        "2026-02-01T12:00:00Z",
    )
    assert len(history.data["collections"]["student/101/grades"]["records"]) == 2
    put(
        history,
        [
            {"assignment": "Practice", "due_date": "2026-02-01", "score": 1},
            {"assignment": "Practice", "due_date": "2026-02-01", "score": 2},
        ],
    )
    assert len(history.data["collections"]["student/101/assignments"]["records"]) == 2


async def test_invalid_existing_history_is_not_overwritten(history):
    history._store.async_load.return_value = {"unexpected": []}
    with pytest.raises(ValueError):
        await history.async_load()
    history._store.async_save.assert_not_called()


async def test_real_ha_store_survives_restart_and_is_private(tmp_path):
    import json
    import stat

    from homeassistant.core import HomeAssistant

    hass = HomeAssistant(str(tmp_path))
    first = SchoolHistory(hass, "test-entry")
    await first.async_load()
    await first.async_record(
        {
            101: SimpleNamespace(
                all_assignments_list=[assignment()],
                course_grades={},
                portal_data={},
            )
        }
    )
    path = tmp_path / ".storage" / "infinitecampus_history.test-entry"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    disk = json.loads(path.read_text())
    assert disk["version"] == 1
    assert disk["data"]["events"][0]["kind"] == "baseline"
    await hass.async_stop()
    restarted_hass = HomeAssistant(str(tmp_path))
    second = SchoolHistory(restarted_hass, "test-entry")
    await second.async_load()
    assert second.query()["events"] == first.query()["events"]
    await restarted_hass.async_stop()


async def test_explicit_message_read_stores_body_changes(history):
    await history.async_record_message({"messageID": 301, "body": "First text"})
    await history.async_record_message({"messageID": 302, "body": "Other message"})
    await history.async_record_message({"messageID": 301, "body": "Updated text"})
    result = history.query()
    assert result["events"][0]["changes"]["body"] == {
        "before": "First text",
        "after": "Updated text",
    }
    assert len(history.data["collections"]["account/message_bodies"]["records"]) == 2


def test_reordering_ambiguous_records_does_not_create_changes(history):
    rows = [
        {"assignment": "Practice", "score": "1"},
        {"assignment": "Practice", "score": "2"},
    ]
    put(history, rows)
    put(history, list(reversed(rows)), "2026-02-01T13:00:00Z")
    assert history.query()["total_events"] == 2
