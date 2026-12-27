"""EDP Solar Local integration."""
import asyncio
import logging
import time

import aiohttp
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    DOMAIN, CONF_MAC, CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL, RECOMMENDED_MIN_UPDATE_INTERVAL)
from .protocol import Snapshot, connection_refused, events, keepalive, normalize_mac, probe

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
EXPECTED_ERRORS = (ValueError, TimeoutError, aiohttp.ClientError, StopAsyncIteration, OSError)
# A meter that is on the network but refuses connections has closed its local
# interface (for example after a power cut, or a long time without keepalives).
# After this many seconds, ask the user to reopen it; a meter that is off times
# out instead and raises no issue.
CLOSED_ISSUE_AFTER = 180
KEEPALIVE_INTERVAL = 30
KEEPALIVE_RETRY = 10
# Failed keepalives in a row before a warning is logged.
KEEPALIVE_WARN_AFTER = 3


def _issue_id(entry):
    return f'interface_closed_{entry.data[CONF_MAC]}'


def track_refused(hass, entry, exc):
    """Raise a repair issue once the meter has refused connections for a while."""
    data = hass.data.setdefault(DOMAIN, {})
    refused = data.setdefault('refused_since', {})
    if not connection_refused(exc):
        refused.pop(entry.entry_id, None)
        return False
    since = refused.setdefault(entry.entry_id, time.monotonic())
    if time.monotonic() - since >= CLOSED_ISSUE_AFTER:
        ir.async_create_issue(
            hass, DOMAIN, _issue_id(entry), data={'entry_id': entry.entry_id}, is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key='interface_closed',
            translation_placeholders={'name': entry.title, 'host': entry.data[CONF_HOST]})
        # A disabled meter is not retried, so nothing else would clear the issue.
        # Watch the entry's state: Home Assistant does not call async_unload_entry
        # for an entry that is still waiting to retry its setup.
        watched = data.setdefault('watched', set())
        if entry.entry_id not in watched:
            watched.add(entry.entry_id)

            @callback
            def clear_if_disabled():
                if entry.disabled_by:
                    clear_refused(hass, entry)

            entry.async_on_state_change(clear_if_disabled)
    return True


def clear_refused(hass, entry):
    hass.data.get(DOMAIN, {}).get('refused_since', {}).pop(entry.entry_id, None)
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))


def _reason(exc):
    """Short text for the log; some errors, such as timeouts, have no message."""
    return f'{type(exc).__name__}: {exc}' if str(exc) else type(exc).__name__


