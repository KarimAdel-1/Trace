/*
 * trc_shim.c - libtrace-shim.so, LD_PRELOADed into unmodified QNX components.
 *
 * Interposes the QNX message-passing API with dlsym(RTLD_NEXT, ...) and records every
 * message on a Trace-tracked connection into a per-process shared-memory ring
 * (/trc_ring_<pid>, common/trc_ring.h) that trace-agent drains. It also applies faults
 * armed by the agent (/trc_faults) in the *sender*, before the kernel sees the message.
 *
 * What is tracked
 *  - Client side: connections opened with name_open(). Every MsgSend* on such a coid
 *    produces SEND + REPLY (or ERROR) records with CLOCK_MONOTONIC timestamps, the
 *    sender's pid/tid and *current* priority (the one the kernel transmits and the
 *    server inherits). MsgSendPulse* produces PULSE records. Other coids (files,
 *    resource managers reached through libc) are passed straight through.
 *  - Server side: channels created with name_attach(). Before each MsgReply* the shim
 *    records the exact reply length (the client cannot know it), and when the client is
 *    NOT itself observed it also records the full exchange from the server's view, so
 *    traffic from unmodified or statically linked clients is still checked.
 *
 * Safety rules (a shim must never break its host process)
 *  - Inactive unless TRACE_COMP is set, the agent's fault table exists and the agent
 *    accepts our registration; otherwise every wrapper is a transparent pass-through.
 *  - A per-thread guard makes wrappers re-entrant-safe: calls made by the shim itself
 *    (or by libc while inside a wrapper, e.g. name_open's _IO_CONNECT) pass through.
 *  - Recording never blocks: a full ring drops the record and counts the overflow.
 *  - errno and return values seen by the application are exactly the real call's
 *    (except for an armed drop fault, which reports ETIMEDOUT by design).
 *  - After fork() the child goes pass-through; an exec'd child re-initialises itself.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "trc_ring.h"

#define TRC_EXPORT __attribute__((visibility("default")))

#define SHIM_COID_MAX          64
#define SHIM_CHID_MAX          16
#define SHIM_TRACK_MAX         128
#define SHIM_CORRUPT_MAX       (1024u * 1024u)   /* largest message we will copy to corrupt */
#define SHIM_DUP_REPLY_MAX     (64u * 1024u)
#define SHIM_REG_TIMEOUT_NS    500000000ull      /* registration must not hang a component */

/* ------------------------------------------------------------------ global state */

enum { SHIM_UNINIT = 0, SHIM_ACTIVE = 1, SHIM_PASSTHROUGH = 2 };

static struct {
    int               state;
    int32_t           pid;
    char              comp[TRC_NAME_MAX];
    trc_ring        *ring;
    trc_fault_table *faults;
    uint32_t          corr_next;
    int               debug;
} g;

/* C11 thread_local, as the QNX 8.0 System Architecture guide recommends over __thread. */
static _Thread_local int t_guard;  /* >0 while this thread is inside a wrapper */

typedef struct {
    int     key;                   /* coid + 1; 0 = free (atomic) */
    int32_t server_pid;
    char    service[TRC_SERVICE_MAX];
} shim_conn;

typedef struct {
    int  key;                      /* chid + 1; 0 = free (atomic) */
    char service[TRC_SERVICE_MAX];
} shim_chan;

typedef struct {
    rcvid_t  rcvid;                /* 0 = free */
    int32_t  pid, tid, prio;
    uint64_t corr;
    int      full;                 /* record the whole exchange server-side */
    int      chan;                 /* index into g_chans */
} shim_track;

static shim_conn       g_conns[SHIM_COID_MAX];
static int             g_nconns;           /* number of used slots (atomic) */
static shim_chan       g_chans[SHIM_CHID_MAX];
static shim_track      g_track[SHIM_TRACK_MAX];
static pthread_mutex_t g_table_lock = PTHREAD_MUTEX_INITIALIZER;

static void shim_debug(const char *fmt, ...)
{
    char line[256];
    va_list ap;
    int n;
    if (!g.debug)
        return;
    n = snprintf(line, sizeof line, "trace-shim[%d %s]: ", (int)g.pid, g.comp);
    va_start(ap, fmt);
    if (n > 0 && (size_t)n < sizeof line)
        vsnprintf(line + n, sizeof line - (size_t)n, fmt, ap);
    va_end(ap);
    n = (int)strlen(line);
    if ((size_t)n < sizeof line - 1) {
        line[n++] = '\n';
        line[n] = '\0';
    }
    (void)!write(STDERR_FILENO, line, (size_t)n);
}

static inline int shim_active(void)
{
    return g.state == SHIM_ACTIVE && t_guard == 0;
}

/* ------------------------------------------------------------------ real symbols
 *
 * Two build modes share this file:
 *  - default: libtrace-shim.so. Wrappers carry the real QNX names and are interposed with
 *    LD_PRELOAD; the real functions are found with dlsym(RTLD_NEXT, ...), lazily, so a
 *    wrapper called from another library's constructor still works.
 *  - TRC_PROBE_STATIC: libtrace-probe.a, for statically linked components that
 *    LD_PRELOAD cannot reach. Wrappers are named trc_probe_<fn>; the component includes
 *    shim/trc_probe.h, which redirects its calls to them, and the real functions are
 *    called directly.
 */
#ifdef TRC_PROBE_STATIC
#define SHIM_NAME(fn)  trc_probe_##fn
#define REAL_PTR(fn)   ((void *)&fn)
#else
#define SHIM_NAME(fn)  fn

static void *resolve(void **slot, const char *name)
{
    void *p = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (p == NULL) {
        p = dlsym(RTLD_NEXT, name);
        __atomic_store_n(slot, p, __ATOMIC_RELEASE);
    }
    return p;
}

#define REAL_PTR(fn)   resolve(&real_##fn, #fn)
#endif

#define REAL_FN(type, fn) ((type)REAL_PTR(fn))

typedef long    (*send_bb_fn)(int, const void *, size_t, void *, size_t);
typedef long    (*send_vv_fn)(int, const iov_t *, size_t, const iov_t *, size_t);
typedef long    (*send_bv_fn)(int, const void *, size_t, const iov_t *, size_t);
typedef long    (*send_vb_fn)(int, const iov_t *, size_t, void *, size_t);
typedef int     (*pulse_fn)(int, int, int, long);   /* 8.0: value is long */
typedef rcvid_t (*recv_fn)(int, void *, size_t, struct _msg_info *);
typedef rcvid_t (*recvv_fn)(int, const iov_t *, size_t, struct _msg_info *);
typedef int     (*recvpulse_fn)(int, void *, size_t, struct _msg_info *);
typedef int     (*reply_fn)(rcvid_t, long, const void *, size_t);
typedef int     (*replyv_fn)(rcvid_t, long, const iov_t *, size_t);
typedef int     (*error_fn)(rcvid_t, int);
typedef name_attach_t *(*nattach_fn)(dispatch_t *, const char *, unsigned);
typedef int     (*ndetach_fn)(name_attach_t *, unsigned);
typedef int     (*nopen_fn)(const char *, int);
typedef int     (*int_fn)(int);

