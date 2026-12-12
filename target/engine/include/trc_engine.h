/*
 * trc_engine.h - Trace contract engine public API (FROZEN, v1).
 *
 * Pure C99. No OS calls. Shared by trace-agent (QNX) and host unit tests.
 * Formats are specified in docs/PROTOCOL.md (KCT v1, evidence events).
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef TRC_ENGINE_H
#define TRC_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define TRC_ENGINE_VERSION "0.1.0"
#define TRC_NAME_MAX        64   /* incl. NUL */
#define TRC_SERVICE_MAX     128  /* incl. NUL */
#define TRC_PAYLOAD_MAX     256  /* bytes copied into events */

/* ------------------------------------------------------------------ contracts */

typedef struct trc_contracts trc_contracts;   /* opaque, immutable once parsed */

/* Parse KCT v1 text. On success returns 0 and *out is set (free with trc_contracts_free).
 * On failure returns -1, *out is NULL, and err holds "line N: reason". */
int  trc_contracts_parse(const char *text, size_t len, trc_contracts **out,
                          char *err, size_t errlen);
void trc_contracts_free(trc_contracts *c);

size_t      trc_contracts_service_count(const trc_contracts *c);
const char *trc_contracts_service_name(const trc_contracts *c, size_t i);  /* e.g. "trace_demo/brake_ctrl" */
const char *trc_contracts_contract_id(const trc_contracts *c, size_t i);   /* e.g. "brake_ctrl" */
/* Index of service by name, or -1. */
int         trc_contracts_find_service(const trc_contracts *c, const char *service);

/* Build the reply a stub server sends for `request` on service `service_idx`, following the
 * contract's rmsg layout and `stub` lines ($req.<field> copies from the request).
 * Returns reply length (>0), 0 if the request type has no reply, -1 if the request is unknown. */
int trc_contracts_build_stub_reply(const trc_contracts *c, size_t service_idx,
                                    const void *request, size_t request_len,
                                    void *reply, size_t reply_cap,
                                    char *msg_id_out /* TRC_NAME_MAX, may be NULL */);

/* ------------------------------------------------------------------ observations */

typedef enum {
    TRC_OBS_SEND  = 1,   /* client MsgSend began: data = request payload */
    TRC_OBS_REPLY = 2,   /* client MsgSend returned: data = reply payload, status = return/errno */
    TRC_OBS_PULSE = 3,   /* pulse delivered/sent: pulse_code, pulse_value */
    TRC_OBS_ERROR = 4    /* transport error (status = errno) */
} trc_obs_kind;

typedef struct {
    char    comp[TRC_NAME_MAX];   /* component name, "" if unknown */
    int32_t pid;
    int32_t tid;
    int32_t prio;                  /* scheduling priority at the time, -1 unknown */
} trc_endpoint;

typedef struct {
    trc_obs_kind kind;
    uint64_t      t_ns;            /* ns since run start */
    char          service[TRC_SERVICE_MAX];
    trc_endpoint src;             /* sender (client) */
    trc_endpoint dst;             /* receiver (server), pid -1 if unknown */
    uint64_t      corr;            /* pairs SEND with its REPLY; unique per run */
    int32_t       status;          /* REPLY/ERROR: MsgSend return or -errno */
    int32_t       pulse_code;
    int32_t       pulse_value;
    const void   *data;            /* payload, not retained by the engine */
    size_t        len;
} trc_observation;

/* ------------------------------------------------------------------ events */

typedef enum {
    TRC_EV_MSG = 1, TRC_EV_REPLY, TRC_EV_PULSE, TRC_EV_VIOLATION
} trc_event_kind;

typedef enum { TRC_SEV_ERROR = 0, TRC_SEV_WARNING = 1 } trc_severity;

#define TRC_MAX_DECODED   32
#define TRC_MAX_EVIDENCE  8

