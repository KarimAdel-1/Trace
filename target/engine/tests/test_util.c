/*
 * test_util.c - harness, event capture, a strict JSON validator and fixtures.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <ctype.h>
#include <stdlib.h>
#include <string.h>

#include "test_util.h"

int t_checks;
int t_failures;
static const char *t_current = "";

void t_fail(const char *file, int line, const char *fmt, const char *a, const char *b)
{
    char msg[1024];
    snprintf(msg, sizeof msg, fmt, a, b);
    fprintf(stderr, "  FAIL [%s] %s:%d: %s\n", t_current, file, line, msg);
    t_failures++;
}

void run_test(const char *name, void (*fn)(void))
{
    int before = t_failures;
    t_current = name;
    fn();
    if (t_failures == before)
        printf("  ok    %s\n", name);
    else
        printf("  FAIL  %s\n", name);
}

/* ---------------------------------------------------------------- fixtures */

const char *const DEMO_KCT =
    "kct 1\n"
    "# Brake-by-wire demo contracts (see docs/ARCHITECTURE.md section 5)\n"
    "service keel_demo/brake_ctrl brake_ctrl\n"
    "msg BRAKE_INIT type 0x2000 size 4 4 reply BRAKE_ACK within_us 5000\n"
    "field BRAKE_INIT version u16 2 eq 1\n"
    "msg BRAKE_REQ type 0x2001 size 16 16 reply BRAKE_ACK within_us 5000 min_prio 15\n"
    "field BRAKE_REQ seq u32 4 monotonic\n"
    "field BRAKE_REQ decel_mps2 f32 8 range 0 9.81\n"
    "field BRAKE_REQ deadline_us u32 12\n"
    "rmsg BRAKE_ACK type 0x2081 size 8 8\n"
    "field BRAKE_ACK status u16 2 oneof 0,1\n"
    "field BRAKE_ACK seq u32 4\n"
    "stub BRAKE_ACK status 0\n"
    "stub BRAKE_ACK seq $req.seq\n"
    "pulse SENSOR_TICK code 1 period_us 10000 jitter_us 2000\n"
    "state initial idle\n"
    "trans idle BRAKE_INIT armed\n"
    "trans armed BRAKE_REQ armed\n"
    "end\n"
    "\n"
    "service keel_demo/fusion fusion\n"
    "msg RADAR_FRAME type 0x1001 size 16 16 reply RADAR_ACK within_us 2000\n"
    "field RADAR_FRAME seq u32 4 monotonic\n"
    "field RADAR_FRAME range_m f32 8 range 0 250\n"
    "field RADAR_FRAME closing_mps f32 12\n"
    "msg FUSION_LOG type 0x1010 size 4 64\n"
    "field FUSION_LOG level u8 2 oneof 0,1,2,3\n"
    "rmsg RADAR_ACK type 0x1081 size 8 8\n"
    "field RADAR_ACK status u16 2 eq 0\n"
    "field RADAR_ACK seq u16 4\n"
    "stub RADAR_ACK seq $req.seq\n"
    "pulse SENSOR_TICK code 1 period_us 10000 jitter_us 2000\n"
    "pulse WAKE code 5\n"
    "end\n";

keel_contracts *parse_ok(const char *text)
{
    keel_contracts *c = NULL;
    char err[256];
    int rc = keel_contracts_parse(text, strlen(text), &c, err, sizeof err);
    t_checks++;
    if (rc != 0 || c == NULL) {
        t_fail(__FILE__, __LINE__, "parse failed: %s%s", err, "");
        return NULL;
    }
    return c;
}

const char *parse_err(const char *text)
{
    static char err[512];
    keel_contracts *c = (keel_contracts *)1;
    int rc;
    err[0] = '\0';
    rc = keel_contracts_parse(text, strlen(text), &c, err, sizeof err);
    t_checks++;
    if (rc != -1 || c != NULL) {
        t_fail(__FILE__, __LINE__, "parse unexpectedly succeeded:\n%s%s", text, "");
        keel_contracts_free(c);
    }
    return err;
}

void put_u16(unsigned char *p, uint16_t v)
{
    p[0] = (unsigned char)v;
    p[1] = (unsigned char)(v >> 8);
}

void put_u32(unsigned char *p, uint32_t v)
{
    int i;
    for (i = 0; i < 4; i++)
        p[i] = (unsigned char)(v >> (8 * i));
}

void put_f32(unsigned char *p, float v)
{
    uint32_t r;
    memcpy(&r, &v, sizeof r);
    put_u32(p, r);
}

keel_observation obs_make(keel_obs_kind kind, const char *service, uint64_t corr, uint64_t t_ns,
                          const void *data, size_t len)
{
    keel_observation o;
    memset(&o, 0, sizeof o);
    o.kind = kind;
    o.t_ns = t_ns;
    strncpy(o.service, service, sizeof o.service - 1);
    strcpy(o.src.comp, "fusion");
    o.src.pid = 4242;
    o.src.tid = 1;
    o.src.prio = 20;
    strcpy(o.dst.comp, "brake_ctrl");
    o.dst.pid = 4343;
    o.dst.tid = -1;
    o.dst.prio = -1;
    o.corr = corr;
    o.data = data;
    o.len = len;
    return o;
}

/* ---------------------------------------------------------------- capture */

void cap_init(capture *c)
{
    memset(c, 0, sizeof *c);
    c->ev = (keel_event *)calloc(CAP_MAX, sizeof *c->ev);
    if (c->ev == NULL) {
        fprintf(stderr, "out of memory\n");
        exit(2);
    }
}

