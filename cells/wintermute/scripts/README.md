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
                 and thermal mode, the loaded power-limit row, dock config;
                 probes: keyboard illumination, the dock record list
    ec/re/       probes that read the EC's code: disassembly and searches,
                 the host-command table, what a handler reaches and stores
    thermal/     temperatures and fan per sample, package power against
                 the limit, one logged load with guards, the two log
                 readers; the CPU's voltage offset read, set and walked
                 down; a probe for the battery's temperature in EC RAM
    platform/    probes of the board outside the EC: the Thunderbolt
                 controller's power pad, root port and mailbox, the panel
                 backlight, the audio codec's coefficients, CMOS, a dock
                 seen from the host, DisplayPort link status, Wake-on-LAN,
                 the BIOS token table
    lib/         shared: the board file reader and the two gates
                 (`board.py`), the EC mailbox session (`ecmailbox.py`), the
                 fan block calls (`ecfan.py`), EC RAM through ec_sys
                 (`ecram.py`), the CPU's overclocking mailbox
                 (`ocmailbox.py`), PCI config space and register windows
                 through sysfs (`pcibus.py`), the manifest's check and
                 table writer (`manifest.py`)
    boards/      one data file per board, `boards/$BOARD.toml`
    tests/       harnesses, the fake EC, `fakebin/`: stand-ins for
                 turbostat, the EC and undervolt commands, the loads,
                 journalctl and systemctl, and `portmodel/`: port models
                 and stub headers the board's coreboot EC code compiles
                 against
    tools.toml   the manifest: one row per command and probe
    selftest.sh  body of the `selftest` command: checks the manifest, runs
                 the harnesses

A board is selected by `BOARD` the way `recon/$BOARD/` already is (default
`xeon`). A `BOARD` with no data file is a refusal. Only `xeon` has one.

The charge hold still lives outside the checkout; it moves here under the
same contract.

## Two classes

command
: On the devshell `PATH` as a `writeShellApplication`; its dependencies are
  its `runtimeInputs`, never looked up on the host. It has a harness, and
  its argv and output are kept stable: another tool may parse them.

probe
: A file run by path (`python3 scripts/<dir>/x.py`). Same contract, no
  stability promise, and a harness except under `ec/re/`; a probe that
  writes to the board says so in its first line.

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
a table or curve pointer it follows has to lie inside the body, and a null
curve pointer (128 of the 320 on this board) prints as `no curve`.
`ec-digest check` names the payload it recognises.

A live tool checks `/sys/class/dmi/id/product_name`
and then the EC canary: a mailbox peek of one address whose value the board
file holds. A wrong canary means the peek command is not the one this EC
answers, and nothing more is sent.

A platform probe that takes a value from the board file checks the DMI
product and then the PCI id or codec id of the device it is about to read.
`tbt-force-pwr` also compares the pad's DW0 with the board file's before it
writes.

The gates and the file reader live in `lib/board.py`; a tool body holds no
address, port or digest. A shell command gets its values the same way:
`python3 lib/board.py <tool> <key>..` prints one per line, a list
comma-joined, `ec.body.1` one element, an inline table as `k=v,k=v`. With
`--machine` ahead of the keys it refuses a machine whose DMI product is not
the board's; `pl1-watch` and `load-run` start that way.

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

`fan-log log` holds one session for hours: between two samples the index is
at 0 and the lock is free (`released()`), so the other user of the mailbox
gets its turn every 5 s. `load-run` stops the unit itself, once, for the
whole run, and passes only `--lock` to the tools it calls; given `--timer`
they would cycle the unit at every sample.

`ec-fan set` switches the EC's own fan loop off: nothing answers a rising
temperature until `ec-fan auto`. A `set` that fails or is interrupted asks
for the loop back first and says whether it got it: in the `STOPPED` line,
or on stderr ahead of the interrupt.

## A logged load

`load-run` is idle, one load, cool-down, with a `fan-log` sample every 5 s in
`<log>` and `pl1-watch` beside it in `<log>.watts`, run at the PL1 of the row
the EC has loaded. The loads:
`stress` (stress-ng on every CPU), `verify` (the same with `--verify`, its
bogo/s and a failed check in the log), `x265` (a 4K encode of a test pattern,
ended after `--load` seconds), `x265v` (the same encode of `--frames` frames,
3000 by default, run to its end with `--load` as the time limit; the sha256
of the stream goes to the log), `build` (ffmpeg-headless from source), `idle`.

