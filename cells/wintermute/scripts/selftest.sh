# Body of the selftest devshell command; devshells.nix sets $scripts and $mainboards ahead of it.

usage() {
  cat <<'EOF'
usage: selftest fakes | selftest all <dump>

Runs the harnesses under scripts/tests/ on the tree this shell was built from.
  fakes        the ones that need no image: the mailbox session, the live EC
               tools and the platform probes on their fakes, the undervolt
               tools, the board's coreboot EC code on port models, the thermal
               run scripts (those run in real time, about five minutes)
  all <dump>   those, then the EC image tools on a full 16 MiB dump of this
               board whose EC region passes its digests
Reads the dump and the board file. Writes a temp dir it removes. Opens no
device; needs no root, user namespaces for the thermal harness, and no
programmer attached for `all`.
Prints each harness's last line, and its failed cases if it has any.
The last line is "selftest: OK ..." or "selftest: STOPPED: ...".
EOF
}

case "${1-}:$#" in
fakes:1) dump= ;;
all:2) dump=$2 ;;
*)
  usage >&2
  exit 2
  ;;
esac
vals=$(python3 -B "$scripts/lib/board.py" selftest mainboard ec.region ec.size) || exit 1
read -r mainboard region size <<EOF
$(printf '%s\n' "$vals" | tr '\n' ' ')
EOF
if [ "$1" = all ]; then
  if [ ! -f "$dump" ] || [ ! -r "$dump" ]; then
    echo "selftest: not started, cannot read $dump" >&2
    exit 1
  fi
  if [ "$(stat -c %s "$dump")" -lt $((region + size)) ]; then
    echo "selftest: not started, $dump ends before the EC region" >&2
    exit 1
  fi
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ran=0 cases=0 failed=
# one <name> <command..>: the harness's last line, and every line of a failed one that is not an ok
one() {
  local name=$1 n
  shift
  ran=$((ran + 1))
  if "$@" >"$work/$name.out" 2>&1; then
    n=$(tail -n 1 "$work/$name.out" | sed -n 's/.* \([0-9][0-9]*\) passed, 0 failed$/\1/p')
    cases=$((cases + ${n:-0}))
  else
    failed="$failed $name"
    grep -v '^ok ' "$work/$name.out" | head -n -1 || true
  fi
  tail -n 1 "$work/$name.out"
}

one test-ecmailbox python3 -B "$scripts/tests/test-ecmailbox.py"
one test-ec-live python3 -B "$scripts/tests/test-ec-live.py"
one test-platform python3 -B "$scripts/tests/test-platform.py"
one test-uv python3 -B "$scripts/tests/test-uv.py"
one test-coreboot-ec python3 -B "$scripts/tests/test-coreboot-ec.py" "$mainboards/$mainboard"
one test-thermal bash "$scripts/tests/test-thermal.sh"
if [ "$1" = all ]; then
  head -c $((region + size)) "$dump" | tail -c "$size" >"$work/ec.bin"
  one test-ec-kvlog python3 -B "$scripts/tests/test-ec-kvlog.py" "$work/ec.bin"
  one test-ec-image bash "$scripts/tests/test-ec-image.sh" "$dump"
fi

if [ -n "$failed" ]; then
  echo "selftest: STOPPED: failed:$failed"
  exit 1
fi
echo "selftest: OK $ran harnesses, $cases cases"
