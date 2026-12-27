"""Repair flow for a meter whose local interface is closed."""
import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntryState, OperationNotAllowed
from homeassistant.const import CONF_HOST

from .const import DOMAIN


class InterfaceClosedFlow(RepairsFlow):
    """Explain how to reopen the interface and retry the connection on demand."""

    def __init__(self, entry_id):
        self.entry_id = entry_id

    async def async_step_init(self, user_input=None):
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is None or entry.disabled_by:
            return self.async_abort(reason='not_available')
        errors = {}
        if user_input is not None:
            error = await self._retry(entry)
            if error is None:
                return self.async_create_entry(data={})
            errors['base'] = error
        return self.async_show_form(
            step_id='confirm', data_schema=vol.Schema({}), errors=errors,
            description_placeholders={'name': entry.title, 'host': entry.data[CONF_HOST]})

    async def _retry(self, entry):
        """Connect now instead of waiting for the next automatic attempt.

        Reloading also resets the retry delay, so attempts after a failed one
        are frequent again."""
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data.available:
            return None  # it reconnected while the dialog was open
        try:
            await self.hass.config_entries.async_reload(entry.entry_id)
        except OperationNotAllowed:
            return 'cannot_connect'
        if entry.state is ConfigEntryState.LOADED:
            return None
        refused = self.hass.data.get(DOMAIN, {}).get('refused_since', {})
        return 'still_closed' if entry.entry_id in refused else 'cannot_connect'


async def async_create_fix_flow(hass, issue_id, data):
    return InterfaceClosedFlow(data['entry_id'])
