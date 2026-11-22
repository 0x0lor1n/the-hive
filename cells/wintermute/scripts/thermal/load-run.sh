# shellcheck shell=bash
# Body of the load-run devshell command; devshells.nix sets $board and $nixpkgs ahead of it.

STEP_S=5
IDLE_S=60
COOL_S=120
SETTLE_S=120
FAN_NEAR=100
BUILD_MAX_S=1500
ENCODE_MAX_S=1800
FRAMES=3000

usage() {
  cat <<'EOF'
usage: load-run [--lock <file>] [--timer <unit>] [--mode <name>] [--fan <rpm>]
                [--uv <mV>] [--idle <s>] [--load <s>] [--cool <s>] [--frames <n>]
                stress|verify|x265|x265v|build|idle <log>
       load-run sum <log> [watts-log]

One logged load: idle, the load, cool-down, a sample every 5 s.
  stress   stress-ng on every CPU for --load seconds
  verify   the same with --verify; the bogo/s and a failed check go to the log
  x265     ffmpeg 4K x265 encode of a test pattern, ended after --load seconds
  x265v    the same encode of --frames frames (3000), its sha256 in the log;
           --load is its time limit
  build    ffmpeg-headless rebuilt from source by nix; --load is its time limit
  idle     no load for --load seconds
  --idle, --load, --cool   seconds; 60, 600 (build 1500, x265v 1800) and 120
                  if not given
  --mode <name>   EC thermal mode for the run; the mode read at the start is
                  set again after it
  --fan <rpm>     fan held at <rpm> during the load with the EC fan loop off;
                  the board file's hold guards apply
  --uv <mV>       core and cache voltage offset for the whole run, 0 or
                  negative; the offset read at the start is set again after it
  --lock, --timer as the live EC tools take them; the timer is stopped for
                  the whole run
  sum      the result lines of a finished run, no root

Writes <log> (fan-log samples, marks, the result) and <log>.watts (pl1-watch
at the PL1 of the EC's loaded row); neither may exist. The load is killed when
a guard of the board file holds for two samples in a row or three samples in a
row could not be taken; Ctrl-C ends the run the same way.
Reads the package temperature, the EC's sensors, fan and loaded row, MSRs
through turbostat, the voltage offset through uv-probe. Writes the EC sensor
select byte, the mailbox and MSR 0x150; with --mode the thermal mode, with
--fan the fan target and the loop switch, with --uv the offset. Root.
The last line is "load-run: OK ..." or "load-run: STOPPED: ...".
EOF
}

refuse() {
  echo "load-run: not started, $*" >&2
  exit 1
}
seconds() {
  case "$1" in
  "" | 0?* | *[!0-9]*) return 1 ;;
  esac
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

result() { # log, watts log
  local hot a b
  hot=$(sed -n 's/^== guard .*; hot from \([0-9]*\) C$/\1/p' "$1")
  [ -n "$hot" ] || return 2
  awk -v hot="$hot" -v near="$FAN_NEAR" '
    $1 == "==" && $2 == "load-run" { ns = split($NF, name, "/"); next }
    $1 == "==" && $2 == "load" && $3 == "start" { ls = $4 + 0; started = 1; next }
    $1 == "==" && $2 == "load" && $3 == "end" { le = $4 + 0; ended = 1; rc = $9; next }
    $1 == "==" && $2 == "guard:" { guard = 1; next }
    $1 ~ /^[0-9]+s$/ && $2 == "pkg" {
      t = $1 + 0; pkg = $3 + 0; split($5, k, "/"); rpm = $7
      if (!started || t < ls || (ended && t > le)) next
      n++
      if (pkg > pmax) pmax = pkg
      if (pkg >= hot) nhot++
      for (i = 1; i <= ns; i++) if (k[i] + 0 > smax[i]) smax[i] = k[i] + 0
      if (rpm ~ /^[0-9]+$/) {
        nr++
        tt[nr] = t; rr[nr] = rpm + 0
        if (rpm + 0 > top) top = rpm + 0
      }
    }
    END {
      if (!started) { print "== result: the load never started"; exit 1 }
      if (!ended) { print "== result: no load end in the log"; exit 1 }
      printf "== load: %d s to %d s, rc %s, guard %s\n", ls, le, rc, guard ? "fired" : "quiet"
      printf "== pkg max %d C, %d of %d load samples at >= %d C; sensor max", pmax, nhot, n, hot
      for (i = 1; i <= ns; i++) printf " %s %d", name[i], smax[i]
      printf " C\n"
      for (i = 1; i <= nr; i++) {
        if (rr[i] >= top - near) ntop++
        if (tt[i] < le - 60) continue
        if (!last++ || rr[i] < lo) lo = rr[i]
        if (rr[i] > hi) hi = rr[i]
      }
      printf "== fan in the last 60 s of the load: %d-%d rpm; %d of %d load samples within %d rpm of the max %d\n",
        lo, hi, ntop, nr, near, top
    }' "$1" || return 1
  a=$(awk '$2 == "load" && $3 == "start" { print $7 }' "$1")
  b=$(awk '$2 == "load" && $3 == "end" { print $7 }' "$1")
  awk -v a="$a" -v b="$b" -v max="$SETTLE_S" '
    BEGIN { settle = int((b - a) / 4); if (settle > max) settle = max }
    /^==/ { next }
    $1 == "Time_Of_Day_Seconds" { for (i = 1; i <= NF; i++) col[$i] = i; nf = NF; next }
    nf && NF == nf && $1 ~ /^[0-9.]+$/ && $1 >= a + settle && $1 <= b {
      n++
      w = $col["PkgWatt"]; wsum += w; msum += $col["Bzy_MHz"]
      if (n == 1 || w < wmin) wmin = w
      if (w > wmax) wmax = w
      if (("LimRsn" in col) && int(strtonum($col["LimRsn"]) / 1024) % 2) pl1++
    }
    END {
      if (!n) { printf "== no turbostat sample from %d s into the load to its end\n", settle; exit 1 }
      printf "== from %d s into the load to its end: %d samples, PkgWatt mean %.1f (%.1f-%.1f), %.0f MHz, PL1 bit in %d\n",
        settle, n, wsum / n, wmin, wmax, msum / n, pl1
    }' "$2"
}

if [ "${1-}" = sum ]; then
  if [ $# -lt 2 ] || [ $# -gt 3 ]; then
    usage >&2
    exit 2
  fi
  wlog=${3-$2.watts}
  for f in "$2" "$wlog"; do
    [ -r "$f" ] || refuse "cannot read $f"
  done
  result "$2" "$wlog"
  rc=$?
  [ "$rc" -ne 2 ] || refuse "$2 is not a load-run log"
  exit "$rc"
fi

lock='' timer='' mode='' fan='' uv='' idle=$IDLE_S load='' cool=$COOL_S frames=''
while [ $# -gt 2 ]; do
  case "$1" in
  --lock) lock=$2 ;;
  --timer) timer=$2 ;;
  --mode) mode=$2 ;;
  --fan) fan=$2 ;;
  --uv) uv=$2 ;;
  --idle) idle=$2 ;;
  --load) load=$2 ;;
  --cool) cool=$2 ;;
  --frames) frames=$2 ;;
  *) break ;;
  esac
  shift 2
