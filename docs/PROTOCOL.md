# MSI power supply USB-HID protocol

This document describes the protocol used by MSI power supplies with a micro-USB monitoring
port, as observed on a **MSI MEG Ai1300P PCIE5** (VID `0db0`, PID `56d4`, firmware `1.1`) on
Linux, and cross-checked against the published findings listed at the end. Every frame quoted
below was captured on that unit on 2026-12-31.

## Transport

The device enumerates as a USB full-speed HID device (no report IDs):

```
Bus 001 Device 006: ID 0db0:56d4 Micro Star International MSI-Power
  bInterfaceClass 3 Human Interface Device, bcdHID 1.11
  EP 0x81 IN, interrupt, 64 bytes   EP 0x01 OUT, interrupt, 64 bytes
```

Report descriptor (28 bytes): one 64-byte Input report, one 64-byte Output report, both
vendor-defined (usage page `0xFF00`, 64 usages of 8 bits).

```
06 00 ff 09 01 a1 01 19 01 29 40 15 01 25 40 75 08 95 40 81 00 19 01 29 40 91 00 c0
```

Frames:

```
request   [opcode][register][param0][param1]... zero padded to 64 bytes
reply     [echo of opcode][echo of register][data...] zero padded to 64 bytes
```

- Under Linux, `write()` on `/dev/hidrawN` must be prefixed with a zero report-id byte:
  **65 bytes written, 64 sent**. Replies arrive as exactly 64 bytes, without prefix.
- The device never sends unsolicited reports: it must be polled. A reader should match replies
  on their echo and discard anything else.
- `0xFE` as the second byte of a reply (instead of the register) means *command rejected*.
  A rejected **write** keeps the register echo and puts `0xFE` in the first data byte.
- Handshake `FA 51` is required at the start of every session, before any other command.

## Opcodes and registers

| Opcode | Role |
|---|---|
| `0xFA` | handshake (`FA 51`) |
| `0x51` | read |
| `0x50` | write |

| Register | Read gives | Write takes |
|---|---|---|
| `0x10` `0x11` `0x12` `0x13` | vendor, model, revision, serial (ASCII, NUL terminated) | — |
| `0x20` | mains voltage, LINEAR11 | — |
| `0x22` `0x23` | per-rail 12V voltages / currents (5 words) | — |
| `0x24` `0x25` `0x26` `0x27` `0x28` `0x29` | 12V V/I, 5V V/I, 3.3V V/I | — |
| `0x2A` `0x2B` | output power (W), efficiency (%) | — |
| `0x30` | temperature, LINEAR11 | — |
| `0x40` | fan speed, LINEAR11 | — |
| `0x41` | `[mode, 0, custom duty]` | `[mode, 0, duty]` (mode 1 silent, 3 custom) |
| `0x42` | `[actual duty, calculated duty, (TS: set duty, zero fan flag)]` | — |
| `0x43` | — | `[1|0]` fan stop at low load |
| `0xC0` | `1` single rail, `2` multi-rail | `[1|2]` (rejected when already in that state) |
| `0xC4` | — | buzzer switch |
| `0xD0` `0xD1` | uptime (uint32, seconds), total uptime counter | — |
| `0xE0` | all measurements (layout depends on the model) | — |
| `0xE1` | protection alerts (one byte per alert) | — |
| `0xF1` | — | save settings (`[0]`); accepted reply `50 F1 FC` |

## Values: PMBus LINEAR11

Little-endian 16-bit words: 5-bit signed exponent (bits 15–11) and 11-bit signed mantissa.

```
value = mantissa * 2**exponent      mantissa = raw & 0x7FF (sign-extended), exponent = raw >> 11 (5 bits, sign-extended)
```

Examples captured: `ff d2` → `0xD2FF` → 767 × 2⁻⁶ = 11.984 V; `37 f0` → `0xF037` → 55 × 2⁻² = 13.75 A;
`59 08` → `0x0859` → 89 × 2¹ = 178 W; `c3 f9` → `0xF9C3` → 451 × 2⁻¹ = 225.5 V.

**Trap:** a stopped fan answers `00 08` (`0x0800`): mantissa 0, exponent 1, i.e. **0 RPM**, and
not 2048 as a plain integer would suggest.

## `51 E0` layouts

The reply carries 40 bytes of data; their meaning depends on the model family.

### P layout (MEG Ai1000P / Ai1300P) — verified on hardware

Twenty LINEAR11 words:

| Words | Meaning |
|---|---|
| 0–9 | 12V1…12V5: voltage and current per rail |
| 10–11 | 12V: total voltage and current |
| 12–15 | 5V (V, I), 3.3V (V, I) |
| 16–19 | output power (W), efficiency (%), temperature (°C), fan speed (RPM) |

Captured reply (13.75 A on 12V, 178 W, 21 °C, fan stopped):

```
51 e0 ff d2 13 f0 ff d2 1c f0 ff d2 00 f0 ff d2 04 f0 ff d2 04 f0 ff d2 37 f0
83 ca 25 e0 ab c9 11 e0 59 08 be ea 15 00 00 08 00 00 00 00 00 00 00 00 00 00 00 00
00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
```

Cross-checks that passed on the unit: the sum of the five per-rail currents (4.75 + 7.00 + 0 +
1.00 + 1.00 = 13.75 A) equals the total 12V current; the sum of V×I over the three rails
(≈ 179.6 W) matches the reported power within 1 %.

### T layout (MEG Ai1600T) — from published notes, untested

Ten words: 12V (V, I), 5V (V, I), 3.3V (V, I), power, efficiency, temperature, fan.

### TS layout (MPG Ai1300TS / Ai1600TS) — from published notes, untested

Currents only: 12V, 5V, 3.3V (3 words), then twelve 12V-2x6 per-pin currents (words 3–14), power
(word 15), efficiency (16), **plain uint16** temperature (17), fan (18). Voltages are not carried
by this layout.

## `51 E1` alerts

One byte per alert, `01` = active. The alerts carried depend on the family:

| Family | Bytes |
|---|---|
| P | OVP 12V/5V/3.3V, UVP 12V/5V/3.3V, OCP 12V/5V/3.3V, OCP 12V1…12V5, OPP, OTP, Fan, AC (18) |
| T | OVP ×3, UVP ×3, OCP ×3, OPP, OTP, Fan, AC (13) |
| TS | OCP 12V/5V/3.3V, OCP of the 12 pins of the two 12V-2x6 connectors, OPP, OTP, Fan (18) |

## Identity on the reference unit

```
FA 51 → "MEG Ai1300P"      51 10 → "MSI"      51 12 → "11" (firmware 1.1)      51 13 → "20250907-00104"
```

## Credits

The protocol was first documented by the community. This project re-verified it on hardware and
wrote its own implementation:

- [JackDoan/msi-psu](https://github.com/JackDoan/msi-psu): Linux kernel module (`SPDX-License-Identifier: GPL-2.0-or-later`), derived from the in-tree `corsair-psu` and `corsair-cpro` drivers. Source of the opcodes, registers, handshake and write semantics.
- [onlyjco/msi-psu-tool](https://github.com/onlyjco/msi-psu-tool): `psu_protocol.py` (MIT), obtained by static analysis of MSI Center's `API_Power Supply Unit.dll` and verified on an Ai1300P. Source of the three `51 E0` layouts, the alert tables and the per-model write behaviour.
- [T910317/msi-psu-reader](https://github.com/T910317/msi-psu-reader) (MIT) and [LexYoung2005/msi-psu-monitor](https://github.com/LexYoung2005/msi-psu-monitor) (MIT, Ai1300TS captures).
