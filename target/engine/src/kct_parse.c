/*
 * kct_parse.c - strict parser for KCT v1 (compiled contracts, PROTOCOL.md section 2).
 *
 * The parser is single pass over lines. Lines that attach to an earlier declaration
 * (field, stub) require that declaration to exist already; lines that only refer to
 * other declarations (msg ... reply X, trans) are resolved when the service's `end` is
 * reached, so the order of msg/rmsg lines does not matter. Every error is reported as
 * "line N: reason" naming the offending token and, where useful, what was expected.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <ctype.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "trc_internal.h"

#define KCT_LINE_MAX    4096
#define KCT_MAX_TOKENS  32

typedef struct {
    const char *text;
    size_t      len, pos;
    unsigned    line;
    char        buf[KCT_LINE_MAX];
    char       *tok[KCT_MAX_TOKENS];
    size_t      ntok;
    char       *err;
    size_t      errlen;
    char        msg[320];
    trc_contracts *c;
    kservice   *cur;
    int         have_header;
} kparser;

static int set_error_at(kparser *p, unsigned line)
{
    if (p->err != NULL && p->errlen > 0)
        snprintf(p->err, p->errlen, "line %u: %s", line, p->msg);
    return -1;
}

/* Format a reason and fail on the current line / a given line. C99 variadic macros keep
 * the engine free of <stdarg.h>. */
#define FAIL(p, ...) \
    do { snprintf((p)->msg, sizeof (p)->msg, __VA_ARGS__); return set_error_at((p), (p)->line); } while (0)
#define FAIL_AT(p, ln, ...) \
    do { snprintf((p)->msg, sizeof (p)->msg, __VA_ARGS__); return set_error_at((p), (ln)); } while (0)

/* ---------------------------------------------------------------- lookups */

int kservice_find_msg_id(const kservice *s, const char *id)
{
    size_t i;
    for (i = 0; i < s->nmsgs; i++)
        if (strcmp(s->msgs[i].id, id) == 0)
            return (int)i;
    return -1;
}

int kservice_has_type(const kservice *s, size_t len)
{
    return len >= (size_t)(s != NULL ? s->type_at : 0) + 2u;
}

uint16_t kservice_read_type(const kservice *s, const void *data, size_t len)
{
    const unsigned char *p = (const unsigned char *)data;
    size_t at = s != NULL ? s->type_at : 0;
    return kservice_has_type(s, len) ? (uint16_t)(p[at] | (p[at + 1] << 8)) : 0;
}

int kservice_find_type(const kservice *s, uint16_t type, int want_reply)
{
    size_t i;
    for (i = 0; i < s->nmsgs; i++)
        if (s->msgs[i].type == type && s->msgs[i].is_reply == want_reply)
            return (int)i;
    return -1;
}

int kservice_find_pulse_code(const kservice *s, int code)
{
    size_t i;
    for (i = 0; i < s->npulses; i++)
        if (s->pulses[i].code == code)
            return (int)i;
    return -1;
}

static int kservice_find_pulse_id(const kservice *s, const char *id)
{
    size_t i;
    for (i = 0; i < s->npulses; i++)
        if (strcmp(s->pulses[i].id, id) == 0)
            return (int)i;
    return -1;
}

int kmsg_find_field(const kmsg *m, const char *name)
{
    size_t i;
    for (i = 0; i < m->nfields; i++)
        if (strcmp(m->fields[i].name, name) == 0)
            return (int)i;
    return -1;
}

int kservice_has_protocol(const kservice *s) { return s->initial >= 0; }

static int find_state(const kservice *s, const char *name)
{
    size_t i;
    for (i = 0; i < s->nstates; i++)
        if (strcmp(s->states[i], name) == 0)
            return (int)i;
    return -1;
}

/* ---------------------------------------------------------------- freeing */

static void free_service(kservice *s)
{
    size_t i, j;
    if (s == NULL)
        return;
    for (i = 0; i < s->nmsgs; i++) {
        kmsg *m = &s->msgs[i];
        for (j = 0; j < m->nfields; j++)
            free(m->fields[j].oneof);
        free(m->fields);
        free(m->stubs);
    }
    free(s);
}

void trc_contracts_free(trc_contracts *c)
{
    size_t i;
    if (c == NULL)
        return;
    for (i = 0; i < c->nsvc; i++)
        free_service(c->svc[i]);
    free(c);
}

/* ---------------------------------------------------------------- lexing */

