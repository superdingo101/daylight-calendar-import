"""Explicit dependency/fixture smoke gate, run before expensive mutation work."""

import json
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path

from homeassistant.helpers.storage import Store

from tests.ha_compat import MockConfigEntry, OFFICIAL_FRAMEWORK


async def test_framework_preflight(hass, hass_storage):
    """Exercise HA's autouse fixtures, config entry helper and storage boundary."""
    ha_version = version("homeassistant")
    if OFFICIAL_FRAMEWORK:
        assert version("pytest-homeassistant") == ha_version
    bluetooth_manifest = json.loads(
        files("homeassistant").joinpath("components/bluetooth/manifest.json").read_text()
    )
    assert f"habluetooth=={version('habluetooth')}" in bluetooth_manifest["requirements"]
    entry = MockConfigEntry(domain="daylight_calendar_import", data={})
    entry.add_to_hass(hass)
    assert hass.config_entries.async_get_entry(entry.entry_id) is entry
    key = "daylight_framework_preflight"
    data = {"items": ["serialized"]}
    await Store(hass, 1, key).async_save(data)
    assert await Store(hass, 1, key).async_load() == data
    if OFFICIAL_FRAMEWORK:
        path = Path(hass.config.path(".storage", key))
        envelope = json.loads(path.read_text())
        assert envelope["data"] == data
        assert envelope["version"] == 1
    else:
        assert hass_storage[key]["data"] == data
