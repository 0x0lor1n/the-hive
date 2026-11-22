#!/usr/bin/env python3
"""Sends a Wake-on-LAN magic packet as UDP broadcast, from another host on the board's network.

    wol-send.py <mac> <broadcast> [<port>]

    <mac>         the board's Ethernet address, as 00:11:22:33:44:55
    <broadcast>   the IPv4 broadcast address of its network
    <port>        default 9; port 7 gets the same packet as well

Whether the board wakes is seen on the board, not here. The only recorded
run is a loopback on the sending host.

Reads nothing. Writes two UDP datagrams of 102 bytes.
"""
import ipaddress
import os
import re
import socket
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "wol-send"
PORT, ECHO = 9, 7


def magic(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "").replace("-", "")) * 16


def main():
    a = sys.argv[1:]
    if len(a) not in (2, 3) or not re.fullmatch(r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}", a[0]):
        board.usage(__doc__)
    bcast, port = "", PORT
    try:
        bcast = str(ipaddress.IPv4Address(a[1]))
        port = int(a[2]) if len(a) == 3 else PORT
    except ValueError:
        board.usage(__doc__)
    if not 0 < port < 65536:
        board.usage(__doc__)

    pkt = magic(a[0])
    ports = [port] + [ECHO] * (port != ECHO)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            for p in ports:
                s.sendto(pkt, (bcast, p))
        except OSError as e:
            print(f"{TOOL}: STOPPED: {bcast}: {e.strerror}")
            sys.exit(1)
    print(f"{TOOL}: OK {len(pkt)} bytes for {a[0]} to {bcast}, port {' and '.join(map(str, ports))}")


if __name__ == "__main__":
    main()
