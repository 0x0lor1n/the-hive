#!/usr/bin/env bash
# Harness for thermal/pl1-watch.sh, thermal/load-run.sh and thermal/uv-steps.sh on fakes of turbostat, the EC and
# undervolt tools, the loads, journalctl and systemctl.
#   bash scripts/tests/test-thermal.sh
# The bodies run as the devshell wraps them (nounset, pipefail, $board set), with load-run's sample step cut
# to 1 s, as uid 0 in a user namespace over a fake power_supply tree and DMI product. Reads the board file.
# Writes a temp dir it removes. Opens no device; the systemctl, journalctl and nix it calls are the fakes.
set -u
if [ $# -ne 0 ]; then
  sed -n '2,7s/^# \{0,1\}//p' "$0" >&2
  exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
scripts=$(dirname "$here")
for c in unshare setsid pgrep pkill python3 gawk timeout; do
  command -v "$c" >/dev/null || {
    echo "test-thermal: not started, no $c on PATH" >&2
    exit 1
  }
done
unshare -Urm true 2>/dev/null || {
  echo "test-thermal: not started, no user namespaces here" >&2
  exit 1
}
product=$(python3 -B "$scripts/lib/board.py" test-thermal dmi_product) || exit 1

T=$(mktemp -d)
pass=0 fail=0
ok() {
  pass=$((pass + 1))
  echo "ok   $1"
}
bad() {
  fail=$((fail + 1))
  echo "FAIL $1"
}
expect() { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1: wanted '$3' in: $(printf '%s\n' "$2" | tail -n 15)" ;; esac }
reject() { case "$2" in *"$3"*) bad "$1: found '$3'" ;; *) ok "$1" ;; esac }
is() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1: got '$2', wanted '$3'"; fi; }

mkdir -p "$T/bin" "$T/ps/AC" "$T/ps/BAT0" "$T/psbat/AC"
echo 1 >"$T/ps/AC/online"
echo 0 >"$T/psbat/AC/online"
echo "$product" >"$T/dmi"
echo "Latitude 5580" >"$T/dmi-other"
for n in pl1-watch load-run uv-steps; do
  {
    printf '#!%s\nset -o nounset\nset -o pipefail\nboard=%s\nnixpkgs=/nixpkgs-of-the-shell\n' "$(command -v bash)" "$scripts/lib/board.py"
    sed 's/^STEP_S=.*/STEP_S=1/' "$scripts/thermal/$n.sh"
  } >"$T/bin/$n"
  chmod +x "$T/bin/$n"
done
PATH="$T/bin:$here/fakebin:$PATH"
export PATH PYTHONDONTWRITEBYTECODE=1

new() { # fresh state for the fakes in $w
  w=$(mktemp -d "$T/run.XXXXXX")
  export FAKE_DIR=$w
  echo 88 >"$w/pkg"
  echo 70/70/70/70/70 >"$w/kdrt"
  echo 4370 >"$w/rpm"
  echo quiet >"$w/mode"
  echo "$RAIL" >"$w/rail"
  : >"$w/journal"
  : >"$w/calls"
}
ns='mount --bind "$1" /sys/class/power_supply && mount --bind "$2" /sys/class/dmi/id/product_name && shift 2 && exec "$@"'
asroot() { # power_supply tree, DMI file, then env assignments and the command
  local ps=$1 dmi=$2
  shift 2
  unshare -Urm sh -c "$ns" sh "$ps" "$dmi" env "$@"
}
run() { # seconds before SIGINT (0 = none), then env assignments and the command; sets o, rc, calls
  local int=$1 pid guard
  shift
  setsid sh -c 'exec "$@"' sh unshare -Urm sh -c "$ns" sh "$T/ps" "$T/dmi" env --default-signal=INT "$@" >"$w/out" 2>&1 &
  pid=$!
  if [ "$int" -gt 0 ]; then
    sleep "$int"
    kill -INT -- "-$pid"
  fi
  # A background job starts with SIGINT ignored, hence --default-signal; this is the backstop.
  (
    sleep 90
    kill -KILL -- "-$pid" 2>/dev/null && echo "FAIL had to SIGKILL: $*"
  ) 2>/dev/null &
  guard=$!
  wait "$pid"
  rc=$?
  pkill -P "$guard" 2>/dev/null
  kill "$guard" 2>/dev/null
  o=$(cat "$w/out")
  calls=$(cat "$w/calls")
}
left() { if pgrep -f "$w/|$here/fakebin/" >/dev/null; then bad "$1: processes left: $(pgrep -af "$w/|$here/fakebin/" | cut -c1-120)"; else ok "$1: no process left"; fi; }
count() { printf '%s\n' "$1" | grep -c -- "$2"; }
# The fakes' voltage offset at the start of a run, and uv-probe's line for it.
RAIL="0xf4800123 0xf4800123"
RAILSAID="core 0xf4800123 -89.8 mV cache 0xf4800123 -89.8 mV"
uvcalls() { printf '%s\n' "$calls" | grep -E '^(uv-|stress-ng|ffmpeg)' | tr '\n' ';'; }
ARGV="--quiet --Summary --interval 5 --add msr0x64f,u32,package,raw,LimRsn --show Time_Of_Day_Seconds,Busy%,Bzy_MHz,PkgTmp,PkgWatt,CorWatt,GFXWatt"

echo "# pl1-watch"
new
o=$(pl1-watch 2>&1)
rc=$?
expect "pl1-watch, no arguments: usage" "$o" "usage: pl1-watch <limit-W> <log>"
is "pl1-watch, no arguments: rc 2" "$rc" 2
for a in "35" "0 $w/x.txt" "3x $w/x.txt" "35 $w/x.txt more" "sum" "sum $w/x.txt 0"; do
  # shellcheck disable=SC2086
  o=$(asroot "$T/ps" "$T/dmi" pl1-watch $a 2>&1)
  rc=$?
  [ "$rc" = 2 ] && [ ! -e "$w/turbostat" ] && [ ! -e "$w/x.txt" ] && ok "pl1-watch ${a/$w\//}: usage, rc 2, nothing run" || bad "pl1-watch $a: rc $rc: $o"
done
o=$(pl1-watch 35 "$w/t1.txt" 2>&1)
rc=$?
if [ "$(cat /sys/class/dmi/id/product_name)" = "$product" ]; then
  expect "pl1-watch, not root: not started" "$o" "pl1-watch: not started, turbostat needs root"
else
  expect "pl1-watch, another machine: not started" "$o" "pl1-watch: not started, this machine is"
fi
[ "$rc" = 1 ] && [ ! -e "$w/turbostat" ] && [ ! -e "$w/t1.txt" ] && ok "pl1-watch, refused: rc 1, turbostat never ran, no log" || bad "pl1-watch refused rc $rc"
o=$(asroot "$T/ps" "$T/dmi-other" pl1-watch 35 "$w/t1.txt" 2>&1)
rc=$?
expect "pl1-watch, another machine as root: not started" "$o" "pl1-watch: not started, this machine is 'Latitude 5580'"
[ "$rc" = 1 ] && [ ! -e "$w/turbostat" ] && ok "pl1-watch, another machine: rc 1, turbostat never ran" || bad "pl1-watch other machine rc $rc"
o=$(asroot "$T/ps" "$T/dmi" BOARD=nosuchboard pl1-watch 35 "$w/t1.txt" 2>&1)
rc=$?
expect "pl1-watch, BOARD without a file: not started" "$o" "pl1-watch: not started, no board file for BOARD=nosuchboard"
o=$(asroot "$T/ps" "$T/dmi" FAKE=nomsr pl1-watch 35 "$w/t1.txt" 2>&1)
rc=$?
expect "pl1-watch, turbostat without MSR columns: not started" "$o" "pl1-watch: not started, turbostat gives no Busy%"
[ "$rc" = 1 ] && [ ! -e "$w/t1.txt" ] && ok "pl1-watch, no MSR columns: rc 1, no log left" || bad "pl1-watch nomsr rc $rc"
o=$(asroot "$T/ps" "$T/dmi" pl1-watch 35 "$w/nodir/t1.txt" 2>&1)
rc=$?
expect "pl1-watch, no directory for the log: not started" "$o" "pl1-watch: not started, no directory for"

