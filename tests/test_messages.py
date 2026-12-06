"""Explicit message reads cannot send the portal session to arbitrary URLs."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.infinitecampus.api import (
    InfiniteCampusClient,
    InfiniteCampusError,
)
from custom_components.infinitecampus.message import message_text
from custom_components.infinitecampus.services import async_setup_services

MESSAGE_PATH = "portal/messageView.xsl?x=messenger.MessengerEngine-getMessageRecipientView&messageID=301"


def client(session=None):
    return InfiniteCampusClient(
        session or AsyncMock(), "https://example.com", "example", "u", "p", "parents"
    )


@pytest.mark.parametrize(
    "path",
    [
        MESSAGE_PATH,
        "/campus/" + MESSAGE_PATH,
        "https://example.com/campus/" + MESSAGE_PATH,
    ],
)
def test_valid_same_origin_message_url(path):
    assert client()._message_url(path) == "https://example.com/campus/" + MESSAGE_PATH


@pytest.mark.parametrize(
    "path",
    [
        "https://other.example/campus/" + MESSAGE_PATH,
        "//other.example/campus/" + MESSAGE_PATH,
        "http://example.com/campus/" + MESSAGE_PATH,
        "https://u:p@example.com/campus/" + MESSAGE_PATH,
        "/campus/verify.jsp",
        "portal/messageView.xsl?x=other.Action",
        MESSAGE_PATH + "#fragment",
    ],
)
def test_other_origins_actions_and_credentials_are_rejected(path):
    with pytest.raises(InfiniteCampusError):
        client()._message_url(path)


def test_html_is_plain_text_and_scripts_are_removed():
    html = "<html><head><title>Notice</title><style>.x{}</style></head><body><p>Finish &amp; return</p><script>run()</script><p>both pages</p></body></html>"
    assert message_text(html) == "Finish & return\nboth pages"


async def test_message_request_does_not_follow_redirects():
    response = AsyncMock()
    response.status = 200
    response.headers = {"Content-Type": "text/html"}
    response.charset = "utf-8"

    async def chunks(size):
        yield b"<p>Please return the form</p>"

    response.content.iter_chunked = chunks
    context = AsyncMock()
    context.__aenter__.return_value = response
    session = Mock()
    session.get.return_value = context
    api = client(session)
    api.async_ensure_login = AsyncMock()
    assert await api.async_get_message(MESSAGE_PATH) == "<p>Please return the form</p>"
    session.get.assert_called_once_with(
        "https://example.com/campus/" + MESSAGE_PATH, allow_redirects=False
    )


async def test_message_action_only_accepts_ids_from_saved_inbox(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    api = AsyncMock()
    api.async_get_message.return_value = "<p>Read both chapters</p>"
    history = SimpleNamespace(async_record_message=AsyncMock(), available=True)
    source = {
        "status": "ok",
        "items": [{"messageID": 301, "name": "Reading", "url": MESSAGE_PATH}],
    }
    coordinator = SimpleNamespace(
        data={101: SimpleNamespace(portal_data={"inbox": source})},
        history=history,
        client=api,
    )
    hass.data["infinitecampus"] = {"test-entry": coordinator}
    async_setup_services(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "infinitecampus",
            "get_message",
            {"message_id": "999"},
            blocking=True,
            return_response=True,
        )
    api.async_get_message.assert_not_called()
    result = await hass.services.async_call(
        "infinitecampus",
        "get_message",
        {"message_id": "301"},
        blocking=True,
        return_response=True,
    )
    assert result["body"] == "Read both chapters"
    assert result["untrusted_content"]
    history.async_record_message.assert_awaited_once()
    await hass.async_stop()
