# target/compat — host syntax-check stubs

> **WARNING: THESE ARE NOT QNX HEADERS.**
> **They are never used for real builds and must never be put on a qcc include path.**

The files under `compat/sys/` declare *only* the QNX Neutrino APIs that the Trace agent, shim and
demo sources use, with the prototypes copied from the QNX SDP 8.0 C Library Reference. They exist so
that `target/syntax_check.ps1` can run

```
zig cc -fsyntax-only -std=gnu11 -target x86_64-linux-musl -Itarget/compat ...
```

on a development host before QNX SDP 8.0 is installed, catching typos, type errors and missing
includes early. POSIX headers (`pthread.h`, `spawn.h`, `sys/mman.h`, ...) come from zig's bundled
musl, which is close enough to QNX for syntax purposes.

What these stubs are **not**:

- Numeric constants (`_NTO_TRACE_INSERTUSRSTREVENT`, `_NTO_TIMEOUT_*`, structure padding, ...) are
  placeholders chosen to be type-correct. They are **not** the values in the real QNX headers, so no
  binary built against them would ever work.
- Structure layouts list only the members Trace touches, in the documented order, not the full
  QNX definitions.

Real builds use `qcc -Vgcc_ntox86_64` / `-Vgcc_ntoaarch64le` with the SDP's own
`$QNX_TARGET/usr/include`; `target/Makefile` never adds `compat/` to the include path.