rm -f "$w/turbostat"
run 3 FAKE=rows pl1-watch 35 "$w/ok1.txt"
log=$(cat "$w/ok1.txt")
is "pl1-watch, Ctrl-C after the rows: rc 0" "$rc" 0
expect "pl1-watch: the head names the limit, the ceiling and the supply" "$(head -n 1 "$w/ok1.txt")" "== pl1-watch limit 35 W, ceiling 3600 MHz, 20"
expect "pl1-watch: on AC" "$(head -n 1 "$w/ok1.txt")" ", on AC"
expect "pl1-watch: sample count" "$log" "== result: 10 samples over 45 s, 8 loaded (Busy% >= 10)"
expect "pl1-watch: at the limit" "$log" "== at the limit (PkgWatt >= 34.5 and Bzy_MHz < 3550): 4 of 8 loaded = 50 %; loaded mean 33.9 W, 3500 MHz"
expect "pl1-watch: maxima" "$log" "== max PkgWatt 35.1, max PkgTmp 97 C"
expect "pl1-watch: limit bits" "$log" "PL1 4, PL2 1, PROCHOT or thermal 1"
expect "pl1-watch: result also on the terminal" "$o" "== at the limit"
is "pl1-watch: last line" "$(printf '%s\n' "$o" | tail -n 1)" "pl1-watch: done, 10 samples in $w/ok1.txt"
is "pl1-watch: turbostat argv" "$(tail -n 1 "$w/turbostat")" "$ARGV"
left pl1-watch
o=$(asroot "$T/ps" "$T/dmi" FAKE=rows timeout 10 pl1-watch 35 "$w/ok1.txt" 2>&1)
rc=$?
expect "pl1-watch, the log exists: not started" "$o" "pl1-watch: not started, $w/ok1.txt exists, not overwriting"
is "pl1-watch, the log exists: rc 1" "$rc" 1

run 3 FAKE=noadd pl1-watch 35 "$w/na1.txt"
log=$(cat "$w/na1.txt")
expect "pl1-watch, no 0x64F counter: noted in the log" "$log" "== LimRsn not logged: turbostat: msr 0x64f: no such counter here"
expect "pl1-watch, no 0x64F counter: still counted" "$log" "4 of 8 loaded = 50 %"
reject "pl1-watch, no 0x64F counter: no limit-bit line" "$log" "LimRsn samples"
reject "pl1-watch, no 0x64F counter: the main run drops --add" "$(tail -n 1 "$w/turbostat")" "--add"

unshare -Urm sh -c "$ns" sh "$T/psbat" "$T/dmi" env FAKE=rows timeout -s INT 4 "$T/bin/pl1-watch" 45 "$w/bat.txt" >/dev/null 2>&1
expect "pl1-watch on battery: the head says so" "$(head -n 1 "$w/bat.txt")" ", on battery"
expect "pl1-watch at 45 W: none of the rows is at the limit" "$(cat "$w/bat.txt")" "(PkgWatt >= 44.5 and Bzy_MHz < 3550): 0 of 8 loaded"

o=$(pl1-watch sum "$w/ok1.txt" 2>&1)
rc=$?
[ "$rc" = 0 ] && [ "$o" = "$(grep -A3 '^== result' "$w/ok1.txt")" ] && ok "pl1-watch sum: the run's own result lines, no root, limit from the head" || bad "pl1-watch sum rc $rc: $o"
o=$(pl1-watch sum "$w/ok1.txt" 36 2>&1)
expect "pl1-watch sum with a limit: counted against it" "$o" "(PkgWatt >= 35.5 and Bzy_MHz < 3550): 0 of 8 loaded"
o=$(pl1-watch sum "$w/nope.txt" 2>&1)
rc=$?
expect "pl1-watch sum, no such log: not started" "$o" "pl1-watch: not started, cannot read $w/nope.txt"
is "pl1-watch sum, no such log: rc 1" "$rc" 1
sed 1d "$w/ok1.txt" >"$w/old.txt"
o=$(pl1-watch sum "$w/old.txt" 2>&1)
rc=$?
expect "pl1-watch sum, a log without the head: asks for the limit" "$o" "names no limit in its first line; give it: pl1-watch sum $w/old.txt <limit-W>"
is "pl1-watch sum, a log without the head: rc 1" "$rc" 1
o=$(pl1-watch sum "$w/old.txt" 35 2>&1)
expect "pl1-watch sum, limit given, ceiling from the board file" "$o" "(PkgWatt >= 34.5 and Bzy_MHz < 3550): 4 of 8 loaded"
echo "== pl1-watch limit 35 W, ceiling 3600 MHz, nothing after" >"$w/empty.txt"
o=$(pl1-watch sum "$w/empty.txt" 2>&1)
rc=$?
expect "pl1-watch sum, no samples: not started" "$o" "pl1-watch: not started, no samples in $w/empty.txt"

echo "# load-run"
L="--lock $T/lock/lock --timer hold.timer"
short="--idle 2 --load 5 --cool 2"
new
o=$(load-run 2>&1)
rc=$?
expect "load-run, no arguments: usage" "$o" "usage: load-run [--lock <file>]"
expect "load-run, no arguments: the whole usage" "$o" 'The last line is "load-run: OK ..." or "load-run: STOPPED: ...".'
is "load-run, no arguments: rc 2" "$rc" 2
for a in "stress" "burn $w/a.txt" "--load 0 stress $w/a.txt" "--idle soon stress $w/a.txt" "--fan fast stress $w/a.txt" "--uv 10 stress $w/a.txt" "--uv -9x stress $w/a.txt" "--nosuch 1 stress $w/a.txt" "stress $w/a.txt more" "--frames 10 stress $w/a.txt" "--frames 0 x265v $w/a.txt" "--frames 1x x265v $w/a.txt" "sum" "sum a b c"; do
  # shellcheck disable=SC2086
  o=$(asroot "$T/ps" "$T/dmi" load-run $a 2>&1)
  rc=$?
  [ "$rc" = 2 ] && [ ! -s "$w/calls" ] && [ ! -e "$w/a.txt" ] && ok "load-run ${a//$w\//}: usage, rc 2, nothing called" || bad "load-run $a: rc $rc: $o"
