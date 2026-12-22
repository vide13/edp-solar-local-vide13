# Design decisions

Why the integration behaves the way it does. Each entry gives the decision, the reason, and what would change it. The device protocol is described in [protocol.md](protocol.md).

## Entities

### 1. Only configured endpoints are exposed

**Decision.** Sensors are created only for endpoints whose `topology` is not `EMPTY`. Endpoint 01 is usually `EMPTY`, so it is usually hidden.

**Why.** `metering` reports all four endpoints whatever the configuration. Endpoint 01 (`RST`) is the sum of phases R, S and T. Exposing it alongside the phases would count the same energy twice, in the Energy dashboard and in any total. Unconfigured endpoints have no role (solar, grid…), so they could not be named or mapped correctly anyway.

**Revisit if** a meter is configured with endpoint 01 alone. That works already: it is then the only configured endpoint and gets sensors.

### 2. Names come from the phase the meter reports

**Decision.** When more than one endpoint is exposed, each sensor name ends in "(phase R/S/T)" or "(total)", taken from the `phase` field of `metering`. When only one endpoint is exposed, there is no suffix. If the meter omits `phase`, the mapping 01 = RST, 02 = R, 03 = S, 04 = T is used.

**Why.** The meter states the phase itself, so there is no need to guess it from the endpoint number. Translations use a `{phase}` placeholder, so phase letters stay as the meter sends them in every language. Unique IDs (`<mac>_<endpoint>_<field>`) do not depend on the name.

### 3. Unwired phases are disabled by default

**Decision.** When a phase endpoint (R, S or T) reads 0 V the first time its sensors are created, those sensors are created disabled.

**Why.** A three-phase meter measuring a single-phase inverter reports all three phases, but two of them always read zero. On the reference device that was 14 sensors with no information. Disabling them by default keeps the device page and the recorder clean. This only sets the default for new entities: users can enable them, and existing entities are not changed.

**Trade-off.** A phase that happens to be at 0 V during setup (an outage, for example) also starts disabled. It can be enabled in the entity settings.

### 4. States are written at most every 10 seconds by default (configurable)

**Decision.** Every reading updates the in-memory snapshot as it arrives, but entity states are written at most once per update interval. Availability changes are written immediately. The interval is an integration option: default 10 s, allowed 1–300 s, under Settings > Devices & services > EDP Solar Local > Configure. A change applies immediately, without a reload.

**Why.** The meter sends a `metering` event about once a second. Writing 21+ entities per second floods the recorder database and the event bus for no practical benefit. Energy totals stay exact at any interval because they are cumulative counters. Some automations need faster power readings, so the interval is the user's choice.

**Warnings.** Values below 5 s (`RECOMMENDED_MIN_UPDATE_INTERVAL`) get extra friction:
- The options form explains the cost: database growth, CPU and disk use, wear on SD cards.
- Saving such a value needs a separate confirmation step that repeats the risks and suggests excluding the sensors from the recorder.
- A warning is logged when the value is saved and at every startup while it is in effect.

The 40-second "no recent measurements" check is separate and not affected by this option.

### 5. Polarity is reported, never corrected

**Decision.** `power_aplus/aminus` and `energy_aplus/aminus` are exposed exactly as the meter reports them. Each endpoint's `polarityInverted` flag is exposed as the `polarity_inverted` attribute.

**Why.** The device's own web page calls this setting "virtually inverted", meaning the meter applies the inversion itself. Swapping again in the integration would invert twice. Not verified on a meter with the flag set.

**Revisit if** a meter with `polarityInverted: true` shows production on the wrong counter.

### 6. Direction-specific names follow the role

**Decision.** For the solar role, the negative-direction counters are named as production ("Solar production", "Accumulated solar energy"). Other roles use neutral names such as "Negative active power".

**Why.** That matches the reference production meter. Users should still check the readings before mapping the counters in the Energy dashboard (see decision 5).

### 7. Diagnostics are always created

**Decision.** Wi-Fi, EDP cloud, firmware update and current-transformer diagnostics are created for every meter. Each is unavailable while the meter does not report its value.

**Why.** Status events can arrive after the first reading, so whether a value is present at setup is not a reliable test. A 4G-only model would show the Wi-Fi diagnostics as unavailable. `gsm_connection` is not parsed yet because it has not been observed.

### 8. The cloud timestamp uses Home Assistant's time zone

**Decision.** `lastComm` (`HH:MM DD/MM/YYYY`, no zone) is read as local time in Home Assistant's configured time zone.

**Why.** The meter's web page shows it unconverted, as a local wall-clock time. Unverified: the reference capture was taken in winter, when Portuguese time equals UTC, so it can't tell local time from UTC. Check it during summer time.

## Safety and privacy

### 9. Read-only, local and identity-first

