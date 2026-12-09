/*
 * checker.c - the contract checker: turns raw observations into evidence events and
 * violations (PROTOCOL.md section 5).
 *
 * Design notes
 *  - Every observation produces exactly one base event (MSG for a SEND, REPLY for a
 *    REPLY or ERROR - a failed MsgSend still ends the round trip - and PULSE) followed by
 *    zero or more VIOLATION events, each of which cites in `evidence` the seq numbers of
 *    the events that prove it.
 *  - Outstanding sends live in a fixed open-addressing hash table keyed by `corr`
 *    (KEEL_PENDING_SLOTS slots, at most KEEL_PENDING_MAX live entries so the load factor
 *    stays <= 1/2, backward-shift deletion). When it is full the oldest send is evicted.
 *    Nothing is allocated after keel_checker_new(), so observe/tick are safe to call from
 *    a high-priority drain thread.
 *  - A reply later than within_us is timing.reply_within (with its measured latency).
 *    timing.no_reply is raised by keel_checker_tick() only once the request has gone
 *    unanswered for within_us + max(within_us, 100 ms): that grace keeps a merely *late*
 *    reply from being double-reported. A reply that still turns up after no_reply was
 *    raised is recorded (with its latency) but not reported again.
 *  - The protocol state machine is per service (the server's view). Only messages that
 *    appear in at least one transition are order-checked; an illegal message leaves the
 *    state unchanged.
 *  - These semantics are mirrored exactly by the host simulator (host/keel/sim/checker.py)
 *    so a simulated run and a target run of the same scenario get the same verdict.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "keel_internal.h"

#define KEEL_PENDING_SLOTS 2048u            /* power of two */
#define KEEL_PENDING_MAX   1024u            /* live entries; load factor <= 1/2 */
#define PEND_MASK          (KEEL_PENDING_SLOTS - 1u)
#define NO_REPLY_MIN_GRACE_NS 100000000u    /* 100 ms, see design notes */

typedef struct {
    int           used;
    uint64_t      corr;
    int           svc, msg;                 /* indices, -1 if unknown */
    uint64_t      t_send;
    uint64_t      seq;                      /* seq of the MSG event */
    uint64_t      expire_ns;                /* absolute time timing.no_reply fires, 0 never */
    uint64_t      no_reply_seq;             /* seq of the timing.no_reply raised, 0 none */
    keel_endpoint client, server;
} kpend;

typedef struct {
    int      has;
    kval     last;
    uint64_t seq;
} kmono;

typedef struct {
    int      seen;
    uint64_t last_t, last_seq, missing_seq;
    int32_t  last_pid;                      /* sender of the most recent pulse */
    int      sender_gone;                   /* that sender has exited: no pulse.missing */
} kpulse_state;

#define KEEL_GONE_MAX 32                    /* exited senders remembered (oldest overwritten) */

typedef struct {
    int      state;
    uint64_t last_seq;                      /* MSG event that caused the last transition */
} kproto;

struct keel_checker {
    const keel_contracts *c;
    keel_emit_fn  emit;
    void         *ctx;
    uint64_t      next_seq;

    kpend         pend[KEEL_PENDING_SLOTS];
    size_t        npend;
    uint64_t      evicted;                  /* oldest sends dropped because the table was full */
    size_t        expired[KEEL_PENDING_MAX];

    kmono        *mono;                     /* per global field index */
    int64_t      *max_lat;                  /* per global message index, -1 none */
    kpulse_state *pst;                      /* per global pulse index */
    int32_t       gone[KEEL_GONE_MAX];      /* pids reported by keel_checker_sender_exited */
    size_t        ngone;
    kproto        proto[KCT_MAX_SERVICES];

    keel_checker_stats stats;
    keel_event    ev;                       /* base event being emitted */
    keel_event    vev;                      /* violation being emitted */
};

/* ---------------------------------------------------------------- exited senders */

static int pid_gone(const keel_checker *k, int32_t pid)
{
    size_t i, n = k->ngone < KEEL_GONE_MAX ? k->ngone : KEEL_GONE_MAX;
    for (i = 0; i < n; i++)
        if (k->gone[i] == pid)
            return 1;
    return 0;
}

/* ---------------------------------------------------------------- pending table */

static size_t pend_hash(uint64_t x)
{
    /* splitmix64 finaliser: corr values are often sequential, spread them out. */
    x ^= x >> 30; x *= 0xbf58476d1ce4e5b9ULL;
    x ^= x >> 27; x *= 0x94d049bb133111ebULL;
    x ^= x >> 31;
    return (size_t)(x & PEND_MASK);
}

static int pend_find(const keel_checker *k, uint64_t corr)
{
    size_t i = pend_hash(corr), n;
    for (n = 0; n < KEEL_PENDING_SLOTS; n++, i = (i + 1) & PEND_MASK) {
        if (!k->pend[i].used)
            return -1;
        if (k->pend[i].corr == corr)
            return (int)i;
    }
    return -1;
}

static void pend_remove(keel_checker *k, size_t i);

/* Drop the oldest outstanding send (lowest MSG seq). Only runs when KEEL_PENDING_MAX sends
 * are outstanding, which in practice means replies are being lost. */
static void pend_evict_oldest(keel_checker *k)
{
    size_t i, best = KEEL_PENDING_SLOTS;
    for (i = 0; i < KEEL_PENDING_SLOTS; i++)
        if (k->pend[i].used && (best == KEEL_PENDING_SLOTS || k->pend[i].seq < k->pend[best].seq))
            best = i;
    if (best != KEEL_PENDING_SLOTS) {
        pend_remove(k, best);
        k->evicted++;
    }
}