/* The 16 MsgSend flavours: family (send/reply buffer vs iov) x nocancel x _r. */
enum { FAM_BB = 0, FAM_VV = 1, FAM_BV = 2, FAM_VB = 3 };
#ifdef TRC_PROBE_STATIC
static void *const send_fns[16] = {
    (void *)MsgSend,   (void *)MsgSend_r,   (void *)MsgSendnc,   (void *)MsgSendnc_r,
    (void *)MsgSendv,  (void *)MsgSendv_r,  (void *)MsgSendvnc,  (void *)MsgSendvnc_r,
    (void *)MsgSendsv, (void *)MsgSendsv_r, (void *)MsgSendsvnc, (void *)MsgSendsvnc_r,
    (void *)MsgSendvs, (void *)MsgSendvs_r, (void *)MsgSendvsnc, (void *)MsgSendvsnc_r,
};
#define SEND_PTR(i) (send_fns[i])
#else
static void *real_send[16];
static const char *const send_names[16] = {
    "MsgSend",   "MsgSend_r",   "MsgSendnc",   "MsgSendnc_r",
    "MsgSendv",  "MsgSendv_r",  "MsgSendvnc",  "MsgSendvnc_r",
    "MsgSendsv", "MsgSendsv_r", "MsgSendsvnc", "MsgSendsvnc_r",
    "MsgSendvs", "MsgSendvs_r", "MsgSendvsnc", "MsgSendvsnc_r",
};
#define SEND_PTR(i) resolve(&real_send[i], send_names[i])

static void *real_MsgSendPulse, *real_MsgSendPulse_r;
static void *real_MsgReceive, *real_MsgReceive_r, *real_MsgReceivev, *real_MsgReceivev_r;
static void *real_MsgReceivePulse, *real_MsgReceivePulse_r;
static void *real_MsgReply, *real_MsgReply_r, *real_MsgReplyv, *real_MsgReplyv_r;
static void *real_MsgError, *real_MsgError_r;
static void *real_name_attach, *real_name_detach, *real_name_open, *real_name_close;
static void *real_ConnectDetach, *real_close;
#endif

/* ------------------------------------------------------------------ small helpers */

static int32_t current_tid(void)
{
    return (int32_t)(intptr_t)pthread_self();   /* QNX: pthread_t is the thread id */
}

/* The priority this thread runs at right now, which is what MsgSend transmits. */
static int32_t current_prio(void)
{
    struct sched_param sp;
    int policy;
    if (pthread_getschedparam(pthread_self(), &policy, &sp) != 0)
        return -1;
#if defined(__QNX__) && !defined(TRC_COMPAT_SYNTAX_ONLY)
    return (int32_t)sp.sched_curpriority;
#else
    return (int32_t)sp.sched_priority;
#endif
}

static uint64_t next_corr(void)
{
    uint32_t c = __atomic_add_fetch(&g.corr_next, 1, __ATOMIC_RELAXED);
    if (c == 0)                                   /* 0 is never a valid corr */
        c = __atomic_add_fetch(&g.corr_next, 1, __ATOMIC_RELAXED);
    return c;
}

static size_t iov_total(const iov_t *iov, size_t parts)
{
    size_t i, t = 0;
    for (i = 0; i < parts; i++)
        t += iov[i].iov_len;
    return t;
}

static size_t iov_gather(const iov_t *iov, size_t parts, void *dst, size_t cap)
{
    size_t i, n = 0;
    for (i = 0; i < parts && n < cap; i++) {
        size_t len = iov[i].iov_len;
        if (len > cap - n)
            len = cap - n;
        if (len > 0 && iov[i].iov_base != NULL)
            memcpy((unsigned char *)dst + n, iov[i].iov_base, len);
        n += len;
    }
    return n;
}

static void copy_str(char *dst, const char *src, size_t cap)
{
    size_t n = src != NULL ? strlen(src) : 0;
    if (n >= cap)
        n = cap - 1;
    if (n > 0)
        memcpy(dst, src, n);
    dst[n] = '\0';
}

/* ------------------------------------------------------------------ connection tables */

static const shim_conn *conn_find(int coid)
{
    int i, key = coid + 1;
    if (coid < 0 || __atomic_load_n(&g_nconns, __ATOMIC_ACQUIRE) == 0)
        return NULL;
    for (i = 0; i < SHIM_COID_MAX; i++)
        if (__atomic_load_n(&g_conns[i].key, __ATOMIC_ACQUIRE) == key)
            return &g_conns[i];
    return NULL;
}

static void conn_add(int coid, const char *service, int32_t server_pid)
{
    int i, slot = -1;
    pthread_mutex_lock(&g_table_lock);
    for (i = 0; i < SHIM_COID_MAX; i++) {
        int k = __atomic_load_n(&g_conns[i].key, __ATOMIC_RELAXED);
        if (k == coid + 1) {             /* stale entry for a reused coid: overwrite */
            slot = i;
            break;
        }
        if (k == 0 && slot < 0)
            slot = i;
    }
    if (slot >= 0) {
        /* Exchange, not load+store: conn_remove() runs without the lock. */
        int was_free = __atomic_exchange_n(&g_conns[slot].key, 0, __ATOMIC_ACQ_REL) == 0;
        copy_str(g_conns[slot].service, service, sizeof g_conns[slot].service);
        g_conns[slot].server_pid = server_pid;
        __atomic_store_n(&g_conns[slot].key, coid + 1, __ATOMIC_RELEASE);
        if (was_free)
            __atomic_add_fetch(&g_nconns, 1, __ATOMIC_RELEASE);
    } else {
        shim_debug("connection table full; %s not observed", service);
    }
    pthread_mutex_unlock(&g_table_lock);
}

/* Lock-free on purpose: it runs from close()/ConnectDetach()/name_close(), which may be
 * called from a signal handler or from a fork() child whose copy of g_table_lock was held
 * by another thread at fork time. Taking the mutex there could deadlock the component. */
