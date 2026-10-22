# MCUboot and Firmware Updates (OTA)

> Document status: section (1) and part of (2) are **verified against the
> real repo** in a proof of concept done on the `add-bootlader-to-the-project`
> branch (full build + flash + boot on an nRF52840 DK, `lora` config).
> Sections (3) and (4) describe standard Zephyr/MCUboot mechanisms that are
> **not yet implemented or verified in this repo** — they are marked as such
> explicitly. Do not assume they work without testing them.

## 1. Enabling MCUboot in a project from scratch

This repo uses **sysbuild** (west's multi-image orchestrator), not a
single-image build. MCUboot is added as an additional sysbuild image, not
as a regular Zephyr dependency.

### 1.1 Step 1 — allow the module in `west.yml`

By default this workspace has a deliberately minimal `name-allowlist` in
`west.yml` (see `README.md`/`ARCHITECTURE.md` on the repo's minimal-dependency
philosophy). MCUboot was not in that list, so `west update` never cloned it.
It was added:

```yaml
      # MCUboot, the second-stage bootloader. Not built directly by
      # anything in this workspace: sysbuild pulls it in on its own when
      # a target sets SB_CONFIG_BOOTLOADER_MCUBOOT=y.
      - mcuboot
```

After editing `west.yml`:

```
west update
```

This clones `bootloader/mcuboot` inside the workspace (sibling of
`base_platform_zephyr_ble_concentrator` and `zephyr`).

### 1.2 Step 2 — build with sysbuild

```
west build --sysbuild -b nrf52840dk/nrf52840 -d build/<name> -- -DSB_CONFIG_BOOTLOADER_MCUBOOT=y
```

Key points, verified in the real build log:

- `SB_CONFIG_BOOTLOADER_MCUBOOT=y` is the only flag needed for sysbuild to
  add MCUboot as a second build image. Sysbuild runs CMake twice: once for
  `mcuboot` (using `bootloader/mcuboot/boot/zephyr` as the app) and once for
  this repo's app, then links them together.
- The result is **two separate ELF/hex outputs**: the bootloader (mcuboot)
  and the app, already signed by `imgtool` as part of the build
  (`image.py: sign the payload` in the log).
- The `nrf52840dk/nrf52840` board in the Zephyr tree **already ships** with
  the standard MCUboot `slot0`/`slot1`/`scratch` partitions in its devicetree
  by default — no changes to the project's `.overlay` were needed for this.
- Real flash usage observed in the test (`lora` config):

  | Image | FLASH used | % of its partition |
  |---|---|---|
  | mcuboot | 36,444 B | 74.15 % of 48 KB (bootloader partition) |
  | app     | 139,500 B | 29.13 % of 478,896 B (slot0) |

  The bootloader's 74.15 % is an important data point: **there is little
  headroom left** in the bootloader partition (48 KB) to add MCUboot
  features in the future (encryption, a different signature type, etc.)
  without resizing that partition.

### 1.3 Step 3 — Python dependencies

`imgtool` (MCUboot's signing tool) needs `cbor2`, which is not in the
project's venv by default:

```
pip install -r bootloader/mcuboot/scripts/requirements.txt
```

Without this the build fails at the signing stage with
`ModuleNotFoundError: No module named 'cbor2'`.

### 1.4 Step 4 — flashing

The runner west picked by default in this test was `nrfutil`
(not installed on this machine). To force the classic J-Link runner:

```
west flash -d build/<name> --runner jlink
```

(`run_build_tool.py` already passes `-DBOARD_FLASH_RUNNER=jlink` as a cmake
arg for the `lora`/`tcp` configs — if sysbuild gets integrated into the
official flow, that flag should keep traveling with the sysbuild build too.)

### 1.5 Verifying the two-stage boot

With the board connected, open the serial console **before** resetting (if
opened after the board already booted from the flash itself, the banner is
missed):

```
python tests/utils/console.py --port COM<N> --baud 115200
```

Operational note: this DK exposes **two COM ports with the same SEGGER VID**
(`0x1366`) at the same time. The auto-detect in `find_port()` in
`tests/utils/console.py` picks the lowest-numbered one, which in this test
turned out to be the wrong port (no output). The correct port was the other
SEGGER port, not a Nordic-VID port (`0x1915`) — those are other interfaces
on the chip, not the app's console. If nothing shows up on the console, try
the other SEGGER port before suspecting the VID.

Expected log, two clearly separate stages: MCUboot banner → image validation
(hash/signature) → jump → app banner → full service initialization. This
was confirmed end-to-end in this test.

### 1.6 Current integration status in this repo

**Not yet in the official flow** (`build_flash_tools/run_build_tool.py`).
That script today calls plain `west build` without `--sysbuild` and without
`SB_CONFIG_BOOTLOADER_MCUBOOT`. The above was an ad-hoc test on the
`add-bootlader-to-the-project` branch. Integrating it into the official flow
(adding sysbuild + the mcuboot flag to `BUILD_CONFIGS`) is a pending step,
not covered by this document.

---

## 2. Switching the digital signature (moving off the debug key)

**Real warning, taken from the build log:**

```
MCUBoot bootloader key file: D:/ZephyrWS/bootloader/mcuboot/root-rsa-2048.pem
WARNING: Using default MCUboot signing key file, this file is for debug use
only and is not secure!
```

That key (`root-rsa-2048.pem`) ships inside the `bootloader/mcuboot`
checkout itself and is public/known — anyone can sign an image this
bootloader would accept as valid if that key is used in production. **It
must be replaced before any field use.**

### 2.1 Real Kconfig (verified by reading the source)

Source: `zephyr/share/sysbuild/images/bootloader/Kconfig` (the sysbuild
Kconfig that exposes MCUboot configuration to the top-level build).

```kconfig
choice BOOT_SIGNATURE_TYPE
    prompt "Signature type"
    default BOOT_SIGNATURE_TYPE_RSA
    # options: NONE, RSA (2048/3072), ECDSA_P256, ED25519
endchoice

config BOOT_SIGNATURE_KEY_FILE
    string "Signing PEM key file" if !BOOT_SIGNATURE_TYPE_NONE
    default "$(ZEPHYR_MCUBOOT_MODULE_DIR)/root-ec-p256.pem" if BOOT_SIGNATURE_TYPE_ECDSA_P256
    default "$(ZEPHYR_MCUBOOT_MODULE_DIR)/root-ed25519.pem" if BOOT_SIGNATURE_TYPE_ED25519
    default "$(ZEPHYR_MCUBOOT_MODULE_DIR)/root-rsa-2048.pem" if BOOT_SIGNATURE_TYPE_RSA
```

At the sysbuild level (command line/`sysbuild.conf`) these symbols are set
with the `SB_CONFIG_` prefix, the same pattern already proven to work for
`SB_CONFIG_BOOTLOADER_MCUBOOT` in this session:

```
SB_CONFIG_BOOT_SIGNATURE_TYPE_ECDSA_P256=y
SB_CONFIG_BOOT_SIGNATURE_KEY_FILE="path/to/my_private_key.pem"
```

> Honesty note: the `SB_CONFIG_*` pattern for `BOOTLOADER_MCUBOOT` is proven
> in this session (it worked in the real build). The same pattern for
> `BOOT_SIGNATURE_TYPE_*`/`BOOT_SIGNATURE_KEY_FILE` is **verified in the
> Kconfig source but not yet tested with a real build** — before relying on
> this in production, run a test build with your own key and confirm in the
> log that it picks up the right file (the log already prints `MCUBoot
> bootloader key file: ...`, so verification is immediate).

### 2.2 Generating your own key

MCUboot ships its own key generator via `imgtool` (the same tool that signs
images):

```
python -m imgtool keygen -k my_private_key.pem -t ecdsa-p256
```

Types supported by `imgtool`: `rsa-2048`, `rsa-3072`, `ecdsa-p256`,
`ed25519`. ECDSA P-256 is a reasonable modern default (smaller signature
than RSA, good hardware-acceleration support on Cortex-M with CryptoCell,
which the nRF52840 does not have but is worth keeping in mind if the
project ever moves to a SoC with crypto acceleration).

### 2.3 Private key management

This is the "secure release distribution to clients" part of your stated
goal: the signing private key **must never live in the repository or on
development machines** in plaintext permanently. Points to resolve as
separate work (not covered by this document, left as a security TODO):

- Where the production private key lives (HSM, cloud KMS, or at minimum an
  encrypted keyfile with restricted access — never in git).
- Who/what process is allowed to sign an official release (ideally a
  separate CI/CD step, not a developer's laptop).
- The corresponding *public* key does need to be compiled into every
  field device's bootloader (that's what allows verification without the
  ability to sign) — the mechanism above already does that automatically.

---

## 3. How a BLE / TCP / LoRa firmware update would work with MCUboot

**This is the most important part to be honest about: today this project
has no OTA transport implemented at all.** During the test build, sysbuild
explicitly showed that MCUboot's image manager is disabled
(`CONFIG_MCUBOOT_IMG_MANAGER=n` / `IMG_MANAGER=n`). What follows is the
standard mechanism the Zephyr/MCUboot ecosystem offers — **to evaluate as a
design, not as instructions for something that already works here.**

### 3.1 The generic MCUboot process (transport-independent)

MCUboot itself **knows nothing about transport**. Its contract is simple:
someone (the running app, a manager) writes a complete signed image into
the secondary slot (`slot1`) of flash, and on the next boot MCUboot:

1. Detects that `slot1` has a pending image to evaluate.
2. Validates that image's header + hash + signature (using the public key
   embedded in the bootloader itself — section 2).
3. Depending on the configured `MCUBOOT_MODE` (`SWAP_USING_OFFSET` is the
   default in this Zephyr tree, confirmed by reading the sysbuild Kconfig —
   it does not require a separate `scratch` partition, unlike the classic
   `SWAP_USING_SCRATCH` mode), it either swaps the contents of
   `slot0`/`slot1` or boots directly from `slot1` depending on the mode.
4. The new app runs. If it has "confirm boot" (self-test) logic and does
   not confirm, MCUboot reverts to the previous firmware on the next reset —
   this is what provides fault tolerance for a bad update.

What varies by transport is **only how the signed image gets to `slot1`** —
that is the app's responsibility, not MCUboot's.

### 3.2 Design options by transport

**BLE — the most mature option in the Zephyr ecosystem.**
Zephyr ships MCUmgr with an SMP transport over BLE
(`CONFIG_MCUMGR_TRANSPORT_BT`) plus the `img_mgmt` command group
(`CONFIG_MCUMGR_GRP_IMG`), which is exactly the mechanism for: listing
images, uploading a new image in chunks over GATT, marking it pending, and
requesting a reset. Ready-made client apps already exist (nRF Connect
Device Manager, the mcumgr CLI) that speak this protocol without needing
any custom phone-side code. This would fit naturally with this project's
existing "BLE concentrator" role — it would mean adding the MCUmgr+img_mgmt
subsystem to the app, not a custom protocol.

**TCP — two reasonable sub-options.**
- MCUmgr also has a transport over UDP (`CONFIG_MCUMGR_TRANSPORT_UDP`); for
  plain TCP there is no official MCUmgr transport, so the options are:
  (a) a simple HTTP pull (the app requests the signed binary from a server
  and writes it to `slot1` itself, with no MCUmgr protocol involved), or
  (b) porting/adapting an MCUmgr transport over the existing TCP socket.
  Since this repo already has a `link` HAL with TCP (Wiznet W5500) for the
  `tcp` mode, option (a) — a simple pull over that same link — is likely
  the cheapest to implement without fighting MCUmgr.

**LoRa — the hardest, needs separate research.**
LoRa has very low bandwidth and small payloads (tens of bytes per typical
packet). Updating a ~140 KB image (the app's real size in this test) over
classic point-to-point LoRa would be extremely slow. The industry standard
for this is **LoRaWAN FUOTA** (Firmware Update Over The Air, a LoRa
Alliance specification, multicast + fragmentation), which is a separate
research topic and not something that can be solved by simply reusing
MCUmgr. If LoRa is a real production transport for updates (not just
telemetry), this needs its own research spike before committing to a
design.

### 3.3 What's missing for any of these to work

Regardless of the chosen transport:
- Enable `CONFIG_MCUBOOT_IMG_MANAGER=y` (or the equivalent manager) in the
  app — it is currently `n`.
- Define the "confirm boot" policy: does the app confirm on its own once it
  reaches a healthy state, or does it wait for remote confirmation before
  marking the update as good? This is a design decision, not just a Kconfig
  setting.
- Decide where the catalog of signed versions/releases offered to each
  device lives (this connects to the "secure release distribution to
  clients" topic you mentioned as a separate goal).

---

## 4. Adding external flash for the swap (image that doesn't fit in internal flash)

**This is the least verified of the four sections — it was not researched
in this repo's or Zephyr's tree during this session.** What follows is the
general, known MCUboot/Zephyr mechanism for this problem, meant as a
starting point for investigation, not a ready-to-use recipe.

### 4.1 The concrete problem

The nRF52840 has 1 MB of total internal flash, split between `slot0`
(active app) + `slot1` (secondary slot, same size as `slot0`) + the
mcuboot partition + `scratch` (if the swap mode uses it). If the app
grows (for example by adding heavy TLS/crypto, or more protocol stacks),
there can come a point where **`slot0` and `slot1` no longer both fit in
internal flash** at the same time — which is exactly what's needed to do a
safe swap with rollback.

### 4.2 The standard mechanism (to confirm against the repo before using)

Zephyr supports declaring MCUboot's secondary slot partition
(`slot1_partition`) on an external flash node (typically SPI or QSPI NOR
flash, e.g. `jedec,spi-nor` family — Winbond W25Qxx, Macronix MX25xx, etc.)
instead of on the SoC's internal flash, via devicetree: the external flash
node is declared with its own `partitions` including a partition labeled as
the secondary slot, and MCUboot uses Zephyr's flash-map subsystem (which
already abstracts "which flash controller serves each partition") to write
there during the swap.

Points that **need to be verified against real hardware and code** before
committing to this design, none confirmed in this session:

- Whether the current board (nRF52840 DK) or the real production board has
  external SPI/QSPI flash available and wired — the DK does not ship with
  one for this purpose by default; the chip would need to be added
  physically along with the corresponding devicetree node (this would be
  hardware work, not just firmware).
- Whether the chosen swap mode (`SWAP_USING_OFFSET`, the default observed
  in this repo) supports a secondary slot on external flash with no
  changes, or whether some swap mode has restrictions here — the mcuboot
  swap implementation code was not read to confirm this.
- Time cost: writing/reading external SPI flash is slower than internal
  flash, and the swap is already the slowest step in the update process —
  the impact on total update time needs to be measured, not assumed.
- The external flash driver needs to be available **inside the MCUboot
  image too**, not just in the app — mcuboot is its own image with its own
  devicetree/config (seen in the real build: it runs its own CMake,
  `D:/ZephyrWS/bootloader/mcuboot/boot/zephyr`), so the external flash node
  and driver need to be enabled there as well.

### 4.3 Concrete next step

Before writing a single line of devicetree for this: (a) confirm whether
there's an actual need today (how much is the app growing? — it currently
uses 29.13% of slot0, so there's still headroom), and (b) if the need is
confirmed, look in the Zephyr tree (`zephyr/boards/`, `zephyr/samples/`)
for a real board that already has this pattern working as a reference,
instead of building it from scratch blind.

---

## 5. TCP OTA design — scope and Phase 0 decisions (concentrator self-update)

This section records design decisions taken before writing any OTA code,
scoped explicitly to **stage 1: the concentrator updating itself** over its
existing TCP uplink. Updating end-point sensors (BG22) is a separate,
deferred stage — see section 6.

### 5.1 Verified facts this design rests on

- `CONFIG_APP_LINK_TCP` already selects `NETWORKING`, `NET_IPV4`, `NET_TCP`,
  `NET_SOCKETS`, `NET_MGMT`, `NET_MGMT_EVENT` (`Kconfig`, "Uplink transport"
  choice). No networking Kconfig gap for stage 1.
- `src/hal/link/socket/socket_link.cpp` (shared by the TCP and Wi-Fi
  backends) is uplink-only: it has `zsock_socket`/`zsock_connect`/`zsock_send`
  but no read path. `src/hal/link/link.md`, "Two things the socket backends
  do not do yet", documents this as a deliberate, accepted gap: "No
  downlink. `register_downlink_callback()` stores the callback and nothing
  delivers to it... what a downlink means over a stream with no framing is
  undecided."
- The LoRa backend (`src/hal/link/lora/link_lora.cpp`), by contrast, has a
  fully wired downlink already: `lorawan_register_downlink_callback` feeds a
  real callback that populates `port`, `rssi`, `snr` and data into the
  `Downlink` struct (`link.hpp`). Nothing in `src/svc/` or `src/main.cpp`
  currently calls `register_downlink_callback()`, so this path exists but is
  unused today. Not relevant to TCP OTA directly, but it means the `Downlink`
  abstraction (distinguishing message kinds by `port`) already exists as a
  pattern in this codebase and TCP OTA does not need to invent a new one from
  nothing conceptually — it needs its own transport-level implementation,
  since sockets have no equivalent of MCUmgr/LoRaWAN framing.
- `zephyr/subsys/dfu/Kconfig`: `IMG_MANAGER` (depends on `STREAM_FLASH`) →
  `MCUBOOT_IMG_MANAGER` (depends on `FLASH_MAP`) is the real Kconfig chain,
  currently disabled.
- `zephyr/include/zephyr/dfu/flash_img.h` and `.../dfu/mcuboot.h` provide the
  real, existing APIs: `flash_img_init`/`flash_img_buffered_write` for
  streaming a received image into `slot1`, and
  `boot_request_upgrade()`/`boot_write_img_confirmed()` for marking/
  confirming the swap. No custom flash-writing code is needed.
- `CONFIG_HEAP_MEM_POOL_SIZE=0` (this repo's static-memory rule) does not
  conflict with any of the above: `MCUMGR_GRP_IMG_USE_HEAP_FOR_FLASH_IMG_CONTEXT`
  only applies `if HEAP_MEM_POOL_SIZE > 0`, so the flash image write context
  uses a static variable here, not heap.

### 5.2 Decisions

**Downlink transport: a dedicated TCP connection for OTA, separate from the
existing telemetry uplink socket.** Not reusing/adding framing to the
existing `SocketLink` stream, to avoid touching code that is already proven
in production for a feature that doesn't exist yet, and because the existing
design treats `hal::link` as intentionally send-only.

**Confirm-boot policy: local self-test, not remote confirmation.** The app
calls `boot_write_img_confirmed()` itself once it verifies its own health
(services started, uplink connected, no early panics) rather than waiting
for a server round-trip. A remote-confirmation design would revert a
perfectly good firmware whenever the server or network is briefly
unreachable right after reboot — the wrong failure mode for an unattended
gym device. The exact self-test criteria are a Phase 3 detail, not decided
here.

**Initiation: device-initiated pull (polling), not server push.** The
device already knows how to open outbound connections; it does not listen
on any port today, and starting to do so would need to work through
whatever NAT/firewall exists on a given gym's network, which 5kIoT does not
control. Poll frequency and server infrastructure are open business
questions (not yet decided — see section 5.3).

**Separation of concerns in the receive path (added after considering stage
2 — see section 6): the "receive bytes reliably over TCP" logic should not
be hard-wired to "write straight into this device's own `slot1`".** Keeping
those two responsibilities separate (a generic reliable-receive primitive,
and a pluggable destination for the bytes) costs little now and avoids a
rewrite when stage 2 needs the same receive primitive to feed a different
destination (see 6.2).

### 5.3 Open questions — business decisions, not yet closed

1. Does OTA download run concurrently with normal telemetry uplink, or in
   an exclusive window (uplink paused during the download)? Affects RAM
   budget and needs the two sockets' interaction tested either way.
2. Polling frequency — trades off data usage on the gym's network against
   how quickly a fix can reach devices in the field.
3. Server-side infrastructure: does the manifest/binary get served from the
   same backend that receives telemetry today, or a separate service? Out of
   this document's scope either way, but it's a dependency for stage 1.

---

## 6. Deferred — stage 2: relaying end-point (BG22) firmware over BLE

**Not in scope for the current work. Recorded here so stage 1 isn't designed
in a way that has to be undone later.**

### 6.1 The idea

Beyond updating the concentrator itself, the concentrator could also receive
a BG22 sensor's firmware image over the same TCP path, hold it temporarily,
and push it onward to the physical sensor(s) over BLE — a two-hop relay:
remote server → TCP → concentrator → BLE → BG22.

### 6.2 Why this isn't free to bolt on later, and what stage 1 should not
assume

- A BG22 image received for relay is **not** something that goes into the
  concentrator's own `slot0`/`slot1` — those are exclusive to the
  concentrator's own MCUboot swap. It needs its own staging area. This is
  the separation-of-concerns point in section 5.2: if stage 1 wires the TCP
  receive path directly to `flash_img_buffered_write()` into the
  concentrator's own slot with no seam in between, stage 2 has to rip that
  apart.
- This is a concrete, not hypothetical, driver for the external-flash
  question already raised in section 4: the concentrator's `slot0` is at
  29.13% today (this session's real build number) with just its own app —
  there is no verified evidence it has room to also stage a second device's
  complete firmware image internally. External SPI/QSPI flash for staging
  is now a plausible real requirement for stage 2, not just future-proofing
  for the concentrator's own growth.
- The BG22 does not use MCUboot at all — Silicon Labs' Gecko Bootloader is a
  different bootloader with its own DFU/OTA-over-BLE mechanism and its own
  signing scheme. None of this has been verified against the BG22 firmware
  repo in this session. Treat "update the BG22 over BLE" as a separate
  research task against that repo, not an extension of anything in this
  document.
- None of this blocks stage 1. It only means: when building the stage 1 TCP
  receive path, keep the "receive image bytes" code separate from the
  "write to MCUboot slot1" code, even though today they're used back to
  back.