The load is killed when a guard of `[thermal]` holds for two samples in a
row, or when three samples in a row gave no value for a guarded sensor: a
run that cannot see the temperature does not go on. With `--fan <rpm>` the
EC's own loop is off for the load and the lower `hold_guard` set applies.

Every run logs the voltage offset it was taken at. With `--uv <mV>` core and
cache are set to that offset for the whole run, the idle part included.

Whatever ends the run, in this order: the load's process group is killed,
the fan loop is asked back, `pl1-watch` writes its result, the voltage
offset (with `--uv`) and the thermal mode read at the start are set again,
the unit is started. What could not be put
back is named in the `STOPPED` line. `OK` is only a load that ran to its
expected end; a guard, Ctrl-C and another exit code are `STOPPED` with the
result lines still printed. `load-run sum` and `pl1-watch sum` print those
lines again from finished logs, without root.

The EC sensors share one select byte with the kernel's thermal zone poll,
which selects sensor 0. `fan-log` selects and reads each sensor twice and
takes the value only when both reads agree; after three tries the sensor is
`?` in the sample and `fan-log once` exits 1.

## Voltage offset

The offset goes through the CPU's overclocking mailbox, MSR 0x150
(`lib/ocmailbox.py`); it lasts until the next reset, when the firmware sets
its own again. Reading an offset is a mailbox command too, so `uv-probe`
writes that MSR even for `show`. `uv-set` sets core and cache together, reads
both back, and writes nothing when the OC lock bit (MSR 0x194 bit 20) is set
or the offset is below `undervolt_floor_mv` of the board file.

A tool that changes the offset for a while (`uv-steps`, `load-run --uv`)
reads the two words with `uv-probe rail` and puts them back with
`uv-set raw`: an integer mV does not encode to every word the firmware can
set. It writes those words back once before its first change, so a restore
the CPU would refuse is found while nothing has changed yet.

`uv-steps` walks the offset down in 10 mV steps, one `load-run --uv <mV>` per
step, so its guards, samples, watts and offset restore apply to every step;
each step leaves a `load-run` log pair, `<log>.<mV>` and `<log>.<mV>.watts`.
The step is the `x265v` encode, hashed; the first step's hash, at
`<from-mV>`, is the reference (an encode at 0 mV would be the cleaner one,
but at 45 W it meets the package guard on this heatsink). A step passes when
`load-run` ends `OK`, the hash equals the reference and the kernel log gained
no machine-check line. On another hash the walk encodes at `<from-mV>` once
more: the same hash as the reference makes the step a fail; a third hash
means the encode is not deterministic on this machine, and the walk stops
without a verdict. With `--stress` the step is `verify` instead, stress-ng
`--verify` on every CPU for `--load` seconds, no hash. The walk ends at the
first step that fails; a guard, Ctrl-C or an offset that does not read back
stop it without a verdict. A hang or a reset ends the walk the same way:
`<log>`, synced before each step, ends at the step that was running.
`--mode` and `--fan` go to every `load-run`; the EC's own curve reaches its
top step at CPU 96 C, one degree under the package guard, so the walk is run
with `--fan 4400`.

## Live probes

Run by path, as root, with the python of the devshell:

    sudo --preserve-env=BOARD "$(command -v python3)" scripts/ec/live/ec-kbdlight.py show
    sudo --preserve-env=BOARD "$(command -v python3)" scripts/ec/live/ec-docklist.py list
    sudo --preserve-env=BOARD "$(command -v python3)" scripts/thermal/bat-log.py once

The two under `ec/live/` are mailbox sessions and take `--lock` and
`--timer`. `ec-docklist list <vid>:<pid>` gives the mailbox back for its
30 s watch of the hub. `bat-log` uses EC RAM through ec_sys only: no
mailbox, no canary, the DMI product is its one gate.