done
refused() { # name, wanted text, then asroot's arguments
  local name=$1 want=$2
  shift 2
  o=$(asroot "$@" 2>&1)
  rc=$?
  expect "load-run, $name: not started" "$o" "load-run: not started, $want"
  [ "$rc" = 1 ] && [ ! -s "$w/calls" ] && [ ! -e "$w/a.txt" ] && [ ! -e "$w/a.txt.watts" ] && ok "load-run, $name: rc 1, nothing called, no log" || bad "load-run, $name: rc $rc, calls: $(cat "$w/calls")"
}
o=$(load-run stress "$w/a.txt" 2>&1)
rc=$?
[ "$rc" = 1 ] && [ ! -s "$w/calls" ] && [ ! -e "$w/a.txt" ] && ok "load-run, not root or another machine: rc 1, nothing called, no log" || bad "load-run unprivileged rc $rc: $o"
expect "load-run, not root or another machine: not started" "$o" "load-run: not started, "
refused "another machine" "this machine is 'Latitude 5580'" "$T/ps" "$T/dmi-other" load-run $L stress "$w/a.txt"
refused "BOARD without a file" "no board file for BOARD=nosuchboard" "$T/ps" "$T/dmi" BOARD=nosuchboard load-run stress "$w/a.txt"
refused "a mode the board has not" "turbo is not a thermal mode of this board: balanced,cool-bottom,quiet,performance" "$T/ps" "$T/dmi" load-run --mode turbo stress "$w/a.txt"
refused "a fan target out of range" "500 rpm is neither 0 nor 1000..6000" "$T/ps" "$T/dmi" load-run --fan 500 stress "$w/a.txt"
refused "an offset below the board file's floor" "-160 mV is outside -150..0" "$T/ps" "$T/dmi" load-run --uv -160 stress "$w/a.txt"
refused "no directory for the log" "no directory for $w/nodir/a.txt" "$T/ps" "$T/dmi" load-run stress "$w/nodir/a.txt"
: >"$w/b.txt.watts"
refused "the watts log exists" "$w/b.txt.watts exists, not overwriting" "$T/ps" "$T/dmi" load-run $L stress "$w/b.txt"
: >"$w/c.txt"
refused "the log exists" "$w/c.txt exists, not overwriting" "$T/ps" "$T/dmi" load-run $L stress "$w/c.txt"
# uid 0 in the namespace writes past any mode bits; a read-only mount refuses it as fs.protected_regular does.
printf '#!/bin/sh\nmount -t tmpfs -o ro tmpfs "$1" && shift && exec "$@"\n' >"$T/ro"
chmod +x "$T/ro"
mkdir "$w/ro"
# shellcheck disable=SC2086
refused "the log cannot be created" "$w/ro/a.txt cannot be created" "$T/ps" "$T/dmi" "$T/ro" "$w/ro" load-run $L stress "$w/ro/a.txt"
reject "the log cannot be created: the timer untouched" "$(cat "$w/calls")" "systemctl"

new
# shellcheck disable=SC2086
run 0 load-run $L $short stress "$w/a.txt"
log=$(cat "$w/a.txt")
is "stress: rc 0" "$rc" 0
is "stress: last line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: OK stress ran to its end, rc 0; logs $w/a.txt and $w/a.txt.watts"
is "stress: the log file ends the same way" "$(tail -n 1 "$w/a.txt")" "$(printf '%s\n' "$o" | tail -n 1)"
expect "stress: head" "$(head -n 1 "$w/a.txt")" "== load-run stress 20"
expect "stress: head carries the conditions" "$(head -n 1 "$w/a.txt")" ", on AC, sensors cpu/skin/mem/ngff/gpu"
expect "stress: the load line" "$log" "== load: stress-ng --cpu 0 --timeout 5"
expect "stress: the phases" "$log" "== phases: idle 2 s, load 5 s, cool 2 s, a sample every 1 s"
expect "stress: the guards of the board file" "$log" "== guard pkg=97,skin=95 on two samples in a row; hot from 95 C"
expect "stress: mode read" "$log" "== mode quiet (raw 0x04)"
expect "stress: the cached row in the log" "$log" "== cached row:      k1 20 k2 13 PL1 45 W PL2 45 W"
expect "stress: the offset the run was taken at is in the log" "$log" "== offset: $RAILSAID"
reject "stress: without --uv the offset is never written" "$calls" "uv-set"
is "stress: timer stopped first, started last" "$(printf '%s\n' "$calls" | grep systemctl | tr '\n' ';')" "systemctl is-active --quiet hold.timer;systemctl stop hold.timer;systemctl start hold.timer;"
is "stress: systemctl stop ahead of every EC tool, start after" "$(printf '%s\n' "$calls" | sed -n '2p;$p' | tr '\n' ';')" "systemctl stop hold.timer;systemctl start hold.timer;"
expect "stress: the EC tools take the lock, not the timer" "$calls" "ec-fan --lock $T/lock/lock mode"
expect "stress: ec-pl show" "$calls" "ec-pl --lock $T/lock/lock show"
expect "stress: samples through fan-log once" "$calls" "fan-log --lock $T/lock/lock once"
reject "stress: no tool is given the timer" "$(printf '%s\n' "$calls" | grep -v '^systemctl')" "hold.timer"
reject "stress: the fan is never held" "$calls" "ec-fan --lock $T/lock/lock set"
reject "stress: the mode is never set" "$calls" "mode quiet"
expect "stress: load argv" "$calls" "stress-ng --cpu 0 --timeout 5"
expect "stress: load end, rc 0" "$log" "rc 0 (a full run gives 0)"
expect "stress: result, load" "$log" "rc 0, guard quiet"
expect "stress: result, pkg and every sensor" "$log" "== pkg max 88 C, 0 of "
expect "stress: result, sensors by name" "$log" "load samples at >= 95 C; sensor max cpu 70 skin 70 mem 70 ngff 70 gpu 70 C"
expect "stress: result, fan" "$log" "== fan in the last 60 s of the load: 4370-4370 rpm; "
expect "stress: result, fan near its max" "$log" "load samples within 100 rpm of the max 4370"
expect "stress: result, watts" "$log" "PkgWatt mean 42.0 (42.0-42.0), 3590 MHz, PL1 bit in 0"
expect "stress: timer line" "$log" "== hold.timer: started again"
expect "stress: the watts log is pl1-watch's, at the row's PL1" "$(head -n 1 "$w/a.txt.watts")" "== pl1-watch limit 45 W, ceiling 3600 MHz"
expect "stress: the watts log closed by pl1-watch itself" "$(cat "$w/a.txt.watts")" "== result: "
is "stress: turbostat argv" "$(tail -n 1 "$w/turbostat")" "$ARGV"
n=$(count "$log" '^[0-9]*s pkg 88C kdrt 70/70/70/70/70 rpm 4370')
[ "$n" -ge 7 ] && ok "stress: $n sample lines" || bad "stress: $n sample lines"
left stress
s=$(load-run sum "$w/a.txt" 2>&1)
rc=$?
[ "$rc" = 0 ] && [ "$s" = "$(grep -A3 '^== load: [0-9]' "$w/a.txt")" ] && ok "sum: the run's own result lines, no root" || bad "sum rc $rc: $s"
s=$(load-run sum "$w/a.txt" "$w/a.txt.watts" 2>&1)
expect "sum with the watts log named" "$s" "PkgWatt mean 42.0"
s=$(load-run sum "$w/nope.txt" 2>&1)
rc=$?
expect "sum, no such log: not started" "$s" "load-run: not started, cannot read $w/nope.txt"
is "sum, no such log: rc 1" "$rc" 1
s=$(load-run sum "$w/a.txt.watts" "$w/a.txt.watts" 2>&1)
rc=$?
expect "sum, not a load-run log: not started" "$s" "load-run: not started, $w/a.txt.watts is not a load-run log"

new
# shellcheck disable=SC2086
run 0 FAKE_W=34.90 FAKE_LIM=0x3d000400 FAKE_PL1=35 load-run $short stress "$w/a.txt"
log=$(cat "$w/a.txt")
is "no lock, no timer: rc 0" "$rc" 0
reject "no lock, no timer: no systemctl" "$calls" "systemctl"
reject "no lock, no timer: no --lock passed on" "$calls" "--lock"
reject "no lock, no timer: no timer line" "$log" "started again"
expect "PL1 35 in the row: pl1-watch runs at 35" "$(head -n 1 "$w/a.txt.watts")" "== pl1-watch limit 35 W"
reject "PL1 bit set: counted" "$log" "PL1 bit in 0"
expect "PL1 bit set: watts" "$log" "PkgWatt mean 34.9 (34.9-34.9)"

