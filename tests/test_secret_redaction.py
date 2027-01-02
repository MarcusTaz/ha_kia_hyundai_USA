"""Secrets must not reach debug logs or the diagnostics download."""

from __future__ import annotations

import ast
import importlib.util
import json
import logging
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_genesis_polling  # noqa: F401  (loads the API package without Home Assistant)
from test_genesis_polling import API_ROOT, _load_module

COMPONENT_ROOT = (
    Path(__file__).resolve().parents[1] / "custom_components" / "ha_kia_hyundai"
)
util = sys.modules["ha_kia_hyundai.kia_hyundai_api.util"]
clean = util.clean_dictionary_for_logging
clean_text = util.clean_response_text_for_logging
clean_url = util.clean_url_for_logging
AuthError = sys.modules["ha_kia_hyundai.kia_hyundai_api.errors"].AuthError
UsKia = _load_module("ha_kia_hyundai.kia_hyundai_api.us_kia", API_ROOT / "us_kia.py").UsKia
UsHyundai = _load_module(
    "ha_kia_hyundai.kia_hyundai_api.us_hyundai", API_ROOT / "us_hyundai.py"
).UsHyundai
UsGenesis = sys.modules["ha_kia_hyundai.kia_hyundai_api.us_genesis"].UsGenesis

OK = {"statusCode": 0, "errorType": 0, "errorCode": 0, "errorMessage": "Success"}
SECRETS = (
    "owner@example.com",
    "555-0100",
    "correct-horse",
    "4321",
    "246810",
    "secret-otp-key",
    "secret-otp-sid",
    "secret-rmtoken",
    "secret-final-sid",
    "TESTVIN0000000001",
    "secret-vehicle-key",
    "12.345678",
    "-98.765432",
    "secret-access",
    "secret-refresh",
)


def _assert_no_secrets(test: unittest.TestCase, text: str) -> None:
    for secret in SECRETS:
        test.assertNotIn(secret, text)


class LogMaskingTests(unittest.TestCase):
    def test_bluelink_login_reply_tokens_are_masked(self):
        cleaned = clean({
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
            "expires_in": "1799",
            "username": "owner@example.com",
        })

        self.assertEqual(cleaned["access_token"], "***")
        self.assertEqual(cleaned["refresh_token"], "***")
        self.assertEqual(cleaned["username"], "***")
        self.assertEqual(cleaned["expires_in"], "1799")

    def test_pin_and_access_token_headers_are_masked_in_any_case(self):
        cleaned = clean({
            "blueLinkServicePin": "4321",
            "bluelinkservicepin": "4321",
            "accessToken": "secret-access",
            "gen": "2",
        })

        self.assertEqual(cleaned["blueLinkServicePin"], "***")
        self.assertEqual(cleaned["bluelinkservicepin"], "***")
        self.assertEqual(cleaned["accessToken"], "***")
        self.assertEqual(cleaned["gen"], "2")

    def test_kia_session_headers_are_masked(self):
        cleaned = clean({"sid": "secret-final-sid", "rmtoken": "secret-rmtoken", "otpkey": "secret-otp-key"})

        self.assertEqual(set(cleaned.values()), {"***"})

    def test_nested_values_are_masked(self):
        cleaned = clean({"payload": {"items": [{"access_token": "secret-access"}]}})

        self.assertEqual(cleaned["payload"]["items"][0]["access_token"], "***")

    def test_setup_form_values_and_otp_contacts_are_masked(self):
        cleaned = clean({
            "pin": "4321",
            "otp_code": "246810",
            "otp": "246810",
            "email": "owner@example.com",
            "phone": "555-0100",
            "otp_type": "SMS",
            "username": "owner@example.com",
            "password": "correct-horse",
        })

        for key in ("pin", "otp_code", "otp", "email", "phone", "username", "password"):
            self.assertEqual(cleaned[key], "***")
        self.assertEqual(cleaned["otp_type"], "SMS")

    def test_vehicle_key_vin_cookies_and_coordinates_are_masked(self):
        cleaned = clean({
            "Set-Cookie": "session=secret-cookie",
            "vin": "TESTVIN0000000001",
            "login_id": "owner@example.com",
            "APPCLOUD-VIN": "TESTVIN0000000001",
            "payload": {
                "vehicleSummary": [{
                    "vehicleKey": "secret-vehicle-key",
                    "modelName": "Model",
                }],
                "coord": {"lat": 12.345678, "lon": -98.765432},
            },
        })

        self.assertEqual(cleaned["Set-Cookie"], "***")
        self.assertEqual(cleaned["vin"], "***")
        self.assertEqual(cleaned["login_id"], "***")
        self.assertEqual(cleaned["APPCLOUD-VIN"], "***")
        self.assertEqual(
            cleaned["payload"]["vehicleSummary"][0],
            {"vehicleKey": "***", "modelName": "Model"},
        )
        self.assertEqual(cleaned["payload"]["coord"], {"lat": "***", "lon": "***"})

    def test_raw_response_text_is_masked(self):
        cleaned = clean_text(
            '{"status": {"statusCode": 0}, "payload": {"otpKey": "secret-otp-key"}}'
        )

        self.assertEqual(cleaned, {"status": {"statusCode": 0}, "payload": {"otpKey": "***"}})

    def test_response_text_that_is_not_json_is_left_out(self):
        cleaned = clean_text("sid=secret-final-sid")
        self.assertNotIn("secret-final-sid", cleaned)
        self.assertIn("not JSON", cleaned)

    def test_enrollment_url_hides_the_account_email(self):
        url = "https://api.telematics.hyundaiusa.com/ac/v2/enrollment/details/owner@example.com"
        cleaned = clean_url(url)
        self.assertNotIn("owner@example.com", cleaned)
        self.assertIn("/enrollment/details/***", cleaned)


