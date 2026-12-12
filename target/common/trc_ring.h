/*
 * trc_ring.h - shared-memory layouts and lock-free helpers used by both
 * libtrace-shim.so (producer, inside observed components) and trace-agent (consumer).
 *
 * Header-only on purpose: the shim and the agent must agree byte-for-byte on these
 * layouts, and keeping the code next to the layout makes that obvious.
 *
 *  1. Observation ring  (/trc_ring_<pid>, one per observed process)
 *     Bounded multi-producer / single-consumer queue of fixed-size records
 *     (Vyukov sequence-per-slot design). Producers are the threads of the observed
 *     process; they never block: if the ring is full the record is dropped and the
 *     overflow counter is bumped. The only consumer is the agent's drain thread.
 *     All shared words are accessed with GCC __atomic builtins, which qcc (gcc) and
 *     clang/zig both provide and which are lock-free for 32/64-bit words on x86_64
 *     and aarch64.
 *
 *  2. Fault table       (/trc_faults, created by the agent)
 *     The agent arms faults for a run; shims (and the agent's replay sender) consult
 *     it on every send and atomically claim a fault application.
 *     It also carries the set of observed pids, which lets server-side shims avoid
 *     recording traffic that the client-side shim already records.
 *
 *  3. Registration message sent by a shim to the agent's "trace/agent" channel.
 *
 * All multi-byte fields are native-endian; producer and consumer always run on the
 * same machine.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef TRC_RING_H
#define TRC_RING_H

#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

#include "trc_engine.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ------------------------------------------------------------------ names */

#define TRC_AGENT_SERVICE    "trace/agent"        /* name_attach()ed by trace-agent        */
#define TRC_RING_NAME_PREFIX "/trc_ring_"
#define TRC_RING_NAME_FMT    TRC_RING_NAME_PREFIX "%d"     /* shm_open() name, %d = observed pid   */
#define TRC_RING_NAME_MAX    48
#define TRC_FAULTS_NAME      "/trc_faults"      /* shm_open() name of the fault table   */

/* ------------------------------------------------------------------ ring layout */

#define TRC_RING_MAGIC        0x5452494Eu        /* "TRIN" */
#define TRC_RING_VERSION      1u
#define TRC_RING_SLOTS        512u               /* power of two */
#define TRC_RING_PAYLOAD_MAX  512u               /* bytes of each message captured */
#define TRC_CACHELINE         64

/* Record kinds. 1..4 are deliberately identical to trc_obs_kind. */
enum {
    TRC_REC_SEND      = TRC_OBS_SEND,
    TRC_REC_REPLY     = TRC_OBS_REPLY,
    TRC_REC_PULSE     = TRC_OBS_PULSE,
    TRC_REC_ERROR     = TRC_OBS_ERROR,
    TRC_REC_FAULT     = 16,  /* a fault was applied: aux = fault index, value = applied value */
    TRC_REC_REPLYLEN  = 17   /* server side: about to MsgReply `status` bytes to src pid/tid  */
};

/* Record flags. */
#define TRC_REC_F_SERVER     0x1u  /* recorded by the receiving side (client not observed) */
#define TRC_REC_F_TRUNCATED  0x2u  /* message longer than TRC_RING_PAYLOAD_MAX           */

typedef struct {
    char    comp[TRC_NAME_MAX];
    int32_t pid;
    int32_t tid;
    int32_t prio;
} trc_ring_endpoint;

typedef struct {
    uint32_t kind;                     /* TRC_REC_*                                       */
    uint32_t flags;                    /* TRC_REC_F_*                                     */
    uint64_t t_mono_ns;                /* absolute CLOCK_MONOTONIC                         */
    uint64_t corr;                     /* process-local correlation id (agent widens it)  */
    int32_t  status;                   /* REPLY/ERROR: return or -errno; REPLYLEN: bytes   */
    int32_t  pulse_code;
    int32_t  pulse_value;
    int32_t  aux;                      /* FAULT: fault-table index                         */
    uint32_t size;                     /* full message size in bytes                       */
    uint32_t captured;                 /* bytes stored in payload[] (<= PAYLOAD_MAX)       */
    char     service[TRC_SERVICE_MAX];
    trc_ring_endpoint src;            /* client / pulse sender                            */
    trc_ring_endpoint dst;            /* server                                           */
    unsigned char payload[TRC_RING_PAYLOAD_MAX];
} trc_ring_record;

