"""A model of the EC host mailbox for the harnesses: an index / data port pair that records every access."""


class FakeEC:
    """wr(port, value) / rd(port) with the signatures of lib/ecmailbox.py's Port.

    handlers  {command byte: fn(mb)}; fn takes its arguments from the mailbox list and leaves its reply there.
              A command with no handler is an AssertionError: the test did not expect it.
    busy      polls of the command register that still read non-zero after a command
    never     the command register never clears
    smi       mailbox index whose next write is replaced, as the EC's event fetch does between write and trigger
    """

    def __init__(self, ec, handlers, busy=0, never=False, smi=None):
        self.idx, self.data = ec["mailbox"]["idx"], ec["mailbox"]["data"]
        self.handlers, self.busy, self.never, self.smi = handlers, busy, never, smi
        self.mb = [0] * 0x100
        self.i = self.pending = 0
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
        if not self.never:
            self.handlers[v](self.mb)
            self.pending = self.busy

    def rd(self, port):
        self.trace.append(("r", port))
        assert port == self.data, hex(port)
        if self.i:
            return self.mb[self.i]
        if self.never:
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
