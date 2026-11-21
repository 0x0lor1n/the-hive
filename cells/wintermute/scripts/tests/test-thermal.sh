#!/usr/bin/env bash
# Harness for thermal/pl1-watch.sh and thermal/load-run.sh on fakes of turbostat, the EC tools, the loads and systemctl.
#   bash scripts/tests/test-thermal.sh
# The two bodies run as the devshell wraps them (nounset, pipefail, $board set), with load-run's sample step cut
# to 1 s, as uid 0 in a user namespace over a fake power_supply tree and DMI product. Reads the board file.
# Writes a temp dir it removes. Opens no device; the systemctl and nix it calls are the fakes.
set -u
if [ $# -ne 0 ]; then
  sed -n '2,6s/^# \{0,1\}//p' "$0" >&2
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
for n in pl1-watch load-run; do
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
for a in "stress" "burn $w/a.txt" "--load 0 stress $w/a.txt" "--idle soon stress $w/a.txt" "--fan fast stress $w/a.txt" "--nosuch 1 stress $w/a.txt" "stress $w/a.txt more" "sum" "sum a b c"; do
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
refused "no directory for the log" "no directory for $w/nodir/a.txt" "$T/ps" "$T/dmi" load-run stress "$w/nodir/a.txt"
: >"$w/b.txt.watts"
refused "the watts log exists" "$w/b.txt.watts exists, not overwriting" "$T/ps" "$T/dmi" load-run $L stress "$w/b.txt"
: >"$w/c.txt"
refused "the log exists" "$w/c.txt exists, not overwriting" "$T/ps" "$T/dmi" load-run $L stress "$w/c.txt"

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

unshare -Urm sh -c "$ns" sh "$T/psbat" "$T/dmi" env "$T/bin/load-run" --idle 1 --load 2 --cool 1 idle "$w/bat.txt" >/dev/null 2>&1
expect "on battery: the head says so" "$(head -n 1 "$w/bat.txt")" ", on battery, sensors"

rm -rf "$T"
echo "test-thermal: $([ "$fail" -eq 0 ] && echo OK || echo STOPPED:) $pass passed, $fail failed"
[ "$fail" -eq 0 ]
