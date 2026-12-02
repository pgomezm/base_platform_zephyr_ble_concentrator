# Commands

Every Python tool in this repository, what it is for, and how to run it.

## The pieces, and what each one is called

The names below are used consistently in this document, in the code and in the logs. A bench has
three parts, and "it does not work" usually means one of them is missing rather than broken.

| name | what it is | where it lives |
| --- | --- | --- |
| **endpoint** | the sensor. Advertises its reading over BLE and nothing else — it never connects, never listens, does not know the concentrator exists | its own firmware, `base_platform_baremetal_ble`. Not this repository |
| **concentrator** | what this repository builds. Scans for endpoints, keeps the last reading of each one, and forwards them upstream on a timer | the board |
| **board** | the hardware the concentrator runs on: nRF52840 DK for the `lora` and `tcp` configs, ESP32-S3 DevKitC for `wifi` | on the desk |
| **uplink** | one message from the concentrator upstream, carrying the readings collected since the last one. Fragmented when it does not fit | on the wire |
| **link** | the code that puts an uplink on the wire. One is compiled in per build | `hal/link/` |
| **config** | which of the three builds: `lora`, `tcp` or `wifi`. Picks the link, the board and the Kconfig overlay together, and every tool takes it as `--config`. Not to be confused with Zephyr's `CONFIG_*` symbols | `BUILD_CONFIGS` in `run_build_tool.py` |
| **platform** | the data platform's TCP gateway (`gateway-tcp`), the real receiver of the concentrator's IP uplinks. On the bench it runs in the platform's bench/dev Docker stack on the PC, at **port 5000** | the platform repository. Not this one |
| **uplink server** | a **debugging tool**: listens, decodes and prints raw frames. Not the bench target. Run only on request, on a port other than 5000 | `tests/utils/uplink_server.py` |
| **console** | the concentrator's own serial log. Says what the firmware thinks is happening | `tests/utils/console.py` |

The chain, end to end:

```
endpoint  --BLE advert-->  concentrator  --uplink-->  upstream
 (sensor)                    (board)                   |
                                                       +-- wifi / tcp : platform gateway-tcp, PC port 5000
                                                       +-- lora       : LoRaWAN gateway -> network
                                                                        server -> MQTT broker
```

The `lora` config has no IP receiver: its upstream is a LoRaWAN gateway, and the readings come out
at an MQTT topic on the other side of the network server. `uplink_server.py` only understands the
two IP links, and it is a debugging stand-in for the platform, not a part of the chain.

---

## Before anything

All of the tools are run **from the repository root** with the workspace virtualenv active.

```
D:\ZephyrWS\.venv\Scripts\activate
cd D:\ZephyrWS\base_platform_zephyr_ble_concentrator
```

Your prompt shows `(.venv)` when it is on. Without it the Wi-Fi build fails on a missing `esptool`,
because that lives in the virtualenv and not in the system Python. The build tool now says so
instead of letting CMake fail twenty seconds later.

---

## Build

```sh
python build_flash_tools\run_build_tool.py --config lora
```

| flag | values | default |
| --- | --- | --- |
| `--config` | `lora`, `tcp`, `wifi` | `lora` |
| `--action` | `build`, `clean`, `clean_build` | `build` |
| `--desc` | free text added to the artefact name | none |
| `--log` | `debug`, `info`, `warning`, `error`, `critical` | `info` |

```sh
python build_flash_tools\run_build_tool.py --config wifi --action clean_build
python build_flash_tools\run_build_tool.py --config lora --desc bench
```

The result is copied into `output/` under a name carrying the version, the commit and — when the
tree has uncommitted changes — a `-dirty` marker. A `-dirty` artefact cannot be rebuilt from any
commit, so do not ship one.

## Flash

```sh
python build_flash_tools\run_flash_tool.py --config lora
```

| flag | what |
| --- | --- |
| `--config` | `lora`, `tcp`, `wifi` |
| `--file` | flash this artefact instead of the one in the build directory |
| `--log` | log level |

`--file` is what `output/` exists for: putting back exactly what was on a board last week without
rebuilding it and hoping.

```sh
python build_flash_tools\run_flash_tool.py --config lora --file output\concentrator-lora_0.1.0-dev.a1b2c3d4.hex
```

The board still needs its build directory present — the runner reads the chip and the addresses
from it. Only the image comes from elsewhere.

## Format

```sh
python build_flash_tools\run_format_tool.py            # reformat in place
python build_flash_tools\run_format_tool.py --check    # report only, change nothing
```

