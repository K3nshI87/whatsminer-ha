"""Configure and reauthenticate miners from the Home Assistant UI."""
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow

from .api import DEFAULT_AUTH, AuthenticationError, MinerApi, MinerApiError, normalize_host, validate_auth
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN


class WhatsminerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._config = {}
        self._reauth_entry = None

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                user_input["host"] = normalize_host(user_input["host"])
            except ValueError:
                errors["host"] = "invalid_host"
            else:
                self._config = DEFAULT_AUTH | dict(user_input)
                if user_input["auth_mode"] in ("basic", "form"):
                    return await self._finish()
                return await self.async_step_login()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("host"): str,
            vol.Required("username", default="admin"): str,
            vol.Required("password"): str,
            vol.Required("auth_mode", default="form"): vol.In({
                "basic": "HTTP Basic", "json": "POST JSON (cookie / Bearer)",
                "form": "POST form (/admin/login)",
            }),
            vol.Required("scan_interval", default=DEFAULT_SCAN_INTERVAL): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
        }), errors=errors)

    async def async_step_login(self, user_input=None):
        errors = {}
        if user_input is not None:
            self._config.update(user_input)
            try:
                validate_auth(self._config)
            except ValueError:
                errors["base"] = "invalid_auth_config"
            else:
                return await self._finish(step_id="login")
        return self.async_show_form(step_id="login", data_schema=vol.Schema({
            vol.Required("login_path", default=DEFAULT_AUTH["login_path"]): str,
            vol.Required("username_field", default="username"): str,
            vol.Required("password_field", default="password"): str,
            vol.Optional("token_field", default=""): str,
        }), errors=errors)

    async def _finish(self, step_id="user"):
        api = MinerApi(self._config)
        try:
            data = await api.async_get_data()
        except AuthenticationError:
            error = "invalid_auth"
        except (MinerApiError, ValueError):
            error = "cannot_connect"
        else:
            unique = data.mac.lower().replace(":", "").replace("-", "") if data.mac else self._config["host"]
            await self.async_set_unique_id(unique)
            if self._reauth_entry is not None:
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(self._reauth_entry, data_updates=self._config)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=f"Whatsminer {api.host}", data=self._config)
        finally:
            await api.async_close()
        # Preserve submitted fields so failed logins can be corrected.
        if step_id == "reauth_confirm":
            fields = ("username", "password")
        elif step_id == "user":
            fields = ("host", "username", "password", "auth_mode", "scan_interval")
        else:
            fields = ("login_path", "username_field", "password_field", "token_field")
        schema = {vol.Required(key, default=self._config.get(key, "")): str for key in fields}
        if step_id == "user":
            schema[vol.Required("scan_interval", default=self._config["scan_interval"])] = vol.All(vol.Coerce(int), vol.Range(min=10, max=3600))
            schema[vol.Required("auth_mode", default=self._config["auth_mode"])] = vol.In(["basic", "json", "form"])
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), errors={"base": error})

    async def async_step_reauth(self, entry_data):
        self._reauth_entry = self._get_reauth_entry()
        self._config = dict(entry_data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        if user_input is not None:
            self._config.update(user_input)
            return await self._finish(step_id="reauth_confirm")
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({
            vol.Required("username", default=self._config.get("username", "")): str,
            vol.Required("password"): str,
        }))
