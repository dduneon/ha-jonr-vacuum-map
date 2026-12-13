import base64
import json
import struct
from unittest.mock import patch

import lz4.block as lz4block
from Crypto.Cipher import ARC4
from homeassistant import config_entries, data_entry_flow
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.jonr_map import cloud, xtl_map
from custom_components.jonr_map.const import DOMAIN

W, H, X_MIN, Y_MAX = 30, 20, 390, 380


def lz4(data: bytes) -> str:
    return base64.b64encode(lz4block.compress(data, store_size=False)).decode()


def b64json(obj) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


def pos_of(col, row):
    """Device coordinates of a grid cell (column, image row)."""
    return col + Y_MAX, 800 - X_MIN - ((H - 1) - row)


def make_file(robot=None, trace=()):
    rows = []
    for row in range(H):  # image rows, top to bottom
        line = []
        for col in range(W):
            if row in (2, H - 3) or col in (2, W - 3):
                line.append(1)
            elif 2 < row < H - 3 and 2 < col < W - 3:
                line.append(3 if col < 15 else 4)
            else:
                line.append(0)
        rows.append(bytes(line))
    grid = b"".join(reversed(rows))  # file row 0 is the bottom
    cx, cy = pos_of(5, 10)
    meta = {"map": lz4(grid), "lz4Len": len(grid), "width": W, "height": H, "xMin": X_MIN, "yMax": Y_MAX,
            "totalHeight": 800, "chargePos": json.dumps({"x": cx, "y": cy, "a": 18000})}
    records = b"".join(struct.pack("<hhHB", x, y, 0, 1) for x, y in trace)
    fields = [b64json(meta), b64json({"trace": lz4(records), "lz4Len": len(records)}) if trace else "",
              json.dumps(robot or {"x": 0, "y": 0, "a": 0}),
              json.dumps([{"room_id": 3, "name": "거실"}, {"room_id": 4, "name": ""}])]
    return json.dumps({"mapId": 1, "fields": fields}).encode()


def test_rc4_matches_reference():
    key = bytes(range(32))
    ref = ARC4.new(key)
    ref.encrypt(bytes(1024))
    assert cloud._rc4(key, b"hello map") == ref.encrypt(b"hello map")


def test_lz4_matches_library():
    data = bytes(range(256)) * 3 + b"\x00" * 500 + b"abcabcabc" * 40
    packed = lz4block.compress(data, store_size=False)
    assert xtl_map.lz4_block(packed, len(data)) == data


def test_decode_docked_and_moving():
    docked = xtl_map.decode(make_file())
    assert docked.robot is None and docked.robot_room is None
    assert docked.value_at(*pos_of(5, 10)) == 3
    assert docked.value_at(*pos_of(20, 10)) == 4
    assert docked.value_at(*pos_of(2, 10)) == 1
    png = xtl_map.render(docked)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"

    x, y = pos_of(20, 8)
    moving = xtl_map.decode(make_file({"x": x, "y": y, "a": 9000}, trace=[pos_of(5, 10), pos_of(6, 10), pos_of(7, 10)]))
    assert moving.robot_room == "방 4"  # room 4 has no name in the app
    assert len(moving.trace) == 1 and len(moving.trace[0]) == 3
    x, y = pos_of(6, 6)
    assert xtl_map.decode(make_file({"x": x, "y": y})).robot_room == "거실"
    xtl_map.render(moving)


def test_decode_rejects_empty():
    assert xtl_map.decode(b"{}") is None
    assert xtl_map.decode(b"not json") is None


def add_robot(hass):
    reg = er.async_get(hass)
    from homeassistant.helpers import device_registry as dr
    hub = MockConfigEntry(domain="xiaomi_home")
    hub.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=hub.entry_id, identifiers={("xiaomi_home", "v")})
    base = "xtl_sg_1_xm2216"
    for domain, suffix in (("vacuum", ""), ("button", "_get_map_data_a_17_12"), ("event", "_map_data_report_e_17_1")):
        reg.async_get_or_create(domain, "xiaomi_home", base + suffix, suggested_object_id=base + suffix,
                                device_id=dev.id, config_entry=hub)
    return f"vacuum.{base}", f"button.{base}_get_map_data_a_17_12", f"event.{base}_map_data_report_e_17_1"


async def test_qr_setup_flow(hass):
    add_robot(hass)
    with patch.object(cloud.MiCloud, "qr_begin", return_value=b"png"), \
         patch.object(cloud.MiCloud, "qr_wait", return_value=True):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        if result["type"] is data_entry_flow.FlowResultType.SHOW_PROGRESS:
            assert "/api/jonr_map/qr/" in result["description_placeholders"]["qr"]
            await hass.async_block_till_done()
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
        assert result["type"] is data_entry_flow.FlowResultType.SHOW_PROGRESS_DONE
        with patch("custom_components.jonr_map.async_setup_entry", return_value=True):
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"]["server"] == "sg"
    assert result["data"]["button"].endswith("_get_map_data_a_17_12")


async def test_map_updates_on_report(hass):
    vacuum, button, event = add_robot(hass)
    pressed = []
    hass.services.async_register("button", "press", lambda call: pressed.append(call.data["entity_id"]))
    hass.states.async_set(button, "unknown")
    hass.states.async_set(vacuum, "docked")
    entry = MockConfigEntry(domain=DOMAIN, data={"vacuum": vacuum, "button": button, "event": event, "server": "sg",
                                                  "session": {"pass_token": "p", "user_id": 1}})
    entry.add_to_hass(hass)
    x, y = pos_of(6, 6)
    with patch.object(cloud.MiCloud, "map_file", return_value=make_file({"x": x, "y": y})) as fetch, \
         patch("custom_components.jonr_map.UPLOAD_WAIT", 0):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert pressed  # asked for a map at start
        fetch.assert_not_called()  # no file name known yet
        hass.states.async_set(event, "2026-12-13T00:00:00", {"map-data": "1/1/0"})
        await hass.async_block_till_done()
        fetch.assert_called_once_with("1/1/0")
    place = next(s for s in hass.states.async_all("sensor"))
    assert place.state == "거실", place
    image = next(s for s in hass.states.async_all("image"))
    assert image.state != "unavailable"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_fetches_without_report(hass):
    """Xiaomi Home's push channel can drop the report: fetch by the known name anyway."""
    vacuum, button, event = add_robot(hass)
    hass.services.async_register("button", "press", lambda call: None)
    hass.states.async_set(button, "unknown")
    hass.states.async_set(vacuum, "docked")
    hass.states.async_set(event, "2026-12-13T00:00:00", {"map-data": "1/1/0"})
    entry = MockConfigEntry(domain=DOMAIN, data={"vacuum": vacuum, "button": button, "event": event, "server": "sg",
                                                  "session": {"pass_token": "p", "user_id": 1}})
    entry.add_to_hass(hass)
    with patch.object(cloud.MiCloud, "map_file", return_value=make_file()) as fetch, \
         patch("custom_components.jonr_map.UPLOAD_WAIT", 0):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetch.assert_called_once_with("1/1/0")
        hass.states.async_set(vacuum, "cleaning")
        await hass.async_block_till_done()
    place = next(s for s in hass.states.async_all("sensor"))
    assert place.state == "충전대"
    await hass.config_entries.async_unload(entry.entry_id)
