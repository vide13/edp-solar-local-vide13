# Observed local protocol

This is what an EDP Meter Wi-Fi sends on its local HTTP interface. It is based on a read-only capture of a real device (model 4002, firmware 3.6.0, hardware 1.2, three-phase) taken on 2026-12-18. EDP publishes no specification for it. Other models and firmware versions may differ.

## HTTP paths

| Path | Method | Used by the integration | Notes |
|---|---|---|---|
| `/` | GET | Discovery only | The device web page. Discovery looks for `edp.svg`, `scripts.js` and `loadApp()` in it. |
| `/events` | GET | Yes | Server-sent events, described below. |
| `/keepalive` | POST (empty body, `language: 0` header) | Yes, every 30 s | Keeps the local interface active. Sent only after identity and metering are verified. |
| `wizard`, `houseCheck` | GET | No | Diagnostic reports from the device web page. Each takes up to 30 s, and `wizard` includes SIM/4G identifiers. |
| `wifinetworks` | GET | No | Starts a Wi-Fi scan. |
| `login` | POST | **Never** | Exchanges the device password for a session. |
| `validatesession`, `configuredevice`, `softreset`, `factoryreset` | POST | **Never** | Admin actions. The device web page sends them with a `session_id` header from `login`. |
| `networklogin` | POST/DELETE | **Never** | Joins or forgets a Wi-Fi network. The device web page sends it **without** a session; whether the meter then accepts it was not tested. |

The integration is read-only and must never call the paths marked **Never**.

## SSE events

| Event | Cadence | Content |
|---|---|---|
| `info` | Once per connection | `macAddr`, `devId`, `serialNumber`, `model`, `fwVer`, `hwVer`, `isThreePhase`, `is4G`, `isDisplay` |
| `device_config` | About every 5 s | `ti` / `newTi` / `supportedTi` (current-transformer rating in A, active / pending / supported); `endpoints[]` with `endpoint` (1–4), `topology`, `polarityInverted`, `discovered`, and on a house meter's main point `contractedPower` (W) |
| `metering` | About every 1 s | `modules[]` with `ep` ("01"–"04"), `phase` ("RST", "R", "S", "T"), `power_aplus` / `power_aminus` (W), `energy_aplus` / `energy_aminus` (Wh), `voltage` (V), `current` (A), `power_factor` (signed) |
| `wifi_connection` | About every 5 s | `connected`, `signalStrength` (0–3 bars), `connectionName` (SSID), `passwordRequired`, `ipAddr` |
| `aws_connection` | About every 5 s | `connected`, `endpoint` (cloud host), `lastComm` (`HH:MM DD/MM/YYYY`, meter local time), `certDownloadFailed` |
| `fw_update` | About every 5 s | `state` (`IDLE` observed), `version`, `attempt`, `maxAttempts`, `percentage` (−1 when idle) |
| `gsm_connection` | 4G models only | Not observed. The device web page shows it only when `info.is4G` is true. |

Flags arrive either as `true`/`false` or as `1`/`0`.

### Endpoints

| Endpoint | Phase | Meaning |
|---|---|---|
| 01 | RST | Sum of the three phases |
| 02 | R | Phase R (L1) |
| 03 | S | Phase S (L2) |
| 04 | T | Phase T (L3) |

The `topology` of each endpoint is configured through EDP and says what the endpoint measures:

| Topology | Role in the integration |
|---|---|
| `MODULOPRODUCAO`, `GERALPRODUCAO` | solar |
| `GERALBI` | grid |
| `GERAL` | home |
| `MODULOCONSUMO` | load |
| `MODULOBI` | bidirectional, or grid when the meter has a `GERALBI` point ([decision 15](decisions.md)) |
| `EMPTY` | not configured |

`metering` still reports unconfigured endpoints.

Two reference devices were captured, both model 4002, firmware 3.6.0:

| Meter | Endpoint 01 | Endpoints 02–04 |
|---|---|---|
| Solar production meter | `EMPTY`, but still carries the sum of R, S and T | `MODULOPRODUCAO` |
| House (grid) meter | `GERALBI`, with `contractedPower` | `MODULOBI` |

The house meter's local interface opened only when its black button was held through the whole LED sequence: the LED turns off, blinks once, then blinks twice, and the button is released after it blinks twice. Releasing earlier did not open it.

### Sample (values changed)

```
event: metering
data: {"modules":[{"ep":"04","phase":"T","power_aplus":0,"power_aminus":100,"energy_aplus":5678,"energy_aminus":1234567,"voltage":240,"current":0.495,"power_factor":-0.84}, ...]}
```