new
# shellcheck disable=SC2086
run 0 load-run $L $short x265 "$w/a.txt"
is "x265: rc 0" "$rc" 0
expect "x265: load argv" "$calls" "ffmpeg -hide_banner -nostdin -loglevel error -f lavfi -i testsrc2=size=3840x2160:rate=30 -c:v libx265 -preset slow -f null -"
expect "x265: ended by its time limit" "$o" "rc 124 (a full run gives 124)"
is "x265: last line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: OK x265 ran to its end, rc 124; logs $w/a.txt and $w/a.txt.watts"
left x265

FF="ffmpeg -hide_banner -nostdin -loglevel error -f lavfi -i testsrc2=size=3840x2160:rate=30 -frames:v"
H=c47facc74120734afda477f2befe9c6bc355e8214443d0ed78e1e6551a369f57
new
# shellcheck disable=SC2086
run 0 load-run $L $short --frames 48 x265v "$w/a.txt"
log=$(cat "$w/a.txt")
is "x265v: rc 0" "$rc" 0
expect "x265v: load argv" "$calls" "$FF 48 -c:v libx265 -preset slow -f hash -hash sha256 -"
expect "x265v: under its time limit" "$log" "== load: timeout 5 ffmpeg"
expect "x265v: the phases name the frames" "$log" "== phases: idle 2 s, load 48 frames in at most 5 s, cool 2 s"
expect "x265v: the hash in the log" "$log" "== hash sha256 $H"
expect "x265v: rc 0 is the full run" "$log" "rc 0 (a full run gives 0)"
is "x265v: last line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: OK x265v ran to its end, rc 0; logs $w/a.txt and $w/a.txt.watts"
left x265v

new
# shellcheck disable=SC2086
run 0 load-run $L --idle 1 --cool 1 x265v "$w/a.txt"
log=$(cat "$w/a.txt")
expect "x265v without --frames and --load: 3000 frames" "$calls" "$FF 3000 -c:v"
expect "x265v without --frames and --load: 1800 s" "$log" "== load: timeout 1800 ffmpeg"

new
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L --idle 1 --load 2 --cool 1 x265v "$w/a.txt"
is "x265v at its time limit: rc 1" "$rc" 1
expect "x265v at its time limit: STOPPED says so" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the load hit its time limit of 2 s; logs"
reject "x265v at its time limit: no hash" "$o" "== hash"
left "x265v at its time limit"

new
# shellcheck disable=SC2086
run 0 load-run $L $short verify "$w/a.txt"
log=$(cat "$w/a.txt")
is "verify: rc 0" "$rc" 0
expect "verify: load argv" "$calls" "stress-ng --cpu 0 --verify --timeout 5 --metrics-brief"
expect "verify: the bogo/s in the log" "$log" "== verify: 8365.44 bogo/s"
is "verify: last line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: OK verify ran to its end, rc 0; logs $w/a.txt and $w/a.txt.watts"

new
# shellcheck disable=SC2086
run 0 FAKE_VERIFY_FAIL=1 load-run $L $short verify "$w/a.txt"
is "verify, a check fails: rc 1" "$rc" 1
expect "verify, a check fails: stress-ng's line in the log" "$o" "== verify: stress-ng: fail:  ["
expect "verify, a check fails: STOPPED with the rc" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the load ended with rc 2, a full run gives 0; logs"

new
# shellcheck disable=SC2086
run 0 FAKE_NIX_S=4 load-run $L --idle 2 --cool 2 build "$w/a.txt"
is "build: rc 0" "$rc" 0
expect "build: argv from the shell's nixpkgs, a new value per run" "$calls" 'nix --extra-experimental-features nix-command build --no-link --impure --expr (import /nixpkgs-of-the-shell {}).ffmpeg-headless.overrideAttrs (_: { LOAD_RUN = "'
expect "build: its time limit is 1500 s if not given" "$o" "== load: timeout 1500 nix "
expect "build: rc 0" "$o" "rc 0 (a full run gives 0)"
left build

new
# shellcheck disable=SC2086
run 0 load-run $L --idle 1 --load 3 --cool 1 idle "$w/a.txt"
is "idle: rc 0" "$rc" 0
expect "idle: the load is a sleep" "$o" "== load: sleep 3"
reject "idle: no stress-ng" "$calls" "stress-ng"
expect "idle: last line" "$o" "load-run: OK idle ran to its end, rc 0"

guarded() { # name, wanted guard line; the fakes' state is set by the caller
  is "$1: rc 1" "$rc" 1
  expect "$1: the guard line" "$o" "$2"
  expect "$1: in the result" "$o" "guard fired"
  expect "$1: STOPPED last, naming the guard and the logs" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: guard:"
  expect "$1: the logs stay" "$(printf '%s\n' "$o" | tail -n 1)" "; logs $w/a.txt and $w/a.txt.watts stay"
  expect "$1: timer started again" "$o" "== hold.timer: started again"
  expect "$1: the watts log closed" "$(cat "$w/a.txt.watts")" "== result: "
  left "$1"
}
new
echo 98 >"$w/pkg.5"
echo 98 >"$w/pkg.6"
echo 98 >"$w/pkg.7"
echo 98 >"$w/pkg.8"
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L $short stress "$w/a.txt"
guarded "guard, pkg" "== guard: pkg 98 C on two samples at "
expect "guard, pkg: pkg max" "$o" "== pkg max 98 C, "

new
for n in 5 6 7 8; do echo 70/96/70/70/70 >"$w/kdrt.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L $short stress "$w/a.txt"
guarded "guard, EC sensor 1" "== guard: skin 96 C on two samples at "
expect "guard, EC sensor 1: in the sensor maxima" "$o" "sensor max cpu 70 skin 96 mem"

new
echo 70/96/70/70/70 >"$w/kdrt.5"
echo 70/70/99/99/99 >"$w/kdrt.6"
# shellcheck disable=SC2086
run 0 load-run $L $short stress "$w/a.txt"
is "one sample over the guard, and sensors that have none: rc 0" "$rc" 0
expect "one sample over the guard: guard quiet" "$o" "guard quiet"

new
for n in 5 6 7 8 9; do echo "70/?/70/70/70" >"$w/kdrt.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L $short stress "$w/a.txt"
is "a guarded sensor unread three times: rc 1" "$rc" 1
expect "a guarded sensor unread three times: load killed" "$o" "== guard: three samples in a row without a guarded value at "
expect "a guarded sensor unread: the partial samples are logged" "$o" "s pkg 88C kdrt 70/?/70/70/70 rpm 4370"
left "sensor unread"

new
for n in 5 6 7 8 9; do echo "70/70/70/70/?" >"$w/kdrt.$n"; done
# shellcheck disable=SC2086
run 0 load-run $L $short stress "$w/a.txt"
is "a sensor without a guard unread: the run goes on, rc 0" "$rc" 0

new
# shellcheck disable=SC2086
(
  sleep 5
  : >"$w/fanlog-fail"
) &
run 0 FAKE_LOAD_S=1000 load-run $L $short stress "$w/a.txt"
is "fan-log stops three times: rc 1" "$rc" 1
expect "fan-log stops: its last line is logged" "$o" "s no sample: fan-log: STOPPED: cmd 0xf0: EC busy after 5 s"
expect "fan-log stops three times: load killed" "$o" "three samples in a row without a guarded value"
left "fan-log stops"

