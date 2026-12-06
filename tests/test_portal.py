"""Synthetic endpoint and availability contract tests; no live accounts."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.infinitecampus.api import (
    InfiniteCampusAuthError,
    InfiniteCampusClient,
    InfiniteCampusConnectionError,
    InfiniteCampusHTTPError,
)
from custom_components.infinitecampus.portal import (
    DOCUMENT_FIELDS,
    INBOX_FIELDS,
    collect,
    collect_account,
    collect_student,
    pick_rows,
)


@pytest.mark.parametrize("payload", [[], None, {}])
async def test_empty_is_success(payload):
    result = await collect(
        AsyncMock(return_value=payload), lambda p: pick_rows(p, INBOX_FIELDS)
    )
    assert result["status"] == "ok"
    assert result["items"] == []
    assert result["observed_at"]


@pytest.mark.parametrize(
    "payload", [{"error": "unavailable"}, {"unexpected": 1}, "bad", [1]]
)
async def test_bad_shape_is_not_empty_success(payload):
    result = await collect(
        AsyncMock(return_value=payload), lambda p: pick_rows(p, INBOX_FIELDS)
    )
    assert result["status"] == "error"
    assert "observed_at" not in result


@pytest.mark.parametrize(
    "status,expected",
    [(404, "unsupported"), (405, "unsupported"), (501, "unsupported"), (500, "error")],
)
async def test_optional_http_failure(status, expected):
    result = await collect(
        AsyncMock(side_effect=InfiniteCampusHTTPError(status)), lambda p: p
    )
    assert result["status"] == expected
    assert result["http_status"] == status


async def test_network_failure_does_not_publish_exception_details():
    result = await collect(
        AsyncMock(side_effect=InfiniteCampusConnectionError("PRIVATE")), lambda p: p
    )
    assert result["status"] == "error"
    assert "PRIVATE" not in str(result)


async def test_real_auth_failure_propagates():
    with pytest.raises(InfiniteCampusAuthError):
        await collect(AsyncMock(side_effect=InfiniteCampusAuthError()), lambda p: p)


async def test_optional_timeout_is_a_source_error():
    result = await collect(AsyncMock(side_effect=TimeoutError()), lambda p: p)
    assert result["status"] == "error"


def test_single_record_and_field_allowlist():
    assert pick_rows(
        {"name": "Weekly notice", "unexpected": "PRIVATE"}, INBOX_FIELDS
    ) == [{"name": "Weekly notice"}]
    assert pick_rows({"name": "Report", "type": "reportCard"}, DOCUMENT_FIELDS) == [
        {"name": "Report", "type": "reportCard"}
    ]


def test_link_metadata_never_retains_authentication_parameters():
    result = pick_rows(
        {
            "name": "Report",
            "url": "/campus/report?id=12&sessionToken=PRIVATE&XSRF=PRIVATE",
        },
        DOCUMENT_FIELDS,
    )
    assert result[0]["url"] == "/campus/report?id=12"
    result = pick_rows(
        {"name": "Report", "url": "https://u:p@example.com/report"}, DOCUMENT_FIELDS
    )
    assert result[0]["url"] is None


async def test_account_sources_fail_independently():
    client = AsyncMock()
    client.async_get_inbox.side_effect = InfiniteCampusHTTPError(404)
    client.async_get_announcements.return_value = [
        {"title": "Welcome", "body": "Read chapter two"}
    ]
    result = await collect_account(client)
    assert result["inbox"]["status"] == "unsupported"
    assert result["announcements"]["status"] == "ok"
    assert result["announcements"]["scope"] == "account"


async def test_disabled_documents_and_local_recent_cutoff():
    client = AsyncMock()
    client.async_get_display_options.return_value = {"documents": False, "grades": True}
    client.async_get_recent_assignments.return_value = []
    student = {"personID": 101, "enrollments": [{"structureID": 201}]}
    # Parent-local evening may already be the next UTC day.
    local_now = datetime.fromisoformat("2026-03-08T23:30:00-04:00")
    with patch(
        "custom_components.infinitecampus.portal.dt_util.now", return_value=local_now
    ):
        result = await collect_student(client, student, lambda p: p)
    client.async_get_documents.assert_not_called()
    client.async_get_recent_assignments.assert_awaited_once_with(101, "2026-02-22")
    assert result["documents"]["status"] == "disabled"


async def test_document_flag_unknown_still_attempts_collection():
    client = AsyncMock()
    client.async_get_display_options.side_effect = InfiniteCampusHTTPError(404)
    client.async_get_documents.return_value = [
        {"name": "Term report", "url": "/campus/report.pdf"}
    ]
    client.async_get_recent_assignments.return_value = []
    result = await collect_student(
        client, {"personID": 101, "enrollments": [{"structureID": 201}]}, lambda p: p
    )
    assert result["features"]["status"] == "unsupported"
    assert result["documents"]["status"] == "ok"


async def test_api_endpoint_parameters():
    client = InfiniteCampusClient(
        AsyncMock(), "https://example.com", "example", "u", "p", "parents"
    )
    client._request_json = AsyncMock(return_value=[])
    await client.async_get_recent_assignments(101, "2026-01-01")
    client._request_json.assert_awaited_with(
        "GET",
        "/campus/api/portal/assignment/recentlyScored",
        params={"personID": "101", "modifiedDate": "2026-01-01T00:00:00"},
        optional_endpoint=True,
    )
    await client.async_get_documents(101)
    client._request_json.assert_awaited_with(
        "GET",
        "/campus/resources/portal/report/all",
        params={"personID": "101"},
        optional_endpoint=True,
    )
    await client.async_get_inbox()
    client._request_json.assert_awaited_with(
        "GET", "/campus/api/portal/process-message", optional_endpoint=True
    )
    await client.async_get_announcements()
    client._request_json.assert_awaited_with(
        "GET", "/campus/resources/portal/userNotice", optional_endpoint=True
    )


async def test_optional_http_error_retains_status_without_body():
    response = AsyncMock()
    response.status = 404
    context = AsyncMock()
    context.__aenter__.return_value = response
    session = AsyncMock()
    # session.request returns a context manager, not a coroutine.
    from unittest.mock import Mock

    session.request = Mock(return_value=context)
    client = InfiniteCampusClient(
        session, "https://example.com", "example", "u", "p", "parents"
    )
    with pytest.raises(InfiniteCampusHTTPError) as exc:
        await client._request_json_once("GET", "/campus/optional", None)
    assert exc.value.status == 404
    response.text.assert_not_called()


async def test_optional_403_does_not_attempt_reauthentication():
    from unittest.mock import Mock

    response = AsyncMock()
    response.status = 403
    context = AsyncMock()
    context.__aenter__.return_value = response
    session = Mock()
    session.request.return_value = context
    api = InfiniteCampusClient(
        session, "https://example.com", "example", "u", "p", "parents"
    )
    api.async_ensure_login = AsyncMock()
    with pytest.raises(InfiniteCampusHTTPError) as exc:
        await api._request_json("GET", "/campus/optional", optional_endpoint=True)
    assert exc.value.status == 403
    assert session.request.call_count == 1
