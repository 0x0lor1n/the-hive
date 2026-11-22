#!/usr/bin/env python3
"""ACS on the Thunderbolt root port, in the Sunrise Point layout; `sv0` / `sv1` clear and set Source Validation. Root.

    pcie-acs.py show
    pcie-acs.py sv0 | sv1

    show        the ACS capability, the control bits in both layouts, the
                AER uncorrectable status and mask
    sv0 | sv1   bit 0 of the control dword cleared or set, read back

A Sunrise Point root port has its ACS control as a dword at capability + 8,
where the standard has a word at + 6. Linux sets the bits there on these
ports when an IOMMU is on. With Source Validation on, a message from a
function that has no bus number yet is logged as ACSViol on the root port.
The write lasts until the kernel or a reset sets the bits again.

Reads the board file and the root port's config space. `sv0` / `sv1` write
the control dword.
"""
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "pcie-acs"
BITS = ["SV", "TB", "RR", "CR", "UF", "EC", "DT"]


def names(v):
    return " ".join(n for i, n in enumerate(BITS) if v >> i & 1) or "-"


def main():
    a = sys.argv[1:]
    if len(a) != 1 or a[0] not in ("show", "sv0", "sv1"):
        board.usage(__doc__)
    b = board.load(TOOL)
    port = b["platform"]["tbt_root_port"]
    bdf, write = port["bdf"], a[0] != "show"

    with pcibus.session(TOOL, b, "config space past 0x40"):
        pcibus.expect(TOOL, bdf, port["id"])
        c = pcibus.Config(bdf, write)
        pos = c.ecap(pcibus.ACS)
        if pos is None:
            sys.exit(f"{TOOL}: not started, {bdf} has no ACS capability")
        cap, std, spt = c.rd(pos + 4, 2), c.rd(pos + 6, 2), c.rd(pos + 8, 4)
        print(f"ACS at {pos:#x}: capability {cap:#06x} [{names(cap)}]")
        print(f"  control dword at +8 {spt:#010x} [{names(spt)}]")
        print(f"  standard control word at +6 {std:#06x} [{names(std)}]")
        aer = c.ecap(pcibus.AER)
        if aer is not None:
            print(f"AER at {aer:#x}: uncorrectable status {c.rd(aer + 4, 4):#010x} mask {c.rd(aer + 8, 4):#010x}")
        if not write:
            return
        sv = int(a[0][2])
        new = spt & ~1 | sv
        c.wr(pos + 8, 4, new)
        back = c.rd(pos + 8, 4)
        print(f"  wrote {new:#010x}, reads back {back:#010x} [{names(back)}]")
        if back != new:
            raise pcibus.Stopped(f"the control dword reads back {back:#010x}, not {new:#010x}")
    print(f"{TOOL}: OK Source Validation {'on' if sv else 'off'} on {bdf}")


if __name__ == "__main__":
    main()