typedef struct {
    char   name[TRC_NAME_MAX];
    int    is_float;
    double f;          /* valid if is_float */
    int64_t i;         /* valid if !is_float (u64 values > INT64_MAX are clamped) */
} trc_decoded_field;

typedef struct {
    trc_event_kind kind;
    uint64_t  seq;                    /* assigned by the engine, strictly increasing from first_seq */
    uint64_t  t_ns;
    char      service[TRC_SERVICE_MAX];
    char      msg_id[TRC_NAME_MAX];  /* message/reply/pulse id, "?" if unknown */
    uint16_t  type;
    size_t    size;
    trc_endpoint src, dst;
    uint64_t  corr;
    int64_t   latency_ns;             /* REPLY only, else -1 */
    int64_t   interval_ns;            /* PULSE only (since previous same pulse), else -1 */
    int32_t   status;
    int32_t   pulse_code, pulse_value;
    unsigned char payload[TRC_PAYLOAD_MAX];
    size_t    payload_len;
    trc_decoded_field decoded[TRC_MAX_DECODED];
    size_t    decoded_count;
    /* VIOLATION only: */
    char      rule[32];               /* closed set, see PROTOCOL.md section 5 */
    trc_severity severity;
    char      field[TRC_NAME_MAX];
    char      expected[96];
    char      observed[96];
    char      message[192];
    uint64_t  evidence[TRC_MAX_EVIDENCE];
    size_t    evidence_count;
} trc_event;

typedef void (*trc_emit_fn)(void *ctx, const trc_event *ev);

/* ------------------------------------------------------------------ checker */

typedef struct trc_checker trc_checker;

/* first_seq: seq to assign to the first engine event (agent shares one seq space with its own
 * non-engine events by calling trc_checker_next_seq / trc_checker_reserve_seq). */
trc_checker *trc_checker_new(const trc_contracts *c, uint64_t first_seq,
                               trc_emit_fn emit, void *ctx);
void          trc_checker_free(trc_checker *k);

/* Reserve a seq number for a non-engine event (run_start, mark, fault, ...). */
uint64_t trc_checker_reserve_seq(trc_checker *k);

/* Feed one observation. Emits a MSG/REPLY/PULSE event, then any violations it causes.
 * Observations for services not in the contracts are emitted with msg_id "?" and no checks. */
void trc_checker_observe(trc_checker *k, const trc_observation *obs);

/* Advance time: emits timing.no_reply for sends whose deadline passed without a reply,
 * and pulse.missing for periodic pulses not seen within period+jitter. Call >= every 1 ms. */
void trc_checker_tick(trc_checker *k, uint64_t now_ns);

/* The process `pid` has exited. A periodic pulse whose most recent sender is that process is
 * no longer expected: pulse.missing stays quiet for it until a pulse from another process
 * arrives (a stopped sender is not a missing pulse; its exit is reported by whoever reaped it).
 * Late-drained pulses from the same pid do not re-arm the check. */
void trc_checker_sender_exited(trc_checker *k, int32_t pid);

typedef struct {
    uint64_t msgs, replies, pulses, violations_error, violations_warning;
} trc_checker_stats;
void trc_checker_get_stats(const trc_checker *k, trc_checker_stats *out);
/* Max reply latency observed for a request msg_id on a service, -1 if none. */
int64_t trc_checker_max_latency(const trc_checker *k, const char *service, const char *msg_id);

/* ------------------------------------------------------------------ JSON */

/* Serialise an engine event as one JSON object (no trailing newline) following PROTOCOL.md
 * section 5, including run_id and "simulated":false. Returns bytes written (excluding NUL),
 * or the required size if cap is too small (buf then holds a truncated, NUL-terminated string). */
size_t trc_event_to_json(const trc_event *ev, const char *run_id, char *buf, size_t cap);

/* JSON string escaping helper for agent-side events. Same return convention. */
size_t trc_json_escape(const char *in, char *buf, size_t cap);

#ifdef __cplusplus
}
#endif
#endif /* TRC_ENGINE_H */
