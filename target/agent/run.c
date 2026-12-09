/*
 * run.c - run lifecycle, the ring drain thread, and event emission.
 *
 * Threads involved in a run (priorities are SCHED_FIFO unless noted)
 *   control (net.c)     prepares and launches the run, handles STOP
 *   drain   (this file) high priority (-P, default 50), wakes every 1 ms on an absolute
 *                       CLOCK_MONOTONIC schedule: drains every ring, orders records by
 *                       timestamp, feeds keel_checker_observe(), runs scheduled marks,
 *                       reaps children, calls keel_checker_tick(), ends the run
 *
 * Checker time ends with the run: keel_checker_tick() never advances past the moment the run's
 * duration elapsed or a STOP/abort was first seen (the "horizon"). Teardown stops the
 * components after that, and a periodic pulse that ceases because its sender was told to stop
 * is not a pulse.missing (nor is a reply cut off by teardown a timing.no_reply). Likewise, when
 * a component exits mid-run, keel_checker_sender_exited() tells the checker not to expect its
 * periodic pulses any more; the exit itself is reported as a component event.
 *   registry            accepts shim registrations, attaches their rings
 *   stub x N, replay    run at inherited / configured priority, report via the internal ring
 *   output capture      forwards component stdout/stderr as `log` events
 *
 * Every event (engine or agent) is serialised and queued while holding run->lock, and
 * every seq number is taken from the checker under that lock, so seq order on the wire
 * is exactly emission order.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <math.h>
#include <sched.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <sys/neutrino.h>
#include <sys/trace.h>

#include "agent.h"

#define RUN_MAX_RINGS      KEEL_OBSERVED_MAX
#define RUN_MAX_PROCS      128
#define RUN_BATCH_MAX      1024
#define RUN_REPLYLEN_MAX   256
#define RUN_MAX_HOLDS      3          /* drain periods a REPLY may wait for its length */
#define RUN_PENDING_STUB   64
#define RUN_PERIOD_NS      1000000u   /* 1 ms drain/tick period */
#define RUN_REAP_NS        2000000u   /* < any contract pulse period + jitter worth checking */
#define RUN_PAD_MAX        65536
#define RUN_KILL_GRACE_MS  1000

typedef struct {
    keel_ring *ring;
    int32_t    pid;
    char       comp[KEEL_NAME_MAX];
    uint64_t   overflow_seen;
    int        heap;                  /* internal ring: free(), not munmap() */
} run_ring;

typedef struct {
    int32_t pid;
    char    comp[KEEL_NAME_MAX];
    int     observed;                 /* registered through libkeel-shim */
} run_proc;

typedef struct {
    int      used;
    int32_t  pid, tid;
    uint32_t len;
    uint64_t t;
} run_replylen;

typedef struct {
    keel_ring_record rec;
    uint32_t ring;
    uint32_t holds;
    uint64_t order;
} batch_ent;

typedef struct {
    uint64_t      t_ns;
    char          service[KEEL_SERVICE_MAX];
    char          msg_id[KEEL_NAME_MAX];
    uint64_t      corr;
    size_t        len;
    unsigned char payload[KEEL_PAYLOAD_MAX];
} pending_stub;

struct run {
    char                  run_id[48];
    const kst_scenario   *sc;
    const keel_contracts *contracts;
    const kct_index      *kidx;
    keel_checker         *checker;
    pthread_mutex_t       lock;               /* recursive */
    uint64_t              t0;
    volatile int          stop;
    const char           *end_reason;
    int                   launched;
    int                   ending;
    uint64_t              horizon_ns;         /* last checker time (run-relative), 0 = open */
    volatile int          finished;

    run_proc              procs[RUN_MAX_PROCS];
    size_t                nprocs;
    spawn_child           kids[KST_MAX_LAUNCH];
    size_t                nkids;

    run_ring              rings[RUN_MAX_RINGS];
    uint32_t              nrings;             /* published with release/acquire */
    keel_ring            *internal;

    keel_fault_entry      fault_defs[KEEL_FAULTS_MAX];
    int                   fault_logged[KEEL_FAULTS_MAX];
    int                   mark_done[KST_MAX_MARKS];

    int                   tracing;
    char                  trace_path[PATH_MAX];

    run_replylen          rl[RUN_REPLYLEN_MAX];
    pending_stub          pend[RUN_PENDING_STUB];
    size_t                npend;
    uint64_t              overflow_total;

    pthread_t             thread;
    int                   thread_started;
};

static run_t          *g_run;
static pthread_mutex_t g_run_lock = PTHREAD_MUTEX_INITIALIZER;

/* Drain-thread scratch (one run at a time). */
static batch_ent      g_batch_a[RUN_BATCH_MAX], g_batch_b[RUN_BATCH_MAX];
static batch_ent     *g_cur = g_batch_a, *g_alt = g_batch_b;
static size_t         g_ncur;
static uint64_t       g_order;
static batch_ent     *g_sorted[RUN_BATCH_MAX];
static unsigned char  g_pad[RUN_PAD_MAX];

/* ------------------------------------------------------------------ accessors */

keel_ring *run_internal_ring(run_t *r) { return r->internal; }

static uint32_t g_internal_corr;
uint64_t run_next_corr(void)
{
    uint32_t c = __atomic_add_fetch(&g_internal_corr, 1, __ATOMIC_RELAXED);
    return c != 0 ? c : __atomic_add_fetch(&g_internal_corr, 1, __ATOMIC_RELAXED);
}
uint64_t run_t0(const run_t *r) { return r->t0; }
const char *run_id_of(const run_t *r) { return r->run_id; }
volatile int *run_stop_flag(run_t *r) { return &r->stop; }

static uint64_t rel_ns(const run_t *r, uint64_t mono)
{
    return mono > r->t0 ? mono - r->t0 : 0;
}

/* ------------------------------------------------------------------ event helpers */

