"""Hyundai/Genesis seat heat and ventilation status reaches the seat sensors."""

from __future__ import annotations

import ast
import sys
import unittest
from datetime import datetime, timedelta, timezone

from test_genesis_polling import (
    API_ROOT,
    COMPONENT_ROOT,
    UsGenesis,
    _enrollment,
    _JsonResponse,
    _load_module,
    _vehicle_status,
)

_load_module("ha_kia_hyundai.kia_hyundai_api.us_hyundai", API_ROOT / "us_hyundai.py")
UsHyundai = sys.modules["ha_kia_hyundai.kia_hyundai_api.us_hyundai"].UsHyundai


def _seat_status_names() -> dict:
    """Read SEAT_STATUS from const.py, which cannot be imported without Home Assistant."""
    for node in ast.parse((COMPONENT_ROOT / "const.py").read_text()).body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "SEAT_STATUS":
            return ast.literal_eval(node.value)
    raise AssertionError("SEAT_STATUS not found")


SEAT_STATUS = _seat_status_names()


class SeatStatusTests(unittest.IsolatedAsyncioTestCase):
    async def _seats(self, api_class, seat_info) -> dict:
        payload = _vehicle_status()
        if seat_info is not None:
            payload["vehicleStatus"]["seatHeaterVentInfo"] = seat_info
        api = api_class(
            username="user@example.com",
            password="secret",
            pin="1234",
            client_session=object(),
        )
        api.access_token = "token"
        api.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        api.vehicles = [
            {"id": "reg1", "regid": "reg1", "vin": "TESTVIN", "generation": "3", "evStatus": "N"}
        ]

        async def fake_get(url, headers=None):
            if url.endswith("rcs/rvs/vehicleStatus"):
                return _JsonResponse(payload)
            return _JsonResponse(_enrollment())

        api._get_request_with_logging_and_errors_raised = fake_get
        data = await api.get_cached_vehicle_status("reg1")
        climate = data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]["climate"]
        # The coordinator looks states up by the tuple of values, in order.
        return {
            seat: SEAT_STATUS.get(tuple(values.values()))
            for seat, values in climate["heatVentSeat"].items()
        }

    async def test_driver_seat_on_high(self):
        """Reported by a 2025 IONIQ 5 with the driver's seat heat on high."""
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                seats = await self._seats(api_class, {
                    "drvSeatHeatState": 8,
                    "astSeatHeatState": 2,
                    "rlSeatHeatState": 2,
                    "rrSeatHeatState": 2,
                })
                self.assertEqual(seats, {
                    "driverSeat": "High Heat",
                    "passengerSeat": "Off",
                    "rearLeftSeat": "Off",
                    "rearRightSeat": "Off",
                })

    async def test_every_level(self):
        for code, name in {
            0: "Off", 2: "Off",
            3: "Low Cool", 4: "Medium Cool", 5: "High Cool",
            6: "Low Heat", 7: "Medium Heat", 8: "High Heat",
            99: None,
        }.items():
            with self.subTest(code):
                seats = await self._seats(UsHyundai, {"rrSeatHeatState": code})
                self.assertEqual(seats, {"rearRightSeat": name})

    async def test_not_reported(self):
        self.assertEqual(await self._seats(UsHyundai, None), {})


if __name__ == "__main__":
    unittest.main()
