/*
 * fusion - brake-by-wire demo sensor-fusion server. FOR DEMONSTRATION ONLY.
 *
 * Server for trace_demo/fusion: receives RADAR_FRAME (replies RADAR_ACK immediately) and
 * SENSOR_TICK pulses. Client of trace_demo/brake_ctrl: sends BRAKE_INIT once, then one
 * BRAKE_REQ per sensor tick with the deceleration needed to stop before the obstacle.
 *
 * Two threads, because QNX priority inheritance matters here:
 *  - The receive thread (main) runs at whatever priority its senders give it: a server
 *    thread that receives a message runs at the sender's priority until it next blocks.
 *  - The control thread runs at a fixed priority chosen with -p. It is the one that
 *    MsgSend()s BRAKE_REQ, so -p is exactly the priority brake_ctrl's receive thread
 *    inherits while it handles the request. With -p 10 and cpu_hog at 30, brake_ctrl is
 *    preempted mid-request and BRAKE_ACK misses its 5 ms deadline. -p 40 overshoots: brake
 *    work then starves the radar path (35). -p 32, between the two, meets every deadline.
 *
 *   fusion [-p prio] [--clamp-bug] [--skip-init] [-v]
 *     -p prio       control-thread priority (default 20)
 *     --clamp-bug   planted defect: below 4 m the deceleration is not clamped to 9.81 m/s^2
 *     --skip-init   planted defect: send BRAKE_REQ without BRAKE_INIT first
 *     -v            log every brake request
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "demo_msgs.h"
#include "demo_util.h"

#include <sys/iomsg.h>

#define FUSION_DEFAULT_PRIO     20
#define BRAKE_WAIT_MS           5000
#define CLAMP_BUG_RANGE_M       4.0f

typedef union {
    uint16_t      type;
    struct _pulse pulse;
    demo_msg_t    msg;
    unsigned char raw[64];
} fusion_rx_t;

/* Mailbox between the receive thread and the control thread. */
static struct {
    pthread_mutex_t lock;
    pthread_cond_t  cond;
    radar_frame_t   latest;
    int             have_frame;
    uint32_t        ticks_pending;
    uint32_t        last_tick_value;
    int             stopping;
} mb;

static int opt_clamp_bug;
static int opt_skip_init;

/* Required deceleration to stop within range_m at closing_mps: v^2 / (2 d). */
static float compute_decel(const radar_frame_t *f)
{
    float decel;
    if (f->closing_mps <= 0.0f)
        return 0.0f;
    if (f->range_m <= 0.1f)
        decel = BRAKE_DECEL_MAX_MPS2 * 4.0f;
    else
        decel = (f->closing_mps * f->closing_mps) / (2.0f * f->range_m);

    if (opt_clamp_bug && f->range_m < CLAMP_BUG_RANGE_M)
        return decel;                       /* PLANTED DEFECT: short-range path skips clamp */
    if (decel > BRAKE_DECEL_MAX_MPS2)
        decel = BRAKE_DECEL_MAX_MPS2;
    if (decel < 0.0f)
        decel = 0.0f;
    return decel;
}

static int send_brake_init(int coid)
{
    brake_init_t init;
    brake_ack_t ack;

    memset(&init, 0, sizeof init);
    init.type = BRAKE_INIT_TYPE;
    init.version = BRAKE_PROTOCOL_VERSION;
    memset(&ack, 0, sizeof ack);
    if (MsgSend(coid, &init, sizeof init, &ack, sizeof ack) == -1) {
        demo_log("BRAKE_INIT failed: %s", strerror(errno));
        return -1;
    }
    if (ack.type != BRAKE_ACK_TYPE || ack.status != BRAKE_STATUS_OK) {
        demo_log("BRAKE_INIT rejected (type 0x%04x status %u)", (unsigned)ack.type,
                 (unsigned)ack.status);
        return -1;
    }
    demo_log("brake_ctrl armed");
    return 0;
}

static void *control_thread(void *arg)
{
    int coid;
    uint32_t seq = 0, rejected = 0;
    struct timespec ts;
    (void)arg;

    coid = demo_open_service(DEMO_BRAKE_SERVICE, BRAKE_WAIT_MS);
    if (coid == -1) {
        demo_stop = 1;
        return NULL;
    }
    if (opt_skip_init)
        demo_log("--skip-init: not sending BRAKE_INIT");
    else if (send_brake_init(coid) != 0)
        demo_log("continuing unarmed; brake requests will be rejected");

    for (;;) {
        radar_frame_t frame;
        brake_req_t req;
        brake_ack_t ack;

        pthread_mutex_lock(&mb.lock);
        while (!mb.stopping && (mb.ticks_pending == 0 || !mb.have_frame)) {
            clock_gettime(CLOCK_MONOTONIC, &ts);
            ts.tv_nsec += 100000000L;       /* re-check the stop flag every 100 ms */
            if (ts.tv_nsec >= 1000000000L) {
                ts.tv_sec++;
                ts.tv_nsec -= 1000000000L;
            }
            pthread_cond_timedwait(&mb.cond, &mb.lock, &ts);
            if (demo_stop)
                mb.stopping = 1;
        }
        if (mb.stopping) {
            pthread_mutex_unlock(&mb.lock);
            break;
        }
        mb.ticks_pending = 0;               /* coalesce ticks if we fell behind */
        frame = mb.latest;
        pthread_mutex_unlock(&mb.lock);

        memset(&req, 0, sizeof req);
        req.type = BRAKE_REQ_TYPE;
        req.seq = ++seq;
        req.decel_mps2 = compute_decel(&frame);
        req.flags = req.decel_mps2 >= 0.8f * BRAKE_DECEL_MAX_MPS2 ? BRAKE_FLAG_EMERGENCY : 0;
        req.deadline_us = BRAKE_REQ_DEADLINE_US;

        memset(&ack, 0, sizeof ack);
        if (MsgSend(coid, &req, sizeof req, &ack, sizeof ack) == -1) {
            if (errno == EINTR)
                continue;
            demo_log("BRAKE_REQ %u failed: %s", (unsigned)req.seq, strerror(errno));
            if (errno == EBADF || errno == ESRCH)
                break;
            continue;
        }
        if (ack.status != BRAKE_STATUS_OK)
            rejected++;
        if (demo_verbose)
            demo_log("BRAKE_REQ %u decel %.2f m/s^2 (range %.2f m) -> status %u",
                     (unsigned)req.seq, (double)req.decel_mps2, (double)frame.range_m,
                     (unsigned)ack.status);
    }

    name_close(coid);
    demo_log("control stopped: %u brake requests, %u rejected", (unsigned)seq,
             (unsigned)rejected);
    return NULL;
}

