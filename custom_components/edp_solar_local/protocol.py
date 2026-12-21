"""Independent client for the observed EDP local HTTP/SSE protocol."""
import asyncio
import errno
import ipaddress
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

import aiohttp

FIELDS = ('power_aplus', 'power_aminus', 'energy_aplus', 'energy_aminus',
          'voltage', 'current', 'power_factor')
ENDPOINTS = ('01', '02', '03', '04')
# Phase each endpoint reports in `metering`; used only if the meter omits it.
DEFAULT_PHASE = {'01': 'RST', '02': 'R', '03': 'S', '04': 'T'}
PHASES = ('R', 'S', 'T', 'RST')
INFO_KEYS = ('macAddr', 'model', 'serialNumber', 'fwVer', 'hwVer', 'isThreePhase', 'devId', 'is4G', 'isDisplay')


def _number(value):
    """Return a finite int/float, or None (bools are not numbers here)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def _flag(value):
    """The meter sends flags as true/false or 1/0."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return None


def parse_last_comm(value):
    """Parse the meter's 'HH:MM DD/MM/YYYY' cloud timestamp (meter local time)."""
    try:
        return datetime.strptime(str(value).strip(), '%H:%M %d/%m/%Y')
    except ValueError:
        return None


def normalize_mac(value):
    value = re.sub(r'[:-]', '', str(value)).lower()
    if not re.fullmatch(r'[0-9a-f]{12}', value):
        raise ValueError('Invalid MAC address')
    return value


def base_url(host):
    # Only local/private IPv4 addresses: this interface is unencrypted HTTP.
    address = ipaddress.IPv4Address(host)
    if not (address.is_private and not address.is_loopback and not address.is_unspecified
            and not address.is_multicast and not address.is_reserved):
        raise ValueError('Use a private IPv4 address')
    return f'http://{address}'


async def events(session, host):
    """Yield complete JSON SSE events. Never follow redirects."""
    async with session.get(base_url(host) + '/events',
                           headers={'Accept': 'text/event-stream'}, allow_redirects=False,
                           timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=40)) as response:
        if response.status != 200 or response.content_type != 'text/event-stream':
            raise ValueError('Not an EDP event stream')
        event, lines = '', []
        async for raw in response.content:
            line = raw.decode('utf-8').rstrip('\r\n')
            if not line:
                if event and lines:
                    try:
                        payload = json.loads('\n'.join(lines))
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict):
                        yield event, payload
                event, lines = '', []
            elif line.startswith('event:'):
                event = line[6:].lstrip(' ')
            elif line.startswith('data:'):
                lines.append(line[5:].lstrip(' '))
                if sum(map(len, lines)) > 262144:
                    raise ValueError('Oversized SSE event')


async def keepalive(session, host):
    async with session.post(base_url(host) + '/keepalive', headers={'language': '0'},
                            data='', allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=6)) as response:
        if response.status != 200:
            raise ValueError('Keepalive rejected')
        await response.read()