static int read_line(kparser *p)
{
    size_t n = 0;
    char *s, *hash;

    if (p->pos >= p->len)
        return 0;
    p->line++;
    while (p->pos < p->len) {
        char ch = p->text[p->pos++];
        if (ch == '\n')
            break;
        if (ch == '\0')
            FAIL(p, "NUL byte in input");
        if (n + 1 >= sizeof p->buf)
            FAIL(p, "line is longer than %d characters", KCT_LINE_MAX - 1);
        p->buf[n++] = ch;
    }
    if (n > 0 && p->buf[n - 1] == '\r')
        n--;
    p->buf[n] = '\0';

    hash = strchr(p->buf, '#');
    if (hash != NULL)
        *hash = '\0';

    p->ntok = 0;
    s = p->buf;
    for (;;) {
        while (*s == ' ' || *s == '\t')
            s++;
        if (*s == '\0')
            break;
        if (p->ntok == KCT_MAX_TOKENS)
            FAIL(p, "too many tokens on one line (limit %d)", KCT_MAX_TOKENS);
        p->tok[p->ntok++] = s;
        while (*s != '\0' && *s != ' ' && *s != '\t') {
            unsigned char uc = (unsigned char)*s;
            if (uc < 0x20 || uc == 0x7f)
                FAIL(p, "unexpected control character 0x%02x", uc);
            s++;
        }
        if (*s != '\0')
            *s++ = '\0';
    }
    return 1;
}

/* ---------------------------------------------------------------- token checks */

/* Identifier: letters, digits and '_'. Field and state names (C-like, as the host compiler
 * requires) may not start with a digit; message, reply and pulse ids ([A-Z0-9_]+ in the
 * contract YAML) may. */
static int is_ident(const char *s, int digit_first_ok)
{
    if (*s == '\0' || (!digit_first_ok && isdigit((unsigned char)*s)))
        return 0;
    for (; *s; s++)
        if (!(isalnum((unsigned char)*s) || *s == '_'))
            return 0;
    return 1;
}

static int check_ident(kparser *p, const char *what, const char *s, int digit_first_ok)
{
    size_t n = strlen(s);
    if (n > KCT_NAME_LEN)
        FAIL(p, "%s '%.24s...' is %lu characters long; the limit is %d",
             what, s, (unsigned long)n, KCT_NAME_LEN);
    if (!is_ident(s, digit_first_ok))
        FAIL(p, "%s '%s' is not a valid name (use letters, digits and '_'%s)", what, s,
             digit_first_ok ? "" : ", not starting with a digit");
    return 0;
}

/* Field, state and request-field names. */
static int check_name(kparser *p, const char *what, const char *s)
{
    return check_ident(p, what, s, 0);
}

/* Message, reply and pulse ids. */
static int check_id(kparser *p, const char *what, const char *s)
{
    return check_ident(p, what, s, 1);
}

static int check_contract_id(kparser *p, const char *s)
{
    size_t n = strlen(s);
    const char *q;
    if (n > KCT_NAME_LEN)
        FAIL(p, "contract id '%.24s...' is %lu characters long; the limit is %d",
             s, (unsigned long)n, KCT_NAME_LEN);
    for (q = s; *q; q++)
        if (!(isalnum((unsigned char)*q) || *q == '_'))
            FAIL(p, "contract id '%s' may only contain letters, digits and '_'", s);
    return 0;
}

static int tok_uint(kparser *p, const char *tok, uint64_t max, uint64_t *out, const char *what)
{
    kval v;
    int r = kval_parse(tok, &v);
    if (r == -1)
        FAIL(p, "%s: '%s' is not a number", what, tok);
    if (r == 0 && v.kind == KV_FLOAT)
        FAIL(p, "%s must be an integer, got '%s'", what, tok);
    if (r == -2 || v.kind == KV_INT || v.u > max)
        FAIL(p, "%s %s is out of range (0..%" PRIu64 ")", what, tok, max);
    *out = v.u;
    return 0;
}

static int tok_int(kparser *p, const char *tok, int64_t min, int64_t max, int64_t *out,
                   const char *what)
{
    kval v;
    int r = kval_parse(tok, &v);
    if (r == -1)
        FAIL(p, "%s: '%s' is not a number", what, tok);
    if (r == 0 && v.kind == KV_FLOAT)
        FAIL(p, "%s must be an integer, got '%s'", what, tok);
    if (r == -2 || kval_cmp(v, (kval){ KV_INT, min, 0, 0.0 }, KFT_I64) < 0
                || kval_cmp(v, (kval){ KV_INT, max, 0, 0.0 }, KFT_I64) > 0)
        FAIL(p, "%s %s is out of range (%" PRId64 "..%" PRId64 ")", what, tok, min, max);
    *out = (v.kind == KV_INT) ? v.i : (int64_t)v.u;
    return 0;
}

static int tok_value(kparser *p, const char *tok, kval *out, const char *what)
{
    int r = kval_parse(tok, out);
    if (r == -1)
        FAIL(p, "%s '%s' is not a number (decimal, 0x hex or decimal float)", what, tok);
    if (r == -2)
        FAIL(p, "%s '%s' is out of range", what, tok);
    return 0;
}

