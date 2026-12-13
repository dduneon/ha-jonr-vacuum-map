"""Where the robot is: the room it is in, or the dock."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SIGNAL_UPDATE


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    add([RobotPlace(entry)])


class RobotPlace(SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "위치"
    _attr_icon = "mdi:map-marker"
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        self._keeper = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_place"
        self._attr_device_info = {"identifiers": {("jonr_map", entry.entry_id)}, "name": "로봇청소기 지도"}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{SIGNAL_UPDATE}_{self._keeper.entry.entry_id}", self.async_write_ha_state
            )
        )

    @property
    def native_value(self) -> str | None:
        vmap = self._keeper.vmap
        if vmap is None:
            return None
        if vmap.robot is None:
            return "충전대"
        return vmap.robot_room or "이동 중"

    @property
    def extra_state_attributes(self) -> dict:
        k = self._keeper
        attrs = {"지도 갱신": k.updated.isoformat() if k.updated else None, "문제": k.problem}
        if k.vmap is not None:
            attrs["방"] = [name or f"방 {rid}" for rid, name in sorted(k.vmap.rooms.items())]
            attrs["지도 면적(m²)"] = k.vmap.area_m2
            if k.vmap.robot:
                attrs["좌표"] = [k.vmap.robot[0], k.vmap.robot[1]]
        return attrs
