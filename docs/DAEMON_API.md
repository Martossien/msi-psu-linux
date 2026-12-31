# Daemon API (version 1)

The daemon (`msi-psu daemon`, normally started by systemd) is the only process that talks to the
power supply. It exposes:

- a **Unix socket** `/run/msi-psu/msi-psu.sock` (mode `0666`, JSON lines) for the command line and the TUI;
- an **HTTP** endpoint on `127.0.0.1:9460` (`--http-bind`, `--http-port`, `--no-http`) for Prometheus.

## Unix socket

One JSON object per line, one reply per connection.

```bash
printf '{"cmd":"status"}\n' | socat - UNIX-CONNECT:/run/msi-psu/msi-psu.sock
```

Replies:

```json
{"ok": true,  "api": 1, "data": {...}}
{"ok": false, "error": "control refused: ...", "code": "forbidden"}
```

| Request | `data` |
|---|---|
| `{"cmd":"ping"}` | `{"api":1,"version":"1.0.0","uptime_s":12.5,"interval":1.0,"allow_write":false,"pid":1234}` |
| `{"cmd":"status"}` | `{"sample":{...},"sample_age_s":0.4,"stale":false,"poll_errors":0,"last_error":null,"interval":1.0,"gpus":{...}}` — `gpus` is the `gpus` reply |
| `{"cmd":"history","seconds":60}` | `{"points":[{"t":59.9,"watts":158.0,"temperature_c":23.0},...],"seconds":60.0}` — `t` counts from the start of the window |
| `{"cmd":"stats"}` | `{"1m":{"avg":161.2,"max":190.0,"tmax":23.0,"samples":60},"5m":{...},"15m":{...}}` |
| `{"cmd":"gpus"}` | `{"gpus":[{"index":0,"bus":"01:00.0","name":"RTX 3090","power_w":18.35,"power_limit_w":350,"temperature_c":22,"utilization_percent":0},...],"summary":{"count":8,"total_w":111.8,"on_psu":[0,3] or null,"on_psu_w":33.2 or null},"available":true,"age_s":0.4,"stale":false,"error":null}` |
| `{"cmd":"info"}` | `{"model":"MEG Ai1300P","handshake_model":"MEG Ai1300P","vendor":"MSI","revision":"1.1","serial":"…","pid":"56d4","layout":"P","nominal_watts":1300,"layout_validated":true,"device":"/dev/hidraw8"}` |
| `{"cmd":"read","reg":"e0"}` | `{"reg":"e0","data":"ff d2 13 f0 …"}` — read-only registers |
| `{"cmd":"fan","mode":"custom","duty":40,"save":false}` | `{"accepted":true}` — root + `--allow-write` |
| `{"cmd":"zero_fan","enable":true}` / `{"cmd":"multirail","enable":false}` / `{"cmd":"save"}` | `{"accepted":true}` |

Error codes: `forbidden` (control not allowed), `unknown_command`, or a `bad request:` message.

### Sample schema (`status` → `sample`)

| Key | Type | Notes |
|---|---|---|
| `time` | float | Unix time of the reading |
| `model`, `pid`, `layout`, `nominal_watts` | str, str, str, int | `layout` is `P`, `T` or `TS` |
| `watts_out` | float | output power |
| `efficiency_percent` | float | as reported by the unit |
| `watts_in_est` | float or null | `watts_out / efficiency` (estimate) |
| `temperature_c` | float | |
| `fan_rpm` | int | 0 when stopped |
| `fan_mode`, `fan_mode_name`, `fan_duty_percent`, `fan_custom_duty` | int, str, int, int | |
| `vin_v` | float or null | mains voltage |
| `rails` | object | `12v1`…`12v5`, `12v`, `5v`, `3v3` → `{volts, amps}`; volts are `null` on TS models |
| `pins_12v2x6` | list | twelve per-pin currents on TS models, else empty |
| `multirail` | bool or null | |
| `alerts_active` | list of str | names of the protections currently tripped |
| `uptime_s`, `uptime_total_s` | int or null | counters of the unit |

## HTTP

| Path | Content |
|---|---|
| `/metrics` | Prometheus text exposition (`msi_psu_*`); `msi_psu_up 0` when the last poll failed |
| `/status.json` | the `status` payload; HTTP 503 when no fresh sample |
| `/healthz` | `ok` |

Windowed series are computed from the in-memory buffer (one hour by default, `--history`):
`msi_psu_watts_out_avg{window="1m"|"5m"|"15m"}`, `msi_psu_watts_out_max{window}`,
`msi_psu_temperature_celsius_max{window}`.