class _Reply:
    status = 200

    def __init__(self, payload: dict | None = None, body: dict | None = None, **headers: str) -> None:
        if body is not None:
            self._body = body
        else:
            self._body = {"status": OK, "payload": payload or {}}
        self.headers = {"Content-Type": "application/json", **headers}

    async def text(self) -> str:
        return json.dumps(self._body)

    async def json(self) -> dict:
        return self._body


class _BrokenReply(_Reply):
    """A reply whose body is not the usual JSON."""

    def __init__(self, text: str, content_type: str, status: int = 200) -> None:
        self._text = text
        self.status = status
        self.headers = {"Content-Type": content_type}

    async def text(self) -> str:
        return self._text

    async def json(self) -> dict:
        return json.loads(self._text)


class _Session:
    def __init__(self, *replies: _Reply) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def post(self, **kwargs) -> _Reply:
        self.calls.append(kwargs)
        return self.replies.pop(0)

    async def get(self, **kwargs) -> _Reply:
        self.calls.append(kwargs)
        return self.replies.pop(0)


class KiaLoginLogTests(unittest.IsolatedAsyncioTestCase):
    """Kia login with made-up replies. Nothing is sent to Kia."""

    def _kia(self, *replies: _Reply) -> UsKia:
        async def otp_callback(context: dict) -> dict:
            if context["stage"] == "choose_destination":
                return {"notify_type": "SMS"}
            return {"otp_code": "246810"}

        kia = UsKia(
            username="owner@example.com",
            password="correct-horse",
            otp_callback=otp_callback,
            device_id="DEVICE-1",
            client_session=_Session(*replies),
        )
        kia._ssl_context = object()
        return kia

    async def test_login_with_a_stored_session_does_not_log_the_session_id(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}, sid="secret-final-sid"))

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await kia.login()

        self.assertEqual(kia.session_id, "secret-final-sid")
        logged = "\n".join(logs.output)
        _assert_no_secrets(self, logged)
        self.assertIn("Session ID returned: True", logged)

    async def test_login_with_a_code_does_not_log_the_code_or_tokens(self):
        kia = self._kia(
            _Reply(
                {
                    "otpKey": "secret-otp-key",
                    "hasEmail": True,
                    "hasPhone": True,
                    "email": "owner@example.com",
                    "phone": "555-0100",
                },
                xid="xid-1",
            ),
            _Reply(),
            _Reply(sid="secret-otp-sid", rmtoken="secret-rmtoken"),
            _Reply({"email": "owner@example.com"}, sid="secret-final-sid"),
        )

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await kia.login()

        self.assertEqual(kia.session_id, "secret-final-sid")
        self.assertEqual(kia.refresh_token, "secret-rmtoken")
        logged = "\n".join(logs.output)
        _assert_no_secrets(self, logged)
        self.assertIn("'otpKey': '***'", logged)

    async def test_login_error_without_a_session_id_hides_the_reply_values(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}, rmtoken="secret-rmtoken"))

        with self.assertRaises(AuthError) as raised:
            await kia.login()

        _assert_no_secrets(self, str(raised.exception))
        self.assertIn("'statusCode': 0", str(raised.exception))

    async def test_otp_error_with_a_missing_token_hides_the_headers(self):
        kia = self._kia(_Reply(sid="secret-otp-sid"))
        kia.otp_key = "secret-otp-key"
        kia.otp_xid = "xid-1"

        with self.assertRaises(AuthError) as raised:
            await kia._verify_otp("246810")

        _assert_no_secrets(self, str(raised.exception))

    async def test_final_login_error_hides_the_reply_values(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}))

        with self.assertRaises(AuthError) as raised:
            await kia._complete_login_with_otp("secret-otp-sid", "secret-rmtoken")

        _assert_no_secrets(self, str(raised.exception))

    async def _login_log(self, reply: _Reply, error: type[Exception]) -> str:
        kia = self._kia(reply)
        with (
            self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs,
            self.assertRaises(error),
        ):
            await kia.login()
        return "\n".join(logs.output)

    async def test_reply_that_is_not_json_is_not_logged(self):
        logged = await self._login_log(
            _BrokenReply("<html>sid=secret-final-sid</html>", "text/html"), AuthError
        )

        _assert_no_secrets(self, logged)
        self.assertIn("HTTP 200, Content-Type: text/html", logged)

    async def test_cached_status_does_not_log_the_vehicle_key(self):
        kia = self._kia(_Reply({"vehicleInfoList": [{"lastVehicleInfo": {}}]}))
        kia.session_id = "secret-final-sid"
        kia.vehicles = [{"vehicleIdentifier": "veh-1", "vehicleKey": "secret-vehicle-key"}]

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await kia.get_cached_vehicle_status("veh-1")

        logged = "\n".join(logs.output)
        self.assertNotIn("secret-vehicle-key", logged)
        self.assertIn("Getting cached status for vehicle_id=veh-1", logged)


