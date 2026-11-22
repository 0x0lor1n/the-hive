#!/usr/bin/env python3
"""Harness for the two log readers, thermal/fanlog-stat.py and thermal/pl1-stat.py, on logs it writes.

    python3 scripts/tests/test-logstat.py

The logs have the line forms `fan-log`, `load-run` and `pl1-watch` write. The
count of samples at the limit is also taken from `pl1-watch sum` on the same
log and has to be equal. Needs bash and gawk on PATH for that one run.

Reads the board file. Writes logs in a temp dir it removes.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
THERMAL = os.path.join(HERE, "..", "thermal")
BOARD = os.path.join(HERE, "..", "lib", "board.py")
TOOL = "test-logstat"
passed = failed = 0

FAN_HEAD = "== fan-log 2026-01-01T00:00:00+00:00 bios 0.0, on AC, mode quiet (raw 0x04), sensors {}\n"
FAN = """\
0s pkg 50C kdrt 44/43/45/47/37 rpm 2290  state 1  raw (92, 107)
5s pkg 52C kdrt 46/43/45/47/37 rpm 2310  state 1  raw (92, 107)
10s pkg ?C kdrt 46/43/45/47/37 rpm 2310  state 1  raw (92, 107)
15s pkg 54C kdrt 46/?/45/47/37 rpm 2310  state 1  raw (92, 107)
20s pkg 54C kdrt 48/43/45/47/37 rpm ? (the EC stayed busy)
35s pkg 51C kdrt 45/43/45/47/37 rpm 2300  state 1  raw (92, 107)
== load start 55 s epoch 1795113355
60s pkg 70C kdrt 60/50/46/48/40 rpm 3700  state 2  raw (92, 64)
65s pkg 80C kdrt 70/52/46/48/40 rpm 3690  state 1  raw (92, 65)
125s no sample: fan-log: not started, /dev/port needs root
180s pkg 60C kdrt 50/50/46/48/40 rpm 0  state 0  raw (92, 255)
"""
FAN_OUT = """\
=== {} 6 samples, t 0 - 180, 3 incomplete left out
    0s n  3 pkg  51.0 max  52  {} 45.0 {} 43.0 {} 45.0 {} 47.0 {} 37.0  rpm 2290-2310
   60s n  2 pkg  75.0 max  80  {} 65.0 {} 51.0 {} 46.0 {} 48.0 {} 40.0  rpm 3690-3700
  180s n  1 pkg  60.0 max  60  {} 50.0 {} 50.0 {} 46.0 {} 48.0 {} 40.0  rpm 0-0
