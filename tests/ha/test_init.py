"""Setup, entities and unload against a fake meter."""
import asyncio
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_ON
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.edp_solar_local.const import DOMAIN
from .conftest import EVENTS, HOUSE_MAC, MAC, snapshot


async def _setup(hass, mac=MAC, title='EDP Solar'):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=mac, title=title,
                            data={'host': '192.168.1.50', 'mac': mac})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities(hass, mock_meter):
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    registry = er.async_get(hass)
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}

    # Endpoint 01 (EMPTY, the R+S+T sum) is not exposed; 02-04 are, 7 fields each.
    assert not any(uid.startswith(f'{MAC}_01_') for uid in entities)
    assert sum(uid.startswith(f'{MAC}_0') for uid in entities) == 21

    # Unwired phases (0 V at setup) are disabled by default; phase T is enabled.
    assert entities[f'{MAC}_02_power_aminus'].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entities[f'{MAC}_03_voltage'].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    t_power = entities[f'{MAC}_04_power_aminus']
    assert t_power.disabled_by is None

    state = hass.states.get(t_power.entity_id)
    assert state.state == '100'
    assert state.name == 'EDP Solar Solar production (phase T)'
    assert state.attributes['phase'] == 'T'
    assert state.attributes['polarity_inverted'] is False
    energy = hass.states.get(entities[f'{MAC}_04_energy_aminus'].entity_id)
    assert float(energy.state) == 1234.567

    # Diagnostics.
    assert hass.states.get(entities[f'{MAC}_wifi_signal'].entity_id).state == '3'
    assert hass.states.get(entities[f'{MAC}_ct_rating'].entity_id).state == '60'
    assert hass.states.get(entities[f'{MAC}_firmware_update'].entity_id).state == 'idle'
    assert hass.states.get(entities[f'{MAC}_cloud_connected'].entity_id).state == STATE_ON
    assert hass.states.get(entities[f'{MAC}_wifi_connected'].entity_id).state == STATE_ON
    last = hass.states.get(entities[f'{MAC}_cloud_last_communication'].entity_id).state
    assert last.startswith('2026-12-18')
    assert f'{MAC}_contracted_power' not in entities  # the solar meter does not report it
    for entity in entities.values():
        if '_0' not in entity.unique_id:
            assert entity.entity_category == 'diagnostic'

    # No SSID, IP or cloud host leaks into any state attribute.
    dump = repr([s.attributes for s in hass.states.async_all()])
    for secret in ('home-network', 'amazonaws'):
        assert secret not in dump

    # The update interval option applies live, without a reload.
    meter = entry.runtime_data
    assert meter.update_interval == 10
    hass.config_entries.async_update_entry(entry, options={'update_interval': 30})
    await hass.async_block_till_done()
    assert entry.runtime_data is meter and meter.update_interval == 30

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retry_on_wrong_mac(hass, mock_meter):
    entry = MockConfigEntry(domain=DOMAIN, unique_id='0200000000ff', title='Other',
                            data={'host': '192.168.1.50', 'mac': '0200000000ff'})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unexpected_error_marks_unavailable(hass, mock_meter, caplog):
    """An unexpected exception must not leave entities showing frozen values."""
    async def broken(session, host):
        for item in EVENTS:
            yield item
        raise RuntimeError('boom')

    with patch('custom_components.edp_solar_local.events', broken):
        entry = await _setup(hass)
        entity_id = er.async_get(hass).async_get_entity_id('sensor', DOMAIN, f'{MAC}_04_power_aminus')
        for _ in range(50):  # let the background stream task hit the error
            if hass.states.get(entity_id).state == 'unavailable':
                break
            await asyncio.sleep(0)
        assert hass.states.get(entity_id).state == 'unavailable'
        # The log names the meter, so drops can be told apart with several meters.
        assert 'Unexpected error reading EDP meter "EDP Solar" (192.168.1.50)' in caplog.text
        # The loop is still alive (waiting to retry), not dead.
        assert not entry.runtime_data.task.done()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_house_meter(hass, house_meter):
    """A GERALBI total with MODULOBI phases is the house meter: every point is named as grid."""
    entry = await _setup(hass, HOUSE_MAC, 'House meter')
    registry = er.async_get(hass)
    entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    # The configured total (01) is exposed with the three phases.
    assert sum(uid.startswith(f'{HOUSE_MAC}_0') for uid in entities) == 28
    total = hass.states.get(entities[f'{HOUSE_MAC}_01_power_aplus'].entity_id)
    assert total.name == 'House meter Grid import power (total)'
    phase = hass.states.get(entities[f'{HOUSE_MAC}_02_energy_aminus'].entity_id)
    assert phase is None  # phase energy counters start disabled when a total exists
    assert entities[f'{HOUSE_MAC}_02_energy_aminus'].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    phase_power = hass.states.get(entities[f'{HOUSE_MAC}_02_power_aminus'].entity_id)
    assert phase_power.name == 'House meter Grid export power (phase R)'
    assert entities[f'{HOUSE_MAC}_01_energy_aplus'].disabled_by is None
    # The total's power factor is always 0.0 on the meter: disabled by default.
    assert entities[f'{HOUSE_MAC}_01_power_factor'].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entities[f'{HOUSE_MAC}_02_power_factor'].disabled_by is None
    contracted = hass.states.get(entities[f'{HOUSE_MAC}_contracted_power'].entity_id)
    assert contracted.state == '6900'
    assert contracted.name == 'House meter Contracted power'
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disconnect_and_reconnect_are_logged(hass, mock_meter, caplog):
    """A dropped stream logs a warning naming the meter, and the recovery is logged too."""
    import logging
    caplog.set_level(logging.INFO, logger='custom_components.edp_solar_local')
    calls = 0

    async def flaky(session, host):
        nonlocal calls
        calls += 1
        for item in EVENTS:
            yield item
        if calls == 1:
            raise OSError('connection reset')
        await asyncio.Event().wait()

    real_sleep = asyncio.sleep  # the retry back-off is skipped below

    with patch('custom_components.edp_solar_local.events', flaky), \
            patch('custom_components.edp_solar_local.asyncio.sleep', new=lambda _: real_sleep(0)):
        entry = await _setup(hass)
        for _ in range(100):
            if 'reconnected' in caplog.text:
                break
            await real_sleep(0)
    assert 'EDP meter "EDP Solar" (192.168.1.50) disconnected' in caplog.text
    assert 'EDP meter "EDP Solar" (192.168.1.50) reconnected' in caplog.text
    assert entry.runtime_data.available
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_closed_interface_raises_and_clears_repair_issue(hass, mock_meter, caplog):
    """Refused connections (interface closed) raise a Repairs issue; reconnecting clears it."""
    from homeassistant.helpers import issue_registry as ir
    calls = 0
    reconnect = asyncio.Event()

    async def closed_then_open(session, host):
        nonlocal calls
        calls += 1
        if calls == 1:  # the open stream drops first; only the retry is refused
            for item in EVENTS:
                yield item
            raise ConnectionResetError('Connection reset')
        if calls == 2:
            raise ConnectionRefusedError(111, 'Connection refused')
        await reconnect.wait()
        for item in EVENTS:
            yield item
        await asyncio.Event().wait()

    real_sleep = asyncio.sleep
    issues = ir.async_get(hass)
    issue_id = f'interface_closed_{MAC}'
    with patch('custom_components.edp_solar_local.events', closed_then_open), \
            patch('custom_components.edp_solar_local.CLOSED_ISSUE_AFTER', 0), \
            patch('custom_components.edp_solar_local.asyncio.sleep', new=lambda _: real_sleep(0)):
        entry = await _setup(hass)
        for _ in range(100):
            if issues.async_get_issue(DOMAIN, issue_id):
                break
            await real_sleep(0)
        issue = issues.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.translation_key == 'interface_closed'
        assert issue.translation_placeholders == {'name': 'EDP Solar', 'host': '192.168.1.50'}
        assert 'disconnected (ConnectionResetError: Connection reset)' in caplog.text
        assert caplog.text.count('refused the connection: its local interface is closed') == 1
        assert not entry.runtime_data.available

        reconnect.set()
        for _ in range(100):
            if entry.runtime_data.available:
                break
            await real_sleep(0)
    assert entry.runtime_data.available
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_meter_off_raises_no_repair_issue(hass, mock_meter):
    """A meter that times out (powered off) is not reported as a closed interface."""
    from homeassistant.helpers import issue_registry as ir
    from unittest.mock import AsyncMock
    with patch('custom_components.edp_solar_local.probe', AsyncMock(side_effect=TimeoutError())), \
            patch('custom_components.edp_solar_local.CLOSED_ISSUE_AFTER', 0):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title='EDP Solar',
                                data={'host': '192.168.1.50', 'mac': MAC})
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, f'interface_closed_{MAC}') is None