/* An id must be unique among the service's messages, replies and pulses. */
static int check_unique_id(kparser *p, const char *id)
{
    const kservice *s = p->cur;
    int i = kservice_find_msg_id(s, id);
    if (i >= 0)
        FAIL(p, "duplicate id '%s' (already declared on line %u)", id, s->msgs[i].line);
    if (kservice_find_pulse_id(s, id) >= 0)
        FAIL(p, "duplicate id '%s' (already declared as a pulse)", id);
    return 0;
}

static int require_service(kparser *p, const char *directive)
{
    if (p->cur == NULL)
        FAIL(p, "'%s' outside of a service block (start one with 'service <name> <contract-id>')",
             directive);
    return 0;
}

static void *grow(void *ptr, size_t *cap, size_t need, size_t elsz)
{
    size_t ncap;
    void *np;
    if (need <= *cap)
        return ptr;
    ncap = *cap ? *cap * 2 : 4;
    while (ncap < need)
        ncap *= 2;
    np = realloc(ptr, ncap * elsz);
    if (np != NULL)
        *cap = ncap;
    return np;
}

/* ---------------------------------------------------------------- directives */

static int d_kct(kparser *p)
{
    uint64_t ver;
    if (p->have_header)
        FAIL(p, "duplicate 'kct' header");
    if (p->ntok != 2)
        FAIL(p, "expected 'kct 1'");
    if (tok_uint(p, p->tok[1], UINT32_MAX, &ver, "KCT version") != 0)
        return -1;
    if (ver != 1)
        FAIL(p, "unsupported KCT version %" PRIu64 " (this engine reads version 1)", ver);
    p->have_header = 1;
    return 0;
}

static int d_service(kparser *p)
{
    const char *name, *cid;
    size_t i, n;
    uint64_t at = 0;
    kservice *s;

    if (p->ntok != 3 && (p->ntok != 5 || strcmp(p->tok[3], "type_at") != 0))
        FAIL(p, "expected 'service <service-name> <contract-id> [type_at <offset>]'");
    if (p->ntok == 5) {
        if (tok_uint(p, p->tok[4], UINT64_MAX, &at, "type_at") != 0)
            return -1;
        if (at > KCT_TYPE_AT_MAX)
            FAIL(p, "type_at %" PRIu64 " is too large; the limit is %d", at, KCT_TYPE_AT_MAX);
    }
    if (p->cur != NULL)
        FAIL(p, "service '%s' (opened on line %u) is still open; close it with 'end' first",
             p->cur->name, p->cur->line);
    if (p->c->nsvc >= KCT_MAX_SERVICES)
        FAIL(p, "too many services (limit %d)", KCT_MAX_SERVICES);
    name = p->tok[1];
    cid = p->tok[2];
    n = strlen(name);
    if (n > KCT_SERVICE_LEN)
        FAIL(p, "service name '%.24s...' is %lu characters long; the limit is %d",
             name, (unsigned long)n, KCT_SERVICE_LEN);
    if (check_contract_id(p, cid) != 0)
        return -1;
    for (i = 0; i < p->c->nsvc; i++)
        if (strcmp(p->c->svc[i]->name, name) == 0)
            FAIL(p, "duplicate service '%s' (already declared on line %u)", name,
                 p->c->svc[i]->line);

    s = (kservice *)calloc(1, sizeof *s);
    if (s == NULL)
        FAIL(p, "out of memory");
    trc_strlcpy(s->name, name, sizeof s->name);
    trc_strlcpy(s->contract_id, cid, sizeof s->contract_id);
    s->type_at = (uint32_t)at;
    s->line = p->line;
    s->initial = -1;
    p->cur = s;
    return 0;
}

