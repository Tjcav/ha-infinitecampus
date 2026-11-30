"""Photo source: show another image entity's picture as a student's photo.

This file is identical in several integrations by the same author. The
attribute name ``photo_source`` is shared, so chains across integrations are
followed and loops are caught.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import HomeAssistantError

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