"""
COLS = ["Time_Of_Day_Seconds", "Busy%", "Bzy_MHz", "PkgTmp", "PkgWatt", "CorWatt", "GFXWatt"]
# t, busy, MHz, tmp, W, the 0x64F word: 2 idle, 3 loaded below a 35 W cap, 4 at it below the ceiling, 1 at it
# 20 MHz under the ceiling, 1 under the ceiling 0.8 W below the cap
ROWS = [(0, "2.10", 1200, 45, "3.20", 0), (5, "1.50", 1100, 46, "3.00", 0), (10, "55.00", 3600, 70, "28.40", 0),
        (15, "80.00", 3600, 78, "33.90", 0), (20, "99.00", 3598, 80, "34.40", 0), (25, "99.00", 3400, 84, "34.90", 0x400),
        (30, "99.00", 3350, 86, "35.00", 0x400), (35, "99.00", 3300, 88, "34.50", 0xC00),
        (40, "99.00", 3549, 97, "35.10", 0x403), (45, "99.00", 3580, 85, "34.80", 0), (50, "99.00", 3400, 80, "34.20", 0)]
WATCH_HEAD = "== pl1-watch limit 35 W, ceiling 3600 MHz, 2026-01-01T00:00:00+00:00 bios 0.0\n"


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + repr(detail)}")


def run(tool, *args, board=None):
    env = {**os.environ, **({"BOARD": board} if board else {})}
    r = subprocess.run([sys.executable, "-B", os.path.join(THERMAL, tool + ".py"), *args],
                       capture_output=True, text=True, env=env)
    return r.returncode, r.stdout, r.stderr


def write(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def watch_log(head, limrsn=True):
    out = head + "== governor powersave, on AC\n" + "\t".join(COLS + ["    LimRsn"] * limrsn) + "\n"
    for t, busy, mhz, tmp, w, bits in ROWS:
        out += "\t".join([f"{1795113300 + t}.000001", busy, str(mhz), str(tmp), w, "20.00", "3.00"]
                         + [f"0x{bits:08x}"] * limrsn) + "\n"
    return out


def refused(what, got, why):
    rc, out, err = got
    check(what, rc == 1 and not out and err.count("\n") == 1 and why in err, got)


def fanlog(tmp, names):
    tool = "fanlog-stat"
    for args in ([], ["-x"], ["log", "--help"]):
        rc, out, err = run(tool, *args)
        check(f"{tool} {' '.join(args) or 'bare'}: usage on stderr, exit 2", rc == 2 and not out and "fanlog-stat <log>" in err, (rc, out))
    own = ["a", "b", "c", "d", "e"]
    log = write(tmp, "fan.txt", FAN_HEAD.format("/".join(own)) + FAN)
    pad = [f"{n} " for n in own]
    check(f"{tool}: per-minute means, three incomplete samples left out and counted, marks skipped",
          run(tool, log) == (0, FAN_OUT.format(log, *pad * 3), ""), run(tool, log))
    check(f"{tool}: sensor names of the log's head need no board file",
          run(tool, log, board="nosuch")[0] == 0, run(tool, log, board="nosuch"))
    bare = write(tmp, "fan-nohead.txt", FAN)
    check(f"{tool}: a log without a head takes the board file's names",
          run(tool, bare) == (0, FAN_OUT.format(bare, *[f"{n} " for n in names] * 3), ""), run(tool, bare))
    refused(f"{tool}: a log without a head and no board file", run(tool, bare, board="nosuch"), "no board file for BOARD=nosuch")
    short = write(tmp, "fan-short.txt", "0s pkg 50C kdrt 44/43 rpm 2290  state 1\n")
    check(f"{tool}: a sample with fewer sensors than names prints the ones it has",
          run(tool, short) == (0, f"=== {short} 1 samples, t 0 - 0, 0 incomplete left out\n"
                               f"    0s n  1 pkg  50.0 max  50  {names[0]}  44.0 {names[1]}  43.0  rpm 2290-2290\n", ""), run(tool, short))
    none = write(tmp, "fan-none.txt", FAN_HEAD.format("/".join(own)) + "10s pkg ?C kdrt 46/43/45/47/37 rpm 2310\n")
    refused(f"{tool}: no complete sample", run(tool, none), f"no complete sample in {none}")
    refused(f"{tool}: a missing second log, nothing printed for the first",
            run(tool, log, os.path.join(tmp, "absent")), "cannot read")


def first(out):
    return out.split("\n", 1)[0]


def pl1stat(tmp, ceiling):
    tool = "pl1-stat"
    for args in ([], ["--limit"], ["--limit", "0", "x"], ["--limit", "w", "x"], ["--limit", "35"], ["x", "--limit", "35"]):
        rc, out, err = run(tool, *args)
        check(f"{tool} {' '.join(args) or 'bare'}: usage on stderr, exit 2", rc == 2 and not out and "pl1-stat [--limit <W>]" in err, (rc, out))
    log = write(tmp, "watts.txt", watch_log(WATCH_HEAD))
    rc, out, err = run(tool, log, board="nosuch")
    check(f"{tool}: limit and ceiling of the log's first line, no board file needed",
          (rc, err) == (0, "") and first(out) == f"{log}: limit 35 W, ceiling 3600 MHz; 11 samples, 9 loaded, 4 at the limit, PL1 bit 4, PL2 bit 1",
          (rc, first(out), err))
    check(f"{tool}: the burst is the loaded samples before the first PL1 one",
          "  first PL1 sample at 25 s; loaded samples before it:\n  burst: 3 samples, busy 78 %, 3599 MHz (min 3598, max 3600)" in out, out)
    check(f"{tool}: the last minute line", out.rstrip("\n").split("\n")[-1].startswith("  min  0: busy ")
          and out.rstrip("\n").endswith("PL1 4/11"), out)

    body = os.path.join(tmp, "pl1-watch")
    with open(body, "w") as f, open(os.path.join(THERMAL, "pl1-watch.sh")) as src:
        f.write(f"set -o nounset\nset -o pipefail\nboard={BOARD}\n" + src.read())
    r = subprocess.run([shutil.which("bash") or "bash", body, "sum", log], capture_output=True, text=True)
    m = re.search(r"^== at the limit .*: (\d+) of (\d+) loaded", r.stdout, re.M)
    check(f"{tool}: loaded and at-the-limit counts equal `pl1-watch sum` on the same log",
          r.returncode == 0 and m and m.groups() == ("4", "9"), (r.returncode, r.stdout, r.stderr))

    rc, out, err = run(tool, "--limit", "36", log)
    check(f"{tool}: --limit goes ahead of the log's own", rc == 0 and first(out).startswith(f"{log}: limit 36 W, ceiling 3600 MHz; 11 samples, 9 loaded, 0 at the limit,"), first(out))
    old = write(tmp, "watts-old.txt", watch_log("== an older log\n"))
    refused(f"{tool}: a log that names no limit, and none given", run(tool, old), "names no limit in its first line; give --limit <W>")
    rc, out, err = run(tool, "--limit", "35", old)
    check(f"{tool}: the ceiling of a log that names none is the board file's",
          rc == 0 and first(out).startswith(f"{old}: limit 35 W, ceiling {ceiling} MHz; 11 samples, 9 loaded, "), first(out))
    refused(f"{tool}: that log and no board file", run(tool, "--limit", "35", old, board="nosuch"), "no board file for BOARD=nosuch")
    plain = write(tmp, "watts-plain.txt", watch_log(WATCH_HEAD, limrsn=False))
    rc, out, err = run(tool, plain)
    check(f"{tool}: a log without the LimRsn column", rc == 0 and first(out).endswith("4 at the limit, LimRsn not logged")
          and "PL1" not in out and "burst" not in out, out)
    empty = write(tmp, "watts-empty.txt", WATCH_HEAD + "\t".join(COLS) + "\n")
    refused(f"{tool}: no samples", run(tool, empty), f"no samples in {empty}")
    refused(f"{tool}: a missing second log, nothing printed for the first", run(tool, log, os.path.join(tmp, "absent")), "cannot read")


def main():
    sys.path.insert(0, os.path.dirname(BOARD))
    import board
    b = board.load(TOOL)
    tmp = tempfile.mkdtemp()
    try:
        fanlog(tmp, b["ec"]["sensors"]["names"])
        pl1stat(tmp, b["cpu"]["allcore_mhz"])
    finally:
        shutil.rmtree(tmp)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
