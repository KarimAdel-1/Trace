"""Differential test: the simulator's KCT parser against the real C engine's.

``trace_qnx.sim.kct.parse_kct`` is a port of ``target/engine/src/kct_parse.c``.  Seeded random
mutations of valid bundles (token insertions, deletions and substitutions from a KCT dictionary,
line duplication, deletion and swaps, CRLF / CR-CR-LF endings, tabs, trailing comments, a BOM,
NUL and control bytes, very long lines and tokens, 33-token lines, out-of-range and odd numbers)
are parsed by both.  They must agree on every text: both accept it, or both reject it with the
same ``line N: reason``.  A sample of the accepted mutants is then driven with a random
observation stream through both checkers, which must produce identical evidence, so "accepted"
also means "understood the same way".  Skipped when zig is not installed.
"""

from __future__ import annotations

import random
import subprocess

import pytest

from trace_qnx.sim.kct import KctError, parse_kct
from test_sim_engine_parity import (EDGE_KCT, ENGINE, FUZZ_BUNDLES, _StreamGen, _assert_same, _run_c,
                                    _run_py, _zig, driver)  # noqa: F401  (driver is a fixture)

ORACLE_C = r"""
/* Reads length-prefixed KCT texts; prints OK or ERR <hex of the error text> for each. */
#include <stdio.h>
#include <stdlib.h>
#include "trc_engine.h"

int main(int argc, char **argv)
{
    static char buf[1 << 20];
    char hdr[64], err[512];
    unsigned long n;
    FILE *f;
    if (argc != 2 || (f = fopen(argv[1], "rb")) == NULL)
        return 2;
    while (fgets(hdr, sizeof hdr, f) != NULL && sscanf(hdr, "%lu", &n) == 1) {
        trc_contracts *c = NULL;
        size_t got = fread(buf, 1, n, f), i;
        if (trc_contracts_parse(buf, got, &c, err, sizeof err) == 0) {
            printf("OK\n");
            trc_contracts_free(c);
        } else {
            printf("ERR ");
            for (i = 0; err[i] != '\0'; i++)
                printf("%02x", (unsigned char)err[i]);
            printf("\n");
        }
    }
    fclose(f);
    return 0;
}
"""

DICT = ["kct", "kct 1", "service", "msg", "rmsg", "field", "stub", "pulse", "state", "trans", "end",
        "type", "size", "reply", "within_us", "min_prio", "eq", "range", "oneof", "monotonic",
        "code", "period_us", "jitter_us", "initial", "$req.", "$req.seq", "$req.1x", "$x", "0", "1",
        "2", "-0", "-1", "+5", "0x", "-0x", "0X1f", "0xFFFF", "0x10000", "0xFFFFFFFFFFFFFFFF",
        "0x10000000000000000", "18446744073709551615", "18446744073709551616",
        "-9223372036854775808", "-9223372036854775809", "4294967295", "4294967296",
        "4294967295000", "4294967295001", "1.5", "4.0", "5.", ".5", "1e3", "-2e-3", "1e309",
        "1e-400", "1.5e", "nan", "inf", "0x1p3", "1_0", "0o7", "0b1", "1,,2", "1,", ",1", "1,2,3",
        ",".join(str(i) for i in range(33)), "u8", "u16", "u64", "i8", "i32", "f32", "f64", "u24",
        "\t", "#", "# note", "\r", "\x0c", "\x0b", "\x7f", "\x00", "\x85", "é", "﻿",
        " ", "a" * 63, "a" * 64, "s/" + "x" * 126, "9abc", "_ok", "ok-no"]


def _mutate(rng: random.Random, text: str) -> str:
    for _ in range(rng.randrange(1, 4)):
        lines = text.split("\n")
        i = rng.randrange(len(lines))
        toks = lines[i].split(" ")
        r = rng.random()
        if r < 0.25:
            toks.insert(rng.randrange(len(toks) + 1), rng.choice(DICT))
            lines[i] = " ".join(toks)
        elif r < 0.37:
            if len(toks) > 1:
                del toks[rng.randrange(len(toks))]
            lines[i] = " ".join(toks)
        elif r < 0.52:
            toks[rng.randrange(len(toks))] = rng.choice(DICT)
            lines[i] = " ".join(toks)
        elif r < 0.6:
            lines.insert(rng.randrange(len(lines) + 1), lines[i])
        elif r < 0.67:
            del lines[i]
        elif r < 0.73:
            j = rng.randrange(len(lines))
            lines[i], lines[j] = lines[j], lines[i]
        elif r < 0.8:
            lines[i] += rng.choice([" # c", "\r", " \t", "\r\r", "\t#\x01", " " * 4100])
        elif r < 0.85:
            lines[i] = " ".join(toks + ["x"] * rng.choice([31 - len(toks), 32 - len(toks), 33]))
        elif r < 0.9 and lines[i]:
            k = rng.randrange(len(lines[i]))
            lines[i] = lines[i][:k] + chr(rng.randrange(1, 0x80)) + lines[i][k + 1:]
        elif r < 0.94:
            lines[i] = "x" * rng.choice([4094, 4095, 4096]) if rng.random() < 0.5 else \
                "#" + "y" * rng.choice([4093, 4094, 4095])
        else:
            text = "\n".join(lines)
            text = rng.choice(["﻿" + text, text.replace("\n", "\r\n"), text.rstrip("\n"),
                               text + "\n\n", text[: rng.randrange(len(text) + 1)]])
            continue
        text = "\n".join(lines)
    return text


def _py_verdict(text: str) -> str:
    try:
        parse_kct(text)
    except KctError as exc:
        return f"ERR {exc}"
    return "OK"


