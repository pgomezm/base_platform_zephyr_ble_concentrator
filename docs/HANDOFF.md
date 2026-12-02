# Handoff: Wi-Fi bench bring-up and fixes (2026-12-02)

Repo: `D:\ZephyrWS\base_platform_zephyr_ble_concentrator`, branch `main`, base commit `0da30a1`.
**Nothing is committed.** Nine modified files plus one untracked file that is not from this session (see "Not mine").

## TL;DR

The Wi-Fi config (ESP32-S3 DevKitC) runs end to end on the bench: endpoint, then BLE, then the concentrator, then Wi-Fi, then `uplink_server.py` on the PC. Bringing it up exposed four problems, all fixed and verified:

| # | Problem | Fix | Verified |
|---|---|---|---|
| 1 | An AP refusing an association put the device in terminal `HARD_ERROR` | Network bring-up moved from `initialize()` to `connect()`, so a failure goes through `SOFT_ERROR` retry/backoff | On hardware: refused, then retry 30 s later, then associated, connected, dispatching |
| 2 | `uplink_server.py` hung on a dead connection after a board reset | A new connection supersedes the old one; TCP keepalive (about 20 s) for a peer that never returns | Scripted test on a spare port |
| 3 | Two servers could bind the same port on Windows and silently split connections | `SO_EXCLUSIVEADDRUSE` on Windows (`SO_REUSEADDR` elsewhere) | Second server exits 1 with WinError 10048 |
| 4 | Python decoder read 25-byte records; firmware sends 26 (`status_flags`, commit `05d8b1c`). Stream desynced once 2 or more records came in | `_RECORD_FMT` gets `B`, `Record.status_flags` added; tests now read sizes from the firmware's `static_assert` | 31/31 pass; 22 fail against the old decoder |

## Bench configuration (as left)

- `prj_local.conf` (gitignored): SSID `LOQUERO_QUINCHO`, server `192.168.1.139` (PC Wi-Fi adapter), **port changed 5000 to 5001**. On this PC, port 5000 is held by Docker Desktop (`com.docker.backend`, `::`) and WSL (`wslrelay`, `::1`).
- Board: ESP32-S3-DevKitC-1, USB-C socket labelled **`UART`** (CP210x, VID 0x10C4). The Zephyr console is on `uart0`, so it comes out there.
- The device gets `192.168.1.222` over DHCP.
- The flashed firmware includes fix #1. Fix #4 is host-side only and needs no reflash.
- The user runs `uplink_server.py` in their own window. **It must be restarted to pick up fixes 2, 3 and 4.**

## Changes in detail

