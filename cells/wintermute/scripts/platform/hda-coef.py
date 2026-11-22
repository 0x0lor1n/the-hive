#!/usr/bin/env python3
"""Processing coefficients 0x00..0x3f of the audio codec's nodes. Writes each node's coefficient index and puts it back. Root.

    hda-coef.py dump          every node 0x01..0x7f
    hda-coef.py dump <nid>    one node

A line is `<nid> <index> <value>`, all hex, as `0x20 10 0x20`. The vendor nodes of a
Realtek codec are not in its node tree, so every node id is asked; one that
is not there answers 0 or 0xffffffff. The last line counts the non-zero
values per node.

Two dumps taken on different firmware show which coefficients the firmware
programs; the kernel's own fixups write some of them too, so compare under
the same kernel.

Reads the board file, sysfs and the codec through its hwdep node. Writes the
coefficient index of each node it reads (verb 0x500) and sets the index it
found there again.
"""
import fcntl
import os
import struct
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402
import pcibus  # noqa: E402

TOOL = "hda-coef"
SOUND = "/sys/class/sound"
DEV = "/dev/snd"
VERB_WRITE = 0xC0084811  # HDA_IOCTL_VERB_WRITE: {u32 verb, u32 response}
SET_INDEX, GET_INDEX, GET_COEF = 0x500, 0xD00, 0xC00
NIDS, INDICES = range(1, 0x80), range(0x40)


class Codec:
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR)

    def verb(self, nid, verb, param=0):
        buf = bytearray(struct.pack("<II", nid << 24 | verb << 8 | param, 0))
        fcntl.ioctl(self.fd, VERB_WRITE, buf)
        return struct.unpack("<II", buf)[1]


def node(codec, nid):
    """The 64 coefficients of one node; the index it had is set again, also when a read fails."""
    was = codec.verb(nid, GET_INDEX)
    try:
        out = []
        for i in INDICES:
            codec.verb(nid, SET_INDEX, i)
            out.append(codec.verb(nid, GET_COEF))
        return out
    finally:
        codec.verb(nid, SET_INDEX, was & 0xFFFF)


def main():
    a = sys.argv[1:]
    nids = NIDS
    if a[:1] != ["dump"] or len(a) > 2:
        board.usage(__doc__)
    if len(a) == 2:
        try:
            nids = [int(a[1], 16)]
        except ValueError:
            board.usage(__doc__)
        if nids[0] not in NIDS:
            board.usage(__doc__)
    b = board.load(TOOL)
    c = b["platform"]["codec"]
    name = f"hwC{c['card']}D{c['device']}"

    with pcibus.session(TOOL, b, "the codec's hwdep node"):
        try:
            with open(os.path.join(SOUND, name, "vendor_id")) as f:
                got = int(f.read(), 16)
        except (OSError, ValueError):
            got = None
        if got != c["vendor_id"]:
            sys.exit(f"{TOOL}: not started, {name} is {'not there' if got is None else f'codec {got:#010x}'}, "
                     f"the board file has {c['vendor_id']:#010x}")
        try:
            codec = Codec(os.path.join(DEV, name))
        except OSError as e:
            sys.exit(f"{TOOL}: not started, {os.path.join(DEV, name)}: {e.strerror}")
        seen = []
        for nid in nids:
            vals = node(codec, nid)
            for i, v in enumerate(vals):
                print(f"{nid:#04x} {i:02x} {v:#x}")
            n = sum(1 for v in vals if v)
            if n:
                seen.append(f"{nid:#04x} ({n})")
    print(f"{TOOL}: done, {len(nids)} nodes, non-zero: {', '.join(seen) or 'none'}")


if __name__ == "__main__":
    main()