@pytest.fixture(scope="module")
def oracle(tmp_path_factory):
    zig = _zig()
    if zig is None:
        pytest.skip("zig is not installed; cannot build libtrace-engine on the host")
    out = tmp_path_factory.mktemp("kct_oracle")
    src = out / "kct_oracle.c"
    src.write_text(ORACLE_C, encoding="utf-8")
    exe = out / "kct_oracle.exe"
    srcs = [str(p) for p in sorted((ENGINE / "src").glob("*.c"))] + [str(src)]
    proc = subprocess.run([zig, "cc", "-std=c99", "-O1", "-I", str(ENGINE / "include"), "-o",
                           str(exe), *srcs], capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return exe


def _c_verdicts(exe, texts: list[str], tmp_path) -> list[str]:
    path = tmp_path / "texts.bin"
    with open(path, "wb") as f:
        for t in texts:
            b = t.encode("utf-8")
            f.write(b"%d\n" % len(b) + b)
    proc = subprocess.run([str(exe), str(path)], capture_output=True, encoding="ascii", timeout=300)
    assert proc.returncode == 0, proc.stderr
    out = []
    for line in proc.stdout.splitlines():
        out.append(line if line == "OK" else "ERR " + bytes.fromhex(line[4:]).decode("utf-8", "replace"))
    assert len(out) == len(texts)
    return out


SEEDS = [*FUZZ_BUNDLES.values(), EDGE_KCT]


@pytest.mark.parametrize("seed", [11, 12, 13, 14])
def test_mutated_bundles_get_the_same_verdict_and_error(oracle, driver, tmp_path, seed):
    rng = random.Random(seed)
    texts = [_mutate(rng, rng.choice(SEEDS)) for _ in range(2500)]
    c_out = _c_verdicts(oracle, texts, tmp_path)
    mismatches = [(t, c, p) for t, c, p in zip(texts, c_out, map(_py_verdict, texts)) if c != p]
    assert not mismatches, "\n".join(f"{t!r}\n  C : {c}\n  PY: {p}" for t, c, p in mismatches[:5])
    accepted = [t for t, c in zip(texts, c_out) if c == "OK"]
    rejected = len(texts) - len(accepted)
    assert len(accepted) > 200 and rejected > 1000          # both outcomes well exercised

    # Accepted mutants must also be *understood* identically.
    for n, kct in enumerate(accepted[:: max(1, len(accepted) // 6)]):
        contracts = parse_kct(kct)
        if not contracts.services:
            continue
        items = _StreamGen(contracts, seed * 1000 + n).build(300, burst=False)
        _assert_same(_run_c(driver, kct, items, tmp_path), _run_py(kct, items))


@pytest.mark.parametrize("text, error", [
    ("﻿kct 1\r\nservice a b\r\nend\r\n", None),                       # BOM, CRLF: fine
    ("kct 1\nservice a b\nend", None),                                    # no final newline
    ("kct 1\r\r\n", "line 1: unexpected control character 0x0d"),
    ("kct 1\nservice a b\x0cc\nend\n", "line 2: unexpected control character 0x0c"),
    ("kct 1\n" + "#" * 4096 + "\n", "line 2: line is longer than 4095 characters"),
    ("kct 1\n" + "#" * 4094 + "\r\n", None),                            # 4095 with the CR
    ("kct 1\n" + " x" * 33 + "\n", "line 2: too many tokens on one line (limit 32)"),
    ("kct 1\nservice a\x00b\n", "line 2: NUL byte in input"),
    ("kct 0x1\n", None),
    ("kct 1\nservice a b\nmsg M type 1_0 size 2 2\nend\n", "line 3: type: '1_0' is not a number"),
    ("kct 1\nservice a b\nmsg M type 4.0 size 2 2\nend\n", "line 3: type must be an integer, got '4.0'"),
    ("kct 1\nservice a b\nmsg M type 0x200 size 2 2\nfield M f u8 2 oneof 1,,2\nend\n",
     "line 4: field M.f (u8 at offset 2) extends past the maximum size of M (2 bytes)"),
    ("kct 1\nservice a b\nmsg M type 0x200 size 3 3\nfield M f u8 2 oneof 1,,2\nend\n",
     "line 4: field f: empty value in oneof list '1,,2'"),
    ("kct 1\nservice a b\nmsg M type 0x200 size 2 2\nmsg R type 0x200 size 2 2\nend\n",
     "line 4: msg R: type 0x0200 is already used by M (line 3)"),
    ("kct 1\nservice a b\nmsg M type 1 size 2 2\nrmsg R type 1 size 2 2\nend\n", None),
    ("kct 1\nservice a b type_at 6\nmsg M type 1 size 8 8\nend\n", None),
    ("kct 1\nservice a b type_at 6\nmsg M type 1 size 7 7\nend\n",
     "line 3: msg M: minimum size 7 is too small; every message has its 2-byte type at offset 6"),
    ("kct 1\nservice a b type_at 63\nend\n", "line 2: type_at 63 is too large; the limit is 62"),
    ("kct 1\nservice a b offset 6\nend\n",
     "line 2: expected 'service <service-name> <contract-id> [type_at <offset>]'"),
    ("kct 1\nservice a b\npulse P code 1 period_us 10\nend\n", None),     # jitter is optional
])
def test_lexical_and_numeric_edge_cases(oracle, tmp_path, text, error):
    expected = "OK" if error is None else f"ERR {error}"
    assert _c_verdicts(oracle, [text], tmp_path) == [expected]
    assert _py_verdict(text) == expected
