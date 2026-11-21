#!/usr/bin/env python3
"""What a piece of the EC's code can reach, and what it stores into the host mailbox.

    ec-closure.py <image> <va> [va ..]    closure of the functions at these VAs

Answers "does command X write a reply byte": give it the handler, or the
callees of one arm of it (from `ec-re.py d`), and it walks every function
reachable from them, then lists the stores that land in the mailbox window
(index N is `window` of the board file + N, so 0x11 is the first reply byte).

Followed: bl, tail calls, conditional branches, tbb / tbh behind a `cmp #n`,
and events posted with a constant number when their walker runs every
function of the list. Not followed, printed as gaps: blx / bx through a
register, events on a keyed walker (the handler depends on a runtime key),
branches that leave the code, undecodable bytes. A store counts only when its
base register holds a literal-pool address on the same path; an address
passed to a callee is not a store here, so read `window literals` as well.
An empty result with gaps is "none found", not "none".

Reads the image and the board file. Writes nothing.
"""
import os
import re
import struct
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ecimage  # noqa: E402
from ecimage import board  # noqa: E402

TOOL = "ec-closure"
COND = ("eq", "ne", "hi", "ls", "ge", "lt", "gt", "le", "hs", "lo", "mi", "pl", "vs", "vc", "cs", "cc")


class Code:
    """The image with what the walk needs beside it: bounds, one-instruction decode, function starts."""

    def __init__(self, img):
        r = img.re
        self.img, self.b, self.base = img, img.b, img.base
        self.lo, self.hi = img.base, r["code_end"]
        self.win_lo, self.win_hi = r["window"], r["window"] + r["window_size"]
        self.post, self.evtab, self.list_walkers = r["post"], r["event_table"], set(r["list_walkers"])
        # mclass: without it mrs / msr decode as data and the walk stops there.
        self.md = img.md(mclass=True)
        self.cache = {}
        self.starts = set()
        for i in self.md.disasm(self.b[:self.hi - self.base], self.base):
            if i.mnemonic == "bl" and imm(i.op_str):
                self.starts.add(imm(i.op_str))
        for o in range(self.hi - self.base, len(self.b) - 3, 4):
            w = struct.unpack_from("<I", self.b, o)[0]
            if w & 1 and self.lo < w < self.hi:
                self.starts.add(w & ~1)

    def one(self, va):
        if va not in self.cache:
            o = va - self.base
            self.cache[va] = next(self.md.disasm(self.b[o:o + 4], va), None)
        return self.cache[va]

    def in_window(self, v):
        return self.win_lo <= v < self.win_hi


def imm(s):
    try:
        return int(s.strip().lstrip("#"), 16)
    except ValueError:
        return None


