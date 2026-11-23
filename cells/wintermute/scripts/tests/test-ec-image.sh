#!/usr/bin/env bash
# Harness for the EC image commands as the devshell builds them: ec-pl-build, ec-tables, ec-digest, flash --ec.
#   nix develop .#wintermute -c bash scripts/tests/test-ec-image.sh <dump>
# <dump> is a full 16 MiB dump of this board whose EC region passes its digests; the watts the cases start
# from are read from it. Reads the dump and the board file. Writes a temp dir it removes; the dump is checked
# unchanged at the end. flash is driven into its refusals only, which come before flashrom starts, and the
# harness does not start with an FTDI programmer attached.
set -u
if [ $# -ne 1 ]; then
  sed -n '2,7s/^# \{0,1\}//p' "$0" >&2
  exit 2
fi
dump=$1
here=$(cd "$(dirname "$0")" && pwd)
scripts=$(dirname "$here")
refuse() {
  echo "test-ec-image: not started, $*" >&2
  exit 1
}
for c in ec-pl-build ec-tables ec-digest flash python3 cmp dd sha256sum gawk; do
  command -v "$c" >/dev/null || refuse "no $c on PATH; run inside nix develop .#wintermute"
done
[ -r "$dump" ] || refuse "cannot read $dump"
[ "$(stat -c %s "$dump")" -eq 16777216 ] || refuse "$dump is not 16 MiB"
# A broken refusal in flash --ec would otherwise reach a real chip.
for v in /sys/bus/usb/devices/*/idVendor; do
  [ "$(cat "$v" 2>/dev/null)" != 0403 ] || refuse "an FTDI programmer is attached; unplug it"
done
export BOARD=${BOARD:-xeon}
vals=$(python3 -B "$scripts/lib/board.py" test-ec-image ec.region ec.size ec.banks ec.header.0 ec.body.0 \
  ec.body.1 ec.ac_tables ec.pl_rows.130w.key ec.pl_rows.130w.rows ec.pl_rows.90w.key ec.pl_rows.90w.rows \
  ec.quiet_cpu.0 ec.load_va ec.fan_ptrs ec.pl_ptrs) || exit 1
read -r REGION SIZE BANKS HEADER BODY DIGEST TABLES K1 ROWS K90 ROWS90 QUIET LOADVA FANPTRS PLPTRS <<EOF
$(printf '%s\n' "$vals" | tr '\n' ' ')
EOF
ec-digest check "$dump" "$REGION" >/dev/null 2>&1 || refuse "the EC region of $dump fails its digests"
cur=$(ec-tables pl-get "$dump" "$REGION" "$TABLES" "$K1" 2>/dev/null) || refuse "the rows of tables $TABLES do not hold one PL1 / PL2 pair"
read -r OLD1 OLD2 _ <<<"$cur"
{ [ "$OLD1" -ge 2 ] && [ "$OLD2" -le 254 ]; } || refuse "the rows hold PL1 $OLD1 W / PL2 $OLD2 W, no room for a step either way"
A=$((OLD1 + 1)) B=$((OLD2 + 1)) # the pair the cases build
# The 90w group has its own pair: the chip may carry a build on one group and not the other.
cur=$(ec-tables pl-get "$dump" "$REGION" "$TABLES" "$K90" 2>/dev/null) || refuse "the rows with key $K90 do not hold one PL1 / PL2 pair"
read -r OLD1_90 OLD2_90 _ <<<"$cur"
[ "$OLD2_90" -le 254 ] || refuse "the rows with key $K90 hold PL2 $OLD2_90 W, no room for a step up"
N=7 M=8 # flash numbers: file names carry them, nothing else does

T=$(mktemp -d)
before=$(sha256sum <"$dump")
pass=0 fail=0
# check <name> [file]: judges the exit status of the command before it; on a failure the file's last lines
check() {
  if [ $? -eq 0 ]; then
    pass=$((pass + 1))
    echo "ok   $1"
  else
    fail=$((fail + 1))
    echo "FAIL $1"
    [ -z "${2-}" ] || tail -n 4 "$2"
  fi
}
rd() { echo "$1/cells/wintermute/recon/$BOARD"; }
region() { head -c $((REGION + SIZE)) "$1" | tail -c "$SIZE"; }
what() { if [ "$1" -eq "$2" ]; then echo "pl$1"; else echo "pl$1-$2"; fi; }
sha() { sha256sum <"$1"; }
seal() { (cd "$(rd "$1")" && sha256sum "$2.bin" >"$2.bin.sha256"); }
# mk <dir> <tag> [source]: a checkout root with the layout and one dump of that tag
mk() {
  mkdir -p "$(rd "$1")" "$1/fw"
  printf '%08x:%08x ec\n' "$REGION" $((REGION + SIZE - 1)) >"$(rd "$1")/layout.txt"
  cp "${3:-$dump}" "$(rd "$1")/$2.bin"
  chmod u+w "$(rd "$1")/$2.bin"
  seal "$1" "$2"
}
# flip <file> <offset>..: each byte xor 0xFF, in place
flip() {
  python3 -B -c '
import sys
with open(sys.argv[1], "r+b") as f:
    for o in map(int, sys.argv[2:]):
        f.seek(o)
        b = f.read(1)[0]
        f.seek(o)
        f.write(bytes([b ^ 0xFF]))
' "$@"
}
# poke <file> <offset> <u32>: the word little-endian at the offset, in place
poke() { printf "$(printf '\\x%02x' $(($3 & 255)) $(($3 >> 8 & 255)) $(($3 >> 16 & 255)) $(($3 >> 24 & 255)))" |
  dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }
# put <file> <slice>: the slice over the file's EC region
put() { dd if="$2" of="$1" bs=1M oflag=seek_bytes seek="$REGION" conv=notrunc status=none; }
# run <dir> <ec-pl-build arguments>: prints the exit code, the output is in <dir>/out.txt
run() {
  local d=$1
  shift
  WINTERMUTE_ROOT=$d ec-pl-build "$@" >"$d/out.txt" 2>&1
  echo $?
}
slices() {
  local f n=0
  for f in "$(rd "$1")"/ec-* "$1"/fw/ec-*; do [ ! -e "$f" ] || n=$((n + 1)); done
  echo "$n"
}
# refused <name> <dir> <rc> <not started|STOPPED> <pattern>: one line, no slice anywhere; the archive is empty
# after `not started` and holds the dump copy, named in the line, after STOPPED
refused() {
  local last
  last=$(tail -n 1 "$2/out.txt")
  [ "$3" = 1 ] && [ "$(slices "$2")" = 0 ] && case "$4" in
  STOPPED)
    grep -Eq "^ec-pl-build: STOPPED: .*$5.*; the dump copy .* stays\$" <<<"$last" &&
      [ "$(find "$2/fw" -type f | wc -l)" = 2 ]
    ;;
  *)
    grep -Eq "^ec-pl-build: not started, .*$5" <<<"$last" && [ "$(find "$2/fw" -type f | wc -l)" = 0 ]
    ;;
  esac
  check "$4, no slice left: $1" "$2/out.txt"
}
# build <dir>: the pair A / B from the reference slice
build() { run "$1" "$N" "$T/ref.bin" "$A" "$B" "$1/fw" ${2:+"$2"}; }
tag=pre$N-20260101-0000
region "$dump" >"$T/ref.bin"

echo "# ec-pl-build"
d=$T/good r=$(rd "$d")
mk "$d" "$tag"
rc=$(build "$d")
new=$r/ec-$N-$(what "$A" "$B").bin pre=$r/ec-pre$N.bin
[ "$rc" = 0 ] && tail -n 1 "$d/out.txt" | grep -q "^ec-pl-build: OK n=$N rows=130w changed="
check "PL1 $OLD1 -> $A W, PL2 $OLD2 -> $B W: exit 0, OK last" "$d/out.txt"
[ "$(ec-tables pl-get "$new" 0 "$TABLES" "$K1")" = "$A $B $ROWS" ] && ec-digest check "$new" 0 >/dev/null
check "the build: the rows hold $A / $B W, both digests ok"
{ cmp -l "$pre" "$new" || true; } >"$T/diff.txt"
[ "$(gawk -v b="$BODY" -v d="$DIGEST" '$1 - 1 >= b && $1 - 1 < d' "$T/diff.txt" | wc -l)" = $((2 * ROWS)) ] &&
  [ "$(gawk -v b="$BODY" -v d="$DIGEST" '$1 - 1 < b || $1 - 1 >= d + 32' "$T/diff.txt" | wc -l)" = 0 ] &&
  grep -q "($((2 * ROWS)) in the rows)" "$d/out.txt"
check "the build: $((2 * ROWS)) bytes of the payload changed, the rest in the payload digest, none elsewhere"
cmp -s "$pre" "$T/ref.bin"
check "the rollback slice is the dump's region"
(cd "$r" && sha256sum -c --status "${new##*/}.sha256" "${pre##*/}.sha256") &&
  (cd "$d/fw" && sha256sum -c --status "${new##*/}.sha256" "${pre##*/}.sha256")
check "both slices and their .sha256 in recon and in the archive"
cmp -s "$d/fw/$tag.bin" "$r/$tag.bin"
check "the dump copied to the archive"
grep -q -- "flash)\" --ec $new\$" "$d/out.txt" && grep -q -- "flash)\" --ec $pre\$" "$d/out.txt"
check "the write and the rollback line printed"
grep -Eq "write: VERIFIED, [0-9]+ bytes differ from the dump, 0 outside" "$d/out.txt" &&
  grep -q 'rollback: VERIFIED, chip equals the dump again' "$d/out.txt"
check "both rehearsals on the dummy chip verified"
h=$(sha "$new")
rc=$(build "$d")
[ "$rc" = 1 ] && tail -n 1 "$d/out.txt" | grep -q '^ec-pl-build: not started, .* exists, not overwriting' &&
  [ "$h" = "$(sha "$new")" ]
check "a second run: not started, the slice as it was" "$d/out.txt"
cp "$new" "$T/built.bin"

d=$T/bank r=$(rd "$d")
mk "$d" "$tag"
flip "$r/$tag.bin" $((REGION + BANKS + 4096)) $((REGION + SIZE - 16))
seal "$d" "$tag"
rc=$(build "$d")
[ "$rc" = 0 ] && grep -Eq 'banks from 0x[0-9a-f]+: 2 bytes differ' "$d/out.txt"
check "two bytes of the banks differ from the reference: the build goes on" "$d/out.txt"
[ "$(cmp -l "$r/ec-$N-$(what "$A" "$B").bin" "$T/built.bin" | wc -l)" = 2 ] &&
  [ "$(cmp -l "$r/ec-pre$N.bin" "$T/ref.bin" | wc -l)" = 2 ]
check "the bank bytes are carried into both slices"

# stopped <name> <pattern> <offset in the region>: a dump with that byte flipped
stopped() {
  d=$T/case$((pass + fail))
  mk "$d" "$tag"
  flip "$(rd "$d")/$tag.bin" $((REGION + $3))
  seal "$d" "$tag"
  refused "$1" "$d" "$(build "$d")" STOPPED "$2"
}
stopped "a byte at the start of the payload" "fails its digests" $((BODY + 16))
stopped "the last byte of the payload" "fails its digests" $((DIGEST - 1))
stopped "a byte of the header" "fails its digests" $((HEADER + 4))
stopped "a byte between the payload digest and the banks" "below 0x[0-9a-f]+ differ" $(((DIGEST + 32 + BANKS) / 2))
d=$T/done
mk "$d" "$tag"
put "$(rd "$d")/$tag.bin" "$T/built.bin"
seal "$d" "$tag"
refused "the region already holds the build" "$d" "$(build "$d")" STOPPED "below 0x[0-9a-f]+ differ"
d=$T/same
mk "$d" "$tag"
refused "the pair the rows already hold" "$d" "$(run "$d" "$N" "$T/ref.bin" "$OLD1" "$OLD2" "$d/fw")" STOPPED \
  "already hold PL1 $OLD1 W / PL2 $OLD2 W"
d=$T/refbad
mk "$d" "$tag"
cp "$T/ref.bin" "$T/refbad.bin"
flip "$T/refbad.bin" $((BODY + 16))
refused "a reference slice that fails its digests" "$d" "$(run "$d" "$N" "$T/refbad.bin" "$A" "$B" "$d/fw")" \
  STOPPED "refbad.bin fails its digests"

d=$T/two
mk "$d" "$tag"
mk "$d" "pre$N-20260101-0005"
refused "two dumps of this number" "$d" "$(build "$d")" "not started" "2 dumps match"
rc=$(build "$d" "$(rd "$d")/pre$N-20260101-0005.bin")
[ "$rc" = 0 ] && grep -q '^== dump .*0005\.bin' "$d/out.txt"
check "two dumps, one named as the last argument: built from that one" "$d/out.txt"
d=$T/nodump
mkdir -p "$(rd "$d")" "$d/fw"
refused "no dump of this number" "$d" "$(build "$d")" "not started" "run dump pre$N first"
d=$T/sha
mk "$d" "$tag"
flip "$(rd "$d")/$tag.bin" 16
refused "a dump that is not what its .sha256 says" "$d" "$(build "$d")" "not started" "does not match its .sha256"
d=$T/short
mk "$d" "$tag"
truncate -s -1 "$(rd "$d")/$tag.bin"
seal "$d" "$tag"
refused "a dump one byte short" "$d" "$(build "$d")" "not started" "is not 16 MiB"
d=$T/order
mk "$d" "$tag"
refused "PL1 above PL2" "$d" "$(run "$d" "$N" "$T/ref.bin" "$((B + 1))" "$B" "$d/fw")" "not started" \
  "PL1 $((B + 1)) W above PL2 $B W"
d=$T/refsz
mk "$d" "$tag"
refused "a full dump as the reference" "$d" "$(run "$d" "$N" "$dump" "$A" "$B" "$d/fw")" "not started" \
  "is not a $SIZE-byte EC region slice"
d=$T/noarch
mk "$d" "$tag"
refused "no archive directory" "$d" "$(run "$d" "$N" "$T/ref.bin" "$A" "$B" "$d/nowhere")" "not started" \
  "is not a writable directory"

WINTERMUTE_ROOT=$T/u ec-pl-build >"$T/u.txt" 2>&1
[ $? = 2 ] && grep -q '^usage: ec-pl-build \[--rows <group>\] <n>' "$T/u.txt"
check "no arguments: usage, exit 2" "$T/u.txt"
WINTERMUTE_ROOT=$T/u ec-pl-build 5x "$T/ref.bin" "$A" "$B" "$T" >/dev/null 2>&1
[ $? = 2 ]
check "a flash number that is not a number: usage, exit 2"
WINTERMUTE_ROOT=$T/u ec-pl-build "$N" "$T/ref.bin" "0$A" "$B" "$T" >/dev/null 2>&1
[ $? = 2 ]
check "watts with a leading zero: usage, exit 2"

# The chip as the build left it; the reference is then the build.
cp "$dump" "$T/after.bin"
chmod u+w "$T/after.bin"
put "$T/after.bin" "$T/built.bin"
tag2=pre$M-20260102-0000
d=$T/back r=$(rd "$d")
mk "$d" "$tag2" "$T/after.bin"
rc=$(run "$d" "$M" "$T/built.bin" "$OLD1" "$OLD2" "$d/fw")
[ "$rc" = 0 ] && tail -n 1 "$d/out.txt" | grep -q "^ec-pl-build: OK n=$M rows=130w changed="
check "the old pair on top of the build: exit 0, OK last" "$d/out.txt"
cmp -s "$r/ec-$M-$(what "$OLD1" "$OLD2").bin" "$T/ref.bin"
check "that build is the dump's region again, byte for byte"
cmp -s "$r/ec-pre$M.bin" "$T/built.bin"
check "its rollback slice is the first build"
d=$T/lower r=$(rd "$d")
mk "$d" "$tag2" "$T/after.bin"
low=$((OLD1 - 1))
rc=$(run "$d" "$M" "$T/built.bin" "$low" "$low" "$d/fw")
[ "$rc" = 0 ] && [ "$(ec-tables pl-get "$r/ec-$M-pl$low.bin" 0 "$TABLES" "$K1")" = "$low $low $ROWS" ] &&
  grep -q "($((2 * ROWS)) in the rows)" "$d/out.txt"
check "both limits below the PL1 in the rows ($low / $low W on top of the build)" "$d/out.txt"
d=$T/one r=$(rd "$d")
mk "$d" "$tag"
rc=$(run "$d" "$N" "$T/ref.bin" "$low" "$OLD2" "$d/fw")
[ "$rc" = 0 ] && [ "$(ec-tables pl-get "$r/ec-$N-$(what "$low" "$OLD2").bin" 0 "$TABLES" "$K1")" = "$low $OLD2 $ROWS" ] &&
  grep -q "($ROWS in the rows)" "$d/out.txt"
check "PL1 alone: $ROWS bytes in the rows" "$d/out.txt"

# The 90w group: the rows a 90-129 W source selects, the brick through the dock among them.
A90=$((OLD1_90 + 1)) B90=$((OLD2_90 + 1))
d=$T/rows90 r=$(rd "$d")
mk "$d" "$tag"
rc=$(run "$d" --rows 90w "$N" "$T/ref.bin" "$A90" "$B90" "$d/fw")
new90=$r/ec-$N-90w-$(what "$A90" "$B90").bin
[ "$rc" = 0 ] && tail -n 1 "$d/out.txt" | grep -q "^ec-pl-build: OK n=$N rows=90w changed=" &&
  grep -q "^== patch: rows 90w (key $K90, $ROWS90 rows): PL1 $OLD1_90 -> $A90 W, PL2 $OLD2_90 -> $B90 W" "$d/out.txt"
check "--rows 90w, PL1 $OLD1_90 -> $A90 W, PL2 $OLD2_90 -> $B90 W: exit 0, the group in the patch and OK lines" "$d/out.txt"
[ -e "$new90" ] && [ "$(ec-tables pl-get "$new90" 0 "$TABLES" "$K90")" = "$A90 $B90 $ROWS90" ] &&
  [ "$(ec-tables pl-get "$new90" 0 "$TABLES" "$K1")" = "$OLD1 $OLD2 $ROWS" ] && ec-digest check "$new90" 0 >/dev/null
check "the slice carries the group in its name; its rows hold the pair, the 130w rows as in the dump, digests ok"
{ cmp -l "$r/ec-pre$N.bin" "$new90" || true; } >"$T/diff.txt"
[ "$(gawk -v b="$BODY" -v d="$DIGEST" '$1 - 1 >= b && $1 - 1 < d' "$T/diff.txt" | wc -l)" = $((2 * ROWS90)) ] &&
  [ "$(gawk -v b="$BODY" -v d="$DIGEST" '$1 - 1 < b || $1 - 1 >= d + 32' "$T/diff.txt" | wc -l)" = 0 ]
check "--rows 90w: $((2 * ROWS90)) bytes of the payload changed, the rest in the payload digest, none elsewhere"
d=$T/nogroup
mk "$d" "$tag"
refused "a group the board file does not have" "$d" "$(run "$d" --rows 95w "$N" "$T/ref.bin" "$A" "$B" "$d/fw")" "not started" \
  "no ec.pl_rows.95w.key in the"
WINTERMUTE_ROOT=$T/u ec-pl-build --rows "$N" "$T/ref.bin" "$A" "$B" "$T" >"$T/u.txt" 2>&1
[ $? = 2 ] && grep -q '^usage: ec-pl-build' "$T/u.txt"
check "--rows that eats the flash number: usage, exit 2" "$T/u.txt"
WINTERMUTE_ROOT=$T/u ec-pl-build --rows 'x y' "$N" "$T/ref.bin" "$A" "$B" "$T" >"$T/u.txt" 2>&1
[ $? = 2 ] && grep -q '^usage: ec-pl-build' "$T/u.txt"
check "a group name with a space: usage, exit 2" "$T/u.txt"

echo "# ec-tables"
f=$T/t.bin
cp "$T/ref.bin" "$f"
h=$(sha "$f")
# kept <name> <exit code> <pattern> <command..>: that exit code, the pattern on stderr, $f as it was
kept() {
  local name=$1 want=$2 pat=$3 out rc
  shift 3
  out=$("$@" 2>&1 >/dev/null)
  rc=$?
  [ "$rc" = "$want" ] && grep -q -- "$pat" <<<"$out" && [ "$(sha "$f")" = "$h" ]
  check "$name: exit $want, the image as it was"
  [ "$rc" = "$want" ] || echo "     exit $rc: $out" | head -n 3
}
plset() { ec-tables pl-set "$f" 0 "$@"; }
[ "$(ec-tables pl-get "$f" 0 "$TABLES" "$K1")" = "$OLD1 $OLD2 $ROWS" ] &&
  [ "$(ec-tables pl-get "$dump" "$REGION" "$TABLES" "$K1")" = "$OLD1 $OLD2 $ROWS" ]
check "pl-get: the same pair and row count from the slice and from the dump at the region offset"
# Rows of a group by k2: the dump of the tables lists each row's k2 once per table, so the first k2 selects
# one row per table, and the rest of the list the others.
k2s=$(
  python3 -B - "$f" "${TABLES%%,*}" "$K1" "$PLPTRS" "$LOADVA" "$BODY" <<'PY'
import struct, sys
d = open(sys.argv[1], "rb").read()
t, k1, ptrs, va, body = (int(x) for x in sys.argv[2:])
p = struct.unpack_from("<I", d, ptrs - va + body + 4 * t)[0] - va + body
k2 = []
while not (d[p] == 0 and d[p + 1] == 0 and d[p + 2] == 0) or not k2:
    if d[p] == k1:
        k2.append(d[p + 1])
    p += 12
print(*k2)
PY
)
set -- $k2s
first=$1
shift
rest=$(
  IFS=,
  echo "$*"
)
ntab=$(tr ',' '\n' <<<"$TABLES" | wc -l)
[ "$(ec-tables pl-get "$f" 0 "$TABLES" "$K1:$first")" = "$OLD1 $OLD2 $ntab" ]
check "pl-get with one k2: one row per table"
[ "$(ec-tables pl-get "$f" 0 "$TABLES" "$K1:$rest")" = "$OLD1 $OLD2 $((ROWS - ntab))" ] &&
  [ "$(ec-tables pl-get "$f" 0 "$TABLES" "$K1:$first,$rest")" = "$OLD1 $OLD2 $ROWS" ]
check "pl-get with the other k2 values: the rest of the group; with all of them: the group"
[ "$(ec-tables dump "$f" 0 | wc -l)" = 16 ] && ec-tables dump "$f" 0 | grep -Eq "^ *${TABLES%%,*} 0x[0-9a-f]+ +[0-9]+ rows  PL1 \[.*\b$OLD1\b"
check "dump: sixteen tables, the first AC one lists PL1 $OLD1"
kept "pl-set, an old value the rows do not hold" 1 "pl1 is $OLD1, not $A" plset "$TABLES" "$K1" pl1 "$A" "$((A + 1))" "$ROWS"
kept "pl-set, one row fewer than there are" 1 "rows with k1 $K1, expected $((ROWS - 1))" plset "$TABLES" "$K1" pl1 "$OLD1" "$A" "$((ROWS - 1))"
kept "pl-set, a k2 list that selects fewer rows than named" 1 "rows with k1 $K1 k2 $first, expected $ROWS" plset "$TABLES" "$K1:$first" pl1 "$OLD1" "$A" "$ROWS"
kept "pl-get, a key with a colon and no k2" 2 "ec-tables pl-get <image>" ec-tables pl-get "$f" 0 "$TABLES" "$K1:"
kept "pl-get, a k2 that is not a number" 2 "ec-tables pl-get <image>" ec-tables pl-get "$f" 0 "$TABLES" "$K1:x"
kept "pl-set, PL1 above the PL2 of its row" 1 "PL1 $B above PL2 $OLD2" plset "$TABLES" "$K1" pl1 "$OLD1" "$B" "$ROWS"
kept "pl-set, PL2 below the PL1 of its row" 1 "PL1 $OLD1 above PL2 $low" plset "$TABLES" "$K1" pl2 "$OLD2" "$low" "$ROWS"
kept "pl-set, one table named twice" 1 "two indices share a table" plset "${TABLES%%,*},${TABLES%%,*}" "$K1" pl1 "$OLD1" "$A" "$ROWS"
kept "pl-set, a value over a byte" 1 "must fit the row byte" plset "$TABLES" "$K1" pl1 "$OLD1" 256 "$ROWS"
kept "pl-set, a table index past the sixteen" 1 "a table index outside 0..15" plset "${TABLES%%,*},16" "$K1" pl1 "$OLD1" "$A" "$ROWS"
kept "pl-set, a field that is neither pl1 nor pl2" 2 "ec-tables pl-set <image>" plset "$TABLES" "$K1" pl3 "$OLD1" "$A" "$ROWS"
kept "an unknown subcommand" 2 "ec-tables dump <image>" ec-tables fan-quiet "$f" 0
kept "no arguments" 2 "ec-tables dump <image>" ec-tables
kept "an image that is not there" 1 "^ec-tables: not started, .*none.bin: No such file" ec-tables dump "$T/none.bin"
flip "$f" $((HEADER + 4))
h=$(sha "$f")
kept "an image with another header" 1 "^ec-tables: not started, .* header digest is not" ec-tables dump "$f" 0
cp "$T/ref.bin" "$f"
h=$(sha "$f")
if [ "$(id -u)" -ne 0 ]; then
  chmod a-w "$f"
  kept "pl-set on an image it cannot write" 1 "^ec-tables: not started, .* is not writable" plset "$TABLES" "$K1" pl1 "$OLD1" "$A" "$ROWS"
  kept "fix on an image it cannot write" 1 "^ec-digest: not started, .* is not writable" ec-digest fix "$f" 0
  chmod u+w "$f"
fi

plset "$TABLES" "$K1" pl2 "$OLD2" "$B" "$ROWS" >"$T/o.txt" 2>&1 && plset "$TABLES" "$K1" pl1 "$OLD1" "$A" "$ROWS" >>"$T/o.txt" 2>&1 &&
  [ "$(grep -c '^ec-tables: OK' "$T/o.txt")" = 2 ] && [ "$(grep -c '^table ' "$T/o.txt")" = $((2 * ROWS)) ]
check "pl-set PL2 then PL1: OK twice, one line per row" "$T/o.txt"
ec-digest check "$f" 0 >"$T/o.txt" 2>&1
[ $? = 1 ] && grep -q '^header .* ok$' "$T/o.txt" && grep -q '^payload .* MISMATCH$' "$T/o.txt"
check "ec-digest check after the edit: header ok, payload MISMATCH, exit 1" "$T/o.txt"
ec-digest fix "$f" 0 | tail -n 1 | grep -q '^ec-digest: OK payload digest written' && ec-digest check "$f" 0 >/dev/null
check "ec-digest fix: OK last, check passes after it"
cmp -s "$f" "$T/built.bin"
check "pl-set and fix by hand give the slice ec-pl-build made"

# A PL1 value no table holds, so the unguarded replace has a way back.
free=$(ec-tables dump "$T/ref.bin" 0 | gawk '{ sub(/.*PL1 \[/, ""); sub(/\].*/, ""); n = split($0, v, ", "); for (i = 1; i <= n; i++) seen[v[i]] = 1 }
  END { for (w = 1; w < 256; w++) if (!(w in seen)) { print w; exit } }')
cp "$T/ref.bin" "$f"
a=$(ec-tables patch "$f" "$OLD1" "$free" 0 | tail -n 1)
b=$(ec-tables patch "$f" "$free" "$OLD1" 0 | tail -n 1)
grep -Eq "^ec-tables: OK [1-9][0-9]* rows PL1 $OLD1 -> $free W" <<<"$a" && [ "${a%% rows*}" = "${b%% rows*}" ] && cmp -s "$f" "$T/ref.bin"
check "patch $OLD1 -> $free W and back: the same row count, the image as before"

h=$(sha "$f")
old=$(ec-tables fan "$f" 0 "$QUIET" | gawk '{ print $NF }')
step=$(printf '%s%02x%s' "${old:0:2}" $(((0x${old:2:2} + 1) & 0x7f)) "${old:4}")
[ "$(ec-tables fan "$f" | wc -l)" = "$(python3 -B "$scripts/lib/board.py" test-ec-image ec.quiet_cpu | tr ',' '\n' | wc -l)" ] &&
  [ ${#old} = 48 ] && ec-tables fan "$f" 0 "$QUIET" | grep -q "^idx $QUIET row [0-9]* quiet cpu 0x"
check "fan: the board's quiet CPU curves by default; a curve is 24 step bytes"
kept "fan, an index past the 320" 1 "the pointer table has 320 entries" ec-tables fan "$f" 0 320
kept "fan-set, old bytes the struct does not hold" 1 "!= old" ec-tables fan-set "$f" 0 "$QUIET" "$step" "$old"
kept "fan-set, one struct named twice" 1 "two indices share a struct" ec-tables fan-set "$f" 0 "$QUIET,$QUIET" "$old" "$step"
kept "fan-set, 23 step bytes" 1 "must be 24 bytes" ec-tables fan-set "$f" 0 "$QUIET" "${old:2}" "$step"
ec-tables fan-set "$f" 0 "$QUIET" "$old" "$step" | tail -n 1 | grep -q '^ec-tables: OK 1 structs written' &&
  [ "$(ec-tables fan "$f" 0 "$QUIET" | gawk '{ print $NF }')" = "$step" ]
check "fan-set with the bytes fan printed, one threshold up by 1: OK, read back"
ec-tables fan-set "$f" 0 "$QUIET" "$step" "$old" >/dev/null 2>&1 && cmp -s "$f" "$T/ref.bin"
check "fan-set back: the image as before"
ec-tables fan "$f" 0 "$(seq -s, 0 319)" >"$T/o.txt" 2>&1 &&
  [ "$(grep -Ec '^idx [0-9]+ row [0-9]+ [a-z]+ [a-z]+ 0x[0-9a-f]+ (crit [0-9]+ .* [0-9a-f]{48}| no curve)$' "$T/o.txt")" = 320 ]
check "fan over the whole pointer table: 320 lines, each a curve or no curve" "$T/o.txt"
null=$(gawk '/no curve$/ { print $2; exit }' "$T/o.txt")
if [ -n "$null" ]; then
  kept "fan-set on an index without a curve" 1 "idx $null: no curve" ec-tables fan-set "$f" 0 "$null" "$old" "$step"
fi
# Byte 3 of a pointer: the VA leaves the body, the header digest still passes.
ptr() { echo $(($1 - LOADVA + BODY + 4 * $2 + $3)); }
flip "$f" "$(ptr "$FANPTRS" "$QUIET" 3)"
h=$(sha "$f")
kept "fan, a curve pointer outside the EC body" 1 "idx $QUIET: curve pointer 0x[0-9a-f]* is outside the EC body" ec-tables fan "$f" 0 "$QUIET"
kept "fan-set through that pointer" 1 "is outside the EC body" ec-tables fan-set "$f" 0 "$QUIET" "$old" "$step"
last=$((LOADVA + DIGEST - BODY - 0x28)) # the last VA a 0x28-byte struct fits at
poke "$f" "$(ptr "$FANPTRS" "$QUIET" 0)" "$last"
ec-tables fan "$f" 0 "$QUIET" 2>&1 | grep -q "^idx $QUIET .* $(printf '0x%x' "$last") crit "
check "fan, a curve that ends with the body: printed"
poke "$f" "$(ptr "$FANPTRS" "$QUIET" 0)" $((last + 1))
h=$(sha "$f")
kept "fan, a curve that ends one byte past the body" 1 "is outside the EC body" ec-tables fan "$f" 0 "$QUIET"
cp "$T/ref.bin" "$f"
flip "$f" "$(ptr "$PLPTRS" "${TABLES%%,*}" 3)"
h=$(sha "$f")
kept "dump, a table pointer outside the EC body" 1 "table ${TABLES%%,*}: pointer 0x[0-9a-f]* is outside the EC body" ec-tables dump "$f" 0
kept "pl-set through that pointer" 1 "is outside the EC body" plset "$TABLES" "$K1" pl1 "$OLD1" "$A" "$ROWS"

echo "# ec-digest"
cp "$T/ref.bin" "$f"
h=$(sha "$f")
ec-digest check "$f" 0 >"$T/o.txt" 2>&1 && [ "$(grep -c ' ok' "$T/o.txt")" = 2 ] &&
  ec-digest check "$dump" "$REGION" 2>&1 | cmp -s - "$T/o.txt"
check "check: header ok, payload ok, the same two lines from the dump at the region offset" "$T/o.txt"
kept "an unknown subcommand" 2 "ec-digest check <image>" ec-digest verify "$f" 0
kept "no arguments" 2 "ec-digest check <image>" ec-digest
kept "an offset that is not a number" 2 "ec-digest check <image>" ec-digest check "$f" zz
kept "an image that is not there" 1 "^ec-digest: not started, .*none.bin: No such file" ec-digest check "$T/none.bin"
kept "an image shorter than the region" 1 "^ec-digest: not started, .* is shorter than an EC region" ec-digest check "$f" 4096
flip "$f" $((HEADER + 4))
h=$(sha "$f")
kept "check, another header" 1 "^ec-digest: not started, .* header digest is not" ec-digest check "$f" 0
kept "fix, another header" 1 "^ec-digest: not started, .* header digest is not" ec-digest fix "$f" 0

echo "# flash"
d=$T/good
out=$(WINTERMUTE_ROOT=$d flash --ec "$dump" 2>&1)
[ $? = 1 ] && tail -n 1 <<<"$out" | grep -q '^flash: not started, .* is not a 0x50000-byte EC region slice'
check "flash --ec, a full dump: not started"
out=$(WINTERMUTE_ROOT=$d flash --ec "$T/refbad.bin" 2>&1)
[ $? = 1 ] && tail -n 1 <<<"$out" | grep -q '^flash: not started, .* fails its EC digests'
check "flash --ec, a slice with a stale payload digest: not started"

[ "$before" = "$(sha256sum <"$dump")" ]
check "the dump is unchanged"
rm -rf "$T"
echo "test-ec-image: $([ "$fail" -eq 0 ] && echo OK || echo STOPPED:) $pass passed, $fail failed"
[ "$fail" -eq 0 ]
