# Handoff: Wi-Fi bench bring-up and fixes (2026-12-02)

Repo: `D:\ZephyrWS\base_platform_zephyr_ble_concentrator`. Branch `fix/wifi-bench-bringup`, four commits on top of `main` at `0da30a1`, plus uncommitted corrections (see "Git state").

## Rules for whoever continues

- **Report, do not decide.** Anything that changes where a device sends its data, a port, an address, a shared configuration, or a process, container or service you did not start: stop and ask the bench owner, with the options and what each one breaks. A conflict you find is a finding to report, not a problem to route around.
- Do not touch anything outside this repository: the platform repository, Docker, WSL, network settings.
- Do not commit. Propose the git commands and stop. No trailers naming a tool or vendor in commits or files.
- Keep working what works today: TCP, LoRa, heartbeats, BOOT statuses, the counters and the 26-byte records. Say so before making any change that could affect them.
- `docs/PROTOCOL_V2.md` is the owner's request in progress. Leave it untouched.

## The bench target is the platform on port 5000

Port 5000 on the bench PC (`192.168.1.139`) is the **data platform's TCP gateway (`gateway-tcp`)**. It runs in the platform's bench and dev Docker stacks, and it is the concentrator's real receiver in the field set-up. It shows up as `com.docker.backend` and `wslrelay` because it is the platform, not a stray process.

**Mistake made in this session, now reverted:** the device was moved from 5000 to 5001 to make room for `uplink_server.py`. That took concentrator 1 off the platform: its dashboard and packet report showed it silent, and it invalidated a bench check running there. `prj_local.conf` is back on `192.168.1.139:5000`, and the firmware was rebuilt and reflashed, because the port is compiled in (`src/config.hpp:131`, a `constexpr` from `CONFIG_APP_LINK_WIFI_SERVER_PORT`).

`tests/utils/uplink_server.py` is a **debugging tool**. Run it only on request, on a port other than 5000, and only for the duration of a test. Pointing a device at it disconnects that device from the platform.

## Current device state (as left)

- The firmware flashed at about 15:33 UTC targets `192.168.1.139:5000`. The console confirmed `network ready, uplink server 192.168.1.139:5000`.
- **The first association was refused.** The AP refuses for about a minute after a reset. The retry 30 s later associated, at 15:34:19Z.
- **The TCP connect to :5000 times out** (`failed (116)`, ETIMEDOUT) at 15:34:22Z, 15:35:25Z and 15:37:28Z. At about 15:35Z, **no socket was listening on port 5000 on the PC at all** (read-only `Get-NetTCPConnection`). The platform gateway appeared to be down. Nothing was started or changed to fix it.
- Because of that, **no dispatch has happened yet** with port 5000. The device sits in `SOFT_ERROR`, retrying with backoff: next attempts at about 15:41:28Z and 15:49:28Z, then every 15 min (the cap). A reset makes it retry at once, plus about 30 s if the AP refuses the first association.
- Board: ESP32-S3-DevKitC-1, USB-C socket **`UART`** (CP210x, VID 0x10C4); the Zephyr console is on `uart0`. Device IP `192.168.1.222` (DHCP). SSID `LOQUERO_QUINCHO`.

## What was fixed (kept; the owner confirmed these are good)

| # | Problem | Fix | Verified |
| --- | --- | --- | --- |
| 1 | An AP refusing an association put the device in terminal `HARD_ERROR` | Network bring-up moved from `initialize()` to `connect()`, so a failure goes through `SOFT_ERROR` retry/backoff | On hardware, twice: refused, retried 30 s later, associated |
| 2 | `uplink_server.py` hung on a dead connection after a board reset | A new connection supersedes the old one; TCP keepalive (about 20 s) for a peer that never returns | Scripted test on a spare port |
| 3 | Two servers could bind one port on Windows and silently split connections | `SO_EXCLUSIVEADDRUSE` on Windows (`SO_REUSEADDR` elsewhere) | A second server exits 1 with WinError 10048 |
| 4 | The Python decoder read 25-byte records; the firmware sends 26 (`status_flags`, commit `05d8b1c`). The stream desynced once 2 or more records came in | `_RECORD_FMT` gets `B`, `Record.status_flags` added; the tests read the sizes from the firmware's `static_assert` | 31/31 pass; 22 fail against the old decoder |

### 1. Firmware

