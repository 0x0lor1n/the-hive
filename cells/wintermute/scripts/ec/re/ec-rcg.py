#!/usr/bin/env python3
"""Which roots reach an address of the EC's code: a reverse call graph.

    ec-rcg.py <image> <va> [va ..]

Per address, one line for each function on a caller chain of at most 12 calls
that is a root: a handler of the host-command table (`cmd`), a function of an
event's handler list (`ev`), or one whose Thumb pointer sits anywhere else in
the image (`ptr@<where>`). After the bar, the chain from the address back to
that root. Callers are the `bl` of the linear listing, and a `b` whose target
is the push of a function; a call through a register is not seen.

Reads the image and the board file. Writes nothing.
"""
import collections
import os
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-rcg"
DEPTH = 12


def graph(img):
    cmds = collections.defaultdict(list)
    for cmd, h, _ in sorted(img.commands()):
        cmds[h].append(cmd)
    starts = set(img.starts())
    callers = collections.defaultdict(set)
    for a, mn, op in img.listing():
        if mn in ("bl", "b.w", "b") and op.startswith("#0x"):
            t = int(op[1:], 16)
            if mn == "bl" or t in starts:
                callers[t].add(img.fn(a))
    ptr = collections.defaultdict(list)
    for o in range(0, len(img.b) - 3, 2):
        w = img.u32(o + img.base)
        if w & 1 and img.base <= w < img.re["code_end"]:
            ptr[w & ~1].append(o + img.base)
    return cmds, callers, ptr


def roots(img, cmds, callers, ptr, target):
    seen, out, todo = set(), [], [(target, [target])]
    while todo:
        x, path = todo.pop()
        if x in seen or len(path) > DEPTH:
            continue
        seen.add(x)
        tag = []
        if x in cmds:
            tag.append("cmd " + ",".join(hex(c) for c in cmds[x]))
        for p in ptr.get(x, []):
            ev = img.event_of(p)
            tag.append(f"ev {ev[0]:#x}" if ev else f"ptr@{p:#x}")
        if tag:
            out.append((" ".join(tag), " <- ".join(hex(v) for v in path)))
        for c in callers.get(x, ()):
            todo.append((c, path + [c]))
    return out


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        board.usage(__doc__)
    targets = []
    try:
        targets = [int(x, 0) for x in a[1:]]
    except ValueError:
        board.usage(__doc__)
    img = ecimage.Image(TOOL, a[0])
    for t in targets:
        img.need(t)
    cmds, callers, ptr = graph(img)
    for t in targets:
        found = roots(img, cmds, callers, ptr, t)
        for tag, path in found:
            print(tag, "|", path)
        if not found:
            print(f"{t:#x}: no root within {DEPTH} calls")


if __name__ == "__main__":
    main()
