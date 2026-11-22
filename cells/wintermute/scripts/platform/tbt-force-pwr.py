#!/usr/bin/env python3
"""TBT_FORCE_PWR, the pad that keeps the Thunderbolt controller powered: read, driven or pulsed. `0`, `1` and `pulse` write the pad. Root.

    tbt-force-pwr.py show
    tbt-force-pwr.py 0 | 1
    tbt-force-pwr.py pulse

    show    the pad's DW0, its TX bit, the root port's link
    0 | 1   TX to that level, DW0 read back after 2 s
    pulse   low for 2 s, then high; the link at both ends

This cell's build drives the pad high from the bootblock on. The one recorded
run was on a boot where the controller did not answer config reads: with the
pad low, and after a pulse, the root port's link stayed up at x4. So a link
that stays up does not show the pad is ignored, and what the pad does to a
controller that answers is not recorded.

The registers are mapped from /dev/mem. Where a driver has claimed the range
and the kernel has CONFIG_IO_STRICT_DEVMEM the map is refused; a boot with
iomem=relaxed lifts that.

Reads the board file, sysfs and the pad's DW0. Writes bit 0 of DW0, and only
when the rest of DW0 reads as the board file has it.
"""
import os
import sys
import time

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "tbt-force-pwr"
TX, RX = 1, 2
LOW_S, HIGH_S = 2, 3


def link(bdf):
    speed, width = pcibus.text(bdf, "current_link_speed"), pcibus.text(bdf, "current_link_width")
    print(f"root port {bdf} link {speed or '?'} x{width or '?'}")


def show(m, off, tag):
    d = m.rd(off)
    print(f"{tag:6} DW0 {d:#010x} TX {d & TX}")
    return d


def drive(m, off, level):
    m.wr(off, m.rd(off) & ~TX | level)


def main():
    a = sys.argv[1:]
    if len(a) != 1 or a[0] not in ("show", "0", "1", "pulse"):
        board.usage(__doc__)
    b = board.load(TOOL)
    p = b["platform"]
    pad, port = p["tbt_force_pwr"], p["tbt_root_port"]["bdf"]
    write = a[0] != "show"

    with pcibus.session(TOOL, b, "/dev/mem"):
        try:
            m = pcibus.Mmio(pcibus.DEVMEM, pad["pcr"], 0x1000, write)
        except OSError as e:
            sys.exit(f"{TOOL}: not started, {pcibus.DEVMEM}: {e.strerror}; "
                     "if a driver holds the range, boot with iomem=relaxed")
        off = pad["dw0"]
        d = show(m, off, "before")
        if d & ~(TX | RX) != pad["value"]:
            raise pcibus.Stopped(f"DW0 without TX and RX reads {d & ~(TX | RX):#010x}, the board file has "
                                 f"{pad['value']:#010x}: not the pad it describes; nothing written")
        if not write:
            link(port)
            return
        want = 1 if a[0] == "pulse" else int(a[0])
        try:
            if a[0] == "pulse":
                drive(m, off, 0)
                time.sleep(LOW_S)
                show(m, off, "low")
                link(port)
            drive(m, off, want)
            time.sleep(HIGH_S if a[0] == "pulse" else LOW_S)
        except BaseException:
            if a[0] == "pulse":
                drive(m, off, 1)
                print(f"{TOOL}: TX back to 1", file=sys.stderr)
            raise
        d = show(m, off, "after")
        link(port)
        if d & TX != want:
            raise pcibus.Stopped(f"TX reads back {d & TX}, wanted {want}: the pad did not take the write")
    print(f"{TOOL}: OK TX {want}")


if __name__ == "__main__":
    main()
