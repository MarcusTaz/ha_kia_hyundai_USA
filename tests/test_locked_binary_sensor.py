"""The Locked binary sensor reads Locked and Unlocked, on a real Home Assistant entity."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from pytest_homeassistant_custom_component.common import MockEntityPlatform

from custom_components.ha_kia_hyundai.binary_sensor import (
    BINARY_SENSOR_DESCRIPTIONS,
    InstrumentSensor,
)

LOCKED_ENTITY = "binary_sensor.car_locked"


@pytest.mark.parametrize(
    ("doors_locked", "expected_state"),
    [(True, "off"), (False, "on")],
)
async def test_locked_sensor_uses_the_lock_device_class(hass, doors_locked, expected_state):
    coordinator = SimpleNamespace(
        vehicle_id="reg1",
        vehicle_name="Car",
        vehicle_model="Model",
        last_update_success=True,
        async_add_listener=lambda *_: lambda: None,
        doors_locked=doors_locked,
    )
    description = next(d for d in BINARY_SENSOR_DESCRIPTIONS if d.key == "doors_locked")
    sensor = InstrumentSensor(coordinator, description)
    await MockEntityPlatform(hass, domain="binary_sensor").async_add_entities([sensor])

    state = hass.states.get(LOCKED_ENTITY)
    # Lock is on when unlocked, so on and off are the same as before.
    assert state.state == expected_state
    assert state.attributes["device_class"] == "lock"
    # No fixed icon, so Home Assistant shows an open or closed padlock.
    assert "icon" not in state.attributes
