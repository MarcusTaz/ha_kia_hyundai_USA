"""Restore and zero handling of InstrumentSensor, on real Home Assistant entities."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import State
from pytest_homeassistant_custom_component.common import (
    MockEntityPlatform,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.ha_kia_hyundai.kia_hyundai_api import UsKia
from custom_components.ha_kia_hyundai.kia_hyundai_api.us_genesis import UsGenesis
from custom_components.ha_kia_hyundai.kia_hyundai_api.us_hyundai import UsHyundai
from custom_components.ha_kia_hyundai.sensor import (
    SENSOR_DESCRIPTIONS,
    InstrumentSensor,
)
from custom_components.ha_kia_hyundai.vehicle_coordinator import VehicleCoordinator

TIRE_KEY = "tire_pressure_front_left_psi"
TIRE_ENTITY = "sensor.car_tire_pressure_reading_front_left"
CHARGE_KEY = "ev_charge_current_remaining_duration"
CHARGE_ENTITY = "sensor.car_estimated_current_charge_duration"


async def _add_sensor(hass, key, value, api_class=UsHyundai):
    coordinator = SimpleNamespace(
        vehicle_id="reg1",
        vehicle_name="Car",
        vehicle_model="Model",
        last_update_success=True,
        api_connection=object.__new__(api_class),
        async_add_listener=lambda *_: lambda: None,
        **{key: value},
    )
    coordinator.is_bluelink = VehicleCoordinator.is_bluelink.fget(coordinator)
    description = next(d for d in SENSOR_DESCRIPTIONS if d.key == key)
    sensor = InstrumentSensor(coordinator, description)
    await MockEntityPlatform(hass, domain="sensor").async_add_entities([sensor])
    return coordinator, sensor


async def test_tire_pressure_restores_psi_on_a_metric_system(hass):
    mock_restore_cache_with_extra_data(hass, [(
        State(TIRE_ENTITY, "268.9", {"unit_of_measurement": "kPa"}),
        {"native_value": 39.0, "native_unit_of_measurement": "psi"},
    )])

    await _add_sensor(hass, TIRE_KEY, None)

    state = hass.states.get(TIRE_ENTITY)
    assert state.attributes["unit_of_measurement"] == "kPa"
    assert float(state.state) == pytest.approx(268.9, abs=0.1)


@pytest.mark.parametrize("api_class", [UsKia, UsHyundai, UsGenesis])
@pytest.mark.parametrize("reported", [None, 0])
async def test_odometer_restores_miles_on_a_metric_system(hass, api_class, reported):
    mock_restore_cache_with_extra_data(hass, [(
        State("sensor.car_odometer", "6535.5", {"unit_of_measurement": "km"}),
        {"native_value": 4061, "native_unit_of_measurement": "mi"},
    )])

    await _add_sensor(hass, "odometer_value", reported, api_class)

    state = hass.states.get("sensor.car_odometer")
    assert state.attributes["unit_of_measurement"] == "km"
    assert float(state.state) == pytest.approx(6535.5, abs=0.1)


async def test_state_saved_before_native_values_were_stored_is_restored(hass):
    mock_restore_cache(hass, [State("sensor.car_ev_battery", "78")])

    await _add_sensor(hass, "ev_battery_level", None)

    assert hass.states.get("sensor.car_ev_battery").state == "78"


async def test_tire_pressure_without_saved_data_is_unavailable(hass):
    await _add_sensor(hass, TIRE_KEY, None)

    assert hass.states.get(TIRE_ENTITY).state == "unavailable"


@pytest.mark.parametrize(
    ("api_class", "initial", "after_charging"),
    [
        (UsHyundai, "0", "0"),
        (UsGenesis, "0", "0"),
        (UsKia, "unavailable", "45"),
    ],
)
async def test_charge_duration_zero(hass, api_class, initial, after_charging):
    coordinator, sensor = await _add_sensor(hass, CHARGE_KEY, 0, api_class)
    assert hass.states.get(CHARGE_ENTITY).state == initial

    for minutes in (45, 0):
        setattr(coordinator, CHARGE_KEY, minutes)
        sensor.async_write_ha_state()

    assert hass.states.get(CHARGE_ENTITY).state == after_charging
