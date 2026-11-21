# shellcheck shell=bash
# Body of the pl1-watch devshell command; devshells.nix sets $board ahead of it.

LOADED_BUSY=10
INTERVAL=5
COLS=Time_Of_Day_Seconds,Busy%,Bzy_MHz,PkgTmp,PkgWatt,CorWatt,GFXWatt

usage() {
  cat <<'EOF'
usage: pl1-watch <limit-W> <log>
       pl1-watch sum <log> [limit-W]

Logs package power, frequency and temperature every 5 s until Ctrl-C, then
counts the loaded samples (Busy% >= 10) that sat at the limit: PkgWatt within
0.5 W of <limit-W> and Bzy_MHz more than 50 below the board's all-core ceiling.
  <limit-W>  the PL1 in force, as `ec-pl show` prints it in the cached row
  sum        the same count from a finished log, no root; the limit comes
             from the log's first line unless given
Reads MSRs through turbostat (0x64F as the LimRsn column), sysfs and the board
file. Writes <log>, which must not exist. Root.
The last line is "pl1-watch: done, ..." or "pl1-watch: STOPPED: ...".
EOF
}

refuse() {
  echo "pl1-watch: not started, $*" >&2
  exit 1
}

summary() { # log, limit W, ceiling MHz
  awk -v limit="$2" -v top="$3" -v busy="$LOADED_BUSY" '
    BEGIN { cap = limit - 0.5; ceil = top - 50 }
    /^==/ { next }
    $1 == "Time_Of_Day_Seconds" { for (i = 1; i <= NF; i++) col[$i] = i; nf = NF; next }
    nf && NF == nf && $1 ~ /^[0-9.]+$/ {
      n++
      if (!t0) t0 = $1
      t1 = $1
      w = $col["PkgWatt"]; mhz = $col["Bzy_MHz"]; tmp = $col["PkgTmp"]
      if (w > wmax) wmax = w
      if (tmp > tmax) tmax = tmp
      if ("LimRsn" in col) {
        r = strtonum($col["LimRsn"])
        # 0x64F status bits: 0 PROCHOT, 1 thermal, 10 PL1, 11 PL2.
        if (int(r / 1024) % 2) pl1++
        if (int(r / 2048) % 2) pl2++
        if (r % 4) hot++
      }
      if ($col["Busy%"] < busy) next
      loaded++; wsum += w; msum += mhz
      if (w >= cap && mhz < ceil) hit++
    }
    END {
      if (!n) exit 1
      printf "== result: %d samples over %d s, %d loaded (Busy%% >= %d)\n", n, t1 - t0, loaded, busy
      if (loaded)
        printf "== at the limit (PkgWatt >= %.1f and Bzy_MHz < %d): %d of %d loaded = %.0f %%; loaded mean %.1f W, %.0f MHz\n",
          cap, ceil, hit, loaded, 100 * hit / loaded, wsum / loaded, msum / loaded
      printf "== max PkgWatt %.1f, max PkgTmp %d C\n", wmax, tmax
      if ("LimRsn" in col)
        printf "== LimRsn samples with the bit set: PL1 %d, PL2 %d, PROCHOT or thermal %d\n", pl1, pl2, hot
    }' "$1"
}

watts() {
  case "$1" in
  "" | 0* | *[!0-9]*) return 1 ;;
  esac
}

if [ "${1-}" = sum ]; then
  if [ $# -lt 2 ] || [ $# -gt 3 ] || { [ $# -eq 3 ] && ! watts "$3"; }; then
    usage >&2
    exit 2
  fi
  [ -r "$2" ] || refuse "cannot read $2"
  head=$(head -n 1 "$2")
  limit=${3-}
  [ -n "$limit" ] || limit=$(printf '%s\n' "$head" | sed -n 's/.* limit \([0-9]*\) W.*/\1/p')
  [ -n "$limit" ] || refuse "$2 names no limit in its first line; give it: pl1-watch sum $2 <limit-W>"
  top=$(printf '%s\n' "$head" | sed -n 's/.* ceiling \([0-9]*\) MHz.*/\1/p')
  if [ -z "$top" ]; then
    top=$(python3 "$board" pl1-watch cpu.allcore_mhz) || exit 1
  fi
  summary "$2" "$limit" "$top" || refuse "no samples in $2"
  exit 0
fi

if [ $# -ne 2 ] || ! watts "$1"; then
  usage >&2
  exit 2
fi
limit=$1 out=$2
top=$(python3 "$board" pl1-watch --machine cpu.allcore_mhz) || exit 1
[ "$(id -u)" -eq 0 ] || refuse "turbostat needs root; run it under sudo --preserve-env=BOARD,WINTERMUTE_ROOT"
[ ! -e "$out" ] || refuse "$out exists, not overwriting"
[ -d "$(dirname "$out")" ] || refuse "no directory for $out"

# One short sample decides the column set. An --add column is always printed and stays out of --show:
# turbostat takes an unknown --show name for a sysfs counter and exits.
add=(--add "msr0x64f,u32,package,raw,LimRsn")
note=
probe=$(turbostat --quiet --Summary --interval 1 --num_iterations 1 "${add[@]}" --show "$COLS" 2>&1)
hdr=$(printf '%s\n' "$probe" | grep -m1 '^Time_Of_Day_Seconds')
case "$hdr" in
*LimRsn*) ;;
*)
  note=$(printf '%s\n' "$probe" | head -n 1)
  add=()
  probe=$(turbostat --quiet --Summary --interval 1 --num_iterations 1 --show "$COLS" 2>&1)
  hdr=$(printf '%s\n' "$probe" | grep -m1 '^Time_Of_Day_Seconds')
  ;;
esac
for c in Busy% Bzy_MHz PkgTmp PkgWatt; do
  case "$hdr" in
  *"$c"*) ;;
  *) refuse "turbostat gives no $c: $(printf '%s\n' "$probe" | head -n 1)" ;;
  esac
done

supply=battery
! grep -qs 1 /sys/class/power_supply/AC*/online || supply=AC
{
  echo "== pl1-watch limit $limit W, ceiling $top MHz, $(date -Is) bios $(cat /sys/class/dmi/id/bios_version)" \
    "kernel $(uname -r), on $supply"
  echo "== governor $(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)," \
    "no_turbo $(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null)"
  [ -z "$note" ] || echo "== LimRsn not logged: $note"
} >"$out"
[ -z "${SUDO_UID-}" ] || chown "$SUDO_UID:${SUDO_GID:-0}" "$out"
cat "$out"
echo "pl1-watch: logging to $out every $INTERVAL s; Ctrl-C here when the load is over"

# The shell has to outlive Ctrl-C to write the result; turbostat still gets the signal.
trap : INT TERM HUP
turbostat --quiet --Summary --interval "$INTERVAL" "${add[@]}" --show "$COLS" 2>&1 | tee -i -a "$out" >/dev/null
trap - INT TERM HUP

if ! result=$(summary "$out" "$limit" "$top"); then
  echo "pl1-watch: STOPPED: turbostat gave no sample; $out stays"
  exit 1
fi
printf '%s\n' "$result" | tee -a "$out"
echo "pl1-watch: done, $(grep -c '^[0-9]' "$out") samples in $out"
