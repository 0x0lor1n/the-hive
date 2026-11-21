#!/usr/bin/env python3
"""The EC's dock record list, rebuilt and read out; the EC runs its dock query for the rebuild. Root.

    ec-docklist.py [--lock <file>] [--timer <unit>] list [<vid>:<pid>]

    list    one build of the list, then its 9-byte records up to the one of
            0xFF bytes. With the USB id of a hub of the dock: the devices
            below that hub before, and every change of them for 30 s after.

The vendor BIOS sends the same two sub-codes at boot; this coreboot port
sends neither. On the one recorded run (dock attached, its ports dead) the
build took 448 ms, the records held the EC's version and the dock's EC and
PD versions, and no port came up. What the EC sends on the PD bus for a
build was not read in its code. Reading past the last record repeats it.

Reads the board file, the mailbox and, with a hub id, sysfs. Writes the
mailbox; the EC rebuilds its record list in RAM.
"""
import glob
import os
import re
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
import board  # noqa: E402
import ecmailbox  # noqa: E402

TOOL = "ec-docklist"
BUSY_S = 20.0
WATCH_S = 30
USB = "/sys/bus/usb/devices"
RECORD = range(ecmailbox.ARGS + 1, ecmailbox.ARGS + 10)


def text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def children(hub):
    """{sysfs name: vid:pid} of the devices below every hub with this id; None when no such hub is there."""
    found, kids = False, {}
    for d in sorted(glob.glob(os.path.join(USB, "*"))):
        if (text(os.path.join(d, "idVendor")), text(os.path.join(d, "idProduct"))) != hub:
            continue
        found = True
        for k in sorted(glob.glob(d + ".*")):
            name = os.path.basename(k)
            if ":" not in name:
                kids[name] = text(os.path.join(k, "idVendor")) + ":" + text(os.path.join(k, "idProduct"))
    return kids if found else None


def said(kids):
    if kids is None:
        return "not there"
    return ", ".join(f"{k} {v}" for k, v in kids.items()) or "no children"


def records(mb, ls):
    t0 = time.monotonic()
    st = mb.command(ls["cmd"], [ls["build"]], [ecmailbox.STATUS], BUSY_S)[0]
    print(f"build: {(time.monotonic() - t0) * 1000:.0f} ms, status {st:#04x}")
    for n in range(ls["records"]):
        st, *rec = mb.command(ls["cmd"], [ls["next"]], [ecmailbox.STATUS, *RECORD], BUSY_S)
        print(f"record {n}: status {st:#04x}  {bytes(rec).hex(' ')}")
        if rec[0] == 0xFF:
            return n
    raise ecmailbox.Stopped(f"no record of 0xFF bytes among {ls['records']}")


def watch(hub, before):
    seen = dict(before or {})
    for t in range(1, WATCH_S + 1):
        time.sleep(1)
        now = children(hub) or {}
        for k in sorted(now.keys() - seen.keys()):
            print(f"+{t:2d} s: {k} {now[k]} appeared")
        for k in sorted(seen.keys() - now.keys()):
            print(f"+{t:2d} s: {k} {seen[k]} gone")
        seen = now
    print(f"hub after {WATCH_S} s: {said(children(hub))}")


def main():
    lock, timer, a = ecmailbox.options(__doc__, sys.argv[1:])
    if a[:1] != ["list"] or len(a) > 2:
        board.usage(__doc__)
    hub = None
    if len(a) == 2:
        if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", a[1]):
            board.usage(__doc__)
        hub = tuple(a[1].split(":"))
    b = board.load(TOOL)
    ls = b["ec"]["dock"]["list"]

    n = 0
    with ecmailbox.session(TOOL, b, lock, timer) as mb:
        before = children(hub) if hub else None
        if hub:
            print(f"hub {a[1]}: {said(before)}")
        n = records(mb, ls)
        if hub:
            # The watch needs no mailbox: the other user of it gets its turn.
            with mb.released():
                watch(hub, before)
    print(f"{TOOL}: done, {n} records ahead of the end record")


if __name__ == "__main__":
    main()
