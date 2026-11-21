# shellcheck shell=bash
# Body of the uv-steps devshell command; devshells.nix sets $board ahead of it.

STEP_MV=10
MCE='mce\|machine check'

usage() {
  cat <<'EOF'
usage: uv-steps [--load <s>] <from-mV> <to-mV> <log>

Walks the core and cache voltage offset down from <from-mV> to <to-mV> in
10 mV steps, one verified load per step: stress-ng --verify on every CPU for
--load seconds (900 if not given).
A step passes when stress-ng exits 0 with no failed instance and the kernel
log of this boot gained no machine-check line. The walk ends at the first
step that fails. Whatever ends it, Ctrl-C included, the offset read at the
start is set again.
A hang or a reset leaves <log> at the last step that started; the offset is
then the one the firmware sets at boot.
There is no temperature guard: the CPU's own throttling is the only limit.
Reads the offset through uv-probe, the kernel log through journalctl, the
board file. Writes MSR 0x150 through uv-probe and uv-set, and <log>, which
must not exist. Root.
The last line is "uv-steps: OK ..." or "uv-steps: STOPPED: ...".
EOF
}

refuse() {
  echo "uv-steps: not started, $*" >&2
  exit 1
}
offset() {
  case "$1" in
  0 | -[1-9]*) ;;
  *) return 1 ;;
  esac
  case "${1#-}" in
  *[!0-9]*) return 1 ;;
  esac
}
seconds() {
  case "$1" in
  "" | 0* | *[!0-9]*) return 1 ;;
  esac
}
last() { printf '%s\n' "$1" | tail -n 1; }
# Machine-check lines in this boot's kernel log; prints nothing when the log cannot be read.
mces() {
  local j
  j=$(journalctl -k -b -q --no-pager 2>/dev/null) || return 1
  printf '%s\n' "$j" | grep -ci "$MCE"
  return 0
}

load=900
if [ "${1-}" = --load ] && [ $# -gt 2 ]; then
  load=$2
  shift 2
fi
if [ $# -ne 3 ] || [ -z "$3" ] || ! offset "$1" || ! offset "$2" || ! seconds "$load"; then
  usage >&2
  exit 2
fi
from=$1 to=$2 out=$3

floor=$(python3 "$board" uv-steps --machine cpu.undervolt_floor_mv) || exit 1
[ "$(id -u)" -eq 0 ] || refuse "MSRs need root; run it under sudo --preserve-env=BOARD,WINTERMUTE_ROOT"
[ "$from" -ge "$to" ] || refuse "the walk goes down, and $from mV is below $to mV"
[ "$to" -ge "$floor" ] || refuse "$to mV is outside $floor..0"
[ ! -e "$out" ] || refuse "$out exists, not overwriting"
[ -d "$(dirname "$out")" ] || refuse "no directory for $out"
mce0=$(mces) || refuse "journalctl gave no kernel log of this boot, a machine check would go unseen"
r=$(uv-probe rail 2>&1) || refuse "the offset could not be read: $(last "$r")"
rail=$(printf '%s\n' "$r" | grep -m1 '^core 0x')
read -r _ cw _ _ _ kw _ <<<"$rail"
case "$cw$kw" in
0x????????0x????????) ;;
*) refuse "uv-probe rail gave no two words: $(last "$r")" ;;
esac

lpid='' why='' left='' step_out='' lastpass=''
aborted=0 restored=0 changed=0 passed=0

mark() { echo "== $*" | tee -a "$out"; }
line() { echo "$(date -Is) $*" | tee -a "$out"; }
kill_load() {
  [ -n "$lpid" ] || return 0
  kill -TERM -- "-$lpid" 2>/dev/null
  sleep 2
  # stress-ng's workers outlive the TERM to their group.
  pkill -KILL -s "$lpid" 2>/dev/null
  wait "$lpid" 2>/dev/null
  lpid=
}
restore() {
  local r
  [ "$restored" -eq 0 ] || return 0
  restored=1
  kill_load
  [ -z "$step_out" ] || rm -f "$step_out"
  [ "$changed" -eq 1 ] || return 0
  if r=$(uv-set raw "$cw" "$kw" 2>&1); then
    mark "restore: $(last "$r")"
  else
    mark "restore: uv-set raw $cw $kw failed: $(last "$r")"
    left="; the offset is not the one read at the start ($rail)"
  fi
}
finish() { # the verdict; the offset is put back before it
  restore
  if [ -z "$why$left" ]; then
    echo "uv-steps: OK every step passed, $from to $lastpass mV ($passed); the offset is back at $rail; log $out" | tee -a "$out"
    exit 0
  fi
  [ -n "$why" ] || left=${left#; }
  echo "uv-steps: STOPPED: $why$left; log $out stays" | tee -a "$out"
  exit 1
}
fail() {
  why=$*
  finish
}

trap 'aborted=1' INT TERM HUP
trap restore EXIT

supply=battery
! grep -qs 1 /sys/class/power_supply/AC*/online || supply=AC
{
  echo "== uv-steps $(date -Is) bios $(cat /sys/class/dmi/id/bios_version)" \
    "boot $(cat /proc/sys/kernel/random/boot_id), on $supply"
  echo "== walk: $from to $to mV in $STEP_MV mV steps; a step is stress-ng --cpu 0 --verify --timeout $load --metrics-brief"
  echo "== at the start: $rail; $mce0 machine-check lines in the kernel log"
} >"$out"
[ -z "${SUDO_UID-}" ] || chown "$SUDO_UID:${SUDO_GID:-0}" "$out"
cat "$out"

# A restore that cannot work is found here, before the first change.
r=$(uv-set raw "$cw" "$kw" 2>&1) || fail "uv-set raw $cw $kw, the words just read: $(last "$r")"
step_out=$(mktemp)
changed=1
mv=$from
while [ "$mv" -ge "$to" ] && [ "$aborted" -eq 0 ]; do
  if ! r=$(uv-set "$mv" 2>&1); then
    # Ctrl-C reaches uv-set as well.
    [ "$aborted" -eq 0 ] || break
    fail "uv-set $mv: $(last "$r")"
  fi
  line "start $mv"
  sync
  setsid stress-ng --cpu 0 --verify --timeout "$load" --metrics-brief >"$step_out" 2>&1 &
  lpid=$!
  wait "$lpid"
  lrc=$?
  [ "$aborted" -eq 0 ] || break
  lpid=
  bogo=$(awk '$4 == "cpu" && $5 ~ /^[0-9]+$/ { print $9 }' "$step_out")
  bad=''
  if ! mce=$(mces); then
    bad="the kernel log could not be read after the step"
  elif [ "$mce" -gt "$mce0" ]; then
    bad="$((mce - mce0)) new machine-check lines"
  elif [ "$lrc" -ne 0 ] || [ -z "$bogo" ] || ! grep -q ' passed: [1-9]' "$step_out" || ! grep -q ' failed: 0$' "$step_out"; then
    bad="stress-ng rc $lrc: $(grep -m1 ' fail: ' "$step_out" || tail -n 1 "$step_out")"
  fi
  if [ -n "$bad" ]; then
    line "FAIL $mv $bad"
    why="the step at $mv mV failed, $bad; "
    if [ -n "$lastpass" ]; then why="${why}last pass $lastpass mV"; else why="${why}no step passed"; fi
    break
  fi
  line "pass $mv $bogo bogo/s"
  sync
  passed=$((passed + 1)) lastpass=$mv
  mv=$((mv - STEP_MV))
done
if [ "$aborted" -ne 0 ]; then
  mark "interrupted at $mv mV"
  why="interrupted at $mv mV"
fi
finish