static kpend *pend_insert(keel_checker *k, uint64_t corr)
{
    size_t i, n;
    int existing = pend_find(k, corr);

    if (existing >= 0)
        return &k->pend[existing];   /* corr reused: the newer send wins */
    if (k->npend >= KEEL_PENDING_MAX)
        pend_evict_oldest(k);
    i = pend_hash(corr);
    for (n = 0; n < KEEL_PENDING_SLOTS; n++, i = (i + 1) & PEND_MASK) {
        if (!k->pend[i].used) {
            k->pend[i].used = 1;
            k->pend[i].corr = corr;
            k->npend++;
            return &k->pend[i];
        }
    }
    return NULL;                     /* unreachable: load factor is bounded */
}

static void pend_remove(keel_checker *k, size_t i)
{
    size_t j = i;
    k->pend[i].used = 0;
    k->npend--;
    for (;;) {
        size_t h;
        j = (j + 1) & PEND_MASK;
        if (!k->pend[j].used)
            return;
        h = pend_hash(k->pend[j].corr);
        /* Leave entry j alone if its home slot h lies cyclically in (i, j]. */
        if (i <= j ? (i < h && h <= j) : (i < h || h <= j))
            continue;
        k->pend[i] = k->pend[j];
        k->pend[j].used = 0;
        i = j;
    }
}

/* ---------------------------------------------------------------- formatting helpers */

static void fmt_dur(uint64_t ns, char *buf, size_t cap)
{
    if (ns >= 10000u)
        snprintf(buf, cap, "%.2f ms", (double)ns / 1e6);
    else
        snprintf(buf, cap, "%.2f us", (double)ns / 1e3);
}

static void fmt_size(const kmsg *m, char *buf, size_t cap)
{
    if (m->size_min == m->size_max)
        snprintf(buf, cap, "%lu bytes", (unsigned long)m->size_min);
    else
        snprintf(buf, cap, "%lu..%lu bytes", (unsigned long)m->size_min,
                 (unsigned long)m->size_max);
}

static void fmt_size_req(const kmsg *m, char *buf, size_t cap)
{
    if (m->size_min == m->size_max)
        snprintf(buf, cap, "exactly %lu", (unsigned long)m->size_min);
    else
        snprintf(buf, cap, "between %lu and %lu", (unsigned long)m->size_min,
                 (unsigned long)m->size_max);
}

static void fmt_who(const keel_endpoint *e, char *buf, size_t cap)
{
    if (e->comp[0] != '\0')
        snprintf(buf, cap, "%s", e->comp);
    else if (e->pid > 0)
        snprintf(buf, cap, "pid %ld", (long)e->pid);
    else
        snprintf(buf, cap, "the sender");
}

/* "{0, 1, 2}" - truncated with ", ..." if it would not fit. */
static void fmt_oneof(const kfield *f, char *buf, size_t cap)
{
    size_t i, len;
    char v[40];

    keel_strlcpy(buf, "{", cap);
    for (i = 0; i < f->noneof; i++) {
        kval_format(f->oneof[i], f->type, v, sizeof v);
        len = strlen(buf);
        if (len + strlen(v) + 8 >= cap) {
            if (len + 6 < cap)
                strcat(buf, ", ...");
            break;
        }
        if (i > 0)
            strcat(buf, ", ");
        strcat(buf, v);
    }
    len = strlen(buf);
    if (len + 2 <= cap)
        strcat(buf, "}");
}

/* "ETIMEDOUT (errno 260)". The engine runs on QNX, so these are QNX 8.0 <errno.h> values
 * (the engine may not include <errno.h> itself: it is also built on other hosts). */
static void fmt_errno(int32_t status, char *buf, size_t cap)
{
    static const struct { int code; const char *name; } names[] = {
        { 1, "EPERM" }, { 2, "ENOENT" }, { 3, "ESRCH" }, { 4, "EINTR" }, { 5, "EIO" },
        { 9, "EBADF" }, { 11, "EAGAIN" }, { 12, "ENOMEM" }, { 13, "EACCES" },
        { 14, "EFAULT" }, { 16, "EBUSY" }, { 22, "EINVAL" }, { 89, "ENOSYS" },
        { 260, "ETIMEDOUT" }, { 312, "ESRVRFAULT" }
    };
    /* int64_t: -INT32_MIN does not fit in a 32-bit long (Windows hosts, ILP32 targets). */
    int64_t code = status < 0 ? -(int64_t)status : (int64_t)status;
    size_t i;
    for (i = 0; i < sizeof names / sizeof names[0]; i++)
        if (names[i].code == code) {
            snprintf(buf, cap, "%s (errno %" PRId64 ")", names[i].name, code);
            return;
        }
    snprintf(buf, cap, "errno %" PRId64, code);
}

/* Time arithmetic on untrusted timestamps: saturate instead of wrapping, so a corrupt or
 * far-future t_ns can never make a deadline fire before its request, or a latency or
 * interval negative. */
static uint64_t sat_add(uint64_t a, uint64_t b)
{
    return a > UINT64_MAX - b ? UINT64_MAX : a + b;
}

/* Non-negative duration from `from` to `to` (0 if time went backwards), as int64. */
static int64_t elapsed_ns(uint64_t from, uint64_t to)
{
    uint64_t d = to >= from ? to - from : 0;
    return d > (uint64_t)INT64_MAX ? INT64_MAX : (int64_t)d;
}

static uint16_t read_type(const void *data, size_t len)
{
    const unsigned char *p = (const unsigned char *)data;
    return len >= 2 ? (uint16_t)(p[0] | (p[1] << 8)) : 0;
}

