#!/usr/bin/env python3
"""The EC host mailbox on the live board: one gated, serialised session per run.

Ports, the peek command and the canary come from the board file. Index 0 is
the command register, arguments start at index 0x12, a property command
leaves its status at index 0x11. Indices past a command's own arguments keep
what the previous command left there.

Imported by the live tools; no command line. Reads the DMI product name and
/dev/port. Writes the mailbox; stops the unit given as timer for the run and
starts it again if it was active, with one line on stderr saying which. The
lock is held for the run, except inside `released()`.
"""
import contextlib
import fcntl
import os
import subprocess
import sys
import time

import board

CMD, STATUS, ARGS = 0, 0x11, 0x12
BUSY_S = 5.0


class Stopped(Exception):
    """A failure after the session began; the session restores, then reports it."""


class Port:
    def __init__(self):
        self.fd = os.open("/dev/port", os.O_RDWR)

    def wr(self, p, v):
        os.pwrite(self.fd, bytes([v]), p)

    def rd(self, p):
        return os.pread(self.fd, 1, p)[0]


class Mailbox:
    def __init__(self, ec, port, peekable=(), lock=None):
        self.ec, self.port, self.lock = ec, port, lock
        self.idx, self.data = ec["mailbox"]["idx"], ec["mailbox"]["data"]
        # The peek has no bound in the EC, so the addresses are a closed list.
        self.peekable = {ec["canary"]["va"], *peekable}

    def wr(self, i, v):
        self.port.wr(self.idx, i)
        self.port.wr(self.data, v)

    def rd(self, i):
        self.port.wr(self.idx, i)
        return self.port.rd(self.data)

    def command(self, cmd, args, reply, busy_s=None):
        """Arguments at 0x12.., trigger, wait for the command register to clear; returns the bytes at the reply indices."""
        args, busy_s = list(args), busy_s or BUSY_S
        for n, v in enumerate(args):
            self.wr(ARGS + n, v)
        # An eSPI SMI (the EC's event fetch) rewrites 0x11..0x1A; never trigger with foreign arguments.
        if [self.rd(ARGS + n) for n in range(len(args))] != args:
            raise Stopped(f"mailbox arguments changed before cmd {cmd:#04x}; nothing sent, run again")
        t0 = time.monotonic()
        self.port.wr(self.idx, CMD)
        self.port.wr(self.data, cmd)
        while time.monotonic() - t0 < busy_s:
            self.port.wr(self.idx, CMD)
            if self.port.rd(self.data) == 0:
                return [self.rd(i) for i in reply]
        raise Stopped(f"cmd {cmd:#04x}: EC busy after {busy_s:g} s")

    def peek_once(self, va):
        p = self.ec["peek"]
        off = va - p["base"]
        if not 0 <= off < 1 << 24:
            raise Stopped(f"{va:#x} is outside the peek's 24-bit offset from {p['base']:#x}; nothing sent")
        r = self.command(p["cmd"], [p["sub"], off & 0xFF, off >> 8 & 0xFF, off >> 16], range(ARGS, ARGS + 4))
        return int.from_bytes(bytes(r), "little")

    def peek(self, va):
        """u32 at va. Two reads that must agree: the reply sits where an event fetch writes."""
        if va not in self.peekable:
            raise Stopped(f"{va:#x} is not in the tool's address list; nothing sent")
        a, b = self.peek_once(va), self.peek_once(va)
        if a != b:
            raise Stopped(f"{va:#x}: {a:#010x} then {b:#010x}; reply or value changed, run again")
        return a

    def gate(self):
        c = self.ec["canary"]
        got = self.peek(c["va"])
        if got != c["value"]:
            raise Stopped(f"canary {c['va']:#x} = {got:#010x}, expected {c['value']:#010x}: "
                          "this EC does not answer the peek the board file has; nothing more sent")

    @contextlib.contextmanager
    def released(self):
        """Index back at 0 and the lock given up for the body: the wait between two samples of a logger."""
        self.port.wr(self.idx, CMD)
        if self.lock:
            fcntl.flock(self.lock, fcntl.LOCK_UN)
        try:
            yield
        finally:
            if self.lock:
                fcntl.flock(self.lock, fcntl.LOCK_EX)


def options(doc, argv):
    """Strip the leading `--lock <file>` / `--timer <unit>` every live tool takes; returns (lock, timer, rest)."""
    opt = {"--lock": None, "--timer": None}
    while argv and argv[0] in opt:
        if len(argv) < 2:
            board.usage(doc)
        opt[argv[0]], argv = argv[1], argv[2:]
    return opt["--lock"], opt["--timer"], argv


@contextlib.contextmanager
def held(lock):
    if not lock:
        yield None
        return
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    with open(lock, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f


@contextlib.contextmanager
def session(tool, b, lock=None, timer=None, peekable=()):
    """Yields a Mailbox once root, the DMI product and the canary are checked.

    lock   a file another user of the mailbox flocks; held for the run
    timer  a systemd unit that uses the mailbox on its own; stopped for the run
    """
    if os.geteuid():
        sys.exit(f"{tool}: not started, /dev/port needs root; run it under sudo --preserve-env=BOARD,WINTERMUTE_ROOT")
    board.dmi_ok(tool, b)
    was_active = False
    if timer:
        was_active = subprocess.run(["systemctl", "is-active", "--quiet", timer]).returncode == 0
        if subprocess.run(["systemctl", "stop", timer]).returncode:
            sys.exit(f"{tool}: not started, systemctl stop {timer} failed")
    why, idle, left = None, "", None
    try:
        with held(lock) as locked:
            mb = Mailbox(b["ec"], Port(), peekable, locked)
            try:
                mb.gate()
                yield mb
            finally:
                mb.port.wr(mb.idx, CMD)
                idle = "; mailbox index back at 0"
    except (Stopped, OSError) as e:
        why = e
    finally:
        if timer:
            note = "was not active, left stopped"
            if was_active:
                note = "started again"
                if subprocess.run(["systemctl", "start", timer]).returncode:
                    note = left = "could not be started again, it is left stopped"
            print(f"{timer}: {note}", file=sys.stderr)
    if why or left:
        said = "; ".join(str(x) for x in (why, left and f"{timer} {left}") if x)
        print(f"{tool}: STOPPED: {said}{idle}", flush=True)
        sys.exit(1)