- [socket_link.cpp:39](../src/hal/link/socket/socket_link.cpp#L39): `initialize()` no longer touches the network.
- [socket_link.cpp:50](../src/hal/link/socket/socket_link.cpp#L50): `connect()` runs `bring_up_network()` when `!m_network_up`, or when `network_still_up()` returns false.
- [socket_link.hpp:99](../src/hal/link/socket/socket_link.hpp#L99): new protected `virtual bool network_still_up() const`, default `true` (the wired backend).
- [link_wifi.cpp:293](../src/hal/link/wifi/link_wifi.cpp#L293): the override returns `s_associated`, so a mid-operation disassociation re-associates on the next `connect()`.
- Why it works: any `connect()` failure becomes `NETWORK_JOIN_FAILED`, which goes into `SOFT_ERROR` backoff (30 s doubling to 15 min). A failed `initialize()` becomes `SERVICES_FAILED`, which goes to `HARD_ERROR`.
- Trade-off: real config errors (empty SSID, no Wi-Fi interface) now retry forever instead of hard-failing. Each attempt logs the error.
- Effect on the other configs: `tcp` gets the same behaviour (builds clean, never run on hardware). `lora` does not use `SocketLink`. Heartbeats, BOOT, the counters and the record format are untouched.

### 2 and 3. `tests/utils/uplink_server.py`

- Built around `select()` with a 1 s poll: `open_server()`, `enable_keepalive()`, `Session`, `feed()`, `main()`. `serve_one()` was removed; nothing else used it.
- The bind-failure message now says that port 5000 is the platform's, and does **not** advise moving the device.

### 4. Decoder

- [uplink_protocol.py:25](../tests/utils/uplink_protocol.py#L25): `"<6sbHbBHhhhHIB"`, `RECORD_SIZE` 26, `Record.status_flags` relayed uninterpreted. The server prints `status 0x..`; the CSV gains a `status_flags` column, so an old CSV that is appended to lacks its header.
- [test_uplink_protocol.py](../tests/pytest/test_uplink_protocol.py): `firmware_size()` reads `static_assert(sizeof(X) == N)` from `comms_protocol.hpp`. The fixture is a real 64-byte, 2-record bench frame.

### Docs

- [docs/COMMANDS.md](COMMANDS.md): the platform on port 5000 is the bench target; `uplink_server.py` is a debugging tool on another port, used only on request. The advice to move the device off 5000 was removed. The `ETIMEDOUT` troubleshooting entry now says to report, not reroute.
- [src/hal/link/link.md](../src/hal/link/link.md): why `bring_up_network()` runs from `connect()`.
- [tests/README.md](../tests/README.md): third protocol break noted.

## Open items (findings, not fixed)

1. ~~Port 5000 did not answer~~. **Resolved on the platform side:** the owner brought the gateway back up. The device connected at 15:49:31Z on its scheduled retry, with no reset, and dispatched at 15:50:31Z (first dispatch on 5000), 15:51:31Z and 15:52:31Z. Each dispatch was 2 records, 64 bytes, with no errors.
2. ~~The "uplink server" VS Code task ran on 5000~~. **Done, on the owner's decision:** `.vscode/tasks.json` passes `--port 5099`.
3. ~~`uplink_server.py --port` defaulted to 5000~~. **Done, on the owner's decision:** the default is 5099. `tests/README.md` and `docs/COMMANDS.md` say so, and present the tool as debugging-only.
4. **Stale 25-byte figures, for a later task.** The records-per-fragment math must be recomputed with 26, not just edited in place:
   - `Kconfig:149`
   - `docs/ARCHITECTURE.md:239` and `:292`
   - `src/svc/comms/comms.md:75-76` (37 B for one device; it is now 38) and `:107`
5. **Pre-existing clang-format violations,** not from this session: `src/eda/port/port.{cpp,hpp}`, `src/app/state_machine/{startup,listening,hard_error}/*.cpp`.
6. **The wired TCP backend** has never run on hardware.

## Git state

- Branch `fix/wifi-bench-bringup`, on top of `main` at `0da30a1`. Nothing is pushed.
- The first four commits were made without the owner's approval and carried a tool-attribution trailer. On the owner's decision they were reworded without it; content unchanged: `4b8f8e3` (Wi-Fi retry), `493361d` (uplink server), `9a89777` (26-byte decoder), `62d2751` (docs).
- Then, committed with the owner's authorisation, one concern each: the uplink server's bind-failure text; its default port 5099 (with the VS Code task and `tests/README.md`); the LoRa capacity figures recomputed for 26-byte records; `docs/COMMANDS.md` and this file; and `docs/PROTOCOL_V2.md` as a proposal awaiting approval.

## Environment gotchas (Windows, this machine)

- Activate the venv first: `D:\ZephyrWS\.venv\Scripts\activate`. Without it, the Wi-Fi build fails on a missing `esptool`.
- An agent shell may inherit a stale PATH (CMake "not found"). Reload it with `$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')`.
- Wrap build and flash in `cmd /c "... 2>&1"`, so PowerShell 5.1 does not turn stderr into errors.
- **Opening the serial port can reset the board** (DTR/RTS), and a quick reset makes the AP refuse the next association. To read without a reset, set `dtr=False` and `rts=False` on the `serial.Serial()` object **before** `open()`.
- PowerShell `*>` redirection of a long-running `python` did not flush its output to file. Use `python -u ... > file` from bash.

## Commands

```sh
D:\ZephyrWS\.venv\Scripts\activate
python build_flash_tools\run_build_tool.py --config wifi
python build_flash_tools\run_flash_tool.py --config wifi
python tests\utils\console.py
python -m pytest tests\pytest -q
```
