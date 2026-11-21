#!/usr/bin/env python3
"""Per-minute means of fan logs: package, each EC sensor, the rpm range.

    fanlog-stat <log>..

Takes the sample lines of `fan-log` and `load-run` logs. A sample with a `?`
in it is left out and counted in the log's first line. Sensor names come from
the log's head, else from the board file.

Reads the logs and the board file. Writes nothing.
"""
import os
import re
import sys

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import board  # noqa: E402

TOOL = "fanlog-stat"
WINDOW_S = 60
SAMPLE = re.compile(r"^(\d+)s pkg (\S+)C kdrt (\S+) rpm (\S+)")


def read(path):
    """(sensor names or None, complete samples as (t, pkg, [sensors], rpm), count of incomplete ones)."""
    names, rows, partial = None, [], 0
    with open(path) as f:
        for ln in f:
            if ln.startswith("== ") and " sensors " in ln:
                names = ln.split(" sensors ")[1].split()[0].split("/")
            m = SAMPLE.match(ln)
            if not m:
                continue
            t, pkg, kdrt, rpm = m.groups()
            vals = [pkg, *kdrt.split("/"), rpm]
            if all(v.isdigit() for v in vals):
                rows.append((int(t), int(pkg), [int(v) for v in kdrt.split("/")], int(rpm)))
            else:
                partial += 1
    return names, rows, partial


def main():
    a = sys.argv[1:]
    if not a or any(p.startswith("-") for p in a):
        board.usage(__doc__)
    logs = []
    for path in a:
        try:
            names, rows, partial = read(path)
        except OSError as e:
            sys.exit(f"{TOOL}: not started, cannot read {path}: {e.strerror}")
        if not rows:
            sys.exit(f"{TOOL}: not started, no complete sample in {path}")
        logs.append((path, names or board.load(TOOL)["ec"]["sensors"]["names"], rows, partial))
    for path, names, rows, partial in logs:
        print(f"=== {path} {len(rows)} samples, t {rows[0][0]} - {rows[-1][0]}, {partial} incomplete left out")
        for b in range(rows[0][0] // WINDOW_S, rows[-1][0] // WINDOW_S + 1):
            s = [r for r in rows if b * WINDOW_S <= r[0] < (b + 1) * WINDOW_S]
            if not s:
                continue
            pkg, rpm = [r[1] for r in s], [r[3] for r in s]
            # zip stops at the shorter: a log from a board with another sensor count still prints.
            sensors = " ".join(f"{name} {sum(r[2][i] for r in s) / len(s):5.1f}"
                               for i, name in zip(range(len(s[0][2])), names))
            print(f"{b * WINDOW_S:5}s n{len(s):3} pkg {sum(pkg) / len(s):5.1f} max {max(pkg):3}  {sensors}  "
                  f"rpm {min(rpm)}-{max(rpm)}")


if __name__ == "__main__":
    main()