async def test_closed_interface_at_startup_raises_repair_issue(hass, mock_meter):
    """If the interface is already closed when Home Assistant starts, the issue is raised too."""
    from homeassistant.helpers import issue_registry as ir
    from unittest.mock import AsyncMock
    with patch('custom_components.edp_solar_local.probe', AsyncMock(side_effect=ConnectionRefusedError(111, 'refused'))), \
            patch('custom_components.edp_solar_local.CLOSED_ISSUE_AFTER', 0):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title='EDP Solar',
                                data={'host': '192.168.1.50', 'mac': MAC})
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, f'interface_closed_{MAC}') is not None
    await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f'interface_closed_{MAC}') is None


async def test_failed_keepalives_do_not_drop_readings(hass, mock_meter, caplog):
    """Readings keep arriving, so failed keepalives warn once and never make the meter unavailable."""
    streams = keepalives = 0

    async def healthy(session, host):
        nonlocal streams
        streams += 1
        while True:
            for item in EVENTS:
                yield item
                await real_sleep(0)

    async def failing_keepalive(session, host):
        nonlocal keepalives
        keepalives += 1
        if keepalives <= 5:
            raise TimeoutError

    real_sleep = asyncio.sleep
    with patch('custom_components.edp_solar_local.events', healthy), \
            patch('custom_components.edp_solar_local.keepalive', failing_keepalive), \
            patch('custom_components.edp_solar_local.asyncio.sleep', new=lambda _: real_sleep(0)):
        entry = await _setup(hass)
        for _ in range(200):
            if keepalives > 6:
                break
            await real_sleep(0)
        assert keepalives > 6
        assert entry.runtime_data.available
        assert streams == 1
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert caplog.text.count('has not accepted 3 keepalives in a row (TimeoutError)') == 1
    assert 'disconnected' not in caplog.text