static int d_msg(kparser *p, int is_reply)
{
    const char *dir = is_reply ? "rmsg" : "msg";
    kservice *s;
    kmsg *m;
    uint64_t v, smin, smax;
    size_t i;
    int have_within = 0, have_prio = 0;

    if (require_service(p, dir) != 0)
        return -1;
    s = p->cur;
    if (p->ntok < 7 || strcmp(p->tok[2], "type") != 0 || strcmp(p->tok[4], "size") != 0)
        FAIL(p, "expected '%s <ID> type <u16> size <min> <max>%s'", dir,
             is_reply ? "" : " [reply <REPLY_ID>] [within_us <n>] [min_prio <n>]");
    if (check_id(p, "message id", p->tok[1]) != 0 || check_unique_id(p, p->tok[1]) != 0)
        return -1;
    if (s->nmsgs >= KCT_MAX_MSGS)
        FAIL(p, "too many messages and replies in service %s (limit %d)", s->name, KCT_MAX_MSGS);

    m = &s->msgs[s->nmsgs];
    memset(m, 0, sizeof *m);
    trc_strlcpy(m->id, p->tok[1], sizeof m->id);
    m->is_reply = is_reply;
    m->reply = -1;
    m->min_prio = -1;
    m->line = p->line;

    if (tok_uint(p, p->tok[3], UINT64_MAX, &v, "type") != 0)
        return -1;
    if (v > 0xFFFFu)
        FAIL(p, "%s %s: type %s does not fit in 16 bits", dir, m->id, p->tok[3]);
    m->type = (uint16_t)v;
    for (i = 0; i < s->nmsgs; i++)
        if (s->msgs[i].type == m->type && s->msgs[i].is_reply == is_reply)
            FAIL(p, "%s %s: type 0x%04x is already used by %s (line %u)", dir, m->id,
                 (unsigned)m->type, s->msgs[i].id, s->msgs[i].line);

    if (tok_uint(p, p->tok[5], UINT32_MAX, &smin, "minimum size") != 0 ||
        tok_uint(p, p->tok[6], UINT32_MAX, &smax, "maximum size") != 0)
        return -1;
    if (smin < (uint64_t)s->type_at + 2u)
        FAIL(p, "%s %s: minimum size %" PRIu64 " is too small; every message has its 2-byte "
                "type at offset %lu", dir, m->id, smin, (unsigned long)s->type_at);
    if (smin > smax)
        FAIL(p, "%s %s: minimum size %" PRIu64 " is greater than maximum size %" PRIu64,
             dir, m->id, smin, smax);
    m->size_min = (uint32_t)smin;
    m->size_max = (uint32_t)smax;

    for (i = 7; i < p->ntok; i += 2) {
        const char *key = p->tok[i];
        if (is_reply)
            FAIL(p, "rmsg %s: unexpected '%s' (rmsg takes no options)", m->id, key);
        if (i + 1 >= p->ntok)
            FAIL(p, "msg %s: '%s' needs a value", m->id, key);
        if (strcmp(key, "reply") == 0) {
            if (m->reply_name[0] != '\0')
                FAIL(p, "msg %s: duplicate 'reply'", m->id);
            if (check_id(p, "reply id", p->tok[i + 1]) != 0)
                return -1;
            trc_strlcpy(m->reply_name, p->tok[i + 1], sizeof m->reply_name);
        } else if (strcmp(key, "within_us") == 0) {
            if (have_within)
                FAIL(p, "msg %s: duplicate 'within_us'", m->id);
            if (tok_uint(p, p->tok[i + 1], UINT32_MAX * (uint64_t)1000, &v, "within_us") != 0)
                return -1;
            if (v == 0)
                FAIL(p, "msg %s: within_us must be at least 1", m->id);
            m->has_within = 1;
            m->within_us = v;
            have_within = 1;
        } else if (strcmp(key, "min_prio") == 0) {
            if (have_prio)
                FAIL(p, "msg %s: duplicate 'min_prio'", m->id);
            if (tok_uint(p, p->tok[i + 1], 255, &v, "min_prio") != 0)
                return -1;
            m->min_prio = (int)v;
            have_prio = 1;
        } else {
            FAIL(p, "msg %s: unknown option '%s' (expected reply, within_us or min_prio)",
                 m->id, key);
        }
    }
    if (m->has_within && m->reply_name[0] == '\0')
        FAIL(p, "msg %s: within_us needs a 'reply' (the deadline is measured until the "
                "reply arrives)", m->id);
    s->nmsgs++;
    return 0;
}

static int parse_oneof(kparser *p, const char *list, kfield *f)
{
    kval vals[KCT_MAX_ONEOF];
    size_t n = 0;
    char item[64];
    const char *q = list;

    for (;;) {
        const char *comma = strchr(q, ',');
        size_t len = comma ? (size_t)(comma - q) : strlen(q);
        if (len == 0)
            FAIL(p, "field %s: empty value in oneof list '%s'", f->name, list);
        if (len >= sizeof item)
            FAIL(p, "field %s: oneof value '%.20s...' is too long", f->name, q);
        if (n == KCT_MAX_ONEOF)
            FAIL(p, "field %s: oneof list has more than %d values", f->name, KCT_MAX_ONEOF);
        memcpy(item, q, len);
        item[len] = '\0';
        if (tok_value(p, item, &vals[n], "oneof value") != 0)
            return -1;
        n++;
        if (comma == NULL)
            break;
        q = comma + 1;
    }
    f->oneof = (kval *)malloc(n * sizeof *f->oneof);
    if (f->oneof == NULL)
        FAIL(p, "out of memory");
    memcpy(f->oneof, vals, n * sizeof *vals);
    f->noneof = n;
    return 0;
}