/* ---------------------------------------------------------------- event plumbing */

static void copy_endpoint(keel_endpoint *dst, const keel_endpoint *src)
{
    keel_strlcpy(dst->comp, src->comp, sizeof dst->comp);
    dst->pid = src->pid;
    dst->tid = src->tid;
    dst->prio = src->prio;
}

static void emit(keel_checker *k, keel_event *e)
{
    e->seq = k->next_seq++;
    if (k->emit != NULL)
        k->emit(k->ctx, e);
}

static keel_event *base_begin(keel_checker *k, keel_event_kind kind, const keel_observation *o)
{
    keel_event *e = &k->ev;
    memset(e, 0, sizeof *e);
    e->kind = kind;
    e->t_ns = o->t_ns;
    keel_strlcpy(e->service, o->service, sizeof e->service);
    strcpy(e->msg_id, "?");
    copy_endpoint(&e->src, &o->src);
    copy_endpoint(&e->dst, &o->dst);
    e->corr = o->corr;
    e->latency_ns = -1;
    e->interval_ns = -1;
    e->status = o->status;
    if (o->data != NULL && o->len > 0) {
        e->payload_len = o->len < KEEL_PAYLOAD_MAX ? o->len : KEEL_PAYLOAD_MAX;
        memcpy(e->payload, o->data, e->payload_len);
    }
    e->size = o->data != NULL ? o->len : 0;
    return e;
}

/* Start a violation. If ctx is given, time, endpoints, corr, type and size are taken
 * from it; the caller fills in the rest and calls viol_emit(). */
static keel_event *viol_begin(keel_checker *k, const char *rule, const keel_event *ctx,
                              const char *service, const char *msg_id)
{
    keel_event *v = &k->vev;
    memset(v, 0, sizeof *v);
    v->kind = KEEL_EV_VIOLATION;
    keel_strlcpy(v->rule, rule, sizeof v->rule);
    v->severity = KEEL_SEV_ERROR;
    v->latency_ns = -1;
    v->interval_ns = -1;
    if (ctx != NULL) {
        v->t_ns = ctx->t_ns;
        v->src = ctx->src;
        v->dst = ctx->dst;
        v->corr = ctx->corr;
        v->type = ctx->type;
        v->size = ctx->size;
        v->status = ctx->status;
        v->pulse_code = ctx->pulse_code;
        v->pulse_value = ctx->pulse_value;
    }
    keel_strlcpy(v->service, service, sizeof v->service);
    keel_strlcpy(v->msg_id, msg_id, sizeof v->msg_id);
    return v;
}

static void viol_evidence(keel_event *v, uint64_t seq)
{
    if (seq != 0 && v->evidence_count < KEEL_MAX_EVIDENCE)
        v->evidence[v->evidence_count++] = seq;
}

static void viol_emit(keel_checker *k, keel_event *v)
{
    if (v->severity == KEEL_SEV_ERROR)
        k->stats.violations_error++;
    else
        k->stats.violations_warning++;
    emit(k, v);
}

static const kservice *service_at(const keel_checker *k, int si)
{
    return (k->c != NULL && si >= 0 && (size_t)si < k->c->nsvc) ? k->c->svc[si] : NULL;
}

/* ---------------------------------------------------------------- field checks */

/* Decode the fields of m present in data into vals/present and the event's decoded[]. */
static void decode_fields(const kmsg *m, const unsigned char *data, size_t len,
                          kval *vals, int *present, keel_event *e)
{
    size_t i;
    e->decoded_count = 0;
    for (i = 0; i < m->nfields; i++) {
        const kfield *f = &m->fields[i];
        present[i] = (data != NULL && (uint64_t)f->offset + kft_width(f->type) <= len);
        if (!present[i])
            continue;
        vals[i] = kval_decode(f->type, data + f->offset);
        if (e->decoded_count < KEEL_MAX_DECODED)
            kval_to_decoded(vals[i], f->name, &e->decoded[e->decoded_count++]);
    }
}

/* Check eq / range / oneof / monotonic. For requests the rules are field.*, for replies
 * every field constraint maps to reply.field. req_seq (0 = none) is the request a reply
 * answers; it is cited before the event itself. */
