#!/usr/bin/env python3
"""The CPU's voltage offset per plane, and whether the overclocking mailbox takes a write. Writes MSR 0x150. Root.

    uv-probe show     OC lock bit, microcode revision, the offset of each plane
    uv-probe rail     core and cache on one line, for scripts:
                      core 0xf4800000 -89.8 mV cache 0xf4800000 -89.8 mV
    uv-probe accept   as show, and per plane the word just read is written
                      back and read again

A plane line of show:  core  raw 0xf4800000 offset   -89.8 mV
Planes: core, gpu, cache, sa, aio. `uv-set raw` takes the two words of `rail`.
`accept` changes no offset; it ends in OK when core and cache returned status
0 and read back the same word.

Reads the board file, MSR 0x194 and the microcode revision in sysfs. Writes
MSR 0x150: one read command per plane, with `accept` also a write command
carrying the word it read.
The last line of `accept` is "uv-probe: OK ..." or "uv-probe: STOPPED: ...".
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import ocmailbox  # noqa: E402

TOOL = "uv-probe"
UCODE = "/sys/devices/system/cpu/cpu0/microcode/version"


def rail(oc):
    got = []
    for plane in ocmailbox.RAIL:
        name = ocmailbox.PLANES[plane]
        st, cur = oc.call(plane, ocmailbox.READ)
        if st:
            raise ocmailbox.Stopped(f"{name}: read status {st}")
        got.append(f"{name} {cur:#010x} {ocmailbox.dec(cur):+.1f} mV")
    print(" ".join(got))


def planes(oc, accept):
    """Prints a line per plane; returns the planes that took the write-back and those that did not."""
    flex = oc.msr.rd(ocmailbox.FLEX)
    print(f"MSR 0x194 = {flex:#x}  OC lock (bit 20) = {flex >> 20 & 1}")
    try:
        with open(UCODE) as f:
            print(f"microcode {f.read().strip()}")
    except OSError:
        print("microcode ?")
    took, rejected = [], []
    for plane, name in enumerate(ocmailbox.PLANES):
        st, cur = oc.call(plane, ocmailbox.READ)
        if st:
            print(f"{name:5} read status {st}  raw {cur:#010x}")
            continue
        line = f"{name:5} raw {cur:#010x} offset {ocmailbox.dec(cur):+7.1f} mV"
        if accept:
            wst = oc.call(plane, ocmailbox.WRITE, cur)[0]
            st2, back = oc.call(plane, ocmailbox.READ)
            ok = not wst and not st2 and back == cur
            (took if ok else rejected).append(name)
            line += (f"  write-same status {wst}  readback {ocmailbox.dec(back):+7.1f} mV  "
                     f"{'takes writes' if ok else 'rejected'}")
        print(line)
    return took, rejected


def main():
    a = sys.argv[1:]
    if a not in (["show"], ["rail"], ["accept"]):
        board.usage(__doc__)
    b = board.load(TOOL)
    took, rejected = [], []
    with ocmailbox.session(TOOL, b) as oc:
        if a == ["rail"]:
            rail(oc)
        else:
            took, rejected = planes(oc, a == ["accept"])
        bad = [ocmailbox.PLANES[p] for p in ocmailbox.RAIL if ocmailbox.PLANES[p] not in took]
        if a == ["accept"] and bad:
            raise ocmailbox.Stopped(f"{', '.join(bad)} did not take the write-back")
    if a == ["accept"]:
        print(f"{TOOL}: OK {', '.join(took)} took back the word read"
              + (f"; rejected: {', '.join(rejected)}" if rejected else ""))


if __name__ == "__main__":
    main()
