"""A newer vehicle status must not be replaced by an older Hyundai cache."""

from __future__ import annotations

import copy
import unittest

from test_bluelink_status_fields import ENROLLMENT, IONIQ5_STATUS, _ready_api
from test_genesis_polling import _JsonResponse

from custom_components.ha_kia_hyundai.util import status_time_is_older


class StatusTimeTests(unittest.TestCase):
    def test_older_cached_time_is_detected(self):
        self.assertTrue(
            status_time_is_older("20261226140945", "2026-12-16T01:37:03Z")
        )

    def test_newer_or_equal_time_is_kept(self):
        self.assertFalse(
            status_time_is_older("20261216013703", "2026-12-26T14:09:45Z")
        )
        self.assertFalse(
            status_time_is_older("20261226140945", "20261226140945")
        )

    def test_missing_time_is_not_treated_as_older(self):
        self.assertFalse(status_time_is_older(None, "20261226140945"))
        self.assertFalse(status_time_is_older("20261226140945", ""))


class HyundaiForcedStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_older_cache_keeps_the_wake_up_status(self):
        api = _ready_api()
        fresh = copy.deepcopy(IONIQ5_STATUS)
        fresh["vehicleStatus"]["dateTime"] = "2026-12-26T14:09:45Z"
        fresh["vehicleStatus"]["evStatus"]["batteryStatus"] = 75
        stale = copy.deepcopy(IONIQ5_STATUS)
        stale["vehicleStatus"]["dateTime"] = "2026-12-16T01:37:03Z"
        stale["vehicleStatus"]["evStatus"]["batteryStatus"] = 61
        calls = {"status": 0}

        async def fake_get(url, headers=None):
            if url.endswith("rcs/rvs/vehicleStatus"):
                calls["status"] += 1
                if headers and headers.get("REFRESH") == "true":
                    return _JsonResponse(fresh)
                return _JsonResponse(stale)
            return _JsonResponse(ENROLLMENT)

        api._get_request_with_logging_and_errors_raised = fake_get

        await api.request_vehicle_data_sync("reg1")
        data = await api.get_cached_vehicle_status("reg1")
        status = data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]

        self.assertEqual(status["evStatus"]["batteryStatus"], 75)
        self.assertEqual(status["dateTime"]["utc"], "20261226140945")
        self.assertEqual(calls["status"], 2)

    async def test_newer_cache_replaces_the_wake_up_status(self):
        api = _ready_api()
        fresh = copy.deepcopy(IONIQ5_STATUS)
        fresh["vehicleStatus"]["dateTime"] = "2026-12-26T14:09:45Z"
        fresh["vehicleStatus"]["evStatus"]["batteryStatus"] = 75
        newer = copy.deepcopy(IONIQ5_STATUS)
        newer["vehicleStatus"]["dateTime"] = "2026-12-26T15:00:00Z"
        newer["vehicleStatus"]["evStatus"]["batteryStatus"] = 80

        async def fake_get(url, headers=None):
            if url.endswith("rcs/rvs/vehicleStatus"):
                if headers and headers.get("REFRESH") == "true":
                    return _JsonResponse(fresh)
                return _JsonResponse(newer)
            return _JsonResponse(ENROLLMENT)

        api._get_request_with_logging_and_errors_raised = fake_get

        await api.request_vehicle_data_sync("reg1")
        data = await api.get_cached_vehicle_status("reg1")
        status = data["lastVehicleInfo"]["vehicleStatusRpt"]["vehicleStatus"]

        self.assertEqual(status["evStatus"]["batteryStatus"], 80)
        self.assertNotIn("reg1", api._forced_vehicle_status)