@pytest.mark.parametrize('loaded', [True, False])
async def test_disabling_the_meter_clears_repair_issue(hass, mock_meter, loaded):
    """A disabled meter is not retried, so its notice must not stay behind."""
    from homeassistant.config_entries import ConfigEntryDisabler
    from homeassistant.helpers import issue_registry as ir
    from unittest.mock import AsyncMock
    refused = ConnectionRefusedError(111, 'refused')

    async def closed(session, host):
        raise refused
        yield

    probe = AsyncMock(return_value=snapshot()) if loaded else AsyncMock(side_effect=refused)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title='EDP Solar',
                            data={'host': '192.168.1.50', 'mac': MAC})
    entry.add_to_hass(hass)
    issue_id = f'interface_closed_{MAC}'
    with patch('custom_components.edp_solar_local.probe', probe), \
            patch('custom_components.edp_solar_local.events', closed), \
            patch('custom_components.edp_solar_local.CLOSED_ISSUE_AFTER', 0):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await asyncio.sleep(0)
        assert entry.state is (ConfigEntryState.LOADED if loaded else ConfigEntryState.SETUP_RETRY)
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
        await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
        await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_repair_flow_retries_on_demand(hass, mock_meter):
    """Retry reports a meter that is still closed, then connects once it is open."""
    from homeassistant.helpers import issue_registry as ir
    from unittest.mock import AsyncMock
    from custom_components.edp_solar_local.repairs import async_create_fix_flow
    probe = AsyncMock(side_effect=ConnectionRefusedError(111, 'refused'))
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MAC, title='EDP Solar',
                            data={'host': '192.168.1.50', 'mac': MAC})
    entry.add_to_hass(hass)
    issue_id = f'interface_closed_{MAC}'
    with patch('custom_components.edp_solar_local.probe', probe), \
            patch('custom_components.edp_solar_local.CLOSED_ISSUE_AFTER', 0):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        assert issue.is_fixable
        flow = await async_create_fix_flow(hass, issue_id, issue.data)
        flow.hass = hass
        assert (await flow.async_step_init())['step_id'] == 'confirm'
        assert (await flow.async_step_confirm({}))['errors'] == {'base': 'still_closed'}
        probe.side_effect = TimeoutError()
        assert (await flow.async_step_confirm({}))['errors'] == {'base': 'cannot_connect'}
        probe.side_effect = None
        probe.return_value = snapshot()
        assert (await flow.async_step_confirm({}))['type'] == 'create_entry'
    assert entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