cooler() { echo 60/60/60/60/60 >"$w/kdrt"; } # below the hold guards
new
cooler
# shellcheck disable=SC2086
run 0 load-run $L $short --fan 3000 stress "$w/a.txt"
log=$(cat "$w/a.txt")
is "--fan 3000: rc 0" "$rc" 0
expect "--fan: the hold guards of the board file" "$log" "== guard pkg=92,skin=85,mem=65,ngff=65 on two samples in a row"
expect "--fan: said in the phases" "$log" "; fan held at 3000 rpm during the load"
is "--fan: set after the idle part, auto at the load's end, once each" "$(printf '%s\n' "$calls" | grep -E 'ec-fan .*(set|auto)|stress-ng' | tr '\n' ';')" "ec-fan --lock $T/lock/lock set 3000;stress-ng --cpu 0 --timeout 5;ec-fan --lock $T/lock/lock auto;"
expect "--fan: both lines in the log" "$log" "== ec-fan: OK EC fan loop on"
n=$(printf '%s\n' "$log" | grep 'EC fan loop on\|load end' | tr '\n' ';')
expect "--fan: the loop is back before the cool-down" "$n" "== ec-fan: OK EC fan loop on;== load end"

new
cooler
for n in 5 6 7 8; do echo 60/60/66/60/60 >"$w/kdrt.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L $short --fan 3000 stress "$w/a.txt"
guarded "--fan, mem over its hold guard" "== guard: mem 66 C on two samples at "
expect "--fan, guard: loop back on" "$calls" "ec-fan --lock $T/lock/lock auto"

new
cooler
# shellcheck disable=SC2086
run 0 FAKE_FAIL=set-set load-run $L $short --fan 3000 stress "$w/a.txt"
is "--fan, ec-fan set stops: rc 1" "$rc" 1
expect "--fan, ec-fan set stops: STOPPED with its line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: ec-fan set 3000: ec-fan: STOPPED: cmd 0x2e: EC busy"
reject "--fan, ec-fan set stops: no load" "$calls" "stress-ng"
expect "--fan, ec-fan set stops: the loop is asked back all the same" "$calls" "ec-fan --lock $T/lock/lock auto"
reject "--fan, ec-fan set stops: no result lines" "$o" "== result: the load never started"
left "--fan set stops"

new
cooler
# shellcheck disable=SC2086
run 0 FAKE_FAIL=auto load-run $L $short --fan 3000 stress "$w/a.txt"
is "--fan, ec-fan auto stops: rc 1" "$rc" 1
expect "--fan, ec-fan auto stops: STOPPED says what to run" "$(printf '%s\n' "$o" | tail -n 1)" 'load-run: STOPPED: the EC fan loop may still be off, run `ec-fan auto`; logs'

new
# shellcheck disable=SC2086
run 0 load-run $L $short --mode performance stress "$w/a.txt"
log=$(cat "$w/a.txt")
is "--mode performance: rc 0" "$rc" 0
is "--mode: read, set, and the old one set again last" "$(printf '%s\n' "$calls" | grep 'ec-fan .* mode' | sed "s|--lock $T/lock/lock ||" | tr '\n' ';')" "ec-fan mode;ec-fan mode performance;ec-fan mode quiet;"
expect "--mode: set line in the log" "$log" "== ec-fan: OK mode performance (raw 0x08)"
expect "--mode: restore line in the log" "$log" "== restore: ec-fan: OK mode quiet (raw 0x04)"
is "--mode: the EC is left in the old mode" "$(cat "$w/mode")" quiet

new
# shellcheck disable=SC2086
run 0 load-run $L $short --mode quiet stress "$w/a.txt"
is "--mode quiet on an EC in quiet: rc 0" "$rc" 0
is "--mode quiet on an EC in quiet: read only" "$(count "$calls" 'ec-fan .* mode')" 1

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=mode-set load-run $L $short --mode performance stress "$w/a.txt"
is "--mode, the set stops: rc 1" "$rc" 1
expect "--mode, the set stops: STOPPED with its line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: ec-fan mode performance: ec-fan: STOPPED:"
reject "--mode, the set stops: no load" "$calls" "stress-ng"
reject "--mode, the set stops: nothing to put back" "$o" "== restore:"

new
echo "?" >"$w/mode"
# shellcheck disable=SC2086
run 0 load-run $L $short --mode performance stress "$w/a.txt"
expect "--mode on an EC whose mode is unknown: STOPPED, nothing set" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the EC's thermal mode reads mode ? (raw 0x00), there is no mode to put back"
reject "--mode on an unknown mode: no set" "$calls" "mode performance"

new
cooler
# shellcheck disable=SC2086
run 5 FAKE_LOAD_S=1000 load-run $L $short --mode performance --fan 3000 stress "$w/a.txt"
is "Ctrl-C in the load: rc 1" "$rc" 1
expect "Ctrl-C in the load: noted" "$o" "== interrupted at "
expect "Ctrl-C in the load: STOPPED last" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: interrupted at "
expect "Ctrl-C in the load: result lines still printed" "$o" "== load: "
expect "Ctrl-C in the load: loop back on" "$calls" "ec-fan --lock $T/lock/lock auto"
is "Ctrl-C in the load: the old mode back" "$(cat "$w/mode")" quiet
expect "Ctrl-C in the load: timer started again" "$o" "== hold.timer: started again"
expect "Ctrl-C in the load: the watts log closed" "$(cat "$w/a.txt.watts")" "== result: "
left "Ctrl-C in the load"

new
# shellcheck disable=SC2086
run 2 FAKE_LOAD_S=1000 load-run $L --idle 30 --load 5 --cool 2 stress "$w/a.txt"
is "Ctrl-C in the idle part: rc 1" "$rc" 1
reject "Ctrl-C in the idle part: the load never ran" "$calls" "stress-ng"
reject "Ctrl-C in the idle part: no result lines" "$o" "== result:"
expect "Ctrl-C in the idle part: STOPPED last" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: interrupted at "
expect "Ctrl-C in the idle part: timer started again" "$o" "== hold.timer: started again"
left "Ctrl-C in the idle part"

new
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=3 FAKE_LOAD_RC=3 load-run $L $short stress "$w/a.txt"
is "the load ends with another rc: rc 1" "$rc" 1
expect "the load ends with another rc: STOPPED says both" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the load ended with rc 3, a full run gives 0; logs"
expect "the load ends with another rc: result lines printed" "$o" "rc 3, guard quiet"

new
# shellcheck disable=SC2086
run 0 FAKE_TIMER_RC=3 load-run $L $short stress "$w/a.txt"
is "timer inactive before: rc 0" "$rc" 0
expect "timer inactive before: left stopped" "$o" "== hold.timer: was not active, left stopped"
reject "timer inactive before: no start" "$calls" "systemctl start"

new
# shellcheck disable=SC2086
run 0 FAKE_START_RC=1 load-run $L $short stress "$w/a.txt"
is "the timer does not start again: rc 1" "$rc" 1
expect "the timer does not start again: STOPPED says it is left stopped" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: hold.timer could not be started again, it is left stopped; logs"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=pl load-run $L $short stress "$w/a.txt"
is "ec-pl stops: rc 1" "$rc" 1
expect "ec-pl stops: STOPPED with its line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: ec-pl show: ec-pl: STOPPED: canary"
reject "ec-pl stops: no load, no watts log" "$calls$(ls "$w")" "stress-ng"
expect "ec-pl stops: timer started again" "$o" "== hold.timer: started again"

new
# shellcheck disable=SC2086
run 0 FAKE_PL1= load-run $L $short stress "$w/a.txt"
expect "a cached row without a PL1: STOPPED" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: ec-pl show gave no PL1 in its cached row"

new
# shellcheck disable=SC2086
run 0 FAKE=nomsr load-run $L $short stress "$w/a.txt"
is "pl1-watch refuses: rc 1" "$rc" 1
expect "pl1-watch refuses: STOPPED carries its line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: pl1-watch wrote no $w/a.txt.watts: pl1-watch: not started, turbostat gives no Busy%"
reject "pl1-watch refuses: no load" "$calls" "stress-ng"
left "pl1-watch refuses"

