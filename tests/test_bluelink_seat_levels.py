"""Seat levels chosen in Home Assistant are sent to Hyundai/Genesis correctly."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone

from test_genesis_polling import (
    API_ROOT,
    UsGenesis,
    _enrollment,
    _JsonResponse,
    _load_module,
    _vehicle_status,
)

_load_module("ha_kia_hyundai.kia_hyundai_api.us_hyundai", API_ROOT / "us_hyundai.py")
UsHyundai = sys.modules["ha_kia_hyundai.kia_hyundai_api.us_hyundai"].UsHyundai
SeatSettings = sys.modules["ha_kia_hyundai.kia_hyundai_api.const"].SeatSettings

HEAT = {SeatSettings.NONE: 2, SeatSettings.HeatLow: 6, SeatSettings.HeatMedium: 7, SeatSettings.HeatHigh: 8}
COOL = {SeatSettings.NONE: 2, SeatSettings.CoolLow: 3, SeatSettings.CoolMedium: 4, SeatSettings.CoolHigh: 5}


def _seat(location: str, levels: str, heat: bool, cool: bool) -> dict:
    return {
        "seatLocationID": location,
        "heatingCapable": "YES" if heat else "NO",
        "ventCapable": "YES" if cool else "NO",
        "supportedLevels": levels,
    }


class SeatLevelTests(unittest.IsolatedAsyncioTestCase):
    async def _api(self, api_class, seats):
        """Return a client that has loaded the car's seats, and that seat config."""
        enrollment = _enrollment()
        details = enrollment["enrolledVehicleDetails"][0]["vehicleDetails"]
        details["seatConfigurations"]["seatConfigs"] = seats
        api = api_class(
            username="user@example.com",
            password="secret",
            pin="1234",
            client_session=object(),
        )
        api.access_token = "token"
        api.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        api.vehicles = [
            {"id": "reg1", "regid": "reg1", "vin": "TESTVIN", "generation": 3, "evStatus": "E"}
        ]

        async def fake_get(url, headers=None):
            if url.endswith("rcs/rvs/vehicleStatus"):
                return _JsonResponse(_vehicle_status())
            return _JsonResponse(enrollment)

        api._get_request_with_logging_and_errors_raised = fake_get
        data = await api.get_cached_vehicle_status("reg1")
        return api, data["vehicleConfig"]["heatVentSeat"]

    async def _sent_driver_code(self, api, level) -> int:
        sent = {}

        class _CommandResponse(_JsonResponse):
            async def text(self):
                return ""

        async def fake_post(url, json_body=None, headers=None):
            sent.update(json_body)
            response = _CommandResponse({})
            response.headers = {"tmsTid": "tid-1"}
            return response

        api._post_request_with_logging_and_errors_raised = fake_post
        await api.start_climate(
            "reg1", set_temp=72, defrost=False, climate=True, heating=False, driver_seat=level
        )
        return sent["seatHeaterVentInfo"]["drvSeatHeatState"]

    async def test_sent_codes(self):
        for api_class in (UsHyundai, UsGenesis):
            for levels, heat, cool, expected in (
                ("2,6,7,8", True, False, HEAT),  # 2025 IONIQ 5 front seats
                ("2,3,4,5", False, True, COOL),
                ("2,6,7,8,3,4,5", True, True, HEAT | COOL),
                ("2,6,8", True, False, {SeatSettings.HeatLow: 6, SeatSettings.HeatHigh: 8}),
            ):
                api, _ = await self._api(api_class, [_seat("1", levels, heat, cool)])
                for level, code in expected.items():
                    with self.subTest(f"{api_class.__name__} {levels} {level.name}"):
                        self.assertEqual(await self._sent_driver_code(api, level), code)

    async def test_step_counts_levels_per_mode(self):
        """The seat select offers Medium only when a mode has three levels."""
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                _, config = await self._api(api_class, [
                    _seat("1", "2,6,7,8", True, False),
                    _seat("2", "2,6,7,8,3,4,5", True, True),
                    _seat("3", "2,6,8", True, False),
                ])
                self.assertEqual(config["driverSeat"]["heatVentStep"], 3)
                self.assertEqual(config["passengerSeat"]["heatVentStep"], 3)
                self.assertEqual(config["rearLeftSeat"]["heatVentStep"], 2)


if __name__ == "__main__":
    unittest.main()
