"""Image platform for Infinite Campus: the student's portal photo."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import InfiniteCampusError
from .const import DOMAIN
from .coordinator import InfiniteCampusDataUpdateCoordinator, StudentSnapshot
from .photo_source import (
    ATTR_PHOTO_SOURCE,
    CONF_PHOTO_SOURCES,
    async_fetch_source_image,
    source_last_updated,
)

_LOGGER = logging.getLogger(__name__)

# School photos change about once a year; check daily.
PHOTO_REFRESH = timedelta(hours=24)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: InfiniteCampusDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        InfiniteCampusStudentPhoto(coordinator, student)
        for student in coordinator.data.values()
    )


class InfiniteCampusStudentPhoto(
    CoordinatorEntity[InfiniteCampusDataUpdateCoordinator], ImageEntity
):
    """The student's photo from the parent portal."""

    _attr_icon = "mdi:account-box"

    def __init__(
        self,
        coordinator: InfiniteCampusDataUpdateCoordinator,
        student: StudentSnapshot,
    ) -> None:
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, coordinator.hass)
        self._person_id = student.person_id
        self._student_name = student.name
        self._attr_unique_id = f"{student.person_id}_photo"
        self._attr_name = f"{student.name} Photo"
        self._image: bytes | None = None
        self._checked: datetime | None = None
        self._fetching = False
        # Optional image entity whose picture replaces the portal photo.
        self._photo_source: str | None = coordinator.config_entry.options.get(
            CONF_PHOTO_SOURCES, {}
        ).get(str(student.person_id))

    @property
    def extra_state_attributes(self) -> dict[str, str] | None:
        return {ATTR_PHOTO_SOURCE: self._photo_source} if self._photo_source else None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, str(self._person_id))},
            name=self._student_name,
            manufacturer="Infinite Campus",
            model="Student",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._photo_source:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, [self._photo_source], self._async_source_changed
                )
            )
            self._sync_from_source(self.hass.states.get(self._photo_source))
            return
        await self._async_refresh_photo()

    def _sync_from_source(self, state: State | None) -> bool:
        """Take the source's last-changed time; True if it changed."""
        value = source_last_updated(state.state if state else None)
        new = dt_util.parse_datetime(value) if value else None
        if new == self._attr_image_last_updated:
            return False
        self._attr_image_last_updated = new
        return True

    @callback
    def _async_source_changed(self, event: Event) -> None:
        # The source's token rotation does not change its state, so this only
        # fires when its picture changes.
        if self._sync_from_source(event.data["new_state"]):
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        # _checked stays None after a failed fetch, so the next update retries.
        if not self._photo_source and not self._fetching and (
            self._checked is None
            or dt_util.utcnow() - self._checked >= PHOTO_REFRESH
        ):
            self.hass.async_create_task(self._async_refresh_photo())
        super()._handle_coordinator_update()

    async def _async_refresh_photo(self) -> None:
        """Fetch the photo; keep the old one if the portal is unreachable."""
        self._fetching = True
        try:
            photo = await self.coordinator.client.async_get_photo(self._person_id)
        except InfiniteCampusError as err:
            _LOGGER.debug("Could not fetch photo for %s: %s", self._person_id, err)
            return
        finally:
            self._fetching = False
        self._checked = dt_util.utcnow()
        image, content_type = photo if photo else (None, "image/jpeg")
        if image != self._image:
            self._image = image
            self._attr_content_type = content_type
            self._attr_image_last_updated = self._checked if image else None
            self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        if self._photo_source:
            result = await async_fetch_source_image(
                self.hass, self._photo_source, self.entity_id
            )
            if result is None:
                return None
            self._attr_content_type = result[1]
            return result[0]
        return self._image
