# Tools for the LA-E152P port

What runs on an EC image, on a live board, or on a bench log. Nothing here is
called by the build; the devshell wraps the commands, the rest is run by path.

The first reader of this tree is an AI agent working for whoever researches
the board. We tried to keep the code readable for a person too, but where the
two pull apart the agent wins: a header that states what a tool reads and
writes, one verdict line with a matching exit code, no board value in a tool
body.

## Layout

    ec/          EC image tools: the two digests, the power-limit and fan
                 tables, the key-value log, the region slice build
    ec/live/     EC tools for a running board, over the host mailbox: fan
                 and thermal mode, the loaded power-limit row, dock config
    lib/         shared: the board file reader and the two gates
                 (`board.py`), the EC mailbox session (`ecmailbox.py`)
    boards/      one data file per board, `boards/$BOARD.toml`
    tests/       harnesses and the fake EC they run on

A board is selected by `BOARD` the way `recon/$BOARD/` already is (default
`xeon`). A `BOARD` with no data file is a refusal. Only `xeon` has one.

The other live-board probes (keyboard backlight, dock, charge hold), the
thermal log readers and their harnesses still live outside the checkout;
they move here under the same contract, one at a time, with a harness each.

## Two classes

command
: On the devshell `PATH` as a `writeShellApplication`; its dependencies are
  its `runtimeInputs`, never looked up on the host. It has a harness, and
  its argv and output are kept stable: another tool may parse them.

probe
: A file run by path (`python3 scripts/<dir>/x.py`). Same contract, no
  harness, no stability promise; a probe that writes to the board says so in
  its first line.

## Contract

Every command and probe:

- No arguments, or arguments it cannot parse: usage on stderr, exit 2.
- A refusal comes before anything is touched, as one line
  `<tool>: not started, <why>` on stderr, exit 1. "Touched" includes a copy
  into an archive and a temp dir; the usual order is check every input, then
  write.
- Once it has written or run something, a failure is `<tool>: STOPPED: <why>`
  as the last line, exit 1, and the line says what was left behind.
- Success ends in `<tool>: OK <summary>` (a write or a run) or
  `<tool>: done, <summary>` (a read with side effects, such as a log). A
  query whose stdout is its result (`ec-tables pl-get`, `ec-tables fan`)
  prints the result and nothing else; its exit code is the verdict.
- Result lines carry the conditions they were measured under: AC or
  battery, the firmware build, the flash number.
- The header (docstring or usage) says what the tool reads and what it
  writes, one line each.
- Root only where a device needs it (`/dev/port`, MSRs, flashrom); a tool
  that needs it refuses without it, with the `sudo --preserve-env=...` line
  to run.
- Machine-specific values are arguments with no default: undervolt mV, the
  charge-hold lock and timer, the log directory. Nothing in a tool body
  names a host, an account, a LAN address, a store path or `/tmp`.
- A Python tool sets `sys.dont_write_bytecode`: the devshell copies
  `scripts/` into the store, and a `__pycache__` in the checkout would go
  with it.

## Board gate

A tool trusts nothing about the board it is given; it checks, and an unknown
board is a refusal, not a guess.

An image tool checks the EC header digest (SHA-256 of the `PHCM` header,
`0x1000..0x1040` of the region) against the board file. The payload digest
(`0x1080..0x27240`) is matched against the board file's known list: stock,
the fan patches, the 45 W patch, each with the flash it went on. `ec-tables`
edits an image whose payload is mid-change and gates on the header only;
`ec-digest check` names the payload it recognises.

A live tool checks `/sys/class/dmi/id/product_name`
and then the EC canary: a mailbox peek of one address whose value the board
file holds. A wrong canary means the peek command is not the one this EC
answers, and nothing more is sent.

The gates and the file reader live in `lib/board.py`; a tool body holds no
address, port or digest. A shell command gets its values the same way:
`python3 lib/board.py <tool> <key>..` prints one per line, a list
comma-joined, `ec.body.1` one element.

## Mailbox session

Every live tool talks to the EC through `lib/ecmailbox.py`, inside one
`session()`: root, the DMI product and the canary are checked first, the
mailbox index goes back to 0 on every way out, Ctrl-C included.