static void check_fields(keel_checker *k, const kservice *s, const kmsg *m,
                         const kval *vals, const int *present, const keel_event *base,
                         uint64_t req_seq)
{
    size_t i, j;
    char obs[48], a[48], b[48], set[96];
    const int is_reply = m->is_reply;

    for (i = 0; i < m->nfields; i++) {
        const kfield *f = &m->fields[i];
        const kval v = vals[i];
        const int nan = kval_is_nan(v);
        keel_event *x;

        if (!present[i])
            continue;
        kval_format(v, f->type, obs, sizeof obs);

        if (f->has_eq && kval_cmp(v, f->eq, f->type) != 0) {
            x = viol_begin(k, is_reply ? "reply.field" : "field.eq", base, s->name, m->id);
            kval_format(f->eq, f->type, a, sizeof a);
            keel_strlcpy(x->field, f->name, sizeof x->field);
            snprintf(x->expected, sizeof x->expected, "== %s", a);
            snprintf(x->observed, sizeof x->observed, "%s", obs);
            snprintf(x->message, sizeof x->message, "%s.%s is %s; contract requires %s",
                     m->id, f->name, obs, a);
            viol_evidence(x, req_seq);
            viol_evidence(x, base->seq);
            viol_emit(k, x);
        }

        if (f->has_range) {
            int lo = kval_cmp(v, f->lo, f->type), hi = kval_cmp(v, f->hi, f->type);
            if (lo == KV_UNORDERED || hi == KV_UNORDERED || lo < 0 || hi > 0) {
                x = viol_begin(k, is_reply ? "reply.field" : "field.range", base, s->name, m->id);
                kval_format(f->lo, f->type, a, sizeof a);
                kval_format(f->hi, f->type, b, sizeof b);
                keel_strlcpy(x->field, f->name, sizeof x->field);
                snprintf(x->expected, sizeof x->expected, "[%s, %s]", a, b);
                snprintf(x->observed, sizeof x->observed, "%s", obs);
                if (nan)
                    snprintf(x->message, sizeof x->message, "%s.%s is NaN; contract requires a "
                             "value in [%s, %s]", m->id, f->name, a, b);
                else
                    snprintf(x->message, sizeof x->message, "%s.%s is %s, outside the allowed "
                             "range [%s, %s]", m->id, f->name, obs, a, b);
                viol_evidence(x, req_seq);
                viol_evidence(x, base->seq);
                viol_emit(k, x);
            }
        }

        if (f->oneof != NULL) {
            int found = 0;
            for (j = 0; j < f->noneof && !found; j++)
                found = (kval_cmp(v, f->oneof[j], f->type) == 0);
            if (!found) {
                x = viol_begin(k, is_reply ? "reply.field" : "field.oneof", base, s->name, m->id);
                fmt_oneof(f, set, sizeof set);
                keel_strlcpy(x->field, f->name, sizeof x->field);
                snprintf(x->expected, sizeof x->expected, "one of %s", set);
                snprintf(x->observed, sizeof x->observed, "%s", obs);
                snprintf(x->message, sizeof x->message, "%s.%s is %s; contract allows only %s",
                         m->id, f->name, obs, set);
                viol_evidence(x, req_seq);
                viol_evidence(x, base->seq);
                viol_emit(k, x);
            }
        }

        if (f->monotonic && k->mono != NULL) {
            kmono *ms = &k->mono[f->gidx];
            if (ms->has) {
                int c = kval_cmp(v, ms->last, f->type);
                if (c != 1) {
                    x = viol_begin(k, is_reply ? "reply.field" : "field.monotonic", base,
                                   s->name, m->id);
                    kval_format(ms->last, f->type, a, sizeof a);
                    keel_strlcpy(x->field, f->name, sizeof x->field);
                    snprintf(x->expected, sizeof x->expected, "> %s", a);
                    snprintf(x->observed, sizeof x->observed, "%s", obs);
                    if (nan)
                        snprintf(x->message, sizeof x->message, "%s.%s is NaN, so it cannot "
                                 "increase from %s in the previous %s", m->id, f->name, a, m->id);
                    else
                        snprintf(x->message, sizeof x->message, "%s.%s is %s, not greater than "
                                 "%s in the previous %s", m->id, f->name, obs, a, m->id);
                    viol_evidence(x, ms->seq);
                    viol_evidence(x, base->seq);
                    viol_emit(k, x);
                }
            }
            if (!nan) {
                ms->has = 1;
                ms->last = v;
                ms->seq = base->seq;
            }
        }
    }
}

/* size or reply.size; returns 1 if the size is acceptable. */
static int check_size(keel_checker *k, const kservice *s, const kmsg *m, size_t len,
                      const keel_event *base, uint64_t req_seq, const char *rule,
                      const char *what)
{
    keel_event *x;
    char want[48], req[48];
    if (len >= m->size_min && len <= m->size_max)
        return 1;
    x = viol_begin(k, rule, base, s->name, m->id);
    fmt_size(m, want, sizeof want);
    fmt_size_req(m, req, sizeof req);
    snprintf(x->expected, sizeof x->expected, "%s", want);
    snprintf(x->observed, sizeof x->observed, "%lu bytes", (unsigned long)len);
    snprintf(x->message, sizeof x->message, "%s is %lu bytes; contract requires %s bytes",
             what, (unsigned long)len, req);
    viol_evidence(x, req_seq);
    viol_evidence(x, base->seq);
    viol_emit(k, x);
    return 0;
}

/* ---------------------------------------------------------------- protocol */

/* Append `id` to a ", "-separated list unless it is already there; "..." when full. */
static void list_add_unique(char *list, size_t cap, const char *id)
{
    const char *p = list;
    size_t n = strlen(id), len = strlen(list);

    while ((p = strstr(p, id)) != NULL) {
        int starts = (p == list) || (p >= list + 2 && p[-2] == ',' && p[-1] == ' ');
        if (starts && (p[n] == '\0' || p[n] == ','))
            return;
        p += n;
    }
    if (len >= 3 && strcmp(list + len - 3, "...") == 0)
        return;
    if (len + n + 2 + 5 >= cap) {
        if (len + 5 < cap)
            strcat(list, len ? ", ..." : "...");
        return;
    }
    if (len > 0)
        strcat(list, ", ");
    strcat(list, id);
}

/* Advance the service's state machine on request m, or report protocol.order. Messages
 * that appear in no transition are not governed by the state machine. */
