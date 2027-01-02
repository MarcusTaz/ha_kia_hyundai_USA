"""Constants for the Kia Hyundai API."""

from enum import Enum

SENSITIVE_FIELD_NAMES = [
    "username",
    "password",
    "userid",
    "userId",
    "vin",
    "VIN",
    "sid",
    "vinkey",
    "vinKey",
    "vehicleKey",
    "key",
    "lat",
    "lon",
    "latitude",
    "longitude",
    "blueLinkServicePin",
    "accessToken",
    "access_token",
    "refresh_token",
    "refreshToken",
    "rmtoken",
    "otpkey",
    "otpKey",
    "otp",
    "otp_code",
    "pin",
    "email",
    "phone",
    "set-cookie",
    "cookie",
    "authorization",
    "login_id",
    "APPCLOUD-VIN",
    "clientSecret",
    "xid",
    "deviceid",
    "deviceKey",
    "device_id",
]

# Kia USA API (iOS app headers)
API_URL_HOST = "api.owners.kia.com"
API_URL_BASE = "https://" + API_URL_HOST + "/apigw/v1/"

# Hyundai USA API (BlueLink)
HYUNDAI_API_URL_HOST = "api.telematics.hyundaiusa.com"
HYUNDAI_LOGIN_API_BASE = "https://" + HYUNDAI_API_URL_HOST + "/v2/ac/"
HYUNDAI_API_URL_BASE = "https://" + HYUNDAI_API_URL_HOST + "/ac/v2/"

# Genesis USA API (uses Hyundai infrastructure with different brand indicator)
GENESIS_API_URL_HOST = "api.telematics.hyundaiusa.com"
GENESIS_LOGIN_API_BASE = "https://" + GENESIS_API_URL_HOST + "/v2/ac/"
GENESIS_API_URL_BASE = "https://" + GENESIS_API_URL_HOST + "/ac/v2/"

# Seconds to wait for a BlueLink command before refreshing anyway
BLUELINK_ACTION_TIMEOUT = 120


class SeatSettings(Enum):
    """Class to hold seat settings."""

    NONE = 0
    HeatHigh = 6
    HeatMedium = 5
    HeatLow = 4
    CoolHigh = 3
    CoolMedium = 2
    CoolLow = 1


# SeatSettings value -> seat code in BlueLink climate commands
BLUELINK_SEAT_CODES = {
    0: 2,  # Off
    1: 3,  # CoolLow
    2: 4,  # CoolMedium
    3: 5,  # CoolHigh
    4: 6,  # HeatLow
    5: 7,  # HeatMedium
    6: 8,  # HeatHigh
}