@dataclass
class Snapshot:
    info: dict = field(default_factory=dict)
    topology: dict = field(default_factory=dict)
    modules: dict = field(default_factory=dict)
    config_seen: bool = False
    # Per endpoint: {'polarity_inverted': bool|None, 'discovered': bool|None}.
    endpoint_config: dict = field(default_factory=dict)
    # Current transformer rating in A: active and pending (after reconfiguration).
    ct_rating: int | None = None
    ct_rating_pending: int | None = None
    # Contracted power in W, reported on the main point of a house meter.
    contracted_power: int | None = None
    phases: dict = field(default_factory=dict)
    # Connection and firmware status. Never keep SSIDs, IPs or cloud host names.
    wifi: dict = field(default_factory=dict)
    cloud: dict = field(default_factory=dict)
    firmware: dict = field(default_factory=dict)

    def update(self, event, data):
        if event == 'info':
            normalize_mac(data.get('macAddr'))
            if not data.get('model') or not data.get('serialNumber'):
                raise ValueError('Not a recognized meter')
            # Keep only useful device metadata; never retain network credentials.
            self.info = {key: data.get(key) for key in INFO_KEYS}
        elif event == 'device_config':
            endpoints = data.get('endpoints')
            if not isinstance(endpoints, list):
                return
            valid = [x for x in endpoints if isinstance(x, dict) and x.get('endpoint') in (1, 2, 3, 4)]
            self.topology = {str(x['endpoint']).zfill(2): x['topology'] for x in valid
                             if isinstance(x.get('topology'), str) and x['topology'] != 'EMPTY'}
            self.endpoint_config = {str(x['endpoint']).zfill(2): {
                'polarity_inverted': _flag(x.get('polarityInverted')),
                'discovered': _flag(x.get('discovered'))} for x in valid}
            self.ct_rating = _number(data.get('ti'))
            self.ct_rating_pending = _number(data.get('newTi'))
            self.contracted_power = next((_number(x['contractedPower']) for x in valid
                                          if _number(x.get('contractedPower')) is not None), None)
            self.config_seen = True
        elif event == 'metering':
            modules = data.get('modules')
            if not isinstance(modules, list):
                return
            parsed = {}
            for m in modules:
                if not isinstance(m, dict) or str(m.get('ep')) not in ENDPOINTS:
                    continue
                ep = str(m['ep'])
                if m.get('phase') in PHASES:
                    self.phases[ep] = m['phase']
                values = {k: m[k] for k in FIELDS if _number(m.get(k)) is not None}
                if values:
                    parsed[ep] = values
            self.modules = parsed
        elif event == 'wifi_connection':
            self.wifi = {'connected': _flag(data.get('connected')),
                         'signal_strength': _number(data.get('signalStrength'))}
        elif event == 'aws_connection':
            self.cloud = {'connected': _flag(data.get('connected')),
                          'last_communication': parse_last_comm(data.get('lastComm')),
                          'cert_download_failed': _flag(data.get('certDownloadFailed'))}
        elif event == 'fw_update':
            state = data.get('state')
            self.firmware = {'state': state.lower() if isinstance(state, str) and state else None,
                             'version': data.get('version') or None,
                             'percentage': _number(data.get('percentage')),
                             'attempt': _number(data.get('attempt')),
                             'max_attempts': _number(data.get('maxAttempts'))}

    def phase(self, ep):
        return self.phases.get(ep) or DEFAULT_PHASE.get(ep)

    @property
    def ready(self):
        return bool(self.info and self.config_seen and any(ep in self.modules for ep in self.topology))


async def probe(session, host, timeout=18):
    """Get a complete initial snapshot and close the stream."""
    snapshot = Snapshot()
    async with asyncio.timeout(timeout):
        # Read identity before making any POST to a newly supplied address.
        stream = events(session, host)
        try:
            async for kind, data in stream:
                snapshot.update(kind, data)
                if snapshot.ready:
                    return snapshot
        finally:
            await stream.aclose()
    raise ValueError('No metering data received')


ROLE_BY_TOPOLOGY = {
    'MODULOPRODUCAO': 'solar', 'GERALPRODUCAO': 'solar',
    'GERALBI': 'grid', 'GERAL': 'home',
    'MODULOCONSUMO': 'load', 'MODULOBI': 'bidirectional',
}
# A module of the same kind as the meter's main (GERAL*) point is one of its
# phases, e.g. MODULOBI phases under a GERALBI house meter.
MAIN_FOR_MODULE = {'MODULOBI': 'GERALBI', 'MODULOCONSUMO': 'GERAL', 'MODULOPRODUCAO': 'GERALPRODUCAO'}


def endpoint_role(topology, ep):
    """Role used to describe one endpoint, given the meter's whole topology."""
    value = topology.get(ep)
    main = MAIN_FOR_MODULE.get(value)
    if main and main in topology.values():
        return ROLE_BY_TOPOLOGY[main]
    return ROLE_BY_TOPOLOGY.get(value, 'unknown')


def meter_role(topology):
    """Classify configured points, never guess from IP or power sign."""
    roles = {endpoint_role(topology, ep) for ep, value in topology.items() if value != 'EMPTY'}
    if not roles:
        return 'unknown'
    return next(iter(roles)) if len(roles) == 1 else 'mixed'


def connection_refused(exc):
    """True when the error, or what caused it, is a refused TCP connection."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        for error in (exc, getattr(exc, 'os_error', None)):
            if isinstance(error, ConnectionRefusedError) or getattr(error, 'errno', None) == errno.ECONNREFUSED:
                return True
        exc = exc.__cause__ or exc.__context__
    return False

