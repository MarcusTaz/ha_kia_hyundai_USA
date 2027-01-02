"""Secrets must not reach debug logs or the diagnostics download."""

from __future__ import annotations

import ast
import importlib.util
import json
import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import ClientError, ContentTypeError

from test_genesis_polling import API_ROOT, _load_module  # loads the API package without Home Assistant

COMPONENT_ROOT = (
    Path(__file__).resolve().parents[1] / "custom_components" / "ha_kia_hyundai"
)
clean = sys.modules["ha_kia_hyundai.kia_hyundai_api.util"].clean_dictionary_for_logging
clean_text = sys.modules["ha_kia_hyundai.kia_hyundai_api.util"].clean_response_text_for_logging
AuthError = sys.modules["ha_kia_hyundai.kia_hyundai_api.errors"].AuthError
UsKia = _load_module("ha_kia_hyundai.kia_hyundai_api.us_kia", API_ROOT / "us_kia.py").UsKia

HAS_HOME_ASSISTANT = importlib.util.find_spec("pytest_homeassistant_custom_component") is not None
if HAS_HOME_ASSISTANT:
    # Imported here so the integration loads before Home Assistant's test config.
    from homeassistant import config_entries
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.ha_kia_hyundai import COORDINATORS_KEY
    from custom_components.ha_kia_hyundai.const import DOMAIN
    from custom_components.ha_kia_hyundai.diagnostics import (
        async_get_config_entry_diagnostics,
    )
    from custom_components.ha_kia_hyundai.kia_hyundai_api.errors import (
        AuthError as FlowAuthError,
    )

needs_home_assistant = pytest.mark.skipif(
    not HAS_HOME_ASSISTANT, reason="needs pytest-homeassistant-custom-component"
)
INTEGRATION_LOGGER = "custom_components.ha_kia_hyundai"
OK = {"statusCode": 0, "errorType": 0, "errorCode": 0, "errorMessage": "Success"}


class LogMaskingTests(unittest.TestCase):
    def test_bluelink_login_reply_tokens_are_masked(self):
        cleaned = clean({
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
            "expires_in": "1799",
            "username": "user@example.com",
        })

        self.assertEqual(cleaned["access_token"], "***")
        self.assertEqual(cleaned["refresh_token"], "***")
        self.assertEqual(cleaned["username"], "***")
        self.assertEqual(cleaned["expires_in"], "1799")

    def test_pin_and_access_token_headers_are_masked_in_any_case(self):
        cleaned = clean({
            "blueLinkServicePin": "1234",
            "bluelinkservicepin": "1234",
            "accessToken": "secret-access",
            "gen": "2",
        })

        self.assertEqual(cleaned["blueLinkServicePin"], "***")
        self.assertEqual(cleaned["bluelinkservicepin"], "***")
        self.assertEqual(cleaned["accessToken"], "***")
        self.assertEqual(cleaned["gen"], "2")

    def test_kia_session_headers_are_masked(self):
        cleaned = clean({"sid": "secret-sid", "rmtoken": "secret-rm", "otpkey": "secret-otp"})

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
        })

        for key in ("pin", "otp_code", "otp", "email", "phone"):
            self.assertEqual(cleaned[key], "***")
        self.assertEqual(cleaned["otp_type"], "SMS")

    def test_vehicle_key_and_cookies_are_masked(self):
        cleaned = clean({
            "Set-Cookie": "session=secret-cookie",
            "payload": {"vehicleSummary": [{"vehicleKey": "secret-vehicle-key", "modelName": "Model"}]},
        })

        self.assertEqual(cleaned["Set-Cookie"], "***")
        self.assertEqual(
            cleaned["payload"]["vehicleSummary"][0],
            {"vehicleKey": "***", "modelName": "Model"},
        )

    def test_raw_response_text_is_masked(self):
        cleaned = clean_text('{"status": {"statusCode": 0}, "payload": {"otpKey": "secret-otp-key"}}')

        self.assertEqual(cleaned, {"status": {"statusCode": 0}, "payload": {"otpKey": "***"}})

    def test_response_text_that_is_not_json_is_left_out(self):
        self.assertNotIn("secret-sid", clean_text("sid=secret-sid"))


