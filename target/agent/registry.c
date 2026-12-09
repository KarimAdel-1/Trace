/*
 * registry.c - the "keel/agent" channel.
 *
 * Every libkeel-shim instance name_open()s this service from its constructor and sends
 * one KEEL_MSG_REGISTER message; the agent maps that process's ring and replies. The
 * thread follows the usual QNX server pattern: _IO_CONNECT (from name_open) is accepted
 * with EOK, _PULSE_CODE_DISCONNECT releases the server connection, anything else is
 * refused. The thread inherits each client's priority while it serves it (priority
 * inheritance), so a high-priority component is never delayed by a low-priority agent.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <pthread.h>
#include <string.h>

#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "agent.h"

#define REGISTRY_STOP_CODE (_PULSE_CODE_MINAVAIL + 100)

static name_attach_t *g_attach;
static pthread_t      g_thread;
static int            g_self_coid = -1;
static volatile int   g_stopping;

typedef union {
    uint16_t      type;
    struct _pulse pulse;
    keel_reg_msg  reg;
    unsigned char raw[sizeof(keel_reg_msg) + 64];
} registry_rx;

static void *registry_main(void *arg)
{
    (void)arg;
    for (;;) {
        registry_rx rx;
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(g_attach->chid, &rx, sizeof rx, &info);

        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            agent_log("registry: MsgReceive: %s", strerror(errno));
            break;
        }
        if (rcvid == 0) {
            if (rx.pulse.code == _PULSE_CODE_DISCONNECT)
                ConnectDetach(rx.pulse.scoid);
            else if (rx.pulse.code == REGISTRY_STOP_CODE && g_stopping)
                break;
            continue;
        }
        if (rx.type == _IO_CONNECT) {
            MsgReply(rcvid, EOK, NULL, 0);
        } else if (rx.type == KEEL_MSG_REGISTER &&
                   (size_t)info.msglen >= sizeof(keel_reg_msg)) {
            keel_reg_reply reply;
            memset(&reply, 0, sizeof reply);
            if (rx.reg.pid != (int32_t)info.pid) {
                reply.status = EPERM;            /* a process may only register itself */
            } else {
                reply.status = run_register(&rx.reg);
            }
            reply.generation = g_agent.faults->generation;
            if (reply.status != 0)
                agent_debug("registry: pid %d (%.*s) declined: %s", (int)info.pid,
                            (int)sizeof rx.reg.comp, rx.reg.comp, strerror(reply.status));
            MsgReply(rcvid, EOK, &reply, sizeof reply);
        } else if (rx.type >= _IO_BASE && rx.type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);
        } else {
            MsgError(rcvid, EINVAL);
        }
    }
    return NULL;
}

int registry_start(void)
{
    g_attach = name_attach(NULL, KEEL_AGENT_SERVICE, 0);
    if (g_attach == NULL) {
        agent_log("name_attach(%s) failed: %s (is another keel-agent running? does this "
                  "process have PROCMGR_AID_PATHSPACE?)", KEEL_AGENT_SERVICE, strerror(errno));
        return -1;
    }
    /* SDP 8.0 documents the first argument as "reserved, set to zero" (Qnet is gone), so
     * pass 0 rather than ND_LOCAL_NODE from <sys/netmgr.h>, which 8.0 may not ship. */
    g_self_coid = ConnectAttach(0, 0, g_attach->chid, _NTO_SIDE_CHANNEL, 0);
    if (pthread_create(&g_thread, NULL, registry_main, NULL) != 0) {
        name_detach(g_attach, 0);
        g_attach = NULL;
        return -1;
    }
    return 0;
}

void registry_stop(void)
{
    if (g_attach == NULL)
        return;
    g_stopping = 1;
    if (g_self_coid != -1) {
        MsgSendPulse(g_self_coid, -1, REGISTRY_STOP_CODE, 0);
        pthread_join(g_thread, NULL);
        ConnectDetach(g_self_coid);
        g_self_coid = -1;
    }
    name_detach(g_attach, 0);
    g_attach = NULL;
}