static void conn_remove(int coid)
{
    int i, key = coid + 1;
    if (coid < 0 || __atomic_load_n(&g_nconns, __ATOMIC_ACQUIRE) == 0)
        return;
    for (i = 0; i < SHIM_COID_MAX; i++) {
        int k = key;
        if (__atomic_compare_exchange_n(&g_conns[i].key, &k, 0, 0, __ATOMIC_ACQ_REL,
                                        __ATOMIC_RELAXED))
            __atomic_sub_fetch(&g_nconns, 1, __ATOMIC_RELEASE);
    }
}

static int chan_find(int chid)
{
    int i;
    for (i = 0; i < SHIM_CHID_MAX; i++)
        if (__atomic_load_n(&g_chans[i].key, __ATOMIC_ACQUIRE) == chid + 1)
            return i;
    return -1;
}

static void chan_add(int chid, const char *service)
{
    int i;
    pthread_mutex_lock(&g_table_lock);
    for (i = 0; i < SHIM_CHID_MAX; i++)
        if (__atomic_load_n(&g_chans[i].key, __ATOMIC_RELAXED) == 0) {
            copy_str(g_chans[i].service, service, sizeof g_chans[i].service);
            __atomic_store_n(&g_chans[i].key, chid + 1, __ATOMIC_RELEASE);
            break;
        }
    pthread_mutex_unlock(&g_table_lock);
    if (i == SHIM_CHID_MAX)
        shim_debug("channel table full; %s not observed server-side", service);
}

static void chan_remove(int chid)
{
    int i;
    pthread_mutex_lock(&g_table_lock);
    for (i = 0; i < SHIM_CHID_MAX; i++)
        if (__atomic_load_n(&g_chans[i].key, __ATOMIC_RELAXED) == chid + 1)
            __atomic_store_n(&g_chans[i].key, 0, __ATOMIC_RELEASE);
    for (i = 0; i < SHIM_TRACK_MAX; i++)
        if (g_track[i].rcvid != 0 && g_chans[g_track[i].chan].key == 0)
            g_track[i].rcvid = 0;
    pthread_mutex_unlock(&g_table_lock);
}

static void track_put(const shim_track *t)
{
    int i;
    pthread_mutex_lock(&g_table_lock);
    for (i = 0; i < SHIM_TRACK_MAX; i++)
        if (g_track[i].rcvid == 0 || g_track[i].rcvid == t->rcvid) {
            g_track[i] = *t;
            break;
        }
    pthread_mutex_unlock(&g_table_lock);
}

static int track_take(rcvid_t rcvid, shim_track *out)
{
    int i, found = 0;
    pthread_mutex_lock(&g_table_lock);
    for (i = 0; i < SHIM_TRACK_MAX; i++)
        if (g_track[i].rcvid == rcvid) {
            *out = g_track[i];
            g_track[i].rcvid = 0;
            found = 1;
            break;
        }
    pthread_mutex_unlock(&g_table_lock);
    return found;
}

/* ------------------------------------------------------------------ ring records */

static trc_ring_record *rec_begin(uint32_t kind, uint64_t *pos)
{
    trc_ring_record *r = trc_ring_reserve(g.ring, pos);
    if (r == NULL)
        return NULL;
    memset(r, 0, offsetof(trc_ring_record, payload));
    r->kind = kind;
    r->src.pid = -1;
    r->src.tid = -1;
    r->src.prio = -1;
    r->dst.pid = -1;
    r->dst.tid = -1;
    r->dst.prio = -1;
    return r;
}

static void set_self(trc_ring_endpoint *e, int32_t prio)
{
    copy_str(e->comp, g.comp, sizeof e->comp);
    e->pid = g.pid;
    e->tid = current_tid();
    e->prio = prio;
}

/* Capture up to TRC_RING_PAYLOAD_MAX bytes from either a buffer or an iov. */
static void rec_payload(trc_ring_record *r, int is_iov, const void *buf, const iov_t *iov,
                        size_t parts, size_t total)
{
    size_t cap = total < TRC_RING_PAYLOAD_MAX ? total : TRC_RING_PAYLOAD_MAX;
    size_t n = 0;
    if (is_iov)
        n = iov_gather(iov, parts, r->payload, cap);
    else if (buf != NULL && cap > 0) {
        memcpy(r->payload, buf, cap);
        n = cap;
    }
    r->size = (uint32_t)(total > UINT32_MAX ? UINT32_MAX : total);
    r->captured = (uint32_t)n;
    if (total > TRC_RING_PAYLOAD_MAX)
        r->flags |= TRC_REC_F_TRUNCATED;
}

static void emit_fault_records(const trc_fault_plan *plan, const char *service, uint64_t corr,
                               uint64_t t)
{
    int i;
    for (i = 0; i < plan->napplied; i++) {
        uint64_t pos;
        trc_ring_record *r = rec_begin(TRC_REC_FAULT, &pos);
        if (r == NULL)
            return;
        r->t_mono_ns = t;
        r->corr = corr;
        r->aux = plan->applied[i];
        copy_str(r->service, service, sizeof r->service);
        set_self(&r->src, -1);
        trc_ring_commit(g.ring, pos);
    }
}

/* ------------------------------------------------------------------ client: MsgSend* */

typedef struct {
    int          coid;
    int          s_iov, r_iov, nc, conv_r;
    const void  *smsg;  size_t sbytes;
    const iov_t *siov;  size_t sparts;
    void        *rmsg;  size_t rbytes;
    const iov_t *riov;  size_t rparts;
} send_call;

static long call_real_send(const send_call *c)
{
    int fam = c->s_iov ? (c->r_iov ? FAM_VV : FAM_VB) : (c->r_iov ? FAM_BV : FAM_BB);
    int idx = fam * 4 + c->nc * 2 + c->conv_r;
    void *fn = SEND_PTR(idx);

    if (fn == NULL) {
        if (c->conv_r)
            return -ENOSYS;
        errno = ENOSYS;
        return -1;
    }
    switch (fam) {
    case FAM_BB: return ((send_bb_fn)fn)(c->coid, c->smsg, c->sbytes, c->rmsg, c->rbytes);
    case FAM_VV: return ((send_vv_fn)fn)(c->coid, c->siov, c->sparts, c->riov, c->rparts);
    case FAM_BV: return ((send_bv_fn)fn)(c->coid, c->smsg, c->sbytes, c->riov, c->rparts);
    default:     return ((send_vb_fn)fn)(c->coid, c->siov, c->sparts, c->rmsg, c->rbytes);
    }
}

static int send_failed(const send_call *c, long rc)
{
    return c->conv_r ? rc < 0 : rc == -1;
}

