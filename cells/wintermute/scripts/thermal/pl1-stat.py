#!/usr/bin/env python3
"""Per-phase figures of pl1-watch logs: loaded, at the limit, the burst before the first PL1-limited sample, per minute.

    pl1-stat [--limit <W>] <log>..

A sample is loaded at Busy% >= 10 and at the limit as pl1-watch counts it:
PkgWatt within 0.5 W of the limit, Bzy_MHz more than 50 below the all-core
ceiling. Both come from the log's first line; --limit is for a log without
one, and the ceiling then comes from the board file.

Reads the logs and the board file. Writes nothing.
"""
import os
import re
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "pl1-stat"
LOADED = 10
PL1, PL2 = 1 << 10, 1 << 11  # MSR 0x64F status bits


def read(path):
    """(first line, samples keyed by turbostat's column names)."""
    head, cols, out = "", None, []
    with open(path) as f:
        for n, line in enumerate(f):
            if not n:
                head = line
            p = line.split()
            if p[:1] == ["Time_Of_Day_Seconds"]:
                cols = p
            elif cols and len(p) == len(cols) and p[0][:1].isdigit():
                try:
                    out.append({c: int(v, 16) if c == "LimRsn" else float(v) for c, v in zip(cols, p)})
                except ValueError:
                    pass
    return head, out


def mean(v):
    return sum(v) / len(v) if v else float("nan")


def line(tag, v):
    if not v:
        print(f"  {tag}: none")
        return
    mhz, w, tmp = ([r[c] for r in v] for c in ("Bzy_MHz", "PkgWatt", "PkgTmp"))
    print(f"  {tag}: {len(v)} samples, busy {mean([r['Busy%'] for r in v]):.0f} %, "
          f"{mean(mhz):.0f} MHz (min {min(mhz):.0f}, max {max(mhz):.0f}), "
          f"pkg {mean(w):.1f} W (min {min(w):.1f}, max {max(w):.1f}), "
          f"tmp {mean(tmp):.0f} C (max {max(tmp):.0f})")


def report(path, head, r, limit, top):
    t0 = r[0]["Time_Of_Day_Seconds"]
    bits = "LimRsn" in r[0]
    loaded = [x for x in r if x["Busy%"] >= LOADED]
    lim = [x for x in loaded if x["PkgWatt"] >= limit - 0.5 and x["Bzy_MHz"] < top - 50]
    pl1 = [x for x in r if bits and x["LimRsn"] & PL1]
    print(f"{path}: limit {limit} W, ceiling {top} MHz; {len(r)} samples, {len(loaded)} loaded, {len(lim)} at the limit"
          + (f", PL1 bit {len(pl1)}, PL2 bit {sum(1 for x in r if x['LimRsn'] & PL2)}" if bits else ", LimRsn not logged"))
    line("loaded", loaded)
    line("at the limit", lim)
    full = [x for x in loaded if x["Busy%"] >= 90]
    line("busy >= 90 %", full)
    if bits:
        line("busy >= 90 % and PL1 bit", [x for x in full if x["LimRsn"] & PL1])
        line("busy >= 90 % no PL1 bit", [x for x in full if not x["LimRsn"] & PL1])
    if pl1:
        first = pl1[0]["Time_Of_Day_Seconds"]
        print(f"  first PL1 sample at {first - t0:.0f} s; loaded samples before it:")
        line("burst", [x for x in loaded if x["Time_Of_Day_Seconds"] < first])
    if bits:
        count = {b: sum(1 for x in r if x["LimRsn"] >> b & 1) for b in range(16)}
        print(f"  0x64F status bits set (bit: samples): {({b: n for b, n in count.items() if n})}; "
              f"any: {sum(1 for x in r if x['LimRsn'] & 0xFFFF)}")
    minute = {}
    for x in r:
        minute.setdefault(int((x["Time_Of_Day_Seconds"] - t0) // 60), []).append(x)
    for m, v in sorted(minute.items()):
        tmp = [x["PkgTmp"] for x in v]
        print(f"  min {m:2d}: busy {mean([x['Busy%'] for x in v]):5.1f} %  {mean([x['Bzy_MHz'] for x in v]):4.0f} MHz  "
              f"pkg {mean([x['PkgWatt'] for x in v]):4.1f} W  tmp {mean(tmp):3.0f} max {max(tmp):.0f}"
              + (f"  PL1 {sum(1 for x in v if x['LimRsn'] & PL1)}/{len(v)}" if bits else ""))


def main():
    a = sys.argv[1:]
    limit = None
    if a[:1] == ["--limit"]:
        if len(a) < 2 or not a[1].isdigit() or not int(a[1]):
            board.usage(__doc__)
        limit, a = int(a[1]), a[2:]
    if not a or any(p.startswith("-") for p in a):
        board.usage(__doc__)
    logs = []
    for path in a:
        try:
            head, r = read(path)
        except OSError as e:
            sys.exit(f"{TOOL}: not started, cannot read {path}: {e.strerror}")
        if not r:
            sys.exit(f"{TOOL}: not started, no samples in {path}")
        named = re.search(r" limit (\d+) W", head)
        watts = limit or (int(named.group(1)) if named else None)
        if watts is None:
            sys.exit(f"{TOOL}: not started, {path} names no limit in its first line; give --limit <W>")
        top = re.search(r" ceiling (\d+) MHz", head)
        logs.append((path, head, r, watts, int(top.group(1)) if top else board.load(TOOL)["cpu"]["allcore_mhz"]))
    for log in logs:
        report(*log)


if __name__ == "__main__":
    main()