static void check_protocol(keel_checker *k, int si, const kservice *s, const kmsg *m,
                           const keel_event *e)
{
    kproto *ps = &k->proto[si];
    const int mi = (int)(m - s->msgs);
    const char *state = s->states[ps->state];
    char allowed[80], from[80];
    size_t i;
    int governed = 0;
    keel_event *x;

    for (i = 0; i < s->ntrans; i++) {
        if (s->trans[i].msg != mi)
            continue;
        governed = 1;
        if (s->trans[i].from == ps->state) {
            ps->state = s->trans[i].to;
            ps->last_seq = e->seq;
            return;
        }
    }
    if (!governed)
        return;

    allowed[0] = from[0] = '\0';
    for (i = 0; i < s->ntrans; i++) {
        if (s->trans[i].from == ps->state)
            list_add_unique(allowed, sizeof allowed, s->msgs[s->trans[i].msg].id);
        if (s->trans[i].msg == mi)
            list_add_unique(from, sizeof from, s->states[s->trans[i].from]);
    }
    x = viol_begin(k, "protocol.order", e, s->name, m->id);
    snprintf(x->expected, sizeof x->expected, "%s in state %s",
             allowed[0] ? allowed : "no message", state);
    snprintf(x->observed, sizeof x->observed, "%s in state %s", m->id, state);
    if (allowed[0])
        snprintf(x->message, sizeof x->message, "%s arrived in state '%s' but is only legal "
                 "from '%s'; in '%s' the contract allows %s", m->id, state, from, state, allowed);
    else
        snprintf(x->message, sizeof x->message, "%s arrived in state '%s' but is only legal "
                 "from '%s'; no message is legal in '%s'", m->id, state, from, state);
    viol_evidence(x, ps->last_seq);
    viol_evidence(x, e->seq);
    viol_emit(k, x);
}

/* ---------------------------------------------------------------- SEND */

static void observe_send(keel_checker *k, const keel_observation *o)
{
    const unsigned char *data = (const unsigned char *)o->data;
    size_t len = data != NULL ? o->len : 0;
    keel_event *e = base_begin(k, KEEL_EV_MSG, o);
    const int si = keel_contracts_find_service(k->c, e->service);
    const kservice *s = service_at(k, si);
    const kmsg *m = NULL;
    kval vals[KCT_MAX_FIELDS];
    int present[KCT_MAX_FIELDS];
    kpend *pe;
    keel_event *x;
    char who[KEEL_NAME_MAX + 16];

    e->type = read_type(data, len);
    if (s != NULL && len >= 2) {
        int mi = kservice_find_type(s, e->type, 0);
        if (mi >= 0) {
            m = &s->msgs[mi];
            keel_strlcpy(e->msg_id, m->id, sizeof e->msg_id);
            decode_fields(m, data, len, vals, present, e);
        }
    }
    k->stats.msgs++;
    emit(k, e);

    pe = pend_insert(k, o->corr);
    if (pe != NULL) {
        pe->svc = s != NULL ? si : -1;
        pe->msg = m != NULL ? (int)(m - s->msgs) : -1;
        pe->t_send = o->t_ns;
        pe->seq = e->seq;
        pe->expire_ns = 0;
        if (m != NULL && m->has_within && m->reply >= 0) {
            uint64_t w = m->within_us * 1000u;
            pe->expire_ns = sat_add(o->t_ns, w + (w > NO_REPLY_MIN_GRACE_NS ? w : NO_REPLY_MIN_GRACE_NS));
        }
        pe->no_reply_seq = 0;
        copy_endpoint(&pe->client, &o->src);
        copy_endpoint(&pe->server, &o->dst);
    }

    if (s == NULL)
        return;

    if (len < 2) {
        x = viol_begin(k, "unknown_type", e, s->name, "?");
        snprintf(x->expected, sizeof x->expected, "a message type declared in contract %s",
                 s->contract_id);
        snprintf(x->observed, sizeof x->observed, "%lu-byte message", (unsigned long)len);
        snprintf(x->message, sizeof x->message, "%lu-byte message sent to %s is too short to "
                 "carry its 16-bit type", (unsigned long)len, s->name);
        viol_evidence(x, e->seq);
        viol_emit(k, x);
        return;
    }

    if (m == NULL) {
        int ri = kservice_find_type(s, e->type, 1);
        x = viol_begin(k, "unknown_type", e, s->name, "?");
        snprintf(x->expected, sizeof x->expected, "a message type declared in contract %s",
                 s->contract_id);
        snprintf(x->observed, sizeof x->observed, "0x%04x", (unsigned)e->type);
        if (ri >= 0)
            snprintf(x->message, sizeof x->message, "Type 0x%04x sent to %s is the reply %s, "
                     "not a request", (unsigned)e->type, s->name, s->msgs[ri].id);
        else
            snprintf(x->message, sizeof x->message, "Message type 0x%04x sent to %s is not "
                     "declared in contract %s", (unsigned)e->type, s->name, s->contract_id);
        viol_evidence(x, e->seq);
        viol_emit(k, x);
        return;
    }

    check_size(k, s, m, len, e, 0, "size", m->id);
    check_fields(k, s, m, vals, present, e, 0);

    if (m->min_prio >= 0 && o->src.prio >= 0 && o->src.prio < m->min_prio) {
        fmt_who(&e->src, who, sizeof who);      /* bounded copy: o->src.comp may lack a NUL */
        x = viol_begin(k, "prio.min", e, s->name, m->id);
        snprintf(x->expected, sizeof x->expected, ">= %d", m->min_prio);
        snprintf(x->observed, sizeof x->observed, "%ld", (long)o->src.prio);
        snprintf(x->message, sizeof x->message, "%s sent %s at priority %ld; contract requires "
                 "at least %d", who, m->id, (long)o->src.prio, m->min_prio);
        viol_evidence(x, e->seq);
        viol_emit(k, x);
    }

    if (kservice_has_protocol(s))
        check_protocol(k, si, s, m, e);
}

/* ---------------------------------------------------------------- REPLY / ERROR */

