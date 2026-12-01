"""Fetches the map from the Xiaomi cloud, which is the only place it can be read from.

A copy of the picture and the room list is kept in Home Assistant, so both still work after a
restart without internet. The copy is the floor plan of the home: it is stored in a file only
its owner can read, and it is deleted with the integration.
"""

from __future__ import annotations

import base64
import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api.cloud import Session, XiaomiCloud
from .api.errors import AuthError, VacuumError
from .api.profile import Profile
from .api.vacuum_map import VacuumMap, map_from_download
from .const import CONF_DID, CONF_SERVER, CONF_SERVICE_TOKEN, CONF_SSECURITY, CONF_USER_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)
UPDATE_INTERVAL = timedelta(minutes=5)
STORAGE_VERSION = 1


def map_store(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.map", private=True)


def cloud_for(hass: HomeAssistant, entry: ConfigEntry) -> XiaomiCloud:
    data = entry.data
    session = Session(data[CONF_USER_ID], data[CONF_SSECURITY], data[CONF_SERVICE_TOKEN])
    return XiaomiCloud(async_get_clientsession(hass), data[CONF_SERVER], session)


class MapCoordinator(DataUpdateCoordinator[VacuumMap]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, profile: Profile) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN}_map", update_interval=UPDATE_INTERVAL
        )
        self._cloud = cloud_for(hass, entry)
        self._did: str = entry.data[CONF_DID]
        # 2026-12-06: where the map file names appear, and the key that decrypts them, depend on the model.
        self._profile = profile
        self._history = (
            ("prop", ".".join(map(str, profile.map_property))),
            ("event", ".".join(map(str, profile.map_event))),
        )
        self._latest: str | None = None
        self.updated_at = None
        self._store = map_store(hass, entry)

    async def async_load_copy(self) -> bool:
        """Restore the saved map. The date stays the one of the download."""
        try:
            saved = await self._store.async_load()
            if not saved:
                return False
            copy = VacuumMap(
                base64.b64decode(saved["png"]),
                dict(saved["rooms"]),
                # A copy made before the shapes existed has none until the next download.
                dict(saved.get("shapes") or {}),
                tuple(saved.get("shape_size") or (0, 0)),
                # 2026-11-30: needed to place zones.
                tuple(saved.get("calibration") or ()),
                dict(saved.get("labels") or {}),
            )
            updated_at = dt_util.parse_datetime(saved["updated_at"], raise_on_error=True)
        except Exception as err:  # noqa: BLE001 - a damaged copy must not stop local control
            _LOGGER.warning("The saved map could not be read (%s)", type(err).__name__)
            return False
        self.data, self.updated_at = copy, updated_at
        return True

    async def _async_update_data(self) -> VacuumMap:
        try:
            names = await self._cloud.map_objects(self._did, keys=self._history)
            if not names:
                raise UpdateFailed("the cloud has no map yet")
            # Nothing new: no download needed.
            if self.data is not None and names[0] == self._latest:
                return self.data
            failure: VacuumError | None = None
            # Newest first. Some files are unreadable, so older ones are the fallback.
            for name in names[:3]:
                try:
                    blob = await self._cloud.download_object(name)
                    result = await self.hass.async_add_executor_job(
                        map_from_download,
                        blob,
                        name.partition(",")[2] or None,
                        self.hass.config.language,
                        self._profile.map_iv,
                    )
                except AuthError:
                    raise
                except VacuumError as err:
                    failure = err
                    continue
                self._latest = names[0]
                # An unchanged map keeps its date and is not written again.
                if result != self.data:
                    self.updated_at = dt_util.utcnow()
                    await self._store.async_save(
                        {
                            "png": base64.b64encode(result.png).decode(),
                            "rooms": result.rooms,
                            "shapes": result.shapes,
                            "shape_size": list(result.shape_size),
                            "calibration": list(result.calibration),
                            "labels": result.labels,
                            "updated_at": self.updated_at.isoformat(),
                        }
                    )
                return result
            raise UpdateFailed(str(failure))
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from None
        except VacuumError as err:
            raise UpdateFailed(str(err)) from None
