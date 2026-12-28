"""FUTO Backups as a backup location in Home Assistant."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from .api import FutoApi, FutoAuthError, FutoError
from .const import CONF_CAN_REPORT, CONF_KEY, CONF_REPOSITORY, DOMAIN
from .coordinator import FutoCoordinator
from .restic import Restic, ResticError, WrongKeyError, async_get_restic

DATA_LISTENERS: HassKey[list[Callable[[], None]]] = HassKey(f"{DOMAIN}.listeners")
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


@dataclass
class FutoData:
    """What a loaded entry keeps."""

    restic: Restic
    api: FutoApi
    repository_id: str
    coordinator: FutoCoordinator
    # Uploading and deleting must not happen at the same time.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


type FutoConfigEntry = ConfigEntry[FutoData]


async def async_make_restic(hass: HomeAssistant, api: FutoApi, repository_id: str, key: str) -> Restic:
    """Return restic for one FUTO repository."""
    return Restic(await async_get_restic(hass), lambda: api.restic_url(repository_id), key)


async def async_setup_entry(hass: HomeAssistant, entry: FutoConfigEntry) -> bool:
    """Connect to FUTO."""
    api = FutoApi(async_get_clientsession(hass), entry.data[CONF_TOKEN])
    try:
        restic = await async_make_restic(hass, api, entry.data[CONF_REPOSITORY], entry.data[CONF_KEY])
        await restic.check_key()
    except FutoAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except WrongKeyError as err:
        raise ConfigEntryError(str(err)) from err
    except (FutoError, ResticError) as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = FutoCoordinator(hass, entry, api)
    # Without the first statistics, backups still work.
    await coordinator.async_refresh()
    entry.runtime_data = FutoData(restic, api, entry.data[CONF_REPOSITORY], coordinator)
    if not entry.data.get(CONF_CAN_REPORT):
        # Backups work, but FUTO's site keeps saying "Never backed up" until there is a new token.
        entry.async_start_reauth(hass)

    def notify() -> None:
        for listener in list(hass.data.get(DATA_LISTENERS, [])):
            listener()

    entry.async_on_unload(entry.async_on_state_change(notify))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: FutoConfigEntry) -> bool:
    """Disconnect. Nothing at FUTO is deleted."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
