/*
 * json.c - JSON Lines serialisation of engine events (PROTOCOL.md section 5).
 *
 * Output is always a single line of valid UTF-8 JSON: strings are escaped per RFC 8259,
 * invalid UTF-8 bytes become U+FFFD, floats use the shortest text that round-trips, and
 * NaN / infinity (which JSON cannot represent) are written as null.
 *
 * Return convention (both public functions): the full length the output needs, excluding
 * the NUL, like snprintf. If that is >= cap, buf holds a truncated NUL-terminated prefix.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "keel_internal.h"

typedef struct {
    char  *buf;
    size_t cap;
    size_t len;          /* bytes needed so far (may exceed cap) */
} jw;

static void jw_putn(jw *w, const char *s, size_t n)
{
    if (w->cap > 0 && w->len < w->cap - 1) {
        size_t room = w->cap - 1 - w->len;
        memcpy(w->buf + w->len, s, n < room ? n : room);
    }
    w->len += n;
}

static void jw_puts(jw *w, const char *s) { jw_putn(w, s, strlen(s)); }

static size_t jw_finish(jw *w)
{
    if (w->cap > 0)
        w->buf[w->len < w->cap ? w->len : w->cap - 1] = '\0';
    return w->len;
}

static void jw_u64(jw *w, uint64_t v)
{
    char t[24];
    snprintf(t, sizeof t, "%" PRIu64, v);
    jw_puts(w, t);
}

static void jw_i64(jw *w, int64_t v)
{
    char t[24];
    snprintf(t, sizeof t, "%" PRId64, v);
    jw_puts(w, t);
}

static void jw_double(jw *w, double d)
{
    char t[40];
    if (!isfinite(d)) {
        jw_puts(w, "null");
        return;
    }
    keel_format_double(d, t, sizeof t);
    jw_puts(w, t);
}

/* Length of a valid UTF-8 sequence starting at s (n bytes available), or 0 if invalid.
 * Rejects overlong forms, surrogates and code points above U+10FFFF. */
static size_t utf8_seq(const unsigned char *s, size_t n)
{
    unsigned char c = s[0];
    size_t need, i;
    unsigned char lo = 0x80, hi = 0xBF;

    if (c >= 0xC2 && c <= 0xDF) need = 1;
    else if (c >= 0xE0 && c <= 0xEF) {
        need = 2;
        if (c == 0xE0) lo = 0xA0;
        if (c == 0xED) hi = 0x9F;
    } else if (c >= 0xF0 && c <= 0xF4) {
        need = 3;
        if (c == 0xF0) lo = 0x90;
        if (c == 0xF4) hi = 0x8F;
    } else {
        return 0;
    }
    if (need >= n)
        return 0;
    if (s[1] < lo || s[1] > hi)
        return 0;
    for (i = 2; i <= need; i++)
        if (s[i] < 0x80 || s[i] > 0xBF)
            return 0;
    return need + 1;
}

static void jw_escaped(jw *w, const char *in, size_t n)
{
    const unsigned char *s = (const unsigned char *)in;
    size_t i = 0;
    static const char hex[] = "0123456789abcdef";

    while (i < n) {
        unsigned char c = s[i];
        if (c == '"') { jw_puts(w, "\\\""); i++; }
        else if (c == '\\') { jw_puts(w, "\\\\"); i++; }
        else if (c == '\n') { jw_puts(w, "\\n"); i++; }
        else if (c == '\r') { jw_puts(w, "\\r"); i++; }
        else if (c == '\t') { jw_puts(w, "\\t"); i++; }
        else if (c == '\b') { jw_puts(w, "\\b"); i++; }
        else if (c == '\f') { jw_puts(w, "\\f"); i++; }
        else if (c < 0x20) {
            char u[7] = { '\\', 'u', '0', '0', hex[c >> 4], hex[c & 15], 0 };
            jw_puts(w, u);
            i++;
        } else if (c < 0x80) {
            jw_putn(w, (const char *)&s[i], 1);
            i++;
        } else {
            size_t L = utf8_seq(s + i, n - i);
            if (L == 0) {
                jw_puts(w, "\\ufffd");
                i++;
            } else {
                jw_putn(w, (const char *)&s[i], L);
                i += L;
            }
        }
    }
}

