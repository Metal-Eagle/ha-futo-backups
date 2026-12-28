"""Runs restic, the program that encrypts and stores the backups."""

import asyncio
import bz2
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import tempfile
from typing import Any

from aiohttp import ClientError, ClientTimeout

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, RESTIC_SHA256, RESTIC_VERSION

_LOGGER = logging.getLogger(__name__)

_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
_CHUNK = 1024 * 1024
_WRONG_PASSWORD = 12
_INSTALL_LOCK = asyncio.Lock()


class ResticError(HomeAssistantError):
    """Restic failed."""


class WrongKeyError(ResticError):
    """The recovery key does not open this backup."""


def _install(path: Path, archive: bytes, sha256: str) -> None:
    if hashlib.sha256(archive).hexdigest() != sha256:
        raise ResticError("The downloaded restic program has the wrong checksum")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_bytes(bz2.decompress(archive))
    part.chmod(0o755)
    part.replace(path)


async def async_get_restic(hass: HomeAssistant) -> str:
    """Return the path of restic, and download it the first time."""
    if (arch := _ARCH.get(platform.machine())) is None:
        raise ResticError(f"This processor is not supported: {platform.machine()}")

    # Home Assistant leaves .cache out of its backups.
    path = Path(hass.config.path(".cache", DOMAIN, f"restic-{RESTIC_VERSION}"))
    async with _INSTALL_LOCK:
        if not await hass.async_add_executor_job(path.is_file):
            url = (
                "https://github.com/restic/restic/releases/download/"
                f"v{RESTIC_VERSION}/restic_{RESTIC_VERSION}_linux_{arch}.bz2"
            )
            try:
                async with async_get_clientsession(hass).get(
                    url, timeout=ClientTimeout(total=300)
                ) as response:
                    response.raise_for_status()
                    archive = await response.read()
            except (ClientError, TimeoutError) as err:
                raise ResticError(f"Could not download restic: {err}") from err
            await hass.async_add_executor_job(_install, path, archive, RESTIC_SHA256[arch])
    return str(path)


def _message(stderr: bytes) -> str:
    """The last thing restic said. It never prints the password in its address."""
    lines = stderr.decode(errors="replace").strip().splitlines()
    return lines[-1][:300] if lines else "no message"


class Restic:
    """One restic repository."""

    def __init__(self, binary: str, get_url: Callable[[], Awaitable[str]], password: str) -> None:
        """Keep what is needed to start restic."""
        self._binary = binary
        self._get_url = get_url
        self._password = password

    async def _start(self, *args: str, stdin: int = asyncio.subprocess.DEVNULL) -> asyncio.subprocess.Process:
        # Secrets go through the environment: the command line is visible to other programs.
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": tempfile.gettempdir(),
            "TMPDIR": tempfile.gettempdir(),
            "RESTIC_CACHE_DIR": os.path.join(tempfile.gettempdir(), f"{DOMAIN}_cache"),
            "RESTIC_REPOSITORY": await self._get_url(),
            "RESTIC_PASSWORD": self._password,
            # Leave processor time for Home Assistant.
            "GOMAXPROCS": "2",
        }
        return await asyncio.create_subprocess_exec(
            self._binary,
            *args,
            stdin=stdin,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

    @staticmethod
    async def _stop(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    @staticmethod
    def _check(process: asyncio.subprocess.Process, stderr: bytes) -> None:
        if process.returncode == _WRONG_PASSWORD:
            raise WrongKeyError("The recovery key does not open this backup")
        if process.returncode:
            raise ResticError(f"restic failed ({process.returncode}): {_message(stderr)}")

    async def _run(self, *args: str) -> bytes:
        process = await self._start(*args)
        try:
            stdout, stderr = await process.communicate()
        finally:
            await self._stop(process)
        self._check(process, stderr)
        return stdout

    async def init(self) -> None:
        """Make the repository."""
        await self._run("init")

    async def check_key(self) -> None:
        """Raise when the password does not open the repository."""
        await self._run("cat", "config", "--no-lock")

    async def snapshots(self, tag: str) -> list[dict[str, Any]]:
        """Return the snapshots with this tag."""
        return json.loads(await self._run("snapshots", "--json", "--no-lock", "--tag", tag)) or []

    async def forget(self, snapshot_id: str) -> None:
        """Delete a snapshot and free its space."""
        await self._run("unlock")  # Only removes locks of programs that no longer run.
        await self._run("forget", "--prune", "--retry-lock", "5m", snapshot_id)

    async def save(
        self,
        stream: AsyncIterator[bytes],
        filename: str,
        tags: list[str],
        size: int,
        on_progress: Callable[[int], None],
    ) -> None:
        """Save a stream as a snapshot with one file."""
        await self._run("unlock")
        args = ["backup", "--quiet", "--stdin", "--stdin-filename", filename]
        args += ["--host", "homeassistant", "--retry-lock", "5m"]
        for tag in tags:
            args += ["--tag", tag]
        process = await self._start(*args, stdin=asyncio.subprocess.PIPE)
        assert process.stdin and process.stdout and process.stderr
        output = asyncio.gather(process.stdout.read(), process.stderr.read())
        sent = 0
        try:
            try:
                async for chunk in stream:
                    process.stdin.write(chunk)
                    await process.stdin.drain()
                    sent += len(chunk)
                    on_progress(sent)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Restic stopped early; its own message says why.
            else:
                # Closing stdin tells restic that the file is complete, so be sure that it is.
                if sent != size:
                    raise ResticError(f"The backup has {sent} bytes instead of {size}")
                process.stdin.close()
            _, stderr = await output
            await process.wait()
        finally:
            # After an error or cancel: kill restic before it can save half a backup.
            await self._stop(process)
            if not output.done():
                output.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await output
        self._check(process, stderr)

    async def load(self, snapshot_id: str, filename: str) -> AsyncIterator[bytes]:
        """Read back the file of a snapshot."""
        process = await self._start("dump", "--no-lock", snapshot_id, f"/{filename}")
        assert process.stdout and process.stderr
        errors = asyncio.ensure_future(process.stderr.read())
        try:
            while chunk := await process.stdout.read(_CHUNK):
                yield chunk
            stderr = await errors
            await process.wait()
            self._check(process, stderr)
        finally:
            await self._stop(process)
            errors.cancel()
