/*
 * NOT A QNX HEADER. Host syntax-check stub only - see target/compat/README.md.
 * TraceEvent() prototype per the QNX SDP 8.0 C Library Reference; values are placeholders.
 */
#ifndef TRC_COMPAT_SYS_TRACE_H
#define TRC_COMPAT_SYS_TRACE_H

#define _NTO_TRACE_INSERTUSRSTREVENT  0x0000002A
#define _NTO_TRACE_USERFIRST          0
#define _NTO_TRACE_USERLAST           1023

extern int TraceEvent(int cmd, ...);

#endif