static void transport_error(keel_checker *k, const keel_event *e, const kservice *s,
                            const kpend *pe, const kmsg *req, int32_t status, uint64_t t_ns)
{
    keel_event *x = viol_begin(k, "transport.error", e, s->name, req ? req->id : "?");
    char d[32], err[48];

    fmt_errno(status, err, sizeof err);
    snprintf(x->expected, sizeof x->expected, "MsgSend completes");
    snprintf(x->observed, sizeof x->observed, "%s", err);
    if (pe != NULL && req != NULL) {
        fmt_dur(t_ns >= pe->t_send ? t_ns - pe->t_send : 0, d, sizeof d);
        snprintf(x->message, sizeof x->message, "MsgSend of %s to %s failed after %s: %s",
                 req->id, s->name, d, err);
    } else {
        snprintf(x->message, sizeof x->message, "MsgSend to %s failed: %s", s->name, err);
    }
    if (pe != NULL)
        viol_evidence(x, pe->seq);
    viol_evidence(x, e->seq);
    viol_emit(k, x);
}

/* The client's MsgSend returned (REPLY) or failed (ERROR, or REPLY with status < 0). */
static void observe_reply(keel_checker *k, const keel_observation *o, int is_error)
{
    const int failed = is_error || o->status < 0;
    const unsigned char *data = (const unsigned char *)o->data;
    size_t len = data != NULL ? o->len : 0;
    int pi = pend_find(k, o->corr);
    kpend pe;
    keel_event *e;
    int si, late_after_no_reply = 0;
    const kservice *s;
    const kmsg *req = NULL, *got = NULL;
    kval vals[KCT_MAX_FIELDS];
    int present[KCT_MAX_FIELDS];
    keel_event *x;
    char a[48], b[48], what[2 * KEEL_NAME_MAX + 16];

    memset(&pe, 0, sizeof pe);
    if (pi >= 0) {
        pe = k->pend[pi];
        pend_remove(k, (size_t)pi);
        late_after_no_reply = pe.no_reply_seq != 0;
    }

    e = base_begin(k, KEEL_EV_REPLY, o);
    si = (pi >= 0 && pe.svc >= 0) ? pe.svc : keel_contracts_find_service(k->c, e->service);
    s = service_at(k, si);

    /* The reply travels server -> client; the client cannot know the server's thread. */
    copy_endpoint(&e->src, &o->dst);
    e->src.tid = -1;
    e->src.prio = -1;
    copy_endpoint(&e->dst, &o->src);
    e->type = failed ? 0 : read_type(data, len);
    if (pi >= 0)
        e->latency_ns = elapsed_ns(pe.t_send, o->t_ns);

    if (s != NULL) {
        if (pi >= 0 && pe.msg >= 0)
            req = &s->msgs[pe.msg];
        if (!failed && len >= 2) {
            int ri = kservice_find_type(s, e->type, 1);
            if (ri >= 0)
                got = &s->msgs[ri];
        }
    }
    if (got != NULL) {
        keel_strlcpy(e->msg_id, got->id, sizeof e->msg_id);
        decode_fields(got, data, len, vals, present, e);
    }
    k->stats.replies++;
    emit(k, e);

    if (s == NULL)
        return;                         /* not under contract: observe only */
    if (failed) {
        transport_error(k, e, s, pi >= 0 ? &pe : NULL, req, o->status, o->t_ns);
        return;
    }
    if (req == NULL)
        return;                         /* request not observed: nothing to hold it to */

    if (k->max_lat[req->gidx] < e->latency_ns)
        k->max_lat[req->gidx] = e->latency_ns;

    if (req->reply >= 0) {
        const kmsg *want = &s->msgs[req->reply];
        if (len < 2 || e->type != want->type) {
            x = viol_begin(k, "reply.type", e, s->name, req->id);
            snprintf(x->expected, sizeof x->expected, "%s (0x%04x)", want->id,
                     (unsigned)want->type);
            if (len < 2) {
                snprintf(x->observed, sizeof x->observed, "%lu-byte reply", (unsigned long)len);
                snprintf(x->message, sizeof x->message, "Reply to %s is %lu bytes; contract "
                         "expects %s", req->id, (unsigned long)len, want->id);
            } else {
                snprintf(x->observed, sizeof x->observed, "0x%04x", (unsigned)e->type);
                if (got != NULL)
                    snprintf(x->message, sizeof x->message, "Reply to %s has type 0x%04x (%s); "
                             "contract expects %s (0x%04x)", req->id, (unsigned)e->type,
                             got->id, want->id, (unsigned)want->type);
                else
                    snprintf(x->message, sizeof x->message, "Reply to %s has type 0x%04x; "
                             "contract expects %s (0x%04x)", req->id, (unsigned)e->type,
                             want->id, (unsigned)want->type);
            }
            viol_evidence(x, pe.seq);
            viol_evidence(x, e->seq);
            viol_emit(k, x);
        } else {
            snprintf(what, sizeof what, "%s (reply to %s)", want->id, req->id);
            check_size(k, s, want, len, e, pe.seq, "reply.size", what);
            check_fields(k, s, want, vals, present, e, pe.seq);
        }
    }

    if (req->has_within && !late_after_no_reply &&
        (uint64_t)e->latency_ns > req->within_us * 1000u) {
        const char *rid = got != NULL ? got->id : (req->reply >= 0 ? s->msgs[req->reply].id
                                                                    : "Reply");
        fmt_dur((uint64_t)e->latency_ns, a, sizeof a);
        fmt_dur(req->within_us * 1000u, b, sizeof b);
        x = viol_begin(k, "timing.reply_within", e, s->name, req->id);
        snprintf(x->expected, sizeof x->expected, "<= %s", b);
        snprintf(x->observed, sizeof x->observed, "%s", a);
        snprintf(x->message, sizeof x->message, "%s arrived %s after %s; contract allows %s",
                 rid, a, req->id, b);
        viol_evidence(x, pe.seq);
        viol_evidence(x, e->seq);
        viol_emit(k, x);
    }
}

