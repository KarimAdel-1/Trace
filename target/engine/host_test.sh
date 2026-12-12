#!/bin/sh
# host_test.sh - build and run the libtrace-engine unit tests on a POSIX host.
#
# Same steps as host_test.ps1: strict build + tests, UBSan build + tests, kct-check smoke
# test, fuzz harness (tests/fuzz). Uses $CC if set, else `zig cc`, else cc.
#   OUT_DIR=/tmp/x NO_SANITIZE=1 FUZZ_ITERATIONS=300000 ./host_test.sh
#
# SPDX-License-Identifier: Apache-2.0
set -eu

ENGINE=$(cd "$(dirname "$0")" && pwd)
OUT_DIR=${OUT_DIR:-${TMPDIR:-/tmp}/trc_engine_tests}
mkdir -p "$OUT_DIR"

if [ -n "${CC:-}" ]; then
    set -- $CC
elif command -v zig >/dev/null 2>&1; then
    set -- zig cc
else
    set -- cc
fi

FLAGS="-std=c99 -Wall -Wextra -Werror -pedantic -I$ENGINE/include -I$ENGINE/src"
ENGINE_SRCS=$(ls "$ENGINE"/src/*.c)
TEST_SRCS=$(ls "$ENGINE"/tests/*.c | grep -v '/kct_check\.c$')

step() { printf '==> %s\n' "$1"; }
fail() { printf 'FAILED: %s\n' "$1" >&2; exit 1; }

step "strict build ($*)"
# shellcheck disable=SC2086
"$@" $FLAGS -O2 -o "$OUT_DIR/test_engine" $ENGINE_SRCS $TEST_SRCS || fail "strict build"
"$OUT_DIR/test_engine" || fail "unit tests (strict build)"

if [ -z "${NO_SANITIZE:-}" ]; then
    step "UBSan build (-fsanitize=undefined)"
    # shellcheck disable=SC2086
    "$@" $FLAGS -O1 -g -fsanitize=undefined -fno-sanitize-trap=undefined \
        -fno-sanitize-recover=undefined -o "$OUT_DIR/test_engine_ubsan" \
        $ENGINE_SRCS $TEST_SRCS || fail "UBSan build"
    "$OUT_DIR/test_engine_ubsan" | tail -n 1 || fail "unit tests (UBSan build)"
fi

step "kct-check"
# shellcheck disable=SC2086
"$@" $FLAGS -O2 -o "$OUT_DIR/kct-check" $ENGINE_SRCS "$ENGINE/tests/kct_check.c" \
    || fail "kct-check build"
"$OUT_DIR/kct-check" -v "$ENGINE/tests/data/brake_by_wire.kct" || fail "kct-check rejected a valid bundle"
rc=0
msg=$("$OUT_DIR/kct-check" "$ENGINE/tests/data/bad_field_type.kct" 2>&1) || rc=$?
[ "$rc" -eq 1 ] || fail "kct-check on an invalid bundle exited $rc"
case $msg in
    *"line 6: unknown field type 'u24'"*) ;;
    *) fail "unexpected kct-check error: $msg" ;;
esac
printf 'kct-check correctly rejected bad_field_type.kct: %s\n' "$msg"
FUZZ_ITERATIONS=${FUZZ_ITERATIONS:-20000}
if [ "$FUZZ_ITERATIONS" -gt 0 ]; then
    step "fuzz ($FUZZ_ITERATIONS iterations)"
    if [ -z "${NO_SANITIZE:-}" ]; then
        FUZZ_FLAGS="-O1 -g -fsanitize=undefined -fno-sanitize-trap=undefined -fno-sanitize-recover=undefined"
    else
        FUZZ_FLAGS="-O2"
    fi
    # shellcheck disable=SC2086
    "$@" $FLAGS $FUZZ_FLAGS -o "$OUT_DIR/fuzz_engine" $ENGINE_SRCS "$ENGINE/tests/test_util.c" \
        "$ENGINE/tests/fuzz/fuzz_engine.c" || fail "fuzz build"
    "$OUT_DIR/fuzz_engine" "$FUZZ_ITERATIONS" || fail "fuzz harness"
fi
printf 'ALL ENGINE CHECKS PASSED  (kct-check: %s)\n' "$OUT_DIR/kct-check"
