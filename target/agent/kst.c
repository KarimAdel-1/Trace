/*
 * kst.c - KST v1 scenario parser (PROTOCOL.md section 3) plus the KCT/KST lexer helpers.
 *
 * The host compiles scenario YAML to KST; this parser is deliberately strict so that a
 * malformed scenario is rejected at SCENARIO time with "line N: reason" instead of
 * misbehaving during a run. `expect` lines are validated and counted but not used: the
 * host evaluates them after the run.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "agent.h"

#define KST_MAX_TOKENS (8 + KST_MAX_ARGS)

/* ------------------------------------------------------------------ lexer helpers */

int keel_tokenize(char *line, char **tok, int max)
{
    int n = 0;
    char *p = line;
    char *hash = strchr(line, '#');
    if (hash != NULL)
        *hash = '\0';
    while (*p != '\0') {
        while (*p == ' ' || *p == '\t' || *p == '\r')
            *p++ = '\0';
        if (*p == '\0')
            break;
        if (n == max)
            return max + 1;                     /* caller reports "too many tokens" */
        tok[n++] = p;
        while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\r')
            p++;
    }
    return n;
}

int keel_parse_number(const char *s, double *out)
{
    char *end = NULL;
    double v;
    if (s == NULL || *s == '\0')
        return -1;
    errno = 0;
    if ((s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) ||
        (s[0] == '-' && s[1] == '0' && (s[2] == 'x' || s[2] == 'X'))) {
        long long ll = strtoll(s, &end, 16);
        v = (double)ll;
    } else {
        v = strtod(s, &end);
    }
    if (end == s || *end != '\0' || errno == ERANGE || isnan(v))
        return -1;
    *out = v;
    return 0;
}

int keel_parse_u64(const char *s, uint64_t *out)
{
    char *end = NULL;
    unsigned long long v;
    if (s == NULL || *s == '\0' || *s == '-')
        return -1;
    errno = 0;
    v = strtoull(s, &end, 0);
    if (end == s || *end != '\0' || errno == ERANGE)
        return -1;
    *out = (uint64_t)v;
    return 0;
}

void agent_strlcpy(char *dst, const char *src, size_t cap)
{
    size_t n;
    if (cap == 0)
        return;
    n = src != NULL ? strlen(src) : 0;
    if (n >= cap)
        n = cap - 1;
    if (n > 0)
        memcpy(dst, src, n);
    dst[n] = '\0';
}

int agent_valid_run_id(const char *s)
{
    size_t n = 0;
    if (s == NULL)
        return 0;
    for (; s[n] != '\0'; n++) {
        unsigned char c = (unsigned char)s[n];
        if (!(isalnum(c) || c == '_' || c == '-'))
            return 0;
    }
    return n >= 1 && n <= 40;
}

/* ------------------------------------------------------------------ parser */

static const struct { const char *name; int kind; } fault_kinds[] = {
    { "delay_us", KEEL_FAULT_DELAY },
    { "drop", KEEL_FAULT_DROP },
    { "corrupt", KEEL_FAULT_CORRUPT },
    { "duplicate", KEEL_FAULT_DUPLICATE },
};

const char *kst_fault_kind_name(int kind)
{
    size_t i;
    for (i = 0; i < sizeof fault_kinds / sizeof fault_kinds[0]; i++)
        if (fault_kinds[i].kind == kind)
            return fault_kinds[i].name;
    return "?";
}

typedef struct {
    int    line;
    char  *err;
    size_t errlen;
} kst_ctx;

