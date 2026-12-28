"""Fetches what FUTO knows about every backup in the account."""

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FutoApi, FutoAuthError, FutoError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class FutoCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Every backup in the account, by its id. Not only the one of Home Assistant."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: FutoApi) -> None:
        """Ask every 15 minutes; FUTO itself measures the sizes every 5."""
        super().__init__(
            hass, _LOGGER, config_entry=entry, name="FUTO Backups", update_interval=timedelta(minutes=15)
        )
        self._api = api

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            found = {item["id"]: item for item in await self._api.repositories()}
        except FutoAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except FutoError as err:
            raise UpdateFailed(str(err)) from err
        self._remove_deleted(found)
        return found

    @callback
    def _remove_deleted(self, found: dict[str, dict[str, Any]]) -> None:
        """Remove the devices of backups that were deleted at FUTO."""
        keep = {(DOMAIN, repository_id) for repository_id in found} | {(DOMAIN, self.config_entry.entry_id)}
        devices = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(devices, self.config_entry.entry_id):
            if not device.identifiers & keep:
                devices.async_update_device(device.id, remove_config_entry_id=self.config_entry.entry_id)
