/*
 * net.c - the agent control protocol on TCP port 7878 (PROTOCOL.md section 4).
 *
 * Host -> agent: ASCII command lines; LOAD and SCENARIO are followed by a body of the
 * given byte length. Agent -> host: JSON Lines. Every command gets exactly one ack, then
 * whatever events follow (a run's events, or a trace_blob header plus raw .kev bytes).
 *
 * One host session at a time. A new connection takes over an idle session (so a host
 * that crashed without BYE never locks the agent), but is refused while a run is in
 * progress. If the session's host disconnects during a run, the run is stopped and torn
 * down cleanly; the agent keeps serving.
 *
 * Uses the io-sock BSD socket API (link with -lsocket).
 *
 * SPDX-License-Identifier: Apache-2.0
 */
/* io-sock (SDP 8.0) headers do not pull in their prerequisites the way io-pkt's did
 * (8.0 migration guide), so <sys/types.h> and <sys/socket.h> come before the
 * <netinet/...> headers. */
#include <sys/types.h>
#include <sys/socket.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "agent.h"

#define NET_LINE_MAX   4096
#define NET_BODY_MAX   (4u * 1024u * 1024u)
#define NET_MAX_TOKENS 8

#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif

typedef struct {
    int    fd;
    char   buf[16384];
    size_t start, end;
} reader;

/* ------------------------------------------------------------------ input */

static int fill(reader *r)
{
    ssize_t n;
    if (r->start > 0) {
        memmove(r->buf, r->buf + r->start, r->end - r->start);
        r->end -= r->start;
        r->start = 0;
    }
    if (r->end == sizeof r->buf)
        return -1;
    do {
        n = recv(r->fd, r->buf + r->end, sizeof r->buf - r->end, 0);
    } while (n < 0 && errno == EINTR);
    if (n <= 0)
        return -1;
    r->end += (size_t)n;
    return 0;
}

/* Next line without its '\n' (and optional '\r'). Returns length, or -1 on EOF/error or
 * an over-long line. */
static int read_line(reader *r, char *out, size_t cap)
{
    for (;;) {
        char *nl = memchr(r->buf + r->start, '\n', r->end - r->start);
        if (nl != NULL) {
            size_t n = (size_t)(nl - (r->buf + r->start));
            if (n >= cap)
                return -1;
            memcpy(out, r->buf + r->start, n);
            if (n > 0 && out[n - 1] == '\r')
                n--;
            out[n] = '\0';
            r->start += (size_t)(nl - (r->buf + r->start)) + 1;
            return (int)n;
        }
        if (r->end - r->start >= cap)
            return -1;
        if (fill(r) != 0)
            return -1;
    }
}

static int read_exact(reader *r, char *out, size_t n)
{
    size_t got = 0;
    while (got < n) {
        size_t avail = r->end - r->start;
        if (avail == 0) {
            if (fill(r) != 0)
                return -1;
            continue;
        }
        if (avail > n - got)
            avail = n - got;
        memcpy(out + got, r->buf + r->start, avail);
        r->start += avail;
        got += avail;
    }
    return 0;
}

/* ------------------------------------------------------------------ acks */

static void ack(const char *cmd, int ok, const char *detail_or_error, const char *extra_key,
                const char *extra_raw)
{
    jbuf j;
    jb_init(&j);
    jb_begin(&j);
    jb_kstr(&j, "kind", "ack");
    jb_kstr(&j, "cmd", cmd);
    jb_kbool(&j, "ok", ok);
    if (detail_or_error != NULL)
        jb_kstr(&j, ok ? "detail" : "error", detail_or_error);
    if (extra_key != NULL && extra_raw != NULL)
        jb_kraw(&j, extra_key, extra_raw);
    jb_end(&j);
    if (!j.oom)
        outq_put_line(j.buf, j.len);
    jb_free(&j);
}

static void ack_ok(const char *cmd, const char *detail) { ack(cmd, 1, detail, NULL, NULL); }
static void ack_err(const char *cmd, const char *error) { ack(cmd, 0, error, NULL, NULL); }