/* "<key>":"<escaped value>" with a leading comma. Values are bounded by `max` so struct
 * arrays that were filled to the brim without a NUL are still safe. */
static void jw_kstr(jw *w, const char *key, const char *val, size_t max)
{
    jw_puts(w, ",\"");
    jw_puts(w, key);
    jw_puts(w, "\":\"");
    jw_escaped(w, val ? val : "", val ? keel_strnlen(val, max) : 0);
    jw_puts(w, "\"");
}

static void jw_key(jw *w, const char *key)
{
    jw_puts(w, ",\"");
    jw_puts(w, key);
    jw_puts(w, "\":");
}

static void jw_endpoint(jw *w, const char *key, const keel_endpoint *e, int full)
{
    jw_key(w, key);
    jw_puts(w, "{\"comp\":\"");
    jw_escaped(w, e->comp, keel_strnlen(e->comp, sizeof e->comp));
    jw_puts(w, "\",\"pid\":");
    jw_i64(w, e->pid);
    if (full) {
        jw_puts(w, ",\"tid\":");
        jw_i64(w, e->tid);
        jw_puts(w, ",\"prio\":");
        jw_i64(w, e->prio);
    }
    jw_puts(w, "}");
}

static void jw_payload(jw *w, const keel_event *ev)
{
    static const char hex[] = "0123456789abcdef";
    size_t i, n = ev->payload_len < KEEL_PAYLOAD_MAX ? ev->payload_len : KEEL_PAYLOAD_MAX;
    jw_key(w, "payload_hex");
    jw_puts(w, "\"");
    for (i = 0; i < n; i++) {
        char b[2];
        b[0] = hex[ev->payload[i] >> 4];
        b[1] = hex[ev->payload[i] & 15];
        jw_putn(w, b, 2);
    }
    jw_puts(w, "\"");
}

static void jw_decoded(jw *w, const keel_event *ev)
{
    size_t i, n = ev->decoded_count < KEEL_MAX_DECODED ? ev->decoded_count : KEEL_MAX_DECODED;
    jw_key(w, "decoded");
    jw_puts(w, "{");
    for (i = 0; i < n; i++) {
        const keel_decoded_field *d = &ev->decoded[i];
        if (i > 0)
            jw_puts(w, ",");
        jw_puts(w, "\"");
        jw_escaped(w, d->name, keel_strnlen(d->name, sizeof d->name));
        jw_puts(w, "\":");
        if (d->is_float)
            jw_double(w, d->f);
        else
            jw_i64(w, d->i);
    }
    jw_puts(w, "}");
}

static const char *kind_name(keel_event_kind k)
{
    switch (k) {
    case KEEL_EV_MSG:       return "msg";
    case KEEL_EV_REPLY:     return "reply";
    case KEEL_EV_PULSE:     return "pulse";
    case KEEL_EV_VIOLATION: return "violation";
    default:                return "log";
    }
}