done
if [ $# -ne 2 ] || [ -z "$2" ]; then
  usage >&2
  exit 2
fi
what=$1 out=$2 wlog=$2.watts
case "$what" in
stress | verify | x265 | idle) : "${load:=600}" ;;
x265v)
  : "${load:=$ENCODE_MAX_S}"
  : "${frames:=$FRAMES}"
  ;;
build) : "${load:=$BUILD_MAX_S}" ;;
*)
  usage >&2
  exit 2
  ;;
esac
if ! seconds "$idle" || ! seconds "$load" || ! seconds "$cool" || [ "$load" -eq 0 ] || { [ -n "$fan" ] && ! seconds "$fan"; } ||
  { [ -n "$uv" ] && ! offset "$uv"; } || { [ -n "$frames" ] && { [ "$what" != x265v ] || ! seconds "$frames" || [ "$frames" -eq 0 ]; }; }; then
  usage >&2
  exit 2
fi

vals=$(python3 "$board" load-run --machine thermal.hot thermal.guard thermal.hold_guard ec.sensors.names ec.fan.modes ec.fan.rpm \
  cpu.undervolt_floor_mv) || exit 1
read -r HOT GUARD HOLD NAMES MODES RPM FLOOR <<EOF
$(printf '%s\n' "$vals" | tr '\n' ' ')
EOF
[ "$(id -u)" -eq 0 ] || refuse "/dev/port and turbostat need root; run it under sudo --preserve-env=BOARD,WINTERMUTE_ROOT"
case ",$MODES," in
*",${mode:-${MODES%%,*}},"*) ;;
*) refuse "$mode is not a thermal mode of this board: $MODES" ;;
esac
[ -z "$uv" ] || [ "$uv" -ge "$FLOOR" ] || refuse "$uv mV is outside $FLOOR..0"
if [ -n "$fan" ]; then
  [ "$fan" -eq 0 ] || { [ "$fan" -ge "${RPM%,*}" ] && [ "$fan" -le "${RPM#*,}" ]; } ||
    refuse "$fan rpm is neither 0 nor ${RPM%,*}..${RPM#*,}"
  GUARD=$HOLD
