# Uplink protocol v2

Status: **proposal, awaiting approval.** Nothing below is implemented yet.

v1 is the format `src/svc/comms/comms_protocol.hpp` defines today. v2 makes
every uplink self-describing and gives every fragment an id that is unique for
the life of the device. A Kconfig choice selects one or the other; v1 stays the
default until the platform decodes v2.

## 1. What changes, and why

| problem seen on the platform | v1 cause | v2 answer |
| --- | --- | --- |
| On TCP the record size must be guessed, and one lost byte desynchronises the stream for good | no version, no framing | TCP frame prefix: magic, version, length (and CRC, see 5) |
| Every BOOT uplink has the same id as the previous boot's | `sequence` is RAM, starts at 1 on every boot | boot counter persisted in flash, one write per boot |
| Ids repeat after a wrap (65 536 cycles: about 45 days at the 60 s period `prj.conf` sets for every build today, 23 days at the 30 s Kconfig default for TCP) | `sequence` is 16 bits | `sequence` is 32 bits: 4 000 years at 30 s |
| A status sent again looks new | nothing marks a repeat | `RESEND` flag, and the id stays the same on a resend |

Records are unchanged: 26 bytes, as defined today.

## 2. Header (12 bytes in v1, 18 bytes in v2)

All fields little-endian, packed, no padding.

| offset | size | field | meaning |
| --- | --- | --- | --- |
| 0 | 4 | `concentrator_id` | `CONFIG_APP_CONCENTRATOR_ID`. Unchanged from v1. |
| 4 | 4 | `boot_count` | **New.** Number of times this unit has booted with v2 firmware, 1 on the first. Persisted in flash, incremented once per boot, before the first uplink. |
| 8 | 4 | `sequence` | **Widened from 16 bits.** Dispatch cycle within this boot, 1 for the first cycle. Increments once per cycle, never per fragment: every fragment of a cycle carries the same value. Heartbeats count as cycles. A cycle skipped because the link could not make room sends nothing and does not. |
| 12 | 1 | `fragment_index` | Zero-based index of this fragment within the cycle. |
| 13 | 1 | `fragment_count` | Fragments sent in this cycle (at most `APP_LINK_LORA_MAX_UPLINKS_PER_DISPATCH` on LoRa). |
| 14 | 1 | `record_count` | Records in this fragment. 0 with `HEARTBEAT`. |
| 15 | 1 | `dropped_adv_reports` | Advertising reports dropped since boot, saturating at 255. |
| 16 | 1 | `evicted_devices` | Devices evicted from the table since boot, saturating at 255. |
| 17 | 1 | `flags` | See below. |

Then `record_count` × 26-byte records, exactly as in v1.

Flags:

| bit | name | meaning |
| --- | --- | --- |
| 0x01 | `BOOT` | First uplink since this boot. As in v1. |
| 0x02 | `HEARTBEAT` | No records: alive, nothing new. As in v1. |
| 0x04 | `RESEND` | **New.** These exact bytes, with this id, have been handed to the transport before. |
| 0x08 | `BOOT_COUNT_UNSAVED` | **New, proposed.** The incremented boot counter could not be written to flash, so a later boot may reuse this `boot_count`. Set on every uplink of that boot. |
| 0xF0 | reserved | Sent as 0. Decoders ignore them; a bit whose meaning a v2 decoder must know takes a new version. |

`boot_count` is 32 bits, not the 16 the request named as a minimum. 16 bits
wraps after 65 536 boots. A crash loop at one boot every 10 s gets there in 7.6
days, and the flash allows far more boots than that (section 6), so a 16-bit
counter would wrap first. The two extra bytes cost no record at any data rate
(section 4).

## 3. Unique message id

```text
c<concentrator_id>-b<boot_count>-s<sequence>-f<fragment_index>
```

`concentrator_id` as 8 lowercase hex digits; the others in decimal. Example:
`c00000001-b42-s17-f0`.

Unique for the life of the unit, provided that:

1. **`concentrator_id` is unique per unit.** Today it is fixed per build
   config by `run_build_tool.py`: `lora` is 2, `wifi` is 1, and `tcp` keeps
   the Kconfig default, 1. That tells the two bench units apart, but two units
   built from the same config share an id (see open question Q4). Until that
   is settled, the platform should qualify the id with the transport identity
   it already has: the DevEUI on LoRaWAN, the connection's address on TCP.
2. **The flash is not fully erased.** A firmware update keeps the counter. A
   full chip erase (for example `west flash --erase`) restarts it at 1. The
   platform sees `boot_count` go backwards and should treat that as "counter
   reset", not as a duplicate.