class _Reply:
    status = 200

    def __init__(self, payload: dict | None = None, **headers: str) -> None:
        self._body = {"status": OK, "payload": payload or {}}
        self.headers = {"Content-Type": "application/json", **headers}

    async def text(self) -> str:
        return json.dumps(self._body)

    async def json(self) -> dict:
        return self._body


class _BrokenReply(_Reply):
    """A reply whose body is not the usual Kia JSON."""

    def __init__(self, text: str, content_type: str, json_error: Exception | None = None) -> None:
        self._text = text
        self._json_error = json_error
        self.headers = {"Content-Type": content_type}

    async def text(self) -> str:
        return self._text

    async def json(self) -> dict:
        if self._json_error is not None:
            raise self._json_error
        return json.loads(self._text)


class _Session:
    def __init__(self, *replies: _Reply) -> None:
        self.replies = list(replies)

    async def post(self, **_kwargs) -> _Reply:
        return self.replies.pop(0)


class KiaLoginLogTests(unittest.IsolatedAsyncioTestCase):
    """Kia login with made-up replies. Nothing is sent to Kia."""

    SECRETS = (
        "owner@example.com",
        "555-0100",
        "correct-horse",
        "secret-otp-key",
        "246810",
        "secret-otp-sid",
        "secret-rmtoken",
        "secret-final-sid",
    )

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

    def _assert_no_secrets(self, text: str) -> None:
        for secret in self.SECRETS:
            self.assertNotIn(secret, text)

    async def test_login_with_a_stored_session_does_not_log_the_session_id(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}, sid="secret-final-sid"))

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await kia.login()

        self.assertEqual(kia.session_id, "secret-final-sid")
        self._assert_no_secrets("\n".join(logs.output))
        self.assertIn("Session ID returned: True", "\n".join(logs.output))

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
        self._assert_no_secrets("\n".join(logs.output))
        # The reply is still logged, with the values masked.
        self.assertIn("'otpKey': '***'", "\n".join(logs.output))

    async def test_login_error_without_a_session_id_hides_the_reply_values(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}, rmtoken="secret-rmtoken"))

        with self.assertRaises(AuthError) as raised:
            await kia.login()

        self._assert_no_secrets(str(raised.exception))
        self.assertIn("'statusCode': 0", str(raised.exception))

    async def test_otp_error_with_a_missing_token_hides_the_headers(self):
        kia = self._kia(_Reply(sid="secret-otp-sid"))
        kia.otp_key = "secret-otp-key"
        kia.otp_xid = "xid-1"

        with self.assertRaises(AuthError) as raised:
            await kia._verify_otp("246810")

        self._assert_no_secrets(str(raised.exception))

    async def test_final_login_error_hides_the_reply_values(self):
        kia = self._kia(_Reply({"email": "owner@example.com"}))

        with self.assertRaises(AuthError) as raised:
            await kia._complete_login_with_otp("secret-otp-sid", "secret-rmtoken")

        self._assert_no_secrets(str(raised.exception))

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

        self._assert_no_secrets(logged)
        self.assertIn("HTTP 200, Content-Type: text/html", logged)

    async def test_reply_with_the_wrong_content_type_is_masked(self):
        error = ContentTypeError(
            SimpleNamespace(real_url="https://kia.invalid/authUser"), (), status=200
        )
        logged = await self._login_log(
            _BrokenReply('{"otpKey": "secret-otp-key"}', "application/json", error), AuthError
        )

        self._assert_no_secrets(logged)
        self.assertIn("HTTP 200, Content-Type: application/json", logged)
        self.assertIn("'otpKey': '***'", logged)

    async def test_reply_in_an_unknown_shape_is_masked(self):
        logged = await self._login_log(
            _BrokenReply('{"payload": {"otpKey": "secret-otp-key"}}', "application/json"),
            ClientError,
        )

        self._assert_no_secrets(logged)
        self.assertIn("error: unknown error response", logged)
        self.assertIn("HTTP 200, Content-Type: application/json", logged)

    async def test_cached_status_does_not_log_the_vehicle_key(self):
        kia = self._kia(_Reply({"vehicleInfoList": [{"lastVehicleInfo": {}}]}))
        kia.session_id = "secret-final-sid"
        kia.vehicles = [{"vehicleIdentifier": "veh-1", "vehicleKey": "secret-vehicle-key"}]

        with self.assertLogs("ha_kia_hyundai.kia_hyundai_api", logging.DEBUG) as logs:
            await kia.get_cached_vehicle_status("veh-1")

        self.assertNotIn("secret-vehicle-key", "\n".join(logs.output))
        self.assertIn("Getting cached status for vehicle_id=veh-1", "\n".join(logs.output))


