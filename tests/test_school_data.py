"""Exercise normalization, HA sensor responses and the offline query action."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ServiceValidationError

from custom_components.infinitecampus.api import InfiniteCampusAuthError
from custom_components.infinitecampus.coordinator import (
    InfiniteCampusDataUpdateCoordinator,
    _normalize_assignments,
)
from custom_components.infinitecampus.history import SchoolHistory
from custom_components.infinitecampus.sensor import (
    SENSOR_DESCRIPTIONS,
    InfiniteCampusStudentSensor,
)
from custom_components.infinitecampus.services import async_setup_services


def raw_assignment(term=1, **fields):
    return {
        "assignmentID": 11 + term,
        "sectionID": 21,
        "assignmentName": f"Practice {term}",
        "termIDs": [term],
        "dueDate": "2026-01-15T04:59:00Z",
        "comments": "Show your steps",
        "feedback": "Include units",
        "scoreModifiedDate": "2026-01-17T15:00:00Z",
        "scorePoints": "0",
        "scorePercentage": 0,
        "totalPoints": 10,
        "missing": True,
        **fields,
    }


def test_current_term_kept_and_all_terms_available():
    payload = [raw_assignment(1), raw_assignment(2)]
    current = _normalize_assignments(payload, 2, {21: "Math"})
    all_terms = _normalize_assignments(payload, None, {21: "Math"})
    assert [a["assignment"] for a in current] == ["Practice 2"]
    assert len(all_terms) == 2
    assert all_terms[0]["comments"] == "Show your steps"
    assert all_terms[0]["feedback"] == "Include units"
    assert all_terms[0]["score_modified_at"] == "2026-01-17T15:00:00Z"
    # Preserve the source timestamp, rather than guessing a different local date.
    assert all_terms[0]["due_date"] == "2026-01-15T04:59:00Z"


def make_sensor(key, source):
    student = SimpleNamespace(
        person_id=101, name="Student Example", portal_data={key: source}
    )
    coordinator = SimpleNamespace(data={101: student})
    description = next(d for d in SENSOR_DESCRIPTIONS if d.key == key)
    return InfiniteCampusStudentSensor(coordinator, student, description)


@pytest.mark.parametrize("status", ["error", "disabled", "unsupported"])
def test_sensor_does_not_report_zero_on_failed_source(status):
    sensor = make_sensor("documents", {"status": status, "items": []})
    assert sensor.native_value is None
    assert sensor.extra_state_attributes["status"] == status


def test_empty_success_sensor_is_zero():
    assert (
        make_sensor(
            "inbox", {"status": "ok", "items": [], "scope": "account"}
        ).native_value
        == 0
    )


async def test_history_action_never_contacts_campus(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    with patch("custom_components.infinitecampus.history.Store"):
        history = SchoolHistory(hass, "test-entry")
    history.record_collections(
        {
            "student/101/assignments": (
                "assignments",
                [{"assignment_id": 11, "score": 10}],
            )
        },
        "2026-01-01T12:00:00Z",
    )
    client = AsyncMock()
    hass.data["infinitecampus"] = {
        "test-entry": SimpleNamespace(data={101: {}}, history=history, client=client)
    }
    async_setup_services(hass)
    response = await hass.services.async_call(
        "infinitecampus",
        "get_history",
        {"student_id": 101, "limit": 1},
        blocking=True,
        return_response=True,
    )
    assert response["total_events"] == 1
    assert response["events"][0]["kind"] == "baseline"
    assert client.mock_calls == []
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "infinitecampus",
            "get_history",
            {"student_id": 999},
            blocking=True,
            return_response=True,
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "infinitecampus",
            "get_history",
            {"since": "not-a-date"},
            blocking=True,
            return_response=True,
        )
    await hass.async_stop()


def coordinator_for_test(client):
    # Test the poll body with actual HA classes; scheduler/setup is outside this unit.
    coordinator = object.__new__(InfiniteCampusDataUpdateCoordinator)
    coordinator._client = client
    coordinator.history = SimpleNamespace(async_record=AsyncMock(), available=True)
    coordinator._school_calendar_cache = {}
    return coordinator


async def test_poll_two_students_fetches_account_sources_once_and_keeps_old_term():
    client = AsyncMock()
    client.async_get_students.return_value = [
        {"personID": 101, "firstName": "Student", "lastName": "One", "enrollments": []},
        {"personID": 102, "firstName": "Student", "lastName": "Two", "enrollments": []},
    ]
    client.async_get_inbox.return_value = [{"messageID": 31, "name": "School notice"}]
    client.async_get_announcements.return_value = []
    client.async_get_roster.return_value = []
    client.async_get_grades_overview.return_value = []
    client.async_get_assignments_list.return_value = [
        raw_assignment(1),
        raw_assignment(2),
    ]
    client.async_get_documents.return_value = []
    client.async_get_recent_assignments.return_value = []
    client.async_get_day_events.return_value = []
    coordinator = coordinator_for_test(client)
    snapshots = await coordinator._async_update_data()
    assert set(snapshots) == {101, 102}
    assert len(snapshots[101].all_assignments_list) == 2
    assert snapshots[101].portal_data["inbox"]["scope"] == "account"
    client.async_get_inbox.assert_awaited_once()
    client.async_get_announcements.assert_awaited_once()
    coordinator.history.async_record.assert_awaited_once_with(snapshots)


async def test_optional_auth_rejection_enters_existing_reauth_flow():
    client = AsyncMock()
    client.async_get_students.return_value = [{"personID": 101}]
    client.async_get_inbox.side_effect = InfiniteCampusAuthError("Rejected")
    coordinator = coordinator_for_test(client)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_storage_failure_keeps_current_data():
    client = AsyncMock()
    client.async_get_students.return_value = []
    coordinator = coordinator_for_test(client)
    coordinator.history.async_record.side_effect = OSError("Disk unavailable")
    assert await coordinator._async_update_data() == {}
    assert not coordinator.history.available
