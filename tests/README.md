# tests

Everything that talks to a running concentrator, and everything that checks the
firmware from outside it:

```
tests/
  utils/     reusable clients and decoders - importable, and runnable by hand
  pytest/    pytest.ini, conftest.py, test_*.py
```

`utils/` is not test code. It is the client side of the device's protocols,
which a person uses at the bench and a test imports. Keeping it out of the test
files is what lets both use it without one depending on the other.

## Receiving uplinks

`utils/uplink_server.py` is a **debugging tool** for the TCP and Wi-Fi variants.
It is not where their uplinks normally go: on the bench, the concentrator sends
to the data platform's gateway on **port 5000**. Use this only on request, to
look at raw frames, for the duration of a test.

It listens on **5099** by default. Never run it on 5000, which is the
platform's port.

```sh
python tests/utils/uplink_server.py                     # decoded values, port 5099
python tests/utils/uplink_server.py --format raw        # hex, nothing interpreted
python tests/utils/uplink_server.py --format both       # hex and values
python tests/utils/uplink_server.py --csv run.csv       # also append every record
python tests/utils/uplink_server.py --once              # exit after one connection
```

Sending a concentrator here means rebuilding it with
`CONFIG_APP_LINK_WIFI_SERVER_PORT=5099` in the gitignored `prj_local.conf`,
which **takes it off the platform**. Agree that with the bench owner first, and
afterwards put the port back to 5000 and reflash:

```ini
CONFIG_APP_LINK_WIFI_SERVER_ADDR="192.168.x.y"
CONFIG_APP_LINK_WIFI_SERVER_PORT=5099
```

That is for debugging only; the bench value is 5000.

`--format raw` exists because the two questions are different. Values answer
"what did the sensor read"; raw answers "did the right bytes arrive", which is
the one worth asking when a field looks wrong and it is not yet clear whether
the firmware, this decoder or the endpoint is lying.

### The decoder is separate from the receiver

`utils/uplink_protocol.py` has no sockets and no printing: bytes in, values out.
That is what lets the tests exercise it with no hardware, and it is why a
capture pasted from a gateway can be decoded without running anything.

It mirrors `src/svc/comms/comms_protocol.hpp`, and when one changes the other
must. Both sides carry a size check for exactly that reason — `static_assert` in
the C++, `HEADER_SIZE`/`RECORD_SIZE` and a test here.

### Known limitation: the stream has no framing

`SocketLink::send()` writes the fragment and nothing else — no magic number, no
length prefix, no version byte. What makes reading it possible at all is that
the header declares `record_count`, so the length is computable once 12 bytes
have arrived.

The consequence: a reader that starts mid-fragment, or a stream that loses a
byte, desynchronises permanently. There is nothing to resynchronise on. The
receiver detects it (an implausible `record_count`) and drops the connection so
the device reconnects onto a fresh, aligned stream.

That is fine at a bench. It is **not** fine for a production backend, and the
fix belongs in the wire format rather than in every reader: a magic number and a
length prefix ahead of the header. Not done yet, deliberately — the format is
still moving, and the LoRa variant has no framing problem to solve because
LoRaWAN delivers whole packets.

## Running the tests

```sh
python -m pytest tests/pytest -v
```

No hardware. The cases cover the struct sizes, a real fragment captured from the
gateway on the first end-to-end run, the signed fields that a wrong format
string would silently mangle, stream reassembly across split packets, and the
desync cases.

The reason they exist: the agreement between the firmware and this decoder has
broken three times: when the record grew from 13 to 25 bytes, when a flags byte
was added to the header, and when `status_flags` took the record to 26. The
`static_assert` caught the firmware side each time. The third time the decoder
went unnoticed until a bench stream desynchronised, because the tests only
compared it with itself, so the sizes are now read out of `comms_protocol.hpp`.

`conftest.py` adds `--host` and `--port` for tests that need a live device.
Nothing uses them yet; they are there so a hardware test has somewhere to read
its bench parameters from.
