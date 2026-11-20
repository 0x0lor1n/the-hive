#!/usr/bin/env python3
"""Harness for ec/ec-kvlog.py: built log banks, a full dump, every refusal.

    python3 scripts/tests/test-ec-kvlog.py <slice>    a real EC region slice of this board

Reads the slice. Writes copies of it in a temp dir it removes; the slice
itself is checked unchanged at the end.
"""
import hashlib
import os
import subprocess
import sys
import tempfile

# No __pycache__ in the checkout: the devshell copies the tree into the store.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import board  # noqa: E402

TOOL = os.path.join(HERE, "..", "ec", "ec-kvlog.py")
EC = board.load("test-ec-kvlog")["ec"]
passed = failed = 0


def check(name, cond, detail=None):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(detail)}")


def run(*args, env=None):
    r = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True,
                       env={**os.environ, **(env or {})})
    return r.returncode, r.stdout, r.stderr


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


def lines(out):
    return [ln for ln in out.splitlines() if not ln.startswith("==")]


def main():
    if len(sys.argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    src = sys.argv[1]
    with open(src, "rb") as f:
        real = f.read()
    digest = hashlib.sha256(real).hexdigest()
    region, size = EC["region"], EC["size"]
    b0, b1 = EC["kvlog"]
    bank = EC["kvlog_size"]

    with tempfile.TemporaryDirectory() as t:
        rc, out, err = run()
        check("no arguments: usage, exit 2", rc == 2 and "ec-kvlog <image>" in err and not out, (rc, err))

        rc, out, err = run(os.path.join(t, "missing.bin"))
        check("missing file: not started", rc == 1 and "ec-kvlog: not started" in err and not out, err)

        short = write(os.path.join(t, "short.bin"), real[:size - 1])
        rc, out, err = run(short)
        check("wrong size: not started", rc == 1 and "neither a full dump" in err, err)

        bad = bytearray(real)
        bad[EC["header"][0]] ^= 0xFF
        badp = write(os.path.join(t, "badhdr.bin"), bad)
        rc, out, err = run(src, badp)
        check("foreign header second: not started, nothing printed",
              rc == 1 and "header digest" in err and not out, (rc, out[:80], err))

        rc, out, err = run(src, env={"BOARD": "nosuchboard"})
        check("unknown BOARD: not started", rc == 1 and "no board file" in err and not out, err)

        rc, out, err = run(src)
        check("real slice: exit 0, header line", rc == 0 and out.startswith(f"== {src}\n"), (rc, err))
        real_lines = lines(out)
        check("real slice: records in the first bank",
              any(ln.startswith(f"  {region + b0:#x} ") for ln in real_lines), real_lines[:2])

        full = bytearray(b"\xff" * (16 << 20))
        full[region:region + size] = real
        fullp = write(os.path.join(t, "full.bin"), full)
        rc, out, err = run(fullp)
        check("full dump: same records as its slice", rc == 0 and lines(out) == real_lines, err)

        # Bank 0: no-pad record, pad 000000, pad ff, then a record without its aa.
        # Bank 1: valid 4-byte records up to a last one that runs past the bank end.
        img = bytearray(real)
        img[b0:b0 + bank] = b"\xff" * bank
        img[b1:b1 + bank] = bytes([4, 0, 0, 0xAA]) * (bank // 4 - 1) + bytes([8, 1, 2, 0xAA])
        log0 = (bytes([4, 0, 1, 0xAA]) + bytes([9, 1, 2, 0, 3, 0, 0, 2, 0xAA]) + b"\0\0\0"
                + bytes([7, 5, 5, 5, 5, 5, 0xAA]) + b"\xff" + bytes([8, 1, 2, 3, 4, 5, 6, 7]))
        img[b0:b0 + len(log0)] = log0
        imgp = write(os.path.join(t, "built.bin"), img)
        rc, out, err = run(imgp)
        want = [
            f"  {region + b0:#x} pad=-      04 00 01 aa",
            f"  {region + b0 + 4:#x} pad=000000 09 01 02 00 03 00 00 02 aa",
            f"  {region + b0 + 16:#x} pad=ff     07 05 05 05 05 05 aa",
            f"  {region + b0 + 24:#x} BAD 08 01 02 03 04 05 06 07 ff ff ff ff ff ff ff ff",
        ] + [f"  {region + b1 + 4 * i:#x} pad=-      04 00 00 aa" for i in range(bank // 4 - 1)] + [
            f"  {region + b1 + bank - 4:#x} BAD 08 01 02 aa",
        ]
        got = lines(out)
        check("built banks: each record kind, BAD ends a bank", rc == 0 and got == want,
              [g for g, w in zip(got, want) if g != w][:3] or (len(got), len(want)))

        img[b0:b0 + bank] = b"\xff" * bank
        img[b1:b1 + bank] = b"\xff" * bank
        rc, out, err = run(write(os.path.join(t, "empty.bin"), img))
        check("erased banks: no records", rc == 0 and lines(out) == [], out)

        rc, out, err = run(src, fullp)
        check("two images: one block each", rc == 0 and out.count("\n== ") == 1
              and lines(out) == real_lines * 2, out[:200])

    with open(src, "rb") as f:
        check("slice unchanged", hashlib.sha256(f.read()).hexdigest() == digest)

    print(f"test-ec-kvlog: {'OK' if not failed else 'STOPPED:'} {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