typedef struct {
    uint64_t         seq;              /* Vyukov slot sequence                              */
    trc_ring_record rec;
} trc_ring_slot;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t slot_count;
    uint32_t slot_size;                /* sizeof(trc_ring_slot): guards layout mismatch   */
    int32_t  pid;
    uint32_t reserved;
    char     comp[TRC_NAME_MAX];
    _Alignas(TRC_CACHELINE) uint64_t head;      /* next position producers reserve        */
    _Alignas(TRC_CACHELINE) uint64_t tail;      /* next position the consumer reads       */
    _Alignas(TRC_CACHELINE) uint64_t overflow;  /* records dropped because ring was full  */
    _Alignas(TRC_CACHELINE) trc_ring_slot slots[TRC_RING_SLOTS];
} trc_ring;

#define TRC_RING_BYTES  (sizeof(trc_ring))

/* Initialise a freshly mapped (or heap-allocated) ring. Not concurrent-safe: call
 * before anyone else can see the memory. */
static inline void trc_ring_init(trc_ring *r, int32_t pid, const char *comp)
{
    uint32_t i;
    memset(r, 0, offsetof(trc_ring, slots));
    r->magic = TRC_RING_MAGIC;
    r->version = TRC_RING_VERSION;
    r->slot_count = TRC_RING_SLOTS;
    r->slot_size = (uint32_t)sizeof(trc_ring_slot);
    r->pid = pid;
    if (comp != NULL) {
        size_t n = strnlen(comp, sizeof r->comp - 1);
        memcpy(r->comp, comp, n);
        r->comp[n] = '\0';
    }
    for (i = 0; i < TRC_RING_SLOTS; i++)
        __atomic_store_n(&r->slots[i].seq, (uint64_t)i, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
}

/* 1 if the mapped memory looks like a ring this build understands. */
static inline int trc_ring_valid(const trc_ring *r)
{
    return r->magic == TRC_RING_MAGIC && r->version == TRC_RING_VERSION &&
           r->slot_count == TRC_RING_SLOTS && r->slot_size == sizeof(trc_ring_slot);
}

/* Producer: reserve a slot. Returns the record to fill (then call trc_ring_commit with
 * the same *pos), or NULL if the ring is full (overflow is counted). Never blocks. */
static inline trc_ring_record *trc_ring_reserve(trc_ring *r, uint64_t *pos)
{
    uint64_t p = __atomic_load_n(&r->head, __ATOMIC_RELAXED);
    for (;;) {
        trc_ring_slot *s = &r->slots[p & (TRC_RING_SLOTS - 1u)];
        uint64_t seq = __atomic_load_n(&s->seq, __ATOMIC_ACQUIRE);
        int64_t dif = (int64_t)(seq - p);
        if (dif == 0) {
            if (__atomic_compare_exchange_n(&r->head, &p, p + 1, 1,
                                            __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
                *pos = p;
                return &s->rec;
            }
            /* p was reloaded by the failed CAS; retry */
        } else if (dif < 0) {
            __atomic_fetch_add(&r->overflow, 1, __ATOMIC_RELAXED);
            return NULL;
        } else {
            p = __atomic_load_n(&r->head, __ATOMIC_RELAXED);
        }
    }
}

/* Producer: publish a record obtained from trc_ring_reserve. */
static inline void trc_ring_commit(trc_ring *r, uint64_t pos)
{
    __atomic_store_n(&r->slots[pos & (TRC_RING_SLOTS - 1u)].seq, pos + 1, __ATOMIC_RELEASE);
}

/* Consumer: copy the next record out. Returns 1 on success, 0 if the ring is empty (or
 * the next producer has reserved but not yet committed its slot). Single consumer only. */
static inline int trc_ring_pop(trc_ring *r, trc_ring_record *out)
{
    uint64_t p = __atomic_load_n(&r->tail, __ATOMIC_RELAXED);
    trc_ring_slot *s = &r->slots[p & (TRC_RING_SLOTS - 1u)];
    uint64_t seq = __atomic_load_n(&s->seq, __ATOMIC_ACQUIRE);
    if (seq != p + 1)
        return 0;
    memcpy(out, &s->rec, sizeof *out);
    __atomic_store_n(&s->seq, p + TRC_RING_SLOTS, __ATOMIC_RELEASE);
    __atomic_store_n(&r->tail, p + 1, __ATOMIC_RELEASE);
    return 1;
}

static inline uint64_t trc_ring_overflow(const trc_ring *r)
{
    return __atomic_load_n(&r->overflow, __ATOMIC_RELAXED);
}

/* ------------------------------------------------------------------ fault table */

#define TRC_FAULTS_MAGIC      0x54464C54u        /* "TFLT" */
#define TRC_FAULTS_VERSION    2u
#define TRC_TYPE_HEAD         64                 /* bytes of a message searched for its type */
#define TRC_FAULTS_MAX        32
#define TRC_OBSERVED_MAX      64

enum { TRC_FAULT_DELAY = 1, TRC_FAULT_DROP, TRC_FAULT_CORRUPT, TRC_FAULT_DUPLICATE };
enum { TRC_MATCH_ANY = 0, TRC_MATCH_MSG = 1, TRC_MATCH_PULSE = 2 };
enum { TRC_FSTATE_FREE = 0, TRC_FSTATE_ARMED = 1 };

/* Field types for `corrupt`, same names as KCT. */
enum {
    TRC_FT_NONE = 0, TRC_FT_U8, TRC_FT_U16, TRC_FT_U32, TRC_FT_U64,
    TRC_FT_I8, TRC_FT_I16, TRC_FT_I32, TRC_FT_I64, TRC_FT_F32, TRC_FT_F64
};

static inline int trc_ft_from_name(const char *s)
{
    static const char *const names[] = { "", "u8", "u16", "u32", "u64", "i8", "i16",
                                         "i32", "i64", "f32", "f64" };
    int i;
    for (i = 1; i <= TRC_FT_F64; i++)
        if (strcmp(s, names[i]) == 0)
            return i;
    return TRC_FT_NONE;
}

static inline size_t trc_ft_width(int ft)
{
    switch (ft) {
    case TRC_FT_U8:  case TRC_FT_I8:  return 1;
    case TRC_FT_U16: case TRC_FT_I16: return 2;
    case TRC_FT_U32: case TRC_FT_I32: case TRC_FT_F32: return 4;
    case TRC_FT_U64: case TRC_FT_I64: case TRC_FT_F64: return 8;
    default: return 0;
    }
}

typedef struct {
    uint32_t state;                    /* TRC_FSTATE_*, written last by the agent         */
    uint32_t kind;                     /* TRC_FAULT_*                                      */
    uint32_t match;                    /* TRC_MATCH_*                                      */
    uint32_t type_or_code;             /* message type (MSG) or pulse code (PULSE)         */
    uint64_t at_mono_ns;               /* becomes active at this CLOCK_MONOTONIC time      */
    int64_t  remaining;                /* applications left; < 0 = unlimited               */
    int64_t  value_i;                  /* delay_us, or integer corrupt value               */
    double   value_f;                  /* float corrupt value                              */
    uint32_t field_offset;             /* corrupt                                           */
    uint32_t field_type;               /* corrupt: TRC_FT_*                                */
    uint32_t type_at;                  /* MSG: offset of the type in messages of `service` */
    uint32_t reserved;
    uint64_t applied;                  /* statistics                                        */
    char     service[TRC_SERVICE_MAX];
} trc_fault_entry;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t generation;               /* bumped by the agent for every run                */
    uint32_t run_active;               /* faults are only honoured while this is 1         */
    uint32_t fault_count;
    uint32_t observed_count;
    int32_t  observed_pids[TRC_OBSERVED_MAX];
    trc_fault_entry faults[TRC_FAULTS_MAX];
} trc_fault_table;

#define TRC_FAULTS_BYTES (sizeof(trc_fault_table))

static inline int trc_faults_valid(const trc_fault_table *t)
{
    return t->magic == TRC_FAULTS_MAGIC && t->version == TRC_FAULTS_VERSION;
}

/* 1 if pid is a process whose client-side traffic is already recorded. */
static inline int trc_faults_pid_observed(const trc_fault_table *t, int32_t pid)
{
    uint32_t i, n;
    if (t == NULL)
        return 0;
    n = __atomic_load_n(&t->observed_count, __ATOMIC_ACQUIRE);
    if (n > TRC_OBSERVED_MAX)
        n = TRC_OBSERVED_MAX;
    for (i = 0; i < n; i++)
        if (__atomic_load_n(&t->observed_pids[i], __ATOMIC_RELAXED) == pid)
            return 1;
    return 0;
}

/* The outcome of evaluating the fault table for one outgoing message or pulse. */
typedef struct {
    uint64_t delay_ns;
    int      drop;
    int      duplicate;
    int      napplied;
    int      applied[TRC_FAULTS_MAX];    /* fault indices claimed for this message        */
    int      ncorrupt;
    int      corrupt[TRC_FAULTS_MAX];    /* subset of applied[] that are corrupt faults   */
} trc_fault_plan;

/* Atomically take one application of fault f. Returns 1 if claimed. */
static inline int trc_fault_claim(trc_fault_entry *f)
{
    int64_t r = __atomic_load_n(&f->remaining, __ATOMIC_ACQUIRE);
    for (;;) {
        if (r < 0) {
            __atomic_fetch_add(&f->applied, 1, __ATOMIC_RELAXED);
            return 1;
        }
        if (r == 0)
            return 0;
        if (__atomic_compare_exchange_n(&f->remaining, &r, r - 1, 1,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            __atomic_fetch_add(&f->applied, 1, __ATOMIC_RELAXED);
            return 1;
        }
    }
}

/* Offset of the 16-bit message type in messages sent to `service`, from the faults armed for it.
 * 0 when no fault names a message of that service: the type does not matter then. */
static inline uint32_t trc_faults_type_at(const trc_fault_table *t, const char *service)
{
    uint32_t i, n;
    if (t == NULL || __atomic_load_n(&t->run_active, __ATOMIC_ACQUIRE) == 0)
        return 0;
    n = __atomic_load_n(&t->fault_count, __ATOMIC_ACQUIRE);
    if (n > TRC_FAULTS_MAX)
        n = TRC_FAULTS_MAX;
    for (i = 0; i < n; i++) {
        const trc_fault_entry *f = &t->faults[i];
        if (f->match == TRC_MATCH_MSG && strncmp(f->service, service, TRC_SERVICE_MAX) == 0)
            return f->type_at;
    }
    return 0;
}

/* Evaluate every armed fault against an outgoing message (is_pulse = 0, key = message
 * type) or pulse (is_pulse = 1, key = pulse code) for `service` at time now_ns.
 * Matching faults are claimed. Returns the number of faults applied. */
static inline int trc_faults_plan(trc_fault_table *t, const char *service, int is_pulse,
                                   uint32_t key, uint64_t now_ns, trc_fault_plan *plan)
{
    uint32_t i, n;
    memset(plan, 0, sizeof *plan);
    if (t == NULL || __atomic_load_n(&t->run_active, __ATOMIC_ACQUIRE) == 0)
        return 0;
    n = __atomic_load_n(&t->fault_count, __ATOMIC_ACQUIRE);
    if (n > TRC_FAULTS_MAX)
        n = TRC_FAULTS_MAX;
    for (i = 0; i < n; i++) {
        trc_fault_entry *f = &t->faults[i];
        if (__atomic_load_n(&f->state, __ATOMIC_ACQUIRE) != TRC_FSTATE_ARMED)
            continue;
        if (now_ns < f->at_mono_ns)
            continue;
        if (f->match == TRC_MATCH_MSG && (is_pulse || f->type_or_code != key))
            continue;
        if (f->match == TRC_MATCH_PULSE && (!is_pulse || f->type_or_code != key))
            continue;
        if (strncmp(f->service, service, TRC_SERVICE_MAX) != 0)
            continue;
        if (!trc_fault_claim(f))
            continue;
        plan->applied[plan->napplied++] = (int)i;
        switch (f->kind) {
        case TRC_FAULT_DELAY:
            if (f->value_i > 0)
                plan->delay_ns += (uint64_t)f->value_i * 1000u;
            break;
        case TRC_FAULT_DROP:      plan->drop = 1; break;
        case TRC_FAULT_DUPLICATE: plan->duplicate = 1; break;
        case TRC_FAULT_CORRUPT:   plan->corrupt[plan->ncorrupt++] = (int)i; break;
        default: break;
        }
    }
    return plan->napplied;
}

/* Overwrite the field described by corrupt fault f inside buf (little-endian, as all
 * Trace message layouts are). Returns 1 if written, 0 if the field lies outside len. */
static inline int trc_fault_corrupt(const trc_fault_entry *f, void *buf, size_t len)
{
    unsigned char tmp[8];
    size_t w = trc_ft_width((int)f->field_type), k;
    uint64_t u = (uint64_t)f->value_i;

    if (w == 0 || (size_t)f->field_offset + w > len)
        return 0;
    if (f->field_type == TRC_FT_F32) {
        float v = (float)f->value_f;
        uint32_t b;
        memcpy(&b, &v, 4);
        u = b;
    } else if (f->field_type == TRC_FT_F64) {
        double v = f->value_f;
        memcpy(&u, &v, 8);
    }
    for (k = 0; k < w; k++)
        tmp[k] = (unsigned char)(u >> (8u * k));
    memcpy((unsigned char *)buf + f->field_offset, tmp, w);
    return 1;
}

/* ------------------------------------------------------------------ registration */

#define TRC_MSG_REGISTER   0x4B01u    /* above _IO_MAX, clear of the demo's 0x1xxx/0x2xxx */
#define TRC_REG_VERSION    1u

typedef struct {
    uint16_t type;                     /* TRC_MSG_REGISTER                                */
    uint16_t version;                  /* TRC_REG_VERSION                                 */
    int32_t  pid;
    uint32_t ring_bytes;               /* TRC_RING_BYTES as compiled into the shim        */
    uint32_t reserved;
    char     comp[TRC_NAME_MAX];
    char     ring_name[TRC_RING_NAME_MAX];
} trc_reg_msg;

typedef struct {
    int32_t  status;                   /* 0 accepted, else an errno value                  */
    uint32_t generation;               /* fault-table generation of the current run        */
} trc_reg_reply;

/* ------------------------------------------------------------------ misc helpers */

static inline uint64_t trc_mono_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

/* Sleep until absolute CLOCK_MONOTONIC time `when_ns`, resuming after signals. */
static inline void trc_sleep_until(uint64_t when_ns)
{
    struct timespec ts;
    ts.tv_sec = (time_t)(when_ns / 1000000000u);
    ts.tv_nsec = (long)(when_ns % 1000000000u);
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR)
        ;
}

static inline uint16_t trc_read_u16le(const void *p)
{
    const unsigned char *b = (const unsigned char *)p;
    return (uint16_t)(b[0] | (b[1] << 8));
}

#ifdef __cplusplus
}
#endif
#endif /* TRC_RING_H */