The EC's own event fetch (an eSPI SMI) rewrites the mailbox between a tool's
argument writes and its trigger. So `command()` reads the arguments back and
sends nothing if they changed, and `peek()` reads twice and wants both equal.
The peek has no bound in the EC: a tool passes the closed list of addresses
it reads, and any other address is never sent.

Two options every live tool takes ahead of its own arguments, neither with a
default, for a machine where something else uses the mailbox on a schedule:

    --lock <file>    flock it for the run; the other user takes the same lock
    --timer <unit>   stop the unit for the run, start it again if it was active

What became of the unit is one line on stderr, so stdout stays the tool's
own. A unit that does not start again is a `STOPPED`.

`ec-fan set` switches the EC's own fan loop off: nothing answers a rising
temperature until `ec-fan auto`. A `set` that fails or is interrupted asks
for the loop back first and says whether it got it: in the `STOPPED` line,
or on stderr ahead of the interrupt.

## The board file

`boards/<name>.toml`, everything the tools know about one board:

    name, dmi_product
    [ec]   header_sha256, region, size, banks, kvlog, kvlog_size, header,
           body, load_va, pl_ptrs, fan_ptrs, ac_tables, k1_130w, rows_130w,
           quiet_cpu, mailbox = {idx, data}, peek = {cmd, sub, base},
           canary = {va, value}
    [ec.payloads]   sha256 = "what, flashed when"
    [ec.fan]   cmd and its sub-codes, the explicit-rpm class, the rpm range,
               loop = {cmd, on, off, state}, mode = {cmd, get, set}, modes
    [ec.pl]    the RAM words `ec-pl` peeks, and the table row they mirror
    [ec.dock]  cmd; pids: PID = [VBAT index, mask, PD config bit]

## Harnesses

A command's harness runs it against copies of real dumps and slices in a
temp dir, drives every refusal, and checks that a refusal left no file
behind and that the archive it reads is unchanged. The `ec-pl-build` harness
(42 cases, covers the two tools under it) is still in the owner's state dir;
it lands under `tests/` with the next command.

`python3 scripts/tests/test-ec-kvlog.py <slice>` runs `ec-kvlog` on a real
slice, the same image as a full dump, banks built record by record, and each
refusal.

`tests/fakeec.py` models the mailbox for the live side: an index / data port
pair that records every access, with a handler per command and switches for
a busy EC, one that never answers, and an argument rewritten before the
trigger. `python3 scripts/tests/test-ecmailbox.py` runs the session on it:
each refusal, each stop, and that the last port access of every run is the
index restore. It opens no device and needs no root.

`python3 scripts/tests/test-ec-live.py` runs `ec-fan`, `ec-pl` and
`ec-dockcfg` through their own `main()` on the same fake: every refusal, a
set the EC refuses or ignores, an EC that never takes the fan target or the
loop switch, Ctrl-C during a fan hold. The fake shows the order of port
accesses and what is left behind; it shows nothing about timing or about
what the real EC answers.

## Tools

| tool | class | reads | writes | root |
| --- | --- | --- | --- | --- |
| `ec-digest` | command | an EC region slice or full dump | the payload digest in place (`fix`) | no |
| `ec-tables` | command | an EC region slice or full dump | table rows / fan steps in place (`pl-set`, `fan-set`, `patch`) | no |
| `ec-kvlog` | command | full dumps or EC region slices | nothing | no |
| `ec-pl-build` | command | the clip session's dump, the last slice written | `recon/$BOARD/ec-pre<n>.bin`, `ec-<n>-pl<W>.bin`, copies in the archive | no |
| `ec-fan` | command | the mailbox: tach, fan loop state, thermal mode | the mailbox; fan target and loop switch (`set`, `auto`), the mode byte in VBAT RAM (`mode <name>`) | yes |
| `ec-pl` | command | EC memory through the mailbox peek, the words of `[ec.pl]` | the mailbox | yes |
| `ec-dockcfg` | command | the mailbox: the dock-config properties | the mailbox; one field of VBAT RAM (`set`) | yes |
