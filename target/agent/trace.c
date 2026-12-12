/*
 * trace.c - kernel trace capture with tracelogger, and TraceEvent() markers.
 *
 * When a scenario says `trace on`, the agent runs
 *     tracelogger -w -n 0 -s <seconds> -f <trace_dir>/<run_id>.kev
 * for the run (wide mode, so user string events keep their text), stops it with SIGINT at
 * teardown so it flushes and closes the file, and reports the size in the `trace stopped`
 * event. The host then fetches the file with FETCH_TRACE. Only the latest trace is kept:
 * one is about 40 MB, and on the QEMU image the trace directory is RAM.
 *
 * Markers: every run start/end, mark, applied fault and violation is inserted into the
 * kernel trace as a _NTO_TRACE_INSERTUSRSTREVENT user event (codes TRC_TRACE_CODE_*), so
 * System Profiler shows Trace's evidence on the same timeline as scheduling and IPC.
 * TraceEvent() is harmless when no trace is running.
 *
 * tracelogger needs PROCMGR_AID_TRACE (root has it). Inserting user events with
 * _NTO_TRACE_INSERTUSRSTREVENT does not (QNX 8.0 TraceEvent() reference).
 *
 * tracelogger flags (8.0 utilities reference): -w wide events, -n 0 unlimited iterations
 * (the default stops after 32 buffers), -s <seconds> logging duration, -f <file> output.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <sys/neutrino.h>   /* TraceEvent() synopsis lists both headers */
#include <sys/trace.h>

#include "agent.h"

extern char **environ;

#define TRACE_STARTUP_NS   200000000ull   /* let tracelogger arm the kernel buffers */
#define TRACE_STOP_GRACE_MS 3000

static pid_t g_tl_pid = -1;
static char  g_tl_path[PATH_MAX];
static char  g_tl_log[PATH_MAX];

static int mkdir_p(const char *dir)
{
    char tmp[PATH_MAX];
    char *p;
    agent_strlcpy(tmp, dir, sizeof tmp);
    for (p = tmp + 1; *p != '\0'; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(tmp, 0755) != 0 && errno != EEXIST)
                return -1;
            *p = '/';
        }
    }
    return (mkdir(tmp, 0755) != 0 && errno != EEXIST) ? -1 : 0;
}

int trace_path_for(const char *run_id, char *path, size_t pathlen)
{
    if (!agent_valid_run_id(run_id))
        return -1;
    if ((size_t)snprintf(path, pathlen, "%s/%s.kev", g_agent.trace_dir, run_id) >= pathlen)
        return -1;
    return 0;
}

int trace_start(const char *run_id, uint32_t duration_ms, char *path, size_t pathlen,
                char *err, size_t errlen)
{
    char secs[32], logpath[PATH_MAX];
    char *argv[10];
    posix_spawn_file_actions_t fa;
    posix_spawnattr_t attr;
    sigset_t none, defs;
    int rc;

    if (g_tl_pid > 0) {
        snprintf(err, errlen, "tracelogger already running");
        return -1;
    }
    if (mkdir_p(g_agent.trace_dir) != 0) {
        snprintf(err, errlen, "cannot create %s: %s", g_agent.trace_dir, strerror(errno));
        return -1;
    }
    if (trace_path_for(run_id, path, pathlen) != 0) {
        snprintf(err, errlen, "trace path too long");
        return -1;
    }
    /* Files this agent wrote for its previous run; nothing else in the directory is touched. */
    if (g_tl_path[0] != '\0')
        unlink(g_tl_path);
    if (g_tl_log[0] != '\0')
        unlink(g_tl_log);
    g_tl_path[0] = g_tl_log[0] = '\0';
    unlink(path);
    if ((size_t)snprintf(logpath, sizeof logpath, "%s/%s.tracelogger.log", g_agent.trace_dir,
                         run_id) >= sizeof logpath) {
        snprintf(err, errlen, "trace log path too long");
        return -1;
    }
    /* A safety bound: run length plus a margin. Normally we stop it with SIGINT. */
    snprintf(secs, sizeof secs, "%u", (unsigned)(duration_ms / 1000u + 3u));

    /* -w wide events (user strings keep their text), -n 0 no buffer-count limit (the
     * default of 32 buffers can end a busy trace after well under a second), -s bound. */
    argv[0] = g_agent.tracelogger;
    argv[1] = "-w";
    argv[2] = "-n";
    argv[3] = "0";
    argv[4] = "-s";
    argv[5] = secs;
    argv[6] = "-f";
    argv[7] = path;
    argv[8] = NULL;

    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_addopen(&fa, 1, logpath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    posix_spawn_file_actions_adddup2(&fa, 1, 2);
    posix_spawnattr_init(&attr);
    sigemptyset(&none);
    posix_spawnattr_setsigmask(&attr, &none);
    sigemptyset(&defs);
    sigaddset(&defs, SIGPIPE);
    sigaddset(&defs, SIGINT);
    sigaddset(&defs, SIGTERM);
    posix_spawnattr_setsigdefault(&attr, &defs);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);

    rc = posix_spawnp(&g_tl_pid, g_agent.tracelogger, &fa, &attr, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&attr);
    if (rc != 0) {
        g_tl_pid = -1;
        snprintf(err, errlen, "cannot start %s: %s", g_agent.tracelogger, strerror(rc));
        return -1;
    }
    agent_strlcpy(g_tl_path, path, sizeof g_tl_path);
    agent_strlcpy(g_tl_log, logpath, sizeof g_tl_log);
    trc_sleep_until(trc_mono_ns() + TRACE_STARTUP_NS);
    {
        int status;
        if (waitpid(g_tl_pid, &status, WNOHANG) == g_tl_pid) {
            g_tl_pid = -1;
            snprintf(err, errlen, "tracelogger exited immediately (status %d); see %s "
                     "(needs PROCMGR_AID_TRACE and a kernel with instrumentation)",
                     WIFEXITED(status) ? WEXITSTATUS(status) : -1, logpath);
            return -1;
        }
    }
    agent_debug("tracelogger pid %d -> %s", (int)g_tl_pid, path);
    return 0;
}

long trace_stop(void)
{
    struct stat st;
    uint64_t deadline;
    int status, reaped = 0;

    if (g_tl_pid <= 0)
        return -1;
    kill(g_tl_pid, SIGINT);                  /* tracelogger flushes and exits on SIGINT */
    deadline = trc_mono_ns() + (uint64_t)TRACE_STOP_GRACE_MS * 1000000u;
    while (trc_mono_ns() < deadline) {
        pid_t w = waitpid(g_tl_pid, &status, WNOHANG);
        if (w == g_tl_pid || (w == -1 && errno == ECHILD)) {
            reaped = 1;
            break;
        }
        trc_sleep_until(trc_mono_ns() + 20000000u);
    }
    if (!reaped) {
        kill(g_tl_pid, SIGKILL);
        waitpid(g_tl_pid, &status, 0);
    }
    g_tl_pid = -1;
    if (stat(g_tl_path, &st) != 0)
        return -1;
    return (long)st.st_size;
}

void trace_marker(int code, const char *fmt, ...)
{
    char text[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    TraceEvent(_NTO_TRACE_INSERTUSRSTREVENT, code, text);
}
