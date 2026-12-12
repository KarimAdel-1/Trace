/*
 * spawn.c - launching, watching and terminating scenario components.
 *
 * Components are started with posix_spawn():
 *   - environment: the agent's, minus any LD_PRELOAD / TRC_*, plus
 *       LD_PRELOAD=<shim>   (only when observe is 1)
 *       TRACE_COMP=<name>    (the shim records under this component name)
 *       TRACE_RUN_ID=<id>
 *   - priority: POSIX_SPAWN_SETSCHEDPARAM when the scenario gives one
 *   - process group: a new one per component, so teardown also reaches grandchildren
 *   - signals: default dispositions and an empty mask (the agent ignores SIGPIPE, and
 *     ignored signals would otherwise be inherited)
 *   - stdin /dev/null; stdout/stderr are pipes read by the output thread and forwarded as
 *     `log` events ("info" for stdout, "warn" for stderr)
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "agent.h"

extern char **environ;

#define OUT_LINE_MAX 400

/* ------------------------------------------------------------------ spawning */

static int env_skip(const char *e)
{
    return strncmp(e, "LD_PRELOAD=", 11) == 0 || strncmp(e, "TRACE_", sizeof "TRACE_" - 1) == 0;
}

static char **build_env(const kst_launch *l, const char *run_id)
{
    size_t n = 0, i, k = 0;
    char **env;
    char buf[PATH_MAX + 32];

    while (environ != NULL && environ[n] != NULL)
        n++;
    env = (char **)calloc(n + 4, sizeof *env);
    if (env == NULL)
        return NULL;
    for (i = 0; i < n; i++)
        if (!env_skip(environ[i]))
            env[k++] = environ[i];               /* borrowed, not freed */
    if (l->observe) {
        snprintf(buf, sizeof buf, "LD_PRELOAD=%s", g_agent.shim_path);
        env[k++] = strdup(buf);
    }
    snprintf(buf, sizeof buf, "TRACE_COMP=%s", l->comp);
    env[k++] = strdup(buf);
    snprintf(buf, sizeof buf, "TRACE_RUN_ID=%s", run_id);
    env[k++] = strdup(buf);
    env[k] = NULL;
    for (i = k - (l->observe ? 3u : 2u); i < k; i++)
        if (env[i] == NULL) {
            /* strdup failed: leave a hole-free array and fail the spawn. */
            size_t j;
            for (j = k - (l->observe ? 3u : 2u); j < k; j++)
                free(env[j]);
            free(env);
            return NULL;
        }
    return env;
}

static void free_env(char **env, int observe)
{
    size_t n = 0, i;
    if (env == NULL)
        return;
    while (env[n] != NULL)
        n++;
    for (i = n - (observe ? 3u : 2u); i < n; i++)
        free(env[i]);
    free(env);
}

static int cloexec_pipe(int fds[2])
{
    if (pipe(fds) != 0)
        return -1;
    fcntl(fds[0], F_SETFD, FD_CLOEXEC);
    fcntl(fds[1], F_SETFD, FD_CLOEXEC);
    return 0;
}