/* Caller holds r->lock. */
static void ev_open(run_t *r, jbuf *j, const char *kind, uint64_t t_ns)
{
    jb_init(j);
    jb_begin(j);
    jb_kuint(j, "seq", keel_checker_reserve_seq(r->checker));
    jb_kuint(j, "t_ns", t_ns);
    jb_kstr(j, "kind", kind);
    jb_kstr(j, "run_id", r->run_id);
    jb_kbool(j, "simulated", 0);
}

static void ev_close(jbuf *j)
{
    jb_end(j);
    if (!j->oom)
        outq_put_line(j->buf, j->len);
    jb_free(j);
}

static void vlog_locked(run_t *r, const char *level, const char *fmt, va_list ap)
{
    char text[512];
    jbuf j;
    vsnprintf(text, sizeof text, fmt, ap);
    if (g_agent.verbose)
        agent_log("[%s] %s", level, text);
    ev_open(r, &j, "log", rel_ns(r, keel_mono_ns()));
    jb_kstr(&j, "level", level);
    jb_kstr(&j, "text", text);
    ev_close(&j);
}

void run_log(run_t *r, const char *level, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    if (r == NULL || r->checker == NULL) {
        char text[512];
        vsnprintf(text, sizeof text, fmt, ap);
        agent_log("[%s] %s", level, text);
    } else {
        pthread_mutex_lock(&r->lock);
        vlog_locked(r, level, fmt, ap);
        pthread_mutex_unlock(&r->lock);
    }
    va_end(ap);
}

void run_component_event(run_t *r, const char *comp, pid_t pid, const char *state,
                         int priority, int has_exit, int exit_status, int signo)
{
    jbuf j;
    pthread_mutex_lock(&r->lock);
    if (strcmp(state, "exited") == 0)
        keel_checker_sender_exited(r->checker, (int32_t)pid);
    ev_open(r, &j, "component", rel_ns(r, keel_mono_ns()));
    jb_kstr(&j, "comp", comp);
    jb_kint(&j, "pid", (int64_t)pid);
    jb_kstr(&j, "state", state);
    if (priority > 0)
        jb_kint(&j, "priority", priority);
    if (has_exit)
        jb_kint(&j, "exit_status", exit_status);
    if (signo > 0)
        jb_kint(&j, "signal", signo);
    ev_close(&j);
    pthread_mutex_unlock(&r->lock);
}

/* ------------------------------------------------------------------ process registry */

static run_proc *proc_find(run_t *r, int32_t pid)
{
    size_t i;
    for (i = 0; i < r->nprocs; i++)
        if (r->procs[i].pid == pid)
            return &r->procs[i];
    return NULL;
}

static run_proc *proc_add(run_t *r, int32_t pid, const char *comp)
{
    run_proc *p = proc_find(r, pid);
    if (p == NULL && r->nprocs < RUN_MAX_PROCS) {
        p = &r->procs[r->nprocs++];
        memset(p, 0, sizeof *p);
        p->pid = pid;
    }
    if (p != NULL && comp != NULL && p->comp[0] == '\0')
        agent_strlcpy(p->comp, comp, sizeof p->comp);
    return p;
}

/* Pid whose traffic is recorded client-side (a registered shim, or the agent itself). */
static int pid_is_observed(run_t *r, int32_t pid)
{
    const run_proc *p;
    if (pid <= 0)
        return 0;
    if (pid == (int32_t)g_agent.pid)
        return 1;
    p = proc_find(r, pid);
    return p != NULL && p->observed;
}

/* The component name a stub stands in for: the contract id of the service. */
static const char *stub_comp(const run_t *r, const char *service)
{
    int si = kidx_service(r->kidx, service);
    return si >= 0 ? r->kidx->svcs[si].contract : service;
}

static void fill_endpoint(run_t *r, keel_endpoint *d, const keel_ring_endpoint *s,
                          const char *service)
{
    memset(d, 0, sizeof *d);
    agent_strlcpy(d->comp, s->comp, sizeof d->comp);
    d->pid = s->pid;
    d->tid = s->tid;
    d->prio = s->prio;
    if (d->comp[0] == '\0' && s->pid > 0) {
        if (s->pid == (int32_t)g_agent.pid) {
            agent_strlcpy(d->comp, stub_is_stubbed(service) ? stub_comp(r, service) : "keel-agent",
                          sizeof d->comp);
        } else {
            const run_proc *p = proc_find(r, s->pid);
            if (p != NULL)
                agent_strlcpy(d->comp, p->comp, sizeof d->comp);
        }
    }
}

/* ------------------------------------------------------------------ reply lengths */

static int replylen_find(run_t *r, int32_t pid, int32_t tid, uint64_t not_after)
{
    int i;
    for (i = 0; i < RUN_REPLYLEN_MAX; i++)
        if (r->rl[i].used && r->rl[i].pid == pid && r->rl[i].tid == tid &&
            r->rl[i].t <= not_after)
            return i;
    return -1;
}

static void replylen_put(run_t *r, int32_t pid, int32_t tid, uint32_t len, uint64_t t)
{
    int i, slot = -1;
    uint64_t oldest = UINT64_MAX;
    for (i = 0; i < RUN_REPLYLEN_MAX; i++) {
        if (r->rl[i].used && r->rl[i].pid == pid && r->rl[i].tid == tid) {
            slot = i;                       /* a thread has one outstanding send at most */
            break;
        }
        if (!r->rl[i].used && slot < 0)
            slot = i;
    }
    if (slot < 0) {                         /* full: evict the oldest */
        for (i = 0; i < RUN_REPLYLEN_MAX; i++)
            if (r->rl[i].t < oldest) {
                oldest = r->rl[i].t;
                slot = i;
            }
    }
    r->rl[slot].used = 1;
    r->rl[slot].pid = pid;
    r->rl[slot].tid = tid;
    r->rl[slot].len = len;
    r->rl[slot].t = t;
}

