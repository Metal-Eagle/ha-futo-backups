"""The backup location."""

import asyncio
import base64
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
import json
import logging
from time import monotonic
from typing import Any
import zlib

from homeassistant.components.backup import (
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
)
from homeassistant.core import HomeAssistant, callback

from . import DATA_LISTENERS, FutoConfigEntry
from .api import FutoAuthError, FutoError
from .const import DOMAIN
from .restic import ResticError

_LOGGER = logging.getLogger(__name__)

_TAG = "homeassistant-backup"
_META = "meta="
_FILENAME = "backup.tar"


async def async_get_backup_agents(hass: HomeAssistant, **kwargs: Any) -> list[BackupAgent]:
    """Return one backup location for each loaded entry."""
    return [FutoBackupAgent(hass, entry) for entry in hass.config_entries.async_loaded_entries(DOMAIN)]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant, *, listener: Callable[[], None], **kwargs: Any
) -> Callable[[], None]:
    """Tell Home Assistant when a location is added or removed."""
    listeners = hass.data.setdefault(DATA_LISTENERS, [])
    listeners.append(listener)

    @callback
    def remove() -> None:
        listeners.remove(listener)

    return remove


def _pack(backup: AgentBackup) -> str:
    """Put the details of a backup in a restic tag, which may not contain a comma."""
    data = json.dumps(backup.as_dict(), separators=(",", ":")).encode()
    return _META + base64.urlsafe_b64encode(zlib.compress(data, 9)).decode()


def _unpack(tags: list[str]) -> AgentBackup:
    tag = next(tag for tag in tags if tag.startswith(_META))
    return AgentBackup.from_dict(json.loads(zlib.decompress(base64.urlsafe_b64decode(tag[len(_META) :]))))


class FutoBackupAgent(BackupAgent):
    """Keeps each Home Assistant backup as one restic snapshot at FUTO."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: FutoConfigEntry) -> None:
        """Use the connection of the entry."""
        self._hass = hass
        self._entry = entry
        self._data = entry.runtime_data
        self.name = entry.title
        self.unique_id = entry.entry_id

    @asynccontextmanager
    async def _errors(self, action: str) -> AsyncIterator[None]:
        try:
            yield
        except (FutoError, ResticError) as err:
            if isinstance(err, FutoAuthError):
                self._entry.async_start_reauth(self._hass)
            raise BackupAgentError(f"Could not {action} at FUTO: {err}") from err

    @asynccontextmanager
    async def _reported(self) -> AsyncIterator[None]:
        """Report the backup, so FUTO's site and mails know about it."""
        api, repository_id = self._data.api, self._data.repository_id
        started = monotonic()
        status = "failed"
        try:
            await api.report_start(repository_id)
            yield
            status = "complete"
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            await api.report_end(repository_id, status, monotonic() - started)
            # Show the result in the sensors now.
            self._hass.async_create_task(self._data.coordinator.async_refresh())

    async def _all(self) -> dict[str, tuple[str, AgentBackup]]:
        """Every backup, by its id: the snapshot and the details."""
        async with self._errors("list the backups"):
            snapshots = await self._data.restic.snapshots(_TAG)
        found = {}
        for snapshot in snapshots:
            try:
                backup = _unpack(snapshot["tags"])
            except (StopIteration, ValueError, KeyError, TypeError, zlib.error):
                _LOGGER.warning("Skipped a snapshot without readable details: %s", snapshot.get("short_id"))
                continue
            found[backup.backup_id] = (snapshot["id"], backup)
        return found

    async def _find(self, backup_id: str) -> tuple[str, AgentBackup]:
        if (found := (await self._all()).get(backup_id)) is None:
            raise BackupNotFound(f"Backup {backup_id} not found")
        return found

    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        """Send a backup to FUTO."""
        async with self._errors("save the backup"), self._data.lock, self._reported():
            await self._data.restic.save(
                await open_stream(),
                _FILENAME,
                [_TAG, _pack(backup)],
                backup.size,
                lambda sent: on_progress(bytes_uploaded=sent),
            )

    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        """List the backups at FUTO."""
        return [backup for _, backup in (await self._all()).values()]

    async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup:
        """Return the details of one backup."""
        return (await self._find(backup_id))[1]

    async def async_download_backup(self, backup_id: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """Get a backup back from FUTO."""
        snapshot, _ = await self._find(backup_id)

        async def stream() -> AsyncIterator[bytes]:
            async with self._errors("read the backup"):
                async for chunk in self._data.restic.load(snapshot, _FILENAME):
                    yield chunk

        return stream()

    async def async_delete_backup(self, backup_id: str, **kwargs: Any) -> None:
        """Delete a backup at FUTO."""
        async with self._data.lock:
            snapshot, _ = await self._find(backup_id)
            async with self._errors("delete the backup"):
                await self._data.restic.forget(snapshot)
