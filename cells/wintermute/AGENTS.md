# Rules for an agent in this tree

What each tool reads, writes and needs is one row of `scripts/tools.toml`
(its head explains the keys); the contract every tool keeps is in
`scripts/README.md`. This file holds only what an agent may do with them.
Paths are from the directory of this file.

## What you run yourself

- A tool whose row has `root = false` and either `runs_on = "files"` or
  `writes = "nothing"`. Commands are on the `PATH` of `nix develop
  .#wintermute`, a probe is run by path: `python3 scripts/<dir>/<probe>.py`.
- The modes a row lists under `rootless`.
- `selftest fakes`, and `selftest all <dump>` when a full dump is at hand.
- `ec-tables` and `ec-digest` edit an image in place: on a copy, never on the
  only dump of a chip state.
- `nix build .#coreboot-qemu`. `nix build .#coreboot-5580` stops unless the
  M620 VBIOS is in the store; `extract-vbios <stock.bin>` puts it there from
  the human's own stock dump, and from nowhere else.

## What goes to the human

- Every tool whose row has `root = true`, every other tool that writes outside
  files, and the devshell commands that hold the SPI clip or need root:
  `dump`, `flash`, `recon`, `bench`.
- Hand it over as the literal command and the last line to expect
  (`<tool>: OK ...`, `<tool>: done, ...`). A command under root is
  `sudo --preserve-env=BOARD,WINTERMUTE_ROOT "$(command -v <command>)" ...`,
  a probe `sudo --preserve-env=BOARD "$(command -v python3)" scripts/...`:
  sudo's `PATH` is not the devshell's.
- `flash --bios` is not yours to propose: it erases SMMSTORE (Secure Boot
  keys, the setup password, boot order) and the MRC cache.
- A refusal of the board gate is the result. Report the line; do not edit the
  board file, set another `BOARD` or patch the check to get past it.

## Where a value comes from

- An address, port, command byte or digest comes from
  `scripts/boards/$BOARD.toml` or `recon/$BOARD/ec-protocol.md`.
- A new one is read from an image with the probes under `scripts/ec/re/` and
  enters the board file, never a tool body.

## What never enters the tree

- Vendor bytes: firmware images, regions cut from them, the VBIOS, ME, as
  files or as hex in a script, a harness or a note. `recon/.gitignore` keeps
  the usual names out; it does not see a renamed file.
- A host, account or LAN name, an address, a serial, a MAC. `recon` redacts
  the serials of `lspci` and `dmidecode`; any other output you add under
  `recon/` you read first.

## A new tool

1. The script, under the contract of `scripts/README.md`.
2. Its row in `scripts/tools.toml` and its harness under `scripts/tests/`.
3. `python3 scripts/lib/manifest.py readme` rewrites the Tools table.
4. `git add` the new files: the devshell is built from the git index, an
   untracked file is not in it. Enter the shell again.
5. `selftest fakes` ends in `selftest: OK ...`.

## Reporting

A result names what it was checked on: the fakes, a dump (which one), or the
board (the flash on the chip, AC or battery). What was not run is said so.