/* ------------------------------------------------------------------ engine callback */

static void on_engine_event(void *ctx, const keel_event *ev)
{
    run_t *r = (run_t *)ctx;
    char buf[8192];
    size_t n = keel_event_to_json(ev, r->run_id, buf, sizeof buf);

    if (n < sizeof buf) {
        outq_put_line(buf, n);
    } else {
        char *big = (char *)malloc(n + 1);
        if (big != NULL) {
            keel_event_to_json(ev, r->run_id, big, n + 1);
            outq_put_line(big, n);
            free(big);
        }
    }

    if (ev->kind == KEEL_EV_VIOLATION)
        trace_marker(KEEL_TRACE_CODE_VIOLATION, "keel violation seq=%" PRIu64 " %s %s: %s",
                     ev->seq, ev->rule, ev->msg_id, ev->message);

    /* A reply produced by one of our stub servers also gets a stub_reply event, emitted
     * after this observation's own events (see observe_record). */
    if (ev->kind == KEEL_EV_REPLY && ev->status >= 0 && r->npend < RUN_PENDING_STUB &&
        stub_is_stubbed(ev->service) && ev->src.pid == (int32_t)g_agent.pid) {
        pending_stub *p = &r->pend[r->npend++];
        p->t_ns = ev->t_ns;
        agent_strlcpy(p->service, ev->service, sizeof p->service);
        agent_strlcpy(p->msg_id, ev->msg_id, sizeof p->msg_id);
        p->corr = ev->corr;
        p->len = ev->payload_len < sizeof p->payload ? ev->payload_len : sizeof p->payload;
        memcpy(p->payload, ev->payload, p->len);
    }
}

static void flush_pending_stubs(run_t *r)
{
    size_t i;
    for (i = 0; i < r->npend; i++) {
        const pending_stub *p = &r->pend[i];
        jbuf j;
        ev_open(r, &j, "stub_reply", p->t_ns);
        jb_kstr(&j, "service", p->service);
        jb_kstr(&j, "msg_id", p->msg_id);
        jb_kuint(&j, "corr", p->corr);
        jb_key(&j, "payload_hex");
        jb_hex(&j, p->payload, p->len);
        ev_close(&j);
    }
    r->npend = 0;
}

/* ------------------------------------------------------------------ record processing */

static uint64_t wide_corr(uint32_t ring, uint64_t local)
{
    /* Unique per run and well below 2^53, so JavaScript consumers stay exact. */
    return ((uint64_t)(ring + 1u) << 32) | (local & 0xffffffffu);
}

static void emit_fault(run_t *r, const batch_ent *e)
{
    const keel_ring_record *rec = &e->rec;
    const kst_fault *f;
    jbuf j;
    if (rec->aux < 0 || (size_t)rec->aux >= r->sc->nfaults)
        return;
    f = &r->sc->faults[rec->aux];
    ev_open(r, &j, "fault", rel_ns(r, rec->t_mono_ns));
    jb_kstr(&j, "fault_kind", kst_fault_kind_name(f->kind));
    jb_kstr(&j, "service", f->service);
    jb_kstr(&j, "msg_id", f->msg_id);
    if (f->has_value)
        jb_knum(&j, "value", f->value);
    else
        jb_knull(&j, "value");
    if (rec->corr != 0)
        jb_kuint(&j, "corr", wide_corr(e->ring, rec->corr));
    if (f->field[0] != '\0')               /* corrupt: which contract field was overwritten */
        jb_kstr(&j, "field", f->field);
    ev_close(&j);
    trace_marker(KEEL_TRACE_CODE_FAULT, "keel fault %s %s %s", kst_fault_kind_name(f->kind),
                 f->service, f->msg_id);
}

static void observe_record(run_t *r, const batch_ent *e)
{
    const keel_ring_record *rec = &e->rec;
    keel_observation o;
    size_t size = rec->size;

    memset(&o, 0, sizeof o);
    o.kind = (keel_obs_kind)rec->kind;
    o.t_ns = rel_ns(r, rec->t_mono_ns);
    agent_strlcpy(o.service, rec->service, sizeof o.service);
    fill_endpoint(r, &o.src, &rec->src, rec->service);
    fill_endpoint(r, &o.dst, &rec->dst, rec->service);
    o.corr = wide_corr(e->ring, rec->corr);
    o.status = rec->status;
    o.pulse_code = rec->pulse_code;
    o.pulse_value = rec->pulse_value;

    if (rec->kind == KEEL_REC_REPLY && !(rec->flags & KEEL_REC_F_SERVER)) {
        int i = replylen_find(r, rec->src.pid, rec->src.tid, rec->t_mono_ns);
        if (i >= 0) {
            size = r->rl[i].len;
            r->rl[i].used = 0;
        }
    }
    if (rec->kind == KEEL_REC_SEND || rec->kind == KEEL_REC_REPLY) {
        if (size <= rec->captured) {
            o.data = rec->payload;
            o.len = size;
        } else {
            /* Only the first KEEL_RING_PAYLOAD_MAX bytes are captured; keep the true size
             * for size checks and zero-fill the rest. */
            size_t n = size < RUN_PAD_MAX ? size : RUN_PAD_MAX;
            memcpy(g_pad, rec->payload, rec->captured);
            memset(g_pad + rec->captured, 0, n - rec->captured);
            o.data = g_pad;
            o.len = n;
        }
    }

    r->npend = 0;
    keel_checker_observe(r->checker, &o);
    if (r->npend > 0)
        flush_pending_stubs(r);
}

