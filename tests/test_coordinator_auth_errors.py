"""Auth failures during a status refresh must not look like a successful update."""

from __future__ import annotations

from datetime import timedelta

import pytest
from aiohttp import ClientError

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_kia_hyundai.const import DOMAIN
from custom_components.ha_kia_hyundai.kia_hyundai_api.errors import AuthError, PINLockedError
from custom_components.ha_kia_hyundai.vehicle_coordinator import VehicleCoordinator

pytestmark = pytest.mark.asyncio

CACHED = {
    "lastVehicleInfo": {
        "vehicleStatusRpt": {
            "vehicleStatus": {
                "dateTime": {"utc": "20261226140945"},
                "evStatus": {"batteryStatus": 75},
            }
        }
    }
}


class FakeApi:
    def __init__(self, error: Exception | None = None, data: dict | None = None) -> None:
        self.error = error
        self.data = data or CACHED
        self.last_action = None

    async def get_cached_vehicle_status(self, vehicle_id: str) -> dict:
        if self.error is not None:
            raise self.error
        return dict(self.data)


def _coordinator(hass, api: FakeApi) -> VehicleCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    coordinator = VehicleCoordinator(
        hass=hass,
        config_entry=entry,
        vehicle_id="reg1",
        vehicle_name="Car",
        vehicle_model="IONIQ 5",
        api_connection=api,
        scan_interval=timedelta(minutes=10),
    )
    coordinator.data = CACHED
    return coordinator


async def test_auth_error_starts_reauth_instead_of_keeping_cached_success(hass):
    coordinator = _coordinator(hass, FakeApi(AuthError("session expired")))

    with pytest.raises(ConfigEntryAuthFailed, match="session expired"):
        await coordinator._async_update_data()


async def test_locked_pin_fails_the_refresh_without_reauth(hass):
    coordinator = _coordinator(hass, FakeApi(PINLockedError("PIN locked")))

    with pytest.raises(UpdateFailed, match="PIN locked"):
        await coordinator._async_update_data()


async def test_temporary_api_error_keeps_the_previous_reading(hass):
    coordinator = _coordinator(hass, FakeApi(ClientError("temporary outage")))

    data = await coordinator._async_update_data()

    assert data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]["evStatus"]["batteryStatus"] == 75


async def test_older_status_does_not_replace_a_newer_reading(hass):
    newer = {
        "lastVehicleInfo": {
            "vehicleStatusRpt": {
                "vehicleStatus": {
                    "dateTime": {"utc": "20261226140945"},
                    "evStatus": {"batteryStatus": 75},
                }
            }
        }
    }
    older = {
        "lastVehicleInfo": {
            "vehicleStatusRpt": {
                "vehicleStatus": {
                    "dateTime": {"utc": "20261216013703"},
                    "evStatus": {"batteryStatus": 61},
                }
            }
        }
    }
    api = FakeApi(data=older)
    coordinator = _coordinator(hass, api)
    coordinator.data = newer

    data = await coordinator._async_update_data()

    status = data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]
    assert status["evStatus"]["batteryStatus"] == 75
    assert status["dateTime"]["utc"] == "20261226140945"
