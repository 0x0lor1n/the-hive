#!/usr/bin/env python3
"""Harness for lib/ecmailbox.py on a fake EC: the gate, every refusal, the restore.

    python3 scripts/tests/test-ecmailbox.py

Reads the board file. Writes a lock file and a fake DMI file in a temp dir it
removes. Opens no device and calls no systemctl.
"""
import contextlib
import fcntl
import io
import os
import sys
import tempfile
import types

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "lib")]
import board  # noqa: E402
import fakeec  # noqa: E402
import ecmailbox as mailbox  # noqa: E402

TOOL = "test-ecmailbox"
B = board.load(TOOL)
EC = B["ec"]
IDX, PEEK, CANARY = EC["mailbox"]["idx"], EC["peek"], EC["canary"]
WORD = 0x118EC8  # any address the canary is not
PROP, PID = 0x1C, 0x612
passed = failed = 0


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def fake(mem=None, **kw):
    mem = {CANARY["va"]: CANARY["value"], WORD: 0x2B231400, **(mem or {})}
    return fakeec.FakeEC(EC, {PEEK["cmd"]: fakeec.memory(PEEK, mem, kw.pop("flip", ())),
                              PROP: fakeec.properties({PID: 0x40})}, **kw)


def run(tmp, body, f, euid=0, dmi=None, lock=True, timer="hold.timer", active=True, stop_rc=0, start_rc=0, peekable=(WORD,)):
    """One session around body(mb). Returns (exit code or None, stdout, stderr, systemctl argvs)."""
    calls = []

    def systemctl(argv, **_):
        calls.append(argv[1:])
        rc = {"is-active": 0 if active else 3, "stop": stop_rc, "start": start_rc}[argv[1]]
        return types.SimpleNamespace(returncode=rc)

    with open(os.path.join(tmp, "dmi"), "w") as d:
        d.write((B["dmi_product"] if dmi is None else dmi) + "\n")
    board.DMI = d.name
    mailbox.Port = lambda: f
    mailbox.os.geteuid = lambda: euid
    mailbox.subprocess.run = systemctl
    out, err, rc = io.StringIO(), io.StringIO(), None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            with mailbox.session(TOOL, B, os.path.join(tmp, "run", "lock") if lock else None,
                                 timer if timer else None, peekable) as mb:
                body(mb)
        except SystemExit as e:
            rc = e.code
            if isinstance(rc, str):
                print(rc, file=sys.stderr)
                rc = 1
    return rc, out.getvalue(), err.getvalue(), calls


def cmds(f):
    return [c for c, _ in f.sent]


