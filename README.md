# EDP Solar Local

Independent, unofficial Home Assistant custom integration maintained by [@theyvidmac](https://github.com/theyvidmac). Original implementation with AI assistance, based on the observed local HTTP/SSE behavior of EDP Meter Wi-Fi devices. No upstream cloud integration code or EDP JavaScript is included. Thanks to the Portuguese HA community for the original local-interface lead.

## Experimental beta

This integration is still an experimental beta. It has been tested on two meters, both model 4002 (firmware 3.6.0, hardware 1.2): a solar production meter and a house meter at the grid connection, on Home Assistant 2026.12. Setup, DHCP discovery, live readings, diagnostics and reconnection after a dropped connection were verified. Other models and firmware versions are untested.

### Activating the local interface

The meter's local interface may stay closed until it is activated with the external black button. On model 4002, press and hold the button: the LED turns off, then blinks once, then blinks **twice**. Release it only after it blinks twice; releasing earlier did not open the interface. Other models may use a different procedure, so check the device manual. On some models the same button also starts pairing mode. Then scan again or retry the setup.

If the meter comes back with its local interface closed, for example after a power cut or after Home Assistant was off for several minutes, Home Assistant shows a notice in **Settings → Repairs** with these steps and a **Retry now** button that reconnects at once instead of waiting for the next automatic attempt; it disappears once the meter is connected again.

Do not remove electrical covers, reset the meter or change its Wi-Fi settings. No credentials, port forwarding or cloud service are needed. The integration sends a keepalive every 30 seconds, and only after it has verified the meter's identity and readings.

## Install via HACS

Publish this repository and add its GitHub URL as a custom repository, category Integration, in HACS. Download EDP Solar Local, restart Home Assistant, then Settings > Devices & services > Add integration > EDP Solar Local. This is a custom repository, not a verified listing in the default HACS catalog. Choose **Discover on local network** or enter the meter's private IPv4 address manually. Add each meter separately. DHCP discoveries may also appear automatically. The discovery list identifies the role and phase type when the SSE interface is reachable. Unreadable meters are marked as unconfirmed, with a rescan option. Give each meter its automatically suggested name (or customize it), optionally prefix it with the property name, and assign it to a Home Assistant area. Each config flow creates one meter; repeat to add another. If the interface is off, the meter can be found through DHCP but cannot be configured until it becomes accessible.

Discovery checks HA's DHCP cache and, on explicit request, up to 512 local IPv4 addresses (at most a /24 per enabled adapter) for the EDP web page. A candidate is verified by its SSE identity before setup. Existing devices are matched by MAC, not IP; DHCP updates can reload the same config entry without changing entity IDs. If DHCP discovery is unavailable, use Reconfigure to update the IP; DHCP reservation is another fallback. Remote properties require private network connectivity, e.g. a site-to-site VPN. Never expose the meter HTTP interface to the internet.

## Sensors

Each configured measuring point (endpoint) gets these sensors:
- positive and negative active power (W)
- positive and negative active energy (kWh)
- voltage, current and signed power factor

Unconfigured endpoints are not exposed. Endpoint 01 is usually unconfigured; it is the sum of the three phases, so exposing it would double-count energy. When several endpoints are exposed, names end with the phase the meter reports ("phase R/S/T" or "total").

Notes:
- **Unwired phases start disabled.** A phase reading 0 V when the meter is added (for example the two unused phases of a single-phase inverter on a three-phase meter) has its sensors disabled by default. Enable them in the entity settings if needed.
- **Updates every 10 seconds by default.** The meter streams a reading about every second; states are written at most every 10 seconds to spare the recorder. Change it under **Configure** on the integration (1–300 s, applies immediately). Values below 5 s need confirmation and log a warning: they make the recorder database grow much faster and can wear out SD cards.
- **Energy dashboard: check the direction first.** On the observed production meter, negative power and energy are production, but do not assume that on every installation. Each sensor's `polarity_inverted` attribute shows whether the meter inverts that endpoint.
- **Each meter is read on its own.** The integration does not combine meters into home consumption or surplus sensors; use Home Assistant template helpers for that.
- **Topology changes** may need an integration reload.

## Diagnostics

Each meter also has diagnostic entities. Each one is unavailable while the meter does not report it.
- **Wi-Fi:** connected, plus signal strength (0–3 bars).
- **EDP cloud:** connected, plus the time of the last communication.
- **Firmware update:** state, with version and progress as attributes.
- **Current transformer rating:** in A.
- **Contracted power:** in W, on house meters that report it.

SSIDs, IP addresses and cloud host names are never stored.

## Documentation

- [Design decisions](docs/decisions.md): why endpoints are hidden, how phases are named, polarity, update rate, privacy.
- [Observed protocol](docs/protocol.md): HTTP paths and SSE events of the local interface.

## Development

Protocol tests need only Python 3.13+ and aiohttp:

```bash
python -m unittest discover -s tests -p "test_protocol.py"
```

The Home Assistant tests also need `pytest-homeassistant-custom-component` plus the requirements of HA's `dhcp` and `network` components (see `.github/workflows/validate.yml`):

```bash
pytest tests/ha
```

## License

MIT. EDP is a third-party trademark; this project is not affiliated with EDP.