static void record_send(const send_call *c, const shim_conn *cn, uint64_t corr, uint64_t t,
                        size_t total, int32_t prio)
{
    uint64_t pos;
    trc_ring_record *r = rec_begin(TRC_REC_SEND, &pos);
    if (r == NULL)
        return;
    r->t_mono_ns = t;
    r->corr = corr;
    copy_str(r->service, cn->service, sizeof r->service);
    set_self(&r->src, prio);
    r->dst.pid = cn->server_pid;
    rec_payload(r, c->s_iov, c->smsg, c->siov, c->sparts, total);
    trc_ring_commit(g.ring, pos);
}

static void record_result(const send_call *c, const shim_conn *cn, uint64_t corr, long rc,
                          int err)
{
    uint64_t pos;
    int failed = send_failed(c, rc);
    trc_ring_record *r = rec_begin(failed ? TRC_REC_ERROR : TRC_REC_REPLY, &pos);
    if (r == NULL)
        return;
    r->t_mono_ns = trc_mono_ns();
    r->corr = corr;
    copy_str(r->service, cn->service, sizeof r->service);
    set_self(&r->src, current_prio());
    r->dst.pid = cn->server_pid;
    if (failed) {
        r->status = c->conv_r ? (int32_t)rc : -(int32_t)err;
    } else {
        /* The client only knows its buffer size; the agent replaces `size` with the exact
         * length when the server's shim reported it (TRC_REC_REPLYLEN). */
        size_t cap = c->r_iov ? iov_total(c->riov, c->rparts) : c->rbytes;
        r->status = (int32_t)rc;
        rec_payload(r, c->r_iov, c->rmsg, c->riov, c->rparts, cap);
    }
    trc_ring_commit(g.ring, pos);
}

/* Send a second copy of the (possibly corrupted) request, replying into scratch memory. */
static void send_duplicate(const send_call *orig, const shim_conn *cn, size_t total)
{
    send_call d = *orig;
    size_t rcap = orig->r_iov ? iov_total(orig->riov, orig->rparts) : orig->rbytes;
    void *scratch;
    uint64_t corr = next_corr();
    long rc;

    if (rcap > SHIM_DUP_REPLY_MAX)
        rcap = SHIM_DUP_REPLY_MAX;
    scratch = malloc(rcap > 0 ? rcap : 1);
    if (scratch == NULL)
        return;
    d.r_iov = 0;
    d.rmsg = scratch;
    d.rbytes = rcap;
    record_send(&d, cn, corr, trc_mono_ns(), total, current_prio());
    rc = call_real_send(&d);
    record_result(&d, cn, corr, rc, errno);
    free(scratch);
}

static long traced_send(send_call *c, const shim_conn *cn)
{
    uint64_t t0 = trc_mono_ns();
    int32_t prio = current_prio();
    size_t total = c->s_iov ? iov_total(c->siov, c->sparts) : c->sbytes;
    unsigned char head[TRC_TYPE_HEAD] = { 0 };
    uint32_t type_at = trc_faults_type_at(g.faults, cn->service);
    size_t nhead = 0;
    trc_fault_plan plan;
    unsigned char *linear = NULL;
    uint64_t corr = next_corr();
    send_call sc = *c;
    long rc;
    int err, i;

    if (c->s_iov)
        nhead = iov_gather(c->siov, c->sparts, head, sizeof head);
    else if (c->smsg != NULL) {
        nhead = c->sbytes < sizeof head ? c->sbytes : sizeof head;
        memcpy(head, c->smsg, nhead);
    }

    trc_faults_plan(g.faults, cn->service, 0,
                    nhead >= (size_t)type_at + 2 ? trc_read_u16le(head + type_at) : 0, t0, &plan);
    if (plan.napplied > 0)
        emit_fault_records(&plan, cn->service, corr, t0);

    if (plan.ncorrupt > 0 && total > 0 && total <= SHIM_CORRUPT_MAX) {
        linear = (unsigned char *)malloc(total);
        if (linear != NULL) {
            if (c->s_iov)
                iov_gather(c->siov, c->sparts, linear, total);
            else
                memcpy(linear, c->smsg, total);
            for (i = 0; i < plan.ncorrupt; i++)
                trc_fault_corrupt(&g.faults->faults[plan.corrupt[i]], linear, total);
            sc.s_iov = 0;
            sc.smsg = linear;
            sc.sbytes = total;
        }
    }

    /* Re-stamp after the bookkeeping above (SchedGet for the priority, fault evaluation,
     * the corrupt copy) so the shim's own cost is not charged to the server's latency.
     * The SEND timestamp is still taken before any injected delay: the contract deadline
     * runs from the moment the application called MsgSend. */
    t0 = trc_mono_ns();
    record_send(&sc, cn, corr, t0, total, prio);

    if (plan.delay_ns > 0)
        trc_sleep_until(t0 + plan.delay_ns);

    if (plan.drop) {
        uint64_t pos;
        trc_ring_record *r = rec_begin(TRC_REC_ERROR, &pos);
        if (r != NULL) {
            r->t_mono_ns = trc_mono_ns();
            r->corr = corr;
            r->status = -ETIMEDOUT;
            copy_str(r->service, cn->service, sizeof r->service);
            set_self(&r->src, prio);
            r->dst.pid = cn->server_pid;
            trc_ring_commit(g.ring, pos);
        }
        free(linear);
        if (c->conv_r)
            return -ETIMEDOUT;
        errno = ETIMEDOUT;
        return -1;
    }

    rc = call_real_send(&sc);
    err = errno;
    record_result(&sc, cn, corr, rc, err);

    if (plan.duplicate)
        send_duplicate(&sc, cn, total);

    free(linear);
    errno = err;
    return rc;
}

static long shim_send(send_call *c)
{
    const shim_conn *cn;
    long rc;
    if (!shim_active() || (cn = conn_find(c->coid)) == NULL)
        return call_real_send(c);
    t_guard++;
    rc = traced_send(c, cn);
    t_guard--;
    return rc;
}

#define SEND_BB(name, nc_, r_)                                                         \
    TRC_EXPORT long SHIM_NAME(name)(int coid, const void *smsg, size_t sbytes, void *rmsg,         \
                          size_t rbytes)                                                \
    {                                                                                   \
        send_call c;                                                                    \
        memset(&c, 0, sizeof c);                                                        \
        c.coid = coid; c.nc = nc_; c.conv_r = r_;                                       \
        c.smsg = smsg; c.sbytes = sbytes; c.rmsg = rmsg; c.rbytes = rbytes;             \
        return shim_send(&c);                                                           \
    }
#define SEND_VV(name, nc_, r_)                                                         \
    TRC_EXPORT long SHIM_NAME(name)(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, \
                          size_t rparts)                                                \
    {                                                                                   \
        send_call c;                                                                    \
        memset(&c, 0, sizeof c);                                                        \
        c.coid = coid; c.nc = nc_; c.conv_r = r_; c.s_iov = 1; c.r_iov = 1;             \
        c.siov = siov; c.sparts = sparts; c.riov = riov; c.rparts = rparts;             \
        return shim_send(&c);                                                           \
    }