`--check` is the one to run before committing. It exits non-zero if anything is unformatted, so it
also works as a gate in a script.

---

## Console

One command for both boards. It finds the port by USB vendor id, so there is no COM number to look
up in Device Manager.

```sh
python tests\utils\console.py
```

| flag | what |
| --- | --- |
| `--port` | say which one, e.g. `COM17` |
| `--baud` | default 115200 |
| `--list` | show what is connected and exit |

With **both boards plugged in at once** it refuses to guess: it lists them and asks for `--port`.

`Ctrl-]` closes it.

## Uplink server

A **debugging tool**, used only on request. The bench concentrator's real receiver is the platform
on port 5000 (see the table at the top). `uplink_server.py` is for looking at raw frames when the
platform's own raw log is not enough.

Rules, because getting them wrong takes a concentrator off the platform:

- **Never run it on port 5000.** That port belongs to the platform's gateway. Do not stop, restart
  or reconfigure a Docker container or WSL service to free it.
- Run it on another port, and only with the agreement of whoever owns the bench, for the duration of
  the test.
- Pointing a concentrator at it means rebuilding with a different
  `CONFIG_APP_LINK_WIFI_SERVER_PORT`, which **disconnects that concentrator from the platform**.
  Agree that first, and set the port back to 5000 and reflash when the test ends.

```sh
python tests\utils\uplink_server.py --port 5099 --format both
```

| flag | values | default |
| --- | --- | --- |
| `--host` | address to bind | `0.0.0.0` |
| `--port` | port to listen on. Never 5000, the platform's port | `5099` |
| `--format` | `values`, `raw`, `both` | `values` |
| `--csv PATH` | also append every record to a CSV | none |
| `--once` | serve one connection and exit | off |

```sh
python tests\utils\uplink_server.py --port 5099 --format both
python tests\utils\uplink_server.py --port 5099 --csv bench.csv
```

`--format raw` prints the bytes as they arrived, which is what to use when the decoding itself is
in question. `values` is the decoded reading per device. `--format both` prints the two side by
side: if the raw bytes arrive but the values are zero, the problem is the parsing, not the air.

It keeps one connection at a time. When the board resets, its new connection replaces the old one
straight away (`-- superseded by a new connection`): a reset sends nothing, so the old one was
already dead. A board that goes away and does not come back is noticed by keepalive, in about 20 s.

It refuses to start on a port that is already in use (`cannot bind ... WinError 10048`). On Windows,
two listeners on one port used to be possible and split the connections silently. That error is a
finding to report, not something to route around.

## Unit tests

```sh
pytest tests\pytest
```

`pytest.ini` turns live logging on, so output appears as the tests run rather than at the end.

`conftest.py` adds `--host` and `--port` for tests that need a live device. Nothing uses them yet;
they are there so a hardware test has somewhere to read its bench parameters from.

```sh
pytest tests\pytest --host 192.168.1.50 --port 5000
```

---

## The usual sequences

**LoRa, from scratch, watching it join:**

```sh
python build_flash_tools\run_build_tool.py --config lora --action clean_build
python build_flash_tools\run_flash_tool.py --config lora
python tests\utils\console.py
```

Start `mosquitto_sub -v -t 'lora/#'` on the gateway before the board rejoins, or the join scrolls
past unobserved.

**Wi-Fi, end to end** — all three parts of the chain, in this order:

1. At least one **endpoint** powered and advertising. Nothing arrives without one, and the
   concentrator will look healthy the whole time: it joins the network and dispatches an empty
   uplink every period.
2. The **platform** up, with its gateway listening on port 5000 of the bench PC. It runs from the
   platform's own Docker stack. Nothing in this repository starts, stops or checks it.
   `prj_local.conf` targets it:

   ```ini
   CONFIG_APP_LINK_WIFI_SERVER_ADDR="192.168.1.139"
   CONFIG_APP_LINK_WIFI_SERVER_PORT=5000
   ```

3. The **concentrator** built, flashed and then **reset**:

   ```sh
   python build_flash_tools\run_build_tool.py --config wifi
   python build_flash_tools\run_flash_tool.py --config wifi
   ```

The order matters less than it did, because a missed connection no longer strands the board. If
the association is refused or nothing is listening on 5000 when the concentrator comes up, the join
fails and the state machine sits in `SOFT_ERROR`. It retries after 30 s and doubles the wait each
time, up to 15 min. A wait that has grown long is cut short by pressing reset.