void cap_free(capture *c)
{
    free(c->ev);
    c->ev = NULL;
}

void cap_reset(capture *c)
{
    c->n = 0;
}

void cap_emit(void *ctx, const keel_event *ev)
{
    capture *c = (capture *)ctx;
    static char json[8192];
    size_t n = keel_event_to_json(ev, "test-run_1", json, sizeof json);

    if (n >= sizeof json || !json_valid(json)) {
        c->json_bad++;
        fprintf(stderr, "  invalid event JSON: %s\n", json);
    }
    if (c->last_seq != 0 && ev->seq <= c->last_seq)
        c->seq_bad++;
    c->last_seq = ev->seq;
    if (c->n < CAP_MAX)
        c->ev[c->n++] = *ev;
}

size_t cap_count_rule(const capture *c, const char *rule)
{
    size_t i, n = 0;
    for (i = 0; i < c->n; i++)
        if (c->ev[i].kind == KEEL_EV_VIOLATION && (rule == NULL || strcmp(c->ev[i].rule, rule) == 0))
            n++;
    return n;
}

size_t cap_count_kind(const capture *c, keel_event_kind kind)
{
    size_t i, n = 0;
    for (i = 0; i < c->n; i++)
        if (c->ev[i].kind == kind)
            n++;
    return n;
}

const keel_event *cap_find_rule(const capture *c, const char *rule)
{
    size_t i;
    for (i = 0; i < c->n; i++)
        if (c->ev[i].kind == KEEL_EV_VIOLATION && strcmp(c->ev[i].rule, rule) == 0)
            return &c->ev[i];
    return NULL;
}

const keel_event *cap_last_kind(const capture *c, keel_event_kind kind)
{
    size_t i = c->n;
    while (i-- > 0)
        if (c->ev[i].kind == kind)
            return &c->ev[i];
    return NULL;
}

void cap_dump(const capture *c)
{
    size_t i;
    static char json[8192];
    for (i = 0; i < c->n; i++) {
        keel_event_to_json(&c->ev[i], "dump", json, sizeof json);
        fprintf(stderr, "    %s\n", json);
    }
}

/* ---------------------------------------------------------------- JSON validator */

/* Strict RFC 8259 recursive-descent validator (structure, strings, numbers, UTF-8 is
 * checked by the engine tests separately). */
typedef struct { const char *p; int depth; } jp;

static void ws(jp *j) { while (*j->p == ' ' || *j->p == '\t' || *j->p == '\n' || *j->p == '\r') j->p++; }
static int value(jp *j);

static int string(jp *j)
{
    if (*j->p != '"')
        return 0;
    j->p++;
    while (*j->p != '"') {
        unsigned char c = (unsigned char)*j->p;
        if (c == '\0' || c < 0x20)
            return 0;
        if (c == '\\') {
            j->p++;
            if (*j->p == 'u') {
                int i;
                for (i = 1; i <= 4; i++)
                    if (!isxdigit((unsigned char)j->p[i]))
                        return 0;
                j->p += 5;
                continue;
            }
            if (strchr("\"\\/bfnrt", *j->p) == NULL || *j->p == '\0')
                return 0;
        }
        j->p++;
    }
    j->p++;
    return 1;
}

static int number(jp *j)
{
    const char *p = j->p;
    if (*p == '-')
        p++;
    if (*p == '0')
        p++;
    else if (*p >= '1' && *p <= '9')
        while (isdigit((unsigned char)*p)) p++;
    else
        return 0;
    if (*p == '.') {
        p++;
        if (!isdigit((unsigned char)*p))
            return 0;
        while (isdigit((unsigned char)*p)) p++;
    }
    if (*p == 'e' || *p == 'E') {
        p++;
        if (*p == '+' || *p == '-')
            p++;
        if (!isdigit((unsigned char)*p))
            return 0;
        while (isdigit((unsigned char)*p)) p++;
    }
    j->p = p;
    return 1;
}

static int lit(jp *j, const char *w)
{
    size_t n = strlen(w);
    if (strncmp(j->p, w, n) != 0)
        return 0;
    j->p += n;
    return 1;
}

static int value(jp *j)
{
    ws(j);
    if (++j->depth > 64)
        return 0;
    switch (*j->p) {
    case '{':
        j->p++; ws(j);
        if (*j->p == '}') { j->p++; break; }
        for (;;) {
            ws(j);
            if (!string(j)) return 0;
            ws(j);
            if (*j->p++ != ':') return 0;
            if (!value(j)) return 0;
            ws(j);
            if (*j->p == ',') { j->p++; continue; }
            if (*j->p == '}') { j->p++; break; }
            return 0;
        }
        break;
    case '[':
        j->p++; ws(j);
        if (*j->p == ']') { j->p++; break; }
        for (;;) {
            if (!value(j)) return 0;
            ws(j);
            if (*j->p == ',') { j->p++; continue; }
            if (*j->p == ']') { j->p++; break; }
            return 0;
        }
        break;
    case '"': if (!string(j)) return 0; break;
    case 't': if (!lit(j, "true")) return 0; break;
    case 'f': if (!lit(j, "false")) return 0; break;
    case 'n': if (!lit(j, "null")) return 0; break;
    default:  if (!number(j)) return 0; break;
    }
    j->depth--;
    return 1;
}

int json_valid(const char *s)
{
    jp j;
    j.p = s;
    j.depth = 0;
    if (!value(&j))
        return 0;
    ws(&j);
    return *j.p == '\0';
}
