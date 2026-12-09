/*
 * cpu_hog - periodic CPU load generator for the brake-by-wire demo. FOR DEMONSTRATION ONLY.
 *
 * Spins for -b milliseconds every -i milliseconds at priority -p (SCHED_FIFO), on one
 * thread per CPU by default so the load also bites on multi-core targets (QEMU -smp,
 * Raspberry Pi 5). All threads share one absolute schedule, so the bursts line up.
 * It does no message passing; scenarios usually launch it with observe: false.
 *
 * Phase step (-s): radar ticks every 10 ms on an absolute schedule and both programs wake
 * on the same system clock, so with an interval that is a multiple of 10 ms every burst
 * would start at the SAME offset after a tick for the whole run. Whether the demo's
 * priority inversion shows at all would then be decided by launch timing alone
 * (brake_ctrl is busy for ~3 ms of each 10 ms tick, so most runs would never catch it
 * mid-request). Each period is therefore interval + step: with the default 3 ms
 * (gcd(3, 10) = 1) the burst start visits every millisecond offset of the 10 ms tick
 * period once per 10 bursts, so 10 bursts (about 5 s at -i 500) always include bursts
 * that start while brake_ctrl is serving a request.
 *
 *   cpu_hog [-p prio] [-b burst_ms] [-i interval_ms] [-s step_ms] [-n threads] [-v]
 *     defaults: -p 30 -b 8 -i 500 -s 3 -n <online CPUs>   (-s 0: exact interval)
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "demo_util.h"

#define HOG_MAX_THREADS 64

static int opt_prio = 30;
static int opt_burst_ms = 8;
static int opt_interval_ms = 500;
static int opt_step_ms = 3;
static uint64_t schedule_start_ns;

static void *hog_thread(void *arg)
{
    long idx = (long)(intptr_t)arg;
    uint64_t next = schedule_start_ns;
    uint32_t bursts = 0;

    while (!demo_stop) {
        uint64_t end;
        next += (uint64_t)(opt_interval_ms + opt_step_ms) * 1000000u;
        demo_sleep_until(next);
        if (demo_stop)
            break;
        end = next + (uint64_t)opt_burst_ms * 1000000u;
        while (demo_now_ns() < end && !demo_stop)
            ;                               /* deliberate busy loop */
        bursts++;
        if (demo_verbose && idx == 0)
            demo_log("burst %u done", (unsigned)bursts);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    int i, nthreads = 0, started = 0;
    pthread_t th[HOG_MAX_THREADS];
    sigset_t block, old;
    long ncpu;

    demo_prog = "cpu_hog";
    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-p") == 0 && i + 1 < argc)
            opt_prio = demo_parse_int("-p", argv[++i], 1, 254);
        else if (strcmp(argv[i], "-b") == 0 && i + 1 < argc)
            opt_burst_ms = demo_parse_int("-b", argv[++i], 1, 60000);
        else if (strcmp(argv[i], "-i") == 0 && i + 1 < argc)
            opt_interval_ms = demo_parse_int("-i", argv[++i], 1, 600000);
        else if (strcmp(argv[i], "-s") == 0 && i + 1 < argc)
            opt_step_ms = demo_parse_int("-s", argv[++i], 0, 1000);
        else if (strcmp(argv[i], "-n") == 0 && i + 1 < argc)
            nthreads = demo_parse_int("-n", argv[++i], 1, HOG_MAX_THREADS);
        else if (strcmp(argv[i], "-v") == 0)
            demo_verbose = 1;
        else {
            fprintf(stderr, "usage: cpu_hog [-p prio] [-b burst_ms] [-i interval_ms] "
                            "[-s step_ms] [-n threads] [-v]\n");
            return 2;
        }
    }
    if (opt_burst_ms >= opt_interval_ms) {
        fprintf(stderr, "cpu_hog: burst (%d ms) must be shorter than interval (%d ms)\n",
                opt_burst_ms, opt_interval_ms);
        return 2;
    }
    if (nthreads == 0) {
        ncpu = sysconf(_SC_NPROCESSORS_ONLN);
        nthreads = ncpu > 0 ? (int)(ncpu < HOG_MAX_THREADS ? ncpu : HOG_MAX_THREADS) : 1;
    }

    demo_install_signals();
    schedule_start_ns = demo_now_ns();

    /* Workers must not take SIGTERM: the main thread handles it and they see demo_stop. */
    sigemptyset(&block);
    sigaddset(&block, SIGTERM);
    sigaddset(&block, SIGINT);
    pthread_sigmask(SIG_BLOCK, &block, &old);
    for (i = 0; i < nthreads; i++) {
        int rc = demo_thread_create(&th[i], SCHED_FIFO, opt_prio, hog_thread,
                                    (void *)(intptr_t)i);
        if (rc != 0) {
            fprintf(stderr, "cpu_hog: thread %d at priority %d: %s\n", i, opt_prio, strerror(rc));
            break;
        }
        started++;
    }
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    if (started == 0)
        return 1;

    demo_log("%d thread(s) at priority %d: %d ms burst every %d ms (+%d ms phase step)",
             started, opt_prio, opt_burst_ms, opt_interval_ms, opt_step_ms);
    while (!demo_stop)
        pause();

    /* Workers may be asleep until their next burst; returning from main ends the
     * process (and them) immediately, which is what a clean SIGTERM should do. */
    demo_log("stopped");
    return 0;
}
