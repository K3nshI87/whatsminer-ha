"""Configure and reauthenticate miners from the Home Assistant UI."""
import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow

from .api import DEFAULT_AUTH, AuthenticationError, MinerApi, MinerApiError, normalize_host
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN


class WhatsminerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._config = {}
        self._reauth_entry = None
        self._reconfigure_entry = None

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                user_input["host"] = normalize_host(user_input["host"])
            except ValueError:
                errors["host"] = "invalid_host"
            else:
                self._config = dict(user_input) | DEFAULT_AUTH
                return await self._finish()
        return self.async_show_form(step_id="user", data_schema=vol.Schema({
            vol.Required("host"): str,
            vol.Required("username", default="admin"): str,
            vol.Required("password"): str,
            vol.Required("scan_interval", default=DEFAULT_SCAN_INTERVAL): vol.All(vol.Coerce(int), vol.Range(min=10, max=3600)),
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
            # Repair the explicit existing endpoint, even if a firmware reset has
            # changed/removed its reported MAC. Entity IDs are tied to entry_id.
            entry = self._reauth_entry or self._reconfigure_entry
            if entry is None:
                entry = next((entry for entry in self._async_current_entries()
                              if normalize_host(entry.data["host"]) == self._config["host"]), None)
            if entry is not None:
                # Manual repair can supersede an outstanding reauth notification.
                for flow in entry.async_get_active_flows(self.hass, {SOURCE_REAUTH}):
                    if flow["flow_id"] != self.flow_id:
                        self.hass.config_entries.flow.async_abort(flow["flow_id"])
                return self.async_update_reload_and_abort(entry, data_updates=self._config)
            unique = data.mac.lower().replace(":", "").replace("-", "") if data.mac else self._config["host"]
            await self.async_set_unique_id(unique)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=f"Whatsminer {api.host}", data=self._config)
        finally:
            await api.async_close()
        # Preserve submitted fields so failed logins can be corrected.
        if step_id in ("reauth_confirm", "reconfigure"):
            fields = ("username", "password")
        else:
            fields = ("host", "username", "password", "scan_interval")
        schema = {vol.Required(key, default=self._config.get(key, "")): str for key in fields}
        if step_id == "user":
            schema[vol.Required("scan_interval", default=self._config["scan_interval"])] = vol.All(vol.Coerce(int), vol.Range(min=10, max=3600))
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(schema), errors={"base": error})

    async def async_step_reauth(self, entry_data):
        self._reauth_entry = self._get_reauth_entry()
        self._config = dict(self._reauth_entry.data)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        if user_input is not None:
            self._config.update(user_input)
            return await self._finish(step_id="reauth_confirm")
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({
            vol.Required("username", default=self._config.get("username", "")): str,
            vol.Required("password"): str,
        }))

    async def async_step_reconfigure(self, user_input=None):
        self._reconfigure_entry = self._get_reconfigure_entry()
        self._config = dict(self._reconfigure_entry.data)
        if user_input is not None:
            self._config.update(user_input)
            return await self._finish(step_id="reconfigure")
        return self.async_show_form(step_id="reconfigure", data_schema=vol.Schema({
            vol.Required("username", default=self._config.get("username", "")): str,
            vol.Required("password"): str,
        }))