class Meter:
    def __init__(self, hass, entry, snapshot):
        self.hass = hass
        self.entry = entry
        self.session = async_get_clientsession(hass)
        self.host = entry.data[CONF_HOST]
        self.mac = entry.data[CONF_MAC]
        self.snapshot = snapshot
        self.available = True
        self.refused_logged = False
        self.signal = f'{DOMAIN}_{entry.entry_id}'
        self.task = None

    @property
    def update_interval(self):
        """Read live, so a changed option applies without a reload."""
        return self.entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)

    def notify(self):
        async_dispatcher_send(self.hass, self.signal)

    async def _keepalive_loop(self):
        """Keep the interface open. The stream alone decides availability, so a
        failed keepalive is retried and never drops readings that still arrive."""
        failures = 0
        while True:
            try:
                await keepalive(self.session, self.host)
            except EXPECTED_ERRORS as exc:
                failures += 1
                if failures == KEEPALIVE_WARN_AFTER:
                    _LOGGER.warning('EDP meter "%s" (%s) has not accepted %s keepalives in a row (%s); '
                                    'it may close its local interface',
                                    self.entry.title, self.host, failures, _reason(exc))
                await asyncio.sleep(KEEPALIVE_RETRY)
            else:
                failures = 0
                await asyncio.sleep(KEEPALIVE_INTERVAL)

    async def _read(self):
        snapshot = Snapshot()
        stream = events(self.session, self.host)
        keep_task = None
        try:
            # Confirm identity and wait for metering before maintaining the interface.
            async with asyncio.timeout(18):
                while not snapshot.ready:
                    kind, data = await anext(stream)
                    snapshot.update(kind, data)
                    if snapshot.info and normalize_mac(snapshot.info['macAddr']) != self.mac:
                        raise ValueError('Meter identity changed')
            self.snapshot = snapshot
            clear_refused(self.hass, self.entry)
            if not self.available:
                _LOGGER.info('EDP meter "%s" (%s) reconnected', self.entry.title, self.host)
            self.available = True
            self.refused_logged = False
            self.notify()
            keep_task = asyncio.create_task(self._keepalive_loop())
            loop = asyncio.get_running_loop()
            last_meter = last_write = loop.time()
            while True:
                kind, data = await asyncio.wait_for(anext(stream), timeout=40)
                snapshot.update(kind, data)
                if snapshot.info and normalize_mac(snapshot.info['macAddr']) != self.mac:
                    raise ValueError('Meter identity changed')
                if keep_task.done():
                    keep_task.result()
                now = loop.time()
                if kind == 'metering' and snapshot.ready:
                    last_meter = now
                elif now - last_meter > 40:
                    raise TimeoutError('No recent measurements')
                # The meter sends a reading about every second; writing every
                # entity that often would flood the recorder.
                if now - last_write >= self.update_interval:
                    last_write = now
                    self.notify()
        finally:
            if keep_task:
                keep_task.cancel()
                await asyncio.gather(keep_task, return_exceptions=True)
            await stream.aclose()

    async def run(self):
        """Keep the stream open forever; any failure marks the meter unavailable."""
        delay = 5
        while True:
            try:
                await self._read()
            except EXPECTED_ERRORS as exc:
                refused = track_refused(self.hass, self.entry, exc)
                # The first error is usually the dropped stream; refusals follow
                # on the retries, so they are logged once on their own.
                if refused and not self.refused_logged:
                    self.refused_logged = True
                    _LOGGER.warning('EDP meter "%s" (%s) refused the connection: its local interface is '
                                    'closed; retrying (activate it with the button on the meter)',
                                    self.entry.title, self.host)
                elif self.available:
                    _LOGGER.warning('EDP meter "%s" (%s) disconnected (%s); retrying (maintenance mode may be '
                                    'required)', self.entry.title, self.host, _reason(exc))
                if self.available:
                    delay = 5
            except Exception:  # noqa: BLE001 - never let the loop die with stale values shown
                _LOGGER.exception('Unexpected error reading EDP meter "%s" (%s); retrying',
                                  self.entry.title, self.host)
                if self.available:
                    delay = 5
            self.available = False
            self.notify()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)


def warn_short_interval(interval):
    if interval < RECOMMENDED_MIN_UPDATE_INTERVAL:
        _LOGGER.warning(
            'EDP update interval is %s s, below the recommended %s s: entity states are written '
            'more often, which grows the recorder database faster and increases CPU and disk use',
            interval, RECOMMENDED_MIN_UPDATE_INTERVAL)


async def async_setup_entry(hass, entry):
    try:
        snapshot = await probe(async_get_clientsession(hass), entry.data[CONF_HOST])
        if normalize_mac(snapshot.info['macAddr']) != entry.data[CONF_MAC]:
            raise ValueError('Meter identity changed')
    except (ValueError, TimeoutError, aiohttp.ClientError, OSError) as exc:
        track_refused(hass, entry, exc)
        raise ConfigEntryNotReady('EDP local interface unavailable; check maintenance mode') from exc
    clear_refused(hass, entry)
    meter = Meter(hass, entry, snapshot)
    warn_short_interval(meter.update_interval)
    entry.runtime_data = meter
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    meter.task = entry.async_create_background_task(hass, meter.run(), 'EDP local stream')
    return True


async def async_remove_entry(hass, entry):
    clear_refused(hass, entry)


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    if entry.runtime_data.task:
        entry.runtime_data.task.cancel()
        await asyncio.gather(entry.runtime_data.task, return_exceptions=True)
    return True
