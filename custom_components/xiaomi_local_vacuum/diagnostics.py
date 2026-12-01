"""Diagnostics download. Everything that identifies the account or the robot is redacted."""

from __future__ import annotations

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import VacuumConfigEntry
from .const import (
    CONF_DEVICE_TOKEN,
    CONF_DID,
    CONF_LOCAL_IP,
    CONF_SERVICE_TOKEN,
    CONF_SSECURITY,
    CONF_USER_ID,
)

TO_REDACT = {CONF_DEVICE_TOKEN, CONF_DID, CONF_LOCAL_IP, CONF_SERVICE_TOKEN, CONF_SSECURITY, CONF_USER_ID}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: VacuumConfigEntry) -> dict:
    return {"entry": async_redact_data(dict(entry.data), TO_REDACT), "data": entry.runtime_data.data}
