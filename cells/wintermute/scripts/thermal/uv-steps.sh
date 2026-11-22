# shellcheck shell=bash
# Body of the uv-steps devshell command; devshells.nix sets $board ahead of it.

STEP_MV=10
STRESS_S=900
MCE='mce\|machine check'

usage() {
  cat <<'EOF'
usage: uv-steps [--stress] [--load <s>] [--frames <n>] [--idle <s>] [--cool <s>]
                [--mode <name>] [--fan <rpm>] [--lock <file>] [--timer <unit>]
                <from-mV> <to-mV> <log>

Walks the core and cache voltage offset down from <from-mV> to <to-mV> in
10 mV steps, one `load-run --uv <mV>` per step: its guards, samples, watts
and offset restore apply, its logs are <log>.<mV> and <log>.<mV>.watts.
The step is the x265v encode of --frames frames (3000), hashed. The walk
starts with the same encode at 0 mV, the reference. A step passes when
load-run ends OK, the hash equals the reference's and the kernel log of this
boot gained no machine-check line. On another hash the walk encodes at 0 mV
once more: equal to the reference, the step failed; otherwise the encode is
not deterministic here and the walk stops without a verdict.
With --stress the step is `verify`, stress-ng --verify on every CPU for
--load seconds (900), and there is no reference.
The walk ends at the first step that fails. A step ended by a guard or by
Ctrl-C stops the walk without a verdict, as does an offset that does not read
back as the words read at the start. A hang or a reset leaves <log> at the
step that was running; the offset is then the one the firmware sets at boot.
--idle, --cool, --load, --mode, --fan, --lock and --timer go to load-run, so
with --fan the fan is held at <rpm> during every encode; on the EC's own
curve the 0 mV encode at 45 W reaches the package guard before the fan
reaches its top step.
Reads the offset through uv-probe, the kernel log through journalctl, the
board file, and what load-run reads. Writes what load-run writes, and <log>,
which must not exist. Root.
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

stress=0 load='' frames='' idle='' cool='' mode='' fan='' lock='' timer=''
while [ $# -gt 3 ]; do
  case "$1" in
  --stress)
    stress=1
    shift
    continue
    ;;
  --load) load=$2 ;;
  --frames) frames=$2 ;;
  --idle) idle=$2 ;;
  --cool) cool=$2 ;;
  --mode) mode=$2 ;;
  --fan) fan=$2 ;;
  --lock) lock=$2 ;;
  --timer) timer=$2 ;;
  *) break ;;
  esac
  shift 2
done
if [ $# -ne 3 ] || [ -z "$3" ] || ! offset "$1" || ! offset "$2" || { [ -n "$load" ] && ! seconds "$load"; } ||
  { [ -n "$frames" ] && { [ "$stress" -eq 1 ] || ! seconds "$frames"; }; } ||
  { [ -n "$idle" ] && ! seconds "$idle"; } || { [ -n "$cool" ] && ! seconds "$cool"; } ||
  { [ -n "$fan" ] && ! seconds "$fan"; }; then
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
# The last refuse. The log is written as root in a directory the caller owns,
# and fs.protected_regular can refuse that; without this every later tee
# would say so in place of the log.
{ : >"$out"; } 2>/dev/null || refuse "$out cannot be created"

run=(load-run)
[ -z "$lock" ] || run+=(--lock "$lock")
[ -z "$timer" ] || run+=(--timer "$timer")
[ -z "$idle" ] || run+=(--idle "$idle")
[ -z "$cool" ] || run+=(--cool "$cool")
[ -z "$mode" ] || run+=(--mode "$mode")
[ -z "$fan" ] || run+=(--fan "$fan")
if [ "$stress" -eq 1 ]; then
  run+=(--load "${load:-$STRESS_S}")
  what=verify
else
  [ -z "$load" ] || run+=(--load "$load")
  [ -z "$frames" ] || run+=(--frames "$frames")
  what=x265v
fi

lpid='' why='' lastpass='' said='' srail='' slog='' step_err=''
aborted=0 restored=0 passed=0 newmce=0

mark() { echo "== $*" | tee -a "$out"; }
line() { echo "$(date -Is) $*" | tee -a "$out"; }
restore() {
  [ "$restored" -eq 0 ] || return 0
  restored=1
  if [ -n "$lpid" ]; then
    # load-run puts the offset back itself.
    kill -TERM "$lpid" 2>/dev/null
    wait "$lpid" 2>/dev/null
    lpid=
  fi
  [ -z "$step_err" ] || rm -f "$step_err"
}
finish() { # the verdict
  restore
  if [ -z "$why" ]; then
    echo "uv-steps: OK every step passed, $from to $lastpass mV ($passed); the offset is back at $rail; log $out" | tee -a "$out"
    exit 0
  fi
  echo "uv-steps: STOPPED: $why; log $out stays" | tee -a "$out"
  exit 1
}
fail() {
  why=$*
  finish
}
step() { # offset, log; sets said (load-run's last line) and srail; returns load-run's rc
  local r rc
  slog=$2
  sync
  "${run[@]}" --uv "$1" "$what" "$slog" 2>"$step_err" &
  lpid=$!
  wait "$lpid"
  rc=$?
  [ "$aborted" -eq 0 ] || return 1
  lpid=
  # A verdict ends the log; anything else (a refuse, a log it could not write) is on stderr.
  said=$(tail -n 1 "$slog" 2>/dev/null)
  case "$said" in
  "load-run: "*) ;;
  *) said=$(tail -n 1 "$step_err") ;;
  esac
  if r=$(uv-probe rail 2>&1); then srail=$(printf '%s\n' "$r" | grep -m1 '^core 0x'); else srail="not read: $(last "$r")"; fi
  return "$rc"
}
after() { # the step at $1 mV ended: the kernel log and the offset; sets newmce, or why for a STOPPED
  local mce
  if ! mce=$(mces); then
    why="the kernel log could not be read after the step at $1 mV"
    return 1
  fi
  newmce=$((mce - mce0))
  if [ "$srail" != "$rail" ]; then
    why="after the step at $1 mV the offset reads $srail, not $rail read at the start"
    return 1
  fi
}
hash_of() { sed -n 's/^== hash sha256 //p' "$1"; }
summary() { # a step's log: the hash or the bogo/s, then watts and MHz from load-run's result
  local s
  s=$(sed -n 's/^== hash sha256 \(................\).*/sha256 \1/p; s/^== verify: \([0-9.]* bogo\/s\)$/\1/p
    s/^== from .*PkgWatt mean \([0-9.]*\) ([^)]*), \([0-9]*\) MHz.*/\1 W \2 MHz/p' "$1" | tr '\n' ' ')
  echo "${s% }"
}