An access point commonly refuses the association for a minute or so after a quick reset, because
it is still holding the previous one. `association refused, status -1` followed by a scan that
finds the network at a good signal is that, not a wrong password: the retry gets through.

The console in a third window, to watch the association and the dispatches. Whether the frames
arrive is checked on the platform side (its dashboard, packet report or raw log):

```sh
python tests\utils\console.py
```

**Before committing:**

```sh
python build_flash_tools\run_format_tool.py --check
pytest tests\pytest
python build_flash_tools\run_build_tool.py --config lora
python build_flash_tools\run_build_tool.py --config wifi
```

Both configs, because they compile different files: `link_lora.cpp` on one, `socket_link.cpp` plus
`link_wifi.cpp` on the other. A change that breaks only one is easy to miss.

---

## Debugging

A debug build is a different Kconfig, so it gets its own directory and leaves the release build
alone:

```sh
python build_flash_tools\run_build_tool.py --config lora --debug
python build_flash_tools\run_flash_tool.py --config lora --debug
```

`--debug` applies `prj_debug.conf` and builds into `build\lora-debug`. It is deliberately **not**
filed into `output/`: a debug binary is for a bench, and one sitting next to the release artefacts
is one that gets flashed by mistake six weeks later.

What the overlay turns on:

| | why |
| --- | --- |
| `CONFIG_DEBUG_OPTIMIZATIONS` | `-Og` instead of `-Os`, so stepping does not jump backwards and locals are not `<optimized out>` |
| `CONFIG_DEBUG` | also defines `APP_DEBUG_BUILD`, which is what makes `ASSERT_CRITICAL` real |
| `CONFIG_DEBUG_THREAD_INFO` | the debugger lists threads by name |
| `CONFIG_ASSERT` | Zephyr's own assertions, off by default |
| `CONFIG_THREAD_ANALYZER` | prints real stack usage per thread every 30 s, by name |
| `CONFIG_APP_LOG_LEVEL_DBG` | `LOG_DEBUG()` starts coming out |

Every symbol in the overlay has to exist on **both** boards: Zephyr aborts on a Kconfig warning, so
one that is only defined for Arm takes the Wi-Fi build down with it. The tail of `prj_debug.conf`
lists what was left out and why.

The thread analyser is worth running once on its own account: every active object uses
`Thread::STACK_SIZE = 2048`, and that number was chosen by copying, never measured.

### Setting it up on a new machine

`launch.json` and `tasks.json` name no path of their own. Everything they need comes from
`.vscode/settings.json`, which is **not** committed. Copy the template and edit it:

```sh
copy .vscode\settings.json.example .vscode\settings.json
```

Eight paths: the workspace virtualenv's `python` and `pytest`, the Zephyr SDK's Arm GDB and its
`bin` directory, the SEGGER J-Link GDB server, the Zephyr SDK's Xtensa GDB, and Espressif's OpenOCD
with its scripts directory. Forward slashes, on Windows too — a backslash in JSON is an escape.

If one is wrong VS Code says which setting it could not resolve, which is a better failure than the
`ENOENT` you get from a hardcoded path that moved.

### From VS Code

`.vscode/launch.json` has the configurations. Needs the **Cortex-Debug** extension and the SEGGER
J-Link software, which the DK's onboard debugger speaks.

Pick *LoRa (nRF52840): flash and debug* and press F5 — it builds, flashes and stops at `main`.
*attach to a running board* connects to one already running, without resetting it.

`.vscode/tasks.json` has everything else as tasks: build, flash, console, uplink server, format and
pytest, all from the command palette, all calling the same Python tools a terminal would.

**The ESP32-S3 is Xtensa, not ARM**, so Cortex-Debug cannot drive it, and as of today debugging it
does not work at all here. See below.

### From a terminal

```sh
west debug -d build\lora-debug        # start, halted at main
west attach -d build\lora-debug       # connect to a board already running
```

### The ESP32-S3: connects, but breakpoints do not hold

Most of the way there. What works, and where it stops.

**Working.** OpenOCD talks to the chip over the built-in USB-JTAG, GDB connects, symbols resolve —
it reports the source file and line it is halted at — and the target resets and runs.

**Not working.** Breakpoints never hit.

#### Getting to where it is now

1. `openocd-esp32` from Espressif's GitHub releases, unpacked at `<workspace>/tools/openocd-esp32`.
   Not `west espressif install`, which fails with `could not find build configuration` because it
   expects west's default `build/` layout.