W="0xf4800123 0xf4800123"
new
# shellcheck disable=SC2086
run 0 load-run $L $short --uv 0 stress "$w/a.txt"
log=$(cat "$w/a.txt")
is "--uv 0: rc 0" "$rc" 0
is "--uv: read, the words written back once, the offset, the load, the words again" "$(uvcalls)" "uv-probe rail;uv-set raw $W;uv-set 0;stress-ng --cpu 0 --timeout 5;uv-set raw $W;"
expect "--uv: said in the phases" "$log" "; core and cache at 0 mV for the whole run"
expect "--uv: the set line in the log" "$log" "== uv-set: OK core and cache at +0 mV; until the next reset"
expect "--uv: the restore line in the log" "$log" "== restore: uv-set: OK core -89.8 mV, cache -89.8 mV; until the next reset"
is "--uv: the offset is left as it was read" "$(cat "$w/rail")" "$RAIL"
is "--uv: the timer is started after the offset is back" "$(printf '%s\n' "$calls" | tail -n 2 | tr '\n' ';')" "uv-set raw $W;systemctl start hold.timer;"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=rail load-run $L $short stress "$w/a.txt"
is "the offset does not read, no --uv: the run goes on, rc 0" "$rc" 0
expect "the offset does not read, no --uv: said in the log" "$o" "== offset not read: uv-probe: STOPPED: core: OC mailbox busy after 1000 polls"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=rail load-run $L $short --uv -50 stress "$w/a.txt"
is "--uv, the offset does not read: rc 1" "$rc" 1
expect "--uv, the offset does not read: STOPPED with uv-probe's line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the offset could not be read: uv-probe: STOPPED: core: OC mailbox busy"
reject "--uv, the offset does not read: nothing set, no load" "$calls" "uv-set
stress-ng"
is "--uv, the offset does not read: no uv-set, no load" "$(uvcalls)" "uv-probe rail;"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=uv-raw load-run $L $short --uv -50 stress "$w/a.txt"
is "--uv, the words read are not taken back: rc 1" "$rc" 1
expect "--uv, the words read are not taken back: STOPPED before any change" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: uv-set raw $W, the words just read: uv-set: STOPPED: cache: write not accepted"
is "--uv, the words read are not taken back: no offset set, no load, no second try" "$(uvcalls)" "uv-probe rail;uv-set raw $W;"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=uv-set load-run $L $short --uv -50 stress "$w/a.txt"
is "--uv, the set stops at the cache plane: rc 1" "$rc" 1
expect "--uv, the set stops: STOPPED with uv-set's line" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: uv-set -50: uv-set: STOPPED: cache: write not accepted; core -49.8 mV, cache -89.8 mV now; logs"
is "--uv, the set stops: no load, the words read set again" "$(uvcalls)" "uv-probe rail;uv-set raw $W;uv-set -50;uv-set raw $W;"
is "--uv, the set stops: the core plane is back" "$(cat "$w/rail")" "$RAIL"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=uv-raw2 load-run $L $short --uv -50 stress "$w/a.txt"
is "--uv, the restore is refused: rc 1" "$rc" 1
expect "--uv, the restore is refused: the load ran" "$o" "rc 0, guard quiet"
expect "--uv, the restore is refused: STOPPED names the offset that was read" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: the voltage offset is not the one read at the start ($RAILSAID); logs"
expect "--uv, the restore is refused: timer started again all the same" "$o" "== hold.timer: started again"

new
# shellcheck disable=SC2086
run 5 FAKE_LOAD_S=1000 load-run $L $short --uv -50 stress "$w/a.txt"
is "--uv, Ctrl-C in the load: rc 1" "$rc" 1
expect "--uv, Ctrl-C in the load: STOPPED last" "$(printf '%s\n' "$o" | tail -n 1)" "load-run: STOPPED: interrupted at "
is "--uv, Ctrl-C in the load: the offset is back" "$(cat "$w/rail")" "$RAIL"
is "--uv, Ctrl-C in the load: the restore is the last undervolt call" "$(printf '%s\n' "$calls" | grep '^uv-' | tail -n 1)" "uv-set raw $W"
left "--uv, Ctrl-C in the load"

new
for n in 5 6 7 8; do echo 98 >"$w/pkg.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1000 load-run $L $short --uv -50 stress "$w/a.txt"
guarded "--uv, guard" "== guard: pkg 98 C on two samples at "
is "--uv, guard: the offset is back" "$(cat "$w/rail")" "$RAIL"

unshare -Urm sh -c "$ns" sh "$T/psbat" "$T/dmi" env "$T/bin/load-run" --idle 1 --load 2 --cool 1 idle "$w/bat.txt" >/dev/null 2>&1
expect "on battery: the head says so" "$(head -n 1 "$w/bat.txt")" ", on battery, sensors"

echo "# uv-steps"
STEP="--idle 1 --cool 1 --load 5"
SLOW="--idle 1 --cool 1 --load 60"
ENC="$FF 3000 -c:v libx265 -preset slow -f hash -hash sha256 -"
H16=${H:0:16}
new
o=$(uv-steps 2>&1)
rc=$?
expect "uv-steps, no arguments: usage" "$o" "usage: uv-steps [--stress] [--load <s>] [--frames <n>] [--idle <s>] [--cool <s>]"
expect "uv-steps, no arguments: the whole usage" "$o" 'The last line is "uv-steps: OK ..." or "uv-steps: STOPPED: ...".'
is "uv-steps, no arguments: rc 2" "$rc" 2
for a in "-60" "-60 -100" "60 -100 $w/a.log" "-60 -1x0 $w/a.log" "-060 -100 $w/a.log" "--load 0 -60 -70 $w/a.log" "--load x -60 -70 $w/a.log" "--load 5 -60 -70" "-60 -70 $w/a.log more" "--frames 0 -60 -70 $w/a.log" "--frames 10 --stress -60 -70 $w/a.log" "--stress --frames 10 -60 -70 $w/a.log" "--idle x -60 -70 $w/a.log" "--fan fast -60 -70 $w/a.log" "-60 -70 $w/a.log --stress"; do
  # shellcheck disable=SC2086
  o=$(asroot "$T/ps" "$T/dmi" uv-steps $a 2>&1)
  rc=$?
  [ "$rc" = 2 ] && [ ! -s "$w/calls" ] && [ ! -e "$w/a.log" ] && ok "uv-steps ${a//$w\//}: usage, rc 2, nothing called" || bad "uv-steps $a: rc $rc: $o"
