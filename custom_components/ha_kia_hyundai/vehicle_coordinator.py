"""Vehicle Coordinator for Kia/Hyundai/Genesis US integration.

This coordinator manages data updates and API interactions using the
embedded API libraries for Kia, Hyundai, and Genesis.
"""

from __future__ import annotations

from asyncio import sleep
from datetime import timedelta, datetime
from logging import getLogger
from typing import Any

from aiohttp import ClientError
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.util import dt as dt_util
from homeassistant.core import HomeAssistant
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    REQUEST_REFRESH_DEFAULT_COOLDOWN,
    UpdateFailed,
)

from .kia_hyundai_api import AuthError, UsKia
from .kia_hyundai_api.errors import PINLockedError
from .kia_hyundai_api.us_hyundai import UsHyundai
from .kia_hyundai_api.us_genesis import UsGenesis
from .const import (
    DOMAIN,
    DELAY_BETWEEN_ACTION_IN_PROGRESS_CHECKING,
    TEMPERATURE_MAX,
    TEMPERATURE_MIN,
    SeatSettings,
)
from .util import (
    safely_get_json_value,
    convert_last_updated_str_to_datetime,
    status_time_is_older,
)

_LOGGER = getLogger(__name__)

# Type alias for all supported API clients
ApiConnection = UsKia | UsHyundai | UsGenesis


