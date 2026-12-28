"""The part of FUTO's web API that this integration needs."""

import asyncio
from contextlib import suppress
import logging
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.exceptions import HomeAssistantError

from .const import API_URL

_LOGGER = logging.getLogger(__name__)


SCOPES = ["repositories:write", "metrics:write"]


class FutoError(HomeAssistantError):
    """FUTO could not be reached or refused the request."""


class FutoAuthError(FutoError):
    """The token or sign-in is wrong, expired or may not do this."""


class FutoApi:
    """Talks to FUTO with an API token, or during setup with a sign-in."""

    def __init__(self, session: ClientSession, token: str | None = None) -> None:
        """Keep the session and token."""
        self._session = session
        self._token = token

    @property
    def _headers(self) -> dict[str, str]:
        if self._token is None:
            return {}
        if self._token.startswith("fbt_"):
            return {"Authorization": f"Bearer {self._token}"}
        return {"Cookie": f"yucca-access-token={self._token}"}

    async def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> Any:
        try:
            async with self._session.request(
                method,
                f"{API_URL}{path}",
                json=json,
                headers=self._headers,
                allow_redirects=False,
                timeout=ClientTimeout(total=30),
            ) as response:
                if response.status in (401, 403):
                    raise FutoAuthError("FUTO refused the sign-in")
                if response.status >= 400:
                    # The body can explain it, for example a problem with the bill.
                    text = (await response.text())[:200]
                    raise FutoError(f"FUTO answered {response.status}: {text}")
                return await response.json() if response.content_type == "application/json" else None
        except (ClientError, TimeoutError, ValueError) as err:
            raise FutoError(f"Could not reach FUTO: {err or type(err).__name__}") from err

    async def repositories(self) -> list[dict[str, Any]]:
        """Every backup in the account."""
        return (await self._request("GET", "/repository"))["repositories"]

    async def create_repository(self, name: str) -> str:
        """Make an empty backup and return its id."""
        result = await self._request("POST", "/repository", {"name": name, "worm": False})
        return result["repository"]["id"]

    async def restic_url(self, repository_id: str) -> str:
        """Return the address for restic. It holds a password that is valid for about a day."""
        return (await self._request("POST", f"/repository/{repository_id}/restic"))["url"]

    async def _report(self, repository_id: str, step: str, json: dict[str, Any] | None = None) -> None:
        """FUTO's site only knows what is reported here. A backup must never fail because of it."""
        try:
            await self._request("POST", f"/metrics/submit/{repository_id}/backup/{step}", json)
        except FutoError as err:
            _LOGGER.warning("Could not report the %s of the backup to FUTO: %s", step, err)

    async def report_start(self, repository_id: str) -> None:
        """Tell FUTO that a backup started."""
        await self._report(repository_id, "start")

    async def report_end(self, repository_id: str, status: str, duration: float) -> None:
        """Tell FUTO how a backup ended: complete, failed or cancelled."""
        await self._report(repository_id, "end", {"status": status, "durationMs": round(duration * 1000)})

    async def start_login(self) -> dict[str, Any]:
        """Ask for a code that the user can approve at FUTO."""
        return await self._request("POST", "/auth/oidc/device/authorize")

    async def finish_login(self, login: dict[str, Any]) -> None:
        """Wait until the user has approved the code, and use that sign-in from now on."""
        wait = login.get("interval") or 5
        async with asyncio.timeout(login["expiresIn"]):
            while True:
                await asyncio.sleep(wait)
                try:
                    result = await self._request(
                        "POST", "/auth/oidc/device/token", {"deviceCode": login["deviceCode"]}
                    )
                except FutoAuthError:
                    raise
                except FutoError:
                    continue  # A short network problem; the code stays valid.
                if result["status"] == "SUCCESS":
                    self._token = result["accessToken"]
                    return
                if result["status"] == "FAILURE":
                    raise FutoAuthError(f"FUTO did not sign in: {result.get('reason')}")
                if result["status"] == "SLOW_DOWN":
                    wait += 5

    async def create_token(self, name: str) -> tuple[str, str]:
        """Make a token that can only use and report backups. Return its id and the token."""
        result = await self._request(
            "POST", "/api-tokens", {"name": name, "scopes": SCOPES, "expiresAt": None}
        )
        return result["token"]["id"], result["secret"]

    async def delete_token(self, token_id: str) -> None:
        """Delete a token, if it still exists."""
        with suppress(FutoError):
            await self._request("DELETE", f"/api-tokens/{token_id}")

    async def logout(self) -> None:
        """End the sign-in."""
        with suppress(FutoError):
            await self._request("GET", "/auth/logout")