3. **`BOOT_COUNT_UNSAVED` is clear.** When it is set, the id may repeat in a
   later boot.

A repeated id with `RESEND` set is the same fragment again: same bytes, so
drop the copy. A repeated id without `RESEND` cannot come from this firmware
except under conditions 2 and 3.

What the id does **not** cover: a *reading* that failed to send is not
acknowledged, stays pending, and goes out in a later cycle under a new id (this
is what `subsystem.cpp` does today, on purpose). That is a new message carrying
an old reading. The platform tells it apart by the record itself: endpoint
address plus `endpoint_timestamp`.

## 4. LoRaWAN

**Version.** Carried by the FPort, no prefix: FPort 1 is v1 (the value
`link_lora.cpp` sends on today), and v2 gets a port of its own. Which port is
open question Q6: FPort 2 was this note's first choice, but the separate DR0
short-heartbeat proposal asks for it too. The payload is the header and
records, nothing else. The platform has asked to route by FPort, never by
payload length, and v2 depends on that.

**Capacity.** US915, maximum application payload with no MAC commands riding
along, from the LoRaWAN Regional Parameters. These match `GATEWAYS.md` (the
gateway allows DR0 to DR4) and `CONSERVATIVE_MAX_PAYLOAD = 11` in
`link_lora.cpp`. Records per fragment = floor((payload − header) / 26).

| DR | modulation | payload | v1, 12 B header | v2, 18 B header | v2 + CRC, 20 B | header budget before losing a record |
| --- | --- | --- | --- | --- | --- | --- |
| DR0 | SF10 BW125 | 11 B | 0, header does not fit: never sent at, the DR1 floor raises it first | 0, same | 0, same | n/a |
| DR1 | SF9 BW125 | 53 B | 1 (15 B spare) | 1 (9 B spare) | 1 (7 B spare) | 27 B |
| DR2 | SF8 BW125 | 125 B | 4 (9 B spare) | 4 (3 B spare) | 4 (1 B spare) | **21 B** |
| DR3 | SF7 BW125 | 242 B | 8 (22 B spare) | 8 (16 B spare) | 8 (14 B spare) | 34 B |
| DR4 | SF8 BW500 | 242 B | 8 | 8 | 8 | 34 B |

Per cycle, with the default 3 uplinks: 3 / 12 / 24 / 24 records at DR1 / DR2 /
DR3 / DR4, the same in v1 and v2.

**v2 costs no record at any data rate**, including the lowest. DR0 carries no
record in v1 either, and since commit `80d6a84` nothing is sent there at all:
every dispatch raises the rate to `APP_LINK_LORA_MIN_DATARATE` (default DR1)
first. v2 keeps that floor unchanged; with an 18-byte header and one record,
44 bytes, DR1 still fits. DR2 is the binding rate: a header above 21 bytes
would lose a record there. With the 18-byte header, 3 bytes of that margin are
left.

Cost per fragment: 6 more bytes on the air.

## 5. TCP and Wi-Fi

Both use `hal/link/socket`, so both get the same frame. v1 builds keep sending
bare fragments, exactly as today.

| offset | size | field | meaning |
| --- | --- | --- | --- |
| 0 | 2 | `magic` | Value to come from platform ADR 0011 (open question Q1). |
| 2 | 1 | `version` | `2`. |
| 3 | 2 | `length` | Bytes of payload that follow, little-endian. Header + records; at most 242 today. |
| 5 | `length` | payload | The same 18-byte header and records as on LoRaWAN. |
| 5 + `length` | 2 | `crc` | **Recommended, see below.** CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final XOR) over `version`, `length` and payload, little-endian. Zephyr: `crc16_itu_t(0xFFFF, …)`; Python: `binascii.crc_hqx(data, 0xFFFF)`. |

Resynchronising: on a bad magic, an implausible length or a CRC mismatch, the
reader drops one byte and searches for the next magic. The magic alone cannot
make this safe, because the same two bytes can occur inside a record; the CRC
is what tells a real frame from a false match.

**Where the CRC goes: recommended on TCP only, not in the LoRaWAN payload.**
The request proposes it over header and body on every transport. On LoRaWAN it
fits (20 bytes, last column of the table above) but adds nothing: the radio
frame already has a PHY CRC and a 4-byte MIC that the network server checks
before the payload goes anywhere. It would also use 2 of the 3 bytes left at
DR2, so the next header field would cost a record there. On TCP the stream is
already checked byte by byte (TCP checksum, Ethernet FCS); what the CRC buys
there is the resync above. Keeping the CRC in the TCP frame keeps the v2 payload
identical on both transports.