`bat-log once` has run on the board. `ec-kbdlight` and `ec-docklist` have
not in this form: they send what their predecessors sent on one board each,
behind the session's canary peek.

`ec-kbdlight show` is not free of effect while the gate bit reads 1: each
refused illumination command puts the EC's illumination state in RAM back to
its defaults. A BC-Link that does not answer reads as gate 1 and token 0,
the same as a closed gate.

## Platform probes

Run by path. They use the standard library only, so any `python3` from 3.11
on will do; under `sudo` that is the one sudo's own `PATH` finds unless it
is named:

    sudo --preserve-env=BOARD "$(command -v python3)" scripts/platform/pcie-path.py show
    sudo --preserve-env=BOARD "$(command -v python3)" scripts/platform/tbt-osup.py show
    python3 scripts/platform/dock-state.py show

Seven take their device from `[platform]` of the board file and refuse
another machine: `tbt-force-pwr`, `tbt-osup`, `pcie-path`, `pcie-acs`,
`igd-backlight`, `hda-coef`, `cmos-dump`. The Thunderbolt controller's
bridges are found below the root port at run time and checked by id; their
bus numbers are not in the board file.

Five have no machine gate and take nothing from the board file, so they run
on a machine a dock or a display is compared against: `dock-state`,
`dock-ec`, `dpcd-watch`, `wol-send`, `dell-tokens`.

The modes that read have run on the board, `tbt-force-pwr show` excepted
(below); the Tools table has each under `last run`. No mode that changes a
setting has run in this form (`0`, `1`, `pulse`, `osup`, `gen2`, `gen3`,
`sv0`, `sv1`, `on`), nor has `dock-ec`.
Each is a rewrite of a script that ran on one board, except
`igd-backlight on`, whose original has no recorded run, and `wol-send`,
whose one recorded run is a loopback.

What a run changes that its name does not say:

- `hda-coef dump` writes the coefficient index of every node it reads and
  sets it back.
- `cmos-dump` writes the two CMOS index ports and cannot take the kernel's
  RTC lock.
- `dpcd-watch` reads the symbol error counts, and reading clears them in
  most sinks.
- `dock-ec` runs `fwupdtool` over every device fwupd knows, and as root
  fwupdtool stops `fwupd.service` and leaves it stopped. Its `<file>` holds
  the serial numbers of the machine's devices; do not publish it.
- `tbt-force-pwr 0` leaves the pad low until it is driven high again or the
  board resets. On the one recorded run the root port's link stayed up with
  the pad low; what it does to a controller that answers is not recorded.
- `pcie-path gen2 | gen3` and `pcie-acs sv0 | sv1` last until the next reset.
- `dock-state` leaves out the kernel's `SerialNumber:` lines, and prints the
  manufacturer and product strings as the devices give them. Some hold a
  unit's own number: read the output before you publish it.

`tbt-force-pwr` maps the pad's registers from `/dev/mem`. A kernel with
`CONFIG_IO_STRICT_DEVMEM` refuses a range a driver has claimed. On this
board the pinctrl driver is bound and `show` was refused with `Operation not
permitted`; `iomem=relaxed` on the kernel command line is the way past it,
and with it the probe has not run. `igd-backlight` maps BAR 0 through sysfs;
`show` reads with i915 bound.

`dell-tokens` wants the PE32 body of one module, not the BIOS region: the
modules are compressed inside it. `uefiextract <region> all` writes the
bodies; the docstring names the two modules that hold the table.

## Reading the EC's code

The probes of `ec/re/` take an EC region slice or a full dump as their first
argument and need capstone, which the devshell's `python3` has:

    python3 scripts/ec/re/ec-cmd-table.py <image>          command -> handler
    python3 scripts/ec/re/ec-re.py <image> d <handler>     the handler's code
    python3 scripts/ec/re/ec-mailbox-map.py <image> <cmd>  where a shared handler sends it
    python3 scripts/ec/re/ec-closure.py <image> <va>       the reply bytes it can store
    python3 scripts/ec/re/ec-rcg.py <image> <va>           which commands and events reach a function

The disassembly is linear: a literal pool between two functions is decoded as
instructions, and `ec-rcg` takes every `push` for a function start. The
landmarks (tables, the mailbox window) are `[ec.re]` of the board file, read
off one EC build; `ec-base.py` derives the load address they all rest on.

