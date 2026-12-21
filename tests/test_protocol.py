import asyncio
import importlib.util
import pathlib
import sys
import unittest
from unittest.mock import patch

import aiohttp
from aiohttp import web

path = pathlib.Path(__file__).parents[1] / 'custom_components/edp_solar_local/protocol.py'
spec = importlib.util.spec_from_file_location('edp_protocol', path)
protocol = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = protocol
spec.loader.exec_module(protocol)

INFO = {'macAddr':'02:00:00:00:00:01','model':'4002','serialNumber':'DEMO','fwVer':'3.6.0','isThreePhase':True,
        'devId':'020000000001','is4G':False,'isDisplay':False,'passwordRequired':0}
CONFIG = {'ti':60,'newTi':60,'supportedTi':[60,450],
          'endpoints':[{'endpoint':4,'topology':'MODULOPRODUCAO','polarityInverted':False,'discovered':True},
                       {'endpoint':1,'topology':'EMPTY','polarityInverted':False,'discovered':True}]}
METERING = {'modules':[{'ep':'04','phase':'T','power_aminus':260,'energy_aminus':1934127,'voltage':232,'current':1.139,'power_factor':-0.98},
                       {'ep':'01','phase':'RST','power_aminus':260}]}
WIFI = {'connected':1,'signalStrength':3,'connectionName':'home-network','passwordRequired':0,'ipAddr':'192.168.1.20'}
CLOUD = {'connected':1,'endpoint':'example.iot.amazonaws.com','lastComm':'15:16 18/12/2026','certDownloadFailed':False}
FIRMWARE = {'state':'IDLE','version':'','attempt':1,'maxAttempts':3,'percentage':-1}

