import logging

from .const import SENSITIVE_FIELD_NAMES

_LOGGER = logging.getLogger(__name__)


# Keys are compared in lower case, so "blueLinkServicePin" matches whatever
# case the API or a header uses.
_SENSITIVE_FIELD_NAMES_LOWER = frozenset(name.lower() for name in SENSITIVE_FIELD_NAMES)


def clean_dictionary_for_logging(dictionary: dict[str, any]) -> dict[str, any]:
    mutable_dictionary = dictionary.copy()
    for key in dictionary:
        if key.lower() in _SENSITIVE_FIELD_NAMES_LOWER:
            mutable_dictionary[key] = "***"
        if type(mutable_dictionary[key]) is dict:
            mutable_dictionary[key] = clean_dictionary_for_logging(
                mutable_dictionary[key].copy()
            )
        if type(mutable_dictionary[key]) is list:
            new_array = []
            for item in mutable_dictionary[key]:
                if type(item) is dict:
                    new_array.append(clean_dictionary_for_logging(item.copy()))
                else:
                    new_array.append(item)
            mutable_dictionary[key] = new_array

    return mutable_dictionary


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
