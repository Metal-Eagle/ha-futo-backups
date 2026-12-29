"""Setting up FUTO Backups in the interface."""

import asyncio
from collections.abc import Mapping
import logging
import secrets
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import async_make_restic
from .api import FutoApi, FutoError
from .const import CONF_CAN_REPORT, CONF_KEY, CONF_REPOSITORY, CONF_TOKEN_ID, DOMAIN
from .restic import ResticError, WrongKeyError

_LOGGER = logging.getLogger(__name__)

# Without 0, 1, 8, 9, B, I, L and O, which are easy to misread on paper.
_ALPHABET = "234567ACDEFGHJKMNPQRSTUVWXYZ"
_REPEAT = "repeat"
_NAME = "Home Assistant"
_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def new_key() -> str:
    """Make a recovery key of 8 groups of 4 characters (about 153 bits)."""
    return "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(8))


def clean_key(text: str) -> str:
    """Accept a key typed without dashes or in small letters."""
    letters = "".join(char for char in text.upper() if char.isalnum())
    return "-".join(letters[i : i + 4] for i in range(0, len(letters), 4))


class FutoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Signs in, then makes or reopens a backup."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._api: FutoApi
        self._login: dict[str, Any] = {}
        self._login_task: asyncio.Task[None] | None = None
        self._key = new_key()
        self._repository: str | None = None

    @callback
    def async_remove(self) -> None:
        """End the sign-in when the setup is done or closed: it can do more than the token."""
        if self._login_task is None:
            return
        if not self._login_task.done():
            self._login_task.cancel()
        elif not self._login_task.cancelled() and self._login_task.exception() is None:
            self.hass.async_create_task(self._api.logout())

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Sign in at FUTO with a code."""
        if self._login_task is None:
            # Its own session, so the sign-in cookies stay out of the one other integrations share.
            self._api = FutoApi(async_create_clientsession(self.hass))
            try:
                self._login = await self._api.start_login()
            except FutoError as err:
                _LOGGER.warning("%s", err)
                return self.async_abort(reason="cannot_connect")
            self._login_task = self.hass.async_create_task(self._api.finish_login(self._login))
        if not self._login_task.done():
            return self.async_show_progress(
                step_id="user",
                progress_action="login",
                description_placeholders={
                    "url": self._login.get("verificationUriComplete") or self._login["verificationUri"],
                    "code": self._login["userCode"],
                },
                progress_task=self._login_task,
            )
        if err := self._login_task.exception():
            _LOGGER.warning("Signing in at FUTO failed: %s", err or type(err).__name__)
            return self.async_show_progress_done(next_step_id="login_failed")
        next_step = "reauth_finish" if self.source == SOURCE_REAUTH else "choose"
        return self.async_show_progress_done(next_step_id=next_step)

    async def async_step_login_failed(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The code was refused or too old."""
        return self.async_abort(reason="login_failed")

    async def async_step_choose(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start new or go on with an old backup."""
        return self.async_show_menu(step_id="choose", menu_options=["new", "existing"])

    async def async_step_new(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show a new recovery key and make the backup once it has been saved."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if clean_key(user_input[_REPEAT]) != self._key:
                errors[_REPEAT] = "key_differs"
            else:
                try:
                    # Kept for a second try, so an error does not leave empty backups behind.
                    self._repository = self._repository or await self._api.create_repository(_NAME)
                    restic = await async_make_restic(self.hass, self._api, self._repository, self._key)
                    await restic.init()
                except (FutoError, ResticError) as err:
                    _LOGGER.error("Could not make the backup: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    return await self._finish(self._repository, self._key)
        return self.async_show_form(
            step_id="new",
            data_schema=vol.Schema({vol.Required(_REPEAT): _KEY_SELECTOR}),
            errors=errors,
            description_placeholders={"key": self._key},
        )

    async def async_step_existing(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Open a backup made by this integration, for example on a new machine."""
        errors: dict[str, str] = {}
        if user_input is not None:
            repository, key = user_input[CONF_REPOSITORY], clean_key(user_input[CONF_KEY])
            try:
                restic = await async_make_restic(self.hass, self._api, repository, key)
                await restic.check_key()
            except WrongKeyError:
                errors[CONF_KEY] = "wrong_key"
            except (FutoError, ResticError) as err:
                _LOGGER.error("Could not open the backup: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return await self._finish(repository, key)
        try:
            repositories = await self._api.repositories()
        except FutoError:
            return self.async_abort(reason="cannot_connect")
        options = [
            SelectOptionDict(value=item["id"], label=f"{item['name']} ({item['id'][:8]})") for item in repositories
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_REPOSITORY): SelectSelector(SelectSelectorConfig(options=options)),
                vol.Required(CONF_KEY): _KEY_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="existing",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def _finish(self, repository: str, key: str) -> ConfigFlowResult:
        await self.async_set_unique_id(repository)
        self._abort_if_unique_id_configured()
        try:
            token_id, token = await self._api.create_token(_NAME)
        except FutoError as err:
            _LOGGER.error("Could not make a token: %s", err)
            return self.async_abort(reason="cannot_connect")
        return self.async_create_entry(
            title="FUTO Backups",
            data={
                CONF_TOKEN: token,
                CONF_TOKEN_ID: token_id,
                CONF_CAN_REPORT: True,
                CONF_REPOSITORY: repository,
                CONF_KEY: key,
            },
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Sign in again when the token no longer works."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Wait for the user, because a code is only valid for 10 minutes."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_step_reauth_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Replace the token."""
        entry = self._get_reauth_entry()
        try:
            ids = [item["id"] for item in await self._api.repositories()]
            if entry.data[CONF_REPOSITORY] not in ids:
                return self.async_abort(reason="other_account")
            token_id, token = await self._api.create_token(_NAME)
        except FutoError as err:
            _LOGGER.error("Could not make a token: %s", err)
            return self.async_abort(reason="cannot_connect")
        if old := entry.data.get(CONF_TOKEN_ID):
            await self._api.delete_token(old)
        return self.async_update_reload_and_abort(
            entry, data_updates={CONF_TOKEN: token, CONF_TOKEN_ID: token_id, CONF_CAN_REPORT: True}
        )
