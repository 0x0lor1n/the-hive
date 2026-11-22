#!/usr/bin/env python3
"""The manifest: scripts/tools.toml, one row per command and probe, checked against the tree.

    manifest.py check [<command> ..]   the rows, the tree, README.md's Tools table and the
                                       harness list of selftest.sh against each other; with
                                       the names of the devshell's commands also the command
                                       rows against them, and every tool run with no argument
    manifest.py table                  the Tools table on stdout
    manifest.py readme                 the table written into README.md between its two markers

Reads tools.toml, the tree, README.md and selftest.sh. `readme` writes README.md.
`check` with names runs each command from PATH and each probe by path, bare.
The last line of check is "manifest: OK ..." or "manifest: STOPPED: ...".
"""
import os
import re
import shutil
import subprocess
import sys
import tomllib

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
import board  # noqa: E402

TOOL = "manifest"
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BEGIN = "<!-- tools: written by `python3 scripts/lib/manifest.py readme` from tools.toml -->"
END = "<!-- /tools -->"
NEED = {"name": str, "class": str, "path": str, "reads": str, "writes": str, "root": bool, "runs_on": str}
MAY = {"rootless": list, "state": str, "harness": str, "last_run": str}
BARE_S = 30
passed = failed = 0


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def text(*path):
    with open(os.path.join(ROOT, *path)) as f:
        return f.read()


def load():
    try:
        with open(os.path.join(ROOT, "tools.toml"), "rb") as f:
            m = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        sys.exit(f"{TOOL}: not started, tools.toml: {e}")
    if not isinstance(m.get("tool"), list) or not isinstance(m.get("modules"), list):
        sys.exit(f"{TOOL}: not started, tools.toml has no [[tool]] rows or no modules list")
    return m


def table(rows):
    out = ["| tool | class | runs on | root | reads | writes | last run |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        tool = r.get("name") if r.get("class") == "command" else r.get("path")
        on = str(r.get("runs_on")) + (f"; {r['state']}" if "state" in r else "")
        root = "yes" if r.get("root") else "no"
        if r.get("rootless"):
            root += " (" + ", ".join(f"`{m}`" for m in r["rootless"]) + ": no)"
        out.append(f"| `{tool}` | {r.get('class')} | {on} | {root} | {r.get('reads')} | {r.get('writes')} "
                   f"| {r.get('last_run', '-')} |")
    return "\n".join(out) + "\n"


def split_readme():
    """(text up to and with the begin marker, the table, text from the end marker on), or None."""
    s = text("README.md")
    if s.count(BEGIN + "\n") != 1 or s.count("\n" + END + "\n") != 1:
        return None
    head, rest = s.split(BEGIN + "\n")
    body, tail = rest.split("\n" + END + "\n")
    return head + BEGIN + "\n", body.strip("\n") + "\n", "\n" + END + "\n" + tail


def row_faults(r):
    """What is wrong with one row by itself; an empty list for a good one."""
    bad = [f"no {k}" for k in NEED if k not in r]
    bad += [f"{k} is not a {t.__name__}" for k, t in {**NEED, **MAY}.items() if k in r and not isinstance(r[k], t)]
    bad += [f"unknown key {k}" for k in r if k not in NEED and k not in MAY]
    if bad:
        return bad
    if r["class"] not in ("command", "probe"):
        bad.append(f"class {r['class']}")
    if r["runs_on"] not in ("files", "board", "any"):
        bad.append(f"runs_on {r['runs_on']}")
    if not os.path.isfile(os.path.join(ROOT, r["path"])):
        bad.append(f"no file {r['path']}")
    if os.path.splitext(os.path.basename(r["path"]))[0] != r["name"]:
        bad.append(f"name is not the file name of {r['path']}")
    if r.get("rootless") and not r["root"]:
        bad.append("rootless modes on a tool that needs no root")
    if ("last_run" in r) != (r["runs_on"] != "files"):
        bad.append("last_run goes with runs_on board or any, and only with those")
    wants = r["class"] == "command" and r["path"] != "selftest.sh" or r["class"] == "probe" and not r["path"].startswith("ec/re/")
    if wants and "harness" not in r:
        bad.append("no harness")
    h = r.get("harness")
    if h and not any(os.path.isfile(os.path.join(ROOT, "tests", h + e)) for e in (".py", ".sh")):
        bad.append(f"no tests/{h}.py or .sh")
    bad += [f"a | or a line break in {k}" for k, v in r.items() if isinstance(v, str) and re.search(r"[|\n]", v)]
    return bad


def tree():
    """Every script outside lib/ and tests/, as paths below scripts/."""
    out = set()
    for d, dirs, files in os.walk(ROOT):
        rel = os.path.relpath(d, ROOT)
        if rel == ".":
            dirs[:] = [x for x in dirs if x not in ("lib", "tests", "boards")]
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        out |= {os.path.normpath(os.path.join(rel, f)) for f in files if f.endswith((".py", ".sh"))}
    return out


def bare(r):
    """Run one tool with no argument; what is wrong with the result, or None."""
    exe = shutil.which(r["name"]) if r["class"] == "command" else None
    if r["class"] == "command" and not exe:
        return "not on PATH"
    argv = [exe] if exe else [sys.executable, "-B", os.path.join(ROOT, r["path"])]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=BARE_S)
    except subprocess.TimeoutExpired:
        return f"still running after {BARE_S} s"
    if p.returncode != 2 or p.stdout or not p.stderr.strip():
        return f"exit {p.returncode}, {len(p.stdout)} bytes on stdout, {len(p.stderr)} on stderr"
    return None