static int d_field(kparser *p)
{
    kservice *s;
    kmsg *m;
    kfield f;
    int mi, ft;
    uint64_t off;
    size_t i, w;

    if (require_service(p, "field") != 0)
        return -1;
    s = p->cur;
    if (p->ntok < 5)
        FAIL(p, "expected 'field <MSG_OR_REPLY_ID> <name> <ftype> <offset> [eq <v>] "
                "[range <lo> <hi>] [oneof <v1,v2,...>] [monotonic]'");
    mi = kservice_find_msg_id(s, p->tok[1]);
    if (mi < 0) {
        if (kservice_find_pulse_id(s, p->tok[1]) >= 0)
            FAIL(p, "'%s' is a pulse; pulses have no fields", p->tok[1]);
        FAIL(p, "field for unknown message '%s' (declare it with msg/rmsg before its fields)",
             p->tok[1]);
    }
    m = &s->msgs[mi];
    if (check_name(p, "field name", p->tok[2]) != 0)
        return -1;
    if (kmsg_find_field(m, p->tok[2]) >= 0)
        FAIL(p, "duplicate field '%s' in %s", p->tok[2], m->id);
    if (m->nfields >= KCT_MAX_FIELDS)
        FAIL(p, "too many fields in %s (limit %d)", m->id, KCT_MAX_FIELDS);
    ft = kft_from_name(p->tok[3]);
    if (ft < 0)
        FAIL(p, "unknown field type '%s' (expected u8, u16, u32, u64, i8, i16, i32, i64, "
                "f32 or f64)", p->tok[3]);
    if (tok_uint(p, p->tok[4], UINT32_MAX, &off, "offset") != 0)
        return -1;

    memset(&f, 0, sizeof f);
    trc_strlcpy(f.name, p->tok[2], sizeof f.name);
    f.type = (kft)ft;
    f.offset = (uint32_t)off;
    w = kft_width(f.type);

    if (off + w > m->size_max)
        FAIL(p, "field %s.%s (%s at offset %" PRIu64 ") extends past the maximum size of %s "
                "(%lu bytes)", m->id, f.name, kft_name(f.type), off, m->id,
             (unsigned long)m->size_max);
    for (i = 0; i < m->nfields; i++) {
        const kfield *o = &m->fields[i];
        uint64_t ow = kft_width(o->type);
        if (off < o->offset + ow && o->offset < off + w)
            FAIL(p, "field %s.%s (bytes %" PRIu64 "..%" PRIu64 ") overlaps %s.%s (bytes %lu..%lu)",
                 m->id, f.name, off, off + w - 1, m->id, o->name, (unsigned long)o->offset,
                 (unsigned long)(o->offset + ow - 1));
    }

    for (i = 5; i < p->ntok; ) {
        const char *key = p->tok[i];
        if (strcmp(key, "monotonic") == 0) {
            if (f.monotonic)
                goto dup;
            f.monotonic = 1;
            i += 1;
        } else if (strcmp(key, "eq") == 0) {
            if (f.has_eq)
                goto dup;
            if (i + 1 >= p->ntok)
                goto missing;
            if (tok_value(p, p->tok[i + 1], &f.eq, "eq value") != 0)
                goto fail;
            f.has_eq = 1;
            i += 2;
        } else if (strcmp(key, "range") == 0) {
            if (f.has_range)
                goto dup;
            if (i + 2 >= p->ntok) {
                snprintf(p->msg, sizeof p->msg, "field %s: 'range' needs two values <lo> <hi>",
                         f.name);
                set_error_at(p, p->line);
                goto fail;
            }
            if (tok_value(p, p->tok[i + 1], &f.lo, "range lower bound") != 0 ||
                tok_value(p, p->tok[i + 2], &f.hi, "range upper bound") != 0)
                goto fail;
            if (kval_cmp(f.lo, f.hi, KFT_F64) > 0) {
                snprintf(p->msg, sizeof p->msg, "field %s: range lower bound %s is greater "
                         "than upper bound %s", f.name, p->tok[i + 1], p->tok[i + 2]);
                set_error_at(p, p->line);
                goto fail;
            }
            f.has_range = 1;
            i += 3;
        } else if (strcmp(key, "oneof") == 0) {
            if (f.oneof != NULL)
                goto dup;
            if (i + 1 >= p->ntok)
                goto missing;
            if (parse_oneof(p, p->tok[i + 1], &f) != 0)
                goto fail;
            i += 2;
        } else {
            snprintf(p->msg, sizeof p->msg, "field %s: unknown constraint '%s' (expected eq, "
                     "range, oneof or monotonic)", f.name, key);
            set_error_at(p, p->line);
            goto fail;
        }
        continue;
dup:
        snprintf(p->msg, sizeof p->msg, "field %s: duplicate '%s'", f.name, key);
        set_error_at(p, p->line);
        goto fail;
missing:
        snprintf(p->msg, sizeof p->msg, "field %s: '%s' needs a value", f.name, key);
        set_error_at(p, p->line);
        goto fail;
    }

    {
        kfield *nf = (kfield *)grow(m->fields, &m->capfields, m->nfields + 1, sizeof *nf);
        if (nf == NULL) {
            snprintf(p->msg, sizeof p->msg, "out of memory");
            set_error_at(p, p->line);
            goto fail;
        }
        m->fields = nf;
        m->fields[m->nfields++] = f;
    }
    return 0;

fail:
    free(f.oneof);
    return -1;
}