/* ------------------------------------------------------------------ commands */

static void cmd_hello(char **t, int n)
{
    if (n != 2 || strcmp(t[1], KEEL_PROTOCOL) != 0) {
        char e[128];
        snprintf(e, sizeof e, "unsupported protocol '%s' (this agent speaks %s)",
                 n > 1 ? t[1] : "", KEEL_PROTOCOL);
        ack_err("HELLO", e);
        return;
    }
    ack("HELLO", 1, "keel-agent " KEEL_AGENT_VERSION, "info", g_agent.info_json);
}

static int read_body(reader *rd, const char *cmd, char **t, int n, char **body, size_t *len)
{
    uint64_t v;
    *body = NULL;
    if (n != 2 || keel_parse_u64(t[1], &v) != 0) {
        ack_err(cmd, "usage: <CMD> <nbytes> followed by the body");
        return 1;                            /* recoverable: no body was announced */
    }
    if (v > NET_BODY_MAX) {
        ack_err(cmd, "body too large");
        return -1;                           /* cannot resynchronise: drop the session */
    }
    *body = (char *)malloc(v + 1);
    if (*body == NULL) {
        ack_err(cmd, "out of memory");
        return -1;
    }
    if (read_exact(rd, *body, (size_t)v) != 0) {
        free(*body);
        *body = NULL;
        return -1;
    }
    (*body)[v] = '\0';
    *len = (size_t)v;
    return 0;
}

static void cmd_load(char *body, size_t len)
{
    keel_contracts *c = NULL;
    kct_index ix;
    char err[256], detail[64];
    size_t nsvc;

    if (run_is_active()) {
        ack_err("LOAD", "a run is active; STOP it first");
        free(body);
        return;
    }
    if (keel_contracts_parse(body, len, &c, err, sizeof err) != 0) {
        ack_err("LOAD", err);
        free(body);
        return;
    }
    if (kidx_build(body, len, &ix) != 0) {
        keel_contracts_free(c);
        ack_err("LOAD", "out of memory");
        free(body);
        return;
    }
    run_wait();                              /* a finished run may still reference the old set */
    pthread_mutex_lock(&g_agent.lock);
    keel_contracts_free(g_agent.contracts);
    kidx_free(&g_agent.kidx);
    free(g_agent.kct_text);
    g_agent.contracts = c;
    g_agent.kidx = ix;
    g_agent.kct_text = body;
    g_agent.kct_len = len;
    pthread_mutex_unlock(&g_agent.lock);

    nsvc = keel_contracts_service_count(c);
    snprintf(detail, sizeof detail, "%u service%s", (unsigned)nsvc, nsvc == 1 ? "" : "s");
    agent_log("loaded contracts: %s", detail);
    ack_ok("LOAD", detail);
}

static void cmd_scenario(char *body, size_t len)
{
    kst_scenario *s = NULL;
    char err[256], detail[256];

    if (run_is_active()) {
        ack_err("SCENARIO", "a run is active; STOP it first");
        free(body);
        return;
    }
    if (kst_parse(body, len, &s, err, sizeof err) != 0) {
        ack_err("SCENARIO", err);
        free(body);
        return;
    }
    free(body);
    run_wait();
    pthread_mutex_lock(&g_agent.lock);
    kst_free(g_agent.scenario);
    g_agent.scenario = s;
    pthread_mutex_unlock(&g_agent.lock);

    snprintf(detail, sizeof detail,
             "scenario %s: %u ms, %u launch, %u stub, %u fault, %u mark, %u send, "
             "%u expect (evaluated by host)",
             s->name, (unsigned)s->duration_ms, (unsigned)s->nlaunch, (unsigned)s->nstubs,
             (unsigned)s->nfaults, (unsigned)s->nmarks, (unsigned)s->nsends,
             (unsigned)s->nexpect);
    agent_log("%s", detail);
    ack_ok("SCENARIO", detail);
}

