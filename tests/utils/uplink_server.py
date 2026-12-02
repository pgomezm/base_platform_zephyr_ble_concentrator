#!/usr/bin/env python3
"""Bench receiver for the concentrator's TCP and Wi-Fi configs.

Listens for the concentrator to connect, decodes each uplink and prints it. The
decoding lives in ``uplink_protocol.py`` next to this file, so the same code is
exercised by ``tests/pytest`` with no hardware attached.

    python tests/utils/uplink_server.py                     # decoded values
    python tests/utils/uplink_server.py --format raw        # hex, nothing interpreted
    python tests/utils/uplink_server.py --format both       # hex and values
    python tests/utils/uplink_server.py --csv run.csv       # also a CSV

A debugging tool, run only on request. It listens on 5099 by default, never on
5000: on the bench, 5000 is the data platform's gateway, which is where the
concentrator's uplinks really go. See docs/COMMANDS.md, "Uplink server".

The concentrator is the client and this is the server, which is the way round
``hal::link`` works: the device opens the connection outward, so no inbound port
has to be opened on the device's side of the network.
"""

from __future__ import annotations

import argparse
import csv
import select
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from uplink_protocol import (  # noqa: E402
    HEADER_SIZE,
    RECORD_SIZE,
    Fragment,
    ProtocolError,
    take_fragment,
)

CSV_COLUMNS = [
    "wall_time", "sequence", "fragment", "flags", "mac", "rssi",
    "seconds_since_seen", "temperature", "humidity", "pressure",
    "acc_x", "acc_y", "acc_z", "battery_mv", "endpoint_timestamp", "status_flags",
]


def render(fragment: Fragment, fmt: str) -> str:
    """Turn one fragment into what goes on the terminal."""
    h = fragment.header
    lines = []

    flags = ",".join(h.flag_names) or "-"
    lines.append(
        f"[{time.strftime('%H:%M:%S')}] concentrator 0x{h.concentrator_id:08X}  "
        f"seq {h.sequence}  fragment {h.fragment_index + 1}/{h.fragment_count}  "
        f"{h.record_count} record(s)  {fragment.size} B  flags {flags}"
    )

    # Counters are on their own line and only when non-zero, because a zero
    # every cycle trains you to stop reading the line the day it is not zero.
    if h.dropped_adv_reports or h.evicted_devices:
        lines.append(
            f"           ! dropped_adv_reports {h.dropped_adv_reports}  "
            f"evicted_devices {h.evicted_devices}"
        )

    if fmt in ("raw", "both"):
        head = fragment.raw[:HEADER_SIZE].hex(" ")
        lines.append(f"           header  {head}")
        for i in range(h.record_count):
            start = HEADER_SIZE + i * RECORD_SIZE
            body = fragment.raw[start : start + RECORD_SIZE].hex(" ")
            lines.append(f"           record  {body}")

    if fmt in ("values", "both"):
        if not fragment.records:
            lines.append("           (no records - heartbeat)")
        for r in fragment.records:
            lines.append(
                f"           {r.mac}  rssi {r.rssi:>4} dBm  seen {r.seconds_since_seen:>5}s ago  "
                f"{r.temperature:>4} C  {r.humidity:>3} %  p {r.pressure:>6}  "
                f"acc {r.acc_x:>6}/{r.acc_y:>6}/{r.acc_z:>6}  "
                f"batt {r.battery_mv:>5} mV  ts {r.endpoint_timestamp}  "
                f"status 0x{r.status_flags:02X}"
            )

    return "\n".join(lines)


def write_csv_rows(writer, fragment: Fragment) -> None:
    h = fragment.header
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    flags = "|".join(h.flag_names)
    for r in fragment.records:
        writer.writerow({
            "wall_time": stamp,
            "sequence": h.sequence,
            "fragment": f"{h.fragment_index + 1}/{h.fragment_count}",
            "flags": flags,
            "mac": r.mac,
            "rssi": r.rssi,
            "seconds_since_seen": r.seconds_since_seen,
            "temperature": r.temperature,
            "humidity": r.humidity,
            "pressure": r.pressure,
            "acc_x": r.acc_x,
            "acc_y": r.acc_y,
            "acc_z": r.acc_z,
            "battery_mv": r.battery_mv,
            "endpoint_timestamp": r.endpoint_timestamp,
            "status_flags": r.status_flags,
        })


#: How often the accept/receive loop wakes up with nothing to do. Only so that
#: Ctrl-C is noticed: on Windows a blocking select() does not see it.
POLL_S = 1.0

#: TCP keepalive, so a connection whose peer vanished is noticed in about
#: 10 + 2 * 5 = 20 s instead of the two hours the OS waits by default. That is
#: the case of a concentrator that is reset or powered off and does not come
#: back; one that comes back is handled sooner, by superseding (see main()).
KEEPALIVE = (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 2), ("TCP_KEEPCNT", 5))


def open_server(host: str, port: int) -> socket.socket:
    """Bind and listen, refusing a port another process is already serving.

    Windows is the reason this is not just SO_REUSEADDR. There it lets a second
    process bind a port that is already listening, and the two then split the
    incoming connections between them without either saying so - which is how a
    forgotten server in another window silently swallowed the concentrator's
    uplinks. SO_EXCLUSIVEADDRUSE makes the second bind fail instead. Elsewhere
    SO_REUSEADDR only allows rebinding over connections still in TIME_WAIT,
    which is what it is wanted for.
    """
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        server.bind((host, port))
    except OSError:
        server.close()
        raise

    server.listen(4)
    return server