size_t keel_event_to_json(const keel_event *ev, const char *run_id, char *buf, size_t cap)
{
    jw w;
    size_t i;

    w.buf = buf;
    w.cap = buf != NULL ? cap : 0;
    w.len = 0;
    if (ev == NULL) {
        jw_puts(&w, "{}");
        return jw_finish(&w);
    }

    jw_puts(&w, "{\"seq\":");
    jw_u64(&w, ev->seq);
    jw_puts(&w, ",\"t_ns\":");
    jw_u64(&w, ev->t_ns);
    jw_kstr(&w, "kind", kind_name(ev->kind), 16);
    jw_kstr(&w, "run_id", run_id ? run_id : "", 1024);
    jw_puts(&w, ",\"simulated\":false");

    switch (ev->kind) {
    case KEEL_EV_MSG:
        jw_kstr(&w, "service", ev->service, sizeof ev->service);
        jw_kstr(&w, "msg_id", ev->msg_id, sizeof ev->msg_id);
        jw_key(&w, "type");  jw_u64(&w, ev->type);
        jw_key(&w, "size");  jw_u64(&w, (uint64_t)ev->size);
        jw_endpoint(&w, "src", &ev->src, 1);
        jw_endpoint(&w, "dst", &ev->dst, 0);
        jw_payload(&w, ev);
        jw_decoded(&w, ev);
        jw_key(&w, "corr");  jw_u64(&w, ev->corr);
        break;

    case KEEL_EV_REPLY:
        jw_kstr(&w, "service", ev->service, sizeof ev->service);
        jw_kstr(&w, "msg_id", ev->msg_id, sizeof ev->msg_id);
        jw_key(&w, "type");  jw_u64(&w, ev->type);
        jw_key(&w, "size");  jw_u64(&w, (uint64_t)ev->size);
        jw_key(&w, "corr");  jw_u64(&w, ev->corr);
        jw_key(&w, "latency_ns");
        if (ev->latency_ns >= 0)
            jw_i64(&w, ev->latency_ns);
        else
            jw_puts(&w, "null");
        jw_key(&w, "status"); jw_i64(&w, ev->status);
        jw_payload(&w, ev);
        jw_decoded(&w, ev);
        jw_endpoint(&w, "src", &ev->src, 1);
        jw_endpoint(&w, "dst", &ev->dst, 0);
        break;

    case KEEL_EV_PULSE:
        jw_kstr(&w, "service", ev->service, sizeof ev->service);
        jw_kstr(&w, "pulse_id", ev->msg_id, sizeof ev->msg_id);
        jw_key(&w, "code");  jw_i64(&w, ev->pulse_code);
        jw_key(&w, "value"); jw_i64(&w, ev->pulse_value);
        jw_endpoint(&w, "src", &ev->src, 1);
        if (ev->interval_ns >= 0) {
            jw_key(&w, "interval_ns");
            jw_i64(&w, ev->interval_ns);
        }
        break;

    case KEEL_EV_VIOLATION:
        jw_kstr(&w, "rule", ev->rule, sizeof ev->rule);
        jw_kstr(&w, "severity", ev->severity == KEEL_SEV_WARNING ? "warning" : "error", 8);
        jw_kstr(&w, "service", ev->service, sizeof ev->service);
        jw_kstr(&w, "msg_id", ev->msg_id, sizeof ev->msg_id);
        if (ev->field[0] != '\0')
            jw_kstr(&w, "field", ev->field, sizeof ev->field);
        jw_kstr(&w, "expected", ev->expected, sizeof ev->expected);
        jw_kstr(&w, "observed", ev->observed, sizeof ev->observed);
        jw_kstr(&w, "message", ev->message, sizeof ev->message);
        jw_key(&w, "evidence");
        jw_puts(&w, "[");
        for (i = 0; i < ev->evidence_count && i < KEEL_MAX_EVIDENCE; i++) {
            if (i > 0)
                jw_puts(&w, ",");
            jw_u64(&w, ev->evidence[i]);
        }
        jw_puts(&w, "]");
        if (ev->corr != 0) {
            jw_key(&w, "corr");
            jw_u64(&w, ev->corr);
        }
        break;
    }
    jw_puts(&w, "}");
    return jw_finish(&w);
}

size_t keel_json_escape(const char *in, char *buf, size_t cap)
{
    jw w;
    w.buf = buf;
    w.cap = buf != NULL ? cap : 0;
    w.len = 0;
    if (in != NULL)
        jw_escaped(&w, in, strlen(in));
    return jw_finish(&w);
}
