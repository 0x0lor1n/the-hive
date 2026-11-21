"""A model of the EC host mailbox for the harnesses: an index / data port pair that records every access."""


class FakeEC:
    """wr(port, value) / rd(port) with the signatures of lib/ecmailbox.py's Port.

    handlers  {command byte: fn(mb)}; fn takes its arguments from the mailbox list and leaves its reply there.
              A command with no handler is an AssertionError: the test did not expect it.
    busy      polls of the command register that still read non-zero after a command
    never     the command register never clears: True for every command, or the command bytes it holds for
    smi       mailbox index whose next write is replaced, as the EC's event fetch does between write and trigger
    """

    def __init__(self, ec, handlers, busy=0, never=False, smi=None):
        self.idx, self.data = ec["mailbox"]["idx"], ec["mailbox"]["data"]
        self.handlers, self.busy, self.never, self.smi = handlers, busy, never, smi
        self.mb = [0] * 0x100
        self.i = self.pending = 0
        self.stuck = False
        self.trace = []  # ("w", port, value) / ("r", port)
        self.sent = []   # (command, the mailbox 0x12..0x19 it was triggered with)

    def wr(self, port, v):
        self.trace.append(("w", port, v))
        if port == self.idx:
            self.i = v
            return
        assert port == self.data, hex(port)
        if self.i:
            self.mb[self.i] = v ^ 0xFF if self.i == self.smi else v
            return
        assert v in self.handlers, f"unexpected command {v:#04x}"
        self.sent.append((v, self.mb[0x12:0x1A]))
        self.mb[0] = v
        self.stuck = self.never is True or bool(self.never) and v in self.never
        if not self.stuck:
            self.handlers[v](self.mb)
            self.pending = self.busy

    def rd(self, port):
        self.trace.append(("r", port))
        assert port == self.data, hex(port)
        if self.i:
            return self.mb[self.i]
        if self.stuck:
            return self.mb[0]
        if self.pending:
            self.pending -= 1
            return self.mb[0]
        return 0


def memory(peek, mem, flip=()):
    """Handler of the board file's peek command over {va: u32}; an address in flip alternates between two values."""
    calls = {}

    def handler(mb):
        assert mb[0x12] == peek["sub"], mb[0x12]
        va = peek["base"] + (mb[0x13] | mb[0x14] << 8 | mb[0x15] << 16)
        assert va in mem, f"peek of {va:#x}"
        calls[va] = calls.get(va, 0) + 1
        mb[0x12:0x16] = (mem[va] ^ (va in flip and calls[va] % 2)).to_bytes(4, "little")

    return handler


def properties(store):
    """Handler of the property command over {pid: byte}: op at 0x12, PID at 0x13..0x16, data at 0x18, status at 0x11."""

    def handler(mb):
        pid = int.from_bytes(bytes(mb[0x13:0x17]), "little")
        if pid not in store:
            mb[0x11] = 1
            return
        if mb[0x12] == 1:
            store[pid] = mb[0x18]
        mb[0x18] = store[pid]
        mb[0x11] = 0

    return handler


def fan(f, st, refuse=False, deaf=False):
    """Handlers of the fan block, the loop switch and the thermal mode over st = {rpm, loop_off, mode, raw}.

    refuse  the target is answered ff ff, as the EC answers a class it does not know
    deaf    a mode set changes nothing
    """
    classes = {0: 0, 1: 2500, 2: 4900}

    def block(mb):
        sub = mb[0x12]
        if mb[0x13] or sub not in (f["state"], f["target"], f["tach"], f["raw"]):
            mb[0x12:0x14] = [0xFF, 0xFF]
        elif sub == f["state"]:
            mb[0x12:0x14] = [0 if not st["rpm"] else 1 if st["rpm"] < 3700 else 2, 0]
        elif sub == f["tach"]:
            mb[0x12:0x14] = st["rpm"].to_bytes(2, "little")
        elif sub == f["raw"]:
            mb[0x12:0x14] = st["raw"]
        elif refuse or mb[0x14] not in (*classes, f["explicit"]):
            mb[0x12:0x14] = [0xFF, 0xFF]
        else:
            rpm = classes.get(mb[0x14], mb[0x15] | mb[0x16] << 8)
            st["rpm"] = rpm if rpm >= 1000 else 0
            mb[0x12:0x14] = [0, 0]

    def loop(mb):
        sub, lp = mb[0x12], f["loop"]
        mb[0x11] = 0
        if sub in (lp["on"], lp["off"]):
            st["loop_off"] = sub == lp["off"]
        elif sub == lp["state"]:
            mb[0x11] = 2 * st["loop_off"]
        else:
            mb[0x11] = 0xFF

    def mode(mb):
        if mb[0x12] == f["mode"]["get"]:
            mb[0x11] = st["mode"]
        elif mb[0x12] == f["mode"]["set"] and not deaf:
            st["mode"] = 1 << max(mb[0x13].bit_length() - 1, 0)

    return {f["cmd"]: block, f["loop"]["cmd"]: loop, f["mode"]["cmd"]: mode}