static int d_stub(kparser *p)
{
    kservice *s;
    kmsg *m;
    kstub st;
    int mi, fi;
    size_t i;
    const char *val;

    if (require_service(p, "stub") != 0)
        return -1;
    s = p->cur;
    if (p->ntok != 4)
        FAIL(p, "expected 'stub <REPLY_ID> <field-name> <number | $req.<request-field>>'");
    mi = kservice_find_msg_id(s, p->tok[1]);
    if (mi < 0)
        FAIL(p, "stub for unknown reply '%s' (declare it with rmsg first)", p->tok[1]);
    m = &s->msgs[mi];
    if (!m->is_reply)
        FAIL(p, "stub target '%s' is a request message; stub lines describe replies (rmsg)",
             m->id);
    fi = kmsg_find_field(m, p->tok[2]);
    if (fi < 0)
        FAIL(p, "stub refers to unknown field '%s' of %s", p->tok[2], m->id);
    for (i = 0; i < m->nstubs; i++)
        if (m->stubs[i].field == (size_t)fi)
            FAIL(p, "duplicate stub for %s.%s (first on line %u)", m->id, p->tok[2],
                 m->stubs[i].line);

    memset(&st, 0, sizeof st);
    st.field = (size_t)fi;
    st.line = p->line;
    val = p->tok[3];
    if (val[0] == '$') {
        if (strncmp(val, "$req.", 5) != 0)
            FAIL(p, "stub value '%s' must be a number or $req.<request-field>", val);
        if (check_name(p, "request field", val + 5) != 0)
            return -1;
        st.is_copy = 1;
        trc_strlcpy(st.src, val + 5, sizeof st.src);
    } else {
        const kfield *f = &m->fields[fi];
        if (tok_value(p, val, &st.value, "stub value") != 0)
            return -1;
        if (!kval_fits(st.value, f->type))
            FAIL(p, "stub value %s does not fit %s.%s (%s)", val, m->id, f->name,
                 kft_name(f->type));
    }

    {
        kstub *ns = (kstub *)grow(m->stubs, &m->capstubs, m->nstubs + 1, sizeof *ns);
        if (ns == NULL)
            FAIL(p, "out of memory");
        m->stubs = ns;
        m->stubs[m->nstubs++] = st;
    }
    return 0;
}

static int d_pulse(kparser *p)
{
    kservice *s;
    kpulse *pu;
    int64_t code;
    uint64_t v;
    size_t i;
    int have_jitter = 0;

    if (require_service(p, "pulse") != 0)
        return -1;
    s = p->cur;
    if (p->ntok < 4 || strcmp(p->tok[2], "code") != 0)
        FAIL(p, "expected 'pulse <ID> code <n> [period_us <n> jitter_us <n>]'");
    if (check_id(p, "pulse id", p->tok[1]) != 0 || check_unique_id(p, p->tok[1]) != 0)
        return -1;
    if (s->npulses >= KCT_MAX_PULSES)
        FAIL(p, "too many pulses in service %s (limit %d)", s->name, KCT_MAX_PULSES);
    if (tok_int(p, p->tok[3], -128, 127, &code, "pulse code") != 0)
        return -1;
    if (kservice_find_pulse_code(s, (int)code) >= 0)
        FAIL(p, "pulse %s: code %d is already used by pulse %s", p->tok[1], (int)code,
             s->pulses[kservice_find_pulse_code(s, (int)code)].id);

    pu = &s->pulses[s->npulses];
    memset(pu, 0, sizeof *pu);
    trc_strlcpy(pu->id, p->tok[1], sizeof pu->id);
    pu->code = (int)code;

    for (i = 4; i < p->ntok; i += 2) {
        const char *key = p->tok[i];
        if (i + 1 >= p->ntok)
            FAIL(p, "pulse %s: '%s' needs a value", pu->id, key);
        if (strcmp(key, "period_us") == 0) {
            if (pu->has_period)
                FAIL(p, "pulse %s: duplicate 'period_us'", pu->id);
            if (tok_uint(p, p->tok[i + 1], UINT32_MAX * (uint64_t)1000, &v, "period_us") != 0)
                return -1;
            if (v == 0)
                FAIL(p, "pulse %s: period_us must be at least 1", pu->id);
            pu->has_period = 1;
            pu->period_us = v;
        } else if (strcmp(key, "jitter_us") == 0) {
            if (have_jitter)
                FAIL(p, "pulse %s: duplicate 'jitter_us'", pu->id);
            if (tok_uint(p, p->tok[i + 1], UINT32_MAX * (uint64_t)1000, &v, "jitter_us") != 0)
                return -1;
            pu->jitter_us = v;
            have_jitter = 1;
        } else {
            FAIL(p, "pulse %s: unknown option '%s' (expected period_us or jitter_us)",
                 pu->id, key);
        }
    }
    if (have_jitter && !pu->has_period)
        FAIL(p, "pulse %s: jitter_us needs period_us", pu->id);
    s->npulses++;
    return 0;
}

