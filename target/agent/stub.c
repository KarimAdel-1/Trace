/*
 * stub.c - stub servers: the agent stands in for components that do not exist yet.
 *
 * For each `stub <service>` the agent name_attach()es the service itself and answers
 * every request exactly as the contract says (keel_contracts_build_stub_reply: rmsg
 * layout, `stub` values, `$req.<field>` copies). One thread per service runs a standard
 * QNX receive loop; it inherits each client's priority while serving it, like a real
 * server would.
 *
 * Observation: a client running under libkeel-shim records the exchange itself, so the
 * stub only reports the exact reply length (REPLYLEN). For clients that are not observed
 * the stub records the full exchange from the server's side. Either way records go into
 * the agent's internal ring and are checked like any other traffic.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "agent.h"

#define STUB_STOP_CODE  (_PULSE_CODE_MINAVAIL + 101)
#define STUB_RX_MAX     (64u * 1024u)
#define STUB_TX_MAX     (64u * 1024u)

typedef struct {
    char                  service[KEEL_SERVICE_MAX];
    size_t                svc_idx;
    const keel_contracts *contracts;
    name_attach_t        *attach;
    int                   self_coid;
    pthread_t             thread;
    volatile int          stopping;
    run_t                *run;
    unsigned char        *rx;
    unsigned char        *tx;
} stub_t;

static stub_t g_stubs[KST_MAX_STUBS];
static int    g_nstubs;         /* stubs of the current (or last) run                */
static int    g_running;        /* how many of them still have a thread to stop      */

int stub_is_stubbed(const char *service)
{
    int i;
    for (i = 0; i < g_nstubs; i++)
        if (strcmp(g_stubs[i].service, service) == 0)
            return 1;
    return 0;
}

static void push(run_t *r, uint32_t kind, uint32_t flags, uint64_t t, uint64_t corr,
                 const stub_t *s, const struct _msg_info *info, int32_t status,
                 const void *data, size_t len)
{
    keel_ring *ring = run_internal_ring(r);
    uint64_t pos;
    keel_ring_record *rec = keel_ring_reserve(ring, &pos);
    size_t cap;
    if (rec == NULL)
        return;
    memset(rec, 0, offsetof(keel_ring_record, payload));
    rec->kind = kind;
    rec->flags = flags;
    rec->t_mono_ns = t;
    rec->corr = corr;
    rec->status = status;
    agent_strlcpy(rec->service, s->service, sizeof rec->service);
    rec->src.pid = (int32_t)info->pid;
    rec->src.tid = (int32_t)info->tid;
    rec->src.prio = (int32_t)info->priority;
    rec->dst.pid = (int32_t)g_agent.pid;
    rec->dst.tid = -1;
    rec->dst.prio = -1;
    cap = len < KEEL_RING_PAYLOAD_MAX ? len : KEEL_RING_PAYLOAD_MAX;
    if (data != NULL && cap > 0)
        memcpy(rec->payload, data, cap);
    rec->size = (uint32_t)len;
    rec->captured = (uint32_t)cap;
    keel_ring_commit(ring, pos);
}