int spawn_component(run_t *r, const kst_launch *l, spawn_child *c, char *err, size_t errlen)
{
    posix_spawn_file_actions_t fa;
    posix_spawnattr_t attr;
    sigset_t none, defs;
    struct sched_param sp;
    char *argv[KST_MAX_ARGS + 2];
    char **env;
    int out[2] = { -1, -1 }, errp[2] = { -1, -1 };
    short flags = POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF;
    int i, rc;
    pid_t pid;

    memset(c, 0, sizeof *c);
    c->out_fd = c->err_fd = -1;
    agent_strlcpy(c->comp, l->comp, sizeof c->comp);
    c->priority = l->priority;
    c->observe = l->observe;

    argv[0] = (char *)l->path;
    for (i = 0; i < l->nargs; i++)
        argv[i + 1] = (char *)l->args[i];
    argv[l->nargs + 1] = NULL;

    env = build_env(l, run_id_of(r));
    if (env == NULL) {
        snprintf(err, errlen, "out of memory");
        return -1;
    }
    if (cloexec_pipe(out) != 0 || cloexec_pipe(errp) != 0) {
        snprintf(err, errlen, "pipe: %s", strerror(errno));
        if (out[0] >= 0) {
            close(out[0]);
            close(out[1]);
        }
        free_env(env, l->observe);
        return -1;
    }

    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_adddup2(&fa, out[1], 1);
    posix_spawn_file_actions_adddup2(&fa, errp[1], 2);

    posix_spawnattr_init(&attr);
    sigemptyset(&none);
    posix_spawnattr_setsigmask(&attr, &none);
    sigemptyset(&defs);
    sigaddset(&defs, SIGPIPE);
    sigaddset(&defs, SIGTERM);
    sigaddset(&defs, SIGINT);
    sigaddset(&defs, SIGCHLD);
    sigaddset(&defs, SIGHUP);
    posix_spawnattr_setsigdefault(&attr, &defs);
    posix_spawnattr_setpgroup(&attr, 0);
    if (l->priority > 0) {
        memset(&sp, 0, sizeof sp);
        sp.sched_priority = l->priority;
        posix_spawnattr_setschedparam(&attr, &sp);
        flags |= POSIX_SPAWN_SETSCHEDPARAM;
    }
    posix_spawnattr_setflags(&attr, flags);

    rc = posix_spawn(&pid, l->path, &fa, &attr, argv, env);

    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&attr);
    free_env(env, l->observe);
    close(out[1]);
    close(errp[1]);
    if (rc != 0) {
        snprintf(err, errlen, "posix_spawn(%s): %s", l->path, strerror(rc));
        close(out[0]);
        close(errp[0]);
        return -1;
    }
    fcntl(out[0], F_SETFL, O_NONBLOCK);
    fcntl(errp[0], F_SETFL, O_NONBLOCK);
    c->pid = pid;
    c->alive = 1;
    c->out_fd = out[0];
    c->err_fd = errp[0];
    agent_debug("spawned %s pid %d%s", l->comp, (int)pid, l->observe ? " (observed)" : "");
    return 0;
}

/* ------------------------------------------------------------------ reaping */

static void report_exit(run_t *r, spawn_child *c, int status)
{
    c->alive = 0;
    if (WIFEXITED(status))
        run_component_event(r, c->comp, c->pid, "exited", 0, 1, WEXITSTATUS(status), 0);
    else if (WIFSIGNALED(status))
        run_component_event(r, c->comp, c->pid, "exited", 0, 1, 128 + WTERMSIG(status),
                            WTERMSIG(status));
    else
        run_component_event(r, c->comp, c->pid, "exited", 0, 0, 0, 0);
}

int spawn_reap(run_t *r, spawn_child *kids, size_t n)
{
    size_t i;
    int alive = 0;
    for (i = 0; i < n; i++) {
        int status;
        pid_t w;
        if (!kids[i].alive)
            continue;
        w = waitpid(kids[i].pid, &status, WNOHANG);
        if (w == kids[i].pid)
            report_exit(r, &kids[i], status);
        else if (w == -1 && errno == ECHILD)
            kids[i].alive = 0;                   /* already reaped elsewhere */
        else
            alive++;
    }
    return alive;
}

void spawn_terminate(run_t *r, spawn_child *kids, size_t n, int grace_ms)
{
    size_t i;
    uint64_t deadline;

    for (i = 0; i < n; i++)
        if (kids[i].alive && kill(-kids[i].pid, SIGTERM) == -1)
            kill(kids[i].pid, SIGTERM);
    deadline = trc_mono_ns() + (uint64_t)grace_ms * 1000000u;
    while (spawn_reap(r, kids, n) > 0 && trc_mono_ns() < deadline)
        trc_sleep_until(trc_mono_ns() + 10000000u);

    for (i = 0; i < n; i++) {
        int status;
        if (!kids[i].alive)
            continue;
        run_log(r, "warn", "%s (pid %d) ignored SIGTERM; sending SIGKILL", kids[i].comp,
                (int)kids[i].pid);
        if (kill(-kids[i].pid, SIGKILL) == -1)
            kill(kids[i].pid, SIGKILL);
        if (waitpid(kids[i].pid, &status, 0) == kids[i].pid)
            report_exit(r, &kids[i], status);
        else
            kids[i].alive = 0;
    }
}