def docklist(ls, recs):
    """Handler of the dock record list over 9-byte records: `build` rewinds, `next` copies one to 0x13..0x1B.

    Past the last record the last one is repeated, as the EC does. Another sub-code changes nothing.
    """
    cursor = [0]

    def handler(mb):
        if mb[0x12] == ls["build"]:
            cursor[0] = 0
        elif mb[0x12] == ls["next"]:
            n = min(cursor[0], len(recs) - 1)
            mb[0x13:0x1C] = recs[n]
            cursor[0] = n + 1
        else:
            return
        mb[0x11] = 1

    return handler


def kbd(k, st, other, stuck=False, deaf=False):
    """Handlers of the illumination command, the gate bit and the token over
    st = {gate, level, triggers, timeouts, stored, bit4}; a property that is not the token goes to `other`.

    stuck  a gate write changes nothing
    deaf   a token set changes nothing
    """

    def light(mb):
        sub = mb[0x12]
        assert sub in (k["level"], k["state"]), hex(sub)
        if st["gate"]:
            st.update(level=0, triggers=3, timeouts=[10, 10], stored=0)
            mb[0x11:0x20] = [0xFF] + [0] * 14
        elif sub == k["level"]:
            mb[0x11], mb[0x13] = 0, st["level"]
        else:
            mb[0x11:0x20] = [0] * 15
            mb[0x13:0x15] = k["mode_words"][st["level"]].to_bytes(2, "little")
            mb[0x15], mb[0x16], mb[0x1A], mb[0x1F] = st["triggers"], st["timeouts"][0], st["timeouts"][1], st["stored"]

    def gate(mb):
        if mb[0x12] != k["gate"]["sub"]:
            return
        if mb[0x13] == k["gate"]["read"]:
            mb[0x11] = st["gate"]
        elif mb[0x13] in (0, 1) and not stuck:
            st["gate"] = mb[0x13]

    def token(mb):
        if int.from_bytes(bytes(mb[0x13:0x17]), "little") != k["token"]["pid"]:
            return other(mb)
        if mb[0x12] == 1 and not deaf:
            st["bit4"] = int(mb[0x18] == 0)
        mb[0x18] = int(st["bit4"] == 0)
        mb[0x11] = 0

    return {k["cmd"]: light, k["gate"]["cmd"]: gate, k["token"]["cmd"]: token}


class FakeRam:
    """EC RAM as ec_sys shows it: a sensor index written to `select` shows in `value`.

    temps  degrees per sensor index
    polls  reads of `value`, counted from 0, just before which the select byte goes back to 0,
           as the kernel's thermal zone poll leaves it
    """

    def __init__(self, sensors, temps, polls=()):
        self.select, self.value = sensors["select"], sensors["value"]
        self.temps, self.polls = temps, polls
        self.sel = self.reads = 0
        self.trace = []  # ("w", offset, value) / ("r", offset)

    def wr(self, off, v):
        self.trace.append(("w", off, v))
        assert off == self.select, hex(off)
        self.sel = v

    def rd(self, off):
        self.trace.append(("r", off))
        assert off == self.value, hex(off)
        if self.reads in self.polls:
            self.sel = 0
        self.reads += 1
        return self.temps[self.sel]


class FakeBattery:
    """EC RAM as ec_sys shows it: `image` once `pack` is written to `select`, its block as 0xFF bytes before."""

    def __init__(self, bat, image):
        self.bat, self.image = bat, image
        self.sel = 0
        self.trace = []  # ("w", offset, value) / ("dump",)

    def wr(self, off, v):
        self.trace.append(("w", off, v))
        assert off == self.bat["select"], hex(off)
        self.sel = v

    def dump(self):
        self.trace.append(("dump",))
        d = bytearray(self.image)
        lo, hi = self.bat["block"]
        if self.sel != self.bat["pack"]:
            d[lo:hi] = b"\xff" * (hi - lo)
        d[self.bat["select"]] = self.sel
        return bytes(d)