trap 'aborted=1' INT TERM HUP
trap restore EXIT

supply=battery
! grep -qs 1 /sys/class/power_supply/AC*/online || supply=AC
{
  echo "== uv-steps $(date -Is) bios $(cat /sys/class/dmi/id/bios_version)" \
    "boot $(cat /proc/sys/kernel/random/boot_id), on $supply"
  echo "== walk: $from to $to mV in $STEP_MV mV steps; a step is ${run[*]} --uv <mV> $what $out.<mV>"
  echo "== at the start: $rail; $mce0 machine-check lines in the kernel log"
} >"$out"
[ -z "${SUDO_UID-}" ] || chown "$SUDO_UID:${SUDO_GID:-0}" "$out"
cat "$out"
step_err=$(mktemp)

ref=''
if [ "$stress" -eq 0 ]; then
  line "start 0 reference"
  step 0 "$out.0"
  rc=$?
  [ "$aborted" -eq 0 ] || fail "interrupted at 0 mV"
  after 0 || finish
  [ "$newmce" -eq 0 ] || fail "the reference encode at 0 mV left $newmce new machine-check lines"
  [ "$rc" -eq 0 ] || fail "the reference encode at 0 mV: $said"
  ref=$(hash_of "$slog")
  [ -n "$ref" ] || fail "no hash in $slog"
  line "pass 0 $(summary "$slog")"
fi
mv=$from
while [ "$mv" -ge "$to" ] && [ "$aborted" -eq 0 ]; do
  line "start $mv"
  step "$mv" "$out.$mv"
  rc=$?
  [ "$aborted" -eq 0 ] || break
  after "$mv" || break
  bad=''
  if [ "$newmce" -gt 0 ]; then
    bad="$newmce new machine-check lines"
  elif [ "$rc" -ne 0 ]; then
    case "$said" in
    "load-run: STOPPED: the load ended with rc "* | "load-run: STOPPED: the encode gave no hash"*)
      bad=${said#load-run: STOPPED: }
      bad=${bad%; logs *}
      f=$(sed -n 's/^== verify: stress-ng: fail: *//p' "$slog" | head -n 1)
      bad="$bad${f:+: $f}"
      ;;
    *)
      why="the step at $mv mV: $said"
      break
      ;;
    esac
  elif [ -n "$ref" ]; then
    h=$(hash_of "$slog")
    if [ "$h" != "$ref" ]; then
      line "hash $mv ${h:0:16} is not the reference ${ref:0:16}; encoding at 0 mV again"
      step 0 "$out.0-again"
      rc=$?
      [ "$aborted" -eq 0 ] || break
      after 0 || break
      if [ "$newmce" -gt 0 ]; then
        why="the second encode at 0 mV left $newmce new machine-check lines"
        break
      elif [ "$rc" -ne 0 ]; then
        why="the second encode at 0 mV: $said"
        break
      fi
      h2=$(hash_of "$slog")
      if [ "$h2" = "$ref" ]; then
        bad="hash ${h:0:16} against the reference ${ref:0:16}, which a second encode at 0 mV gave again"
      else
        why="the encode is not deterministic here, 0 mV gave ${ref:0:16} then ${h2:0:16}"
        break
      fi
    fi
  fi
  if [ -n "$bad" ]; then
    line "FAIL $mv $bad"
    why="the step at $mv mV failed, $bad; "
    if [ -n "$lastpass" ]; then why="${why}last pass $lastpass mV"; else why="${why}no step passed"; fi
    break
  fi
  line "pass $mv $(summary "$out.$mv")"
  passed=$((passed + 1)) lastpass=$mv
  mv=$((mv - STEP_MV))
done
if [ "$aborted" -ne 0 ]; then
  mark "interrupted at $mv mV"
  why="interrupted at $mv mV"
fi
finish
