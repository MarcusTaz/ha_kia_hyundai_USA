"""Restoring the seat selects, on real Home Assistant entities."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import State
from pytest_homeassistant_custom_component.common import (
    MockEntityPlatform,
    mock_restore_cache,
)

from custom_components.ha_kia_hyundai.const import SeatSettings
from custom_components.ha_kia_hyundai.select import SEAT_SELECTIONS, SeatSelect

ENTITY = "select.car_seat_left_rear_with_climate"


@pytest.mark.parametrize(
    ("saved", "restored", "setting"),
    [
        ("High Heat", "High Heat", SeatSettings.HeatHigh),
        # Offered before the levels were counted correctly
        ("Medium Heat", "Off", SeatSettings.NONE),
        ("unavailable", "Off", SeatSettings.NONE),
    ],
)
async def test_two_level_seat_restore(hass, saved, restored, setting):
    mock_restore_cache(hass, [State(ENTITY, saved)])
    coordinator = SimpleNamespace(
        vehicle_id="reg1",
        vehicle_name="Car",
        vehicle_model="Model",
        last_update_success=True,
        async_add_listener=lambda *_: lambda: None,
        rear_seat_options={"heatVentType": 1, "heatVentStep": 2},
        climate_left_rear_seat=(0, 1),
    )
    description = next(d for d in SEAT_SELECTIONS if d.key == "desired_left_rear_seat_comfort")

    await MockEntityPlatform(hass, domain="select").async_add_entities(
        [SeatSelect(coordinator, description)]
    )

    state = hass.states.get(ENTITY)
    assert state.state == restored
    assert state.attributes["options"] == ["Off", "High Heat", "Low Heat"]
    assert coordinator.desired_left_rear_seat_comfort == setting
