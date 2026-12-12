/*
 * main.c - trace-agent entry point.
 *
 *   trace-agent [-p port] [-P drain_prio] [-R replay_prio] [-d shim_dir] [-t trace_dir]
 *              [-T tracelogger] [-v]
 *
 * Start-up: create the shared fault table (/trc_faults), remove stale rings left by a
 * previous agent that was killed, attach "trace/agent" for shim registration, then serve
 * the TCP control protocol. SIGTERM/SIGINT stop any run cleanly and exit.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

#include "agent.h"

agent_t g_agent;
volatile int g_quit;

#define DEFAULT_DRAIN_PRIO   50
#define DEFAULT_REPLAY_PRIO  20
#define DEFAULT_TRACE_DIR    "/tmp/trace"
#define SHM_DIR              "/dev/shmem"

/* ------------------------------------------------------------------ logging */

static void vlog(const char *fmt, va_list ap)
{
    char line[600];
    struct timespec ts;
    int n;
    clock_gettime(CLOCK_REALTIME, &ts);
    n = snprintf(line, sizeof line, "trace-agent[%ld.%03ld]: ", (long)ts.tv_sec,
                 ts.tv_nsec / 1000000L);
    if (n > 0 && (size_t)n < sizeof line)
        vsnprintf(line + n, sizeof line - (size_t)n, fmt, ap);
    fprintf(stderr, "%s\n", line);
}

void agent_log(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vlog(fmt, ap);
    va_end(ap);
}

void agent_debug(const char *fmt, ...)
{
    va_list ap;
    if (!g_agent.verbose)
        return;
    va_start(ap, fmt);
    vlog(fmt, ap);
    va_end(ap);
}

/* ------------------------------------------------------------------ start-up helpers */

static void usage(void)
{
    fprintf(stderr,
            "usage: trace-agent [options]\n"
            "  -p port        TCP control port (default %d)\n"
            "  -P prio        ring drain thread priority, SCHED_FIFO (default %d)\n"
            "  -R prio        replay sender priority (default %d, 0 = inherit)\n"
            "  -d dir         directory holding libtrace-shim.so (default: the agent's own)\n"
            "  -t dir         directory for kernel traces (default %s)\n"
            "  -T path        tracelogger executable (default: tracelogger in PATH)\n"
            "  -v             verbose logging\n",
            TRC_AGENT_PORT, DEFAULT_DRAIN_PRIO, DEFAULT_REPLAY_PRIO, DEFAULT_TRACE_DIR);
    exit(2);
}

static int parse_int_opt(const char *opt, const char *s, int lo, int hi)
{
    uint64_t v;
    if (trc_parse_u64(s, &v) != 0 || (int64_t)v < lo || (int64_t)v > hi) {
        fprintf(stderr, "trace-agent: %s expects a number in [%d, %d]\n", opt, lo, hi);
        exit(2);
    }
    return (int)v;
}

/* Directory of this executable (QNX: /proc/self/exefile holds its path). */
static void default_shim_dir(char *out, size_t cap)
{
    char exe[PATH_MAX];
    int fd = open("/proc/self/exefile", O_RDONLY);
    ssize_t n = -1;
    if (fd != -1) {
        n = read(fd, exe, sizeof exe - 1);
        close(fd);
    }
    if (n > 0) {
        char *slash;
        exe[n] = '\0';
        while (n > 0 && (exe[n - 1] == '\n' || exe[n - 1] == '\0'))
            exe[--n] = '\0';
        slash = strrchr(exe, '/');
        if (slash != NULL && slash != exe) {
            *slash = '\0';
            agent_strlcpy(out, exe, cap);
            return;
        }
    }
    agent_strlcpy(out, DEFAULT_TRACE_DIR, cap);
}

static int create_fault_table(void)
{
    int fd;
    void *p;
    trc_fault_table *t;

    shm_unlink(TRC_FAULTS_NAME);            /* left over from an agent that was killed */
    fd = shm_open(TRC_FAULTS_NAME, O_RDWR | O_CREAT | O_EXCL, 0666);
    if (fd == -1) {
        agent_log("shm_open(%s): %s", TRC_FAULTS_NAME, strerror(errno));
        return -1;
    }
    /* Components may run as other users; they need to read faults and claim them. */
    fchmod(fd, 0666);
    if (ftruncate(fd, (off_t)TRC_FAULTS_BYTES) != 0) {
        agent_log("ftruncate(%s): %s", TRC_FAULTS_NAME, strerror(errno));
        close(fd);
        shm_unlink(TRC_FAULTS_NAME);
        return -1;
    }
    p = mmap(NULL, TRC_FAULTS_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        agent_log("mmap(%s): %s", TRC_FAULTS_NAME, strerror(errno));
        shm_unlink(TRC_FAULTS_NAME);
        return -1;
    }
    t = (trc_fault_table *)p;
    memset(t, 0, TRC_FAULTS_BYTES);
    t->version = TRC_FAULTS_VERSION;
    __atomic_store_n(&t->magic, TRC_FAULTS_MAGIC, __ATOMIC_RELEASE);   /* valid last */
    g_agent.faults = t;
    return 0;
}

/* Rings are normally unlinked as soon as the agent maps them; only a crash in between
 * leaves one behind. Remove those so /dev/shmem does not fill up over time. */
