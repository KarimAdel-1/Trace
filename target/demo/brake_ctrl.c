/*
 * brake_ctrl - brake-by-wire demo actuator controller. FOR DEMONSTRATION ONLY.
 *
 * Server for trace_demo/brake_ctrl. Protocol: idle --BRAKE_INIT--> armed,
 * armed --BRAKE_REQ--> armed. Every request is answered with BRAKE_ACK
 * (status 0 = applied, 1 = rejected). A BRAKE_REQ in state idle is rejected.
 *
 * Handling a BRAKE_REQ runs an actuator model that costs -w microseconds of CPU time.
 * It runs on the receive thread, which (QNX priority inheritance) executes at the
 * *sender's* priority while it serves the request. That is what makes the demo's
 * priority story real: a low-priority fusion lets a higher-priority CPU hog preempt
 * this work, and BRAKE_ACK misses the 5 ms deadline in the contract.
 *
 *   brake_ctrl [-p prio] [-w work_us] [-v]
 *     -p prio     base priority (default 20; while serving it runs at the client's)
 *     -w work_us  CPU time spent per BRAKE_REQ (default 3000)
 *     -v          log every request
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "demo_msgs.h"
#include "demo_util.h"

#include <sys/iomsg.h>

#define BRAKE_DEFAULT_PRIO     20
#define BRAKE_DEFAULT_WORK_US  3000

typedef enum { BRAKE_IDLE = 0, BRAKE_ARMED = 1 } brake_state_t;

typedef union {
    uint16_t      type;
    struct _pulse pulse;
    demo_msg_t    msg;
    unsigned char raw[64];
} brake_rx_t;

static void reply_ack(rcvid_t rcvid, uint16_t status, uint32_t seq)
{
    brake_ack_t ack;
    memset(&ack, 0, sizeof ack);
    ack.type = BRAKE_ACK_TYPE;
    ack.status = status;
    ack.seq = seq;
    MsgReply(rcvid, EOK, &ack, sizeof ack);
}

int main(int argc, char **argv)
{
    int prio = BRAKE_DEFAULT_PRIO;
    unsigned work_us = BRAKE_DEFAULT_WORK_US;
    int i;
    name_attach_t *att;
    brake_state_t state = BRAKE_IDLE;
    uint32_t applied = 0, rejected = 0;
    float applied_decel = 0.0f;

    demo_prog = "brake_ctrl";
    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-p") == 0 && i + 1 < argc)
            prio = demo_parse_int("-p", argv[++i], 1, 254);
        else if (strcmp(argv[i], "-w") == 0 && i + 1 < argc)
            work_us = (unsigned)demo_parse_int("-w", argv[++i], 0, 1000000);
        else if (strcmp(argv[i], "-v") == 0)
            demo_verbose = 1;
        else {
            fprintf(stderr, "usage: brake_ctrl [-p prio] [-w work_us] [-v]\n");
            return 2;
        }
    }

    demo_install_signals();
    demo_set_my_priority(prio);

    att = name_attach(NULL, DEMO_BRAKE_SERVICE, 0);
    if (att == NULL) {
        fprintf(stderr, "brake_ctrl: name_attach(%s): %s\n", DEMO_BRAKE_SERVICE, strerror(errno));
        return 1;
    }
    demo_log("serving %s; base priority %d, %u us per request", DEMO_BRAKE_SERVICE, prio,
             work_us);

    while (!demo_stop) {
        brake_rx_t rx;
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(att->chid, &rx, sizeof rx, &info);

        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            demo_log("MsgReceive: %s", strerror(errno));
            break;
        }
        if (rcvid == 0) {
            if (rx.pulse.code == _PULSE_CODE_DISCONNECT)
                ConnectDetach(rx.pulse.scoid);
            continue;
        }

        switch (rx.type) {
        case _IO_CONNECT:
            MsgReply(rcvid, EOK, NULL, 0);
            break;

        case BRAKE_INIT_TYPE:
            if ((size_t)info.msglen < sizeof(brake_init_t)) {
                MsgError(rcvid, EBADMSG);
                break;
            }
            if (rx.msg.brake_init.version == BRAKE_PROTOCOL_VERSION) {
                state = BRAKE_ARMED;
                reply_ack(rcvid, BRAKE_STATUS_OK, 0);
                demo_log("armed by pid %d", (int)info.pid);
            } else {
                reply_ack(rcvid, BRAKE_STATUS_REJECTED, 0);
                demo_log("BRAKE_INIT version %u rejected",
                         (unsigned)rx.msg.brake_init.version);
            }
            break;

        case BRAKE_REQ_TYPE: {
            const brake_req_t *req = &rx.msg.brake_req;
            float decel;
            if ((size_t)info.msglen < sizeof(brake_req_t)) {
                MsgError(rcvid, EBADMSG);
                break;
            }
            if (state != BRAKE_ARMED) {
                rejected++;
                reply_ack(rcvid, BRAKE_STATUS_REJECTED, req->seq);
                if (rejected == 1 || demo_verbose)
                    demo_log("BRAKE_REQ %u rejected: not armed", (unsigned)req->seq);
                break;
            }
            /* Actuator model: slew-rate limiting and pressure computation. Runs at the
             * client's priority (inherited), which is the point of the demo. */
            demo_burn_cpu_us(work_us);
            decel = req->decel_mps2;
            if (!(decel >= 0.0f))
                decel = 0.0f;
            if (decel > BRAKE_DECEL_MAX_MPS2)
                decel = BRAKE_DECEL_MAX_MPS2;   /* defensive clamp at the actuator */
            applied_decel = decel;
            applied++;
            reply_ack(rcvid, BRAKE_STATUS_OK, req->seq);
            if (demo_verbose)
                demo_log("BRAKE_REQ %u: %.2f m/s^2 at priority %d", (unsigned)req->seq,
                         (double)decel, (int)info.priority);
            break;
        }

        default:
            if (rx.type >= _IO_BASE && rx.type <= _IO_MAX)
                MsgError(rcvid, ENOSYS);
            else
                MsgError(rcvid, EINVAL);
            break;
        }
    }

    name_detach(att, 0);
    demo_log("stopped: %u applied (last %.2f m/s^2), %u rejected", (unsigned)applied,
             (double)applied_decel, (unsigned)rejected);
    return 0;
}
