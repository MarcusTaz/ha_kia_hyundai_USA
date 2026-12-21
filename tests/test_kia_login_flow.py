"""Kia setup returns quickly when login fails or a code needs to be resent."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ha_kia_hyundai.const import BRAND_KIA, DOMAIN
from custom_components.ha_kia_hyundai.kia_hyundai_api.errors import AuthError

pytestmark = pytest.mark.asyncio


class FakeKia:
    """Stand-in for UsKia that follows the config-flow OTP callback."""

    instances: list[FakeKia] = []

    def __init__(
        self,
        username: str,
        password: str,
        otp_callback,
        client_session=None,
        **_kwargs,
    ) -> None:
        self.username = username
        self.password = password
        self.otp_callback = otp_callback
        self.device_id = "device-1"
        self.refresh_token = "refresh-1"
        self.vehicles = [
            {
                "vehicleIdentifier": "veh-1",
                "nickName": "EV6",
                "modelName": "EV6",
                "modelYear": "2024",
                "vin": "VIN1",
                "vehicleKey": "key-1",
            }
        ]
        self.sent: list[str] = []
        self.otp_rejected = None
        FakeKia.instances.append(self)

    async def login(self) -> None:
        if self.password != "correct-password":
            raise AuthError("invalid credentials")

        choice = await self.otp_callback(
            {
                "stage": "choose_destination",
                "hasEmail": True,
                "hasPhone": True,
            }
        )
        notify_type = choice["notify_type"]
        self.sent.append(notify_type)

        while True:
            response = await self.otp_callback(
                {"stage": "input_code", "notify_type": notify_type}
            )
            if response.get("resend"):
                notify_type = response["resend"]
                self.sent.append(notify_type)
                continue
            if response.get("otp_code") == "123456":
                return
            if self.otp_rejected is not None:
                self.otp_rejected()

    async def get_vehicles(self) -> None:
        return None


async def _start_kia_login(hass: HomeAssistant, password: str, otp_type: str = "SMS"):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"brand": BRAND_KIA}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "username": "owner@example.com",
            "password": password,
            "otp_type": otp_type,
        },
    )


async def test_wrong_password_returns_to_credentials(
    hass: HomeAssistant, monkeypatch, enable_custom_integrations
):
    """A rejected Kia password shows the credential form again."""
    FakeKia.instances.clear()
    monkeypatch.setattr(
        "custom_components.ha_kia_hyundai.config_flow.UsKia", FakeKia
    )

    result = await _start_kia_login(hass, "wrong-password")

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "kia_credentials"
    assert result["errors"] == {"base": "auth"}


async def test_otp_can_be_resent_by_email(
    hass: HomeAssistant, monkeypatch, enable_custom_integrations
):
    """A blank code resends the OTP with the chosen delivery method."""
    FakeKia.instances.clear()
    monkeypatch.setattr(
        "custom_components.ha_kia_hyundai.config_flow.UsKia", FakeKia
    )

    result = await _start_kia_login(hass, "correct-password", "SMS")
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "otp_code"
    assert FakeKia.instances[-1].sent == ["SMS"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"otp_code": "", "otp_type": "EMAIL"},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "otp_code"
    assert FakeKia.instances[-1].sent == ["SMS", "EMAIL"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"otp_code": "000000", "otp_type": "EMAIL"},
    )
    assert result["step_id"] == "otp_code"
    assert result["errors"] == {"base": "invalid_otp"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"otp_code": "123456", "otp_type": "EMAIL"},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "confirm_vehicles"


async def test_otp_timeout_returns_to_credentials(
    hass: HomeAssistant, monkeypatch, enable_custom_integrations
):
    """An unused code returns to the credential form instead of staying stuck."""
    FakeKia.instances.clear()
    monkeypatch.setattr(
        "custom_components.ha_kia_hyundai.config_flow.UsKia", FakeKia
    )
    monkeypatch.setattr(
        "custom_components.ha_kia_hyundai.config_flow.KIA_OTP_WAIT_SECONDS", 0.2
    )

    result = await _start_kia_login(hass, "correct-password")
    assert result["step_id"] == "otp_code"

    # The login task times out in the background. Submitting afterwards
    # returns to the credential form.
    await asyncio.sleep(0.4)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"otp_code": "", "otp_type": "SMS"},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "kia_credentials"
    assert result["errors"] == {"base": "otp_timeout"}