def explore(c, entry):
    """One function: callees, indirect call sites, posted events, gaps, resolved stores, literals."""
    seen, todo = set(), [(entry, {}, None, None)]
    calls, ind, events, gaps, stores, lits = set(), [], set(), [], [], set()

    def fork(target):
        todo.append((target, dict(reg), r0, bound))

    while todo:
        va, reg, r0, bound = todo.pop()
        while c.lo <= va < c.hi:
            # Keyed on the window bases held too: a store two paths reach is seen with each base.
            key = (va, frozenset((r, v) for r, v in reg.items() if c.in_window(v)))
            if key in seen:
                break
            seen.add(key)
            i = c.one(va)
            if i is None or i.mnemonic == ".byte":
                gaps.append(("undecodable", va))
                break
            m, op, nxt = i.mnemonic, i.op_str, va + i.size
            a = [x.strip() for x in op.split(",")]
            if m.startswith("ldr") and "[pc" in op and "#" in op:
                v = c.img.u32(((va + 4) & ~3) + imm(op.split("#")[-1].rstrip("]")))
                reg[a[0]] = v
                lits.add(v)
                if a[0] == "r0":
                    r0 = None
            elif m in ("movs", "mov", "mov.w", "movw") and len(a) == 2 and a[1].startswith("#"):
                reg.pop(a[0], None)
                if a[0] == "r0":
                    r0 = imm(a[1])
            elif m in ("subs", "adds", "sub", "add", "sub.w", "add.w") and len(a) == 2 \
                    and a[1].startswith("#") and a[0] in reg:
                reg[a[0]] += imm(a[1]) * (-1 if m.startswith("sub") else 1)
            elif m in ("subs", "adds", "sub.w", "add.w") and len(a) == 3 \
                    and a[2].startswith("#") and a[1] in reg:
                reg[a[0]] = reg[a[1]] + imm(a[2]) * (-1 if m.startswith("sub") else 1)
            elif m.startswith("str") and "[" in op:
                inner = op.split("[")[1].split("]")[0].replace(" ", "").split(",")
                if len(inner) == 1:
                    off = 0
                else:
                    off = int(inner[1].lstrip("#"), 16) if inner[1].startswith("#") else None
                if inner[0] in reg and off is not None:
                    stores.append((va, reg[inner[0]] + off))
                elif inner[0] in reg and c.in_window(reg[inner[0]]):
                    gaps.append(("indexed store off a window base", va))
            elif m.startswith("cmp") and len(a) == 2 and a[1].startswith("#"):
                bound = imm(a[1])
            elif not m.startswith(("cmp", "tst", "str", "cb", "b", "push", "it", "ldr")) and a and a[0] in reg:
                reg.pop(a[0], None)
            if a and a[0] == "r0" and "[pc" not in op \
                    and m.startswith(("ldr", "add", "sub", "and", "orr", "uxt", "lsl", "lsr")):
                r0 = None
            if m in ("tbb", "tbh"):
                if bound is None:
                    gaps.append(("jump table without a bound", va))
                    break
                for k in range(bound + 1):
                    if m == "tbb":
                        e = c.b[va + 4 - c.base + k]
                    else:
                        e = struct.unpack_from("<H", c.b, va + 4 - c.base + 2 * k)[0]
                    fork(va + 4 + 2 * e)
                break
            if m == "bl":
                t = imm(op)
                if not c.lo <= t < c.hi:
                    gaps.append(("call out of the image", va))
                else:
                    calls.add(t)
                    if t == c.post:
                        events.add(r0 if r0 is not None else va)
                for r in ("r0", "r1", "r2", "r3", "ip"):
                    reg.pop(r, None)
                r0 = None
            elif m == "blx" or (m == "bx" and op != "lr"):
                ind.append(va)
                if m == "bx":
                    break
            elif m in ("b", "b.w"):
                t = imm(op)
                if not c.lo <= t < c.hi:
                    gaps.append(("branch out of the image", va))
                elif t in c.starts and t != entry:
                    calls.add(t)
                    if t == c.post:
                        events.add(r0 if r0 is not None else va)
                else:
                    fork(t)
                break
            elif m[0] == "b" and re.sub(r"\.w$", "", m)[1:] in COND:
                fork(imm(op))
            elif m in ("cbz", "cbnz"):
                fork(imm(a[1]))
            elif m in ("pop", "pop.w") and "pc" in op:
                break
            elif m == "bx" and op == "lr":
                break
            va = nxt
    return calls, ind, events, gaps, stores, lits


def subscribers(c, ev):
    walker, table = c.img.u32(c.evtab + 8 * ev) & ~1, c.img.u32(c.evtab + 8 * ev + 4)
    if walker not in c.list_walkers:
        return None
    out = []
    while c.img.u32(table):
        out.append(c.img.u32(table) & ~1)
        table += 4
    return out


def closure(c, roots):
    seen, todo = set(), list(roots)
    ind, gaps, events, stores, window = [], [], set(), [], {}
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        calls, i, evs, g, st, lits = explore(c, f)
        ind += i
        gaps += g
        stores += [(t, f, a) for a, t in st if c.in_window(t)]
        w = sorted(x for x in lits if c.in_window(x))
        if w:
            window[f] = w
        todo += [x for x in calls if x != c.post]
        for ev in evs:
            if ev >= c.lo:
                gaps.append(("event number not constant", ev))
                continue
            events.add(ev)
            subs = subscribers(c, ev)
            if subs is None:
                gaps.append(("event on a keyed walker", ev))
            else:
                todo += subs
    return seen, ind, gaps, events, stores, window


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        board.usage(__doc__)
    roots = []
    try:
        roots = [int(x, 0) for x in a[1:]]
    except ValueError:
        board.usage(__doc__)
    img = ecimage.Image(TOOL, a[0])
    c = Code(img)
    for r in roots:
        if not c.lo <= r < c.hi:
            sys.exit(f"{TOOL}: not started, {r:#x} is outside the code {c.lo:#x}..{c.hi:#x}")
    seen, ind, gaps, events, stores, window = closure(c, roots)

    print(f"{len(seen)} functions, {len(events)} events posted, {len(ind)} indirect calls"
          + (": " + " ".join(f"{x:#x}" for x in sorted(ind)) if ind else ""))
    kinds = {}
    for kind, where in sorted(set(gaps)):
        kinds.setdefault(kind, []).append(where)
    for kind, where in kinds.items():
        print(f"gap: {kind} x{len(where)}: " + " ".join(f"{x:#x}" for x in where[:12])
              + (" ..." if len(where) > 12 else ""))
    if not kinds and not ind:
        print("no gaps")
    for f, w in sorted(window.items()):
        print(f"window literals in {f:#x}: " + " ".join(f"{x - c.win_lo + 0x100:#x}" for x in w))
    targets = {}
    for t, f, a in sorted(set(stores)):
        targets.setdefault(t, []).append(f"{a:#x}")
    for t, where in targets.items():
        print(f"store to index {t - c.win_lo:#04x} ({t:#x}): " + " ".join(where))
    if not targets:
        print("no resolved store into the window")


if __name__ == "__main__":
    main()