class BlueLinkLogTests(unittest.IsolatedAsyncioTestCase):
    """Hyundai and Genesis logs with made-up replies."""

    def _hyundai(self, *replies: _Reply) -> UsHyundai:
        api = UsHyundai(
            username="owner@example.com",
            password="correct-horse",
            pin="4321",
            device_id="DEVICE-1",
            client_session=_Session(*replies),
        )
        api._ssl_context = object()
        return api

    def _genesis(self, *replies: _Reply) -> UsGenesis:
        api = UsGenesis(
            username="owner@example.com",
            password="correct-horse",
            pin="4321",
            device_id="DEVICE-1",
            client_session=_Session(*replies),
        )
        api._ssl_context = object()
        return api

    def _ready(self, api):
        api.access_token = "secret-access"
        api.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        api.vehicles = [{
            "id": "reg1",
            "regid": "reg1",
            "vin": "TESTVIN0000000001",
            "VIN": "TESTVIN0000000001",
            "nickName": "Car",
            "generation": 2,
            "evStatus": "N",
        }]
        return api

    async def test_hyundai_login_does_not_log_the_email_or_password(self):
        api = self._hyundai(_Reply(body={
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
            "expires_in": "1799",
            "username": "owner@example.com",
        }))

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await api.login()

        logged = "\n".join(logs.output)
        _assert_no_secrets(self, logged)
        self.assertIn("Hyundai login attempt for brand: Hyundai", logged)

    async def test_hyundai_failed_login_does_not_log_the_raw_json(self):
        api = self._hyundai(_Reply(body={
            "errorMessage": "Invalid credentials",
            "username": "owner@example.com",
            "password": "correct-horse",
        }))

        with (
            self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs,
            self.assertRaises(AuthError),
        ):
            await api.login()

        _assert_no_secrets(self, "\n".join(logs.output))

    async def test_hyundai_vehicles_status_and_lock_hide_email_vin_and_payloads(self):
        vehicles = {
            "enrolledVehicleDetails": [{
                "vehicleDetails": {
                    "regid": "reg1",
                    "vin": "TESTVIN0000000001",
                    "nickName": "Car",
                    "modelCode": "IONIQ",
                    "modelYear": "2024",
                    "evStatus": "N",
                    "vehicleGeneration": "2",
                    "enrollmentStatus": "ACTIVE",
                    "seatConfigurations": {"seatConfigs": []},
                }
            }]
        }
        status = {
            "vehicleStatus": {
                "airCtrlOn": False,
                "doorLock": True,
                "vehicleLocation": {
                    "coord": {"lat": 12.345678, "lon": -98.765432},
                },
            }
        }
        api = self._ready(self._hyundai(
            _Reply(body=vehicles),
            _Reply(body=status),
            _Reply(body=vehicles),
            _Reply(body={"status": "OK", "vin": "TESTVIN0000000001"}),
        ))

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await api.get_vehicles()
            await api.get_cached_vehicle_status("reg1")
            await api.lock("reg1")

        logged = "\n".join(logs.output)
        _assert_no_secrets(self, logged)
        self.assertIn("/enrollment/details/***", logged)

    async def test_hyundai_unparseable_reply_is_not_logged_raw(self):
        api = self._hyundai(_BrokenReply(
            "<html>username=owner@example.com vin=TESTVIN0000000001</html>",
            "text/html",
        ))

        with (
            self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs,
            self.assertRaises(Exception),
        ):
            await api.login()

        _assert_no_secrets(self, "\n".join(logs.output))

    async def test_genesis_login_and_lock_hide_email_vin_and_pin(self):
        api = self._ready(self._genesis(
            _Reply(body={
                "access_token": "secret-access",
                "refresh_token": "secret-refresh",
                "expires_in": "1799",
            }),
            _Reply(body={"status": "OK", "vin": "TESTVIN0000000001"}),
        ))
        api.access_token = None
        api.token_expires_at = None

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await api.login()
            await api.lock("reg1")

        logged = "\n".join(logs.output)
        _assert_no_secrets(self, logged)
        self.assertIn("Genesis login attempt for brand: Genesis", logged)