static int add_state(kparser *p, const char *name)
{
    kservice *s = p->cur;
    int i = find_state(s, name);
    if (i >= 0)
        return i;
    if (check_name(p, "state", name) != 0)
        return -1;
    if (s->nstates >= KCT_MAX_STATES)
        FAIL(p, "too many protocol states in service %s (limit %d)", s->name, KCT_MAX_STATES);
    trc_strlcpy(s->states[s->nstates], name, TRC_NAME_MAX);
    return (int)s->nstates++;
}

static int d_state(kparser *p)
{
    int st;
    if (require_service(p, "state") != 0)
        return -1;
    if (p->ntok != 3 || strcmp(p->tok[1], "initial") != 0)
        FAIL(p, "expected 'state initial <STATE>'");
    if (p->cur->initial >= 0)
        FAIL(p, "duplicate 'state initial' (already '%s')", p->cur->states[p->cur->initial]);
    st = add_state(p, p->tok[2]);
    if (st < 0)
        return -1;
    p->cur->initial = st;
    return 0;
}

static int d_trans(kparser *p)
{
    kservice *s;
    ktrans *t;
    int from, to;

    if (require_service(p, "trans") != 0)
        return -1;
    s = p->cur;
    if (p->ntok != 4)
        FAIL(p, "expected 'trans <FROM> <MSG_ID> <TO>'");
    if (s->ntrans >= KCT_MAX_TRANS)
        FAIL(p, "too many transitions in service %s (limit %d)", s->name, KCT_MAX_TRANS);
    if (check_id(p, "message id", p->tok[2]) != 0)
        return -1;
    from = add_state(p, p->tok[1]);
    if (from < 0)
        return -1;
    to = add_state(p, p->tok[3]);
    if (to < 0)
        return -1;
    t = &s->trans[s->ntrans++];
    t->from = from;
    t->to = to;
    t->msg = -1;
    t->line = p->line;
    trc_strlcpy(t->msg_name, p->tok[2], sizeof t->msg_name);
    return 0;
}

/* Resolve forward references and run whole-service checks at `end`. */
static int finalize_service(kparser *p)
{
    kservice *s = p->cur;
    size_t i, j, k;

    for (i = 0; i < s->nmsgs; i++) {
        kmsg *m = &s->msgs[i];
        int r;
        if (m->reply_name[0] == '\0')
            continue;
        r = kservice_find_msg_id(s, m->reply_name);
        if (r < 0)
            FAIL_AT(p, m->line, "msg %s: reply '%s' is not declared in service %s",
                    m->id, m->reply_name, s->name);
        if (!s->msgs[r].is_reply)
            FAIL_AT(p, m->line, "msg %s: reply '%s' is a request message, not an rmsg",
                    m->id, m->reply_name);
        m->reply = r;
    }

    for (i = 0; i < s->ntrans; i++) {
        ktrans *t = &s->trans[i];
        int mi = kservice_find_msg_id(s, t->msg_name);
        if (mi < 0)
            FAIL_AT(p, t->line, "transition on unknown message '%s'", t->msg_name);
        if (s->msgs[mi].is_reply)
            FAIL_AT(p, t->line, "transition on reply '%s'; transitions are driven by "
                    "request messages", t->msg_name);
        t->msg = mi;
        for (j = 0; j < i; j++)
            if (s->trans[j].from == t->from && s->trans[j].msg == t->msg)
                FAIL_AT(p, t->line, "duplicate transition from '%s' on %s (first on line %u)",
                        s->states[t->from], t->msg_name, s->trans[j].line);
    }
    if (s->ntrans > 0 && s->initial < 0)
        FAIL(p, "service %s has transitions but no 'state initial <STATE>'", s->name);

    /* $req.<field> must name a field of at least one request answered by that reply.
     * Requests that lack it get 0 (or a contract-valid default) when the stub replies. */
    for (i = 0; i < s->nmsgs; i++) {
        const kmsg *r = &s->msgs[i];
        for (k = 0; k < r->nstubs; k++) {
            const kstub *st = &r->stubs[k];
            int answered_by_any = 0, has_field = 0;
            if (!st->is_copy)
                continue;
            for (j = 0; j < s->nmsgs; j++) {
                if (s->msgs[j].reply != (int)i)
                    continue;
                answered_by_any = 1;
                if (kmsg_find_field(&s->msgs[j], st->src) >= 0)
                    has_field = 1;
            }
            if (!answered_by_any)
                FAIL_AT(p, st->line, "stub %s.%s copies $req.%s, but no message declares "
                        "%s as its reply", r->id, r->fields[st->field].name, st->src, r->id);
            if (!has_field)
                FAIL_AT(p, st->line, "stub %s.%s refers to unknown request field '%s' (no "
                        "request answered by %s has it)", r->id, r->fields[st->field].name,
                        st->src, r->id);
        }
    }

    /* Global indices for per-message / per-field / per-pulse checker state. */
    for (i = 0; i < s->nmsgs; i++) {
        kmsg *m = &s->msgs[i];
        m->gidx = p->c->total_msgs++;
        for (j = 0; j < m->nfields; j++)
            m->fields[j].gidx = p->c->total_fields++;
    }
    for (i = 0; i < s->npulses; i++)
        s->pulses[i].gidx = p->c->total_pulses++;
    return 0;
}

