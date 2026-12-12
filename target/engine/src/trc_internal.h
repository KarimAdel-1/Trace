/*
 * trc_internal.h - private data model shared by the engine translation units.
 *
 * Not part of the public API. The parsed contract set is a tree of fixed-capacity
 * arrays (limits from PROTOCOL.md section 2) plus a few heap arrays for fields,
 * stubs and oneof lists that are sized at parse time. Nothing is allocated while
 * observations are being checked.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef TRC_INTERNAL_H
#define TRC_INTERNAL_H

#include <stddef.h>
#include <stdint.h>

#include "trc_engine.h"

/* ---------------------------------------------------------------- KCT v1 limits */

#define KCT_MAX_SERVICES   32
#define KCT_MAX_MSGS       64    /* messages + replies per service */
#define KCT_MAX_FIELDS     32    /* per message or reply */
#define KCT_MAX_PULSES     16
#define KCT_MAX_STATES     32
#define KCT_MAX_TRANS      128
#define KCT_TYPE_AT_MAX     62      /* the shim looks at the first 64 bytes */
#define KCT_MAX_ONEOF      32    /* values in one oneof list */
#define KCT_NAME_LEN       63    /* ids, field names, states, contract ids */
#define KCT_SERVICE_LEN    127

/* ---------------------------------------------------------------- values */

/* Field types. Order matters: the width/name tables in decode.c are indexed by it. */
typedef enum {
    KFT_U8 = 0, KFT_U16, KFT_U32, KFT_U64,
    KFT_I8, KFT_I16, KFT_I32, KFT_I64,
    KFT_F32, KFT_F64,
    KFT_COUNT
} kft;

typedef enum { KV_INT = 0, KV_UINT = 1, KV_FLOAT = 2 } kv_kind;

/* A number exactly as written in the KCT or as decoded from a payload. Integers keep
 * full 64-bit precision in either signedness; floats are doubles (f32 values are
 * exactly representable). Only the member selected by `kind` is meaningful. */
typedef struct {
    kv_kind  kind;
    int64_t  i;
    uint64_t u;
    double   f;
} kval;

#define KV_UNORDERED 2   /* kval_cmp result when either side is NaN */

size_t      kft_width(kft t);
const char *kft_name(kft t);
int         kft_from_name(const char *s);    /* -1 if unknown */
int         kft_is_float(kft t);
int         kft_is_signed(kft t);

/* Little-endian decode/encode of one field at p (caller guarantees kft_width bytes). */
kval kval_decode(kft t, const unsigned char *p);
void kval_encode(kft t, kval v, unsigned char *p);   /* saturating for integers */

/* Compare a (observed) with b (constraint) as field type t: -1, 0, 1 or KV_UNORDERED.
 * For f32 fields b is rounded to single precision first, so `range 0 9.81` accepts a
 * sender that writes 9.81f. */
int  kval_cmp(kval a, kval b, kft t);
int  kval_is_nan(kval v);
double kval_as_double(kval v);

/* Does v fit field type t exactly (integers in range, any finite number for floats)? */
int  kval_fits(kval v, kft t);

/* Shortest decimal text that round-trips (f32 precision for KFT_F32). Never emits
 * "nan"/"inf" spellings other than "NaN", "inf", "-inf". Returns strlen. */
size_t kval_format(kval v, kft t, char *buf, size_t cap);
/* Shortest round-trip text for a double, as a JSON number ("null" never produced here;
 * callers must check finiteness). Returns strlen. */
size_t trc_format_double(double d, char *buf, size_t cap);

void kval_to_decoded(kval v, const char *name, trc_decoded_field *out);

/* Parse a KCT number token: decimal / 0x hex integer or decimal float.
 * Returns 0 on success, -1 on bad syntax, -2 if out of range or not finite. */
int  kval_parse(const char *s, kval *out);

/* Bounded string helpers (struct char arrays may be filled without a NUL). */
size_t trc_strnlen(const char *s, size_t max);
void   trc_strlcpy(char *dst, const char *src, size_t cap);

/* ---------------------------------------------------------------- contract model */

typedef struct {
    char     name[TRC_NAME_MAX];
    kft      type;
    uint32_t offset;
    int      has_eq, has_range, monotonic;
    kval     eq, lo, hi;
    kval    *oneof;       /* heap, noneof entries; NULL if no oneof constraint */
    size_t   noneof;
    size_t   gidx;        /* index into the checker's per-field state */
} kfield;

typedef struct {
    size_t field;                 /* index into the reply's fields */
    int    is_copy;               /* 1: copy request field `src`, 0: constant `value` */
    kval   value;
    char   src[TRC_NAME_MAX];
    unsigned line;
} kstub;

typedef struct {
    char     id[TRC_NAME_MAX];
    int      is_reply;            /* declared with rmsg */
    uint16_t type;
    uint32_t size_min, size_max;
    int      reply;               /* index of the reply in the service, -1 none */
    char     reply_name[TRC_NAME_MAX];
    int      has_within;
    uint64_t within_us;
    int      min_prio;            /* -1 if not constrained */
    unsigned line;
    kfield  *fields;              /* heap */
    size_t   nfields, capfields;
    kstub   *stubs;               /* heap (replies only) */
    size_t   nstubs, capstubs;
    size_t   gidx;                /* index into the checker's per-message state */
} kmsg;

typedef struct {
    char     id[TRC_NAME_MAX];
    int      code;
    int      has_period;
    uint64_t period_us, jitter_us;
    size_t   gidx;
} kpulse;

typedef struct {
    int  from, msg, to;           /* state, message and state indices */
    char msg_name[TRC_NAME_MAX]; /* resolved at `end` */
    unsigned line;
} ktrans;

typedef struct {
    char     name[TRC_SERVICE_MAX];
    char     contract_id[TRC_NAME_MAX];
    uint32_t type_at;             /* offset of the 16-bit message type, usually 0 */
    unsigned line;
    kmsg     msgs[KCT_MAX_MSGS];
    size_t   nmsgs;
    kpulse   pulses[KCT_MAX_PULSES];
    size_t   npulses;
    char     states[KCT_MAX_STATES][TRC_NAME_MAX];
    size_t   nstates;
    int      initial;             /* state index, -1 if no protocol */
    ktrans   trans[KCT_MAX_TRANS];
    size_t   ntrans;
} kservice;

struct trc_contracts {
    kservice *svc[KCT_MAX_SERVICES];
    size_t    nsvc;
    size_t    total_msgs, total_fields, total_pulses;
};

/* Lookups (return index or -1). */
/* Reads the message type; 0 if the message is too short to carry one. */
int kservice_has_type(const kservice *s, size_t len);
uint16_t kservice_read_type(const kservice *s, const void *data, size_t len);
int kservice_find_msg_id(const kservice *s, const char *id);
int kservice_find_type(const kservice *s, uint16_t type, int want_reply);
int kservice_find_pulse_code(const kservice *s, int code);
int kmsg_find_field(const kmsg *m, const char *name);
int kservice_has_protocol(const kservice *s);

#endif /* TRC_INTERNAL_H */