`[ec.re.names]` says what a command does only where its handler was read, in
terms of the mailbox indices it loads and stores. A name the code does not
show (which device a register drives) is not in it.

## The board file

`boards/<name>.toml`, everything the tools know about one board:

    name, dmi_product; mainboard, the board's directory under
    coreboot/src/mainboard/
    [cpu]  allcore_mhz, the frequency a power-limited load falls below;
           undervolt_floor_mv, the lowest offset a tool sets
    [thermal]  hot; guard and hold_guard: `pkg` or a sensor name = degrees
    [ec]   header_sha256, region, size, banks, kvlog, kvlog_size, header,
           body, load_va, pl_ptrs, fan_ptrs, ac_tables, quiet_cpu,
           mailbox = {idx, data}, peek = {cmd, sub, base}, canary = {va, value}
    [ec.pl_rows.<group>]  key = the ec-tables row key, rows = their count over
           the AC tables; a group is named by the adapter wattage that selects it
    [ec.payloads]   sha256 = "what, flashed when"
    [ec.re]    landmarks of the code: where functions end, the mailbox
               window and the command byte, the command and event tables,
               the event post function and the walkers that run a whole list
    [ec.re.names]   command = what its handler was read to do
    [ec.fan]   cmd and its sub-codes, the explicit-rpm class, the rpm range,
               loop = {cmd, on, off, state}, mode = {cmd, get, set}, modes
    [ec.sensors]  the select and value bytes in EC RAM, the sensor names
    [ec.battery]  the battery select byte in EC RAM, the pack, its block
    [ec.pl]    the RAM words `ec-pl` peeks, and the table row they mirror
    [ec.dock]  cmd; list: the record list's command and two sub-codes;
               pids: PID = [VBAT index, mask, PD config bit]
    [ec.kbd]   the illumination command and its two reads, the mode word
               per level, the gate bit's command, the token
    [platform] codec: the hwdep node and the codec's vendor id; igd and
               tbt_root_port: address and PCI id; tbt_bridge: the PCI id
               of the controller's bridges; backlight_pwm_hz;
               tbt_force_pwr: the pad's register and its DW0 without TX

## Harnesses

`selftest fakes` checks the manifest, then runs every harness below that
needs no image, and prints the last line of each, then `selftest: OK` or
`selftest: STOPPED:` with the names of the failed ones; `selftest all <dump>`
adds the two that need an image, on a full dump of this board. Both run the
store copy of the tree, as the commands do, so an edit is seen after the
shell is entered again.

The manifest check (`python3 scripts/lib/manifest.py check`) fails on a
script outside `lib/` and `tests/` without a row in `tools.toml`, a row
without its script or its harness file, a harness `selftest` does not run,
and a Tools table below that is not the one the rows give. Inside `selftest`
it also holds the command rows against the commands the devshell builds and
runs every command and probe once with no argument: usage on stderr, nothing
on stdout, exit 2. It does not read a tool's header: that a row's `reads`
and `writes` say what the tool does is checked by whoever edits the row.

`bash scripts/tests/test-ec-image.sh <dump>` runs `ec-pl-build`,
`ec-tables`, `ec-digest` and `flash --ec` as the devshell builds them, so it
runs inside the shell only. It works on copies of the dump in a temp dir: a
build one watt above the pair the dump's rows hold, the old pair built on
top of that and compared with the dump's own region byte for byte, the same
step on the `90w` row group, every refusal with no slice left behind, `pl-set` and `fix` by hand against the
built slice, `fan-set` there and back, `fan` over all 320 curves, pointers
bent out of the body, and the dump unchanged at the end.
`flash` is driven into its two refusals only, which come before flashrom
starts, and the harness does not start with an FTDI programmer attached.
What a write to the chip does is not in it.

`python3 scripts/tests/test-ec-kvlog.py <slice>` runs `ec-kvlog` on a real
slice, the same image as a full dump, banks built record by record, and each
refusal.

