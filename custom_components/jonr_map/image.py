"""The map picture."""
from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SIGNAL_UPDATE


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    add([VacuumMapImage(hass, entry)])


class VacuumMapImage(ImageEntity):
    _attr_has_entity_name = True
    _attr_name = "지도"
    _attr_icon = "mdi:map"
    _attr_content_type = "image/png"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass)
        self._keeper = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_map"
        self._attr_device_info = {"identifiers": {("jonr_map", entry.entry_id)}, "name": "로봇청소기 지도"}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{SIGNAL_UPDATE}_{self._keeper.entry.entry_id}", self._updated
            )
        )

    @callback
    def _updated(self) -> None:
        if self._keeper.updated and self._keeper.updated != self._attr_image_last_updated:
            self._attr_image_last_updated = self._keeper.updated
            self._cached_image = None
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._keeper.image is not None

    async def async_image(self) -> bytes | None:
        return self._keeper.image
