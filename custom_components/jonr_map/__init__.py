"""Robot vacuum map for the JONR P20 Pro, drawn from the Xiaomi cloud.

The Xiaomi Home integration already controls the robot. This integration only
asks the robot to upload its map (the get-map-data button), takes the file
name from the map-data-report event, downloads it with a Mi Home app session
and draws it. The report does not always reach Home Assistant (Xiaomi Home's
push channel drops), and the file name never changes, so the file is also
fetched a few seconds after every request. While the robot moves it refreshes every 15 seconds, otherwise
every 30 minutes and on every state change.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .cloud import AuthError, CloudError, MiCloud
from .const import DOMAIN, SIGNAL_UPDATE
from . import xtl_map

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.IMAGE, Platform.SENSOR]
MOVING = {"cleaning", "returning"}
FAST = timedelta(seconds=15)
UPLOAD_WAIT = 6  # seconds the robot needs to upload after a request
SLOW = timedelta(minutes=30)


class MapKeeper:
    """Holds the latest map and decides when to fetch a new one."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.vacuum = entry.data["vacuum"]
        self.button = entry.data["button"]
        self.event = entry.data["event"]
        self.cloud = MiCloud(entry.data["session"], entry.data.get("server", "sg"))
        self.image: bytes | None = None
        self.vmap: xtl_map.VacuumMap | None = None
        self.updated: datetime | None = None
        self.problem: str | None = None
        self._asked: datetime | None = None
        self._busy = False

    @callback
    def start(self) -> None:
        entry = self.entry
        entry.async_on_unload(async_track_state_change_event(self.hass, [self.event], self._on_report))
        entry.async_on_unload(async_track_state_change_event(self.hass, [self.vacuum], self._on_vacuum))
        entry.async_on_unload(async_track_time_interval(self.hass, self._tick, FAST))
        self.hass.async_create_task(self.ask())

    async def ask(self) -> None:
        """Ask the robot to upload its current map."""
        state = self.hass.states.get(self.button)
        if state is None or state.state == "unavailable":
            return
        self._asked = dt_util.utcnow()
        try:
            await self.hass.services.async_call("button", "press", {"entity_id": self.button}, blocking=True)
        except Exception as err:  # noqa: BLE001 - a failed ask just waits for the next tick
            _LOGGER.debug("map request failed: %s", err)
            return
        await asyncio.sleep(UPLOAD_WAIT)
        name = self._file_name()
        if name:
            await self._fetch_once(name)

    def _file_name(self) -> str | None:
        state = self.hass.states.get(self.event)
        return state.attributes.get("map-data") if state else None

    async def _tick(self, _now) -> None:
        vacuum = self.hass.states.get(self.vacuum)
        moving = vacuum is not None and vacuum.state in MOVING
        last = self._asked
        if moving or last is None or dt_util.utcnow() - last >= SLOW:
            await self.ask()

    async def _on_vacuum(self, event: Event) -> None:
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if new is not None and (old is None or old.state != new.state):
            await self.ask()

    async def _on_report(self, event: Event) -> None:
        new = event.data.get("new_state")
        name = new and new.attributes.get("map-data")
        if name:
            await self._fetch_once(name)

    async def _fetch_once(self, name: str) -> None:
        """Fetch unless a fetch is running or one just finished."""
        if self._busy or (self.updated and dt_util.utcnow() - self.updated < timedelta(seconds=3)):
            return
        self._busy = True
        try:
            await self.fetch(name)
        finally:
            self._busy = False

    async def fetch(self, name: str) -> None:
        try:
            raw = await self.hass.async_add_executor_job(self.cloud.map_file, name)
            vmap = xtl_map.decode(raw)
            if vmap is None:
                self.problem = "지도 파일에 지도가 없습니다"
            else:
                self.image = await self.hass.async_add_executor_job(xtl_map.render, vmap)
                self.vmap = vmap
                self.updated = dt_util.utcnow()
                self.problem = None
        except AuthError as err:
            self.problem = f"로그인 만료: {err}"
            _LOGGER.warning("Mi Home login for the map expired: %s", err)
            self.entry.async_start_reauth(self.hass)
        except CloudError as err:
            self.problem = str(err)
            _LOGGER.debug("map download failed: %s", err)
        except Exception:  # noqa: BLE001 - a bad file must not stop later updates
            self.problem = "지도 파일을 읽지 못했습니다"
            _LOGGER.exception("map decode failed")
        # Keep a renewed session for the next restart.
        if self.cloud.session != self.entry.data["session"]:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, "session": self.cloud.session}
            )
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self.entry.entry_id}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not entry.data.get("session", {}).get("pass_token"):
        raise ConfigEntryAuthFailed("미홈 로그인이 필요합니다")
    keeper = MapKeeper(hass, entry)
    entry.runtime_data = keeper
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    keeper.start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