class VehicleCoordinator(DataUpdateCoordinator):
    """Coordinator for Kia/Hyundai vehicle data updates."""

    # Desired climate settings (set by UI before starting climate)
    climate_desired_defrost: bool = False
    climate_desired_heating_acc: bool = False
    desired_temperature: int = 72  # Default temperature in Fahrenheit
    desired_steering_wheel_heat: int | None = None  # None=follow heating, 0=off, 1=low/on, 2=high
    desired_driver_seat_comfort: SeatSettings | None = None
    desired_passenger_seat_comfort: SeatSettings | None = None
    desired_left_rear_seat_comfort: SeatSettings | None = None
    desired_right_rear_seat_comfort: SeatSettings | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        vehicle_id: str,
        vehicle_name: str,
        vehicle_model: str,
        api_connection: ApiConnection,
        scan_interval: timedelta,
    ) -> None:
        """Initialize the coordinator."""
        self.vehicle_id: str = vehicle_id
        self.vehicle_name: str = vehicle_name
        self.vehicle_model: str = vehicle_model
        self.api_connection: ApiConnection = api_connection

        request_refresh_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=REQUEST_REFRESH_DEFAULT_COOLDOWN,
            immediate=False,
        )

        async def refresh() -> dict[str, Any]:
            """Refresh vehicle data from the API."""
            # Wait for any pending actions to complete
            while self.last_action_name is not None:
                try:
                    finished = await self.api_connection.check_last_action_finished(
                        vehicle_id=vehicle_id
                    )
                    if finished:
                        break
                except ClientError as err:
                    _LOGGER.error("Error checking action status: %s", err)
                    break

                _LOGGER.debug("Waiting for action to complete")
                await sleep(DELAY_BETWEEN_ACTION_IN_PROGRESS_CHECKING)

            # Get cached vehicle status - handle temporary API errors gracefully
            try:
                new_data = await self.api_connection.get_cached_vehicle_status(
                    vehicle_id=vehicle_id
                )
            except PINLockedError as err:
                # A locked PIN needs a wait, not a new login. Do not treat the
                # cached reading as a successful refresh.
                raise UpdateFailed(f"Vehicle PIN is locked: {err}") from err
            except AuthError as err:
                # AuthError is a ClientError. Without this branch, a failed login
                # is reported as a successful refresh of the previous reading.
                raise ConfigEntryAuthFailed(
                    f"Vehicle status authentication failed: {err}"
                ) from err
            except ClientError as err:
                # API temporarily unavailable (common after remote commands)
                # Return existing data if available to prevent going unavailable
                if self.data is not None:
                    _LOGGER.warning(
                        "Temporary API error during refresh, using cached data: %s", err
                    )
                    return self.data
                else:
                    # No cached data available, must raise the error
                    raise

            # Hyundai can return an older cached status after a newer reading.
            # Keep the newer reading so the dashboard does not go backward.
            if self.data is not None and status_time_is_older(
                safely_get_json_value(
                    self.data,
                    "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.dateTime.utc",
                ),
                safely_get_json_value(
                    new_data,
                    "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.dateTime.utc",
                ),
            ):
                _LOGGER.warning(
                    "Ignoring older vehicle status for %s and keeping the newer reading",
                    self.vehicle_name,
                )
                kept = dict(self.data)
                kept["last_action_status"] = self.api_connection.last_action
                return kept

            # Sort target SOC by plug type if present
            target_soc = safely_get_json_value(
                new_data,
                "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.targetSOC"
            )
            if target_soc is not None:
                target_soc.sort(key=lambda x: x["plugType"])

            new_data["last_action_status"] = self.api_connection.last_action
            return new_data

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}-{self.vehicle_name}",
            update_interval=scan_interval,
            update_method=refresh,
            request_refresh_debouncer=request_refresh_debouncer,
            always_update=False,
        )

    @property
    def id(self) -> str:
        """Return vehicle id."""
        return self.vehicle_id

    @property
    def can_remote_lock(self) -> bool:
        """Return if remote lock is available."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.lock",
            bool
        )

    @property
    def doors_locked(self) -> bool:
        """Return if doors are locked."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorLock",
            bool
        )

    @property
    def last_action_name(self) -> str | None:
        """Return name of last action in progress."""
        if self.api_connection.last_action is not None:
            return self.api_connection.last_action.get("name")
        return None

    @property
    def latitude(self) -> float | None:
        """Return vehicle latitude."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.location.coord.lat",
            float
        )

    @property
    def longitude(self) -> float | None:
        """Return vehicle longitude."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.location.coord.lon",
            float
        )

    @property
    def is_ev(self) -> bool:
        """Return True if this is an electric vehicle."""
        ev_status = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus"
        )
        return ev_status is not None

    @property
    def is_bluelink(self) -> bool:
        """Return if the vehicle uses the BlueLink API (Hyundai or Genesis)."""
        return isinstance(self.api_connection, (UsHyundai, UsGenesis))

    @property
    def is_phev(self) -> bool:
        """Return True if this is a plug-in hybrid (has both EV battery and fuel)."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.engineType"
        ) == "P"

    @property
    def ev_battery_level(self) -> int | None:
        """Return EV battery percentage."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.batteryStatus",
            int
        )

    @property
    def odometer_value(self) -> float | None:
        """Return odometer reading."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleDetail.vehicle.mileage",
            int
        )

    @property
    def car_battery_level(self) -> int | None:
        """Return 12V battery percentage."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.batteryStatus.stateOfCharge",
            int
        )

    @property
    def car_battery_voltage_estimate(self) -> float | None:
        """Return estimated 12V battery voltage based on SOC percentage.

        Uses linear approximation: voltage = 11.8 + (SOC/100 * 0.9)
        Range: 11.8V (0%) to 12.7V (100%)
        """
        soc = self.car_battery_level
        if soc is None:
            return None
        return round(11.8 + (soc / 100 * 0.9), 1)

    @property
    def car_battery_status(self) -> str | None:
        """Return 12V battery health status based on SOC percentage.

        Status thresholds:
        - 95-100%: Excellent
        - 80-94%: Good
        - 60-79%: Fair
        - 40-59%: Low
        - <40%: Critical
        """
        soc = self.car_battery_level
        if soc is None:
            return None
        if soc >= 95:
            return "Excellent"
        if soc >= 80:
            return "Good"
        if soc >= 60:
            return "Fair"
        if soc >= 40:
            return "Low"
        return "Critical"

    @property
    def last_synced_to_cloud(self) -> datetime | None:
        """Return when vehicle last synced to cloud."""
        last_updated_str = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.syncDate.utc"
        )
        if last_updated_str:
            return convert_last_updated_str_to_datetime(
                last_updated_str=last_updated_str,
                timezone_of_str=dt_util.UTC,
            )
        return None

    @property
    def last_synced_from_cloud(self) -> datetime | None:
        """Return when data was last fetched from cloud."""
        last_updated_str = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.dateTime.utc"
        )
        if last_updated_str:
            return convert_last_updated_str_to_datetime(
                last_updated_str=last_updated_str,
                timezone_of_str=dt_util.UTC,
            )
        return None

    @property
    def next_service_mile_value(self) -> float | None:
        """Return miles until next service."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.maintenance.nextServiceMile",
            float
        )

    @property
    def can_remote_climate(self) -> bool:
        """Return if remote climate is available."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.start",
            bool
        )

    @property
    def climate_hvac_on(self) -> bool:
        """Return if HVAC is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.airCtrl",
            bool
        )

    @property
    def climate_temperature_value(self) -> int | None:
        """Return set climate temperature."""
        temperature = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.airTemp.value",
        )
        if temperature == "LOW":
            return TEMPERATURE_MIN
        if temperature == "HIGH":
            return TEMPERATURE_MAX
        if temperature is not None:
            try:
                temperature = int(temperature)
            except (ValueError, TypeError):
                temperature = 72  # Default
        return temperature

    @property
    def climate_defrost_on(self) -> bool:
        """Return if defrost is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.defrost",
            bool
        )

    @property
    def climate_heated_rear_window_on(self) -> bool:
        """Return if rear window heater is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatingAccessory.rearWindow",
            bool
        )

    @property
    def climate_heated_side_mirror_on(self) -> bool:
        """Return if side mirror heater is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatingAccessory.sideMirror",
            bool
        )

    @property
    def climate_heated_steering_wheel_on(self) -> bool:
        """Return if steering wheel heater is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatingAccessory.steeringWheel",
            bool
        )

    @property
    def has_heated_steering_wheel(self) -> bool:
        """Return if vehicle has heated steering wheel."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.heatedSteeringWheel",
            bool,
        )

    @property
    def climate_steering_wheel_step(self) -> int:
        """Return current steering wheel heat step (0=off, 1=low, 2=high)."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatingAccessory.steeringWheelStep",
            int,
        ) or 0

    @property
    def door_hood_open(self) -> bool:
        """Return if hood is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.hood",
            bool
        )

    @property
    def door_trunk_open(self) -> bool:
        """Return if trunk is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.trunk",
            bool
        )

    @property
    def door_front_left_open(self) -> bool:
        """Return if front left door is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.frontLeft",
            bool
        )

    @property
    def door_front_right_open(self) -> bool:
        """Return if front right door is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.frontRight",
            bool
        )

    @property
    def door_back_left_open(self) -> bool:
        """Return if back left door is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.backLeft",
            bool
        )

    @property
    def door_back_right_open(self) -> bool:
        """Return if back right door is open."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.doorStatus.backRight",
            bool
        )

    @property
    def engine_on(self) -> bool:
        """Return if engine is running."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.engine",
            bool
        )

    @property
    def tire_all_on(self) -> bool:
        """Return if all tire pressure warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressure.all",
            bool
        )

    @property
    def tire_front_left_on(self) -> bool:
        """Return if the front left tire pressure warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressure.frontLeft",
            bool
        )

    @property
    def tire_front_right_on(self) -> bool:
        """Return if the front right tire pressure warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressure.frontRight",
            bool
        )

    @property
    def tire_rear_left_on(self) -> bool:
        """Return if the rear left tire pressure warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressure.rearLeft",
            bool
        )

    @property
    def tire_rear_right_on(self) -> bool:
        """Return if the rear right tire pressure warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressure.rearRight",
            bool
        )

    @property
    def has_tire_pressure_readings(self) -> bool:
        """Return if the car reports per-wheel tire pressure readings."""
        return isinstance(
            safely_get_json_value(self.data, "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressurePsi"), dict
        )

    @property
    def tire_pressure_front_left_psi(self) -> float | None:
        """Return the front left tire pressure reading in PSI."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressurePsi.frontLeft",
            float
        )

    @property
    def tire_pressure_front_right_psi(self) -> float | None:
        """Return the front right tire pressure reading in PSI."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressurePsi.frontRight",
            float
        )

    @property
    def tire_pressure_rear_left_psi(self) -> float | None:
        """Return the rear left tire pressure reading in PSI."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressurePsi.rearLeft",
            float
        )

    @property
    def tire_pressure_rear_right_psi(self) -> float | None:
        """Return the rear right tire pressure reading in PSI."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.tirePressurePsi.rearRight",
            float
        )

    @property
    def window_front_left_open(self) -> bool | None:
        """Return if the front left window is open or vented."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.windowsOpen.frontLeft",
            bool
        )

    @property
    def window_front_right_open(self) -> bool | None:
        """Return if the front right window is open or vented."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.windowsOpen.frontRight",
            bool
        )

    @property
    def window_back_left_open(self) -> bool | None:
        """Return if the back left window is open or vented."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.windowsOpen.backLeft",
            bool
        )

    @property
    def window_back_right_open(self) -> bool | None:
        """Return if the back right window is open or vented."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.windowsOpen.backRight",
            bool
        )

    @property
    def washer_fluid_low(self) -> bool | None:
        """Return if washer fluid is low."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.washerFluidLow",
            bool
        )

    @property
    def brake_fluid_warning_on(self) -> bool | None:
        """Return if the brake fluid warning is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.brakeFluidWarning",
            bool
        )

    @property
    def smart_key_battery_low(self) -> bool | None:
        """Return if the smart key battery is low."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.smartKeyBatteryLow",
            bool
        )

    @property
    def ev_estimated_fast_charge_duration(self) -> int | None:
        """Return the estimated DC fast charge time to the target, in minutes."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.estimatedChargeMinutes.fast",
            int
        )

    @property
    def ev_estimated_portable_charge_duration(self) -> int | None:
        """Return the estimated portable (Level 1) charge time to the target, in minutes."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.estimatedChargeMinutes.portable",
            int
        )

    @property
    def ev_estimated_station_charge_duration(self) -> int | None:
        """Return the estimated station (Level 2) charge time to the target, in minutes."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.estimatedChargeMinutes.station",
            int
        )

    @property
    def low_fuel_light_on(self) -> bool:
        """Return if low fuel light is on."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.lowFuelLight",
            bool
        )

    @property
    def fuel_level(self) -> float | None:
        """Return fuel level percentage."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.fuelLevel",
            float
        )

    @property
    def ev_battery_charging(self) -> bool:
        """Return if EV battery is charging."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.batteryCharge",
            bool
        )

    @property
    def ev_battery_preconditioning(self) -> bool | None:
        """Return if EV battery preconditioning is active."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.batteryPrecondition",
            bool
        )

    @property
    def ev_plugged_in(self) -> bool:
        """Return if EV is plugged in."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.batteryPlugin",
            bool
        )

    @property
    def ev_charge_limits_ac(self) -> int | None:
        """Return AC charge limit percentage."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.targetSOC.1.targetSOClevel",
            int
        )

    @property
    def ev_charge_limits_dc(self) -> int | None:
        """Return DC charge limit percentage."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.targetSOC.0.targetSOClevel",
            int
        )

    @property
    def ev_charge_current_remaining_duration(self) -> int | None:
        """Return estimated charge time remaining in minutes."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.remainChargeTime.0.timeInterval.value",
            int
        )

    @property
    def ev_remaining_range_value(self) -> int | None:
        """Return estimated EV range in miles."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.drvDistance.0.rangeByFuel.evModeRange.value",
            int
        )

    @property
    def fuel_remaining_range_value(self) -> int | None:
        """Return estimated fuel range in miles."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.drvDistance.0.rangeByFuel.gasModeRange.value",
            int
        ) or safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.distanceToEmpty.value",
            int
        )

    @property
    def total_remaining_range_value(self) -> int | None:
        """Return total estimated range in miles."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.evStatus.drvDistance.0.rangeByFuel.totalAvailableRange.value",
            int
        ) or safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.distanceToEmpty.value",
            int
        )

    @property
    def has_climate_seats(self) -> bool:
        """Return true if heated or cooled seats installed."""
        heated = safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.heatedSeat",
            bool,
        )
        vented = safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.ventSeat",
            bool,
        )
        _LOGGER.debug(
            "Vehicle %s has_climate_seats: heatedSeat=%s, ventSeat=%s, result=%s",
            self.vehicle_name, heated, vented, bool(heated or vented)
        )
        return bool(heated or vented)

    @property
    def front_seat_options(self) -> dict:
        """Return front seat options."""
        options = safely_get_json_value(
            self.data,
            "vehicleConfig.heatVentSeat.driverSeat",
            dict,
        ) or {}
        _LOGGER.debug("Vehicle %s front_seat_options: %s", self.vehicle_name, options)
        return options

    @property
    def rear_seat_options(self) -> dict:
        """Return rear seat options."""
        options = safely_get_json_value(
            self.data,
            "vehicleConfig.heatVentSeat.rearLeftSeat",
            dict,
        ) or {}
        _LOGGER.debug("Vehicle %s rear_seat_options: %s", self.vehicle_name, options)
        return options

    @property
    def climate_driver_seat(self) -> tuple:
        """Get the status of the left front seat."""
        seat_data = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatVentSeat.driverSeat",
            dict,
        )
        if seat_data:
            return tuple(seat_data.values())
        return (0, 1)  # Default: off

    @property
    def climate_passenger_seat(self) -> tuple:
        """Get the status of the right front seat."""
        seat_data = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatVentSeat.passengerSeat",
            dict,
        )
        if seat_data:
            return tuple(seat_data.values())
        return (0, 1)  # Default: off

    @property
    def climate_left_rear_seat(self) -> tuple:
        """Get the status of the left rear seat."""
        seat_data = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatVentSeat.rearLeftSeat",
            dict,
        )
        if seat_data:
            return tuple(seat_data.values())
        return (0, 1)  # Default: off

    @property
    def climate_right_rear_seat(self) -> tuple:
        """Get the status of the right rear seat."""
        seat_data = safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatVentSeat.rearRightSeat",
            dict,
        )
        if seat_data:
            return tuple(seat_data.values())
        return (0, 1)  # Default: off

    @property
    def steering_wheel_heat_supported(self) -> bool:
        """Return true if heated steering wheel is supported."""
        return safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.heatedSteeringWheel",
            bool,
        )

    @property
    def steering_wheel_heat_step_level(self) -> int:
        """Return steering wheel heat step level (1=on/off, 2=off/low/high)."""
        level = safely_get_json_value(
            self.data,
            "vehicleConfig.vehicleFeature.remoteFeature.steeringWheelStepLevel",
            int,
        )
        # Default to 2 (off/low/high) if not specified but steering wheel is supported
        return level if level else 2

    @property
    def climate_steering_wheel(self) -> int:
        """Return current steering wheel heat level (0=off, 1=low/on, 2=high)."""
        return safely_get_json_value(
            self.data,
            "lastVehicleInfo.vehicleStatusRpt.vehicleStatus.climate.heatingAccessory.steeringWheel",
            int,
        ) or 0
