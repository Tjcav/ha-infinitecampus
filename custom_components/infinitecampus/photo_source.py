"""Photo source: show another image entity's picture as a student's photo.

This file is identical in several integrations by the same author. The
attribute name ``photo_source`` is shared, so chains across integrations are
followed and loops are caught.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

ATTR_PHOTO_SOURCE = "photo_source"
CONF_PHOTO_SOURCE = "photo_source"
CONF_PHOTO_SOURCES = "photo_sources"
IMAGE_DOMAIN = "image"
MAX_HOPS = 5
FETCH_TIMEOUT = 10

_warned: set[str] = set()


def resolve_photo_source(
    start: str,
    own_entity_id: str | None,
    get_attributes: Callable[[str], Mapping[str, Any] | None],
) -> str | None:
    """Follow ``photo_source`` attributes and return the entity with the bytes.

    Return None when the chain comes back to ``own_entity_id`` or to an entity
    already visited, or when it is longer than MAX_HOPS.
    """
    visited: set[str] = {own_entity_id} if own_entity_id else set()
    current = start
    for _ in range(MAX_HOPS):
        if current in visited:
            return None
        visited.add(current)
        attributes = get_attributes(current)
        following = attributes.get(ATTR_PHOTO_SOURCE) if attributes else None
        if not following:
            return current
        current = following
    return None


async def async_fetch_source_image(
    hass: HomeAssistant, source: str, own_entity_id: str | None
) -> tuple[bytes, str] | None:
    """Return (bytes, content type) of the picked image entity, or None."""

    def _attributes(entity_id: str) -> Mapping[str, Any] | None:
        state = hass.states.get(entity_id)
        return state.attributes if state else None

    target = resolve_photo_source(source, own_entity_id, _attributes)
    if target is None:
        if source not in _warned:
            _warned.add(source)
            _LOGGER.warning(
                "Photo source %s of %s loops back or is too deep; not used",
                source,
                own_entity_id,
            )
        return None
    component = hass.data.get(IMAGE_DOMAIN)
    entity = component.get_entity(target) if component else None
    if entity is None:
        return None
    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            content = await entity.async_image()
    except (TimeoutError, HomeAssistantError) as err:
        _LOGGER.debug("Photo source %s failed: %s", target, err)
        return None
    if not content:
        return None
    return content, entity.content_type or "image/jpeg"


def source_last_updated(state_value: str | None) -> str | None:
    """Return the source's state if it is a timestamp, else None."""
    if not state_value or state_value in ("unknown", "unavailable"):
        return None
    return state_value


def photo_fields(
    hass: HomeAssistant,
    domain: str,
    students: Iterable[tuple[str, str, str, str]],
) -> list[tuple[str, str, str | None]]:
    """Return (student id, label, own photo entity id) for the options form.

    ``students`` holds (student id, device identifier, fallback name, unique id
    of the student's own photo entity). Students whose device is disabled are
    left out. The label is the device name as shown in Home Assistant.
    """
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    fields: list[tuple[str, str, str | None]] = []
    for student_id, identifier, name, photo_unique_id in students:
        device = devices.async_get_device(identifiers={(domain, identifier)})
        if device is not None and device.disabled:
            continue
        label = (device.name_by_user or device.name) if device else None
        own = entities.async_get_entity_id(IMAGE_DOMAIN, domain, photo_unique_id)
        fields.append((student_id, label or name, own))
    fields.sort(key=lambda field: field[1].casefold())
    seen: dict[str, int] = {}
    result: list[tuple[str, str, str | None]] = []
    for student_id, label, own in fields:
        seen[label] = seen.get(label, 0) + 1
        unique = f"{label} ({seen[label]})" if seen[label] > 1 else label
        result.append((student_id, unique, own))
    return result


def photo_schema(
    fields: list[tuple[str, str, str | None]], sources: Mapping[str, str]
) -> vol.Schema:
    """Return the options form: one image picker per student, labelled by name."""
    return vol.Schema(
        {
            vol.Optional(
                label, description={"suggested_value": sources.get(student_id)}
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=IMAGE_DOMAIN, exclude_entities=[own] if own else []
                )
            )
            for student_id, label, own in fields
        }
    )


def photo_sources_from_input(
    fields: list[tuple[str, str, str | None]],
    sources: Mapping[str, str],
    user_input: Mapping[str, Any],
) -> dict[str, str]:
    """Merge the submitted form into the stored sources.

    Students not on the form (disabled devices) keep their stored source.
    """
    result = dict(sources)
    for student_id, label, _own in fields:
        if value := user_input.get(label):
            result[student_id] = value
        else:
            result.pop(student_id, None)
    return result