/* ------------------------------------------------------------------ output capture */

typedef struct {
    int    fd;
    int    is_err;
    char   comp[TRC_NAME_MAX];
    char   line[OUT_LINE_MAX + 1];
    size_t len;
} out_stream;

static struct {
    pthread_t     thread;
    int           started;
    volatile int  stop;
    run_t        *run;
    out_stream    s[2 * KST_MAX_LAUNCH];
    int           n;
} g_out;

static void flush_line(out_stream *s)
{
    if (s->len == 0)
        return;
    s->line[s->len] = '\0';
    run_log(g_out.run, s->is_err ? "warn" : "info", "[%s] %s", s->comp, s->line);
    s->len = 0;
}

/* Read what is available: 1 = got data, 2 = nothing right now, 0 = EOF or error. */
static int pump(out_stream *s)
{
    char buf[1024];
    ssize_t n = read(s->fd, buf, sizeof buf);
    ssize_t i;
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
        return 2;
    if (n <= 0)
        return 0;
    for (i = 0; i < n; i++) {
        char ch = buf[i];
        if (ch == '\n') {
            flush_line(s);
        } else if (ch != '\r') {
            if (s->len == OUT_LINE_MAX)
                flush_line(s);                   /* split very long lines */
            s->line[s->len++] = ch;
        }
    }
    return 1;
}

static void *output_main(void *arg)
{
    (void)arg;
    for (;;) {
        struct pollfd pfd[2 * KST_MAX_LAUNCH];
        int map[2 * KST_MAX_LAUNCH];
        int i, np = 0, rc;

        for (i = 0; i < g_out.n; i++)
            if (g_out.s[i].fd >= 0) {
                pfd[np].fd = g_out.s[i].fd;
                pfd[np].events = POLLIN;
                pfd[np].revents = 0;
                map[np++] = i;
            }
        if (np == 0)
            break;                               /* every component closed its output */
        rc = poll(pfd, (nfds_t)np, 100);
        if (rc < 0 && errno != EINTR)
            break;
        for (i = 0; i < np && rc > 0; i++) {
            out_stream *s = &g_out.s[map[i]];
            if (pfd[i].revents == 0)
                continue;
            if (pump(s) == 0) {
                flush_line(s);
                close(s->fd);
                s->fd = -1;
            }
        }
        if (rc == 0 && g_out.stop)
            break;                               /* idle after teardown: nothing more */
    }
    for (int i = 0; i < g_out.n; i++)
        if (g_out.s[i].fd >= 0) {
            while (pump(&g_out.s[i]) == 1)
                ;                                /* take whatever is still buffered */
            flush_line(&g_out.s[i]);
            close(g_out.s[i].fd);
            g_out.s[i].fd = -1;
        }
    return NULL;
}

int spawn_output_start(run_t *r, spawn_child *kids, size_t n)
{
    size_t i;
    memset(&g_out, 0, sizeof g_out);
    g_out.run = r;
    for (i = 0; i < n; i++) {
        out_stream *o = &g_out.s[g_out.n++];
        o->fd = kids[i].out_fd;
        agent_strlcpy(o->comp, kids[i].comp, sizeof o->comp);
        kids[i].out_fd = -1;
        o = &g_out.s[g_out.n++];
        o->fd = kids[i].err_fd;
        o->is_err = 1;
        agent_strlcpy(o->comp, kids[i].comp, sizeof o->comp);
        kids[i].err_fd = -1;
    }
    if (pthread_create(&g_out.thread, NULL, output_main, NULL) != 0) {
        for (i = 0; i < (size_t)g_out.n; i++)
            if (g_out.s[i].fd >= 0)
                close(g_out.s[i].fd);
        g_out.n = 0;
        return -1;
    }
    g_out.started = 1;
    return 0;
}

void spawn_output_stop(void)
{
    if (!g_out.started)
        return;
    g_out.stop = 1;
    pthread_join(g_out.thread, NULL);
    g_out.started = 0;
}
