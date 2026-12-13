"""Setup: find the robot in Xiaomi Home, then log in by scanning a QR code."""
from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .cloud import CloudError, MiCloud
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
QR_WAIT_ROUNDS = 8  # about 3 minutes of long-polling


def find_robot(hass: HomeAssistant) -> dict | None:
    """The Xiaomi Home vacuum plus its map button and map event."""
    reg = er.async_get(hass)
    for ent in reg.entities.values():
        if ent.platform != "xiaomi_home" or ent.domain != "vacuum" or not ent.device_id:
            continue
        found = {"vacuum": ent.entity_id}
        for other in er.async_entries_for_device(reg, ent.device_id):
            if other.domain == "button" and other.entity_id.endswith("_get_map_data_a_17_12"):
                found["button"] = other.entity_id
            if other.domain == "event" and other.entity_id.endswith("_map_data_report_e_17_1"):
                found["event"] = other.entity_id
        if len(found) == 3:
            parts = ent.entity_id.split(".", 1)[1].split("_")
            found["server"] = parts[1] if len(parts) > 1 else "sg"
            return found
    return None


class QRView(HomeAssistantView):
    """Serves the login QR at an unguessable address while setup runs."""

    url = "/api/jonr_map/qr/{key}"
    name = "api:jonr_map:qr"
    requires_auth = False  # the picture is loaded by an <img> tag

    def __init__(self) -> None:
        self.images: dict[str, bytes] = {}

    async def get(self, request: web.Request, key: str) -> web.Response:
        image = self.images.get(key)
        if image is None:
            return web.Response(status=404)
        return web.Response(body=image, content_type="image/png", headers={"Cache-Control": "no-store"})


def _view(hass: HomeAssistant) -> QRView:
    data = hass.data.setdefault(DOMAIN, {})
    if "qr_view" not in data:
        data["qr_view"] = QRView()
        hass.http.register_view(data["qr_view"])
    return data["qr_view"]


class JonrMapFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._robot: dict | None = None
        self._cloud: MiCloud | None = None
        self._key: str | None = None
        self._task: asyncio.Task | None = None
        self._error: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self._robot = find_robot(self.hass)
        if self._robot is None:
            return self.async_abort(reason="no_robot")
        return await self.async_step_qr()

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        self._robot = {k: entry_data[k] for k in ("vacuum", "button", "event", "server")}
        return await self.async_step_qr()

    async def async_step_qr(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._task is None:
            self._cloud = MiCloud(server=self._robot["server"])
            try:
                png = await self.hass.async_add_executor_job(self._cloud.qr_begin)
            except (CloudError, KeyError, ValueError) as err:
                _LOGGER.warning("QR login could not start: %s", err)
                return self.async_abort(reason="cannot_connect")
            self._key = secrets.token_urlsafe(24)
            _view(self.hass).images[self._key] = png
            self._task = self.hass.async_create_task(self._wait())
        if not self._task.done():
            return self.async_show_progress(
                step_id="qr",
                progress_action="scan",
                progress_task=self._task,
                description_placeholders={"qr": f"/api/jonr_map/qr/{self._key}"},
            )
        _view(self.hass).images.pop(self._key, None)
        ok = not self._task.cancelled() and self._task.exception() is None and self._task.result()
        self._task = None
        return self.async_show_progress_done(next_step_id="done" if ok else "failed")

    async def _wait(self) -> bool:
        for _ in range(QR_WAIT_ROUNDS):
            if await self.hass.async_add_executor_job(self._cloud.qr_wait):
                return True
        return False

    async def async_step_failed(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_abort(reason="qr_timeout")

    async def async_step_done(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        data = {**self._robot, "session": self._cloud.session}
        if self.source == "reauth":
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        return self.async_create_entry(title="로봇청소기 지도", data=data)
