#!/usr/bin/env python3
"""Harness for the board's coreboot EC code on port models: the eSPI SMI handler, the charge-hold SMI
service, the dock USB property set at boot.

    python3 scripts/tests/test-coreboot-ec.py [board dir]

Compiles ec.c, smihandler.c and ec_enable_dock_usb() of ramstage.c for this host against
tests/portmodel/ (stub headers, one model per entry point) and runs them. The board dir defaults to
the checkout's coreboot/src/mainboard/<board>. Reads those four files and the board file. Writes a
temp dir it removes. Runs the host C compiler; opens no device.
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
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import board  # noqa: E402

TOOL = "test-coreboot-ec"
MODELS = os.path.join(HERE, "portmodel")
BOARD = board.load(TOOL)
IDX, DATA = BOARD["ec"]["mailbox"]["idx"], BOARD["ec"]["mailbox"]["data"]
GPE_CNTL = 0x1842      # ACPI base 0x1800 + GPE_CNTL, as the stub headers have them
GET_EVENT = 0x04
POLL_CAP = 100000      # ec_mailbox_cmd()'s bound on the busy poll
# The OS side (the charge-hold tool) is built against these; a change here is a change there.
APMC, GET, ON, OFF, DAY = 0x5A, 0xC0, 0xC1, 0xC2, 0xC8
RES_OFF, RES_ON, RES_TIMEOUT, RES_ERROR = 0x00, 0x01, 0xE0, 0xE1
INDEX = 0x2A           # what the models leave in the index latch before a handler runs
passed = failed = 0


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def build(cc, tmp, name, src, sources):
    out = os.path.join(tmp, name)
    r = subprocess.run([cc, "-std=gnu11", "-Wall", "-I", os.path.join(MODELS, "stub"), "-I", src, "-I", tmp,
                        "-o", out, os.path.join(MODELS, name + ".c"), *(os.path.join(src, s) for s in sources)],
                       capture_output=True, text=True)
    check(f"{name}: the model and {', '.join(sources) or 'the cut function'} compile", r.returncode == 0,
          r.stderr[-600:])
    return out if r.returncode == 0 else None


def run(exe, *args):
    r = subprocess.run([exe, *(str(a) for a in args)], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.splitlines()


def cut_dock_fn(src, tmp):
    """ramstage.c pulls in the whole SoC; the model gets the one function and its PID."""
    with open(os.path.join(src, "ramstage.c")) as f:
        text = f.read()
    pid = re.search(r"^#define PID_DOCK_USB\b.*$", text, re.M)
    fn = re.search(r"^static void ec_enable_dock_usb\(void\)\n\{\n.*?^\}\n", text, re.M | re.S)
    check("dock: ramstage.c has PID_DOCK_USB and ec_enable_dock_usb()", pid and fn)
    if not (pid and fn):
        return False
    with open(os.path.join(tmp, "dock-fn.inc"), "w") as f:
        f.write(pid.group(0) + "\n" + fn.group(0))
    return True


def test_espi(exe):
    def c(v):
        return f"{v:#x}" if v else "0"  # as printf's %#x

    def want(index, polls, reply=True):
        return ([f"r {IDX:#x} {c(index)}", f"w {IDX:#x} 0", f"w {DATA:#x} {GET_EVENT:#x}", f"polls {polls}"]
                + [f"w {IDX:#x} 0x11", f"r {DATA:#x} 0xe7"] * reply
                + [f"w {IDX:#x} {c(index)}", f"r {GPE_CNTL:#x} 0", f"w {GPE_CNTL:#x} 0x2", f"index {c(index)}"])

    rc, out = run(exe, 3, INDEX)
    check("espi, EC busy for three polls: index read first, the command, four polls, the reply read, "
          "the index put back, then SWGPE", rc == 0 and out == want(INDEX, 4), out)
    rc, out = run(exe, 0, 0)
    check("espi, EC idle at once, index 0 on entry: one poll, index left 0", rc == 0 and out == want(0, 1), out)
    rc, out = run(exe, -1, INDEX)
    check(f"espi, EC never idle: {POLL_CAP} polls, the timeout line, no reply read, the index put back, SWGPE set",
          rc == 0 and out == [f"printk: EC: mailbox cmd {GET_EVENT:#x} timed out"] + want(INDEX, POLL_CAP, False),
          out[:12])


def test_apmc(exe):
    def calls(out):
        return [dict(zip(w[::2], (int(x, 0) for x in w[1::2])))
                for w in (ln.split() for ln in out if ln.startswith("request "))]

    def lines(out, prefix):
        return [ln for ln in out if ln.startswith(prefix)]

    reqs = [GET, ON, GET, DAY, DAY + 6, OFF, DAY + 7]
    rc, out = run(exe, 0, APMC, *reqs)
    c = calls(out)
    check("apmc: every request handled, the index put back each time, no port but the mailbox and APM_STS",
          rc == 0 and len(c) == len(reqs) and all(x["handled"] == 1 and x["index"] == INDEX for x in c)
          and out[-1] == "stray 0", out)
    if len(c) != len(reqs):
        return
    check("apmc get / on / get / off: results off, on, on, on; one command each, a set for on and off only",
          [x["result"] for x in c[:3] + c[5:6]] == [RES_OFF, RES_ON, RES_ON, RES_ON]
          and [(x["cmds"], x["sets"], x["enable"]) for x in c[:3] + c[5:6]] == [(1, 0, 0), (1, 1, 1), (1, 0, 1), (1, 1, 0)]
          and lines(out, "set 0x4ea") == ["set 0x4ea len 1: 01", "set 0x4ea len 1: 00"], out)
    check("apmc day 0 and day 6: a get then a set of 00 00 5f with the slot's own byte 3; the other slots as they were",
          [(x["result"], x["cmds"], x["sets"]) for x in c[3:5]] == [(RES_ON, 2, 1)] * 2
          and lines(out, "set 0x4e") + lines(out, "set 0x4f") == ["set 0x4ea len 1: 01", "set 0x4ee len 4: 00 00 5f a0",
                                                                    "set 0x4ea len 1: 00", "set 0x4f4 len 4: 00 00 5f a6"]
          and lines(out, "slot ") == ["slot 0: 00 00 5f a0"] + [f"slot {d}: {0x18 + d:02x} 44 3c {0xa0 + d:02x}"
                                                                 for d in range(1, 6)] + ["slot 6: 00 00 5f a6"], out)
    check("apmc, a request byte past the seven days: echoed, no command",
          (c[6]["result"], c[6]["cmds"]) == (DAY + 7, 0), c[6])

    rc, out = run(exe, 0, APMC + 1, ON)
    c = calls(out)
    check("apmc, another APMC value: not handled, APM_STS and the mailbox untouched",
          rc == 0 and [(x["handled"], x["result"], x["cmds"], x["index"]) for x in c] == [(0, ON, 0, INDEX)]
          and out[-1] == "stray 0", out)

    rc, out = run(exe, 5, APMC, GET, ON, DAY)
    c = calls(out)
    check("apmc, the EC answers status 5: the error result, one command per request, no set, index put back",
          rc == 0 and [(x["result"], x["cmds"], x["sets"], x["index"]) for x in c] == [(RES_ERROR, 1, 0, INDEX)] * 3,
          out)
    rc, out = run(exe, -1, APMC, GET, DAY)
    c = calls(out)
    check("apmc, the EC never idle: the timeout result, one command per request, index put back",
          rc == 0 and [(x["result"], x["cmds"], x["sets"], x["index"]) for x in c] == [(RES_TIMEOUT, 1, 0, INDEX)] * 2,
          out)


def test_dock(exe):
    pre = "printk: EC: dock cfg 0x612 "
    for name, args, want in (
            ("the property reads 0: get, set, get, then the full reset",
             (0, 0, 1), [pre + "= 0", pre + "= 1, full reset", "reset 1 cmds 3 sets 1 value 1"]),
            ("the property reads 1: one get, no set, no reset",
             (1, 0, 1), [pre + "= 1", "reset 0 cmds 1 sets 0 value 1"]),
            ("the EC ignores the set: `not set`, no reset",
             (0, 0, 0), [pre + "= 0", pre + "not set", "reset 0 cmds 3 sets 1 value 0"]),
            ("the EC answers status 5: `not readable`, no set, no reset",
             (0, 5, 1), [pre + "not readable", "reset 0 cmds 1 sets 0 value 0"])):
        rc, out = run(exe, *args)
        check("dock, " + name, rc == 0 and out == want, out)


def main():
    if len(sys.argv) > 2:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    src = sys.argv[1] if len(sys.argv) == 2 else os.path.join(HERE, "..", "..", "coreboot", "src", "mainboard",
                                                              BOARD["mainboard"])
    for f in ("ec.c", "ec.h", "smihandler.c", "ramstage.c"):
        if not os.path.isfile(os.path.join(src, f)):
            sys.exit(f"{TOOL}: not started, no {f} in {src}")
    cc = shutil.which("cc")
    if not cc:
        sys.exit(f"{TOOL}: not started, no cc on PATH")
    with tempfile.TemporaryDirectory() as tmp:
        for name, sources, test in (("espi", ["smihandler.c", "ec.c"], test_espi),
                                    ("apmc", ["smihandler.c", "ec.c"], test_apmc),
                                    ("dock", ["ec.c"], test_dock)):
            if name == "dock" and not cut_dock_fn(src, tmp):
                continue
            exe = build(cc, tmp, name, src, sources)
            if exe:
                test(exe)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