/* ---------------------------------------------------------------- PULSE */

static void observe_pulse(keel_checker *k, const keel_observation *o)
{
    keel_event *e = base_begin(k, KEEL_EV_PULSE, o);
    const int si = keel_contracts_find_service(k->c, e->service);
    const kservice *s = service_at(k, si);
    const kpulse *pu = NULL;
    kpulse_state *st = NULL;
    keel_event *x;
    char a[32], b[32], c[32];

    e->pulse_code = o->pulse_code;
    e->pulse_value = o->pulse_value;
    e->size = 0;
    e->payload_len = 0;
    e->corr = 0;                       /* pulses are not part of a send/reply exchange */
    e->status = 0;
    if (s != NULL) {
        int pi = kservice_find_pulse_code(s, o->pulse_code);
        if (pi >= 0) {
            pu = &s->pulses[pi];
            st = &k->pst[pu->gidx];
            keel_strlcpy(e->msg_id, pu->id, sizeof e->msg_id);
            if (st->seen)
                e->interval_ns = elapsed_ns(st->last_t, o->t_ns);
        }
    }
    k->stats.pulses++;
    emit(k, e);

    if (s == NULL)
        return;
    if (pu == NULL) {
        /* Negative codes are kernel/system pulses (_PULSE_CODE_DISCONNECT, ...), which a
         * contract does not describe; an undeclared application code is a violation. */
        if (o->pulse_code < 0)
            return;
        x = viol_begin(k, "unknown_type", e, s->name, "?");
        snprintf(x->expected, sizeof x->expected, "a pulse code declared by %s", s->contract_id);
        snprintf(x->observed, sizeof x->observed, "pulse code %ld", (long)o->pulse_code);
        snprintf(x->message, sizeof x->message, "Pulse code %ld sent to %s is not declared in "
                 "contract %s", (long)o->pulse_code, s->name, s->contract_id);
        viol_evidence(x, e->seq);
        viol_emit(k, x);
        return;
    }

    if (pu->has_period && st->seen) {
        uint64_t per = pu->period_us * 1000u, jit = pu->jitter_us * 1000u;
        uint64_t lo = per > jit ? per - jit : 0, hi = per + jit;
        uint64_t iv = (uint64_t)e->interval_ns;
        if (iv < lo || iv > hi) {
            fmt_dur(iv, a, sizeof a);
            fmt_dur(per, b, sizeof b);
            fmt_dur(jit, c, sizeof c);
            /* Jitter is a quality-of-service finding, not a functional failure. */
            x = viol_begin(k, "pulse.period", e, s->name, pu->id);
            x->severity = KEEL_SEV_WARNING;
            snprintf(x->expected, sizeof x->expected, "%s +/- %s", b, c);
            snprintf(x->observed, sizeof x->observed, "%s", a);
            snprintf(x->message, sizeof x->message, "%s arrived %s after the previous one; "
                     "contract expects %s +/- %s", pu->id, a, b, c);
            viol_evidence(x, st->last_seq);
            viol_evidence(x, e->seq);
            viol_evidence(x, st->missing_seq);
            viol_emit(k, x);
        }
    }
    st->seen = 1;
    st->last_t = o->t_ns;
    st->last_seq = e->seq;
    st->missing_seq = 0;
    st->last_pid = o->src.pid;
    st->sender_gone = pid_gone(k, o->src.pid);
}

/* ---------------------------------------------------------------- public API */

keel_checker *keel_checker_new(const keel_contracts *c, uint64_t first_seq,
                               keel_emit_fn emit_fn, void *ctx)
{
    keel_checker *k = (keel_checker *)calloc(1, sizeof *k);
    size_t i, nf, nm, np;

    if (k == NULL)
        return NULL;
    k->c = c;
    k->emit = emit_fn;
    k->ctx = ctx;
    k->next_seq = first_seq;
    nf = c ? c->total_fields : 0;
    nm = c ? c->total_msgs : 0;
    np = c ? c->total_pulses : 0;
    /* calloc(0) may return NULL; always allocate at least one element. */
    k->mono = (kmono *)calloc(nf ? nf : 1, sizeof *k->mono);
    k->max_lat = (int64_t *)malloc((nm ? nm : 1) * sizeof *k->max_lat);
    k->pst = (kpulse_state *)calloc(np ? np : 1, sizeof *k->pst);
    if (k->mono == NULL || k->max_lat == NULL || k->pst == NULL) {
        keel_checker_free(k);
        return NULL;
    }
    for (i = 0; i < (nm ? nm : 1); i++)
        k->max_lat[i] = -1;
    if (c != NULL)
        for (i = 0; i < c->nsvc; i++)
            k->proto[i].state = c->svc[i]->initial;
    return k;
}

void keel_checker_free(keel_checker *k)
{
    if (k == NULL)
        return;
    free(k->mono);
    free(k->max_lat);
    free(k->pst);
    free(k);
}

uint64_t keel_checker_reserve_seq(keel_checker *k)
{
    return k->next_seq++;
}

