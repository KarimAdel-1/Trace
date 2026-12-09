/*
 * outq.c - outbound queue to the connected host.
 *
 * Producers (the high-priority drain thread, the control thread, output capture) append
 * complete lines under a mutex and return immediately; a dedicated writer thread owns the
 * socket. This keeps a slow or stalled network from ever back-pressuring the drain thread,
 * which would distort timing on the target. If the host cannot keep up, the queue is
 * bounded: lines beyond OUTQ_LIMIT are dropped and counted, never blocked on.
 *
 * File chunks (FETCH_TRACE) are streamed by the writer straight from the file descriptor
 * so a large .kev never has to sit in memory.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "agent.h"

#define OUTQ_LIMIT        (32u * 1024u * 1024u)   /* queued event bytes */
#define OUTQ_CHUNK        (64u * 1024u)
#define OUTQ_FLUSH_MS     3000
#define OUTQ_SEND_TIMEOUT_MS 10000

#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif

typedef struct chunk {
    struct chunk *next;
    int    file_fd;          /* >= 0: stream `len` bytes from this fd */
    size_t len;              /* data bytes used, or file bytes */
    size_t cap;
    char   data[];
} chunk;

static struct {
    pthread_mutex_t lock;
    pthread_cond_t  cond;
    chunk          *head, *tail;
    size_t          queued;
    int             fd;
    int             attached;
    int             healthy;
    int             stopping;
    uint64_t        dropped;
    pthread_t       writer;
} q;

int outq_init(void)
{
    pthread_condattr_t ca;
    memset(&q, 0, sizeof q);
    q.fd = -1;
    pthread_mutex_init(&q.lock, NULL);
    pthread_condattr_init(&ca);
    pthread_condattr_setclock(&ca, CLOCK_MONOTONIC);
    pthread_cond_init(&q.cond, &ca);
    pthread_condattr_destroy(&ca);
    return 0;
}

static void free_chunks(void)
{
    chunk *c = q.head;
    while (c != NULL) {
        chunk *n = c->next;
        if (c->file_fd >= 0)
            close(c->file_fd);
        free(c);
        c = n;
    }
    q.head = q.tail = NULL;
    q.queued = 0;
}