def _redact_data(data, to_redact):
    """Match Home Assistant's async_redact_data for the diagnostics tests."""
    if isinstance(data, dict):
        redacted = {}
        for key, value in data.items():
            if value is None:
                redacted[key] = None
            elif key in to_redact:
                redacted[key] = "**REDACTED**"
            else:
                redacted[key] = _redact_data(value, to_redact)
        return redacted
    if isinstance(data, list):
        return [_redact_data(item, to_redact) for item in data]
    return data


def _literal_set(tree: ast.AST, name: str) -> set[str]:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and any(getattr(target, "id", "") == name for target in node.targets)
        ):
            values = set()
            for element in node.value.elts:
                if isinstance(element, ast.Constant):
                    values.add(element.value)
                elif isinstance(element, ast.Name):
                    values.add(element.id)
            return values
    raise AssertionError(f"{name} not found")


class DiagnosticsRedactionTests(unittest.TestCase):
    """Check the diagnostics redaction sets and apply them to sample data."""

    def test_config_entry_secrets_are_in_the_redaction_set(self):
        tree = ast.parse((COMPONENT_ROOT / "diagnostics.py").read_text())
        redacted = _literal_set(tree, "TO_REDACT")
        mapped = _literal_set(tree, "TO_REDACT_MAPPED")
        raw = _literal_set(tree, "TO_REDACT_RAW")

        for name in ("CONF_PASSWORD", "CONF_PIN", "CONF_REFRESH_TOKEN", "CONF_DEVICE_ID"):
            self.assertIn(name, redacted)
        self.assertIn("title", redacted)
        for name in ("vin", "key", "latitude", "longitude"):
            self.assertIn(name, mapped)
        self.assertIn("vehicleKey", raw)

        source = (COMPONENT_ROOT / "diagnostics.py").read_text()
        self.assertIn("TO_REDACT | TO_REDACT_MAPPED", source)
        self.assertIn("async_redact_data(state_dict, TO_REDACT_MAPPED)", source)

    def test_sample_diagnostics_hide_email_vin_key_and_coordinates(self):
        tree = ast.parse((COMPONENT_ROOT / "diagnostics.py").read_text())
        entry_keys = {
            "username",
            "password",
            "pin",
            "refresh_token",
            "device_id",
            "unique_id",
            "vehicle_identifier",
            "title",
        } | _literal_set(tree, "TO_REDACT_MAPPED")
        raw_keys = _literal_set(tree, "TO_REDACT_RAW")
        mapped = _literal_set(tree, "TO_REDACT_MAPPED")

        sample = {
            "entry": {
                "title": "Kia: owner@example.com",
                "unique_id": "kia_owner@example.com",
                "data": {
                    "username": "owner@example.com",
                    "password": "correct-horse",
                    "vehicles": [{
                        "id": "veh-1",
                        "name": "Car",
                        "model": "Model",
                        "vin": "TESTVIN0000000001",
                        "key": "secret-vehicle-key",
                    }],
                },
            },
            "vehicles": {
                "veh-1": {
                    "vehicle_raw_response": {
                        "vin": "TESTVIN0000000001",
                        "vehicleKey": "secret-vehicle-key",
                        "coord": {"lat": 12.345678, "lon": -98.765432},
                    },
                    "state": {
                        "state": "not_home",
                        "attributes": {
                            "source_type": "gps",
                            "latitude": 12.345678,
                            "longitude": -98.765432,
                        },
                    },
                }
            },
        }
        cleaned = {
            "entry": _redact_data(sample["entry"], entry_keys),
            "vehicles": {
                "veh-1": {
                    "vehicle_raw_response": _redact_data(
                        sample["vehicles"]["veh-1"]["vehicle_raw_response"], raw_keys
                    ),
                    "state": _redact_data(sample["vehicles"]["veh-1"]["state"], mapped),
                }
            },
        }
        text = json.dumps(cleaned)
        _assert_no_secrets(self, text)
        self.assertEqual(cleaned["entry"]["data"]["vehicles"][0]["model"], "Model")
        self.assertEqual(cleaned["vehicles"]["veh-1"]["state"]["attributes"]["source_type"], "gps")


