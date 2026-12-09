#!/bin/sh
# target_checks.sh - POSIX equivalent of target/syntax_check.ps1 -Strict and
# target/agent/tests/run_tests.ps1, for CI on Linux.
#
# The PowerShell scripts build include paths with backslashes, which native tools on Linux
# do not understand, so CI runs the same zig invocations from here. Keep the flags in sync
# with those two scripts.
#
#   sh .github/scripts/target_checks.sh [syntax|agent|all]
#
# Needs `zig` on PATH. No QNX SDP: the syntax check compiles against target/compat stubs
# (NOT QNX headers, see target/compat/README.md); it proves the sources are self-consistent,
# nothing about QNX behaviour.
#
# SPDX-License-Identifier: Apache-2.0
set -eu

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
T="$ROOT/target"
WHAT=${1:-all}
OUT=${TMPDIR:-/tmp}/keel_target_checks
mkdir -p "$OUT"

command -v zig >/dev/null 2>&1 || { echo "zig not found" >&2; exit 2; }

syntax_check() {
    common="-c -std=gnu11 -target x86_64-linux-musl -Wall -Wextra -Wno-unused-parameter \
-Wno-unused-command-line-argument -Werror -D_QNX_SOURCE -I$T/compat -I$T/engine/include -I$T/common"
    failed=0
    for group in agent shim probe demo probe-consumer; do
        case $group in
            agent)          dir=agent; extra="" ;;
            shim)           dir=shim;  extra="-fPIC -fvisibility=hidden" ;;
            probe)          dir=shim;  extra="-DKEEL_PROBE_STATIC" ;;
            demo)           dir=demo;  extra="" ;;
            probe-consumer) dir=demo;  extra="-include $T/shim/keel_probe.h" ;;
        esac
        for f in "$T/$dir"/*.c; do
            obj="$OUT/${group}_$(basename "$f" .c).o"
            # shellcheck disable=SC2086
            if zig cc $common $extra "$f" -o "$obj"; then
                echo "ok    $dir/$(basename "$f") [$group]"
            else
                echo "FAIL  $dir/$(basename "$f") [$group]"
                failed=$((failed + 1))
            fi
        done
    done
    [ "$failed" -eq 0 ] || { echo "$failed file(s) failed the syntax check" >&2; exit 1; }
    echo "syntax check: all files passed"
}

agent_tests() {
    zig cc -std=gnu11 -O2 -g -Wall -Wextra -Wno-unused-parameter -pthread \
        -I"$T/agent" -I"$T/engine/include" -I"$T/common" -o "$OUT/test_agent" \
        "$T/agent/tests/test_agent.c" "$T/agent/kst.c" "$T/agent/kidx.c" "$T/agent/jsonw.c"
    "$OUT/test_agent"
    echo "agent unit tests: PASS"
}

case $WHAT in
    syntax) syntax_check ;;
    agent)  agent_tests ;;
    all)    syntax_check; agent_tests ;;
    *)      echo "usage: $0 [syntax|agent|all]" >&2; exit 2 ;;
esac
