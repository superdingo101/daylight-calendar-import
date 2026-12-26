"""Explicit dependency/fixture smoke gate, run before expensive mutation work."""

import json
import os
import shutil
import subprocess
import sys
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


def test_mutmut_stats_preflight(tmp_path):
    """Prove real cold mutation execution maps both sync and async test IDs."""
    from tests import mutation_compat

    # Use a disposable, tiny project. The HA fixture is exercised separately
    # above; plugin isolation here avoids loading HA into a non-HA project.
    module = tmp_path / "sample"
    module.mkdir()
    (module / "__init__.py").write_text(
        "def sync_value():\n    return 1\n\ndef async_value():\n    return 2\n"
    )
    cases = tmp_path / "tests"
    cases.mkdir()
    shutil.copyfile(mutation_compat.__file__, cases / "conftest.py")
    (cases / "test_sample.py").write_text(
        "import pytest\nfrom sample import sync_value, async_value\n"
        "@pytest.mark.parametrize('expected', [1], ids=['one'])\n"
        "def test_sync(expected):\n    assert sync_value() == expected\n"
        "@pytest.mark.asyncio\nasync def test_async():\n    assert async_value() == 2\n"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mutmut]\nsource_paths = ["sample/"]\n'
        'pytest_add_cli_args_test_selection = ["tests/"]\n'
        '[tool.pytest.ini_options]\naddopts = "-p pytest_asyncio.plugin"\n'
    )
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    for args in (("run", "--max-children", "1"), ("export-cicd-stats",)):
        subprocess.run(
            [sys.executable, "-m", "mutmut", *args],
            cwd=tmp_path, env=env, check=True, timeout=90,
        )
    stats = json.loads((tmp_path / "mutants/mutmut-stats.json").read_text())
    mapping = stats["tests_by_mangled_function_name"]
    assert set(mapping["sample.x_sync_value"]) == {"tests/test_sample.py::test_sync[one]"}
    assert set(mapping["sample.x_async_value"]) == {"tests/test_sample.py::test_async"}
    verdict = json.loads((tmp_path / "mutants/mutmut-cicd-stats.json").read_text())
    assert verdict["total"] > 0
    assert verdict["killed"] == verdict["total"]
