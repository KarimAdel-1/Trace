/*
 * jsonw.c - minimal JSON object writer for agent-side events and acks.
 *
 * Output is always one line (no embedded newlines: control characters are escaped), as
 * the JSON Lines protocol requires. Allocation failures latch `oom` and stop output; the
 * caller then drops the line rather than sending broken JSON.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "agent.h"

void jb_init(jbuf *j)
{
    memset(j, 0, sizeof *j);
    j->first = 1;
}

void jb_free(jbuf *j)
{
    free(j->buf);
    memset(j, 0, sizeof *j);
}

static int jb_reserve(jbuf *j, size_t extra)
{
    size_t need, cap;
    char *nb;
    if (j->oom)
        return -1;
    need = j->len + extra + 1;
    if (need <= j->cap)
        return 0;
    cap = j->cap ? j->cap : 256;
    while (cap < need)
        cap *= 2;
    nb = (char *)realloc(j->buf, cap);
    if (nb == NULL) {
        j->oom = 1;
        return -1;
    }
    j->buf = nb;
    j->cap = cap;
    return 0;
}

void jb_rawn(jbuf *j, const char *s, size_t n)
{
    if (jb_reserve(j, n) != 0)
        return;
    memcpy(j->buf + j->len, s, n);
    j->len += n;
    j->buf[j->len] = '\0';
}

void jb_raw(jbuf *j, const char *s)
{
    jb_rawn(j, s, strlen(s));
}

void jb_begin(jbuf *j)
{
    jb_raw(j, "{");
    j->first = 1;
}

void jb_end(jbuf *j)
{
    jb_raw(j, "}");
    j->first = 0;
}

void jb_key(jbuf *j, const char *key)
{
    if (!j->first)
        jb_raw(j, ",");
    j->first = 0;
    jb_str(j, key);
    jb_raw(j, ":");
}

void jb_str(jbuf *j, const char *s)
{
    static const char hexd[] = "0123456789abcdef";
    const unsigned char *p = (const unsigned char *)(s != NULL ? s : "");
    jb_raw(j, "\"");
    for (; *p != '\0'; p++) {
        char esc[7];
        switch (*p) {
        case '"':  jb_raw(j, "\\\""); break;
        case '\\': jb_raw(j, "\\\\"); break;
        case '\n': jb_raw(j, "\\n"); break;
        case '\r': jb_raw(j, "\\r"); break;
        case '\t': jb_raw(j, "\\t"); break;
        default:
            if (*p < 0x20 || *p == 0x7f) {
                esc[0] = '\\'; esc[1] = 'u'; esc[2] = '0'; esc[3] = '0';
                esc[4] = hexd[*p >> 4]; esc[5] = hexd[*p & 15]; esc[6] = '\0';
                jb_raw(j, esc);
            } else {
                /* UTF-8 bytes >= 0x80 pass through unchanged. */
                jb_rawn(j, (const char *)p, 1);
            }
        }
    }
    jb_raw(j, "\"");
}

void jb_kstr(jbuf *j, const char *key, const char *val)
{
    jb_key(j, key);
    jb_str(j, val);
}

void jb_kint(jbuf *j, const char *key, int64_t v)
{
    char b[32];
    snprintf(b, sizeof b, "%" PRId64, v);
    jb_key(j, key);
    jb_raw(j, b);
}

void jb_kuint(jbuf *j, const char *key, uint64_t v)
{
    char b[32];
    snprintf(b, sizeof b, "%" PRIu64, v);
    jb_key(j, key);
    jb_raw(j, b);
}

void jb_knum(jbuf *j, const char *key, double v)
{
    char b[40];
    jb_key(j, key);
    if (isnan(v) || isinf(v)) {
        jb_raw(j, "null");                 /* JSON has no NaN/Inf */
        return;
    }
    if (v == (double)(int64_t)v && fabs(v) < 9.0e15)
        snprintf(b, sizeof b, "%" PRId64, (int64_t)v);
    else
        snprintf(b, sizeof b, "%.17g", v);
    jb_raw(j, b);
}

void jb_kbool(jbuf *j, const char *key, int v)
{
    jb_key(j, key);
    jb_raw(j, v ? "true" : "false");
}

void jb_knull(jbuf *j, const char *key)
{
    jb_key(j, key);
    jb_raw(j, "null");
}

void jb_kraw(jbuf *j, const char *key, const char *raw)
{
    jb_key(j, key);
    jb_raw(j, raw);
}

void jb_hex(jbuf *j, const void *data, size_t n)
{
    static const char hexd[] = "0123456789abcdef";
    const unsigned char *p = (const unsigned char *)data;
    size_t i;
    if (jb_reserve(j, 2 * n + 2) != 0)
        return;
    j->buf[j->len++] = '"';
    for (i = 0; i < n; i++) {
        j->buf[j->len++] = hexd[p[i] >> 4];
        j->buf[j->len++] = hexd[p[i] & 15];
    }
    j->buf[j->len++] = '"';
    j->buf[j->len] = '\0';
}
