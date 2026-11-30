"""Config flow for Infinite Campus."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import re
from urllib.parse import parse_qs, urlparse

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers import entity_registry as er, selector

from .api import InfiniteCampusAuthError, InfiniteCampusClient, InfiniteCampusError
from .const import (
    CONF_APP_NAME,
    CONF_BASE_URL,
    CONF_PORTAL_LOGIN_PAGE,
    DEFAULT_PORTAL_LOGIN_PAGE,
    DOMAIN,
)
from .photo_source import CONF_PHOTO_SOURCE, CONF_PHOTO_SOURCES


def _extract_app_name_from_path(path: str) -> str | None:
    patterns = [
        r"/campus/portal/parents/([a-zA-Z0-9_-]+)\.jsp",
        r"/campus/portal/parent/([a-zA-Z0-9_-]+)\.jsp",
        r"/portal/parents/([a-zA-Z0-9_-]+)\.jsp",
        r"/portal/parent/([a-zA-Z0-9_-]+)\.jsp",
    ]
    for pattern in patterns:
        match = re.search(pattern, path)
        if match:
            return match.group(1)
    return None


def _parse_portal_input(value: str) -> tuple[str, str | None]:
    value = value.strip()
    if not value.startswith("http://") and not value.startswith("https://"):
        if "." in value:
            value = f"https://{value}"
        else:
            value = f"https://{value}.infinitecampus.org"

    parsed = urlparse(value)
    base_url = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    app_name = parse_qs(parsed.query).get("appName", [None])[0]
    if not app_name:
        app_name = _extract_app_name_from_path(parsed.path)
    return base_url, app_name


async def _validate_input(
    hass: HomeAssistant,
    data: dict[str, Any],
    base_url: str,
    app_name: str,
    portal_login_page: str = DEFAULT_PORTAL_LOGIN_PAGE,
) -> None:
    """Validate credentials by loading students."""
    session = async_create_clientsession(hass, auto_cleanup=False)
    client = InfiniteCampusClient(
        session,
        base_url,
        app_name,
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        portal_login_page,
    )
    try:
        await client.async_get_students()
    finally:
        # Detach, not close: the connector is shared with all of Home Assistant.
        session.detach()


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Infinite Campus."""

    VERSION = 1
    _data: dict[str, Any] | None = None
    _base_url: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> InfiniteCampusOptionsFlow:
        """Return the options flow (photo sources)."""
        return InfiniteCampusOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            base_url, app_name = _parse_portal_input(user_input[CONF_BASE_URL])
            await self.async_set_unique_id(
                f"{base_url}:{user_input[CONF_USERNAME]}"
            )
            self._abort_if_unique_id_configured()

            try:
                if not app_name:
                    self._data = user_input
                    self._base_url = base_url
                    return await self.async_step_app_name()
                await _validate_input(self.hass, user_input, base_url, app_name)
            except InfiniteCampusAuthError:
                errors["base"] = "invalid_auth"
            except InfiniteCampusError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=user_input[CONF_USERNAME],
                    data={
                        CONF_BASE_URL: base_url,
                        CONF_APP_NAME: app_name,
                        CONF_USERNAME: user_input[CONF_USERNAME],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_PORTAL_LOGIN_PAGE: DEFAULT_PORTAL_LOGIN_PAGE,
                    },
                )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_BASE_URL): str,
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.PASSWORD
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_app_name(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if self._data is None or self._base_url is None:
            return await self.async_step_user()

        if user_input is not None:
            await self.async_set_unique_id(
                f"{self._base_url}:{self._data[CONF_USERNAME]}"
            )
            self._abort_if_unique_id_configured()

            try:
                await _validate_input(
                    self.hass,
                    self._data,
                    self._base_url,
                    user_input[CONF_APP_NAME].strip(),
                )
            except InfiniteCampusAuthError:
                errors["base"] = "invalid_auth"
            except InfiniteCampusError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=self._data[CONF_USERNAME],
                    data={
                        CONF_BASE_URL: self._base_url,
                        CONF_APP_NAME: user_input[CONF_APP_NAME].strip(),
                        CONF_USERNAME: self._data[CONF_USERNAME],
                        CONF_PASSWORD: self._data[CONF_PASSWORD],
                        CONF_PORTAL_LOGIN_PAGE: DEFAULT_PORTAL_LOGIN_PAGE,
                    },
                )

        return self.async_show_form(
            step_id="app_name",
            data_schema=vol.Schema({vol.Required(CONF_APP_NAME): str}),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Handle re-authentication after the portal rejected the login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for the new password."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()

        if user_input is not None:
            new_password = user_input[CONF_PASSWORD]
            try:
                await _validate_input(
                    self.hass,
                    {
                        CONF_USERNAME: entry.data[CONF_USERNAME],
                        CONF_PASSWORD: new_password,
                    },
                    entry.data[CONF_BASE_URL],
                    entry.data[CONF_APP_NAME],
                    entry.data[CONF_PORTAL_LOGIN_PAGE],
                )
            except InfiniteCampusAuthError:
                errors["base"] = "invalid_auth"
            except InfiniteCampusError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: new_password}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD
                        )
                    ),
                }
            ),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )


def _photo_students(
    hass: HomeAssistant, entry: ConfigEntry
) -> list[tuple[str, str, str | None]]:
    """Return (student id, name, own photo entity id) sorted by name."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    registry = er.async_get(hass)
    students = [
        (
            str(student.person_id),
            student.name,
            registry.async_get_entity_id("image", DOMAIN, f"{student.person_id}_photo"),
        )
        for student in coordinator.data.values()
    ]
    return sorted(students, key=lambda item: item[1])


class InfiniteCampusOptionsFlow(config_entries.OptionsFlow):
    """Options: photo source per student."""

    def __init__(self) -> None:
        self._photo_sources: dict[str, str] | None = None
        self._photo_index = 0

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start with the photo sources."""
        return await self.async_step_photos(user_input)

    async def async_step_photos(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Pick the photo source of one student per form."""
        if self.config_entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        students = _photo_students(self.hass, self.config_entry)
        if not students:
            return self.async_abort(reason="no_students")
        if self._photo_sources is None:
            self._photo_sources = dict(
                self.config_entry.options.get(CONF_PHOTO_SOURCES, {})
            )
        if user_input is not None:
            student_id = students[self._photo_index][0]
            if source := user_input.get(CONF_PHOTO_SOURCE):
                self._photo_sources[student_id] = source
            else:
                self._photo_sources.pop(student_id, None)
            self._photo_index += 1
        if self._photo_index >= len(students):
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_PHOTO_SOURCES: self._photo_sources,
                }
            )
        student_id, name, own_entity_id = students[self._photo_index]
        return self.async_show_form(
            step_id="photos",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_PHOTO_SOURCE,
                        description={
                            "suggested_value": self._photo_sources.get(student_id)
                        },
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="image",
                            exclude_entities=[own_entity_id] if own_entity_id else [],
                        )
                    ),
                }
            ),
            description_placeholders={"student": name},
            last_step=self._photo_index == len(students) - 1,
        )