static void cmd_run(char **t, int n)
{
    run_t *r = NULL;
    char err[256], detail[96];
    if (n != 2) {
        ack_err("RUN", "usage: RUN <run_id>");
        return;
    }
    if (run_prepare(t[1], &r, err, sizeof err) != 0) {
        ack_err("RUN", err);
        return;
    }
    snprintf(detail, sizeof detail, "run %s started", t[1]);
    ack_ok("RUN", detail);
    run_launch(r);
}

static void cmd_status(void)
{
    char *s = run_status_json();
    ack("STATUS", 1, run_is_active() ? "running" : "idle", "status", s != NULL ? s : "{}");
    free(s);
}

static void cmd_fetch_trace(char **t, int n)
{
    char path[PATH_MAX], detail[64];
    struct stat st;
    jbuf j;
    int fd;

    if (n != 2 || trace_path_for(t[1], path, sizeof path) != 0) {
        ack_err("FETCH_TRACE", "usage: FETCH_TRACE <run_id>");
        return;
    }
    if (run_is_current(t[1])) {
        ack_err("FETCH_TRACE", "the trace is still being recorded");
        return;
    }
    fd = open(path, O_RDONLY);
    if (fd == -1 || fstat(fd, &st) != 0) {
        char e[160];
        snprintf(e, sizeof e, "no trace for run %s (%s)", t[1], strerror(errno));
        if (fd != -1)
            close(fd);
        ack_err("FETCH_TRACE", e);
        return;
    }
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    snprintf(detail, sizeof detail, "%lld bytes", (long long)st.st_size);
    ack_ok("FETCH_TRACE", detail);

    jb_init(&j);
    jb_begin(&j);
    jb_kstr(&j, "kind", "trace_blob");
    jb_kstr(&j, "run_id", t[1]);
    jb_kint(&j, "nbytes", (int64_t)st.st_size);
    jb_end(&j);
    outq_put_line(j.buf, j.len);
    jb_free(&j);
    outq_put_file(fd, (size_t)st.st_size);
}

/* ------------------------------------------------------------------ session */

static struct {
    pthread_mutex_t lock;
    int             fd;
    int             active;      /* session thread is serving a host        */
    int             joinable;    /* session thread exists and needs joining */
    pthread_t       thread;
} g_sess = { .lock = PTHREAD_MUTEX_INITIALIZER, .fd = -1 };

static void *session_main(void *arg)
{
    reader *rd = (reader *)calloc(1, sizeof *rd);
    char line[NET_LINE_MAX];
    int fd = (int)(intptr_t)arg;

    if (rd == NULL)
        goto done;
    rd->fd = fd;
    outq_attach(fd);
    agent_log("host connected");

    for (;;) {
        char *t[NET_MAX_TOKENS];
        int n = read_line(rd, line, sizeof line);
        if (n < 0)
            break;
        n = keel_tokenize(line, t, NET_MAX_TOKENS);
        if (n == 0)
            continue;
        if (n > NET_MAX_TOKENS) {
            ack_err(t[0], "too many arguments");
            continue;
        }
        if (strcmp(t[0], "HELLO") == 0) {
            cmd_hello(t, n);
        } else if (strcmp(t[0], "LOAD") == 0 || strcmp(t[0], "SCENARIO") == 0) {
            char *body = NULL;
            size_t len = 0;
            int is_load = t[0][0] == 'L';
            int rc = read_body(rd, is_load ? "LOAD" : "SCENARIO", t, n, &body, &len);
            if (rc < 0)
                break;
            if (rc == 0) {
                if (is_load)
                    cmd_load(body, len);
                else
                    cmd_scenario(body, len);
            }
        } else if (strcmp(t[0], "RUN") == 0) {
            cmd_run(t, n);
        } else if (strcmp(t[0], "STOP") == 0) {
            if (!run_is_active()) {
                ack_err("STOP", "no active run");
            } else {
                run_request_stop();
                ack_ok("STOP", "stopping");
            }
        } else if (strcmp(t[0], "STATUS") == 0) {
            cmd_status();
        } else if (strcmp(t[0], "FETCH_TRACE") == 0) {
            cmd_fetch_trace(t, n);
        } else if (strcmp(t[0], "BYE") == 0) {
            ack_ok("BYE", "bye");
            break;
        } else {
            char e[96];
            snprintf(e, sizeof e, "unknown command '%.40s'", t[0]);
            ack_err(t[0], e);
        }
        if (!outq_alive())
            break;                           /* host stopped reading */
    }

    if (run_is_active()) {
        agent_log("host left during a run: stopping it");
        run_request_stop();
    }
    run_wait();
    outq_detach();
    agent_log("host disconnected");
done:
    free(rd);
    close(fd);
    pthread_mutex_lock(&g_sess.lock);
    g_sess.active = 0;
    g_sess.fd = -1;
    pthread_mutex_unlock(&g_sess.lock);
    return NULL;
}