done
srefused() { # name, wanted text, calls wanted, then asroot's arguments
  local name=$1 want=$2 called=$3
  shift 3
  : >"$w/calls"
  o=$(asroot "$@" 2>&1)
  rc=$?
  expect "uv-steps, $name: not started" "$o" "uv-steps: not started, $want"
  [ "$rc" = 1 ] && [ "$(tr '\n' ';' <"$w/calls")" = "$called" ] && [ ! -e "$w/a.log" ] && [ ! -e "$w/a.log.0" ] && ok "uv-steps, $name: rc 1, no offset set, no log" || bad "uv-steps, $name: rc $rc, calls: $(cat "$w/calls")"
}
o=$(uv-steps -60 -70 "$w/a.log" 2>&1)
rc=$?
[ "$rc" = 1 ] && [ ! -s "$w/calls" ] && [ ! -e "$w/a.log" ] && ok "uv-steps, not root or another machine: rc 1, nothing called, no log" || bad "uv-steps unprivileged rc $rc: $o"
expect "uv-steps, not root or another machine: not started" "$o" "uv-steps: not started, "
srefused "another machine" "this machine is 'Latitude 5580'" "" "$T/ps" "$T/dmi-other" uv-steps -60 -70 "$w/a.log"
srefused "BOARD without a file" "no board file for BOARD=nosuchboard" "" "$T/ps" "$T/dmi" BOARD=nosuchboard uv-steps -60 -70 "$w/a.log"
srefused "a walk that goes up" "the walk goes down, and -100 mV is below -60 mV" "" "$T/ps" "$T/dmi" uv-steps -100 -60 "$w/a.log"
srefused "an end below the board file's floor" "-160 mV is outside -150..0" "" "$T/ps" "$T/dmi" uv-steps -140 -160 "$w/a.log"
srefused "no directory for the log" "no directory for $w/nodir/a.log" "" "$T/ps" "$T/dmi" uv-steps -60 -70 "$w/nodir/a.log"
J="journalctl -k -b -q --no-pager;"
srefused "no kernel log" "journalctl gave no kernel log of this boot, a machine check would go unseen" "$J" "$T/ps" "$T/dmi" FAKE_JOURNAL_FAIL=1 uv-steps -60 -70 "$w/a.log"
rm -f "$w/journals"
srefused "the offset does not read" "the offset could not be read: uv-probe: STOPPED: core: OC mailbox busy after 1000 polls" "${J}uv-probe rail;" "$T/ps" "$T/dmi" FAKE_FAIL=rail uv-steps -60 -70 "$w/a.log"
: >"$w/c.log"
o=$(asroot "$T/ps" "$T/dmi" uv-steps -60 -70 "$w/c.log" 2>&1)
expect "uv-steps, the log exists: not started" "$o" "uv-steps: not started, $w/c.log exists, not overwriting"
mkdir "$w/ro"
srefused "the log cannot be created" "$w/ro/a.log cannot be created" "${J}uv-probe rail;" "$T/ps" "$T/dmi" "$T/ro" "$w/ro" uv-steps -60 -70 "$w/ro/a.log"

onestep() { echo "uv-probe rail;uv-set raw $W;uv-set $1;$2;uv-set raw $W;uv-probe rail;"; }
new
# shellcheck disable=SC2086
run 0 uv-steps $STEP $L -60 -80 "$w/a.log"
log=$(cat "$w/a.log")
is "walk -60 to -80: rc 0" "$rc" 0
is "walk: last line" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: OK every step passed, -60 to -80 mV (3); the offset is back at $RAILSAID; log $w/a.log"
is "walk: the log file ends the same way" "$(tail -n 1 "$w/a.log")" "$(printf '%s\n' "$o" | tail -n 1)"
is "walk: the offset read, then a load-run per step, 0 mV first, each read again after" "$(uvcalls)" "uv-probe rail;$(onestep 0 "$ENC")$(onestep -60 "$ENC")$(onestep -70 "$ENC")$(onestep -80 "$ENC")"
expect "walk: head" "$(head -n 1 "$w/a.log")" "== uv-steps 20"
expect "walk: head carries the conditions" "$(head -n 1 "$w/a.log")" ", on AC"
expect "walk: the walk line names the step" "$log" "== walk: -60 to -80 mV in 10 mV steps; a step is load-run --lock $T/lock/lock --timer hold.timer --idle 1 --cool 1 --load 5 --uv <mV> x265v $w/a.log.<mV>"
expect "walk: the offset and the machine-check count at the start" "$log" "== at the start: $RAILSAID; 0 machine-check lines in the kernel log"
expect "walk: the reference start line" "$log" " start 0 reference"
expect "walk: the reference pass line, hash, watts and MHz" "$log" " pass 0 sha256 $H16 42.0 W 3590 MHz"
is "walk: a start line per step" "$(count "$log" ' start -[678]0$')" 3
is "walk: a pass line per step" "$(count "$log" " pass -[678]0 sha256 $H16 42.0 W 3590 MHz\$")" 3
reject "walk: no FAIL line" "$log" " FAIL "
for mv in 0 -60 -70 -80; do
  [ -e "$w/a.log.$mv" ] && [ -e "$w/a.log.$mv.watts" ] || bad "walk: no step logs for $mv mV"
done
expect "walk: a step's log is load-run's, with the hash" "$(cat "$w/a.log.-70")" "== hash sha256 $H"
expect "walk: a step's log ends OK" "$(tail -n 1 "$w/a.log.-70")" "load-run: OK x265v ran to its end, rc 0; logs $w/a.log.-70 and $w/a.log.-70.watts"
expect "walk: the step is taken at its offset" "$(cat "$w/a.log.-70")" "; core and cache at -70 mV for the whole run"
is "walk: the timer stopped and started once per step" "$(count "$calls" '^systemctl start hold.timer$')" 4
is "walk: the offset is left as it was read" "$(cat "$w/rail")" "$RAIL"
left walk

new
# shellcheck disable=SC2086
run 0 uv-steps $STEP --frames 48 -60 -75 "$w/a.log"
is "walk -60 to -75: the last step is -70" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: OK every step passed, -60 to -70 mV (2); the offset is back at $RAILSAID; log $w/a.log"
expect "walk with --frames 48: passed on" "$calls" "$FF 48 -c:v"
reject "walk with --frames 48: not 3000" "$calls" "$FF 3000"
reject "walk without --lock and --timer: none passed on" "$calls" "systemctl"

new
printf 'kernel: mce: [Hardware Error]: Machine check events logged\nkernel: mce: [Hardware Error]: Machine check events logged\n' >"$w/journal"
# shellcheck disable=SC2086
run 0 uv-steps $STEP -60 -60 "$w/a.log"
is "machine-check lines from before the walk: rc 0" "$rc" 0
expect "machine-check lines from before the walk: counted at the start" "$o" "; 2 machine-check lines in the kernel log"

new
# shellcheck disable=SC2086
run 0 FAKE_HASH_AT=3 uv-steps $STEP -60 -80 "$w/a.log"
log=$(cat "$w/a.log")
is "another hash in the second step: rc 1" "$rc" 1
expect "another hash: noted, with the second encode" "$log" " hash -70 0f3c9a6c3f1a7d2e is not the reference $H16; encoding at 0 mV again"
expect "another hash: the FAIL line" "$log" " FAIL -70 hash 0f3c9a6c3f1a7d2e against the reference $H16, which a second encode at 0 mV gave again"
expect "another hash: STOPPED last, with the last pass" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the step at -70 mV failed, hash 0f3c9a6c3f1a7d2e against the reference $H16, which a second encode at 0 mV gave again; last pass -60 mV; log $w/a.log stays"
is "another hash: the second encode at 0 mV, then the walk ends" "$(uvcalls)" "uv-probe rail;$(onestep 0 "$ENC")$(onestep -60 "$ENC")$(onestep -70 "$ENC")$(onestep 0 "$ENC")"
[ -e "$w/a.log.0-again" ] && ok "another hash: the second encode has its own log" || bad "another hash: no $w/a.log.0-again"
is "another hash: the offset is back" "$(cat "$w/rail")" "$RAIL"
left "another hash"

new
# shellcheck disable=SC2086
run 0 FAKE_HASH_AT="2 3" uv-steps $STEP -60 -80 "$w/a.log"
is "the second encode at 0 mV differs too: rc 1" "$rc" 1
expect "the second encode differs too: STOPPED without a verdict" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the encode is not deterministic here, 0 mV gave $H16 then 0f3c9a6c3f1a7d2e; log $w/a.log stays"
reject "the second encode differs too: no FAIL line" "$o" " FAIL "
reject "the second encode differs too: no step passed" "$o" " pass -60"

new
# shellcheck disable=SC2086
run 0 FAKE_LOAD_RC=1 uv-steps $STEP -60 -80 "$w/a.log"
is "ffmpeg fails in the reference: rc 1" "$rc" 1
expect "ffmpeg fails in the reference: STOPPED with load-run's line" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the reference encode at 0 mV: load-run: STOPPED: the load ended with rc 1, a full run gives 0; logs $w/a.log.0 and $w/a.log.0.watts stay; log $w/a.log stays"
is "ffmpeg fails in the reference: no step" "$(uvcalls)" "uv-probe rail;$(onestep 0 "$ENC")"