static void process(run_t *r, const batch_ent *e)
{
    const keel_ring_record *rec = &e->rec;
    switch (rec->kind) {
    case KEEL_REC_FAULT:
        emit_fault(r, e);
        return;
    case KEEL_REC_REPLYLEN:
        replylen_put(r, rec->src.pid, rec->src.tid,
                     rec->status > 0 ? (uint32_t)rec->status : 0u, rec->t_mono_ns);
        return;
    case KEEL_REC_SEND:
    case KEEL_REC_REPLY:
    case KEEL_REC_PULSE:
    case KEEL_REC_ERROR:
        break;
    default:
        return;
    }
    /* Server-side records are a fallback for clients we do not observe. The shim already
     * filters, but a client may have registered after the server checked. */
    if ((rec->flags & KEEL_REC_F_SERVER) && pid_is_observed(r, rec->src.pid)) {
        if (rec->kind != KEEL_REC_PULSE || rec->src.pid != rec->dst.pid)
            return;
    }
    observe_record(r, e);
}

/* A client REPLY whose server reports exact reply lengths, but whose REPLYLEN has not been
 * drained yet (it lives in another ring), is worth waiting a drain period for. */
static int needs_hold(run_t *r, const batch_ent *e)
{
    const keel_ring_record *rec = &e->rec;
    if (rec->kind != KEEL_REC_REPLY || (rec->flags & KEEL_REC_F_SERVER))
        return 0;
    if (replylen_find(r, rec->src.pid, rec->src.tid, rec->t_mono_ns) >= 0)
        return 0;
    return pid_is_observed(r, rec->dst.pid);
}

static int batch_cmp(const void *a, const void *b)
{
    const batch_ent *x = *(const batch_ent *const *)a, *y = *(const batch_ent *const *)b;
    if (x->rec.t_mono_ns != y->rec.t_mono_ns)
        return x->rec.t_mono_ns < y->rec.t_mono_ns ? -1 : 1;
    return x->order < y->order ? -1 : (x->order > y->order ? 1 : 0);
}

static void check_overflow(run_t *r)
{
    uint32_t i, n = __atomic_load_n(&r->nrings, __ATOMIC_ACQUIRE);
    for (i = 0; i < n; i++) {
        uint64_t ov = keel_ring_overflow(r->rings[i].ring);
        if (ov != r->rings[i].overflow_seen) {
            uint64_t lost = ov - r->rings[i].overflow_seen;
            r->overflow_total += lost;
            r->rings[i].overflow_seen = ov;
            run_log(r, "warn", "%s (pid %d): ring full, %" PRIu64 " records lost",
                    r->rings[i].comp, (int)r->rings[i].pid, lost);
        }
    }
}

/* Drain all rings once (or, when final, until everything is consumed) and process the
 * records in timestamp order. Caller holds r->lock. */
static void drain(run_t *r, int final)
{
    for (;;) {
        uint32_t i, nr = __atomic_load_n(&r->nrings, __ATOMIC_ACQUIRE);
        size_t k, n, pulled = 0, carry_from, nalt = 0;
        batch_ent *tmp;

        for (i = 0; i < nr; i++) {
            keel_ring *ring = r->rings[i].ring;
            while (g_ncur < RUN_BATCH_MAX && keel_ring_pop(ring, &g_cur[g_ncur].rec)) {
                g_cur[g_ncur].ring = i;
                g_cur[g_ncur].holds = 0;
                g_cur[g_ncur].order = g_order++;
                g_ncur++;
                pulled++;
            }
        }
        n = g_ncur;
        if (n == 0)
            return;
        for (k = 0; k < n; k++)
            g_sorted[k] = &g_cur[k];
        qsort(g_sorted, n, sizeof g_sorted[0], batch_cmp);

        carry_from = n;
        for (k = 0; k < n; k++) {
            if (!final && g_sorted[k]->holds < RUN_MAX_HOLDS && needs_hold(r, g_sorted[k])) {
                carry_from = k;
                break;
            }
            process(r, g_sorted[k]);
        }
        /* Keep the not-yet-processed tail, in order, for the next period. */
        for (k = carry_from; k < n; k++) {
            g_alt[nalt] = *g_sorted[k];
            if (k == carry_from)
                g_alt[nalt].holds++;
            nalt++;
        }
        tmp = g_cur;
        g_cur = g_alt;
        g_alt = tmp;
        g_ncur = nalt;

        if (!final || (pulled == 0 && g_ncur == 0))
            return;
    }
}

/* ------------------------------------------------------------------ schedule */

static void run_schedule(run_t *r, uint64_t elapsed_ns)
{
    size_t i;
    for (i = 0; i < r->sc->nmarks; i++) {
        const kst_mark *m = &r->sc->marks[i];
        jbuf j;
        if (r->mark_done[i] || (uint64_t)m->at_ms * 1000000u > elapsed_ns)
            continue;
        r->mark_done[i] = 1;
        ev_open(r, &j, "mark", elapsed_ns);
        jb_kstr(&j, "label", m->label);
        ev_close(&j);
        trace_marker(KEEL_TRACE_CODE_MARK, "keel mark %s", m->label);
    }
    for (i = 0; i < r->sc->nfaults; i++) {
        const kst_fault *f = &r->sc->faults[i];
        if (r->fault_logged[i] || (uint64_t)f->at_ms * 1000000u > elapsed_ns)
            continue;
        r->fault_logged[i] = 1;
        run_log(r, "info", "fault armed at %u ms: %s %s on %s%s", (unsigned)f->at_ms,
                kst_fault_kind_name(f->kind), f->msg_id, f->service,
                f->count == 0 ? " (every message)" : "");
    }
}

/* ------------------------------------------------------------------ fault table */

static void faults_clear(void)
{
    keel_fault_table *t = g_agent.faults;
    int i;
    __atomic_store_n(&t->run_active, 0, __ATOMIC_RELEASE);
    for (i = 0; i < KEEL_FAULTS_MAX; i++)
        __atomic_store_n(&t->faults[i].state, KEEL_FSTATE_FREE, __ATOMIC_RELEASE);
    __atomic_store_n(&t->fault_count, 0, __ATOMIC_RELEASE);
    __atomic_store_n(&t->observed_count, 0, __ATOMIC_RELEASE);
}

