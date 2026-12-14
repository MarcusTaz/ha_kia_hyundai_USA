"""Hyundai/Genesis status fields with no Kia-format equivalent reach the coordinator.

The status payload is a trimmed copy of a real 2025 IONIQ 5 (US) response,
with identifiers replaced.
"""

from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone

from test_genesis_polling import API_ROOT, _JsonResponse, _load_module

_load_module(
    "ha_kia_hyundai.kia_hyundai_api.us_hyundai",
    API_ROOT / "us_hyundai.py",
)
UsHyundai = sys.modules["ha_kia_hyundai.kia_hyundai_api.us_hyundai"].UsHyundai

IONIQ5_STATUS = {
    "vehicleStatus": {
        "dateTime": "20261212131559",
        "airCtrlOn": False,
        "engine": False,
        "doorLock": True,
        "doorOpen": {"frontLeft": 0, "frontRight": 0, "backLeft": 0, "backRight": 0},
        "trunkOpen": False,
        "airTemp": {"unit": 1, "value": "OFF", "hvacTempType": 1},
        "defrost": False,
        "lowFuelLight": False,
        "hoodOpen": False,
        "steerWheelHeat": 0,
        "sideBackWindowHeat": 0,
        "dte": {"unit": 3, "value": 279},
        "tirePressureLamp": {
            "tirePressureWarningLampAll": 0,
            "tirePressureWarningLampFrontLeft": 0,
            "tirePressureWarningLampFrontRight": 0,
            "tirePressureWarningLampRearLeft": 0,
            "tirePressureWarningLampRearRight": 0,
        },
        "tirePressure": {
            "tirePressureFrontLeft": 39,
            "datetimeFrontLeft": "2026-12-07T02:33:42Z",
            "tirePressureFrontRight": 38,
            "datetimeFrontRight": "2026-12-07T02:33:42Z",
            "tirePressureRearLeft": 39,
            "datetimeRearLeft": "2026-12-07T02:33:42Z",
            "tirePressureRearRight": 39,
            "datetimeRearRight": "2026-12-07T02:33:42Z",
        },
        "battery": {"batSoc": 76, "batState": 0},
        "windowOpen": {
            "frontLeft": 0, "frontRight": 0, "backLeft": 0, "backRight": 0,
            "flOpenLevel": 0, "frOpenLevel": 0, "blOpenLevel": 0, "brOpenLevel": 0,
        },
        "smartKeyBatteryWarning": False,
        "fuelLevel": 0,
        "washerFluidStatus": False,
        "breakOilStatus": False,
        "evStatus": {
            "batteryCharge": False,
            "batteryPlugin": 0,
            "batteryPrecondition": False,
            "batteryStatus": 78,
            "remainTime2": {
                "etc1": {"value": 3, "unit": 1},
                "etc2": {"value": 80, "unit": 1},
                "etc3": {"value": 8, "unit": 0},
                "atc": {"value": 0, "unit": 1},
            },
            "drvDistance": [
                {"rangeByFuel": {"evModeRange": {"unit": 3, "value": 279},
                                 "totalAvailableRange": {"unit": 3, "value": 279}},
                 "type": 0}
            ],
            "reservChargeInfos": {
                "targetSOClist": [
                    {"plugType": 0, "targetSOClevel": 80},
                    {"plugType": 1, "targetSOClevel": 80},
                ]
            },
        },
    }
}

ENROLLMENT = {
    "enrolledVehicleDetails": [
        {
            "vehicleDetails": {
                "regid": "reg1",
                "modelYear": "2025",
                "modelCode": "IONIQ 5",
                "odometer": 4061,
                "seatConfigurations": {"seatConfigs": []},
                "steeringWheelHeatCapable": "YES",
                "sideMirrorHeatCapable": "YES",
                "rearWindowHeatCapable": "YES",
                "fatcAvailable": "Y",
                "bluelinkEnabled": True,
            }
        }
    ]
}


def _ready_api() -> UsHyundai:
    api = UsHyundai(
        username="user@example.com",
        password="secret",
        pin="1234",
        client_session=object(),
    )
    api.access_token = "token"
    api.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    api.vehicles = [
        {
            "id": "reg1",
            "regid": "reg1",
            "vin": "KMTTESTVIN0000001",
            "nickName": "IONIQ 5",
            "generation": "3",
            "evStatus": "E",
        }
    ]
    return api