#define SEND_BV(name, nc_, r_)                                                         \
    TRC_EXPORT long SHIM_NAME(name)(int coid, const void *smsg, size_t sbytes, const iov_t *riov,  \
                          size_t rparts)                                                \
    {                                                                                   \
        send_call c;                                                                    \
        memset(&c, 0, sizeof c);                                                        \
        c.coid = coid; c.nc = nc_; c.conv_r = r_; c.r_iov = 1;                          \
        c.smsg = smsg; c.sbytes = sbytes; c.riov = riov; c.rparts = rparts;             \
        return shim_send(&c);                                                           \
    }
#define SEND_VB(name, nc_, r_)                                                         \
    TRC_EXPORT long SHIM_NAME(name)(int coid, const iov_t *siov, size_t sparts, void *rmsg,        \
                          size_t rbytes)                                                \
    {                                                                                   \
        send_call c;                                                                    \
        memset(&c, 0, sizeof c);                                                        \
        c.coid = coid; c.nc = nc_; c.conv_r = r_; c.s_iov = 1;                          \
        c.siov = siov; c.sparts = sparts; c.rmsg = rmsg; c.rbytes = rbytes;             \
        return shim_send(&c);                                                           \
    }

SEND_BB(MsgSend, 0, 0)
SEND_BB(MsgSend_r, 0, 1)
SEND_BB(MsgSendnc, 1, 0)
SEND_BB(MsgSendnc_r, 1, 1)
SEND_VV(MsgSendv, 0, 0)
SEND_VV(MsgSendv_r, 0, 1)
SEND_VV(MsgSendvnc, 1, 0)
SEND_VV(MsgSendvnc_r, 1, 1)
SEND_BV(MsgSendsv, 0, 0)
SEND_BV(MsgSendsv_r, 0, 1)
SEND_BV(MsgSendsvnc, 1, 0)
SEND_BV(MsgSendsvnc_r, 1, 1)
SEND_VB(MsgSendvs, 0, 0)
SEND_VB(MsgSendvs_r, 0, 1)
SEND_VB(MsgSendvsnc, 1, 0)
SEND_VB(MsgSendvsnc_r, 1, 1)

/* ------------------------------------------------------------------ client: pulses */

static int call_real_pulse(int conv_r, int coid, int priority, int code, long value)
{
    void *fn = conv_r ? REAL_PTR(MsgSendPulse_r)
                      : REAL_PTR(MsgSendPulse);
    if (fn == NULL) {
        if (conv_r)
            return -ENOSYS;
        errno = ENOSYS;
        return -1;
    }
    return ((pulse_fn)fn)(coid, priority, code, value);
}

static void record_pulse_sent(const shim_conn *cn, int priority, int code, long value)
{
    uint64_t pos;
    trc_ring_record *r = rec_begin(TRC_REC_PULSE, &pos);
    if (r == NULL)
        return;
    r->t_mono_ns = trc_mono_ns();
    copy_str(r->service, cn->service, sizeof r->service);
    set_self(&r->src, priority >= 0 ? priority : current_prio());
    r->dst.pid = cn->server_pid;
    r->pulse_code = code;
    r->pulse_value = (int32_t)value;            /* ring keeps the low 32 bits */
    trc_ring_commit(g.ring, pos);
}

static int shim_pulse(int conv_r, int coid, int priority, int code, long value)
{
    const shim_conn *cn;
    trc_fault_plan plan;
    uint64_t t0, corr;
    int rc, err, i;

    if (!shim_active() || (cn = conn_find(coid)) == NULL)
        return call_real_pulse(conv_r, coid, priority, code, value);

    t_guard++;
    t0 = trc_mono_ns();
    corr = next_corr();
    trc_faults_plan(g.faults, cn->service, 1, (uint32_t)code, t0, &plan);
    if (plan.napplied > 0)
        emit_fault_records(&plan, cn->service, corr, t0);
    for (i = 0; i < plan.ncorrupt; i++)
        value = (long)g.faults->faults[plan.corrupt[i]].value_i;  /* corrupt the pulse value */
    if (plan.delay_ns > 0)
        trc_sleep_until(t0 + plan.delay_ns);
    if (plan.drop) {
        /* A lost pulse is silent for the sender, exactly like a real lost event. */
        t_guard--;
        return conv_r ? EOK : 0;
    }
    rc = call_real_pulse(conv_r, coid, priority, code, value);
    err = errno;
    if (conv_r ? rc == EOK : rc != -1) {
        record_pulse_sent(cn, priority, code, value);
        if (plan.duplicate && call_real_pulse(conv_r, coid, priority, code, value) ==
                              (conv_r ? EOK : 0))
            record_pulse_sent(cn, priority, code, value);
    }
    t_guard--;
    errno = err;
    return rc;
}

TRC_EXPORT int SHIM_NAME(MsgSendPulse)(int coid, int priority, int code, long value)
{
    return shim_pulse(0, coid, priority, code, value);
}

TRC_EXPORT int SHIM_NAME(MsgSendPulse_r)(int coid, int priority, int code, long value)
{
    return shim_pulse(1, coid, priority, code, value);
}

/* ------------------------------------------------------------------ server: receive */

/* Called after a successful receive on a channel we know. `msg` points at (a copy of)
 * the first bytes received, `bytes` how many are valid there. */
static void after_receive(int ch, rcvid_t rcvid, const unsigned char *msg, size_t bytes,
                          struct _msg_info *info)
{
    uint64_t now = trc_mono_ns();

    if (rcvid == 0) {
        struct _pulse p;
        struct _client_info ci;
        int32_t sender = -1;
        uint64_t pos;
        trc_ring_record *r;

        if (bytes < sizeof p)
            return;
        memcpy(&p, msg, sizeof p);
        if (p.code < _PULSE_CODE_MINAVAIL)          /* kernel/system pulse */
            return;
        if (ConnectClientInfo(p.scoid, &ci, 0) != -1)
            sender = ci.pid;
        /* An observed sender already recorded this pulse client-side. Pulses a process
         * sends itself (e.g. timer SIGEV_PULSEs) are only visible here. */
        if (sender > 0 && sender != g.pid && trc_faults_pid_observed(g.faults, sender))
            return;
        r = rec_begin(TRC_REC_PULSE, &pos);
        if (r == NULL)
            return;
        r->flags = TRC_REC_F_SERVER;
        r->t_mono_ns = now;
        copy_str(r->service, g_chans[ch].service, sizeof r->service);
        r->src.pid = sender;
        r->src.prio = current_prio();            /* the receiver now runs at pulse priority */
        set_self(&r->dst, -1);
        r->pulse_code = p.code;
        r->pulse_value = p.value.sival_int;
        trc_ring_commit(g.ring, pos);
        return;
    }