new
for n in $(seq 12 90); do echo 98 >"$w/pkg.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_SLOW_AT=2 uv-steps $SLOW -60 -80 "$w/a.log"
is "a guard ends the first step: rc 1" "$rc" 1
expect "a guard ends the first step: STOPPED, no verdict" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the step at -60 mV: load-run: STOPPED: guard: pkg 98 C on two samples at "
reject "a guard ends the first step: no FAIL line" "$o" " FAIL "
expect "a guard ends the first step: the step's log says so" "$(cat "$w/a.log.-60")" "== guard: pkg 98 C on two samples"
is "a guard ends the first step: the offset is back" "$(cat "$w/rail")" "$RAIL"
left "a guard ends the first step"

new
for n in $(seq 3 90); do echo 98 >"$w/pkg.$n"; done
# shellcheck disable=SC2086
run 0 FAKE_SLOW_AT=1 uv-steps $SLOW -60 -80 "$w/a.log"
expect "a guard ends the reference: STOPPED" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the reference encode at 0 mV: load-run: STOPPED: guard: pkg 98 C on two samples at "
left "a guard ends the reference"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=uv-raw uv-steps $STEP -60 -80 "$w/a.log"
is "the words read are not taken back: rc 1" "$rc" 1
expect "the words read are not taken back: STOPPED before any change, with load-run's line" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the reference encode at 0 mV: load-run: STOPPED: uv-set raw $W, the words just read: uv-set: STOPPED: cache: write not accepted"
is "the words read are not taken back: no encode, no second try" "$(uvcalls)" "uv-probe rail;uv-probe rail;uv-set raw $W;uv-probe rail;"

new
# shellcheck disable=SC2086
run 0 FAKE_FAIL=uv-raw2 uv-steps $STEP -60 -80 "$w/a.log"
is "the restore is refused: rc 1" "$rc" 1
expect "the restore is refused: STOPPED names both offsets" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: after the step at 0 mV the offset reads core 0xf4800123 -89.8 mV cache 0x00000123 +0.0 mV, not $RAILSAID read at the start; log $w/a.log stays"
reject "the restore is refused: no step after it" "$calls" "uv-set -60"

new
# shellcheck disable=SC2086
run 0 FAKE_JOURNAL_FAIL=2 uv-steps $STEP -60 -80 "$w/a.log"
is "the kernel log does not read after the reference: rc 1" "$rc" 1
expect "the kernel log does not read after the reference: STOPPED" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the kernel log could not be read after the step at 0 mV; log $w/a.log stays"

new
# shellcheck disable=SC2086
run 15 FAKE_SLOW_AT=2 uv-steps $SLOW -60 -80 "$w/a.log"
is "Ctrl-C in a step: rc 1" "$rc" 1
expect "Ctrl-C in a step: noted" "$o" "== interrupted at -60 mV"
expect "Ctrl-C in a step: STOPPED last" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: interrupted at -60 mV; log $w/a.log stays"
expect "Ctrl-C in a step: load-run ended its run" "$(tail -n 1 "$w/a.log.-60")" "load-run: STOPPED: interrupted at "
reject "Ctrl-C in a step: no pass or FAIL line for it" "$o" " pass -60
 FAIL -60"
is "Ctrl-C in a step: the offset is back" "$(cat "$w/rail")" "$RAIL"
left "Ctrl-C in a step"

SNG="stress-ng --cpu 0 --verify --timeout 5 --metrics-brief"
new
# shellcheck disable=SC2086
run 0 uv-steps --stress $STEP -60 -80 "$w/a.log"
log=$(cat "$w/a.log")
is "--stress, walk -60 to -80: rc 0" "$rc" 0
is "--stress: no reference, a verify run per step" "$(uvcalls)" "uv-probe rail;$(onestep -60 "$SNG")$(onestep -70 "$SNG")$(onestep -80 "$SNG")"
expect "--stress: the walk line" "$log" "a step is load-run --idle 1 --cool 1 --load 5 --uv <mV> verify $w/a.log.<mV>"
reject "--stress: no reference line" "$log" " start 0"
is "--stress: a pass line per step, with the bogo/s" "$(count "$log" ' pass -[678]0 8365.44 bogo/s 42.0 W 3590 MHz$')" 3
is "--stress: last line" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: OK every step passed, -60 to -80 mV (3); the offset is back at $RAILSAID; log $w/a.log"

new
# shellcheck disable=SC2086
run 0 FAKE_LOAD_S=1 uv-steps --stress --idle 1 --cool 1 -60 -60 "$w/a.log"
expect "--stress without --load: 900 s" "$calls" "stress-ng --cpu 0 --verify --timeout 900 --metrics-brief"

new
cooler
# shellcheck disable=SC2086
run 0 uv-steps $STEP --mode performance --fan 4400 -60 -60 "$w/a.log"
log=$(cat "$w/a.log")
is "--mode --fan: rc 0" "$rc" 0
expect "--mode --fan: in the walk line" "$log" "a step is load-run --idle 1 --cool 1 --mode performance --fan 4400 --load 5 --uv <mV> x265v $w/a.log.<mV>"
is "--mode --fan: the fan held for the reference and the step, the mode set and put back twice" "$(printf '%s\n' "$calls" | grep -cE 'ec-fan (set 4400|auto|mode performance|mode quiet)$')" 8
expect "--mode --fan: the hold guards in the step" "$(cat "$w/a.log.-60")" "== guard pkg=92,skin=85,mem=65,ngff=65"

new
# shellcheck disable=SC2086
run 0 FAKE_VERIFY_FAIL=2 uv-steps --stress $STEP -60 -80 "$w/a.log"
is "--stress, a check fails in the second step: rc 1" "$rc" 1
expect "--stress, a check fails: the FAIL line carries stress-ng's" "$o" " FAIL -70 the load ended with rc 2, a full run gives 0: ["
expect "--stress, a check fails: stress-ng's line whole" "$o" "cpu: cpu loop 0..16383 sum was 134201344 and did not match the expected value of 134209536"
expect "--stress, a check fails: STOPPED last, with the last pass" "$(printf '%s\n' "$o" | tail -n 1)" "; last pass -60 mV; log $w/a.log stays"
expect "--stress, a check fails: STOPPED names the step" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the step at -70 mV failed, the load ended with rc 2, a full run gives 0: ["
is "--stress, a check fails: the walk ends there" "$(uvcalls)" "uv-probe rail;$(onestep -60 "$SNG")$(onestep -70 "$SNG")"
is "--stress, a check fails: the offset is back" "$(cat "$w/rail")" "$RAIL"

new
# shellcheck disable=SC2086
run 0 FAKE_MCE_AT=1 uv-steps --stress $STEP -60 -80 "$w/a.log"
is "a machine check in the first step: rc 1" "$rc" 1
expect "a machine check: the FAIL line" "$o" " FAIL -60 1 new machine-check lines"
expect "a machine check: STOPPED last, no step passed" "$(printf '%s\n' "$o" | tail -n 1)" "uv-steps: STOPPED: the step at -60 mV failed, 1 new machine-check lines; no step passed; log"
is "a machine check: the offset is back" "$(cat "$w/rail")" "$RAIL"

unshare -Urm sh -c "$ns" sh "$T/psbat" "$T/dmi" env "$T/bin/uv-steps" --stress --idle 1 --cool 1 --load 1 -60 -60 "$w/bat.log" >/dev/null 2>&1
expect "uv-steps on battery: the head says so" "$(head -n 1 "$w/bat.log")" ", on battery"

rm -rf "$T"
echo "test-thermal: $([ "$fail" -eq 0 ] && echo OK || echo STOPPED:) $pass passed, $fail failed"
[ "$fail" -eq 0 ]