`python3 scripts/tests/test-coreboot-ec.py [board dir]` compiles the board's
`ec.c`, `smihandler.c` and `ec_enable_dock_usb()` cut out of `ramstage.c`
for the host, against `tests/portmodel/`: one model of the ports per entry
point. It checks the order of port accesses in the eSPI SMI handler, the
results of the charge-hold SMI service and what it sets, and the four
outcomes of the dock USB set, each with an EC that answers, one that returns
an error and one that never goes idle. It needs `cc`. The stub headers hold
the port numbers and bits (`APM_CNT`, the ACPI base, `GPE_CNTL`) as the
pinned coreboot has them; a change there is not seen. SMM entry, the real
EC's answers and the reset are not in it.

`tests/fakeec.py` models the mailbox for the live side: an index / data port
pair that records every access, with a handler per command and switches for
a busy EC, one that never answers, and an argument rewritten before the
trigger. `python3 scripts/tests/test-ecmailbox.py` runs the session on it:
each refusal, each stop, and that the last port access of every run is the
index restore. It opens no device and needs no root.

`python3 scripts/tests/test-ec-live.py` runs `ec-fan`, `ec-pl`, `ec-dockcfg`
and `fan-log` through their own `main()` on the same fake: every refusal, a
set the EC refuses or ignores, an EC that never takes the fan target or the
loop switch, Ctrl-C during a fan hold; for `fan-log` a fake EC RAM whose
select byte a zone poll resets between a select and its read, and a fake
sysfs tree. It runs the three live probes the same way: `ec-kbdlight` with
the gate open, closed and stuck and a token that keeps its value;
`ec-docklist` with a list that has no end record and a fake USB tree that
changes during the watch; `bat-log` on a fake EC RAM that shows the battery
block only once the pack is selected. The fake shows the order of port
accesses and what is left behind; it shows nothing about timing or about
what the real EC answers.

`python3 scripts/tests/test-platform.py` runs the twelve platform probes
through their own `main()`. PCI config space, the iGPU's BAR and `/dev/mem`
are files in a fake sysfs tree, so the probes' own reads, writes and maps
run on them; the codec, the CMOS ports, `fwupdtool`, `journalctl` and the
socket are stand-ins. It covers every refusal, a register that keeps its
value after a write, a controller that answers OS_UP late, not at all, or
drops off the bus, Ctrl-C in the two probes that leave a register changed
for a while, that `dock-ec` prints no serial and no service tag, and that
`dock-state` prints no `SerialNumber:` line of the kernel log. It
shows the order of writes and what is left behind. Whether a real register
takes a write, the timing, and what the kernel permits are not in it.

`python3 scripts/tests/test-uv.py` runs `uv-probe` and `uv-set` through
their own `main()` on a fake of MSRs 0x150, 0x194 and 0x198: every refusal,
a plane that rejects a write, one that answers status 0 and keeps its word,
a mailbox that never answers, Ctrl-C between the two halves of `check`. It
also runs `tests/fakebin/uv-probe` and `uv-set` and wants their output equal
to the real tools' on the same mailbox. The fake MSR stores what it is sent;
which planes and offsets a real CPU accepts is not in it.

`python3 scripts/tests/test-logstat.py` runs `fanlog-stat` and `pl1-stat` on
logs it writes in the line forms of `fan-log`, `load-run` and `pl1-watch`:
samples with a `?`, a log without its head or without the limit in it, one
without the LimRsn column, each refusal. The count of samples at the limit
has to equal what `pl1-watch sum` gives for the same log. The logs are
written by hand from the tools' format strings, not taken from a board.

`bash scripts/tests/test-thermal.sh` runs the `pl1-watch`, `load-run` and
`uv-steps` bodies as the devshell wraps them, as uid 0 in a user namespace,
with `tests/fakebin/` first on `PATH` and the sample step cut to 1 s: every
refusal, each guard, a sensor that stops reading, each EC tool failing at
its step, Ctrl-C in the idle part and in the load, a unit that does not
start again; for the offset a set or a restore the CPU refuses, a failed
check and a machine-check line in a step; and after every run that no
process is left. It needs user
namespaces and `unshare`, `setsid`, `pkill` and `gawk` on `PATH`, and takes
minutes: the runs are real time. The bodies run with the harness's `PATH`,
not the wrappers' `runtimeInputs`. The fake turbostat follows turbostat's
argv rules for `--show` and `--add`; what the real one prints on this CPU is
not in it. The fake stress-ng prints the summary lines of 0.22.01 as a run
of the real binary gave them; its failed-check lines are taken from that
version's source, no real failure was seen.