    if (rcvid > 0) {
        struct _msg_info mi;
        shim_track t;
        uint16_t type = bytes >= 2 ? trc_read_u16le(msg) : 0;

        if (type >= _IO_BASE && type <= _IO_MAX)
            return;                               /* _IO_CONNECT etc.: system traffic */
        if (info == NULL) {
            if (MsgInfo(rcvid, &mi) == -1)
                return;
            info = &mi;
        }
        memset(&t, 0, sizeof t);
        t.rcvid = rcvid;
        t.pid = (int32_t)info->pid;
        t.tid = (int32_t)info->tid;
        t.prio = (int32_t)info->priority;
        t.corr = next_corr();
        t.full = !trc_faults_pid_observed(g.faults, t.pid);
        t.chan = ch;
        track_put(&t);

        if (t.full) {
            uint64_t pos;
            size_t len = info->msglen > 0 ? (size_t)info->msglen : 0;
            trc_ring_record *r = rec_begin(TRC_REC_SEND, &pos);
            if (r == NULL)
                return;
            r->flags = TRC_REC_F_SERVER;
            r->t_mono_ns = now;
            r->corr = t.corr;
            copy_str(r->service, g_chans[ch].service, sizeof r->service);
            r->src.pid = t.pid;
            r->src.tid = t.tid;
            r->src.prio = t.prio;
            set_self(&r->dst, -1);
            rec_payload(r, 0, msg, NULL, 0, len < bytes ? len : bytes);
            r->size = (uint32_t)len;
            trc_ring_commit(g.ring, pos);
        }
    }
}

static rcvid_t shim_receive(int conv_r, int chid, void *msg, size_t bytes,
                            struct _msg_info *info)
{
    void *fn = conv_r ? REAL_PTR(MsgReceive_r)
                      : REAL_PTR(MsgReceive);
    rcvid_t rc;
    int err, ch;

    if (fn == NULL) {
        if (conv_r)
            return -ENOSYS;
        errno = ENOSYS;
        return -1;
    }
    rc = ((recv_fn)fn)(chid, msg, bytes, info);
    if (rc < 0 || !shim_active() || (ch = chan_find(chid)) < 0)
        return rc;
    err = errno;
    t_guard++;
    after_receive(ch, rc, (const unsigned char *)msg,
                  bytes < TRC_RING_PAYLOAD_MAX ? bytes : TRC_RING_PAYLOAD_MAX, info);
    t_guard--;
    errno = err;
    return rc;
}

static rcvid_t shim_receivev(int conv_r, int chid, const iov_t *riov, size_t rparts,
                             struct _msg_info *info)
{
    void *fn = conv_r ? REAL_PTR(MsgReceivev_r)
                      : REAL_PTR(MsgReceivev);
    unsigned char head[TRC_RING_PAYLOAD_MAX];
    rcvid_t rc;
    int err, ch;
    size_t n;

    if (fn == NULL) {
        if (conv_r)
            return -ENOSYS;
        errno = ENOSYS;
        return -1;
    }
    rc = ((recvv_fn)fn)(chid, riov, rparts, info);
    if (rc < 0 || !shim_active() || (ch = chan_find(chid)) < 0)
        return rc;
    err = errno;
    t_guard++;
    n = iov_gather(riov, rparts, head, sizeof head);
    after_receive(ch, rc, head, n, info);
    t_guard--;
    errno = err;
    return rc;
}

static int shim_receive_pulse(int conv_r, int chid, void *pulse, size_t bytes,
                              struct _msg_info *info)
{
    void *fn = conv_r ? REAL_PTR(MsgReceivePulse_r)
                      : REAL_PTR(MsgReceivePulse);
    int rc, err, ch;

    if (fn == NULL) {
        if (conv_r)
            return -ENOSYS;
        errno = ENOSYS;
        return -1;
    }
    rc = ((recvpulse_fn)fn)(chid, pulse, bytes, info);
    if (rc != 0 || !shim_active() || (ch = chan_find(chid)) < 0)
        return rc;
    err = errno;
    t_guard++;
    after_receive(ch, 0, (const unsigned char *)pulse, bytes, info);
    t_guard--;
    errno = err;
    return rc;
}

TRC_EXPORT rcvid_t SHIM_NAME(MsgReceive)(int chid, void *msg, size_t bytes, struct _msg_info *info)
{
    return shim_receive(0, chid, msg, bytes, info);
}

TRC_EXPORT rcvid_t SHIM_NAME(MsgReceive_r)(int chid, void *msg, size_t bytes, struct _msg_info *info)
{
    return shim_receive(1, chid, msg, bytes, info);
}

TRC_EXPORT rcvid_t SHIM_NAME(MsgReceivev)(int chid, const iov_t *riov, size_t rparts,
                                struct _msg_info *info)
{
    return shim_receivev(0, chid, riov, rparts, info);
}

TRC_EXPORT rcvid_t SHIM_NAME(MsgReceivev_r)(int chid, const iov_t *riov, size_t rparts,
                                  struct _msg_info *info)
{
    return shim_receivev(1, chid, riov, rparts, info);
}

TRC_EXPORT int SHIM_NAME(MsgReceivePulse)(int chid, void *pulse, size_t bytes, struct _msg_info *info)
{
    return shim_receive_pulse(0, chid, pulse, bytes, info);
}

TRC_EXPORT int SHIM_NAME(MsgReceivePulse_r)(int chid, void *pulse, size_t bytes, struct _msg_info *info)
{
    return shim_receive_pulse(1, chid, pulse, bytes, info);
}

/* ------------------------------------------------------------------ server: reply */