static void refuse(int fd, const char *why)
{
    char line[256];
    int n = snprintf(line, sizeof line,
                     "{\"kind\":\"ack\",\"cmd\":\"HELLO\",\"ok\":false,\"error\":\"%s\"}\n", why);
    if (n > 0)
        (void)!send(fd, line, (size_t)n, MSG_NOSIGNAL);
    close(fd);
}

static void configure_socket(int fd)
{
    int one = 1;
    struct timeval tv;
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof one);
    tv.tv_sec = 10;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
}

int net_serve(int port)
{
    struct sockaddr_in addr;
    int lfd, one = 1;

    lfd = socket(AF_INET, SOCK_STREAM, 0);
    if (lfd == -1) {
        agent_log("socket: %s (is io-sock running?)", strerror(errno));
        return -1;
    }
    fcntl(lfd, F_SETFD, FD_CLOEXEC);
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((uint16_t)port);
    if (bind(lfd, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(lfd, 4) != 0) {
        agent_log("bind/listen on port %d: %s", port, strerror(errno));
        close(lfd);
        return -1;
    }
    agent_log("listening on TCP port %d", port);

    while (!g_quit) {
        struct pollfd pfd;
        int fd, rc, active;

        pfd.fd = lfd;
        pfd.events = POLLIN;
        pfd.revents = 0;
        rc = poll(&pfd, 1, 200);
        if (rc <= 0)
            continue;
        fd = accept(lfd, NULL, NULL);
        if (fd == -1)
            continue;
        configure_socket(fd);

        pthread_mutex_lock(&g_sess.lock);
        active = g_sess.active;
        pthread_mutex_unlock(&g_sess.lock);
        if (active) {
            if (run_is_active()) {
                refuse(fd, "busy: a run is in progress for another host");
                continue;
            }
            agent_log("new host connection replaces the idle session");
            pthread_mutex_lock(&g_sess.lock);
            if (g_sess.fd >= 0)
                shutdown(g_sess.fd, SHUT_RDWR);
            pthread_mutex_unlock(&g_sess.lock);
        }
        if (g_sess.joinable) {
            pthread_join(g_sess.thread, NULL);   /* the previous session has ended */
            g_sess.joinable = 0;
        }

        pthread_mutex_lock(&g_sess.lock);
        g_sess.fd = fd;
        g_sess.active = 1;
        if (pthread_create(&g_sess.thread, NULL, session_main, (void *)(intptr_t)fd) != 0) {
            g_sess.active = 0;
            g_sess.fd = -1;
            pthread_mutex_unlock(&g_sess.lock);
            refuse(fd, "agent out of resources");
            continue;
        }
        g_sess.joinable = 1;
        pthread_mutex_unlock(&g_sess.lock);
    }

    pthread_mutex_lock(&g_sess.lock);
    if (g_sess.active && g_sess.fd >= 0)
        shutdown(g_sess.fd, SHUT_RDWR);
    pthread_mutex_unlock(&g_sess.lock);
    if (g_sess.joinable) {
        pthread_join(g_sess.thread, NULL);
        g_sess.joinable = 0;
    }
    close(lfd);
    return 0;
}
