"""UsHyundai - Hyundai BlueLink API for USA.

Based on the EU library's HyundaiBlueLinkApiUSA implementation.
Supports both:
1. Direct login with username/password + PIN (older accounts)
2. OTP authentication if required by the account (newer accounts)

Key differences from Kia:
1. May or may not require OTP depending on account
2. Requires PIN for vehicle commands
3. Different API endpoints and headers
4. Uses registration ID (regid) instead of vinkey
"""

import logging
import asyncio

from datetime import datetime, timedelta, timezone
import ssl
import uuid
import certifi
import time

from functools import partial
from aiohttp import ClientSession, ClientResponse

from .errors import AuthError, PINLockedError
from .const import (
    BLUELINK_ACTION_TIMEOUT,
    BLUELINK_SEAT_CODES,
    HYUNDAI_API_URL_HOST,
    HYUNDAI_LOGIN_API_BASE,
    HYUNDAI_API_URL_BASE,
    SeatSettings,
)
from .util import (
    ev_status_from_bluelink,
    extra_status_from_bluelink,
    seat_status_from_bluelink,
    tire_pressure_from_bluelink_lamps,
)
from .util_http import request_with_logging_bluelink

_LOGGER = logging.getLogger(__name__)


def _parse_supported_levels(supported_levels_str: str) -> dict:
    """Parse supportedLevels string from API and build seat setting mapping.

    The API returns supportedLevels like '2,6,7,8,3,4,5'.
    Based on testing, the pattern is:
    - Lowest value = Off
    - Next 3 lower values = Cool (Low, Medium, High)
    - Next 3 higher values = Heat (Low, Medium, High)

    Returns a dict mapping our SeatSettings enum values to API values.
    """
    if not supported_levels_str:
        # Default mapping if no levels provided
        return {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}

    # Parse and sort the levels
    levels = sorted([int(x.strip()) for x in supported_levels_str.split(",") if x.strip()])
    _LOGGER.debug("Parsed supportedLevels: %s", levels)

    # A seat that only heats or only cools lists a subset of the usual codes.
    if set(levels) <= set(BLUELINK_SEAT_CODES.values()):
        return BLUELINK_SEAT_CODES

    if len(levels) < 7:
        # Not enough levels for full heat+cool, use simple mapping
        mapping = {0: levels[0] if levels else 0}  # Off
        for i, val in enumerate(levels[1:], 1):
            if i <= 6:
                mapping[i] = val
        return mapping

    # Build mapping from sorted levels:
    # levels[0] = Off
    # levels[1:4] = Cool (Low, Medium, High)
    # levels[4:7] = Heat (Low, Medium, High)
    mapping = {
        0: levels[0],  # NONE/Off
        1: levels[1],  # CoolLow
        2: levels[2],  # CoolMedium
        3: levels[3],  # CoolHigh
        4: levels[4],  # HeatLow
        5: levels[5],  # HeatMedium
        6: levels[6],  # HeatHigh
    }
    _LOGGER.debug("Built seat settings mapping from API: %s", mapping)
    return mapping


# Global cache for seat level mappings per vehicle
_seat_level_mappings: dict[str, dict] = {}


def _get_heating1_value(steering_wheel_heat: int | None, heating: bool) -> int:
    """Calculate heating1 API value from steering wheel and heating settings.

    Hyundai BlueLink API heating1 values:
    - 0 = Off
    - 2 = Rear Window Only
    - 3 = Steering Wheel Only (USA only)
    - 4 = Steering Wheel + Side/Back Defrosters
    """
    steering_wheel_heat = steering_wheel_heat or 0
    if steering_wheel_heat > 0 and heating:
        return 4  # Steering wheel + defrosters
    elif steering_wheel_heat > 0:
        return 3  # Steering wheel only
    elif heating:
        return 2  # Rear window only
    return 0  # Off


def _seat_settings_hyundai(level: SeatSettings | None, vehicle_id: str = "") -> int:
    """Convert seat setting to Hyundai BlueLink API value.

    Uses the supportedLevels from the API to determine correct values.
    """
    if level is None:
        # Get Off value from mapping or default to 2
        mapping = _seat_level_mappings.get(vehicle_id, {})
        return mapping.get(0, 2)

    level_value = level.value if hasattr(level, 'value') else level
    _LOGGER.debug("_seat_settings_hyundai: input level=%s, value=%s, vehicle=%s", level, level_value, vehicle_id)

    # Get mapping for this vehicle, or use default
    mapping = _seat_level_mappings.get(vehicle_id, {
        0: 2,  # Off
        1: 3,  # CoolLow
        2: 4,  # CoolMedium
        3: 5,  # CoolHigh
        4: 6,  # HeatLow
        5: 7,  # HeatMedium
        6: 8,  # HeatHigh
    })

    result = mapping.get(level_value, mapping.get(0, 2))
    _LOGGER.debug("_seat_settings_hyundai: output value=%s (from mapping: %s)", result, mapping)
    return result