fi
IFS=, read -r -a names <<<"$NAMES"
declare -A limit=()
IFS=, read -r -a pairs <<<"$GUARD"
for p in "${pairs[@]}"; do
  case ",pkg,$NAMES," in
  *",${p%%=*},"*) limit[${p%%=*}]=${p#*=} ;;
  *) refuse "the board file's guard names ${p%%=*}, which is neither pkg nor one of $NAMES" ;;
  esac
done
for f in "$out" "$wlog"; do
  [ ! -e "$f" ] || refuse "$f exists, not overwriting"
done
[ -d "$(dirname "$out")" ] || refuse "no directory for $out"

case "$what" in
stress)
  set -- stress-ng --cpu 0 --timeout "$load"
  want=0
  ;;
verify)
  set -- stress-ng --cpu 0 --verify --timeout "$load" --metrics-brief
  want=0
  ;;
x265 | x265v)
  set -- timeout "$load" ffmpeg -hide_banner -nostdin -loglevel error -f lavfi -i testsrc2=size=3840x2160:rate=30
  if [ "$what" = x265 ]; then
    set -- "$@" -c:v libx265 -preset slow -f null -
    want=124
  else
    set -- "$@" -frames:v "$frames" -c:v libx265 -preset slow -f hash -hash sha256 -
    want=0
  fi
  ;;
build)
  # A new value per run, else the build is a cache hit. Root under sudo has no NIX_CONFIG.
  set -- timeout "$load" nix --extra-experimental-features nix-command build --no-link --impure --expr \
    "(import $nixpkgs {}).ffmpeg-headless.overrideAttrs (_: { LOAD_RUN = \"$(date +%s)\"; })"
  want=0
  ;;
idle)
  set -- sleep "$load"
  want=0
  ;;
esac

pre=()
[ -z "$lock" ] || pre=(--lock "$lock")
lpid='' wpid='' wsaid='' lout='' lrc='' old_mode='' why='' left='' rail='' cw='' kw=''
aborted=0 restored=0 held=0 started=0 timer_was=1 uv_set=0