2. `run_build_tool.py` passes `ESPRESSIF_TOOLCHAIN_PATH`, `OPENOCD` and `OPENOCD_DEFAULT_PATH` into
   the Wi-Fi build. `ESPRESSIF_TOOLCHAIN_PATH` is a CMake variable, not an environment one, and the
   Zephyr SDK toolchain never sets it.
3. **The USB driver.** Windows installs its own WinUSB through WCID, and libusb cannot open it:
   `LIBUSB_ERROR_NOT_FOUND`. Zadig, Options → List All Devices,
   `USB JTAG/serial debug unit (Interface 2)` — interface **2**, not 0, which is the CDC serial port
   you flash through — then Downgrade WCID Driver.

Verify with OpenOCD alone before involving VS Code:

```sh
tools\openocd-esp32\bin\openocd.exe -s tools\openocd-esp32\share\openocd\scripts -f <zephyr>\boards\espressif\esp32s3_devkitc\support\openocd.cfg
```

`Listening on port 3333 for gdb connections` means the hard part is done.

#### The breakpoint problem

OpenOCD cannot read a partition table, because a Zephyr image starts at 0x0 and is not laid out
like an ESP-IDF one:

```
Warn : Failed to get flash maps, result code 0x4!
Warn : Unknown magic number in partition table!
```

Without it, OpenOCD hands GDB a memory map that describes the code region as R/W. GDB concludes it
is RAM and asks for a software breakpoint, which means writing a break instruction into flash:

```
Warn : address 0x42007a90 not writable
Error: Failed to write breakpoint instruction (-4)!
```

`monitor gdb_breakpoint_override hard` in `postRemoteConnectCommands` makes OpenOCD use hardware
breakpoints regardless. That removes the error — and the breakpoints still do not hit. That is
where this stands, and the reason is not yet known.

Also tried and abandoned: a temporary breakpoint at `main` in `postRemoteConnectCommands`, which
does not survive the ROM and second-stage bootloaders and took the session down with it.

The ESP32-S3 has **two** hardware breakpoints. Whatever comes next has to fit in two.

#### Whether to keep going

Nothing that is ESP32-only is worth much stepping. `eda/`, the four services, the fragmentation and
the state machine are the same code on both boards and already debuggable on the nRF52840. The one
file that exists only here is `hal/link/wifi/link_wifi.cpp`, and its interesting parts are network
callbacks where halting changes the timing and the log tells you more.

When a bug turns up that only happens on the S3, this is where to start — and the first question to
answer is whether the firmware is running at all: open the console next to the debug session. Log
output means the CPU is running and only GDB's view is wrong; silence means it never started.

### After a crash

Zephyr's default fatal handler halts rather than reboots, so the register dump stays on the
console. To turn a program counter into a source line:

```sh
arm-zephyr-eabi-addr2line -e build\lora-debug\zephyr\zephyr.elf 0x0002a1f4
```

---

## When something goes wrong

**`esptool>=5.0.2 not found in PATH`** — the virtualenv is not active. Activate it. Do not install
esptool system-wide; that leaves two environments, one of which works by accident.

**`No build at ...\build\wifi`** — flashing before building. Build first.

**The console finds nothing** — `--list` shows what is connected. The nRF52840 DK enumerates three
ports and the console is on the lowest-numbered one, which the tool already knows.

**Both boards plugged in and the console refuses to pick** — that is deliberate. Pass `--port`.

**`fatal: Unable to create '.git/index.lock'`** — a stale lock, not a running git. Delete
`.git\index.lock` and retry.

**Stepping jumps backwards, locals show `<optimized out>`** — a release build. Rebuild with
`--debug`.

**`connect to <address>:5000 failed (116)`** — 116 is `ETIMEDOUT`. Nothing answered on that port.
On the bench that means the platform's gateway is not up or not reachable from the LAN, or the
address compiled into the build is not the PC's current one (`ipconfig`). Report it to whoever runs
the platform. **Do not move the concentrator to another port and do not touch the platform's
containers** to make it connect: either one takes the device off the platform. Give the PC a fixed
address on the router; a DHCP lease that moves breaks this every few weeks.

**Both LEDs blinking together** — `HARD_ERROR`. The device gave up and is waiting to be looked at,
by design: it does not reboot itself, because rebooting erases what caused the fault. The console
says which fault. Reset once the cause is fixed.

**The platform shows the concentrator but no readings, while the console says it is dispatching** —
the concentrator is up and the link works; there is just no endpoint in range, or its advertisement is
not being recognised. Check the company id and the manufacturer data on both sides.