static void *stub_main(void *arg)
{
    stub_t *s = (stub_t *)arg;

    for (;;) {
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(s->attach->chid, s->rx, STUB_RX_MAX, &info);
        uint16_t type;
        size_t len;
        int full, n;
        uint64_t corr, t_recv;

        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            run_log(s->run, "error", "stub %s: MsgReceive: %s", s->service, strerror(errno));
            break;
        }
        if (rcvid == 0) {
            const struct _pulse *p = (const struct _pulse *)s->rx;
            if (p->code == STUB_STOP_CODE && s->stopping)
                break;
            if (p->code == _PULSE_CODE_DISCONNECT) {
                ConnectDetach(p->scoid);
            } else if (p->code >= _PULSE_CODE_MINAVAIL) {
                struct _client_info ci;
                struct _msg_info pi;
                memset(&pi, 0, sizeof pi);
                pi.pid = ConnectClientInfo(p->scoid, &ci, 0) != -1 ? ci.pid : -1;
                pi.tid = -1;
                pi.priority = -1;
                if (pi.pid <= 0 || !keel_faults_pid_observed(g_agent.faults, (int32_t)pi.pid)) {
                    keel_ring *ring = run_internal_ring(s->run);
                    uint64_t pos;
                    keel_ring_record *rec = keel_ring_reserve(ring, &pos);
                    if (rec != NULL) {
                        memset(rec, 0, offsetof(keel_ring_record, payload));
                        rec->kind = KEEL_REC_PULSE;
                        rec->flags = KEEL_REC_F_SERVER;
                        rec->t_mono_ns = keel_mono_ns();
                        agent_strlcpy(rec->service, s->service, sizeof rec->service);
                        rec->src.pid = (int32_t)pi.pid;
                        rec->src.tid = -1;
                        rec->src.prio = -1;
                        rec->dst.pid = (int32_t)g_agent.pid;
                        rec->dst.tid = -1;
                        rec->dst.prio = -1;
                        rec->pulse_code = p->code;
                        rec->pulse_value = p->value.sival_int;
                        keel_ring_commit(ring, pos);
                    }
                }
            }
            continue;
        }

        len = info.msglen > 0 ? (size_t)info.msglen : 0;
        type = len >= 2 ? keel_read_u16le(s->rx) : 0;
        if (type == _IO_CONNECT) {
            MsgReply(rcvid, EOK, NULL, 0);       /* a client's name_open() */
            continue;
        }
        if (type >= _IO_BASE && type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);
            continue;
        }

        t_recv = keel_mono_ns();
        corr = run_next_corr();
        full = !keel_faults_pid_observed(g_agent.faults, (int32_t)info.pid);
        if (full)
            push(s->run, KEEL_REC_SEND, KEEL_REC_F_SERVER, t_recv, corr, s, &info, 0,
                 s->rx, len);

        n = keel_contracts_build_stub_reply(s->contracts, s->svc_idx, s->rx, len, s->tx,
                                            STUB_TX_MAX, NULL);
        if (n < 0) {
            /* Not a request this contract declares: refuse it the way a real server
             * would; the checker reports unknown_type from the SEND. */
            if (full)
                push(s->run, KEEL_REC_ERROR, KEEL_REC_F_SERVER, keel_mono_ns(), corr, s,
                     &info, -ENOSYS, NULL, 0);
            MsgError(rcvid, ENOSYS);
            continue;
        }
        /* Length first, so it is drained before the client's REPLY record. */
        push(s->run, KEEL_REC_REPLYLEN, 0, keel_mono_ns(), corr, s, &info, n, NULL, 0);
        if (full)
            push(s->run, KEEL_REC_REPLY, KEEL_REC_F_SERVER, keel_mono_ns(), corr, s, &info,
                 EOK, s->tx, (size_t)n);
        MsgReply(rcvid, EOK, n > 0 ? s->tx : NULL, (size_t)n);
    }
    return NULL;
}

int stub_start(run_t *r, const keel_contracts *c, const char *service, char *err,
               size_t errlen)
{
    stub_t *s;
    int idx = keel_contracts_find_service(c, service);

    if (g_nstubs == KST_MAX_STUBS) {
        snprintf(err, errlen, "too many stubs");
        return -1;
    }
    if (idx < 0) {
        snprintf(err, errlen, "no contract for %s", service);
        return -1;
    }
    s = &g_stubs[g_nstubs];
    memset(s, 0, sizeof *s);
    agent_strlcpy(s->service, service, sizeof s->service);
    s->svc_idx = (size_t)idx;
    s->contracts = c;
    s->run = r;
    s->self_coid = -1;
    s->rx = (unsigned char *)malloc(STUB_RX_MAX);
    s->tx = (unsigned char *)malloc(STUB_TX_MAX);
    if (s->rx == NULL || s->tx == NULL) {
        free(s->rx);
        free(s->tx);
        snprintf(err, errlen, "out of memory");
        return -1;
    }
    s->attach = name_attach(NULL, service, 0);
    if (s->attach == NULL) {
        snprintf(err, errlen, "name_attach: %s%s", strerror(errno),
                 errno == EEXIST ? " (the real component is already running?)" : "");
        free(s->rx);
        free(s->tx);
        return -1;
    }
    /* First argument is reserved (0) in SDP 8.0; see registry.c. */
    s->self_coid = ConnectAttach(0, 0, s->attach->chid, _NTO_SIDE_CHANNEL, 0);
    if (s->self_coid == -1 || pthread_create(&s->thread, NULL, stub_main, s) != 0) {
        snprintf(err, errlen, "cannot start stub thread: %s", strerror(errno));
        if (s->self_coid != -1)
            ConnectDetach(s->self_coid);
        name_detach(s->attach, 0);
        free(s->rx);
        free(s->tx);
        return -1;
    }
    g_nstubs++;
    g_running = 1;
    agent_debug("stub serving %s", service);
    return 0;
}

void stub_reset(void)
{
    stub_stop_all();
    g_nstubs = 0;
}

void stub_stop_all(void)
{
    int i;
    if (!g_running)
        return;
    g_running = 0;
    for (i = 0; i < g_nstubs; i++) {
        stub_t *s = &g_stubs[i];
        s->stopping = 1;
        MsgSendPulse(s->self_coid, -1, STUB_STOP_CODE, 0);
        pthread_join(s->thread, NULL);
        ConnectDetach(s->self_coid);
        name_detach(s->attach, 0);
        free(s->rx);
        free(s->tx);
    }
}
