/*
 * demo_util.h - small helpers shared by the brake-by-wire demo programs.
 * FOR DEMONSTRATION ONLY.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef KEEL_DEMO_UTIL_H
#define KEEL_DEMO_UTIL_H

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <sys/dispatch.h>
#include <sys/neutrino.h>

/* Set by SIGTERM/SIGINT. Installed without SA_RESTART so a blocked MsgReceive() or
 * MsgSend() returns -1/EINTR and the main loop can shut down cleanly. */
static volatile sig_atomic_t demo_stop;

static inline void demo_on_signal(int signo)
{
    (void)signo;
    demo_stop = 1;
}

static inline void demo_install_signals(void)
{
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = demo_on_signal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;                       /* no SA_RESTART on purpose */
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
}

static const char *demo_prog = "demo";
static int demo_verbose;

static inline void demo_log(const char *fmt, ...)
{
    va_list ap;
    char line[256];
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    /* One write per line keeps lines intact when keel-agent captures stdout. */
    fprintf(stdout, "%s: %s\n", demo_prog, line);
    fflush(stdout);
}

static inline uint64_t demo_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

static inline void demo_sleep_until(uint64_t when_ns)
{
    struct timespec ts;
    ts.tv_sec = (time_t)(when_ns / 1000000000u);
    ts.tv_nsec = (long)(when_ns % 1000000000u);
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR && !demo_stop)
        ;
}

/* Parse a bounded integer command-line value or exit with a usage error. */
static inline int demo_parse_int(const char *opt, const char *s, int lo, int hi)
{
    char *end = NULL;
    long v;
    errno = 0;
    v = strtol(s != NULL ? s : "", &end, 0);
    if (s == NULL || *s == '\0' || *end != '\0' || errno != 0 || v < lo || v > hi) {
        fprintf(stderr, "%s: %s expects an integer in [%d, %d]\n", demo_prog, opt, lo, hi);
        exit(2);
    }
    return (int)v;
}

/* Set the calling thread to `prio` under SCHED_RR (the QNX default policy). */
static inline int demo_set_my_priority(int prio)
{
    struct sched_param sp;
    int rc;
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = prio;
    rc = pthread_setschedparam(pthread_self(), SCHED_RR, &sp);
    if (rc != 0)
        fprintf(stderr, "%s: cannot set priority %d: %s\n", demo_prog, prio, strerror(rc));
    return rc;
}

/* Create a thread with an explicit (not inherited) policy and priority. */
static inline int demo_thread_create(pthread_t *t, int policy, int prio,
                                     void *(*fn)(void *), void *arg)
{
    pthread_attr_t attr;
    struct sched_param sp;
    int rc;

    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, policy);
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = prio;
    pthread_attr_setschedparam(&attr, &sp);
    rc = pthread_create(t, &attr, fn, arg);
    pthread_attr_destroy(&attr);
    return rc;
}

/* name_open() a service, retrying while its server is still starting.
 * Returns a connection id, or -1 if it did not appear within timeout_ms or on stop. */
static inline int demo_open_service(const char *service, int timeout_ms)
{
    uint64_t deadline = demo_now_ns() + (uint64_t)timeout_ms * 1000000u;
    for (;;) {
        int coid = name_open(service, 0);
        if (coid != -1)
            return coid;
        if (demo_stop || demo_now_ns() >= deadline) {
            fprintf(stderr, "%s: name_open(%s): %s\n", demo_prog, service, strerror(errno));
            return -1;
        }
        demo_sleep_until(demo_now_ns() + 20000000u);   /* 20 ms */
    }
}

/* Burn `us` microseconds of this thread's CPU time. Using the thread CPU-time clock means
 * time spent preempted does not count, exactly like real computation. */
static inline void demo_burn_cpu_us(unsigned us)
{
    struct timespec ts;
    clockid_t clk = CLOCK_THREAD_CPUTIME_ID;
    uint64_t start, target;

    if (clock_gettime(clk, &ts) != 0) {
        clk = CLOCK_MONOTONIC;
        clock_gettime(clk, &ts);
    }
    start = (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
    target = start + (uint64_t)us * 1000u;
    do {
        clock_gettime(clk, &ts);
    } while ((uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec < target);
}

#endif /* KEEL_DEMO_UTIL_H */