static int fail(kst_ctx *c, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static int fail(kst_ctx *c, const char *fmt, ...)
{
    char msg[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    snprintf(c->err, c->errlen, "line %d: %s", c->line, msg);
    return -1;
}

static int copy_checked(kst_ctx *c, char *dst, size_t cap, const char *src, const char *what)
{
    if (strlen(src) >= cap)
        return fail(c, "%s too long (max %u characters)", what, (unsigned)(cap - 1));
    memcpy(dst, src, strlen(src) + 1);
    return 0;
}

static int parse_u32(kst_ctx *c, const char *s, uint32_t *out, const char *what)
{
    uint64_t v;
    if (keel_parse_u64(s, &v) != 0 || v > UINT32_MAX)
        return fail(c, "bad %s '%s'", what, s);
    *out = (uint32_t)v;
    return 0;
}

static int hexval(char ch)
{
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
    return -1;
}

static int parse_line(kst_ctx *c, kst_scenario *s, char **t, int n, int *ended)
{
    const char *kw = t[0];

    if (strcmp(kw, "name") == 0) {
        if (n != 2)
            return fail(c, "usage: name <scenario-name>");
        return copy_checked(c, s->name, sizeof s->name, t[1], "scenario name");
    }
    if (strcmp(kw, "duration_ms") == 0) {
        if (n != 2 || parse_u32(c, t[1], &s->duration_ms, "duration_ms") != 0)
            return n != 2 ? fail(c, "usage: duration_ms <n>") : -1;
        if (s->duration_ms == 0 || s->duration_ms > 24u * 3600u * 1000u)
            return fail(c, "duration_ms must be between 1 and 86400000");
        return 0;
    }
    if (strcmp(kw, "trace") == 0) {
        if (n != 2 || (strcmp(t[1], "on") != 0 && strcmp(t[1], "off") != 0))
            return fail(c, "usage: trace on|off");
        s->trace = strcmp(t[1], "on") == 0;
        return 0;
    }
    if (strcmp(kw, "launch") == 0) {
        kst_launch *l;
        int i;
        if (n < 5)
            return fail(c, "usage: launch <component> <priority|-> <observe:1|0> <path> [args...]");
        if (s->nlaunch == KST_MAX_LAUNCH)
            return fail(c, "too many launch lines (max %d)", KST_MAX_LAUNCH);
        if (n - 5 > KST_MAX_ARGS)
            return fail(c, "too many arguments (max %d)", KST_MAX_ARGS);
        l = &s->launch[s->nlaunch];
        memset(l, 0, sizeof *l);
        if (copy_checked(c, l->comp, sizeof l->comp, t[1], "component name") != 0)
            return -1;
        for (i = 0; i < (int)s->nlaunch; i++)
            if (strcmp(s->launch[i].comp, l->comp) == 0)
                return fail(c, "duplicate component '%s'", l->comp);
        if (strcmp(t[2], "-") == 0) {
            l->priority = -1;
        } else {
            uint32_t p = 0;
            if (parse_u32(c, t[2], &p, "priority") != 0)
                return -1;
            if (p < 1 || p > 255)
                return fail(c, "priority %u outside 1..255", (unsigned)p);
            l->priority = (int)p;
        }
        if (strcmp(t[3], "0") != 0 && strcmp(t[3], "1") != 0)
            return fail(c, "observe must be 0 or 1, got '%s'", t[3]);
        l->observe = t[3][0] == '1';
        if (t[4][0] != '/')
            return fail(c, "launch path must be absolute, got '%s'", t[4]);
        if (copy_checked(c, l->path, sizeof l->path, t[4], "path") != 0)
            return -1;
        for (i = 5; i < n; i++)
            if (copy_checked(c, l->args[l->nargs++], KST_ARG_MAX, t[i], "argument") != 0)
                return -1;
        s->nlaunch++;
        return 0;
    }
    if (strcmp(kw, "stub") == 0) {
        size_t i;
        if (n != 2)
            return fail(c, "usage: stub <service-name>");
        if (s->nstubs == KST_MAX_STUBS)
            return fail(c, "too many stubs (max %d)", KST_MAX_STUBS);
        for (i = 0; i < s->nstubs; i++)
            if (strcmp(s->stubs[i], t[1]) == 0)
                return fail(c, "service '%s' stubbed twice", t[1]);
        if (copy_checked(c, s->stubs[s->nstubs], KEEL_SERVICE_MAX, t[1], "service name") != 0)
            return -1;
        s->nstubs++;
        return 0;
    }
    if (strcmp(kw, "fault") == 0) {
        kst_fault *f;
        size_t i;
        int kind = 0;
        if (n != 7 && n != 8)
            return fail(c, "usage: fault <at_ms> <kind> <service> <MSG_ID|*> <value|-> <count> [<field>]");
        if (s->nfaults == KST_MAX_FAULTS)
            return fail(c, "too many faults (max %d)", KST_MAX_FAULTS);
        f = &s->faults[s->nfaults];
        memset(f, 0, sizeof *f);
        if (parse_u32(c, t[1], &f->at_ms, "at_ms") != 0)
            return -1;
        for (i = 0; i < sizeof fault_kinds / sizeof fault_kinds[0]; i++)
            if (strcmp(t[2], fault_kinds[i].name) == 0)
                kind = fault_kinds[i].kind;
        if (kind == 0)
            return fail(c, "unknown fault kind '%s' (delay_us, drop, corrupt, duplicate)", t[2]);
        f->kind = kind;
        if (copy_checked(c, f->service, sizeof f->service, t[3], "service name") != 0 ||
            copy_checked(c, f->msg_id, sizeof f->msg_id, t[4], "message id") != 0)
            return -1;
        if (strcmp(t[5], "-") != 0) {
            if (keel_parse_number(t[5], &f->value) != 0)
                return fail(c, "bad fault value '%s'", t[5]);
            f->has_value = 1;
        }
        if (parse_u32(c, t[6], &f->count, "count") != 0)
            return -1;
        if (n == 8 && copy_checked(c, f->field, sizeof f->field, t[7], "field name") != 0)
            return -1;
        if (kind == KEEL_FAULT_DELAY && (!f->has_value || f->value < 0 || f->value > 10e6))
            return fail(c, "delay_us needs a value between 0 and 10000000");
        if (kind == KEEL_FAULT_CORRUPT && (!f->has_value || f->field[0] == '\0'))
            return fail(c, "corrupt needs a value and a field");
        if (kind == KEEL_FAULT_CORRUPT && strcmp(f->msg_id, "*") == 0)
            return fail(c, "corrupt needs a specific message id, not '*'");
        s->nfaults++;
        return 0;
    }
    if (strcmp(kw, "mark") == 0) {
        kst_mark *m;
        int i;
        size_t len = 0;
        if (n < 3)
            return fail(c, "usage: mark <at_ms> <label words...>");
        if (s->nmarks == KST_MAX_MARKS)
            return fail(c, "too many marks (max %d)", KST_MAX_MARKS);
        m = &s->marks[s->nmarks];
        memset(m, 0, sizeof *m);
        if (parse_u32(c, t[1], &m->at_ms, "at_ms") != 0)
            return -1;
        for (i = 2; i < n; i++) {
            size_t w = strlen(t[i]);
            if (len + w + 2 > sizeof m->label)
                return fail(c, "mark label too long (max %u)", (unsigned)(sizeof m->label - 1));
            if (len > 0)
                m->label[len++] = ' ';
            memcpy(m->label + len, t[i], w);
            len += w;
        }
        m->label[len] = '\0';
        s->nmarks++;
        return 0;
    }
    if (strcmp(kw, "send") == 0) {
        kst_send *sd;
        size_t hl, i;
        if (n != 4)
            return fail(c, "usage: send <at_us> <service> <hexpayload>");
        if (s->nsends == KST_MAX_SENDS)
            return fail(c, "too many send lines (max %d)", KST_MAX_SENDS);
        hl = strlen(t[3]);
        if (hl == 0 || hl % 2 != 0)
            return fail(c, "hex payload must have an even, non-zero number of digits");
        if (hl / 2 > KST_SEND_MAX)
            return fail(c, "payload larger than %d bytes", KST_SEND_MAX);
        if ((s->nsends & (s->nsends - 1)) == 0) {      /* grow at powers of two */
            size_t cap = s->nsends ? s->nsends * 2 : 16;
            kst_send *ns = (kst_send *)realloc(s->sends, cap * sizeof *ns);
            if (ns == NULL)
                return fail(c, "out of memory");
            s->sends = ns;
        }
        sd = &s->sends[s->nsends];
        memset(sd, 0, sizeof *sd);
        sd->order = s->nsends;
        if (keel_parse_u64(t[1], &sd->at_us) != 0)
            return fail(c, "bad at_us '%s'", t[1]);
        if (copy_checked(c, sd->service, sizeof sd->service, t[2], "service name") != 0)
            return -1;
        sd->len = hl / 2;
        sd->payload = (unsigned char *)malloc(sd->len);
        if (sd->payload == NULL)
            return fail(c, "out of memory");
        for (i = 0; i < sd->len; i++) {
            int hi = hexval(t[3][2 * i]), lo = hexval(t[3][2 * i + 1]);
            if (hi < 0 || lo < 0) {
                free(sd->payload);
                return fail(c, "bad hex digit in payload");
            }
            sd->payload[i] = (unsigned char)(hi << 4 | lo);
        }
        s->nsends++;
        return 0;
    }
    if (strcmp(kw, "expect") == 0) {
        if (n == 4 && (strcmp(t[1], "no_violation") == 0 || strcmp(t[1], "violation") == 0)) {
            s->nexpect++;
            return 0;
        }
        if (n == 4 && strcmp(t[1], "max_latency_us") == 0) {
            uint64_t v;
            if (keel_parse_u64(t[3], &v) != 0)
                return fail(c, "bad max_latency_us value '%s'", t[3]);
            s->nexpect++;
            return 0;
        }
        return fail(c, "usage: expect no_violation|violation <rule> <MSG_ID|*> | "
                       "expect max_latency_us <MSG_ID> <n>");
    }
    if (strcmp(kw, "end") == 0) {
        if (n != 1)
            return fail(c, "unexpected tokens after 'end'");
        *ended = 1;
        return 0;
    }
    return fail(c, "unknown keyword '%s'", kw);
}

static int send_cmp(const void *a, const void *b)
{
    const kst_send *x = (const kst_send *)a, *y = (const kst_send *)b;
    if (x->at_us != y->at_us)
        return x->at_us < y->at_us ? -1 : 1;
    /* Equal times keep file order (qsort itself is not stable). */
    return x->order < y->order ? -1 : (x->order > y->order ? 1 : 0);
}

int kst_parse(const char *text, size_t len, kst_scenario **out, char *err, size_t errlen)
{
    kst_scenario *s = (kst_scenario *)calloc(1, sizeof *s);
    kst_ctx c;
    size_t pos = 0;
    int have_header = 0, ended = 0;
    char *line = NULL;
    size_t linecap = 0;

    *out = NULL;
    c.line = 0;
    c.err = err;
    c.errlen = errlen;
    if (s == NULL) {
        snprintf(err, errlen, "out of memory");
        return -1;
    }

    while (pos < len) {
        size_t start = pos, n;
        char *tok[KST_MAX_TOKENS];
        int nt;

        while (pos < len && text[pos] != '\n')
            pos++;
        n = pos - start;
        pos++;                                   /* skip '\n' */
        c.line++;
        if (memchr(text + start, '\0', n) != NULL) {
            fail(&c, "NUL byte in scenario text");
            goto bad;
        }
        if (n + 1 > linecap) {
            char *nl = (char *)realloc(line, n + 1);
            if (nl == NULL) {
                fail(&c, "out of memory");
                goto bad;
            }
            line = nl;
            linecap = n + 1;
        }
        memcpy(line, text + start, n);
        line[n] = '\0';
        nt = keel_tokenize(line, tok, KST_MAX_TOKENS);
        if (nt == 0)
            continue;
        if (nt > KST_MAX_TOKENS) {
            fail(&c, "too many tokens");
            goto bad;
        }
        if (ended) {
            fail(&c, "content after 'end'");
            goto bad;
        }
        if (!have_header) {
            if (nt != 2 || strcmp(tok[0], "kst") != 0) {
                fail(&c, "expected 'kst 1' header");
                goto bad;
            }
            if (strcmp(tok[1], "1") != 0) {
                fail(&c, "unsupported KST version '%s'", tok[1]);
                goto bad;
            }
            have_header = 1;
            continue;
        }
        if (parse_line(&c, s, tok, nt, &ended) != 0)
            goto bad;
    }

    if (!have_header) {
        snprintf(err, errlen, "line 1: empty scenario (expected 'kst 1')");
        goto bad;
    }
    if (!ended) {
        snprintf(err, errlen, "line %d: missing 'end'", c.line);
        goto bad;
    }
    if (s->name[0] == '\0') {
        snprintf(err, errlen, "line %d: missing 'name'", c.line);
        goto bad;
    }
    if (s->duration_ms == 0) {
        snprintf(err, errlen, "line %d: missing 'duration_ms'", c.line);
        goto bad;
    }
    if (s->nsends > 1)
        qsort(s->sends, s->nsends, sizeof *s->sends, send_cmp);
    free(line);
    *out = s;
    return 0;

bad:
    free(line);
    kst_free(s);
    return -1;
}

void kst_free(kst_scenario *s)
{
    size_t i;
    if (s == NULL)
        return;
    for (i = 0; i < s->nsends; i++)
        free(s->sends[i].payload);
    free(s->sends);
    free(s);
}
