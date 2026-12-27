"""Single boundary for Home Assistant's version-specific pytest helpers."""

from importlib.util import find_spec

OFFICIAL_FRAMEWORK = find_spec("pytest_homeassistant") is not None

if OFFICIAL_FRAMEWORK:
    from pytest_homeassistant.common import MockConfigEntry, MockUser, async_fire_time_changed
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry, MockUser, async_fire_time_changed,
    )

__all__ = ["OFFICIAL_FRAMEWORK", "MockConfigEntry", "MockUser", "async_fire_time_changed"]