class DiagnosticsRedactionTests(unittest.TestCase):
    """diagnostics.py needs Home Assistant to import, so read its source."""

    def test_config_entry_secrets_are_in_the_redaction_set(self):
        tree = ast.parse((COMPONENT_ROOT / "diagnostics.py").read_text())
        redacted: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and any(getattr(t, "id", "") == "TO_REDACT" for t in node.targets)
            ):
                redacted = {getattr(e, "id", getattr(e, "value", "")) for e in node.value.elts}

        for name in ("CONF_PASSWORD", "CONF_PIN", "CONF_REFRESH_TOKEN", "CONF_DEVICE_ID"):
            self.assertIn(name, redacted)


def _integration_log(caplog) -> str:
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(INTEGRATION_LOGGER)
    )


@needs_home_assistant
async def test_kia_setup_does_not_log_the_password_or_code(
    hass, monkeypatch, caplog, enable_custom_integrations
):
    class FakeKia:
        device_id = "device-1"
        refresh_token = "refresh-1"
        vehicles = [{"vehicleIdentifier": "veh-1", "nickName": "Car"}]

        def __init__(self, otp_callback, **_kwargs) -> None:
            self.otp_callback = otp_callback

        async def login(self) -> None:
            choice = await self.otp_callback(
                {"stage": "choose_destination", "hasEmail": True, "hasPhone": True}
            )
            await self.otp_callback({"stage": "input_code", **choice})

        async def get_vehicles(self) -> None:
            return None

    monkeypatch.setattr("custom_components.ha_kia_hyundai.config_flow.UsKia", FakeKia)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)

    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"brand": "kia"})
    result = await flow.async_configure(
        result["flow_id"],
        {"username": "owner@example.com", "password": "correct-horse", "otp_type": "SMS"},
    )
    assert result["step_id"] == "otp_code"
    result = await flow.async_configure(
        result["flow_id"], {"otp_code": "246810", "otp_type": "SMS"}
    )
    assert result["step_id"] == "confirm_vehicles"

    logged = _integration_log(caplog)
    assert "correct-horse" not in logged
    assert "246810" not in logged
    assert "Kia credentials step with input" in logged
    assert "'otp_type': 'SMS'" in logged


@needs_home_assistant
async def test_bluelink_setup_does_not_log_the_password_or_pin(
    hass, monkeypatch, caplog, enable_custom_integrations
):
    class FakeHyundai:
        device_id = "device-1"

        def __init__(self, **_kwargs) -> None:
            pass

        async def login(self) -> None:
            raise FlowAuthError("invalid credentials")

    monkeypatch.setattr("custom_components.ha_kia_hyundai.config_flow.UsHyundai", FakeHyundai)
    caplog.set_level(logging.DEBUG, logger=INTEGRATION_LOGGER)

    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"brand": "hyundai"})
    result = await flow.async_configure(
        result["flow_id"],
        {"username": "owner@example.com", "password": "correct-horse", "pin": "4321"},
    )
    assert result["errors"] == {"base": "auth"}

    logged = _integration_log(caplog)
    assert "correct-horse" not in logged
    assert "4321" not in logged
    assert "Hyundai credentials step with input" in logged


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
    # What is useful for a bug report is still there.
    assert diagnostics["entry"]["data"]["vehicles"][0]["model"] == "Model"
    state = diagnostics["vehicles"]["veh-1"]["device"]["entities"][tracker.entity_id]["state"]
    assert state["state"] == "not_home"
    assert state["attributes"]["source_type"] == "gps"


if __name__ == "__main__":
    unittest.main()