static int d_end(kparser *p)
{
    if (require_service(p, "end") != 0)
        return -1;
    if (p->ntok != 1)
        FAIL(p, "unexpected '%s' after 'end'", p->tok[1]);
    if (finalize_service(p) != 0)
        return -1;
    p->c->svc[p->c->nsvc++] = p->cur;
    p->cur = NULL;
    return 0;
}

static int dispatch(kparser *p)
{
    const char *d = p->tok[0];

    if (strcmp(d, "kct") == 0)
        return d_kct(p);
    if (!p->have_header)
        FAIL(p, "expected 'kct 1' header before '%s'", d);
    if (strcmp(d, "service") == 0) return d_service(p);
    if (strcmp(d, "msg") == 0)     return d_msg(p, 0);
    if (strcmp(d, "rmsg") == 0)    return d_msg(p, 1);
    if (strcmp(d, "field") == 0)   return d_field(p);
    if (strcmp(d, "stub") == 0)    return d_stub(p);
    if (strcmp(d, "pulse") == 0)   return d_pulse(p);
    if (strcmp(d, "state") == 0)   return d_state(p);
    if (strcmp(d, "trans") == 0)   return d_trans(p);
    if (strcmp(d, "end") == 0)     return d_end(p);
    FAIL(p, "unknown directive '%s' (expected service, msg, rmsg, field, stub, pulse, "
            "state, trans or end)", d);
}

/* ---------------------------------------------------------------- public API */

int trc_contracts_parse(const char *text, size_t len, trc_contracts **out,
                         char *err, size_t errlen)
{
    kparser *p;
    int rc = 0, r;

    if (out != NULL)
        *out = NULL;
    if (err != NULL && errlen > 0)
        err[0] = '\0';
    if (out == NULL || (text == NULL && len > 0)) {
        if (err != NULL && errlen > 0)
            snprintf(err, errlen, "line 0: invalid arguments");
        return -1;
    }

    /* The parser state holds a 4 KiB line buffer; keep it off the (possibly small)
     * thread stack of the agent's control thread. */
    p = (kparser *)calloc(1, sizeof *p);
    if (p == NULL) {
        if (err != NULL && errlen > 0)
            snprintf(err, errlen, "line 0: out of memory");
        return -1;
    }
    p->text = text;
    p->len = len;
    /* Editors and PowerShell on Windows hosts like to prepend a UTF-8 byte order mark. */
    if (len >= 3 && memcmp(text, "\xEF\xBB\xBF", 3) == 0)
        p->pos = 3;
    p->err = err;
    p->errlen = errlen;
    p->c = (trc_contracts *)calloc(1, sizeof *p->c);
    if (p->c == NULL) {
        snprintf(p->msg, sizeof p->msg, "out of memory");
        set_error_at(p, 0);
        free(p);
        return -1;
    }

    while ((r = read_line(p)) > 0) {
        if (p->ntok == 0)
            continue;
        if (dispatch(p) != 0) {
            rc = -1;
            break;
        }
    }
    if (r < 0)
        rc = -1;

    if (rc == 0 && !p->have_header) {
        snprintf(p->msg, sizeof p->msg, "empty input; expected 'kct 1' header");
        set_error_at(p, p->line ? p->line : 1);
        rc = -1;
    }
    if (rc == 0 && p->cur != NULL) {
        snprintf(p->msg, sizeof p->msg, "service '%s' (opened on line %u) is missing 'end'",
                 p->cur->name, p->cur->line);
        set_error_at(p, p->line);
        rc = -1;
    }

    if (rc != 0) {
        free_service(p->cur);
        trc_contracts_free(p->c);
    } else {
        *out = p->c;
    }
    free(p);
    return rc;
}

size_t trc_contracts_service_count(const trc_contracts *c)
{
    return c ? c->nsvc : 0;
}

const char *trc_contracts_service_name(const trc_contracts *c, size_t i)
{
    return (c && i < c->nsvc) ? c->svc[i]->name : NULL;
}

const char *trc_contracts_contract_id(const trc_contracts *c, size_t i)
{
    return (c && i < c->nsvc) ? c->svc[i]->contract_id : NULL;
}

int trc_contracts_find_service(const trc_contracts *c, const char *service)
{
    size_t i;
    if (c == NULL || service == NULL)
        return -1;
    for (i = 0; i < c->nsvc; i++)
        if (strcmp(c->svc[i]->name, service) == 0)
            return (int)i;
    return -1;
}