def enable_keepalive(conn: socket.socket) -> None:
    """Turn on keepalive with short timers, where the platform lets us set them."""
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

    for name, value in KEEPALIVE:
        option = getattr(socket, name, None)
        if option is None:
            continue
        try:
            conn.setsockopt(socket.IPPROTO_TCP, option, value)
        except OSError:
            # Older Windows builds reject these; keepalive then runs on the
            # OS defaults, which is slower but not wrong.
            pass


class Session:
    """One concentrator connection: the socket and what has arrived on it so far."""

    def __init__(self, conn: socket.socket, peer) -> None:
        self.conn = conn
        self.peer = peer
        self.buffer = b""
        self.fragments = 0

    @property
    def name(self) -> str:
        return f"{self.peer[0]}:{self.peer[1]}"


def feed(session: Session, chunk: bytes, fmt: str, writer) -> bool:
    """Decode every complete fragment now in the buffer.

    Returns False when the stream has desynchronised and the connection has to
    be dropped.
    """
    session.buffer += chunk

    while True:
        try:
            fragment, session.buffer = take_fragment(session.buffer)
        except ProtocolError as error:
            # Unrecoverable: the stream carries no framing to resynchronise on.
            # Dropping the connection is honest - the concentrator will
            # reconnect and start a fresh, aligned stream.
            print(f"!! {error}")
            print("!! dropping the connection so the device reconnects cleanly")
            return False

        if fragment is None:
            return True

        session.fragments += 1
        print(render(fragment, fmt))
        if writer is not None:
            write_csv_rows(writer, fragment)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Receive and decode uplinks from the BLE concentrator.",
    )
    parser.add_argument("--host", default="0.0.0.0",
                        help="address to bind (default: every interface)")
    # Not 5000: on the bench that is the data platform's gateway, the
    # concentrator's real receiver. A default that collided with it would let
    # a bare run of this debugging tool fight the platform for the port.
    parser.add_argument("--port", type=int, default=5099,
                        help="TCP port to listen on (default: 5099; never 5000, "
                             "which is the platform's gateway)")
    parser.add_argument("--format", choices=("values", "raw", "both"), default="values",
                        help="values decodes the records, raw prints the bytes "
                             "and interprets nothing (default: values)")
    parser.add_argument("--csv", metavar="PATH",
                        help="also append every record to this CSV file")
    parser.add_argument("--once", action="store_true",
                        help="exit after the first connection closes")
    args = parser.parse_args()

    csv_file = None
    writer = None
    if args.csv:
        path = Path(args.csv)
        new = not path.exists()
        csv_file = path.open("a", newline="", encoding="utf-8")
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        if new:
            writer.writeheader()
        print(f"-- appending records to {path}")

    try:
        server = open_server(args.host, args.port)
    except OSError as error:
        print(f"!! cannot bind {args.host}:{args.port}: {error}", file=sys.stderr)
        print("!! something else already owns this port. On the bench, port 5000 is the "
              "platform's gateway: do not stop it and do not move the concentrator off "
              "it. This tool is for debugging only; run it on a free --port, with the "
              "bench owner's agreement (see docs/COMMANDS.md, Uplink server).",
              file=sys.stderr)
        if csv_file is not None:
            csv_file.close()
        return 1

    print(f"-- listening on {args.host}:{args.port}, format {args.format}")
    print("-- set CONFIG_APP_LINK_WIFI_SERVER_ADDR to this machine's address "
          "on the concentrator's network")

    session: Session | None = None

    def end(reason: str) -> None:
        nonlocal session
        print(f"-- {reason} {session.name} after {session.fragments} fragment(s)")
        session.conn.close()
        session = None
        if csv_file is not None:
            csv_file.flush()

    try:
        while True:
            watched = [server] if session is None else [server, session.conn]
            readable, _, _ = select.select(watched, [], [], POLL_S)

            if server in readable:
                conn, peer = server.accept()
                enable_keepalive(conn)

                # There is one concentrator. A new connection while the old one
                # is still open means it was reset and came back, and the old
                # connection is dead without this side having been told: a
                # reset sends no FIN. Waiting on it would leave the new
                # connection queued, unread, until keepalive gave up.
                if session is not None:
                    end("superseded by a new connection; dropping")
                    if args.once:
                        conn.close()
                        return 0

                session = Session(conn, peer)
                print(f"-- connected: {session.name}")
                continue

            if session is not None and session.conn in readable:
                try:
                    chunk = session.conn.recv(4096)
                except ConnectionResetError:
                    end("reset by")
                except OSError as error:
                    # Keepalive giving up lands here: the peer stopped answering.
                    end(f"lost ({error}):")
                else:
                    if not chunk:
                        end("closed by")
                    elif not feed(session, chunk, args.format, writer):
                        end("dropped")

                if session is None and args.once:
                    return 0
    except KeyboardInterrupt:
        print("\n-- stopped")
        return 0
    finally:
        if session is not None:
            session.conn.close()
        server.close()
        if csv_file is not None:
            csv_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