## 6. Boot counter

- Stored through Zephyr settings, key `app/boot_count`, `uint32_t`.
- At startup, before the comms service may dispatch: load, add 1, save, then
  use the new value. **Exactly one write per boot.** No key yet means 0, so the
  first v2 boot is 1.
- If the save fails, the new value is still used, `BOOT_COUNT_UNSAVED` is set
  on every uplink of this boot, and the failure is logged.
- **Power loss.** An NVS entry is written data first, then its allocation
  entry, which carries a CRC. Power cut mid-write leaves the previous value
  readable, so the next boot increments from that. No uplink has used the new
  value at that point, because it is saved before it is used.
- **Builds.** Today only `APP_LINK_LORA` selects `FLASH`, `NVS` and `SETTINGS`
  (see the note in `prj.conf`). A v2 build selects them on TCP and Wi-Fi too.
  A v1 build does not change.

**How many boots the flash allows.** An NVS entry is an 8-byte allocation
entry plus the data rounded up to the write block (4 bytes on both parts), so
12 bytes per boot. A 4 KiB sector holds about 340. NVS writes sectors in
rotation and erases a sector only when it reclaims it, so every sector of the
partition is erased once per (sectors × 340) boots.

| board | flash | erase endurance | storage partition | boots, counter alone |
| --- | --- | --- | --- | --- |
| nRF52840 DK (LoRa, TCP) | internal | 10 000 cycles (nRF52840 Product Specification) | 32 KiB, 8 sectors | about 27 million |
| ESP32-S3-DevKitC-1 (Wi-Fi) | external SPI NOR on the module | **not confirmed**: depends on the module's flash part; typical SPI NOR is 100 000 | 192 KiB, 48 sectors | about 1.6 billion, if 100 000 holds |

"Counter alone" is the honest bound. On the LoRa build the partition is shared
with the LoRaWAN stack, which writes its own MAC context (DevNonce and more) on
every join, and those writes are larger than 12 bytes. The implementation
measures the bytes written per boot on the bench (NVS free space before and
after) and replaces the first row with the measured figure. Even if the LoRaWAN
writes were a hundred times the counter's, a unit could reboot every minute for
six months before reaching the bound.

## 7. Selecting the version

```kconfig
choice APP_UPLINK_PROTOCOL
    default APP_UPLINK_PROTOCOL_V1
config APP_UPLINK_PROTOCOL_V1    # today's format, unchanged byte for byte
config APP_UPLINK_PROTOCOL_V2    # this document
```

Every build logs the selected version once at boot, for example
`uplink protocol v2, boot 42`.

## 8. Open questions

- **Q1.** The magic value and the exact TCP frame layout of platform ADR 0011.
  The platform repository is private and could not be read from here, so the
  layout in section 5 follows the request, not the ADR.
- **Q2.** CRC: TCP frame only (recommended), every transport, or none.
- **Q3.** `RESEND`: no code path in this firmware sends the same fragment
  twice today. A failed fragment is rebuilt in a later cycle under a new id
  (section 3). Either the flag is defined now and set by the encoder only when
  asked (unit-tested, golden frame generated, never seen in the field yet), or
  the firmware gains a retry of the failed fragment with the same id. The first
  is smaller; the second changes the dispatch behaviour.
- **Q4.** `concentrator_id` is fixed per build config (`lora` 2, `wifi` 1),
  so every unit built from one config shares it. Derive it from the SoC's
  factory id, the way the DevEUI already is, or keep it a per-installation
  value someone must set?
- **Q5.** `BOOT_COUNT_UNSAVED`: keep the flag, or treat a failed save another
  way?
- **Q6.** The LoRaWAN port for v2. The DR0 short heartbeat, a separate
  proposal now waiting for a platform ADR, asks for FPort 2, and so did this
  note. Options:
  - (a) Heartbeat on FPort 2, v2 on FPort 3. Matches what the platform is
    already reviewing. Recommended.
  - (b) v2 on FPort 2, heartbeat on FPort 3. The platform's review would have
    to change ports.
  - (c) One port for both, told apart by length or a type byte. Rejected: the
    platform asks to route by FPort, not by payload.

  If the heartbeat is adopted, its `LOW_DATARATE` flag should take the same
  bit in v2, `0x10`, so the two formats never give one bit two meanings.
