/*
 * radar - brake-by-wire demo sensor (client only). FOR DEMONSTRATION ONLY.
 *
 * Sends RADAR_FRAME to trace_demo/fusion at 50 Hz (expects RADAR_ACK) and the SENSOR_TICK
 * pulse at 100 Hz (value = tick counter). The simulated scene is a single obstacle that
 * approaches at a constant closing speed; when it is about to be reached a new obstacle
 * appears further away, so every run passes through the short-range regime that exposes
 * fusion's --clamp-bug.
 *
 *   radar [-p prio] [-v]
 *     -p prio   scheduling priority (default 35: sensor acquisition must not be starved by
 *               background load such as cpu_hog -p 30)
 *     -v        log every frame
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "demo_msgs.h"
#include "demo_util.h"

#define RADAR_DEFAULT_PRIO     35
#define TICKS_PER_FRAME        2            /* 100 Hz ticks, 50 Hz frames */
#define SCENE_START_RANGE_M    40.0f
#define SCENE_CLOSING_MPS      10.0f
#define SCENE_RESET_RANGE_M    1.5f
#define FUSION_WAIT_MS         5000

static void usage(void)
{
    fprintf(stderr, "usage: radar [-p prio] [-v]\n");
    exit(2);
}

int main(int argc, char **argv)
{
    int prio = RADAR_DEFAULT_PRIO;
    int i, coid;
    uint64_t next;
    uint32_t tick = 0, seq = 0, acks = 0, failures = 0;
    float range_m = SCENE_START_RANGE_M;

    demo_prog = "radar";
    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-p") == 0 && i + 1 < argc)
            prio = demo_parse_int("-p", argv[++i], 1, 254);
        else if (strcmp(argv[i], "-v") == 0)
            demo_verbose = 1;
        else
            usage();
    }

    demo_install_signals();
    demo_set_my_priority(prio);

    coid = demo_open_service(DEMO_FUSION_SERVICE, FUSION_WAIT_MS);
    if (coid == -1)
        return 1;
    demo_log("connected to %s (coid %d), priority %d", DEMO_FUSION_SERVICE, coid, prio);

    next = demo_now_ns();
    while (!demo_stop) {
        next += (uint64_t)SENSOR_TICK_PERIOD_US * 1000u;
        demo_sleep_until(next);
        if (demo_stop)
            break;
        /* After a long stall (e.g. a debugger stop) resynchronise instead of bursting. */
        if (demo_now_ns() > next + 50000000u)
            next = demo_now_ns();

        tick++;
        if (MsgSendPulse(coid, -1, SENSOR_TICK_CODE, (int)tick) == -1) {
            if (errno == EINTR)
                continue;
            demo_log("SENSOR_TICK failed: %s; fusion gone, stopping", strerror(errno));
            break;
        }

        if (tick % TICKS_PER_FRAME == 0) {
            radar_frame_t frame;
            radar_ack_t ack;
            long rc;

            range_m -= SCENE_CLOSING_MPS * (float)(TICKS_PER_FRAME * SENSOR_TICK_PERIOD_US) / 1e6f;
            if (range_m < SCENE_RESET_RANGE_M)
                range_m = SCENE_START_RANGE_M;

            memset(&frame, 0, sizeof frame);
            frame.type = RADAR_FRAME_TYPE;
            frame.seq = ++seq;
            frame.range_m = range_m;
            frame.closing_mps = SCENE_CLOSING_MPS;

            memset(&ack, 0, sizeof ack);
            rc = MsgSend(coid, &frame, sizeof frame, &ack, sizeof ack);
            if (rc == -1) {
                if (errno == EINTR)
                    continue;
                failures++;
                demo_log("RADAR_FRAME %u failed: %s", (unsigned)seq, strerror(errno));
                if (errno == EBADF || errno == ESRCH)
                    break;
                continue;
            }
            if (ack.type != RADAR_ACK_TYPE || ack.seq != frame.seq)
                demo_log("unexpected ack for frame %u: type 0x%04x seq %u", (unsigned)seq,
                         (unsigned)ack.type, (unsigned)ack.seq);
            else
                acks++;
            if (demo_verbose)
                demo_log("frame %u range %.2f m closing %.1f m/s", (unsigned)seq,
                         (double)range_m, (double)SCENE_CLOSING_MPS);
        }
    }

    name_close(coid);
    demo_log("stopped: %u ticks, %u frames, %u acks, %u failures", (unsigned)tick,
             (unsigned)seq, (unsigned)acks, (unsigned)failures);
    return 0;
}