mark() { echo "== $*" | tee -a "$out"; }
last() { printf '%s\n' "$1" | tail -n 1; }
kill_load() {
  [ -n "$lpid" ] || return 0
  kill -TERM -- "-$lpid" 2>/dev/null
  sleep 2
  # stress-ng's workers outlive the TERM to their group.
  pkill -KILL -s "$lpid" 2>/dev/null
  wait "$lpid" 2>/dev/null
  lrc=$?
  lpid=
}
fan_auto() {
  local r
  [ "$held" -eq 1 ] || return 0
  held=0
  if r=$(ec-fan "${pre[@]}" auto 2>&1); then
    mark "$(last "$r")"
  else
    mark "ec-fan auto failed: $(last "$r")"
    left="$left; the EC fan loop may still be off, run \`ec-fan auto\`"
  fi
}
restore() {
  local r
  [ "$restored" -eq 0 ] || return 0
  restored=1
  kill_load
  fan_auto
  if [ -n "$wpid" ]; then
    # turbostat only: pl1-watch then writes its own result lines and ends.
    pkill -TERM -s "$wpid" -x turbostat 2>/dev/null
    wait "$wpid" 2>/dev/null
    wpid=
  fi
  [ -z "$wsaid" ] || rm -f "$wsaid"
  [ -z "$lout" ] || rm -f "$lout"
  if [ "$uv_set" -eq 1 ]; then
    if r=$(uv-set raw "$cw" "$kw" 2>&1); then
      mark "restore: $(last "$r")"
    else
      mark "restore: uv-set raw $cw $kw failed: $(last "$r")"
      left="$left; the voltage offset is not the one read at the start ($rail)"
    fi
  fi
  if [ -n "$old_mode" ]; then
    if r=$(ec-fan "${pre[@]}" mode "$old_mode" 2>&1); then
      mark "restore: $(last "$r")"
    else
      mark "restore: ec-fan mode $old_mode failed: $(last "$r")"
      left="$left; the thermal mode is left at $mode, it was $old_mode"
    fi
  fi
  [ -n "$timer" ] || return 0
  if [ "$timer_was" -ne 0 ]; then
    mark "$timer: was not active, left stopped"
  elif systemctl start "$timer"; then
    mark "$timer: started again"
  else
    mark "$timer: could not be started again"
    left="$left; $timer could not be started again, it is left stopped"
  fi
}
finish() { # the verdict; everything before it is restored
  restore
  if [ "$started" -eq 1 ]; then
    result "$out" "$wlog" | tee -a "$out"
  fi
  if [ -z "$why$left" ]; then
    echo "load-run: OK $what ran to its end, rc $lrc; logs $out and $wlog" | tee -a "$out"
    exit 0
  fi
  [ -n "$why" ] || left=${left#; }
  echo "load-run: STOPPED: $why$left; logs $out and $wlog stay" | tee -a "$out"
  exit 1
}
fail() {
  why=$*
  finish
}

# The last refuse before the timer stops. The log is written as root in a
# directory the caller owns, and fs.protected_regular can refuse that; without
# this every later tee would say so in place of the log.
{ : >"$out"; } 2>/dev/null || refuse "$out cannot be created"
if [ -n "$timer" ]; then
  systemctl is-active --quiet "$timer"
  timer_was=$?
  systemctl stop "$timer" || refuse "systemctl stop $timer failed"
fi
trap 'aborted=1' INT TERM HUP
trap restore EXIT

supply=battery
! grep -qs 1 /sys/class/power_supply/AC*/online || supply=AC
{
  echo "== load-run $what $(date -Is) bios $(cat /sys/class/dmi/id/bios_version)" \
    "boot $(cat /proc/sys/kernel/random/boot_id), on $supply, sensors ${NAMES//,//}"
  echo "== load: $*"
  echo "== phases: idle $idle s, load ${frames:+$frames frames in at most }$load s, cool $cool s, a sample every $STEP_S s${fan:+; fan held at $fan rpm during the load}${uv:+; core and cache at $uv mV for the whole run}"
  echo "== guard $GUARD on two samples in a row; hot from $HOT C"
} >"$out"
[ -z "${SUDO_UID-}" ] || chown "$SUDO_UID:${SUDO_GID:-0}" "$out"
cat "$out"

r=$(ec-fan "${pre[@]}" mode 2>&1) || fail "ec-fan mode: $(last "$r")"
mark "$r"
if [ -n "$mode" ] && [ "${r#mode "$mode" }" = "$r" ]; then
  old=${r#mode }
  old=${old%% *}
  [ "$old" != "?" ] || fail "the EC's thermal mode reads $r, there is no mode to put back"
  r=$(ec-fan "${pre[@]}" mode "$mode" 2>&1) || fail "ec-fan mode $mode: $(last "$r")"
  old_mode=$old
  mark "$(last "$r")"
fi
r=$(ec-pl "${pre[@]}" show 2>&1) || fail "ec-pl show: $(last "$r")"
row=$(printf '%s\n' "$r" | grep -m1 '^cached row: ')
pl1=$(printf '%s\n' "$row" | sed -n 's/.* PL1 \([0-9]*\) W .*/\1/p')
case "$pl1" in
"" | 0*) fail "ec-pl show gave no PL1 in its cached row" ;;
esac
mark "$row"
if r=$(uv-probe rail 2>&1) && rail=$(printf '%s\n' "$r" | grep -m1 '^core 0x'); then
  mark "offset: $rail"
else
  [ -z "$uv" ] || fail "the offset could not be read: $(last "$r")"
  mark "offset not read: $(last "$r")"
fi
if [ -n "$uv" ]; then
  read -r _ cw _ _ _ kw _ <<<"$rail"
  # A restore that cannot work is found here, before the first change.
  r=$(uv-set raw "$cw" "$kw" 2>&1) || fail "uv-set raw $cw $kw, the words just read: $(last "$r")"
  uv_set=1
  r=$(uv-set "$uv" 2>&1) || fail "uv-set $uv: $(last "$r")"
  mark "$(last "$r")"
fi

wsaid=$(mktemp)
setsid pl1-watch "$pl1" "$wlog" >"$wsaid" 2>&1 &
wpid=$!

t0=$(date +%s)
now() { echo $(($(date +%s) - t0)); }
hot=0 blind=0
# One line into the log; sets over (the guards reached) and missing (a guarded value was not read).
sample() {
  local s line p k name i
  local -A val=()
  over='' missing=0
  s=$(fan-log "${pre[@]}" once 2>&1)
  line=$(printf '%s\n' "$s" | grep -m1 '^pkg ')
  if [ -z "$line" ]; then
    missing=1
    # Ctrl-C reaches fan-log as well.
    [ "$aborted" -eq 0 ] || return
    echo "$(now)s no sample: $(last "$s")" | tee -a "$out"
    return
  fi
  echo "$(now)s $line" | tee -a "$out"
  read -r _ p _ k _ <<<"$line"
  val[pkg]=${p%C}
  IFS=/ read -r -a k <<<"$k"
  for i in "${!names[@]}"; do
    val[${names[i]}]=${k[i]-?}
  done
  for name in pkg "${names[@]}"; do
    [ -n "${limit[$name]-}" ] || continue
    case "${val[$name]}" in
    "" | *[!0-9]*) missing=1 ;;
    *) [ "${val[$name]}" -lt "${limit[$name]}" ] || over="$over $name ${val[$name]}" ;;
    esac
  done
}
pause() { [ "$aborted" -ne 0 ] || sleep "$STEP_S"; }