- Only private IPv4 addresses (RFC 1918) are accepted. The interface is unencrypted HTTP and must not be reached over the internet. Remote meters work over a subnet-routing or site-to-site VPN, which reaches the meter at its real private address. The CGNAT range (100.64.0.0/10) is rejected: the meter itself never gets an overlay address, so allowing it would widen the allow-list for no real use.
- The network scan covers at most a /24 per adapter and 512 addresses in total, and never sweeps link-local ranges.
- Nothing is POSTed to a newly entered address until its `info` event proves it is an EDP meter with the expected MAC. Keepalive starts only after identity and metering are verified.
- The integration never calls the device's admin endpoints (`configuredevice`, `softreset`, `factoryreset`, `login`, `networklogin`).

### 10. Only an allow-list of device data is kept

**Decision.** Only an allow-list of `info` keys is stored. SSIDs, IP addresses and the cloud host name from the status events are dropped when parsed.

**Why.** None of them is needed, and entity attributes end up in the recorder, diagnostics and bug reports.

## Configuration

### 11. Meters are identified by MAC

**Decision.** The config entry's unique ID is the normalized MAC address. IP changes come in through DHCP discovery (`registered_devices`) or Reconfigure, without changing entity IDs.

### 12. Entry data is minimal

**Decision.** New entries store only `host` and `mac`. The chosen name and the optional property prefix only form the entry title.

**Why.** Values that are never read back go stale, as the stored role did when the topology changed.

### 13. No update listener

**Decision.** The integration registers no update listener.

**Why.** Home Assistant already reloads the entry when a flow updates its host. A listener caused a second reload and a usage warning, and also reloaded on a plain rename.

### 14. Translation files

**Decision.** European Portuguese ships as both `pt.json` (Home Assistant's own code for it) and `pt-PT.json`. The two files are identical and must be kept in sync. Brazilian users (`pt-BR`) fall back to English.

**Why.** `pt-PT.json` is kept deliberately, on the maintainer's decision.

## Meter roles

### 15. A grid total and its phases form the house meter

**Decision.** When a meter has a main point (`GERALBI`, `GERAL` or `GERALPRODUCAO`, usually on endpoint 01), its module endpoints of the same kind are treated as that point's phases and get its role:

| Main point | Phase modules | Role |
|---|---|---|
| `GERALBI` | `MODULOBI` | grid |
| `GERAL` | `MODULOCONSUMO` | home |
| `GERALPRODUCAO` | `MODULOPRODUCAO` | solar |

A meter with `GERALBI` is described as the **house meter (grid)**: that is its suggested name and its type in the scan list. Its total and phase sensors are named as grid import and export, for example "Grid import power (total)" and "Grid export power (phase R)".

**Why.** The reference house meter has `GERALBI` on endpoint 01 and `MODULOBI` on endpoints 02–04. Classifying each endpoint on its own labelled the meter "Mixed measuring points", and its phases "Positive/Negative active power", which hides that they measure the grid connection. A module of a different kind (for example a `MODULOPRODUCAO` circuit on a `GERAL` meter) keeps its own role, and the meter stays "Mixed".

### 16. Per-phase energy counters start disabled when the total is exposed

**Decision.** When a meter exposes its total (an endpoint with phase `RST`, like the house meter's endpoint 01), the energy counters of its R, S and T endpoints are created disabled. Phase power, voltage, current and power factor stay enabled.

**Why.** The total's import and export counters are the ones to use in the Energy dashboard. The phase counters add up to the same energy, so selecting them as well would count it twice. Users who want them can enable them. Meters without an exposed total, such as the solar meter, are not affected.

### 17. The total's power factor starts disabled

**Decision.** The power factor sensor of a total endpoint (phase `RST`) is created disabled. The phase power factors stay enabled.

**Why.** Both reference meters report the total's power factor as 0.0 whatever the load, while each phase reports a real value. A sensor that is always 0.0 only adds noise.

**Revisit if** a firmware starts reporting a real total power factor.

### 18. A closed local interface raises a Repairs issue

**Decision.** When the meter refuses connections for 3 minutes, the integration raises a Repairs issue that explains how to reopen the local interface with the button. The issue is cleared as soon as the meter streams data again, or when the entry is disabled or removed. A meter that does not answer at all (timeouts, no route) raises no issue.

**Why.** After a power cut the meter can come back on the network with its local interface closed. It also closes when it gets no keepalive for some minutes: both reference meters closed during a Home Assistant outage of about 7 minutes, while an outage of about 1 minute did not close the one that was open. The integration then retries forever and the entities stay unavailable, with nothing telling the user that a button press is needed. A refused connection means the meter is up but closed; a timeout usually means it is off, which fixes itself when power returns. The 3-minute delay avoids raising the issue during a reboot.

**Revisit if** a firmware keeps the interface open across reboots, or answers differently when it is closed.

### 19. Only the stream decides availability

**Decision.** A failed keepalive is retried after 10 seconds and never marks the meter unavailable. Three failures in a row log one warning. Entities become unavailable only when the event stream itself fails or stops sending readings for 40 seconds.

**Why.** A keepalive only asks the meter to keep its interface open; it says nothing about the readings. Closing a working stream because one request timed out made every entity unavailable for no reason. If the meter really closes its interface, the stream fails by itself.