/* Runs BEFORE the real reply so the record is in the ring before the client can run. */
static void before_reply(rcvid_t rcvid, long status, int is_iov, const void *msg,
                         const iov_t *iov, size_t n, int is_error, int error)
{
    shim_track t;
    size_t len;
    uint64_t pos, now;
    trc_ring_record *r;

    if (!track_take(rcvid, &t))
        return;
    now = trc_mono_ns();
    len = is_error ? 0 : (is_iov ? iov_total(iov, n) : n);

    r = rec_begin(TRC_REC_REPLYLEN, &pos);
    if (r != NULL) {
        r->t_mono_ns = now;
        r->corr = t.corr;
        r->status = (int32_t)(len > INT32_MAX ? INT32_MAX : len);
        copy_str(r->service, g_chans[t.chan].service, sizeof r->service);
        r->src.pid = t.pid;
        r->src.tid = t.tid;
        set_self(&r->dst, -1);
        trc_ring_commit(g.ring, pos);
    }
    if (!t.full)
        return;

    r = rec_begin(is_error ? TRC_REC_ERROR : TRC_REC_REPLY, &pos);
    if (r == NULL)
        return;
    r->flags = TRC_REC_F_SERVER;
    r->t_mono_ns = now;
    r->corr = t.corr;
    copy_str(r->service, g_chans[t.chan].service, sizeof r->service);
    r->src.pid = t.pid;
    r->src.tid = t.tid;
    r->src.prio = t.prio;
    set_self(&r->dst, -1);
    if (is_error) {
        r->status = -error;
    } else {
        r->status = (int32_t)status;
        rec_payload(r, is_iov, msg, iov, n, len);
    }
    trc_ring_commit(g.ring, pos);
}

#define REPLY_PROLOGUE(is_iov_, msg_, iov_, n_, is_err_, err_)                     \
    do {                                                                          \
        if (shim_active()) {                                                      \
            int saved_ = errno;                                                   \
            t_guard++;                                                            \
            before_reply(rcvid, status, is_iov_, msg_, iov_, n_, is_err_, err_);  \
            t_guard--;                                                            \
            errno = saved_;                                                       \
        }                                                                         \
    } while (0)

static int missing_fn(int conv_r)
{
    if (conv_r)
        return -ENOSYS;
    errno = ENOSYS;
    return -1;
}

TRC_EXPORT int SHIM_NAME(MsgReply)(rcvid_t rcvid, long status, const void *msg, size_t bytes)
{
    reply_fn fn = REAL_FN(reply_fn, MsgReply);
    REPLY_PROLOGUE(0, msg, NULL, bytes, 0, 0);
    return fn ? fn(rcvid, status, msg, bytes) : missing_fn(0);
}

TRC_EXPORT int SHIM_NAME(MsgReply_r)(rcvid_t rcvid, long status, const void *msg, size_t bytes)
{
    reply_fn fn = REAL_FN(reply_fn, MsgReply_r);
    REPLY_PROLOGUE(0, msg, NULL, bytes, 0, 0);
    return fn ? fn(rcvid, status, msg, bytes) : missing_fn(1);
}

TRC_EXPORT int SHIM_NAME(MsgReplyv)(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts)
{
    replyv_fn fn = REAL_FN(replyv_fn, MsgReplyv);
    REPLY_PROLOGUE(1, NULL, riov, rparts, 0, 0);
    return fn ? fn(rcvid, status, riov, rparts) : missing_fn(0);
}

TRC_EXPORT int SHIM_NAME(MsgReplyv_r)(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts)
{
    replyv_fn fn = REAL_FN(replyv_fn, MsgReplyv_r);
    REPLY_PROLOGUE(1, NULL, riov, rparts, 0, 0);
    return fn ? fn(rcvid, status, riov, rparts) : missing_fn(1);
}

TRC_EXPORT int SHIM_NAME(MsgError)(rcvid_t rcvid, int error)
{
    error_fn fn = REAL_FN(error_fn, MsgError);
    long status = -1;
    REPLY_PROLOGUE(0, NULL, NULL, 0, 1, error);
    return fn ? fn(rcvid, error) : missing_fn(0);
}

TRC_EXPORT int SHIM_NAME(MsgError_r)(rcvid_t rcvid, int error)
{
    error_fn fn = REAL_FN(error_fn, MsgError_r);
    long status = -1;
    REPLY_PROLOGUE(0, NULL, NULL, 0, 1, error);
    return fn ? fn(rcvid, error) : missing_fn(1);
}

/* ------------------------------------------------------------------ names and connections */

TRC_EXPORT name_attach_t *SHIM_NAME(name_attach)(dispatch_t *dpp, const char *path, unsigned flags)
{
    nattach_fn fn = REAL_FN(nattach_fn, name_attach);
    name_attach_t *att;
    int err;

    if (fn == NULL) {
        errno = ENOSYS;
        return NULL;
    }
    t_guard++;
    att = fn(dpp, path, flags);
    err = errno;
    t_guard--;
    if (att != NULL && g.state == SHIM_ACTIVE && path != NULL) {
        chan_add(att->chid, path);
        shim_debug("serving %s on chid %d", path, att->chid);
    }
    errno = err;
    return att;
}

TRC_EXPORT int SHIM_NAME(name_detach)(name_attach_t *attach, unsigned flags)
{
    ndetach_fn fn = REAL_FN(ndetach_fn, name_detach);
    if (fn == NULL) {
        errno = ENOSYS;
        return -1;
    }
    if (attach != NULL && g.state == SHIM_ACTIVE)
        chan_remove(attach->chid);
    return fn(attach, flags);
}

TRC_EXPORT int SHIM_NAME(name_open)(const char *name, int flags)
{
    nopen_fn fn = REAL_FN(nopen_fn, name_open);
    int coid, err;

    if (fn == NULL) {
        errno = ENOSYS;
        return -1;
    }
    if (!shim_active())
        return fn(name, flags);
    t_guard++;                       /* libc sends _IO_CONNECT from inside name_open */
    coid = fn(name, flags);
    err = errno;
    if (coid != -1 && name != NULL) {
        struct _server_info si;
        int32_t server_pid = -1;
        if (ConnectServerInfo(0, coid, &si) == coid)
            server_pid = (int32_t)si.pid;
        conn_add(coid, name, server_pid);
        shim_debug("client of %s on coid %d (server pid %d)", name, coid, (int)server_pid);
    }
    t_guard--;
    errno = err;
    return coid;
}

TRC_EXPORT int SHIM_NAME(name_close)(int coid)
{
    int_fn fn = REAL_FN(int_fn, name_close);
    conn_remove(coid);
    if (fn == NULL) {
        errno = ENOSYS;
        return -1;
    }
    return fn(coid);
}

/* A coid opened by name_open() may also be released with ConnectDetach() or close();
 * forget it so a later, unrelated connection reusing the number is not traced. */
TRC_EXPORT int SHIM_NAME(ConnectDetach)(int coid)
{
    int_fn fn = REAL_FN(int_fn, ConnectDetach);
    conn_remove(coid);
    if (fn == NULL) {
        errno = ENOSYS;
        return -1;
    }
    return fn(coid);
}

TRC_EXPORT int SHIM_NAME(close)(int fd)
{
    int_fn fn = REAL_FN(int_fn, close);
    /* name_open() returns side-channel coids (_NTO_SIDE_CHANNEL and up); an ordinary file
     * descriptor can never be one we track, so the hot path does no table work at all. */
    if (fd >= (int)_NTO_SIDE_CHANNEL)
        conn_remove(fd);
    if (fn == NULL) {
        errno = ENOSYS;
        return -1;
    }
    return fn(fd);
}

