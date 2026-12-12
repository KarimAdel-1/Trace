/*
 * replay.c - deterministic replay of recorded inputs (KST `send` lines).
 *
 * A regression scenario can drop a component and replay the exact messages it sent in a
 * failing run. This thread name_open()s each target service and MsgSend()s every payload
 * at its recorded offset from run start (absolute CLOCK_MONOTONIC schedule, so jitter does
 * not accumulate). It is observed like any client (component "trace-replay") and honours
 * armed faults exactly as libtrace-shim does, so "same input, same faults" holds.
 *
 * Every send is bounded with TimerTimeout() so a dead or wedged server can never hold up
 * teardown.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <string.h>

#include <sys/dispatch.h>
#include <sys/neutrino.h>

#include "agent.h"

#define REPLAY_COMP          "trace-replay"
#define REPLAY_MAX_SERVICES  16
#define REPLAY_REPLY_MAX     4096
#define REPLAY_TIMEOUT_NS    2000000000ull
#define REPLAY_SLICE_NS      50000000ull       /* re-check the stop flag this often */

static struct {
    pthread_t           thread;
    int                 started;
    volatile int        stop;
    run_t              *run;
    const kst_scenario *sc;
    int                 prio;
    struct { char service[TRC_SERVICE_MAX]; int coid; int32_t server_pid; } conn[REPLAY_MAX_SERVICES];
    int                 nconn;
} g_rp;

static int32_t self_prio(void)
{
    struct sched_param sp;
    int policy;
    if (pthread_getschedparam(pthread_self(), &policy, &sp) != 0)
        return -1;
#if defined(__QNX__) && !defined(TRC_COMPAT_SYNTAX_ONLY)
    return (int32_t)sp.sched_curpriority;    /* what MsgSend transmits, as in the shim */
#else
    return (int32_t)sp.sched_priority;
#endif
}

static void record(uint32_t kind, uint64_t t, uint64_t corr, const char *service,
                   int32_t server_pid, int32_t status, int aux, const void *data, size_t len)
{
    trc_ring *ring = run_internal_ring(g_rp.run);
    uint64_t pos;
    trc_ring_record *r = trc_ring_reserve(ring, &pos);
    size_t cap = len < TRC_RING_PAYLOAD_MAX ? len : TRC_RING_PAYLOAD_MAX;
    if (r == NULL)
        return;
    memset(r, 0, offsetof(trc_ring_record, payload));
    r->kind = kind;
    r->t_mono_ns = t;
    r->corr = corr;
    r->status = status;
    r->aux = aux;
    agent_strlcpy(r->service, service, sizeof r->service);
    agent_strlcpy(r->src.comp, REPLAY_COMP, sizeof r->src.comp);
    r->src.pid = (int32_t)g_agent.pid;
    r->src.tid = (int32_t)(intptr_t)pthread_self();
    r->src.prio = g_rp.prio > 0 ? g_rp.prio : self_prio();
    r->dst.pid = server_pid;
    r->dst.tid = -1;
    r->dst.prio = -1;
    if (data != NULL && cap > 0)
        memcpy(r->payload, data, cap);
    r->size = (uint32_t)len;
    r->captured = (uint32_t)cap;
    trc_ring_commit(ring, pos);
}

static int conn_for(const char *service, int32_t *server_pid)
{
    int i, coid;
    uint64_t deadline;
    struct _server_info si;

    for (i = 0; i < g_rp.nconn; i++)
        if (strcmp(g_rp.conn[i].service, service) == 0) {
            *server_pid = g_rp.conn[i].server_pid;
            return g_rp.conn[i].coid;
        }
    if (g_rp.nconn == REPLAY_MAX_SERVICES)
        return -1;
    /* The server may still be starting: retry for up to a second. */
    deadline = trc_mono_ns() + 1000000000ull;
    while ((coid = name_open(service, 0)) == -1 && !g_rp.stop && trc_mono_ns() < deadline)
        trc_sleep_until(trc_mono_ns() + 20000000ull);
    if (coid == -1)
        return -1;
    *server_pid = ConnectServerInfo(0, coid, &si) == coid ? (int32_t)si.pid : -1;
    agent_strlcpy(g_rp.conn[g_rp.nconn].service, service, TRC_SERVICE_MAX);
    g_rp.conn[g_rp.nconn].coid = coid;
    g_rp.conn[g_rp.nconn].server_pid = *server_pid;
    g_rp.nconn++;
    return coid;
}

/* Like a client compiled against the contract, receive into a buffer the size of the
 * declared reply. This is also the reply size reported when the server is not observed
 * (an observed server or stub reports the exact length). */
static size_t reply_buffer_size(const char *service, const unsigned char *msg, size_t len)
{
    size_t cap = kidx_reply_capacity(&g_agent.kidx, service,
                                     kidx_read_type(&g_agent.kidx, service, msg, len));
    return cap > 0 && cap <= REPLAY_REPLY_MAX ? cap : REPLAY_REPLY_MAX;
}