class UsHyundai:
    """Hyundai BlueLink USA API client (PIN-based authentication)."""

    _ssl_context = None
    access_token: str | None = None
    refresh_token: str | None = None
    token_expires_at: datetime | None = None  # Track when the token expires
    vehicles: list[dict] | None = None
    last_action = None

    # Token refresh buffer - refresh this many seconds before expiration
    TOKEN_REFRESH_BUFFER_SECONDS = 300  # 5 minutes before expiration

    def __init__(
            self,
            username: str,
            password: str,
            pin: str,
            device_id: str | None = None,
            client_session: ClientSession | None = None
    ):
        """Initialize Hyundai API client.

        Parameters
        ----------
        username : str
            User email address
        password : str
            User password
        pin : str
            BlueLink service PIN (4 digits)
        device_id : str, optional
            Device identifier for API
        """
        self.username = username
        self.password = password
        self.pin = pin
        self.device_id = device_id or str(uuid.uuid4()).upper()
        self.token_expires_at = None
        self._forced_vehicle_status: dict[str, dict] = {}
        if client_session is None:
            self.api_session = ClientSession(raise_for_status=False)
        else:
            self.api_session = client_session

    async def get_ssl_context(self):
        if self._ssl_context is None:
            loop = asyncio.get_running_loop()
            new_ssl_context = await loop.run_in_executor(
                None, partial(ssl.create_default_context, cafile=certifi.where())
            )
            await loop.run_in_executor(None, partial(new_ssl_context.load_default_certs))
            new_ssl_context.check_hostname = True
            new_ssl_context.verify_mode = ssl.CERT_REQUIRED
            new_ssl_context.set_ciphers("DEFAULT@SECLEVEL=1")
            new_ssl_context.options = ssl.OP_CIPHER_SERVER_PREFERENCE
            new_ssl_context.options |= 0x4  # SSL_OP_ALLOW_UNSAFE_LEGACY_RENEGOTIATION
            self._ssl_context = new_ssl_context
        return self._ssl_context

    def _api_headers(self) -> dict:
        """Generate API headers for Hyundai BlueLink."""
        ts = time.time()
        utc_offset_hours = int(
            (datetime.fromtimestamp(ts) - datetime.utcfromtimestamp(ts)).total_seconds() / 60 / 60
        )

        origin = "https://" + HYUNDAI_API_URL_HOST
        referer = origin + "/login"

        headers = {
            "content-type": "application/json;charset=UTF-8",
            "accept": "application/json, text/plain, */*",
            "accept-encoding": "gzip, deflate, br",
            "accept-language": "en-US,en;q=0.9",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/75.0.3770.142 Safari/537.36",
            "host": HYUNDAI_API_URL_HOST,
            "origin": origin,
            "referer": referer,
            "from": "SPA",
            "to": "ISS",
            "language": "0",
            "offset": str(utc_offset_hours),
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "refresh": "false",
            "encryptFlag": "false",
            "brandIndicator": "H",
            "client_id": "m66129Bb-em93-SPAHYN-bZ91-am4540zp19920",
            "clientSecret": "v558o935-6nne-423i-baa8",
        }
        return headers

    def _get_authenticated_headers(self) -> dict:
        """Get headers with authentication tokens."""
        headers = self._api_headers()
        headers["username"] = self.username
        headers["accessToken"] = self.access_token or ""
        headers["blueLinkServicePin"] = self.pin
        return headers

    def _get_vehicle_headers(self, vehicle: dict) -> dict:
        """Get headers for vehicle-specific requests."""
        headers = self._get_authenticated_headers()
        headers["registrationId"] = vehicle.get("regid", vehicle.get("id", ""))
        headers["gen"] = str(vehicle.get("generation", vehicle.get("gen", "2")))
        headers["vin"] = vehicle.get("vin", vehicle.get("VIN", ""))
        return headers

    def _is_token_valid(self) -> bool:
        """Check if the current access token is still valid.

        Returns True if:
        - We have an access token
        - Either we don't track expiration, or the token hasn't expired yet

        Uses a buffer (TOKEN_REFRESH_BUFFER_SECONDS) to refresh before actual expiration.
        """
        if self.access_token is None:
            _LOGGER.debug("Token invalid: no access token")
            return False

        if self.token_expires_at is None:
            # No expiration tracking, assume valid
            _LOGGER.debug("Token assumed valid: no expiration tracking")
            return True

        # Check if token expires within the buffer period
        now = datetime.now(timezone.utc)
        expires_with_buffer = self.token_expires_at - timedelta(seconds=self.TOKEN_REFRESH_BUFFER_SECONDS)

        if now >= expires_with_buffer:
            time_until_expiry = (self.token_expires_at - now).total_seconds()
            _LOGGER.info("Token expiring soon or expired: expires in %.0f seconds", time_until_expiry)
            return False

        time_until_expiry = (self.token_expires_at - now).total_seconds()
        _LOGGER.debug("Token valid: expires in %.0f seconds", time_until_expiry)
        return True

    async def _ensure_token_valid(self):
        """Ensure we have a valid token, refreshing if necessary.

        This method should be called before any API request that requires authentication.
        It proactively refreshes the token before it expires to prevent auth errors
        during commands (which could cause PIN lockout).
        """
        if self._is_token_valid():
            return

        _LOGGER.info("Token invalid or expiring soon, refreshing...")

        # Clear the old token to force a fresh login
        old_expires_at = self.token_expires_at
        self.access_token = None
        self.token_expires_at = None

        try:
            await self.login()
            _LOGGER.info("Token refreshed successfully. Old expiry: %s, New expiry: %s",
                        old_expires_at, self.token_expires_at)
        except PINLockedError:
            # Re-raise PIN locked errors - user needs to wait
            raise
        except AuthError as e:
            _LOGGER.error("Failed to refresh token: %s", e)
            raise

    @request_with_logging_bluelink
    async def _post_request_with_logging_and_errors_raised(
            self,
            url: str,
            json_body: dict | None = None,
            headers: dict | None = None,
    ) -> ClientResponse:
        if headers is None:
            headers = self._api_headers()
        return await self.api_session.post(
            url=url,
            json=json_body,
            headers=headers,
            ssl=await self.get_ssl_context()
        )

    @request_with_logging_bluelink
    async def _get_request_with_logging_and_errors_raised(
            self,
            url: str,
            headers: dict | None = None,
    ) -> ClientResponse:
        if headers is None:
            headers = self._api_headers()
        return await self.api_session.get(
            url=url,
            headers=headers,
            ssl=await self.get_ssl_context()
        )

    def _get_transaction_id(self, response: ClientResponse) -> str | None:
        """Return the BlueLink transaction ID from a command response."""
        for key in ("tmsTid", "transactionId", "Xid"):
            if key in response.headers:
                return response.headers[key]
        _LOGGER.warning(
            "Hyundai command response did not include a transaction ID: %s",
            dict(response.headers),
        )
        return None

    def _set_last_action_from_response(self, name: str, response: ClientResponse) -> None:
        """Track command transaction ID so refresh can wait for completion."""
        transaction_id = self._get_transaction_id(response)
        if transaction_id is None:
            self.last_action = None
            return
        self.last_action = {
            "name": name,
            "id": transaction_id,
            "started": time.monotonic(),
        }

    async def login(self):
        """Login to Hyundai BlueLink with username/password (PIN used for commands)."""
        _LOGGER.info("========== HYUNDAI LOGIN START ==========")
        _LOGGER.info("Hyundai login attempt for user: %s", self.username)
        _LOGGER.info("Using API host: %s", HYUNDAI_API_URL_HOST)
        _LOGGER.info("Login URL: %s", HYUNDAI_LOGIN_API_BASE + "oauth/token")

        url = HYUNDAI_LOGIN_API_BASE + "oauth/token"
        data = {"username": self.username, "password": self.password}

        headers = self._api_headers()
        _LOGGER.info("Request headers (sanitized): brandIndicator=%s, client_id=%s",
                    headers.get("brandIndicator"), headers.get("client_id"))

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body=data,
            headers=headers,
        )

        response_json = await response.json()
        _LOGGER.info("Hyundai login response status: %s", response.status)
        _LOGGER.info("Hyundai login response keys: %s", list(response_json.keys()))

        # Log specific fields for debugging
        if "access_token" in response_json:
            _LOGGER.info("Response contains access_token: YES (length: %d)", len(response_json.get("access_token", "")))
        else:
            _LOGGER.info("Response contains access_token: NO")

        if "errorCode" in response_json:
            _LOGGER.info("Response errorCode: %s", response_json.get("errorCode"))
            _LOGGER.info("Response errorMessage: %s", response_json.get("errorMessage"))

        # Check if we got an access token
        if response_json.get("access_token"):
            self.access_token = response_json["access_token"]
            self.refresh_token = response_json.get("refresh_token")

            # Parse token expiration time
            expires_in = response_json.get("expires_in")
            if expires_in:
                try:
                    expires_in_seconds = int(expires_in)
                    self.token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds)
                    _LOGGER.info("Token expires in %d seconds (at %s)", expires_in_seconds, self.token_expires_at)
                except (ValueError, TypeError):
                    _LOGGER.warning("Could not parse expires_in: %s, token expiration tracking disabled", expires_in)
                    self.token_expires_at = None
            else:
                _LOGGER.info("No expires_in in response, token expiration tracking disabled")
                self.token_expires_at = None

            _LOGGER.info("========== HYUNDAI LOGIN SUCCESS ==========")
            return

        # Login failed
        _LOGGER.error("========== HYUNDAI LOGIN FAILED ==========")
        _LOGGER.error("Response: %s", response_json)

        error_msg = response_json.get("errorMessage", response_json.get("message", "Unknown error"))

        # Check for PIN locked error
        if "PIN" in error_msg.upper() and "LOCKED" in error_msg.upper():
            raise PINLockedError(f"Hyundai PIN locked: {error_msg}")

        raise AuthError(f"Hyundai login failed: {error_msg}")

    async def get_vehicles(self):
        """Get list of vehicles for the account."""
        await self._ensure_token_valid()

        url = HYUNDAI_API_URL_BASE + "enrollment/details/" + self.username
        headers = self._get_authenticated_headers()

        response = await self._get_request_with_logging_and_errors_raised(
            url=url,
            headers=headers,
        )

        response_json = await response.json()
        _LOGGER.debug("Hyundai get_vehicles response: %s", response_json)

        self.vehicles = []
        for entry in response_json.get("enrolledVehicleDetails", []):
            vehicle_details = entry.get("vehicleDetails", {})
            vehicle = {
                "id": vehicle_details.get("regid"),
                "regid": vehicle_details.get("regid"),
                "vin": vehicle_details.get("vin"),
                "VIN": vehicle_details.get("vin"),
                "nickName": vehicle_details.get("nickName", ""),
                "modelCode": vehicle_details.get("modelCode", ""),
                "modelYear": vehicle_details.get("modelYear", ""),
                "evStatus": vehicle_details.get("evStatus", "N"),
                "generation": int(vehicle_details.get("vehicleGeneration", "2")),
                "enrollmentStatus": vehicle_details.get("enrollmentStatus", ""),
            }
            if vehicle.get("enrollmentStatus") != "CANCELLED":
                self.vehicles.append(vehicle)

        return self.vehicles

    async def find_vehicle(self, vehicle_id: str) -> dict:
        """Find a vehicle by ID."""
        if self.vehicles is None:
            await self.get_vehicles()
        if self.vehicles is None:
            raise ValueError("No vehicles found")
        for vehicle in self.vehicles:
            if vehicle.get("id") == vehicle_id or vehicle.get("regid") == vehicle_id:
                return vehicle
        raise ValueError(f"Vehicle {vehicle_id} not found")

    async def get_cached_vehicle_status(self, vehicle_id: str):
        """Get cached vehicle status from Hyundai API.

        Note: Hyundai returns data in a different format than Kia.
        We need to transform it to match our expected format.
        """
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)

        # Get vehicle status
        url = HYUNDAI_API_URL_BASE + "rcs/rvs/vehicleStatus"
        response = await self._get_request_with_logging_and_errors_raised(
            url=url,
            headers=headers,
        )
        response_json = await response.json()
        response_json = self._keep_newer_forced_status(vehicle_id, response_json)
        _LOGGER.debug("Hyundai vehicle status response: %s", response_json)

        # Get vehicle details for additional info
        details_url = HYUNDAI_API_URL_BASE + "enrollment/details/" + self.username
        details_response = await self._get_request_with_logging_and_errors_raised(
            url=details_url,
            headers=self._get_authenticated_headers(),
        )
        details_json = await details_response.json()

        # Find this vehicle's details
        vehicle_details = {}
        seat_configs = []
        for entry in details_json.get("enrolledVehicleDetails", []):
            if entry.get("vehicleDetails", {}).get("regid") == vehicle_id:
                vehicle_details = entry.get("vehicleDetails", {})
                seat_configs = vehicle_details.get("seatConfigurations", {}).get("seatConfigs", [])
                break

        # Parse seat configurations from API
        # seatLocationID: 1=driver, 2=passenger, 3=rear left, 4=rear right
        seat_config_map = {}
        has_heated_seats = False
        has_ventilated_seats = False
        seat_level_mapping = None
        for seat in seat_configs:
            location_id = seat.get("seatLocationID", "")
            heat_capable = seat.get("heatingCapable", "NO") == "YES"
            vent_capable = seat.get("ventCapable", "NO") == "YES"
            if heat_capable:
                has_heated_seats = True
            if vent_capable:
                has_ventilated_seats = True
            # Determine heatVentType: 0=none, 1=heat only, 2=vent only, 3=heat+vent
            if heat_capable and vent_capable:
                heat_vent_type = 3
            elif heat_capable:
                heat_vent_type = 1
            elif vent_capable:
                heat_vent_type = 2
            else:
                heat_vent_type = 0
            # Parse supported levels from API
            levels_str = seat.get("supportedLevels", "")
            levels_list = [x.strip() for x in levels_str.split(",") if x.strip()]
            # Levels per mode: leave out Off, and split the rest if the seat heats and cools
            heat_vent_step = (len(levels_list) - 1) // (2 if heat_vent_type == 3 else 1) if levels_list else 0
            seat_config_map[location_id] = {"heatVentType": heat_vent_type, "heatVentStep": heat_vent_step}

            # Parse and cache the seat level mapping from first seat with levels
            if seat_level_mapping is None and levels_str:
                seat_level_mapping = _parse_supported_levels(levels_str)

        # Store mapping for this vehicle
        if seat_level_mapping:
            _seat_level_mappings[vehicle_id] = seat_level_mapping
            _LOGGER.info("Hyundai seat level mapping from API for %s: %s", vehicle_id, seat_level_mapping)

        _LOGGER.debug("Hyundai seat configurations from API: %s", seat_config_map)

        # Parse vehicle capabilities from API
        steering_wheel_heat_capable = vehicle_details.get("steeringWheelHeatCapable", "NO") == "YES"
        side_mirror_heat_capable = vehicle_details.get("sideMirrorHeatCapable", "NO") == "YES"
        rear_window_heat_capable = vehicle_details.get("rearWindowHeatCapable", "NO") == "YES"
        fatc_available = vehicle_details.get("fatcAvailable", "N") == "Y"  # Remote climate/start
        bluelink_enabled = vehicle_details.get("bluelinkEnabled", False)

        _LOGGER.debug(
            "Hyundai vehicle capabilities: steering_heat=%s, mirror_heat=%s, rear_window=%s, fatc=%s, bluelink=%s",
            steering_wheel_heat_capable, side_mirror_heat_capable, rear_window_heat_capable,
            fatc_available, bluelink_enabled
        )

        # Transform Hyundai response to match Kia format for compatibility
        vehicle_status = response_json.get("vehicleStatus", {})

        # Build a response structure that matches what our coordinator expects
        transformed = {
            "vinKey": vehicle.get("vin"),
            "vehicleConfig": {
                "engineType": vehicle.get("evStatus", "N"),
                "vehicleDetail": {
                    "vehicle": {
                        "vin": vehicle.get("vin"),
                        "trim": {
                            "modelYear": vehicle_details.get("modelYear", ""),
                            "modelName": vehicle_details.get("modelCode", ""),
                        },
                        "mileage": str(vehicle_details.get("odometer", "0")),
                        "fuelType": 4 if vehicle.get("evStatus") == "E" else 1,
                    },
                },
                "vehicleFeature": {
                    "remoteFeature": {
                        "lock": "1" if bluelink_enabled else "0",
                        "unlock": "1" if bluelink_enabled else "0",
                        "start": "3" if fatc_available else "0",
                        "stop": "1" if fatc_available else "0",
                        "heatedSteeringWheel": "1" if steering_wheel_heat_capable else "0",
                        "heatedSideMirror": "1" if side_mirror_heat_capable else "0",
                        "heatedRearWindow": "1" if rear_window_heat_capable else "0",
                        "heatedSeat": "1" if has_heated_seats else "0",
                        "ventSeat": "1" if has_ventilated_seats else "0",
                        "steeringWheelStepLevel": "1",  # Hyundai typically has on/off only
                    },
                },
                "heatVentSeat": {
                    "driverSeat": seat_config_map.get("1", {"heatVentType": 0, "heatVentStep": 0}),
                    "passengerSeat": seat_config_map.get("2", {"heatVentType": 0, "heatVentStep": 0}),
                    "rearLeftSeat": seat_config_map.get("3", {"heatVentType": 0, "heatVentStep": 0}),
                    "rearRightSeat": seat_config_map.get("4", {"heatVentType": 0, "heatVentStep": 0}),
                },
            },
            "lastVehicleInfo": {
                "vehicleNickName": vehicle.get("nickName", "Hyundai Vehicle"),
                "vehicleStatusRpt": {
                    "vehicleStatus": {
                        "climate": {
                            "airCtrl": vehicle_status.get("airCtrlOn", False),
                            "defrost": vehicle_status.get("defrost", False),
                            "airTemp": {
                                "value": str(vehicle_status.get("airTemp", {}).get("value", "72")),
                                "unit": 1,
                            },
                            "heatingAccessory": {
                                "steeringWheel": 1 if vehicle_status.get("steerWheelHeat") else 0,
                                "sideMirror": 1 if vehicle_status.get("sideMirrorHeat") else 0,
                                "rearWindow": 1 if vehicle_status.get("sideBackWindowHeat") else 0,
                            },
                            "heatVentSeat": seat_status_from_bluelink(vehicle_status),
                        },
                        "engine": vehicle_status.get("engine", False),
                        "doorLock": vehicle_status.get("doorLock", True),
                        "doorStatus": {
                            "frontLeft": 1 if vehicle_status.get("doorOpen", {}).get("frontLeft") else 0,
                            "frontRight": 1 if vehicle_status.get("doorOpen", {}).get("frontRight") else 0,
                            "backLeft": 1 if vehicle_status.get("doorOpen", {}).get("backLeft") else 0,
                            "backRight": 1 if vehicle_status.get("doorOpen", {}).get("backRight") else 0,
                            "trunk": 1 if vehicle_status.get("trunkOpen") else 0,
                            "hood": 1 if vehicle_status.get("hoodOpen") else 0,
                        },
                        "lowFuelLight": vehicle_status.get("lowFuelLight", False),
                        "fuelLevel": vehicle_status.get("fuelLevel"),
                        "distanceToEmpty": {
                            "value": vehicle_status.get("dte", {}).get("value") if vehicle_status.get("dte") else None,
                            "unit": vehicle_status.get("dte", {}).get("unit", 3) if vehicle_status.get("dte") else None,
                        },
                        "ign3": vehicle_status.get("ign3", False),
                        "transCond": vehicle_status.get("transCond", True),
                        "dateTime": {
                            "utc": vehicle_status.get("dateTime", "").replace("-", "").replace("T", "").replace(":", "").replace("Z", ""),
                        },
                        "batteryStatus": {
                            "stateOfCharge": vehicle_status.get("battery", {}).get("batSoc", 0),
                        },
                    },
                },
            },
        }

        tire_pressure = tire_pressure_from_bluelink_lamps(vehicle_status)
        if tire_pressure is not None:
            transformed["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]["tirePressure"] = tire_pressure
        transformed["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"].update(
            extra_status_from_bluelink(vehicle_status)
        )

        # Add EV-specific data if applicable (EV "E" or PHEV "P")
        if vehicle.get("evStatus") in ("E", "P") and vehicle_status.get("evStatus"):
            ev_status = vehicle_status.get("evStatus", {})
            transformed["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]["evStatus"] = (
                ev_status_from_bluelink(ev_status)
            )

        # Add location if available
        location = vehicle_status.get("vehicleLocation")
        if location and location.get("coord"):
            transformed["lastVehicleInfo"]["location"] = {
                "coord": location.get("coord", {}),
                "head": location.get("head", 0),
                "speed": location.get("speed", {}),
            }

        return transformed

    async def request_vehicle_data_sync(self, vehicle_id: str):
        """Request fresh vehicle data sync."""
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)
        headers["REFRESH"] = "true"

        url = HYUNDAI_API_URL_BASE + "rcs/rvs/vehicleStatus"
        response = await self._get_request_with_logging_and_errors_raised(
            url=url,
            headers=headers,
        )
        response_json = await response.json()
        vehicle_status = response_json.get("vehicleStatus")
        if isinstance(vehicle_status, dict):
            self._forced_vehicle_status[vehicle_id] = vehicle_status

    def _keep_newer_forced_status(self, vehicle_id: str, response_json: dict) -> dict:
        """Use the wake-up status when the cached status is older."""
        forced = self._forced_vehicle_status.get(vehicle_id)
        cached = response_json.get("vehicleStatus")
        if not isinstance(forced, dict) or not isinstance(cached, dict):
            return response_json

        forced_time = str(forced.get("dateTime", ""))
        cached_time = str(cached.get("dateTime", ""))
        forced_compact = forced_time.replace("-", "").replace("T", "").replace(":", "").replace("Z", "")
        cached_compact = cached_time.replace("-", "").replace("T", "").replace(":", "").replace("Z", "")
        if len(forced_compact) >= 14 and len(cached_compact) >= 14 and cached_compact[:14] < forced_compact[:14]:
            _LOGGER.warning(
                "Hyundai cached status for %s is older than the wake-up status; keeping the wake-up reading",
                vehicle_id,
            )
            kept = dict(response_json)
            kept["vehicleStatus"] = forced
            return kept

        if len(cached_compact) >= 14 and len(forced_compact) >= 14 and cached_compact[:14] >= forced_compact[:14]:
            self._forced_vehicle_status.pop(vehicle_id, None)
        return response_json

    async def lock(self, vehicle_id: str):
        """Lock the vehicle."""
        _LOGGER.info("===== HYUNDAI LOCK CALLED =====")
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)

        url = HYUNDAI_API_URL_BASE + "rcs/rdo/off"
        _LOGGER.debug("Hyundai lock URL: %s", url)
        _LOGGER.debug("Hyundai lock headers: %s", {k: v for k, v in headers.items() if k.lower() not in ['accesstoken', 'bluelinkservicepin']})

        # BlueLink API expects empty body for lock/unlock
        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body={},
            headers=headers,
        )
        _LOGGER.debug("Hyundai lock response: %s", await response.text())
        self._set_last_action_from_response("lock", response)

    async def unlock(self, vehicle_id: str):
        """Unlock the vehicle."""
        _LOGGER.info("===== HYUNDAI UNLOCK CALLED =====")
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)

        url = HYUNDAI_API_URL_BASE + "rcs/rdo/on"
        _LOGGER.debug("Hyundai unlock URL: %s", url)
        _LOGGER.debug("Hyundai unlock headers: %s", {k: v for k, v in headers.items() if k.lower() not in ['accesstoken', 'bluelinkservicepin']})

        # BlueLink API expects empty body for lock/unlock
        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body={},
            headers=headers,
        )
        _LOGGER.debug("Hyundai unlock response: %s", await response.text())
        self._set_last_action_from_response("unlock", response)

    async def start_climate(
            self,
            vehicle_id: str,
            set_temp: int,
            defrost: bool,
            climate: bool,
            heating: bool,
            steering_wheel_heat: int | None = None,
            duration: int | None = None,
            driver_seat: SeatSettings | None = None,
            passenger_seat: SeatSettings | None = None,
            left_rear_seat: SeatSettings | None = None,
            right_rear_seat: SeatSettings | None = None,
    ):
        """Start climate control."""
        _LOGGER.info("===== HYUNDAI START_CLIMATE CALLED =====")
        _LOGGER.info(
            "start_climate params: temp=%s, defrost=%s, climate=%s, heating=%s, steering_wheel=%s, duration=%s",
            set_temp, defrost, climate, heating, steering_wheel_heat, duration
        )

        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)

        is_ev = vehicle.get("evStatus") == "E"
        generation = vehicle.get("generation", 2)

        if is_ev:
            url = HYUNDAI_API_URL_BASE + "evc/fatc/start"
        else:
            url = HYUNDAI_API_URL_BASE + "rcs/rsc/start"

        # Build climate request data
        # Calculate heating1 value from steering wheel and heating settings
        heating1_value = _get_heating1_value(steering_wheel_heat, heating)
        _LOGGER.debug("Hyundai heating1 value: %s (steering_wheel=%s, heating=%s)",
                      heating1_value, steering_wheel_heat, heating)

        if is_ev:
            data = {
                "airCtrl": int(climate),
                "airTemp": {"value": str(set_temp), "unit": 1},
                "defrost": defrost,
                "heating1": heating1_value,
            }
            # Generation 3+ vehicles support seat heater and duration
            if generation >= 3:
                if duration is not None:
                    data["igniOnDuration"] = duration
                data["seatHeaterVentInfo"] = {
                    "drvSeatHeatState": _seat_settings_hyundai(driver_seat, vehicle_id),
                    "astSeatHeatState": _seat_settings_hyundai(passenger_seat, vehicle_id),
                    "rlSeatHeatState": _seat_settings_hyundai(left_rear_seat, vehicle_id),
                    "rrSeatHeatState": _seat_settings_hyundai(right_rear_seat, vehicle_id),
                }
        else:
            # ICE vehicle
            data = {
                "Ims": 0,
                "airCtrl": int(climate),
                "airTemp": {"unit": 1, "value": set_temp},
                "defrost": defrost,
                "heating1": heating1_value,
                "igniOnDuration": duration if duration is not None else 10,
                "seatHeaterVentInfo": {
                    "drvSeatHeatState": _seat_settings_hyundai(driver_seat, vehicle_id),
                    "astSeatHeatState": _seat_settings_hyundai(passenger_seat, vehicle_id),
                    "rlSeatHeatState": _seat_settings_hyundai(left_rear_seat, vehicle_id),
                    "rrSeatHeatState": _seat_settings_hyundai(right_rear_seat, vehicle_id),
                },
                "username": self.username,
                "vin": vehicle.get("vin"),
            }

        _LOGGER.debug("Hyundai start_climate data: %s", data)

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body=data,
            headers=headers,
        )
        _LOGGER.debug("Hyundai start_climate response: %s", await response.text())
        self._set_last_action_from_response("start_climate", response)

    async def stop_climate(self, vehicle_id: str):
        """Stop climate control."""
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)

        is_ev = vehicle.get("evStatus") == "E"

        if is_ev:
            url = HYUNDAI_API_URL_BASE + "evc/fatc/stop"
        else:
            url = HYUNDAI_API_URL_BASE + "rcs/rsc/stop"

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body={},
            headers=headers,
        )
        _LOGGER.debug("Hyundai stop_climate response: %s", await response.text())
        self._set_last_action_from_response("stop_climate", response)

    async def start_charge(self, vehicle_id: str):
        """Start charging (EV only)."""
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        if vehicle.get("evStatus") != "E":
            _LOGGER.warning("start_charge called on non-EV vehicle")
            return

        headers = self._get_vehicle_headers(vehicle)
        url = HYUNDAI_API_URL_BASE + "evc/charge/start"

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body={},
            headers=headers,
        )
        _LOGGER.debug("Hyundai start_charge response: %s", await response.text())
        self._set_last_action_from_response("start_charge", response)

    async def stop_charge(self, vehicle_id: str):
        """Stop charging (EV only)."""
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        if vehicle.get("evStatus") != "E":
            _LOGGER.warning("stop_charge called on non-EV vehicle")
            return

        headers = self._get_vehicle_headers(vehicle)
        url = HYUNDAI_API_URL_BASE + "evc/charge/stop"

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body={},
            headers=headers,
        )
        _LOGGER.debug("Hyundai stop_charge response: %s", await response.text())
        self._set_last_action_from_response("stop_charge", response)

    async def set_charge_limits(
            self,
            vehicle_id: str,
            ac_limit: int,
            dc_limit: int,
    ):
        """Set charge limits (EV only)."""
        await self._ensure_token_valid()

        vehicle = await self.find_vehicle(vehicle_id)
        if vehicle.get("evStatus") != "E":
            _LOGGER.warning("set_charge_limits called on non-EV vehicle")
            return

        headers = self._get_vehicle_headers(vehicle)
        url = HYUNDAI_API_URL_BASE + "evc/charge/targetsoc/set"

        data = {
            "targetSOClist": [
                {"plugType": 0, "targetSOClevel": int(dc_limit)},
                {"plugType": 1, "targetSOClevel": int(ac_limit)},
            ]
        }

        response = await self._post_request_with_logging_and_errors_raised(
            url=url,
            json_body=data,
            headers=headers,
        )
        _LOGGER.debug("Hyundai set_charge_limits response: %s", await response.text())
        self._set_last_action_from_response("set_charge_limits", response)

    async def check_last_action_finished(self, vehicle_id: str) -> bool:
        """Check whether the last tracked Hyundai command has completed."""
        if self.last_action is None:
            return True

        # Another vehicle on the account can clear last_action while we wait.
        action = self.last_action
        action_id = action.get("id")
        if not action_id:
            self.last_action = None
            return True

        await self._ensure_token_valid()
        vehicle = await self.find_vehicle(vehicle_id)
        headers = self._get_vehicle_headers(vehicle)
        headers["tid"] = action_id
        headers["login_id"] = self.username
        headers["service_type"] = "REMOTE_POLL"

        url = HYUNDAI_API_URL_BASE + "rmt/getRunningStatus"
        try:
            response = await self._get_request_with_logging_and_errors_raised(
                url=url,
                headers=headers,
            )
        except Exception as err:
            _LOGGER.debug(
                "Hyundai action status check failed for %s; clearing tracked action: %s",
                self.last_action.get("name"),
                err,
            )
            self.last_action = None
            return True
        try:
            response_json = await response.json()
        except Exception:
            _LOGGER.debug(
                "Hyundai action status returned no JSON for %s; clearing tracked action",
                self.last_action.get("name"),
            )
            self.last_action = None
            return True

        status = str(response_json.get("status", "")).upper()
        _LOGGER.debug("Hyundai action status for %s: %s", action_id, status)
        if status == "PENDING":
            if time.monotonic() - action["started"] < BLUELINK_ACTION_TIMEOUT:
                return False
            _LOGGER.warning(
                "Hyundai command %s is still pending after %s seconds; no longer waiting for it",
                action["name"],
                BLUELINK_ACTION_TIMEOUT,
            )

        self.last_action = None
        return True
