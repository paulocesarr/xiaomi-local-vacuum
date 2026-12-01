"""Setup by QR code: the user scans it with the Xiaomi Home app. No password is asked for."""

from __future__ import annotations

import asyncio
import logging
import time

import probatio

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.helpers import selector
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api.cloud import QrLogin, Session, XiaomiCloud
from .api.const import MODEL, SERVERS
from .api.errors import CloudError
from .const import (
    CONF_DEVICE_TOKEN,
    CONF_DID,
    CONF_LOCAL_IP,
    CONF_MODEL,
    CONF_SERVER,
    CONF_SERVICE_TOKEN,
    CONF_SSECURITY,
    CONF_USER_ID,
    DEVICE_NAME,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class XiaomiLocalVacuumConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._server = "de"
        self._cloud: XiaomiCloud | None = None
        self._login: QrLogin | None = None
        self._poll: asyncio.Task | None = None

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            self._server = user_input[CONF_SERVER]
            return await self.async_step_scan()
        schema = probatio.Schema({probatio.Required(CONF_SERVER, default=self._server): probatio.In(SERVERS)})
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reauth(self, entry_data) -> ConfigFlowResult:
        self._server = entry_data[CONF_SERVER]
        return await self.async_step_scan()

    async def async_step_scan(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        try:
            if user_input is not None and self._poll is not None:
                if not self._poll.done():
                    errors["base"] = "not_confirmed"
                elif self._poll.result() is not None:
                    return await self._async_finish()
            if self._login is None or (self._poll.done() and time.monotonic() >= self._login.expires_at):
                await self._async_new_qr()
        except CloudError as err:
            # Without this the flow aborts silently. Client errors never hold URLs or tokens.
            _LOGGER.warning("QR code sign-in failed: %s", err)
            self._cancel_poll()
            self._login = None
            return self.async_abort(reason="cannot_connect")
        code = selector.QrCodeSelector(
            config=selector.QrCodeSelectorConfig(
                data=self._login.qr_text,
                scale=5,
                error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
            )
        )
        schema = probatio.Schema({probatio.Optional("qr"): code})
        return self.async_show_form(step_id="scan", data_schema=schema, errors=errors)

    async def _async_new_qr(self) -> None:
        if self._cloud is None:
            # A private HTTP session keeps the sign-in cookies away from other integrations.
            self._cloud = XiaomiCloud(async_create_clientsession(self.hass), self._server)
        self._login = await self._cloud.start_qr_login()
        # Polling starts right away, so a request is already waiting when the user confirms.
        self._poll = self.hass.async_create_background_task(
            self._async_wait_for_scan(self._cloud, self._login), "xiaomi_local_vacuum_qr_login"
        )

    @staticmethod
    async def _async_wait_for_scan(cloud: XiaomiCloud, login: QrLogin) -> Session | None:
        while time.monotonic() < login.expires_at:
            if (session := await cloud.finish_qr_login(login)) is not None:
                return session
            await asyncio.sleep(1)
        return None

    def _cancel_poll(self) -> None:
        if self._poll is not None:
            self._poll.cancel()

    @callback
    def async_remove(self) -> None:
        """Stop polling when the flow is closed or finished."""
        self._cancel_poll()

    async def _async_finish(self) -> ConfigFlowResult:
        vacuums = await self._cloud.find_vacuums()
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            vacuums = [d for d in vacuums if str(d.get("did")) == entry.data[CONF_DID]]
        if not vacuums:
            return self.async_abort(reason="no_vacuum")
        # One robot per setup: with several, the first one not configured yet is added.
        configured = {e.unique_id for e in self._async_current_entries()}
        device = next((d for d in vacuums if str(d.get("did")) not in configured), vacuums[0])
        session = self._cloud.session
        data = {
            CONF_SERVER: self._server,
            CONF_USER_ID: session.user_id,
            CONF_SSECURITY: session.ssecurity,
            CONF_SERVICE_TOKEN: session.service_token,
            CONF_MODEL: device.get("model"),
            CONF_DID: str(device.get("did")),
            CONF_LOCAL_IP: device.get("localip"),
            CONF_DEVICE_TOKEN: device.get("token"),
        }
        await self.async_set_unique_id(data[CONF_DID])
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch()
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        self._abort_if_unique_id_configured()
        # 2026-12-06: the first supported model keeps its name. Other models use the name from the app.
        title = DEVICE_NAME if data[CONF_MODEL] == MODEL else str(device.get("name") or data[CONF_MODEL])
        return self.async_create_entry(title=title, data=data)