class ProtocolTests(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(protocol.normalize_mac(INFO['macAddr']), '020000000001')
        for host in ('8.8.8.8','127.0.0.1','192.168.1.1/path','https://192.168.1.1'):
            with self.assertRaises(ValueError):
                protocol.base_url(host)

    def test_topology(self):
        s=protocol.Snapshot()
        for k,v in [('info',INFO),('device_config',CONFIG),('metering',METERING)]:
            s.update(k,v)
        self.assertTrue(s.ready)
        self.assertEqual(s.topology, {'04':'MODULOPRODUCAO'})
        self.assertEqual(s.modules['04']['energy_aminus'],1934127)
        self.assertEqual(s.modules['04']['power_aminus'],260)
        self.assertNotIn('passwordRequired',s.info)

    def test_extra_fields(self):
        s=protocol.Snapshot()
        for k,v in [('info',INFO),('device_config',CONFIG),('metering',METERING),
                    ('wifi_connection',WIFI),('aws_connection',CLOUD),('fw_update',FIRMWARE)]:
            s.update(k,v)
        self.assertEqual(s.info['devId'],'020000000001')
        self.assertEqual(s.ct_rating,60)
        self.assertIsNone(s.contracted_power)
        s.update('device_config',{'endpoints':[{'endpoint':1,'topology':'GERALBI','contractedPower':6900},
                                               {'endpoint':2,'topology':'MODULOBI'}]})
        self.assertEqual(s.contracted_power,6900)
        s.update('device_config',CONFIG)
        self.assertEqual(s.endpoint_config['04'],{'polarity_inverted':False,'discovered':True})
        self.assertEqual(s.phase('04'),'T')
        self.assertEqual(s.phase('02'),'R')  # default when the meter has not reported it
        self.assertEqual(s.wifi,{'connected':True,'signal_strength':3})
        self.assertEqual(s.cloud['last_communication'].isoformat(),'2026-12-18T15:16:00')
        self.assertTrue(s.cloud['connected'])
        self.assertEqual(s.firmware['state'],'idle')
        self.assertIsNone(s.firmware['version'])
        # Network identity and cloud host names are never retained.
        flat=repr((s.info,s.wifi,s.cloud,s.firmware))
        for secret in ('home-network','192.168.1.20','amazonaws','passwordRequired'):
            self.assertNotIn(secret,flat)

    def test_bad_extra_fields(self):
        s=protocol.Snapshot()
        s.update('aws_connection',{'connected':'yes','lastComm':'garbage'})
        s.update('device_config',{'ti':True,'endpoints':[{'endpoint':2,'topology':'GERAL','polarityInverted':7}]})
        s.update('metering',{'modules':[{'ep':'02','phase':'X','voltage':230}]})
        self.assertIsNone(s.cloud['connected'])
        self.assertIsNone(s.cloud['last_communication'])
        self.assertIsNone(s.ct_rating)
        self.assertIsNone(s.endpoint_config['02']['polarity_inverted'])
        self.assertEqual(s.phase('02'),'R')

    def test_role_detection(self):
        for topology, expected in [({'04':'MODULOPRODUCAO'}, 'solar'), ({'01':'GERALBI'}, 'grid'), ({'02':'GERAL'}, 'home'), ({'02':'MODULOCONSUMO'}, 'load'), ({'02':'MODULOBI'}, 'bidirectional'), ({'01':'EMPTY'}, 'unknown'), ({'02':'GERAL','04':'MODULOPRODUCAO'}, 'mixed'), ({'02':'UNRECOGNIZED'}, 'unknown'),
                                   # House meter: grid total plus its bidirectional phases.
                                   ({'01':'GERALBI','02':'MODULOBI','03':'MODULOBI','04':'MODULOBI'}, 'grid'),
                                   ({'01':'GERAL','02':'MODULOCONSUMO'}, 'home'),
                                   ({'01':'GERALBI','02':'MODULOCONSUMO'}, 'mixed')]:
            self.assertEqual(protocol.meter_role(topology), expected)

    def test_endpoint_role(self):
        house = {'01':'GERALBI','02':'MODULOBI','03':'MODULOBI','04':'MODULOBI'}
        self.assertEqual([protocol.endpoint_role(house, ep) for ep in house], ['grid'] * 4)
        # A module of another kind keeps its own role.
        self.assertEqual(protocol.endpoint_role({'01':'GERAL','04':'MODULOPRODUCAO'}, '04'), 'solar')
        self.assertEqual(protocol.endpoint_role({'02':'MODULOBI'}, '02'), 'bidirectional')

    def test_missing_data(self):
        s=protocol.Snapshot()
        s.update('info',INFO); s.update('device_config',CONFIG)
        s.update('metering',{'modules':[{'ep':'04','power_aminus':float('nan')}]})
        self.assertFalse(s.ready)

class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_sse_and_keepalive(self):
        calls=[]
        async def stream(request):
            import json
            r=web.StreamResponse(headers={'Content-Type':'text/event-stream'})
            await r.prepare(request)
            for k,v in [('info',INFO),('device_config',CONFIG),('metering',METERING)]:
                await r.write(f'event:{k}\ndata: {json.dumps(v)}\n\n'.encode())
            await r.write_eof()
            return r
        async def keep(request):
            calls.append(await request.text()); return web.Response()
        app=web.Application(); app.router.add_get('/events',stream); app.router.add_post('/keepalive',keep)
        runner=web.AppRunner(app); await runner.setup()
        site=web.TCPSite(runner,'127.0.0.1',0); await site.start()
        port=site._server.sockets[0].getsockname()[1]
        try:
            with patch.object(protocol,'base_url',return_value=f'http://127.0.0.1:{port}'):
                async with aiohttp.ClientSession() as session:
                    s=await protocol.probe(session,'192.168.1.20')
                    self.assertTrue(s.ready)
                    self.assertEqual(calls,[])
                    await protocol.keepalive(session,'192.168.1.20')
                    self.assertEqual(calls,[''])
        finally:
            await runner.cleanup()

if __name__=='__main__': unittest.main()


class ConnectionRefusedTest(unittest.TestCase):
    """Telling a closed local interface (refused) apart from a meter that is off."""

    def test_refused(self):
        import errno
        connection_refused = protocol.connection_refused
        self.assertTrue(connection_refused(ConnectionRefusedError(errno.ECONNREFUSED, 'refused')))
        self.assertTrue(connection_refused(OSError(errno.ECONNREFUSED, 'refused')))
        try:
            try:
                raise ConnectionRefusedError(errno.ECONNREFUSED, 'refused')
            except OSError as inner:
                raise ValueError('wrapped') from inner
        except ValueError as outer:
            self.assertTrue(connection_refused(outer))
        self.assertFalse(connection_refused(TimeoutError()))
        self.assertFalse(connection_refused(OSError(errno.EHOSTUNREACH, 'no route')))
        self.assertFalse(connection_refused(ValueError('Not an EDP event stream')))