def locked(tmp):
    """Whether a second descriptor finds the session's lock taken."""
    fd = os.open(os.path.join(tmp, "run", "lock"), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def main():
    tmp = tempfile.mkdtemp()
    cycle = [["is-active", "--quiet", "hold.timer"], ["stop", "hold.timer"], ["start", "hold.timer"]]
    restore = ("w", IDX, 0)

    f = fake()
    got = {}

    def good(mb):
        got["word"] = mb.peek(WORD)
        got["get"] = mb.command(PROP, [0, PID & 0xFF, PID >> 8, 0, 0, 1, 0], [mailbox.STATUS, 0x18])
        got["set"] = mb.command(PROP, [1, PID & 0xFF, PID >> 8, 0, 0, 1, 0x55], [mailbox.STATUS, 0x18])
        try:
            fcntl.flock(os.open(os.path.join(tmp, "run", "lock"), os.O_RDWR), fcntl.LOCK_EX | fcntl.LOCK_NB)
            got["locked"] = False
        except BlockingIOError:
            got["locked"] = True

    rc, out, err, calls = run(tmp, good, f)
    check("good run: no exit, nothing on stdout", rc is None and not out, (rc, out))
    check("good run: canary twice, the word twice, two property commands",
          cmds(f) == [PEEK["cmd"]] * 4 + [PROP] * 2, cmds(f))
    check("good run: replies", got == {"word": 0x2B231400, "get": [0, 0x40], "set": [0, 0x55], "locked": True}, got)
    check("good run: last port access puts the index at 0", f.trace[-1] == restore, f.trace[-1])
    check("good run: timer stopped, started again, said on stderr",
          calls == cycle and err == "hold.timer: started again\n", (calls, err))

    f = fake()
    rc, out, err, calls = run(tmp, lambda mb: None, f, euid=1000)
    check("not root: not started, no port access, no systemctl",
          rc == 1 and err.startswith(f"{TOOL}: not started, /dev/port needs root") and not f.trace and not calls, (rc, err))

    f = fake()
    rc, out, err, calls = run(tmp, lambda mb: None, f, dmi="Latitude 5580")
    check("another machine: not started, no port access, no systemctl",
          rc == 1 and err.startswith(f"{TOOL}: not started, this machine is 'Latitude 5580'")
          and not f.trace and not calls, (rc, err))

    f = fake()
    rc, out, err, calls = run(tmp, lambda mb: None, f, stop_rc=5)
    check("timer does not stop: not started, no port access, no start",
          rc == 1 and err.startswith(f"{TOOL}: not started, systemctl stop hold.timer failed")
          and not f.trace and calls == cycle[:2], (rc, err, calls))

    ran = []
    f = fake({CANARY["va"]: 0xDEAD})
    rc, out, err, calls = run(tmp, ran.append, f)
    check("wrong canary: STOPPED last, body never ran, only the canary peeked",
          rc == 1 and out.splitlines()[-1].startswith(f"{TOOL}: STOPPED: canary {CANARY['va']:#x} = 0x0000dead")
          and not ran and len(f.sent) == 2, (rc, out))
    check("wrong canary: index at 0, timer started again",
          f.trace[-1] == restore and calls == cycle and "; mailbox index back at 0" in out, (f.trace[-1], calls))

    f = fake(smi=0x13)
    rc, out, err, calls = run(tmp, ran.append, f)
    check("arguments rewritten under the tool: STOPPED, no command triggered",
          rc == 1 and "mailbox arguments changed before cmd 0xf0; nothing sent" in out and not f.sent
          and f.trace[-1] == restore and calls == cycle, (rc, out, f.sent))

    f = fake(never=True)
    mailbox.BUSY_S, keep = 0.05, mailbox.BUSY_S
    rc, out, err, calls = run(tmp, ran.append, f)
    mailbox.BUSY_S = keep
    check("EC never ready: STOPPED after one command, index at 0, timer started again",
          rc == 1 and "cmd 0xf0: EC busy after 0.05 s" in out and len(f.sent) == 1
          and f.trace[-1] == restore and calls == cycle, (rc, out, len(f.sent)))

    f = fake(busy=3)
    rc, out, err, calls = run(tmp, lambda mb: got.update(busy=mb.peek(WORD)), f)
    check("EC busy for three polls: the run completes", rc is None and got["busy"] == 0x2B231400, (rc, out))

    f = fake(flip=(WORD,))
    rc, out, err, calls = run(tmp, lambda mb: mb.peek(WORD), f)
    check("a word that reads differently twice: STOPPED",
          rc == 1 and f"{WORD:#x}: 0x2b231401 then 0x2b231400" in out and f.trace[-1] == restore, (rc, out))

    f = fake({0x400F3694: 1})
    rc, out, err, calls = run(tmp, lambda mb: mb.peek(0x400F3694), f)
    check("an address off the tool's list: STOPPED, never sent",
          rc == 1 and "0x400f3694 is not in the tool's address list" in out and len(f.sent) == 2, (rc, out, f.sent))

    f = fake({0x2000000: 1})
    rc, out, err, calls = run(tmp, lambda mb: mb.peek(0x2000000), f, peekable=(0x2000000,))
    check("a listed address past the 24-bit offset: STOPPED, never sent",
          rc == 1 and "0x2000000 is outside the peek's 24-bit offset" in out and len(f.sent) == 2, (rc, out, f.sent))

    def interrupted(mb):
        mb.peek(WORD)
        raise KeyboardInterrupt

    f = fake()
    try:
        rc, out, err, calls = run(tmp, interrupted, f)
        rc = "returned"
    except KeyboardInterrupt:
        rc = "raised"
    check("Ctrl-C inside the run: index at 0, timer started again, the interrupt passes on",
          rc == "raised" and f.trace[-1] == restore, (rc, f.trace[-1]))

    def refuses(mb):
        mb.peek(WORD)
        sys.exit("tool: STOPPED: its own reason")

    f = fake()
    rc, out, err, calls = run(tmp, refuses, f)
    check("the tool exits inside the run: index at 0, timer started again, its line is the last",
          rc == 1 and f.trace[-1] == restore and calls == cycle and not out
          and err == "hold.timer: started again\ntool: STOPPED: its own reason\n", (rc, out, err, calls))

    f = fake()
    rc, out, err, calls = run(tmp, lambda mb: None, f, active=False)
    check("timer inactive before: stopped, not started",
          rc is None and calls == cycle[:2] and not out
          and err == "hold.timer: was not active, left stopped\n", (calls, out, err))

    f = fake()
    rc, out, err, calls = run(tmp, lambda mb: None, f, start_rc=1)
    check("timer does not start again: STOPPED says it is left stopped, exit 1",
          rc == 1 and calls == cycle and f.trace[-1] == restore
          and out == f"{TOOL}: STOPPED: hold.timer could not be started again, it is left stopped"
                     "; mailbox index back at 0\n", (rc, out, err))

    f = fake({CANARY["va"]: 0xDEAD})
    rc, out, err, calls = run(tmp, lambda mb: None, f, start_rc=1)
    check("wrong canary and the timer does not start again: STOPPED names both",
          rc == 1 and f"canary {CANARY['va']:#x}" in out
          and "; hold.timer could not be started again, it is left stopped; mailbox index back at 0" in out,
          (rc, out, err))

    f = fake()
    seen = []

    def waits(mb):
        mb.peek(WORD)
        with mb.released():
            seen.append((f.trace[-1], locked(tmp)))
        seen.append(locked(tmp))
        mb.peek(WORD)

    rc, out, err, calls = run(tmp, waits, f)
    check("released: index at 0 and the lock free for the wait, held again after it, the run goes on",
          rc is None and seen == [(restore, False), True] and cmds(f) == [PEEK["cmd"]] * 6, (rc, seen, cmds(f)))

    f = fake()
    os.remove(os.path.join(tmp, "run", "lock"))
    rc, out, err, calls = run(tmp, lambda mb: None, f, lock=False, timer=None)
    check("no lock, no timer: no systemctl, no lock file, no output",
          rc is None and not calls and not out and not err and not os.path.exists(os.path.join(tmp, "run", "lock")), (calls, out))

    def waits_unlocked(mb):
        with mb.released():
            seen.append(f.trace[-1])

    f = fake()
    rc, out, err, calls = run(tmp, waits_unlocked, f, lock=False, timer=None)
    check("released with no lock given: index at 0 for the wait, no lock file",
          rc is None and seen[-1] == restore and not os.path.exists(os.path.join(tmp, "run", "lock")), (rc, seen[-1]))

    check("options: both, in either order",
          mailbox.options("", ["--timer", "t", "--lock", "/l", "set", "1"]) == ("/l", "t", ["set", "1"]))
    check("options: none", mailbox.options("", ["rpm"]) == (None, None, ["rpm"]))
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            mailbox.options("usage", ["--lock"])
        rc = None
    except SystemExit as e:
        rc = e.code
    check("options: a flag with no value is a usage error", rc == 2, rc)

    for name in ("dmi", os.path.join("run", "lock")):
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(tmp, name))
    with contextlib.suppress(OSError):
        os.rmdir(os.path.join(tmp, "run"))
    os.rmdir(tmp)
    print(f"{TOOL}: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
