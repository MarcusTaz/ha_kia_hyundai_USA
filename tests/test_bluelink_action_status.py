"""Hyundai/Genesis command status checks: request method and pending timeout."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone

from aiohttp import ClientError
from test_genesis_polling import API_ROOT, UsGenesis, _JsonResponse, _load_module

_load_module("ha_kia_hyundai.kia_hyundai_api.us_hyundai", API_ROOT / "us_hyundai.py")
UsHyundai = sys.modules["ha_kia_hyundai.kia_hyundai_api.us_hyundai"].UsHyundai


def _api_with_command(api_class):
    api = api_class(
        username="user@example.com",
        password="secret",
        pin="1234",
        client_session=object(),
    )
    api.access_token = "token"
    api.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    api.vehicles = [
        {"id": "reg1", "regid": "reg1", "vin": "TESTVIN", "generation": "3", "evStatus": "E"}
    ]
    command_response = _JsonResponse({})
    command_response.headers = {"tmsTid": "tid-1"}
    api._set_last_action_from_response("lock", command_response)
    return api


class ActionStatusTests(unittest.IsolatedAsyncioTestCase):
    async def _check(self, api, result):
        requests = []

        async def fake_get(url, headers=None):
            requests.append((url, headers))
            if isinstance(result, Exception):
                raise result
            return _JsonResponse({"status": result})

        async def fail_post(**_kwargs):
            raise AssertionError("getRunningStatus only allows GET")

        api._get_request_with_logging_and_errors_raised = fake_get
        api._post_request_with_logging_and_errors_raised = fail_post
        finished = await api.check_last_action_finished("reg1")
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0][0].endswith("rmt/getRunningStatus"))
        self.assertEqual(requests[0][1]["tid"], "tid-1")
        return finished

    async def test_pending_keeps_waiting_then_success_finishes(self):
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                api = _api_with_command(api_class)

                self.assertFalse(await self._check(api, "PENDING"))
                self.assertIsNotNone(api.last_action)
                self.assertTrue(await self._check(api, "SUCCESS"))
                self.assertIsNone(api.last_action)

    async def test_pending_is_abandoned_after_the_timeout(self):
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                api = _api_with_command(api_class)
                api.last_action["started"] -= 121

                self.assertTrue(await self._check(api, "PENDING"))
                self.assertIsNone(api.last_action)

    async def test_command_cleared_by_another_vehicle_during_the_check(self):
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                api = _api_with_command(api_class)

                async def clearing_get(url, headers=None):
                    api.last_action = None
                    return _JsonResponse({"status": "PENDING"})

                api._get_request_with_logging_and_errors_raised = clearing_get

                self.assertFalse(await api.check_last_action_finished("reg1"))

    async def test_failed_check_stops_waiting(self):
        for api_class in (UsHyundai, UsGenesis):
            with self.subTest(api_class.__name__):
                api = _api_with_command(api_class)

                self.assertTrue(await self._check(api, ClientError("HTTP 500")))
                self.assertIsNone(api.last_action)


if __name__ == "__main__":
    unittest.main()