/* Send all bytes, waiting (bounded) for socket buffer space. */
static int send_all(int fd, const char *p, size_t n)
{
    while (n > 0) {
        ssize_t w = send(fd, p, n, MSG_NOSIGNAL);
        if (w > 0) {
            p += w;
            n -= (size_t)w;
            continue;
        }
        if (w < 0 && errno == EINTR)
            continue;
        if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd pfd;
            pfd.fd = fd;
            pfd.events = POLLOUT;
            pfd.revents = 0;
            if (poll(&pfd, 1, OUTQ_SEND_TIMEOUT_MS) <= 0)
                return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

static int send_file(int sock, int fd, size_t len)
{
    char buf[16384];
    while (len > 0) {
        size_t want = len < sizeof buf ? len : sizeof buf;
        ssize_t r = read(fd, buf, want);
        if (r < 0 && errno == EINTR)
            continue;
        if (r <= 0) {
            /* The file shrank under us: pad so the host's byte count stays correct. */
            memset(buf, 0, want);
            r = (ssize_t)want;
        }
        if (send_all(sock, buf, (size_t)r) != 0)
            return -1;
        len -= (size_t)r;
    }
    return 0;
}

static void *writer_main(void *arg)
{
    (void)arg;
    pthread_mutex_lock(&q.lock);
    for (;;) {
        chunk *c;
        int rc;
        while (q.head == NULL && !q.stopping)
            pthread_cond_wait(&q.cond, &q.lock);
        if (q.head == NULL)
            break;                              /* stopping and fully flushed */
        c = q.head;
        q.head = c->next;
        if (q.head == NULL)
            q.tail = NULL;
        if (c->file_fd < 0)
            q.queued -= c->len;
        pthread_mutex_unlock(&q.lock);

        if (c->file_fd >= 0) {
            rc = send_file(q.fd, c->file_fd, c->len);
            close(c->file_fd);
        } else {
            rc = send_all(q.fd, c->data, c->len);
        }
        free(c);

        pthread_mutex_lock(&q.lock);
        pthread_cond_broadcast(&q.cond);        /* outq_detach() may be waiting to flush */
        if (rc != 0) {
            q.healthy = 0;
            free_chunks();
            break;
        }
    }
    pthread_mutex_unlock(&q.lock);
    return NULL;
}

void outq_attach(int fd)
{
    pthread_mutex_lock(&q.lock);
    free_chunks();
    q.fd = fd;
    q.attached = 1;
    q.healthy = 1;
    q.stopping = 0;
    q.dropped = 0;
    pthread_mutex_unlock(&q.lock);
    if (pthread_create(&q.writer, NULL, writer_main, NULL) != 0) {
        pthread_mutex_lock(&q.lock);
        q.attached = 0;
        q.healthy = 0;
        pthread_mutex_unlock(&q.lock);
    }
}

void outq_detach(void)
{
    struct timespec ts;
    int attached;

    pthread_mutex_lock(&q.lock);
    attached = q.attached;
    q.stopping = 1;
    pthread_cond_broadcast(&q.cond);
    /* Give the writer a bounded time to flush what is queued (e.g. the BYE ack). */
    clock_gettime(CLOCK_MONOTONIC, &ts);
    ts.tv_sec += OUTQ_FLUSH_MS / 1000;
    while (q.head != NULL && q.healthy) {
        if (pthread_cond_timedwait(&q.cond, &q.lock, &ts) == ETIMEDOUT)
            break;
    }
    if (q.head != NULL) {
        q.healthy = 0;
        free_chunks();
        shutdown(q.fd, SHUT_RDWR);              /* unblock a writer stuck in send() */
    }
    q.attached = 0;
    pthread_mutex_unlock(&q.lock);
    if (attached)
        pthread_join(q.writer, NULL);
    pthread_mutex_lock(&q.lock);
    free_chunks();
    q.fd = -1;
    pthread_mutex_unlock(&q.lock);
}

int outq_put_line(const char *data, size_t len)
{
    chunk *t;
    int rc = 0;

    pthread_mutex_lock(&q.lock);
    if (!q.attached || !q.healthy || q.stopping) {
        q.dropped++;
        rc = -1;
        goto out;
    }
    if (q.queued + len + 1 > OUTQ_LIMIT) {
        q.dropped++;
        rc = -1;
        goto out;
    }
    t = q.tail;
    if (t == NULL || t->file_fd >= 0 || t->cap - t->len < len + 1) {
        size_t cap = len + 1 > OUTQ_CHUNK ? len + 1 : OUTQ_CHUNK;
        chunk *c = (chunk *)malloc(sizeof *c + cap);
        if (c == NULL) {
            q.dropped++;
            rc = -1;
            goto out;
        }
        c->next = NULL;
        c->file_fd = -1;
        c->len = 0;
        c->cap = cap;
        if (q.tail != NULL)
            q.tail->next = c;
        else
            q.head = c;
        q.tail = c;
        t = c;
    }
    memcpy(t->data + t->len, data, len);
    t->data[t->len + len] = '\n';
    t->len += len + 1;
    q.queued += len + 1;
    pthread_cond_broadcast(&q.cond);
out:
    pthread_mutex_unlock(&q.lock);
    return rc;
}

int outq_put_file(int fd, size_t len)
{
    chunk *c;
    pthread_mutex_lock(&q.lock);
    if (!q.attached || !q.healthy || q.stopping) {
        pthread_mutex_unlock(&q.lock);
        close(fd);
        return -1;
    }
    c = (chunk *)malloc(sizeof *c);
    if (c == NULL) {
        pthread_mutex_unlock(&q.lock);
        close(fd);
        return -1;
    }
    c->next = NULL;
    c->file_fd = fd;
    c->len = len;
    c->cap = 0;
    if (q.tail != NULL)
        q.tail->next = c;
    else
        q.head = c;
    q.tail = c;
    pthread_cond_broadcast(&q.cond);
    pthread_mutex_unlock(&q.lock);
    return 0;
}

int outq_alive(void)
{
    int v;
    pthread_mutex_lock(&q.lock);
    v = q.attached && q.healthy;
    pthread_mutex_unlock(&q.lock);
    return v;
}

uint64_t outq_dropped(void)
{
    uint64_t v;
    pthread_mutex_lock(&q.lock);
    v = q.dropped;
    pthread_mutex_unlock(&q.lock);
    return v;
}