class SetupFormSourceTests(unittest.TestCase):
    def test_setup_forms_clean_user_input_before_logging(self):
        source = (COMPONENT_ROOT / "config_flow.py").read_text()
        self.assertIn("clean_dictionary_for_logging(user_input)", source)
        self.assertNotIn('credentials step with input: %s", user_input)', source)
        self.assertNotIn('OTP code step with input: %s", user_input)', source)
        self.assertNotIn("for account %s", (COMPONENT_ROOT / "__init__.py").read_text())
        self.assertNotIn(
            'Creating UsHyundai connection for %s", username',
            source,
        )


HAS_HOME_ASSISTANT = (
    importlib.util.find_spec("pytest_homeassistant_custom_component") is not None
)
needs_home_assistant = pytest.mark.skipif(
    not HAS_HOME_ASSISTANT, reason="needs pytest-homeassistant-custom-component"
)


if HAS_HOME_ASSISTANT:
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.ha_kia_hyundai import COORDINATORS_KEY
    from custom_components.ha_kia_hyundai.const import DOMAIN
    from custom_components.ha_kia_hyundai.diagnostics import (
        async_get_config_entry_diagnostics,
    )


@needs_home_assistant
async def test_diagnostics_hide_the_account_vehicle_and_location(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kia: owner@example.com",
        unique_id="kia_owner@example.com",
        data={
            "brand": "kia",
            "username": "owner@example.com",
            "password": "correct-horse",
            "vehicles": [
                {
                    "id": "veh-1",
                    "name": "Car",
                    "model": "Model",
                    "vin": "TESTVIN0000000001",
                    "key": "secret-vehicle-key",
                }
            ],
        },
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "veh-1")}, name="Car"
    )
    tracker = er.async_get(hass).async_get_or_create(
        "device_tracker", DOMAIN, "veh-1-location", config_entry=entry, device_id=device.id
    )
    hass.states.async_set(
        tracker.entity_id,
        "not_home",
        {"source_type": "gps", "latitude": 12.345678, "longitude": -98.765432},
    )
    coordinator = SimpleNamespace(
        vehicle_id="veh-1",
        data={
            "vin": "TESTVIN0000000001",
            "vehicleKey": "secret-vehicle-key",
            "coord": {"lat": 12.345678, "lon": -98.765432},
        },
    )
    hass.data[DOMAIN] = {COORDINATORS_KEY: {"veh-1": coordinator}}

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    text = json.dumps(diagnostics, default=str)
    for private in (
        "owner@example.com",
        "correct-horse",
        "TESTVIN0000000001",
        "secret-vehicle-key",
        "12.345678",
        "98.765432",
    ):
        assert private not in text
    assert diagnostics["entry"]["data"]["vehicles"][0]["model"] == "Model"
    state = diagnostics["vehicles"]["veh-1"]["device"]["entities"][tracker.entity_id]["state"]
    assert state["state"] == "not_home"
    assert state["attributes"]["source_type"] == "gps"


if __name__ == "__main__":
    unittest.main()