/* MsgSend with a bounded wait; records REPLY or ERROR under corr. */
static void exchange(int coid, const char *service, int32_t server_pid, uint64_t corr,
                     const unsigned char *msg, size_t len)
{
    unsigned char reply[REPLAY_REPLY_MAX];
    size_t rcap = reply_buffer_size(service, msg, len);
    uint64_t timeout = REPLAY_TIMEOUT_NS;
    long rc;
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, NULL, &timeout, NULL);
    rc = MsgSend(coid, msg, len, reply, rcap);
    if (rc == -1)
        record(TRC_REC_ERROR, trc_mono_ns(), corr, service, server_pid, -errno, 0, NULL, 0);
    else
        record(TRC_REC_REPLY, trc_mono_ns(), corr, service, server_pid, (int32_t)rc, 0,
               reply, rcap);
}

static void send_one(int coid, const char *service, int32_t server_pid,
                     const unsigned char *msg, size_t len)
{
    uint64_t corr = run_next_corr();
    record(TRC_REC_SEND, trc_mono_ns(), corr, service, server_pid, 0, 0, msg, len);
    exchange(coid, service, server_pid, corr, msg, len);
}

static void *replay_main(void *arg)
{
    const uint64_t t0 = run_t0(g_rp.run);
    size_t i;
    (void)arg;

    for (i = 0; i < g_rp.sc->nsends && !g_rp.stop; i++) {
        const kst_send *sd = &g_rp.sc->sends[i];
        uint64_t when = t0 + sd->at_us * 1000u;
        trc_fault_plan plan;
        unsigned char buf[KST_SEND_MAX];
        int32_t server_pid = -1;
        int coid, k;
        uint64_t corr, now;

        while (!g_rp.stop && (now = trc_mono_ns()) < when)
            trc_sleep_until(when - now > REPLAY_SLICE_NS ? now + REPLAY_SLICE_NS : when);
        if (g_rp.stop)
            break;

        coid = conn_for(sd->service, &server_pid);
        if (coid == -1) {
            run_log(g_rp.run, "warn", "replay: cannot reach %s; skipping send %u",
                    sd->service, (unsigned)i + 1);
            continue;
        }

        memcpy(buf, sd->payload, sd->len);
        now = trc_mono_ns();
        trc_faults_plan(g_agent.faults, sd->service, 0,
                         kidx_read_type(&g_agent.kidx, sd->service, buf, sd->len), now, &plan);
        corr = run_next_corr();
        for (k = 0; k < plan.napplied; k++)
            record(TRC_REC_FAULT, now, corr, sd->service, server_pid, 0, plan.applied[k],
                   NULL, 0);
        for (k = 0; k < plan.ncorrupt; k++)
            trc_fault_corrupt(&g_agent.faults->faults[plan.corrupt[k]], buf, sd->len);

        /* The SEND is stamped before any injected delay, as in the shim. */
        record(TRC_REC_SEND, now, corr, sd->service, server_pid, 0, 0, buf, sd->len);
        if (plan.delay_ns > 0)
            trc_sleep_until(now + plan.delay_ns);
        if (plan.drop)
            record(TRC_REC_ERROR, trc_mono_ns(), corr, sd->service, server_pid, -ETIMEDOUT,
                   0, NULL, 0);
        else
            exchange(coid, sd->service, server_pid, corr, buf, sd->len);
        if (plan.duplicate)
            send_one(coid, sd->service, server_pid, buf, sd->len);
    }

    for (i = 0; i < (size_t)g_rp.nconn; i++)
        name_close(g_rp.conn[i].coid);
    g_rp.nconn = 0;
    return NULL;
}

int replay_start(run_t *r, const kst_scenario *sc, int prio)
{
    pthread_attr_t attr;
    struct sched_param sp;
    int rc;

    memset(&g_rp, 0, sizeof g_rp);
    g_rp.run = r;
    g_rp.sc = sc;
    g_rp.prio = prio;
    pthread_attr_init(&attr);
    if (prio > 0) {
        pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
        pthread_attr_setschedpolicy(&attr, SCHED_RR);
        memset(&sp, 0, sizeof sp);
        sp.sched_priority = prio;
        pthread_attr_setschedparam(&attr, &sp);
    }
    rc = pthread_create(&g_rp.thread, &attr, replay_main, NULL);
    pthread_attr_destroy(&attr);
    if (rc != 0)
        return -1;
    g_rp.started = 1;
    return 0;
}

void replay_stop(void)
{
    if (!g_rp.started)
        return;
    g_rp.stop = 1;
    pthread_join(g_rp.thread, NULL);
    g_rp.started = 0;
}