static void handle_pulse(const struct _pulse *p)
{
    switch (p->code) {
    case _PULSE_CODE_DISCONNECT:
        /* A client went away; release its server connection. */
        ConnectDetach(p->scoid);
        break;
    case _PULSE_CODE_UNBLOCK:
        /* We reply to everything immediately, so there is never a client to unblock. */
        break;
    case SENSOR_TICK_CODE:
        pthread_mutex_lock(&mb.lock);
        mb.ticks_pending++;
        mb.last_tick_value = (uint32_t)p->value.sival_int;
        pthread_cond_signal(&mb.cond);
        pthread_mutex_unlock(&mb.lock);
        break;
    default:
        break;
    }
}

int main(int argc, char **argv)
{
    int prio = FUSION_DEFAULT_PRIO;
    int i;
    name_attach_t *att;
    pthread_t ctl;
    sigset_t block, old;
    uint32_t frames = 0;

    demo_prog = "fusion";
    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-p") == 0 && i + 1 < argc)
            prio = demo_parse_int("-p", argv[++i], 1, 254);
        else if (strcmp(argv[i], "--clamp-bug") == 0)
            opt_clamp_bug = 1;
        else if (strcmp(argv[i], "--skip-init") == 0)
            opt_skip_init = 1;
        else if (strcmp(argv[i], "-v") == 0)
            demo_verbose = 1;
        else {
            fprintf(stderr, "usage: fusion [-p prio] [--clamp-bug] [--skip-init] [-v]\n");
            return 2;
        }
    }

    demo_install_signals();

    /* The control thread waits with CLOCK_MONOTONIC timeouts. */
    {
        pthread_condattr_t ca;
        pthread_condattr_init(&ca);
        pthread_condattr_setclock(&ca, CLOCK_MONOTONIC);
        pthread_mutex_init(&mb.lock, NULL);
        pthread_cond_init(&mb.cond, &ca);
        pthread_condattr_destroy(&ca);
    }

    att = name_attach(NULL, DEMO_FUSION_SERVICE, 0);
    if (att == NULL) {
        fprintf(stderr, "fusion: name_attach(%s): %s\n", DEMO_FUSION_SERVICE, strerror(errno));
        return 1;
    }

    /* Signals must interrupt the receive loop, not the control thread's MsgSend. */
    sigemptyset(&block);
    sigaddset(&block, SIGTERM);
    sigaddset(&block, SIGINT);
    pthread_sigmask(SIG_BLOCK, &block, &old);
    if (demo_thread_create(&ctl, SCHED_RR, prio, control_thread, NULL) != 0) {
        fprintf(stderr, "fusion: cannot start control thread at priority %d\n", prio);
        name_detach(att, 0);
        return 1;
    }
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    demo_log("serving %s; control priority %d%s%s", DEMO_FUSION_SERVICE, prio,
             opt_clamp_bug ? " [--clamp-bug]" : "", opt_skip_init ? " [--skip-init]" : "");

    while (!demo_stop) {
        fusion_rx_t rx;
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(att->chid, &rx, sizeof rx, &info);

        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            demo_log("MsgReceive: %s", strerror(errno));
            break;
        }
        if (rcvid == 0) {
            handle_pulse(&rx.pulse);
            continue;
        }

        if (rx.type == _IO_CONNECT) {
            /* name_open() from a client arrives as _IO_CONNECT; accept it. */
            MsgReply(rcvid, EOK, NULL, 0);
        } else if (rx.type == RADAR_FRAME_TYPE && (size_t)info.msglen >= sizeof(radar_frame_t)) {
            radar_ack_t ack;
            memset(&ack, 0, sizeof ack);
            ack.type = RADAR_ACK_TYPE;
            ack.status = 0;
            ack.seq = rx.msg.radar_frame.seq;

            pthread_mutex_lock(&mb.lock);
            mb.latest = rx.msg.radar_frame;
            mb.have_frame = 1;
            pthread_mutex_unlock(&mb.lock);

            MsgReply(rcvid, EOK, &ack, sizeof ack);
            frames++;
        } else if (rx.type >= _IO_BASE && rx.type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);        /* not a resource manager */
        } else {
            MsgError(rcvid, EINVAL);
        }
    }

    pthread_mutex_lock(&mb.lock);
    mb.stopping = 1;
    pthread_cond_broadcast(&mb.cond);
    pthread_mutex_unlock(&mb.lock);
    pthread_join(ctl, NULL);

    name_detach(att, 0);
    demo_log("stopped: %u radar frames", (unsigned)frames);
    return 0;
}