def run_check(names):
    m = load()
    rows = m["tool"]
    good = []
    for i, r in enumerate(rows):
        bad = row_faults(r) if isinstance(r, dict) else ["not a table"]
        check(f"row {r.get('name', i) if isinstance(r, dict) else i}", not bad, "; ".join(bad))
        if not bad:
            good.append(r)
    for key in ("name", "path"):
        seen = [r[key] for r in good]
        twice = sorted({v for v in seen if seen.count(v) > 1})
        check(f"no {key} in two rows", not twice, twice)
    have, listed = tree(), {r["path"] for r in good} | set(m["modules"])
    check("every script outside lib/ and tests/ has a row or is in modules", not have - listed, sorted(have - listed))
    check("every modules entry is a script", not set(m["modules"]) - have, sorted(set(m["modules"]) - have))
    check("no script is a row and a module", not {r["path"] for r in good} & set(m["modules"]),
          sorted({r["path"] for r in good} & set(m["modules"])))
    tests = {os.path.splitext(f)[0] for f in os.listdir(os.path.join(ROOT, "tests")) if re.match(r"test-.*\.(py|sh)$", f)}
    ran = set(re.findall(r"^\s*one (\S+) ", text("selftest.sh"), re.M))
    check("selftest runs every harness under tests/", not tests - ran, sorted(tests - ran))
    parts = split_readme()
    check("README.md has the two table markers", parts)
    if parts:
        check("README.md's Tools table is the manifest's", parts[1] == table(rows), "run manifest.py readme")
    if names:
        cmds = {r["name"] for r in good if r["class"] == "command"}
        check("the command rows are the devshell's commands", cmds == set(names),
              f"rows only: {sorted(cmds - set(names))}, devshell only: {sorted(set(names) - cmds)}")
        for r in good:
            why = bare(r)
            check(f"{r['name']} bare: usage on stderr, exit 2", not why, why)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


def main():
    a = sys.argv[1:]
    if a[:1] == ["check"] and not any(x.startswith("-") for x in a):
        run_check(a[1:])
    if a == ["table"]:
        sys.stdout.write(table(load()["tool"]))
    elif a == ["readme"]:
        rows = load()["tool"]
        parts = split_readme()
        if not parts:
            sys.exit(f"{TOOL}: not started, README.md does not have each of the two table markers once")
        if not os.access(os.path.join(ROOT, "README.md"), os.W_OK):
            sys.exit(f"{TOOL}: not started, README.md is not writable")
        with open(os.path.join(ROOT, "README.md"), "w") as f:
            f.write(parts[0] + table(rows) + parts[2])
        print(f"{TOOL}: OK {len(rows)} rows written into README.md")
    else:
        board.usage(__doc__)


if __name__ == "__main__":
    main()