static void remove_stale_rings(void)
{
    DIR *d = opendir(SHM_DIR);
    struct dirent *e;
    if (d == NULL)
        return;
    while ((e = readdir(d)) != NULL) {
        char name[TRC_RING_NAME_MAX + 2];
        if (strncmp(e->d_name, &TRC_RING_NAME_PREFIX[1], sizeof TRC_RING_NAME_PREFIX - 2) != 0)
            continue;
        snprintf(name, sizeof name, "/%s", e->d_name);
        if (shm_unlink(name) == 0)
            agent_debug("removed stale %s", name);
    }
    closedir(d);
}

static void build_info(void)
{
    struct utsname u;
    char host[256];
    jbuf j;

    memset(&u, 0, sizeof u);
    uname(&u);
    if (gethostname(host, sizeof host) != 0)
        agent_strlcpy(host, u.nodename, sizeof host);
    host[sizeof host - 1] = '\0';

    jb_init(&j);
    jb_begin(&j);
    jb_kstr(&j, "agent", "trace-agent");
    jb_kstr(&j, "version", TRC_AGENT_VERSION);
    jb_kstr(&j, "os", u.sysname[0] ? u.sysname : "QNX");
    jb_kstr(&j, "release", u.release);
    jb_kstr(&j, "arch", u.machine);
    jb_kstr(&j, "hostname", host);
    jb_end(&j);
    agent_strlcpy(g_agent.info_json, j.oom ? "{}" : j.buf, sizeof g_agent.info_json);
    jb_free(&j);
}

static void *signal_main(void *arg)
{
    sigset_t *set = (sigset_t *)arg;
    int sig = 0;
    for (;;) {
        if (sigwait(set, &sig) != 0)
            continue;
        agent_log("signal %d: shutting down", sig);
        g_quit = 1;
        run_request_stop();
        return NULL;
    }
}

/* ------------------------------------------------------------------ main */

int main(int argc, char **argv)
{
    char shim_dir[PATH_MAX] = "";
    sigset_t sigs;
    pthread_t sig_thread;
    int opt, rc;

    memset(&g_agent, 0, sizeof g_agent);
    g_agent.port = TRC_AGENT_PORT;
    g_agent.drain_prio = DEFAULT_DRAIN_PRIO;
    g_agent.replay_prio = DEFAULT_REPLAY_PRIO;
    agent_strlcpy(g_agent.trace_dir, DEFAULT_TRACE_DIR, sizeof g_agent.trace_dir);
    agent_strlcpy(g_agent.tracelogger, "tracelogger", sizeof g_agent.tracelogger);
    pthread_mutex_init(&g_agent.lock, NULL);

    while ((opt = getopt(argc, argv, "p:P:R:d:t:T:vh")) != -1) {
        switch (opt) {
        case 'p': g_agent.port = parse_int_opt("-p", optarg, 1, 65535); break;
        case 'P': g_agent.drain_prio = parse_int_opt("-P", optarg, 1, 255); break;
        case 'R': g_agent.replay_prio = parse_int_opt("-R", optarg, 0, 255); break;
        case 'd': agent_strlcpy(shim_dir, optarg, sizeof shim_dir); break;
        case 't': agent_strlcpy(g_agent.trace_dir, optarg, sizeof g_agent.trace_dir); break;
        case 'T': agent_strlcpy(g_agent.tracelogger, optarg, sizeof g_agent.tracelogger); break;
        case 'v': g_agent.verbose = 1; break;
        default: usage();
        }
    }
    if (optind != argc)
        usage();
    if (shim_dir[0] == '\0')
        default_shim_dir(shim_dir, sizeof shim_dir);
    if ((size_t)snprintf(g_agent.shim_path, sizeof g_agent.shim_path, "%s/libtrace-shim.so",
                         shim_dir) >= sizeof g_agent.shim_path) {
        fprintf(stderr, "trace-agent: shim directory path too long\n");
        return 2;
    }

    g_agent.pid = getpid();
    g_agent.start_ns = trc_mono_ns();
    if (geteuid() != 0)
        agent_log("warning: not running as root; name_attach, priorities above the "
                  "unprivileged limit and TraceEvent need the matching procmgr abilities");

    /* All threads inherit this mask; only signal_main receives these signals. */
    signal(SIGPIPE, SIG_IGN);
    sigemptyset(&sigs);
    sigaddset(&sigs, SIGTERM);
    sigaddset(&sigs, SIGINT);
    sigaddset(&sigs, SIGHUP);
    pthread_sigmask(SIG_BLOCK, &sigs, NULL);
    if (pthread_create(&sig_thread, NULL, signal_main, &sigs) != 0) {
        agent_log("cannot start signal thread");
        return 1;
    }
    pthread_detach(sig_thread);

    build_info();
    outq_init();
    if (create_fault_table() != 0)
        return 1;
    remove_stale_rings();
    if (registry_start() != 0) {
        shm_unlink(TRC_FAULTS_NAME);
        return 1;
    }
    agent_log("trace-agent %s, shim %s, drain priority %d, traces in %s", TRC_AGENT_VERSION,
              g_agent.shim_path, g_agent.drain_prio, g_agent.trace_dir);
    if (access(g_agent.shim_path, R_OK) != 0)
        agent_log("warning: %s not found; observed launches will be refused", g_agent.shim_path);

    rc = net_serve(g_agent.port);

    run_request_stop();
    run_wait();
    registry_stop();
    munmap(g_agent.faults, TRC_FAULTS_BYTES);
    shm_unlink(TRC_FAULTS_NAME);
    trc_contracts_free(g_agent.contracts);
    kidx_free(&g_agent.kidx);
    free(g_agent.kct_text);
    kst_free(g_agent.scenario);
    agent_log("stopped");
    return rc == 0 ? 0 : 1;
}