static void faults_arm(run_t *r)
{
    keel_fault_table *t = g_agent.faults;
    size_t i;
    faults_clear();
    t->generation++;
    for (i = 0; i < r->sc->nfaults; i++) {
        t->faults[i] = r->fault_defs[i];
        t->faults[i].state = KEEL_FSTATE_FREE;
        t->faults[i].at_mono_ns = r->t0 + (uint64_t)r->sc->faults[i].at_ms * 1000000u;
        __atomic_store_n(&t->faults[i].state, KEEL_FSTATE_ARMED, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&t->fault_count, (uint32_t)r->sc->nfaults, __ATOMIC_RELEASE);
    /* The agent's own replay sender is an observed client. */
    __atomic_store_n(&t->observed_pids[0], (int32_t)g_agent.pid, __ATOMIC_RELAXED);
    __atomic_store_n(&t->observed_count, 1, __ATOMIC_RELEASE);
    __atomic_store_n(&t->run_active, 1, __ATOMIC_RELEASE);
}

static int resolve_faults(run_t *r, char *err, size_t errlen)
{
    size_t i;
    for (i = 0; i < r->sc->nfaults; i++) {
        const kst_fault *f = &r->sc->faults[i];
        keel_fault_entry *e = &r->fault_defs[i];
        int svc = kidx_service(r->kidx, f->service);
        const kidx_msg_t *m = NULL;
        const kidx_pulse_t *p = NULL;

        memset(e, 0, sizeof *e);
        e->kind = (uint32_t)f->kind;
        agent_strlcpy(e->service, f->service, sizeof e->service);
        e->remaining = f->count == 0 ? -1 : (int64_t)f->count;

        if (strcmp(f->msg_id, "*") == 0) {
            e->match = KEEL_MATCH_ANY;
        } else {
            if (svc < 0) {
                snprintf(err, errlen, "fault %u: service '%s' is not in the loaded contracts",
                         (unsigned)i + 1, f->service);
                return -1;
            }
            m = kidx_msg_by_id(r->kidx, svc, f->msg_id);
            if (m != NULL && !m->is_reply) {
                e->match = KEEL_MATCH_MSG;
                e->type_or_code = m->type;
            } else if ((p = kidx_pulse_by_id(r->kidx, svc, f->msg_id)) != NULL) {
                e->match = KEEL_MATCH_PULSE;
                e->type_or_code = (uint32_t)p->code;
            } else {
                snprintf(err, errlen, "fault %u: '%s' is not a request or pulse of %s",
                         (unsigned)i + 1, f->msg_id, f->service);
                return -1;
            }
        }

        if (f->kind == KEEL_FAULT_DELAY)
            e->value_i = (int64_t)llround(f->value);
        if (f->kind == KEEL_FAULT_CORRUPT) {
            if (e->match == KEEL_MATCH_PULSE) {
                e->value_i = (int64_t)llround(f->value);      /* corrupts the pulse value */
            } else {
                const kidx_field_t *fd = kidx_field(r->kidx, svc, f->msg_id, f->field);
                if (fd == NULL || fd->ftype == KEEL_FT_NONE) {
                    snprintf(err, errlen, "fault %u: %s has no field '%s'", (unsigned)i + 1,
                             f->msg_id, f->field);
                    return -1;
                }
                e->field_offset = fd->offset;
                e->field_type = (uint32_t)fd->ftype;
                if (fd->ftype == KEEL_FT_F32 || fd->ftype == KEEL_FT_F64)
                    e->value_f = f->value;
                else
                    e->value_i = (int64_t)llround(f->value);
            }
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ run_start / run_end */

static void emit_run_start(run_t *r)
{
    jbuf j;
    size_t i, k;
    ev_open(r, &j, "run_start", 0);
    jb_kstr(&j, "scenario", r->sc->name);
    jb_kraw(&j, "target", g_agent.info_json);
    jb_key(&j, "contracts");
    jb_raw(&j, "[");
    for (i = 0; i < r->kidx->nsvcs; i++) {
        int dup = 0;
        for (k = 0; k < i; k++)
            if (strcmp(r->kidx->svcs[k].contract, r->kidx->svcs[i].contract) == 0)
                dup = 1;
        if (dup)
            continue;
        if (i > 0)
            jb_raw(&j, ",");
        jb_str(&j, r->kidx->svcs[i].contract);
    }
    jb_raw(&j, "]");
    ev_close(&j);
}

static void emit_run_end(run_t *r, const char *reason)
{
    keel_checker_stats st;
    jbuf j, lat;
    size_t i, k;

    keel_checker_get_stats(r->checker, &st);

    /* max_latency_ns: {msg_id: ns} for every request that expects a reply. */
    jb_init(&lat);
    jb_begin(&lat);
    for (i = 0; i < r->kidx->nmsgs; i++) {
        const kidx_msg_t *m = &r->kidx->msgs[i];
        int64_t best = -1;
        int dup = 0;
        if (m->is_reply || !m->has_reply)
            continue;
        for (k = 0; k < i; k++)
            if (!r->kidx->msgs[k].is_reply && strcmp(r->kidx->msgs[k].id, m->id) == 0)
                dup = 1;
        if (dup)
            continue;
        for (k = i; k < r->kidx->nmsgs; k++) {
            const kidx_msg_t *o = &r->kidx->msgs[k];
            int64_t v;
            if (o->is_reply || strcmp(o->id, m->id) != 0)
                continue;
            v = keel_checker_max_latency(r->checker, r->kidx->svcs[o->svc].name, o->id);
            if (v > best)
                best = v;
        }
        if (best >= 0)
            jb_kint(&lat, m->id, best);
    }
    jb_end(&lat);

    ev_open(r, &j, "run_end", rel_ns(r, keel_mono_ns()));
    jb_kstr(&j, "reason", reason);
    jb_key(&j, "stats");
    jb_begin(&j);
    jb_kuint(&j, "msgs", st.msgs);
    jb_kuint(&j, "replies", st.replies);
    jb_kuint(&j, "pulses", st.pulses);
    jb_kuint(&j, "violations", st.violations_error + st.violations_warning);
    jb_kuint(&j, "violations_error", st.violations_error);
    jb_kuint(&j, "violations_warning", st.violations_warning);
    jb_kraw(&j, "max_latency_ns", lat.oom ? "{}" : lat.buf);
    jb_kuint(&j, "records_lost", r->overflow_total);
    jb_end(&j);
    ev_close(&j);
    jb_free(&lat);
}

/* ------------------------------------------------------------------ drain thread */

/* Checker time for run-relative time `elapsed`: clamped to the horizon once it is set.
 * Caller holds r->lock. */
static uint64_t checker_now(const run_t *r, uint64_t elapsed)
{
    return r->horizon_ns != 0 && elapsed > r->horizon_ns ? r->horizon_ns : elapsed;
}

static void teardown(run_t *r, const char *reason)
{
    uint32_t i, nr;

    pthread_mutex_lock(&r->lock);
    r->ending = 1;                          /* refuse late registrations */
    pthread_mutex_unlock(&r->lock);
    __atomic_store_n(&g_agent.faults->run_active, 0, __ATOMIC_RELEASE);

    /* Order matters: killing components first unblocks any replay/stub exchange. */
    spawn_terminate(r, r->kids, r->nkids, RUN_KILL_GRACE_MS);
    replay_stop();
    stub_stop_all();
    spawn_output_stop();

    pthread_mutex_lock(&r->lock);
    drain(r, 1);
    /* Final tick at the horizon, not "now": the components were stopped after it. */
    keel_checker_tick(r->checker, checker_now(r, rel_ns(r, keel_mono_ns())));
    check_overflow(r);
    pthread_mutex_unlock(&r->lock);

    if (r->tracing) {
        long nbytes = trace_stop();
        jbuf j;
        pthread_mutex_lock(&r->lock);
        ev_open(r, &j, "trace", rel_ns(r, keel_mono_ns()));
        jb_kstr(&j, "state", "stopped");
        jb_kstr(&j, "path", r->trace_path);
        if (nbytes >= 0)
            jb_kint(&j, "nbytes", nbytes);
        ev_close(&j);
        pthread_mutex_unlock(&r->lock);
        r->tracing = 0;
    }

    pthread_mutex_lock(&r->lock);
    trace_marker(KEEL_TRACE_CODE_RUN, "keel run %s end (%s)", r->run_id, reason);
    emit_run_end(r, reason);
    pthread_mutex_unlock(&r->lock);

    faults_clear();
    nr = __atomic_load_n(&r->nrings, __ATOMIC_ACQUIRE);
    for (i = 0; i < nr; i++)
        if (!r->rings[i].heap && r->rings[i].ring != NULL)
            munmap(r->rings[i].ring, KEEL_RING_BYTES);
    __atomic_store_n(&r->nrings, 0, __ATOMIC_RELEASE);
    agent_log("run %s finished (%s)", r->run_id, reason);
}

static void *drain_main(void *arg)
{
    run_t *r = (run_t *)arg;
    uint64_t next = keel_mono_ns(), last_reap = 0;
    const uint64_t duration_ns = (uint64_t)r->sc->duration_ms * 1000000u;
    const char *reason = NULL;

    while (reason == NULL) {
        uint64_t now, elapsed;

        next += RUN_PERIOD_NS;
        keel_sleep_until(next);
        now = keel_mono_ns();
        if (now > next + 20u * RUN_PERIOD_NS)
            next = now;                      /* we were starved: do not try to catch up */
        elapsed = rel_ns(r, now);

        pthread_mutex_lock(&r->lock);
        /* The run ends at the first of: STOP/abort seen, duration elapsed. Checker time
         * stops there (see the header comment). */
        if (r->stop) {
            reason = r->end_reason != NULL ? r->end_reason : "stopped";
            r->horizon_ns = elapsed > 0 ? elapsed : 1;
        } else if (elapsed >= duration_ns) {
            reason = "duration";
            r->horizon_ns = duration_ns > 0 ? duration_ns : 1;
        }
        drain(r, 0);
        run_schedule(r, elapsed);
        /* Reap before ticking, so a sender that exited is known before its pulse is due. */
        if (now - last_reap >= RUN_REAP_NS) {
            last_reap = now;
            spawn_reap(r, r->kids, r->nkids);
        }
        keel_checker_tick(r->checker, checker_now(r, elapsed));
        check_overflow(r);
        pthread_mutex_unlock(&r->lock);
    }

    teardown(r, reason);
    r->finished = 1;
    return NULL;
}

static int start_drain_thread(run_t *r)
{
    pthread_attr_t attr;
    struct sched_param sp;
    int rc;

    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = g_agent.drain_prio;
    pthread_attr_setschedparam(&attr, &sp);
    rc = pthread_create(&r->thread, &attr, drain_main, r);
    pthread_attr_destroy(&attr);
    if (rc != 0) {
        run_log(r, "warn", "cannot start drain thread at priority %d (%s); using default",
                g_agent.drain_prio, strerror(rc));
        rc = pthread_create(&r->thread, NULL, drain_main, r);
    }
    if (rc == 0)
        r->thread_started = 1;
    return rc;
}

/* ------------------------------------------------------------------ public API */

static void run_free(run_t *r)
{
    if (r == NULL)
        return;
    keel_checker_free(r->checker);
    free(r->internal);
    pthread_mutex_destroy(&r->lock);
    free(r);
}

int run_prepare(const char *run_id, run_t **out, char *err, size_t errlen)
{
    run_t *r;
    size_t i;
    pthread_mutexattr_t ma;
    void *mem = NULL;
    int any_observe = 0;

    *out = NULL;
    if (!agent_valid_run_id(run_id)) {
        snprintf(err, errlen, "invalid run_id (expected [A-Za-z0-9_-]{1,40})");
        return -1;
    }
    if (run_is_active()) {
        snprintf(err, errlen, "a run is already active");
        return -1;
    }
    run_wait();                              /* release a finished previous run */

    if (g_agent.contracts == NULL) {
        snprintf(err, errlen, "no contracts loaded (send LOAD first)");
        return -1;
    }
    if (g_agent.scenario == NULL) {
        snprintf(err, errlen, "no scenario loaded (send SCENARIO first)");
        return -1;
    }

    r = (run_t *)calloc(1, sizeof *r);
    if (r == NULL || posix_memalign(&mem, KEEL_CACHELINE, KEEL_RING_BYTES) != 0) {
        free(r);
        snprintf(err, errlen, "out of memory");
        return -1;
    }
    r->internal = (keel_ring *)mem;
    agent_strlcpy(r->run_id, run_id, sizeof r->run_id);
    r->sc = g_agent.scenario;
    r->contracts = g_agent.contracts;
    r->kidx = &g_agent.kidx;
    pthread_mutexattr_init(&ma);
    pthread_mutexattr_settype(&ma, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&r->lock, &ma);
    pthread_mutexattr_destroy(&ma);

    for (i = 0; i < r->sc->nstubs; i++) {
        if (keel_contracts_find_service(r->contracts, r->sc->stubs[i]) < 0) {
            snprintf(err, errlen, "stub %s: no loaded contract describes this service",
                     r->sc->stubs[i]);
            goto bad;
        }
    }
    for (i = 0; i < r->sc->nlaunch; i++) {
        const kst_launch *l = &r->sc->launch[i];
        if (access(l->path, X_OK) != 0) {
            snprintf(err, errlen, "component %s: %s: %s", l->comp, l->path, strerror(errno));
            goto bad;
        }
        any_observe |= l->observe;
    }
    if (any_observe && access(g_agent.shim_path, R_OK) != 0) {
        snprintf(err, errlen, "libkeel-shim.so not found at %s (use keel-agent -d <dir>)",
                 g_agent.shim_path);
        goto bad;
    }
    if (resolve_faults(r, err, errlen) != 0)
        goto bad;

    r->checker = keel_checker_new(r->contracts, 1, on_engine_event, r);
    if (r->checker == NULL) {
        snprintf(err, errlen, "out of memory (checker)");
        goto bad;
    }
    *out = r;
    return 0;

bad:
    run_free(r);
    return -1;
}

static void abort_launch(run_t *r, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void abort_launch(run_t *r, const char *fmt, ...)
{
    char text[400];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    run_log(r, "error", "%s", text);
    r->end_reason = "error";
    r->stop = 1;
}

void run_launch(run_t *r)
{
    size_t i;
    char err[256];

    pthread_mutex_lock(&g_run_lock);
    g_run = r;
    pthread_mutex_unlock(&g_run_lock);

    g_cur = g_batch_a;                         /* drain scratch belongs to this run now */
    g_alt = g_batch_b;
    g_ncur = 0;
    g_order = 0;

    r->t0 = keel_mono_ns();
    keel_ring_init(r->internal, (int32_t)g_agent.pid, "keel-agent");
    r->rings[0].ring = r->internal;
    r->rings[0].pid = (int32_t)g_agent.pid;
    r->rings[0].heap = 1;
    agent_strlcpy(r->rings[0].comp, "keel-agent", sizeof r->rings[0].comp);
    __atomic_store_n(&r->nrings, 1, __ATOMIC_RELEASE);

    pthread_mutex_lock(&r->lock);
    emit_run_start(r);
    trace_marker(KEEL_TRACE_CODE_RUN, "keel run %s start: %s", r->run_id, r->sc->name);
    r->launched = 1;
    pthread_mutex_unlock(&r->lock);
    agent_log("run %s: scenario %s, %u ms", r->run_id, r->sc->name,
              (unsigned)r->sc->duration_ms);

    faults_arm(r);

    if (r->sc->trace) {
        if (trace_start(r->run_id, r->sc->duration_ms, r->trace_path, sizeof r->trace_path,
                        err, sizeof err) == 0) {
            jbuf j;
            r->tracing = 1;
            pthread_mutex_lock(&r->lock);
            ev_open(r, &j, "trace", rel_ns(r, keel_mono_ns()));
            jb_kstr(&j, "state", "started");
            jb_kstr(&j, "path", r->trace_path);
            ev_close(&j);
            pthread_mutex_unlock(&r->lock);
        } else {
            run_log(r, "warn", "kernel trace not captured: %s", err);
        }
    }

    stub_reset();
    for (i = 0; i < r->sc->nstubs && !r->stop; i++) {
        const char *svc = r->sc->stubs[i];
        if (stub_start(r, r->contracts, svc, err, sizeof err) != 0) {
            abort_launch(r, "stub %s: %s", svc, err);
            break;
        }
        run_component_event(r, stub_comp(r, svc), g_agent.pid, "stubbed", 0, 0, 0, 0);
    }

    for (i = 0; i < r->sc->nlaunch && !r->stop; i++) {
        const kst_launch *l = &r->sc->launch[i];
        spawn_child *c = &r->kids[r->nkids];
        if (spawn_component(r, l, c, err, sizeof err) != 0) {
            abort_launch(r, "launch %s: %s", l->comp, err);
            break;
        }
        pthread_mutex_lock(&r->lock);
        proc_add(r, (int32_t)c->pid, l->comp);
        r->nkids++;
        pthread_mutex_unlock(&r->lock);
        run_component_event(r, l->comp, c->pid, "spawned", l->priority, 0, 0, 0);
    }

    if (r->nkids > 0 && spawn_output_start(r, r->kids, r->nkids) != 0)
        run_log(r, "warn", "component output will not be captured");

    if (r->sc->nsends > 0 && !r->stop && replay_start(r, r->sc, g_agent.replay_prio) != 0)
        abort_launch(r, "cannot start replay thread");

    if (start_drain_thread(r) != 0) {
        /* Without a drain thread the run cannot proceed; finish it synchronously. */
        teardown(r, "error");
        r->finished = 1;
    }
}

void run_request_stop(void)
{
    pthread_mutex_lock(&g_run_lock);
    if (g_run != NULL && !g_run->finished)
        g_run->stop = 1;
    pthread_mutex_unlock(&g_run_lock);
}

void run_wait(void)
{
    run_t *r;
    pthread_mutex_lock(&g_run_lock);
    r = g_run;
    pthread_mutex_unlock(&g_run_lock);
    if (r == NULL)
        return;
    if (r->thread_started)
        pthread_join(r->thread, NULL);
    pthread_mutex_lock(&g_run_lock);
    g_run = NULL;
    pthread_mutex_unlock(&g_run_lock);
    run_free(r);
}

int run_is_active(void)
{
    int active;
    pthread_mutex_lock(&g_run_lock);
    active = g_run != NULL && !g_run->finished;
    pthread_mutex_unlock(&g_run_lock);
    return active;
}

int run_is_current(const char *run_id)
{
    int cur;
    pthread_mutex_lock(&g_run_lock);
    cur = g_run != NULL && !g_run->finished && strcmp(g_run->run_id, run_id) == 0;
    pthread_mutex_unlock(&g_run_lock);
    return cur;
}

char *run_status_json(void)
{
    jbuf j;
    char *out;
    pthread_mutex_lock(&g_run_lock);
    jb_init(&j);
    jb_begin(&j);
    if (g_run != NULL && !g_run->finished) {
        jb_kstr(&j, "state", g_run->stop || g_run->ending ? "stopping" : "running");
        jb_kstr(&j, "run_id", g_run->run_id);
        jb_kuint(&j, "elapsed_ms", rel_ns(g_run, keel_mono_ns()) / 1000000u);
        jb_kuint(&j, "components", g_run->nkids);
        jb_kuint(&j, "rings", __atomic_load_n(&g_run->nrings, __ATOMIC_ACQUIRE));
    } else {
        jb_kstr(&j, "state", g_agent.contracts && g_agent.scenario ? "ready" : "idle");
    }
    jb_kuint(&j, "contracts", g_agent.contracts ? keel_contracts_service_count(g_agent.contracts) : 0);
    if (g_agent.scenario != NULL)
        jb_kstr(&j, "scenario", g_agent.scenario->name);
    else
        jb_knull(&j, "scenario");
    jb_kuint(&j, "uptime_s", (keel_mono_ns() - g_agent.start_ns) / 1000000000u);
    jb_end(&j);
    pthread_mutex_unlock(&g_run_lock);
    out = j.oom ? NULL : j.buf;
    if (out == NULL)
        jb_free(&j);
    return out;
}

int run_register(const keel_reg_msg *msg_in)
{
    keel_reg_msg msg = *msg_in;
    run_t *r;
    int status = 0, fd;
    void *p;
    uint32_t n;
    run_proc *proc;
    keel_fault_table *t = g_agent.faults;

    msg.comp[sizeof msg.comp - 1] = '\0';
    msg.ring_name[sizeof msg.ring_name - 1] = '\0';
    if (msg.version != KEEL_REG_VERSION || msg.ring_bytes != KEEL_RING_BYTES)
        return EPROTO;                       /* shim built from a different keel_ring.h */
    if (strncmp(msg.ring_name, "/keel_ring_", 11) != 0)
        return EINVAL;

    pthread_mutex_lock(&g_run_lock);
    r = g_run;
    if (r == NULL || !r->launched || r->ending || r->finished) {
        pthread_mutex_unlock(&g_run_lock);
        return ENOTCONN;                     /* not part of a run: shim stays pass-through */
    }
    pthread_mutex_lock(&r->lock);
    n = __atomic_load_n(&r->nrings, __ATOMIC_ACQUIRE);
    if (n >= RUN_MAX_RINGS) {
        status = ENOSPC;
        goto out;
    }
    fd = shm_open(msg.ring_name, O_RDWR, 0);
    if (fd == -1) {
        status = errno;
        goto out;
    }
    p = mmap(NULL, KEEL_RING_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        status = errno;
        goto out;
    }
    if (!keel_ring_valid((const keel_ring *)p) || ((const keel_ring *)p)->pid != msg.pid) {
        munmap(p, KEEL_RING_BYTES);
        status = EINVAL;
        goto out;
    }
    /* The mapping keeps the object alive; unlinking now means nothing can leak. */
    shm_unlink(msg.ring_name);

    r->rings[n].ring = (keel_ring *)p;
    r->rings[n].pid = msg.pid;
    r->rings[n].heap = 0;
    r->rings[n].overflow_seen = 0;
    agent_strlcpy(r->rings[n].comp, msg.comp, sizeof r->rings[n].comp);
    __atomic_store_n(&r->nrings, n + 1, __ATOMIC_RELEASE);

    proc = proc_add(r, msg.pid, msg.comp);
    if (proc != NULL)
        proc->observed = 1;

    /* Publish the pid before replying so servers stop double-recording it. */
    n = __atomic_load_n(&t->observed_count, __ATOMIC_ACQUIRE);
    if (n < KEEL_OBSERVED_MAX) {
        __atomic_store_n(&t->observed_pids[n], msg.pid, __ATOMIC_RELAXED);
        __atomic_store_n(&t->observed_count, n + 1, __ATOMIC_RELEASE);
    }
    run_log(r, "info", "observing %s (pid %d) through libkeel-shim", msg.comp, (int)msg.pid);
out:
    pthread_mutex_unlock(&r->lock);
    pthread_mutex_unlock(&g_run_lock);
    return status;
}