## Tools

`tools.toml` holds a row per tool; its head explains the keys. The table is
written from it by `python3 scripts/lib/manifest.py readme`, so a change goes
into the row, not here.

- `runs on`: `files` is an image or a log, on any machine; `board` is the
  board itself, behind the machine gate; `any` is a running machine with no
  gate. What else has to hold comes after the semicolon.
- `last run`: the last run on a machine of the tool as it is in this tree,
  with the flash on the chip and the modes run; a mode not named there has
  not run. `none` means it has only run on its fakes, and why follows the
  semicolon; a run of the script it was rewritten from is not counted. `-`
  for a tool that runs on files.

No tool here needs the SPI clip. `dump` and `flash` do; their bodies are in
`devshells.nix`.

<!-- tools: written by `python3 scripts/lib/manifest.py readme` from tools.toml -->
| tool | class | runs on | root | reads | writes | last run |
| --- | --- | --- | --- | --- | --- | --- |
| `ec-digest` | command | files | no | an EC region slice or full dump | the payload digest in place (`fix`) | - |
| `ec-tables` | command | files | no | an EC region slice or full dump | table rows / fan steps in place (`pl-set`, `fan-set`, `patch`) | - |
| `ec-kvlog` | command | files | no | full dumps or EC region slices | nothing | - |
| `ec-pl-build` | command | files | no | the clip session's dump, the last slice written | `recon/$BOARD/ec-pre<n>.bin`, `ec-<n>-pl<W>.bin` (`ec-<n>-<group>-pl<W>.bin` for a row group other than `130w`), copies in the archive | - |
| `ec-fan` | command | board | yes | the mailbox: tach, fan loop state, thermal mode | the mailbox; fan target and loop switch (`set`, `auto`), the mode byte in VBAT RAM (`mode <name>`) | 2026-11-22, flash #51: `rpm`, `loop`, `mode` |
| `ec-pl` | command | board | yes | EC memory through the mailbox peek, the words of `[ec.pl]` | the mailbox | 2026-11-22, flash #51: `show` |
| `ec-dockcfg` | command | board | yes | the mailbox: the dock-config properties | the mailbox; one field of VBAT RAM (`set`) | 2026-11-22, flash #51: `get` |
| `fan-log` | command | board | yes | the package thermal zone, EC RAM through ec_sys, the fan block through the mailbox | the EC's sensor select byte, the mailbox, a log (`log`); loads ec_sys with write support | 2026-11-22, flash #51: `once`, alone and under `load-run` |
| `pl1-watch` | command | board | yes (`sum`: no) | MSRs through turbostat, sysfs | a log | 2026-11-22, flash #51: under `load-run`; `sum` |
| `load-run` | command | board | yes (`sum`: no) | what `fan-log`, `pl1-watch`, `ec-pl show`, `ec-fan mode` and `uv-probe rail` read | a log and `<log>.watts`; what `fan-log` and `uv-probe` write; the thermal mode (`--mode`), fan target and loop switch (`--fan`), the core and cache offset (`--uv`); stops and starts the unit (`--timer`) | 2026-11-22, flash #51, on AC: `idle` to its end; `stress` and `x265` stopped by the package guard at 100 C, another load running; `sum`. `verify` and `x265v`: harness only |
| `fanlog-stat` | command | files | no | `fan-log` and `load-run` logs | nothing | - |
| `pl1-stat` | command | files | no | `pl1-watch` logs | nothing | - |
| `uv-probe` | command | board | yes | MSR 0x194, the microcode revision, the offsets through MSR 0x150 | MSR 0x150: read commands; with `accept` each plane's own word written back | 2026-11-22, flash #51: `show`, `rail` |
| `uv-set` | command | board | yes | MSRs 0x194 and 0x198, sysfs | MSR 0x150: the core and cache offset | none; it writes the offset, not run for acceptance |
| `uv-steps` | command | board | yes | what `uv-probe rail` reads, the kernel log through journalctl, what `load-run` reads | a log and a `load-run` log pair per step; what `load-run --uv`, `--mode` and `--fan` write | 2026-11-22, flash #51, in the stand on AC: four `-90 -150` walks, each STOPPED in the 0 mV reference encode by the package guard (94-99 C within 40-50 s of load at 44.5 W, fan held at 4400, cold start); 0 mV at 45 W does not hold on this heatsink, hence the reference at <from-mV> |
| `selftest` | command | files; user namespaces; `all`: no programmer attached | no | the store copy of `scripts/` and of the board's coreboot directory; with `all` a full dump | a temp dir it removes | - |
| `ec/re/ec-re.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/re/ec-base.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/re/ec-cmd-table.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/re/ec-mailbox-map.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/re/ec-closure.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/re/ec-rcg.py` | probe | files | no | an EC region slice or full dump | nothing | - |
| `ec/live/ec-kbdlight.py` | probe | board | yes | the mailbox: the gate bit, the token, the illumination level and state | the mailbox; the gate bit of the keyboard's ECE1117 (`gate`), the token's VBAT field and register bit (`token`); with the gate closed the EC resets its illumination state on every read | none; with the gate closed a read changes the EC's state |
| `ec/live/ec-docklist.py` | probe | board | yes | the mailbox: the dock record list; sysfs USB with a hub id | the mailbox; the EC rebuilds its record list | none; the query goes to the dock the board's display and network are on |
| `thermal/bat-log.py` | probe | board | yes | EC RAM through ec_sys | the EC's battery select byte, a log (`log`); loads ec_sys with write support | 2026-11-22, flash #51: `once` |
| `platform/tbt-force-pwr.py` | probe | board | yes | the pad's DW0 through `/dev/mem`, sysfs | bit 0 of DW0 (`0`, `1`, `pulse`) | none; 2026-11-22, flash #51: `show` refused, `/dev/mem` under `CONFIG_IO_STRICT_DEVMEM` |
| `platform/tbt-osup.py` | probe | board | yes | config space of the controller's upstream port | PCIE2TBT: the command, then 0 (`osup`) | 2026-11-22, flash #51: `show` |
| `platform/pcie-path.py` | probe | board | yes | config space of the root port and the controller's bridges | the root port's LnkCtl2 target speed and retrain bit (`gen2`, `gen3`) | 2026-11-22, flash #51: `show` |
| `platform/pcie-acs.py` | probe | board | yes | config space of the root port | the ACS control dword (`sv0`, `sv1`) | 2026-11-22, flash #51: `show` |
| `platform/igd-backlight.py` | probe | board; `on`: no driver bound to the iGPU | yes | the iGPU's BAR 0 | SOUTH_CHICKEN1 bit 0, the two PWM registers, bit 2 of PP_CONTROL (`on`) | 2026-11-22, flash #51: `show`, i915 bound |
| `platform/hda-coef.py` | probe | board | yes | the codec through its hwdep node | the coefficient index of each node, set back | 2026-11-22, flash #51: `dump 0x20` |
| `platform/cmos-dump.py` | probe | board | yes | `/dev/port` | the CMOS index ports 0x70 and 0x72 | 2026-11-22, flash #51: `dump` |
| `platform/dock-state.py` | probe | any | no | sysfs, the kernel log through journalctl | nothing | 2026-11-22, flash #51: `show`, `show <since>` |
| `platform/dock-ec.py` | probe | any; a Dell dock attached | yes | the dock's EC through fwupdtool | a log; fwupd's queries to every device it knows; stops `fwupd.service` | none; it stops `fwupd.service` |
| `platform/dpcd-watch.py` | probe | any | yes | the DPCD through the AUX device nodes | nothing; the reads clear the sink's error counts | 2026-11-22, flash #51: a 5 s watch |
| `platform/wol-send.py` | probe | any; a host on the board's network, not the board | no | nothing | two UDP datagrams | 2026-11-22, to the loopback address |
| `platform/dell-tokens.py` | probe | files | no | the PE32 body of a BIOS module | nothing | - |

<!-- /tools -->
