import json
import logging
from collections.abc import Mapping

from .const import SENSITIVE_FIELD_NAMES

_LOGGER = logging.getLogger(__name__)


# Keys are compared in lower case, so "blueLinkServicePin" matches whatever
# case the API or a header uses.
_SENSITIVE_FIELD_NAMES_LOWER = frozenset(name.lower() for name in SENSITIVE_FIELD_NAMES)


def clean_dictionary_for_logging(dictionary: Mapping | None) -> dict[str, any]:
    if not dictionary:
        return {}
    if not isinstance(dictionary, dict):
        dictionary = dict(dictionary)
    mutable_dictionary = dictionary.copy()
    for key in dictionary:
        if str(key).lower() in _SENSITIVE_FIELD_NAMES_LOWER:
            mutable_dictionary[key] = "***"
        elif isinstance(mutable_dictionary[key], Mapping):
            mutable_dictionary[key] = clean_dictionary_for_logging(
                mutable_dictionary[key]
            )
        elif isinstance(mutable_dictionary[key], list):
            new_array = []
            for item in mutable_dictionary[key]:
                if isinstance(item, Mapping):
                    new_array.append(clean_dictionary_for_logging(item))
                else:
                    new_array.append(item)
            mutable_dictionary[key] = new_array

    return mutable_dictionary


def clean_response_text_for_logging(response_text: str | None) -> dict[str, any] | list | str:
    """Mask a raw response body. A body that is not JSON is left out."""
    if response_text is None:
        return "<0 characters, not JSON>"
    try:
        body = json.loads(response_text)
    except (TypeError, ValueError):
        body = None
    if isinstance(body, dict):
        return clean_dictionary_for_logging(body)
    if isinstance(body, list):
        return [
            clean_dictionary_for_logging(item) if isinstance(item, Mapping) else item
            for item in body
        ]
    return f"<{len(response_text)} characters, not JSON>"


def clean_url_for_logging(url: str) -> str:
    """Mask the account username that BlueLink puts in enrollment URLs."""
    marker = "/enrollment/details/"
    if marker not in url:
        return url
    prefix, _, rest = url.partition(marker)
    username, slash, remainder = rest.partition("/")
    if not username:
        return url
    return f"{prefix}{marker}***{slash}{remainder}"


# BlueLink seat code -> Kia (heatVentType, heatVentLevel)
BLUELINK_SEAT_STATES = {
    0: (0, 1),  # off
    2: (0, 1),  # off
    3: (2, 2),  # low cool
    4: (2, 3),  # medium cool
    5: (2, 4),  # high cool
    6: (1, 2),  # low heat
    7: (1, 3),  # medium heat
    8: (1, 4),  # high heat
}


def seat_status_from_bluelink(vehicle_status: dict) -> dict:
    """Turn the BlueLink seatHeaterVentInfo block into the Kia heatVentSeat shape.

    Seats the car does not report are left out. An unknown code becomes
    (None, None), so the seat shows as unavailable rather than off.
    """
    seats = vehicle_status.get("seatHeaterVentInfo")
    if not isinstance(seats, dict):
        return {}
    keys = {
        "driverSeat": "drvSeatHeatState",
        "passengerSeat": "astSeatHeatState",
        "rearLeftSeat": "rlSeatHeatState",
        "rearRightSeat": "rrSeatHeatState",
    }
    status = {}
    for seat, key in keys.items():
        if seats.get(key) is None:
            continue
        vent_type, level = BLUELINK_SEAT_STATES.get(seats[key], (None, None))
        status[seat] = {"heatVentType": vent_type, "heatVentLevel": level}
    return status


def tire_pressure_from_bluelink_lamps(vehicle_status: dict) -> dict | None:
    """Turn the BlueLink tirePressureLamp block into the Kia tirePressure shape.

    Hyundai and Genesis report the warning lamps as 0/1 under
    tirePressureLamp. Returns None when the car does not report them, so no
    tire entities are created for it.
    """
    lamps = vehicle_status.get("tirePressureLamp")
    if not isinstance(lamps, dict):
        return None
    wheels = {
        "all": "tirePressureWarningLampAll",
        "frontLeft": "tirePressureWarningLampFrontLeft",
        "frontRight": "tirePressureWarningLampFrontRight",
        "rearLeft": "tirePressureWarningLampRearLeft",
        "rearRight": "tirePressureWarningLampRearRight",
    }
    return {
        wheel: 1 if lamps[lamp] else 0
        for wheel, lamp in wheels.items()
        if lamps.get(lamp) is not None
    } or None


# TPMS "no reading" sentinel. BlueLink reports it for every wheel until the
# sensors have reported (e.g. car parked since startup).
TIRE_PRESSURE_NO_READING = 255