### 1. Firmware: association failure is retryable
- [socket_link.cpp:39](../src/hal/link/socket/socket_link.cpp#L39): `initialize()` no longer touches the network and returns `NO_ERROR`.
- [socket_link.cpp:50](../src/hal/link/socket/socket_link.cpp#L50): `connect()` calls `bring_up_network()` when `!m_network_up`, or when `network_still_up()` returns false. It logs `network ready, uplink server ...` on success.
- [socket_link.hpp:99](../src/hal/link/socket/socket_link.hpp#L99): new protected `virtual bool network_still_up() const`, default `true` (the wired backend). New member `m_network_up`.
- [link_wifi.cpp:293](../src/hal/link/wifi/link_wifi.cpp#L293): the override returns `s_associated`. The net_mgmt handler already clears that flag on disassociation, so a mid-operation drop now re-associates on the next `connect()`.
- Why this works: `svc::comms` maps any `connect()` failure to `NETWORK_JOIN_FAILED`, which sends `STARTUP` or `SOFT_ERROR` into a retry with doubling backoff (30 s start). A failed `initialize()` gives `SERVICES_FAILED`, which goes to `HARD_ERROR`.
- Trade-off: genuine config errors (empty SSID, no Wi-Fi interface) now retry forever with backoff instead of hard-failing. Each attempt logs the error.
- Observed root cause of the refusals: an AP refuses re-association (`status -1`) for roughly a minute after a quick reset. The diagnostic scan shows the SSID at -42 to -47 dBm. It is not a PSK problem.
- Builds clean, no warnings: `wifi` (FLASH 655124 B, DRAM 64.43%) and `tcp`. `lora` is unaffected because it does not use `SocketLink`, and it was not rebuilt.

### 2 and 3. `tests/utils/uplink_server.py`
- Restructured around `select()` with a 1 s poll, so Ctrl-C works on Windows: `open_server()` (line 124), `enable_keepalive()` (152), `Session` (168), `feed()` (182), `main()` (210).
- `serve_one()` was removed. Nothing else used it.
- `--once` semantics are kept. `listen(4)`. The bind-failure message names Docker/WSL and `--port`.

### 4. Decoder record size
- [uplink_protocol.py:25](../tests/utils/uplink_protocol.py#L25): `"<6sbHbBHhhhHIB"`, `RECORD_SIZE` is 26. `Record.status_flags` is relayed uninterpreted.
- Server output gains `status 0x..`, and the CSV gains a `status_flags` column. An old CSV that is appended to will lack the header for it.
- [test_uplink_protocol.py](../tests/pytest/test_uplink_protocol.py): `firmware_size()` regex-reads `static_assert(sizeof(X) == N)` from `src/svc/comms/comms_protocol.hpp`. `CAPTURED` is now a real 64-byte, 2-record Wi-Fi frame; the old one was a 37-byte LoRa capture in the 25-byte format. New tests: a regression that leaves nothing in the stream, and status-flags passthrough.

### Docs
- [docs/COMMANDS.md](../docs/COMMANDS.md) (Wi-Fi sequence): replaced the stale "retries five times and stops in HARD_ERROR" text. Added the AP-refusal note, the superseding behaviour and the one-server rule.
- [src/hal/link/link.md](../src/hal/link/link.md): explains why `bring_up_network()` runs from `connect()`.
- [tests/README.md](../tests/README.md): third protocol break noted.

## Open items

1. **Stale 25-byte figures in the firmware docs.** The records-per-fragment capacity math must be recomputed with 26, not just edited in place:
   - `Kconfig:149`
   - `docs/ARCHITECTURE.md:239` and `:292`
   - `src/svc/comms/comms.md:75-76` (says 37 B for one device; it is now 38) and `:107`
2. **Pre-existing clang-format violations**, not from this session: `src/eda/port/port.{cpp,hpp}`, `src/app/state_machine/{startup,listening,hard_error}/*.cpp`. `run_format_tool.py --check` fails on them on the base commit too.
3. **Wired TCP backend** compiles with fix #1 but has never run on hardware.
4. Not mine: an untracked `docs/PROTOCOL_V2.md` ("proposal, awaiting approval"). It says "Records are unchanged: 26 bytes", which is consistent with fix #4. The v2 TCP framing it proposes (magic, version, length) would have turned the bug in #4 from a silent desync into an immediate error.

## Environment gotchas (Windows, this machine)

- Activate the venv first: `D:\ZephyrWS\.venv\Scripts\activate`. Without it, the Wi-Fi build fails on a missing `esptool`.
- In an agent shell the inherited PATH may be stale: CMake was "not found" although `C:\Program Files\CMake\bin` is on the machine PATH. Reload it with `$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')`.
- Wrap build and flash output in `cmd /c "... 2>&1"`. Otherwise PowerShell 5.1 turns stderr into errors.
- **Opening the board's serial port can reset it** (DTR/RTS). A quick reset makes the AP refuse the next association, which now costs 30 s of `SOFT_ERROR` rather than a dead board. For a clean capture, pulse EN explicitly (`rts=True` for 200 ms with `dtr=False`) and read; `tests/utils/console.py` is the user-facing tool.
- PowerShell `*>` redirection of a long-running `python` did not flush the uplink server's output to file. Use bash with `python -u ... > file`.
- The C: drive ran out of space mid-session and the user freed about 7 GB. The temp/scratchpad folder was wiped as part of that.
- Build and flash order for Wi-Fi: start the uplink server **before** flashing or resetting.

## Commands

```sh
D:\ZephyrWS\.venv\Scripts\activate
python tests\utils\uplink_server.py --port 5001 --format both
python build_flash_tools\run_build_tool.py --config wifi
python build_flash_tools\run_flash_tool.py --config wifi
python tests\utils\console.py
python -m pytest tests\pytest -q
```