/* ------------------------------------------------------------------ init / registration */

static int map_ring(void)
{
    char name[TRC_RING_NAME_MAX];
    int fd;
    void *p;

    snprintf(name, sizeof name, TRC_RING_NAME_FMT, (int)g.pid);
    shm_unlink(name);                            /* stale object from a recycled pid */
    fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (fd == -1) {
        shim_debug("shm_open(%s): %s", name, strerror(errno));
        return -1;
    }
    if (ftruncate(fd, (off_t)TRC_RING_BYTES) == -1) {
        shim_debug("ftruncate(%s): %s", name, strerror(errno));
        close(fd);
        shm_unlink(name);
        return -1;
    }
    p = mmap(NULL, TRC_RING_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        shim_debug("mmap(%s): %s", name, strerror(errno));
        shm_unlink(name);
        return -1;
    }
    g.ring = (trc_ring *)p;
    trc_ring_init(g.ring, g.pid, g.comp);
    return 0;
}

static int map_faults(void)
{
    int fd = shm_open(TRC_FAULTS_NAME, O_RDWR, 0);
    void *p;
    if (fd == -1)
        return -1;                               /* no agent on this machine */
    p = mmap(NULL, TRC_FAULTS_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED)
        return -1;
    if (!trc_faults_valid((const trc_fault_table *)p)) {
        munmap(p, TRC_FAULTS_BYTES);
        g.debug = 1;                             /* never record nothing without saying why */
        shim_debug("trace-agent and libtrace-shim.so are from different builds; "
                   "nothing is recorded. Rebuild and deploy both.");
        return -1;
    }
    g.faults = (trc_fault_table *)p;
    return 0;
}

static int register_with_agent(void)
{
    nopen_fn nopen = REAL_FN(nopen_fn, name_open);
    int_fn nclose = REAL_FN(int_fn, name_close);
    send_bb_fn send = (send_bb_fn)SEND_PTR(0);
    trc_reg_msg msg;
    trc_reg_reply reply;
    uint64_t timeout = SHIM_REG_TIMEOUT_NS;
    int coid;
    long rc;

    if (nopen == NULL || nclose == NULL || send == NULL)
        return -1;
    coid = nopen(TRC_AGENT_SERVICE, 0);
    if (coid == -1) {
        shim_debug("agent not found (%s): pass-through", strerror(errno));
        return -1;
    }
    memset(&msg, 0, sizeof msg);
    msg.type = TRC_MSG_REGISTER;
    msg.version = TRC_REG_VERSION;
    msg.pid = g.pid;
    msg.ring_bytes = (uint32_t)TRC_RING_BYTES;
    copy_str(msg.comp, g.comp, sizeof msg.comp);
    snprintf(msg.ring_name, sizeof msg.ring_name, TRC_RING_NAME_FMT, (int)g.pid);
    memset(&reply, 0, sizeof reply);

    /* Never let a wedged agent hang the component: bound the send+reply. */
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, NULL, &timeout, NULL);
    rc = send(coid, &msg, sizeof msg, &reply, sizeof reply);
    nclose(coid);
    if (rc == -1) {
        shim_debug("registration failed: %s", strerror(errno));
        return -1;
    }
    if (reply.status != 0) {
        shim_debug("agent declined registration: %s", strerror(reply.status));
        return -1;
    }
    return 0;
}

static void unmap_all(void)
{
    char name[TRC_RING_NAME_MAX];
    if (g.ring != NULL) {
        munmap(g.ring, TRC_RING_BYTES);
        g.ring = NULL;
        snprintf(name, sizeof name, TRC_RING_NAME_FMT, (int)g.pid);
        shm_unlink(name);
    }
    if (g.faults != NULL) {
        munmap(g.faults, TRC_FAULTS_BYTES);
        g.faults = NULL;
    }
}

/* Resolve every real symbol up front, in the constructor, so a wrapper normally never
 * calls dlsym() itself (dlsym is not async-signal-safe, and a wrapper may run in a
 * signal handler, e.g. MsgSendPulse). The lazy path in resolve() remains for wrappers
 * that run before this constructor (from another library's constructor). */
static void resolve_all(void)
{
#ifndef TRC_PROBE_STATIC
    int i;
    for (i = 0; i < 16; i++)
        (void)SEND_PTR(i);
    (void)REAL_PTR(MsgSendPulse);   (void)REAL_PTR(MsgSendPulse_r);
    (void)REAL_PTR(MsgReceive);     (void)REAL_PTR(MsgReceive_r);
    (void)REAL_PTR(MsgReceivev);    (void)REAL_PTR(MsgReceivev_r);
    (void)REAL_PTR(MsgReceivePulse); (void)REAL_PTR(MsgReceivePulse_r);
    (void)REAL_PTR(MsgReply);       (void)REAL_PTR(MsgReply_r);
    (void)REAL_PTR(MsgReplyv);      (void)REAL_PTR(MsgReplyv_r);
    (void)REAL_PTR(MsgError);       (void)REAL_PTR(MsgError_r);
    (void)REAL_PTR(name_attach);    (void)REAL_PTR(name_detach);
    (void)REAL_PTR(name_open);      (void)REAL_PTR(name_close);
    (void)REAL_PTR(ConnectDetach);  (void)REAL_PTR(close);
#endif
}

static void atfork_child(void)
{
    /* The child shares our ring mapping but has another pid: it must not record. */
    g.state = SHIM_PASSTHROUGH;
}

__attribute__((constructor)) static void trc_shim_init(void)
{
    const char *comp = getenv("TRACE_COMP");

    t_guard++;
    resolve_all();
    g.pid = (int32_t)getpid();
    g.debug = getenv("TRACE_SHIM_DEBUG") != NULL;
    g.state = SHIM_PASSTHROUGH;
    if (comp == NULL || comp[0] == '\0' || getenv("TRACE_SHIM_DISABLE") != NULL)
        goto out;                                /* not launched by trace-agent */
    copy_str(g.comp, comp, sizeof g.comp);

    if (map_faults() != 0) {
        shim_debug("no fault table (%s): pass-through", TRC_FAULTS_NAME);
        goto out;
    }
    if (map_ring() != 0 || register_with_agent() != 0) {
        unmap_all();
        goto out;
    }
    pthread_atfork(NULL, NULL, atfork_child);
    g.state = SHIM_ACTIVE;
    shim_debug("active, ring %d slots", (int)TRC_RING_SLOTS);
out:
    t_guard--;
}