void keel_checker_observe(keel_checker *k, const keel_observation *obs)
{
    if (k == NULL || obs == NULL)
        return;
    switch (obs->kind) {
    case KEEL_OBS_SEND:  observe_send(k, obs);  break;
    case KEEL_OBS_REPLY: observe_reply(k, obs, 0); break;
    case KEEL_OBS_PULSE: observe_pulse(k, obs); break;
    case KEEL_OBS_ERROR: observe_reply(k, obs, 1); break;
    default: break;
    }
}

static void tick_no_reply(keel_checker *k, uint64_t now_ns)
{
    size_t i, n = 0, a, b;

    if (k->npend == 0)
        return;
    for (i = 0; i < KEEL_PENDING_SLOTS && n < KEEL_PENDING_MAX; i++) {
        const kpend *pe = &k->pend[i];
        if (pe->used && pe->expire_ns != 0 && pe->no_reply_seq == 0 && now_ns >= pe->expire_ns)
            k->expired[n++] = i;
    }
    /* Report in send order (insertion sort; n is small in practice). */
    for (a = 1; a < n; a++) {
        size_t v = k->expired[a];
        for (b = a; b > 0 && k->pend[k->expired[b - 1]].seq > k->pend[v].seq; b--)
            k->expired[b] = k->expired[b - 1];
        k->expired[b] = v;
    }
    for (a = 0; a < n; a++) {
        kpend *pe = &k->pend[k->expired[a]];
        const kservice *s = service_at(k, pe->svc);
        const kmsg *m = &s->msgs[pe->msg];
        const kmsg *r = &s->msgs[m->reply];
        keel_event *x = viol_begin(k, "timing.no_reply", NULL, s->name, m->id);
        char d[32], dl[32];

        /* Timestamped when the grace period ran out, not when the tick noticed it. */
        fmt_dur(pe->expire_ns - pe->t_send, d, sizeof d);
        fmt_dur(m->within_us * 1000u, dl, sizeof dl);
        x->t_ns = pe->expire_ns;
        copy_endpoint(&x->src, &pe->client);
        copy_endpoint(&x->dst, &pe->server);
        x->corr = pe->corr;
        x->type = m->type;
        snprintf(x->expected, sizeof x->expected, "%s within %s", r->id, dl);
        snprintf(x->observed, sizeof x->observed, "no reply after %s", d);
        snprintf(x->message, sizeof x->message, "No %s to %s after %s; contract requires one "
                 "within %s", r->id, m->id, d, dl);
        viol_evidence(x, pe->seq);
        viol_emit(k, x);
        pe->no_reply_seq = x->seq;
    }
}

static void tick_pulses(keel_checker *k, uint64_t now_ns)
{
    size_t si, pi;
    if (k->c == NULL)
        return;
    for (si = 0; si < k->c->nsvc; si++) {
        const kservice *s = k->c->svc[si];
        for (pi = 0; pi < s->npulses; pi++) {
            const kpulse *pu = &s->pulses[pi];
            kpulse_state *st = &k->pst[pu->gidx];
            uint64_t limit;
            keel_event *x;
            char a[32], b[32], c[32];

            if (!pu->has_period || !st->seen || st->missing_seq != 0 || st->sender_gone ||
                now_ns <= st->last_t)
                continue;
            limit = (pu->period_us + pu->jitter_us) * 1000u;
            if (now_ns - st->last_t <= limit)
                continue;
            fmt_dur(limit, a, sizeof a);
            fmt_dur(pu->period_us * 1000u, b, sizeof b);
            fmt_dur(pu->jitter_us * 1000u, c, sizeof c);
            x = viol_begin(k, "pulse.missing", NULL, s->name, pu->id);
            x->t_ns = st->last_t + limit;      /* overdue moment; < now_ns, so no overflow */
            x->pulse_code = pu->code;
            snprintf(x->expected, sizeof x->expected, "every %s +/- %s", b, c);
            snprintf(x->observed, sizeof x->observed, "none for more than %s", a);
            snprintf(x->message, sizeof x->message, "%s not seen for more than %s; contract "
                     "expects one every %s +/- %s", pu->id, a, b, c);
            viol_evidence(x, st->last_seq);
            viol_emit(k, x);
            st->missing_seq = x->seq;
        }
    }
}

void keel_checker_tick(keel_checker *k, uint64_t now_ns)
{
    if (k == NULL)
        return;
    tick_no_reply(k, now_ns);
    tick_pulses(k, now_ns);
}

void keel_checker_sender_exited(keel_checker *k, int32_t pid)
{
    size_t i, np;
    if (k == NULL || k->c == NULL || pid <= 0)
        return;
    if (!pid_gone(k, pid))
        k->gone[k->ngone++ % KEEL_GONE_MAX] = pid;
    np = k->c->total_pulses;
    for (i = 0; i < np; i++)
        if (k->pst[i].seen && k->pst[i].last_pid == pid)
            k->pst[i].sender_gone = 1;
}

void keel_checker_get_stats(const keel_checker *k, keel_checker_stats *out)
{
    if (out == NULL)
        return;
    if (k == NULL) {
        memset(out, 0, sizeof *out);
        return;
    }
    *out = k->stats;
}

int64_t keel_checker_max_latency(const keel_checker *k, const char *service, const char *msg_id)
{
    int si, mi;
    const kservice *s;
    if (k == NULL || service == NULL || msg_id == NULL)
        return -1;
    si = keel_contracts_find_service(k->c, service);
    s = service_at(k, si);
    if (s == NULL)
        return -1;
    mi = kservice_find_msg_id(s, msg_id);
    if (mi < 0)
        return -1;
    return k->max_lat[s->msgs[mi].gidx];
}