def tire_pressure_psi_from_bluelink(vehicle_status: dict) -> dict | None:
    """Return per-wheel tire pressure readings (PSI) from a BlueLink status.

    Hyundai and Genesis report PSI under tirePressure.tirePressure<Wheel>.
    A wheel the car reports with the no-reading sentinel is kept as None so its
    entity exists but shows unknown. Returns None when the car reports no
    tirePressure block, so no reading entities are created for it.
    """
    block = vehicle_status.get("tirePressure")
    if not isinstance(block, dict):
        return None
    wheels = {
        "frontLeft": "tirePressureFrontLeft",
        "frontRight": "tirePressureFrontRight",
        "rearLeft": "tirePressureRearLeft",
        "rearRight": "tirePressureRearRight",
    }
    readings: dict[str, float | None] = {}
    for wheel, key in wheels.items():
        if key not in block:
            continue
        try:
            value = float(block[key])
        except (TypeError, ValueError):
            value = None
        if value == TIRE_PRESSURE_NO_READING:
            value = None
        readings[wheel] = value
    return readings or None


def windows_open_from_bluelink(vehicle_status: dict) -> dict | None:
    """Return per-window open state (1/0) from a BlueLink status.

    A vented window reports <window>=0 with <xx>OpenLevel>0, so either field
    being set counts as open. Windows the car does not report are left out.
    """
    block = vehicle_status.get("windowOpen")
    if not isinstance(block, dict):
        return None
    windows = {
        "frontLeft": ("frontLeft", "flOpenLevel"),
        "frontRight": ("frontRight", "frOpenLevel"),
        "backLeft": ("backLeft", "blOpenLevel"),
        "backRight": ("backRight", "brOpenLevel"),
    }
    states: dict[str, int] = {}
    for window, (open_key, level_key) in windows.items():
        is_open = block.get(open_key)
        open_level = block.get(level_key)
        if is_open is None and open_level is None:
            continue
        states[window] = 1 if (is_open or open_level) else 0
    return states or None


def charge_minutes_from_bluelink(ev_status: dict) -> dict:
    """Return estimated charge times (minutes) from evStatus.remainTime2.

    atc is the current session; etc1/etc2/etc3 are the estimates for DC fast,
    portable (Level 1) and station (Level 2) charging. All are treated as
    minutes, as hyundai_kia_connect_api does.
    """
    remain = ev_status.get("remainTime2")
    if not isinstance(remain, dict):
        return {}
    keys = {"current": "atc", "fast": "etc1", "portable": "etc2", "station": "etc3"}
    minutes: dict[str, int] = {}
    for name, key in keys.items():
        entry = remain.get(key)
        if not isinstance(entry, dict) or entry.get("value") is None:
            continue
        try:
            minutes[name] = int(entry["value"])
        except (TypeError, ValueError):
            continue
    return minutes


def extra_status_from_bluelink(vehicle_status: dict) -> dict:
    """Return the BlueLink status fields that have no Kia-format equivalent.

    Keys are only present when the car reports them, so entities are only
    created for cars that have the data.
    """
    extra: dict = {}
    tire_psi = tire_pressure_psi_from_bluelink(vehicle_status)
    if tire_psi is not None:
        extra["tirePressurePsi"] = tire_psi
    windows = windows_open_from_bluelink(vehicle_status)
    if windows is not None:
        extra["windowsOpen"] = windows
    for target, source in (
        ("washerFluidLow", "washerFluidStatus"),
        ("brakeFluidWarning", "breakOilStatus"),  # sic: the API's spelling
        ("smartKeyBatteryLow", "smartKeyBatteryWarning"),
    ):
        if vehicle_status.get(source) is not None:
            extra[target] = 1 if vehicle_status[source] else 0
    return extra


def ev_status_from_bluelink(ev_status: dict) -> dict:
    """Map a BlueLink evStatus block to the Kia-format evStatus the coordinator reads."""
    minutes = charge_minutes_from_bluelink(ev_status)
    remain_charge_time = []
    if "current" in minutes:
        # Kia format: remainChargeTime[0].timeInterval.value
        remain_charge_time.append({"timeInterval": {"value": minutes["current"]}})
    return {
        "batteryCharge": ev_status.get("batteryCharge", False),
        "batteryStatus": ev_status.get("batteryStatus", 0),
        "batteryPlugin": ev_status.get("batteryPlugin", 0),
        "batteryPrecondition": ev_status.get("batteryPrecondition"),
        "drvDistance": ev_status.get("drvDistance", []),
        "remainChargeTime": remain_charge_time,
        "estimatedChargeMinutes": {k: v for k, v in minutes.items() if k != "current"},
        "targetSOC": ev_status.get("reservChargeInfos", {}).get("targetSOClist", []),
    }