while [ "$(now)" -lt "$idle" ] && [ "$aborted" -eq 0 ]; do
  sample
  pause
done
# pl1-watch takes two 1 s probes before it creates its log.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if [ -e "$wlog" ] || [ "$aborted" -ne 0 ] || ! kill -0 "$wpid" 2>/dev/null; then break; fi
  sleep 1
done
[ -e "$wlog" ] || [ "$aborted" -ne 0 ] || fail "pl1-watch wrote no $wlog: $(tail -n 1 "$wsaid")"

if [ "$aborted" -eq 0 ] && [ -n "$fan" ]; then
  # The loop is off from here: fan_auto runs on every way out.
  held=1
  r=$(ec-fan "${pre[@]}" set "$fan" 2>&1) || fail "ec-fan set $fan: $(last "$r")"
  mark "$(last "$r")"
fi
if [ "$aborted" -eq 0 ]; then
  lout=$(mktemp)
  setsid "$@" >"$lout" 2>&1 &
  lpid=$!
  started=1
  mark "load start $(now) s epoch $(date +%s)"
  while kill -0 "$lpid" 2>/dev/null && [ "$aborted" -eq 0 ]; do
    sample
    if [ "$missing" -eq 1 ]; then
      blind=$((blind + 1))
    else
      blind=0
      if [ -n "$over" ]; then hot=$((hot + 1)); else hot=0; fi
    fi
    if [ "$hot" -ge 2 ]; then
      why="guard:$over C on two samples at $(now) s, load killed"
    elif [ "$blind" -ge 3 ]; then
      why="guard: three samples in a row without a guarded value at $(now) s, load killed"
    fi
    if [ -n "$why" ]; then
      mark "$why"
      break
    fi
    pause
  done
  if kill -0 "$lpid" 2>/dev/null; then
    kill_load
  else
    wait "$lpid"
    lrc=$?
    lpid=
  fi
  fan_auto
  mark "load end $(now) s epoch $(date +%s) rc $lrc (a full run gives $want)"
  case "$what" in
  x265v)
    h=$(sed -n 's/^SHA256=//p' "$lout")
    if [ -n "$h" ]; then
      mark "hash sha256 $h"
    elif [ -z "$why" ] && [ "$lrc" = "$want" ]; then
      why="the encode gave no hash"
    fi
    ;;
  verify)
    b=$(awk '$4 == "cpu" && $5 ~ /^[0-9]+$/ { print $9 }' "$lout")
    [ -z "$b" ] || mark "verify: $b bogo/s"
    ! f=$(grep -m1 ' fail: ' "$lout") || mark "verify: $f"
    ;;
  esac
  cool=$(($(now) + cool))
  while [ "$(now)" -lt "$cool" ] && [ "$aborted" -eq 0 ]; do
    sample
    pause
  done
fi
if [ "$aborted" -ne 0 ]; then
  mark "interrupted at $(now) s"
  why="interrupted at $(now) s${why:+; $why}"
elif [ -z "$why" ] && [ "$lrc" != "$want" ]; then
  if [ "$1" = timeout ] && [ "$lrc" = 124 ]; then
    why="the load hit its time limit of $load s"
  else
    why="the load ended with rc $lrc, a full run gives $want"
  fi
fi
finish