class HyundaiStatusFieldTests(unittest.IsolatedAsyncioTestCase):
    async def _status(self, mutate=None) -> dict:
        payload = copy.deepcopy(IONIQ5_STATUS)
        if mutate is not None:
            mutate(payload["vehicleStatus"])
        api = _ready_api()

        async def fake_get(url, headers=None):
            if url.endswith("rcs/rvs/vehicleStatus"):
                return _JsonResponse(payload)
            return _JsonResponse(ENROLLMENT)

        api._get_request_with_logging_and_errors_raised = fake_get
        data = await api.get_cached_vehicle_status("reg1")
        return data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]

    async def test_tire_pressure_readings_are_passed_through(self):
        status = await self._status()

        self.assertEqual(status["tirePressurePsi"], {
            "frontLeft": 39.0, "frontRight": 38.0, "rearLeft": 39.0, "rearRight": 39.0,
        })
        # The warning lamps keep their own key.
        self.assertEqual(status["tirePressure"]["all"], 0)

    async def test_no_reading_sentinel_becomes_none(self):
        def mutate(vs):
            vs["tirePressure"]["tirePressureRearRight"] = 255

        status = await self._status(mutate)

        self.assertIn("rearRight", status["tirePressurePsi"])
        self.assertIsNone(status["tirePressurePsi"]["rearRight"])

    async def test_windows_closed(self):
        status = await self._status()

        self.assertEqual(status["windowsOpen"], {
            "frontLeft": 0, "frontRight": 0, "backLeft": 0, "backRight": 0,
        })

    async def test_vented_window_counts_as_open(self):
        def mutate(vs):
            vs["windowOpen"]["frOpenLevel"] = 1

        status = await self._status(mutate)

        self.assertEqual(status["windowsOpen"]["frontRight"], 1)
        self.assertEqual(status["windowsOpen"]["frontLeft"], 0)

    async def test_warning_fields_are_passed_through(self):
        def mutate(vs):
            vs["washerFluidStatus"] = True

        status = await self._status(mutate)

        self.assertEqual(status["washerFluidLow"], 1)
        self.assertEqual(status["brakeFluidWarning"], 0)
        self.assertEqual(status["smartKeyBatteryLow"], 0)

    async def test_charge_times_use_the_kia_shape_and_extra_estimates(self):
        status = await self._status()
        ev = status["evStatus"]

        self.assertEqual(ev["remainChargeTime"], [{"timeInterval": {"value": 0}}])
        self.assertEqual(
            ev["estimatedChargeMinutes"], {"fast": 3, "portable": 80, "station": 8}
        )
        self.assertFalse(ev["batteryPrecondition"])
        # Existing fields are unchanged.
        self.assertEqual(ev["batteryStatus"], 78)
        self.assertEqual(ev["targetSOC"][0]["targetSOClevel"], 80)

    async def test_fields_absent_when_the_car_does_not_report_them(self):
        def mutate(vs):
            for key in ("tirePressure", "windowOpen", "washerFluidStatus",
                        "breakOilStatus", "smartKeyBatteryWarning"):
                vs.pop(key)
            vs["evStatus"].pop("remainTime2")

        status = await self._status(mutate)

        for key in ("tirePressurePsi", "windowsOpen", "washerFluidLow",
                    "brakeFluidWarning", "smartKeyBatteryLow"):
            self.assertNotIn(key, status)
        self.assertEqual(status["evStatus"]["remainChargeTime"], [])
        self.assertEqual(status["evStatus"]["estimatedChargeMinutes"], {})


class CoordinatorPathTests(unittest.TestCase):
    """The coordinator reads these paths with safely_get_json_value."""

    def test_paths_resolve(self):
        data = {
            "lastVehicleInfo": {"vehicleStatusRpt": {"vehicleStatus": {
                "tirePressurePsi": {"frontLeft": 39.0, "rearRight": None},
                "windowsOpen": {"backLeft": 1},
                "evStatus": {
                    "remainChargeTime": [{"timeInterval": {"value": 0}}],
                    "estimatedChargeMinutes": {"station": 8},
                },
            }}}
        }
        helper = _load_module(
            "ha_kia_hyundai.util",
            API_ROOT.parent / "util.py",
        ).safely_get_json_value
        vs = "lastVehicleInfo.vehicleStatusRpt.vehicleStatus"

        self.assertEqual(helper(data, f"{vs}.tirePressurePsi.frontLeft", float), 39.0)
        self.assertIsNone(helper(data, f"{vs}.tirePressurePsi.rearRight", float))
        self.assertTrue(helper(data, f"{vs}.windowsOpen.backLeft", bool))
        self.assertEqual(
            helper(data, f"{vs}.evStatus.remainChargeTime.0.timeInterval.value", int), 0
        )
        self.assertEqual(
            helper(data, f"{vs}.evStatus.estimatedChargeMinutes.station", int), 8
        )


if __name__ == "__main__":
    unittest.main()
