"""Serves the dashboard card and loads it in the Home Assistant interface."""

from __future__ import annotations

import json
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

HERE = Path(__file__).parent
FILE_NAME = "xiaomi-local-vacuum-card.js"
CARD_URL = f"/{DOMAIN}_static/{FILE_NAME}"


async def async_register_card(hass: HomeAssistant) -> None:
    """Publish the one JavaScript file. It holds no data, so it is served without sign-in."""
    if "frontend" not in hass.config.components:
        return
    from homeassistant.components.frontend import add_extra_js_url

    manifest = await hass.async_add_executor_job((HERE / "manifest.json").read_text)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(HERE / "frontend" / FILE_NAME), True)]
    )
    # The version in the address makes browsers load a new card after an update.
    add_extra_js_url(hass, f"{CARD_URL}?v={json.loads(manifest)['version']}")
