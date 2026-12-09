/*
 * fuzz_engine.c - deterministic, seeded fuzz harness for libkeel-engine.
 *
 *   fuzz_engine [iterations] [seed]          defaults: 200000, 0x6b65656c
 *
 * Every iteration mutates one of a few valid KCT bundles (byte flips, dictionary tokens,
 * CRLF / tab / BOM / comment insertion, line duplication, deletion and swaps, truncation,
 * very long lines and tokens) and parses it. Bundles that parse are driven with a random
 * observation stream: valid and invalid payloads, short and empty ones, reused and unknown
 * corr values, out-of-order and unpaired replies, bursts that overflow the pending table,
 * time that goes backwards, huge gaps and timestamps near UINT64_MAX, NaN/inf floats,
 * component and service names that fill their arrays without a NUL, and random ticks.
 *
 * Inputs the engine reads (KCT text, payloads, the stub reply buffer) are placed flush
 * against an inaccessible guard page, so any read or write past their end crashes the
 * harness even without AddressSanitizer (which zig cannot provide on Windows). Build it
 * with -fsanitize=undefined to catch undefined behaviour too (host_test does both).
 *
 * Invariants checked on every event:
 *   - seq strictly increasing by one (reserve_seq interleaved), kinds and rules from the
 *     closed sets, severity warning iff pulse.period;
 *   - evidence: 1..8 entries, each a seq emitted earlier in this run (not a reserved one),
 *     citing base events (except pulse.period's pulse.missing), no duplicates;
 *   - tick violations are not timestamped before the event they cite;
 *   - all strings NUL-terminated inside their arrays, no over-read of unterminated
 *     observation strings into the next struct member;
 *   - JSON: strict RFC 8259, valid UTF-8, length == return value, and a truncated
 *     serialisation is a NUL-terminated prefix that returns the same length;
 *   - statistics agree with the events seen; stub replies fit the buffer and carry the
 *     declared reply type.
 * Any failure prints the seed, iteration and offending input, and exits 1.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#if defined(_WIN32)
#  define WIN32_LEAN_AND_MEAN
#  include <windows.h>
#else
#  define _DEFAULT_SOURCE
#  include <sys/mman.h>
#  include <unistd.h>
#endif

#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "keel_engine.h"
#include "keel_internal.h"
#include "../test_util.h"

/* ------------------------------------------------------------------------- PRNG */

static uint64_t g_rng;

static uint64_t rnd(void)
{
    g_rng ^= g_rng >> 12;
    g_rng ^= g_rng << 25;
    g_rng ^= g_rng >> 27;
    return g_rng * 0x2545F4914F6CDD1DULL;
}

static uint32_t rn(uint32_t n) { return n ? (uint32_t)(rnd() % n) : 0; }
static int chance(uint32_t per_1000) { return rn(1000) < per_1000; }

/* ------------------------------------------------------------------------- guard pages */

#define ARENA_BYTES (1u << 17)

typedef struct {
    unsigned char *base;   /* ARENA_BYTES of read/write memory, then one no-access page */
} arena;

static void arena_init(arena *a)
{
#if defined(_WIN32)
    SYSTEM_INFO si;
    DWORD old;
    size_t page;
    GetSystemInfo(&si);
    page = si.dwPageSize;
    a->base = (unsigned char *)VirtualAlloc(NULL, ARENA_BYTES + page, MEM_RESERVE | MEM_COMMIT,
                                            PAGE_READWRITE);
    if (a->base == NULL || !VirtualProtect(a->base + ARENA_BYTES, page, PAGE_NOACCESS, &old)) {
        fprintf(stderr, "guard page setup failed\n");
        exit(2);
    }
#else
    size_t page = (size_t)sysconf(_SC_PAGESIZE);
    void *p = mmap(NULL, ARENA_BYTES + page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p == MAP_FAILED || mprotect((unsigned char *)p + ARENA_BYTES, page, PROT_NONE) != 0) {
        fprintf(stderr, "guard page setup failed\n");
        exit(2);
    }
    a->base = (unsigned char *)p;
#endif
}

/* n bytes ending exactly at the guard page. */
static unsigned char *arena_place(arena *a, const void *src, size_t n)
{
    unsigned char *p;
    if (n > ARENA_BYTES)
        n = ARENA_BYTES;
    p = a->base + ARENA_BYTES - n;
    if (src != NULL && n > 0)
        memcpy(p, src, n);
    return p;
}

static arena g_text, g_payload, g_reply;

/* ------------------------------------------------------------------------- corpus */

static const char *const SEEDS[] = {
    /* the brake-by-wire demo, as keel's compiler emits it */
    "kct 1\n"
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
    "state initial idle\n"
    "trans idle BRAKE_INIT armed\n"
    "trans armed BRAKE_REQ armed\n"
    "end\n"
    "service keel_demo/fusion radar_fusion\n"
    "msg RADAR_FRAME type 0x1001 size 16 16 reply RADAR_ACK within_us 2000\n"
    "field RADAR_FRAME seq u32 4 monotonic\n"
    "field RADAR_FRAME range_m f32 8\n"
    "field RADAR_FRAME closing_mps f32 12\n"
    "rmsg RADAR_ACK type 0x1081 size 8 8\n"
    "field RADAR_ACK status u16 2\n"
    "field RADAR_ACK seq u32 4\n"
    "stub RADAR_ACK status 0\n"
    "stub RADAR_ACK seq $req.seq\n"
    "pulse SENSOR_TICK code 1 period_us 10000 jitter_us 2000\n"
    "end\n",
    /* every field type and constraint, variable sizes, pulses, a dead-end protocol */
    "kct 1\r\n"
    "service test/edge edge\r\n"
    "msg PING type 0x3000 size 8 24 reply PONG within_us 1000 min_prio 20\r\n"
    "field PING ver u8 2 eq 3\r\n"
    "field PING mode i8 3 oneof -1,0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20\r\n"
    "field PING ctr u32 4 monotonic\r\n"
    "field PING big u64 8 range 0 0xFFFFFFFFFFFFFFF0\r\n"
    "field PING x f64 16 range -1.5 1e300 monotonic\r\n"
    "msg FIRE type 0x3001 size 8 8\r\n"
    "field FIRE level f32 4 range 0.25 9.81\r\n"
    "rmsg PONG type 0x3080 size 8 8\r\n"
    "field PONG status i16 2 oneof 0,1\r\n"
    "field PONG ctr u32 4 monotonic\r\n"
    "rmsg OTHER type 0x3081 size 4 4\r\n"
    "stub PONG ctr $req.ctr\r\n"
    "pulse TICK code 5 period_us 2000 jitter_us 100\r\n"
    "pulse ONCE code 6\r\n"
    "state initial off\r\n"
    "trans off PING on\r\n"
    "trans on FIRE done\r\n"
    "end\r\n"
    "service test/plain plain\r\n"
    "msg ECHO type 0x10 size 2 2\r\n"
    "end\r\n",
    /* signed and 64-bit types, stubs with saturating copies, tabs and trailing comments */
    "kct 1   # header\n"
    "service\tsvc/wide\twide\n"
    "msg\tW\ttype 0x4000 size 2 64 reply WR within_us 1 # 1 us deadline\n"
    "field W a i64 2 range -9223372036854775808 9223372036854775807\n"
    "field W b u64 10 eq 18446744073709551615\n"
    "field W c i16 18 range -5 5 monotonic\n"
    "field W d f32 20 oneof 0.1,0.2,0.5 monotonic\n"
    "field W e i32 24 eq -1\n"
    "field W f f64 28 range -1e-300 1e-300\n"
    "msg N type 0x4001 size 2 2\n"
    "rmsg WR type 0x4080 size 2 40\n"
    "field WR s u8 2 range 3 7\n"
    "field WR t i8 3 eq -4\n"
    "field WR u u16 4 oneof 9,10\n"
    "field WR v u32 8\n"
    "field WR w i64 16\n"
    "field WR x f32 24 range 1 2\n"
    "stub WR v $req.a\n"
    "stub WR w $req.b\n"
    "stub WR x 1.5\n"
    "pulse P0 code 0 period_us 1 jitter_us 0\n"
    "pulse PN code -128\n"
    "pulse PX code 127 period_us 4294967295000 jitter_us 4294967295000\n"
    "state initial a\n"
    "trans a W b\n"
    "trans b W a\n"
    "trans b N b\n"
    "end\n",
};
#define NSEEDS (sizeof SEEDS / sizeof SEEDS[0])

static const char *const DICT[] = {
    "kct", "kct 1", "service", "msg", "rmsg", "field", "stub", "pulse", "state", "trans", "end",
    "type", "size", "reply", "within_us", "min_prio", "eq", "range", "oneof", "monotonic",
    "code", "period_us", "jitter_us", "initial", "$req.", "$req.seq", "$req.a", "$x",
    "0", "1", "2", "-1", "0x", "0X10", "0xFFFF", "0x10000", "0xFFFFFFFFFFFFFFFF",
    "0x10000000000000000", "18446744073709551615", "18446744073709551616",
    "-9223372036854775808", "-9223372036854775809", "9223372036854775808", "4294967295",
    "4294967296", "4294967295000", "4294967295001", "1e308", "1e309", "-1e309", "1e-400",
    "-0", "-0.0", ".5", "5.", "1.5e", "1e+", "nan", "NaN", "inf", "-inf", "0x1p3", "1,2,,3",
    ",", "1,", "u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f32", "f64", "u24",
    "\r\n", "\r", "\n", "\t", " ", "#", "# c\n", "\n\n", "\xEF\xBB\xBF", "\xC3\xA9", "\xFF",
    "\x01", "\x7F", "\"", "\\", "end\nservice s2 c2\n", "state initial s\n",
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
};
#define NDICT (sizeof DICT / sizeof DICT[0])

static const unsigned char INTERESTING_CHARS[] = {
    ' ', '\t', '\r', '\n', '#', ',', '$', '.', '-', '+', '0', '9', 'x', 'e', '\0', 0xff, 0xef,
    0x80, 0x01, 0x7f, '_', 'A', 'z'
};

/* ------------------------------------------------------------------------- mutation */

#define TEXT_MAX (ARENA_BYTES - 1024)

typedef struct {
    char   *b;
    size_t  n;
} text;

static void t_insert(text *t, size_t at, const char *s, size_t n)
{
    if (t->n + n > TEXT_MAX)
        return;
    if (at > t->n)
        at = t->n;
    memmove(t->b + at + n, t->b + at, t->n - at);
    memcpy(t->b + at, s, n);
    t->n += n;
}

static void t_erase(text *t, size_t at, size_t n)
{
    if (at >= t->n)
        return;
    if (n > t->n - at)
        n = t->n - at;
    memmove(t->b + at, t->b + at + n, t->n - at - n);
    t->n -= n;
}

/* Byte range [s, e) of the line containing position pos (e includes the '\n'). */
static void line_at(const text *t, size_t pos, size_t *s, size_t *e)
{
    size_t a = pos, b = pos;
    while (a > 0 && t->b[a - 1] != '\n')
        a--;
    while (b < t->n && t->b[b] != '\n')
        b++;
    if (b < t->n)
        b++;
    *s = a;
    *e = b;
}

static char g_tmp[TEXT_MAX];

static void mutate(text *t)
{
    size_t pos = t->n ? rn((uint32_t)t->n + 1) : 0, s, e, s2, e2, i;
    switch (rn(14)) {
    case 0:
        if (t->n)
            t->b[rn((uint32_t)t->n)] = (char)rn(256);
        break;
    case 1:
        if (t->n)
            t->b[rn((uint32_t)t->n)] = (char)INTERESTING_CHARS[rn(sizeof INTERESTING_CHARS)];
        break;
    case 2: case 3: {
        const char *w = DICT[rn(NDICT)];
        char sp = chance(500) ? ' ' : '\t';
        t_insert(t, pos, &sp, 1);
        t_insert(t, pos + 1, w, strlen(w));
        break;
    }
    case 4:
        t_erase(t, pos, 1 + rn(40));
        break;
    case 5:                                   /* duplicate a line */
        if (t->n) {
            line_at(t, rn((uint32_t)t->n), &s, &e);
            memcpy(g_tmp, t->b + s, e - s);
            t_insert(t, e, g_tmp, e - s);
        }
        break;
    case 6:                                   /* delete a line */
        if (t->n) {
            line_at(t, rn((uint32_t)t->n), &s, &e);
            t_erase(t, s, e - s);
        }
        break;
    case 7:                                   /* move a line elsewhere */
        if (t->n) {
            line_at(t, rn((uint32_t)t->n), &s, &e);
            memcpy(g_tmp, t->b + s, e - s);
            i = e - s;
            t_erase(t, s, i);
            line_at(t, t->n ? rn((uint32_t)t->n) : 0, &s2, &e2);
            t_insert(t, s2, g_tmp, i);
        }
        break;
    case 8:                                   /* LF -> CRLF everywhere */
        for (i = 0; i < t->n; i++)
            if (t->b[i] == '\n' && (i == 0 || t->b[i - 1] != '\r')) {
                t_insert(t, i, "\r", 1);
                i++;
            }
        break;
    case 9:
        t_insert(t, 0, "\xEF\xBB\xBF", 3);
        break;
    case 10:
        t->n = pos;
        break;
    case 11: {                                /* very long line or token */
        size_t n = chance(500) ? 4090 + rn(12) : 60 + rn(80);
        char c = chance(500) ? 'A' : ' ';
        if (n + t->n < TEXT_MAX) {
            memset(g_tmp, c, n);
            t_insert(t, pos, g_tmp, n);
        }
        break;
    }
    case 12:                                  /* trailing comment / whitespace on a line */
        if (t->n) {
            line_at(t, rn((uint32_t)t->n), &s, &e);
            if (e > s && t->b[e - 1] == '\n')
                e--;
            if (e > s && t->b[e - 1] == '\r')
                e--;
            t_insert(t, e, chance(500) ? " # trailing" : " \t ", chance(500) ? 11 : 3);
        }
        break;
    default: {                                /* replace a number token with another number */
        static const char *const nums[] = {
            "0", "1", "-1", "65535", "65536", "0x7FFF", "255", "256", "1.5", "-2e3", "1e30",
            "4294967295", "18446744073709551615", "-128", "127", "128", "9.81", "0.1"
        };
        for (i = pos; i < t->n && !(t->b[i] >= '0' && t->b[i] <= '9'); i++)
            ;
        if (i < t->n) {
            size_t j = i;
            const char *w = nums[rn(sizeof nums / sizeof nums[0])];
            while (j < t->n && t->b[j] != ' ' && t->b[j] != '\t' && t->b[j] != '\n' &&
                   t->b[j] != '\r' && t->b[j] != ',')
                j++;
            t_erase(t, i, j - i);
            t_insert(t, i, w, strlen(w));
        }
        break;
    }
    }
}

/* ------------------------------------------------------------------------- failure */

static uint64_t g_seed;
static unsigned long g_iter;
static const text *g_cur_text;

static void die(const char *what)
{
    size_t i;
    fprintf(stderr, "\nFUZZ FAILURE: %s\n  seed=0x%" PRIx64 " iteration=%lu\n", what, g_seed, g_iter);
    if (g_cur_text != NULL) {
        fprintf(stderr, "  KCT (%lu bytes, escaped):\n  ", (unsigned long)g_cur_text->n);
        for (i = 0; i < g_cur_text->n && i < 8192; i++) {
            unsigned char c = (unsigned char)g_cur_text->b[i];
            if (c == '\n')
                fputs("\\n\n  ", stderr);
            else if (c < 0x20 || c >= 0x7f)
                fprintf(stderr, "\\x%02x", c);
            else
                fputc(c, stderr);
        }
        fputc('\n', stderr);
    }
    exit(1);
}

/* ------------------------------------------------------------------------- invariants */

#define SEQ_LOG (1u << 16)

typedef struct {
    uint64_t first_seq, next_seq;
    unsigned char kind[SEQ_LOG];       /* 0 = reserved, else keel_event_kind; indexed seq-first */
    uint64_t t[SEQ_LOG];
    uint64_t n_msg, n_reply, n_pulse, n_err, n_warn;
    int      overflowed;
} runlog;

static runlog g_log;
static char g_json[1 << 15], g_json2[1 << 15];

static const char *const RULES[] = {
    "size", "unknown_type", "field.eq", "field.range", "field.oneof", "field.monotonic",
    "reply.type", "reply.size", "reply.field", "timing.reply_within", "timing.no_reply",
    "pulse.period", "pulse.missing", "protocol.order", "prio.min", "transport.error"
};

static int terminated(const char *s, size_t cap) { return memchr(s, '\0', cap) != NULL; }

static int utf8_ok(const unsigned char *s, size_t n)
{
    size_t i = 0;
    while (i < n) {
        unsigned char c = s[i];
        size_t need, k;
        unsigned char lo = 0x80, hi = 0xBF;
        if (c < 0x80) { i++; continue; }
        if (c >= 0xC2 && c <= 0xDF) need = 1;
        else if (c >= 0xE0 && c <= 0xEF) { need = 2; if (c == 0xE0) lo = 0xA0; if (c == 0xED) hi = 0x9F; }
        else if (c >= 0xF0 && c <= 0xF4) { need = 3; if (c == 0xF0) lo = 0x90; if (c == 0xF4) hi = 0x8F; }
        else return 0;
        if (i + need >= n)
            return 0;
        if (s[i + 1] < lo || s[i + 1] > hi)
            return 0;
        for (k = 2; k <= need; k++)
            if (s[i + k] < 0x80 || s[i + k] > 0xBF)
                return 0;
        i += need + 1;
    }
    return 1;
}

static void check_json(const keel_event *ev)
{
    size_t n = keel_event_to_json(ev, chance(10) ? "run\"\\\x01\xff" : "fuzz", g_json, sizeof g_json);
    size_t cap, m;
    if (n >= sizeof g_json)
        die("event JSON larger than 32 KiB");
    if (strlen(g_json) != n)
        die("keel_event_to_json return value != strlen");
    if (!json_valid(g_json))
        die("event JSON is not valid JSON");
    if (!utf8_ok((const unsigned char *)g_json, n))
        die("event JSON is not valid UTF-8");
    if (memchr(g_json, '\n', n) != NULL)
        die("event JSON contains a newline");
    /* truncated serialisation: same return value, NUL-terminated prefix, nothing past cap */
    if (!chance(250))
        return;
    m = keel_event_to_json(ev, "fuzz", g_json, sizeof g_json);
    cap = rn((uint32_t)m + 2);
    memset(g_json2, 'Q', cap + 1);
    if (keel_event_to_json(ev, "fuzz", cap ? g_json2 : NULL, cap) != m)
        die("truncated keel_event_to_json returned a different length");
    if (cap > 0) {
        size_t pl = strlen(g_json2);
        if (pl != (m < cap ? m : cap - 1) || memcmp(g_json2, g_json, pl) != 0)
            die("truncated JSON is not a NUL-terminated prefix");
    }
    if (g_json2[cap] != 'Q')
        die("keel_event_to_json wrote past cap");
}

static void on_event(void *ctx, const keel_event *ev)
{
    runlog *L = &g_log;
    size_t i, j;
    (void)ctx;

    if (ev->seq != L->next_seq)
        die("seq is not the next expected seq");
    L->next_seq++;
    if (ev->kind < KEEL_EV_MSG || ev->kind > KEEL_EV_VIOLATION)
        die("unknown event kind");
    if (!terminated(ev->service, sizeof ev->service) || !terminated(ev->msg_id, sizeof ev->msg_id) ||
        !terminated(ev->src.comp, sizeof ev->src.comp) || !terminated(ev->dst.comp, sizeof ev->dst.comp) ||
        !terminated(ev->rule, sizeof ev->rule) || !terminated(ev->field, sizeof ev->field) ||
        !terminated(ev->expected, sizeof ev->expected) ||
        !terminated(ev->observed, sizeof ev->observed) || !terminated(ev->message, sizeof ev->message))
        die("event string not NUL-terminated inside its array");
    if (ev->payload_len > KEEL_PAYLOAD_MAX || ev->decoded_count > KEEL_MAX_DECODED ||
        ev->evidence_count > KEEL_MAX_EVIDENCE)
        die("event count field out of bounds");
    /* An unterminated observation string (filled with 'Z', next member also 'Z') must not be
     * read past its array. */
    if (strstr(ev->message, "ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ") != NULL ||
        strstr(ev->expected, "ZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZZ") != NULL)
        die("observation string read past its array");

    if (ev->seq - L->first_seq < SEQ_LOG) {
        L->kind[ev->seq - L->first_seq] = (unsigned char)ev->kind;
        L->t[ev->seq - L->first_seq] = ev->t_ns;
    } else {
        L->overflowed = 1;
    }

    switch (ev->kind) {
    case KEEL_EV_MSG:   L->n_msg++; break;
    case KEEL_EV_REPLY:
        L->n_reply++;
        if (ev->latency_ns < -1)
            die("reply latency_ns < -1");
        break;
    case KEEL_EV_PULSE: L->n_pulse++; break;
    case KEEL_EV_VIOLATION: {
        int known = 0, is_warn = ev->severity == KEEL_SEV_WARNING;
        for (i = 0; i < sizeof RULES / sizeof RULES[0]; i++)
            if (strcmp(ev->rule, RULES[i]) == 0)
                known = 1;
        if (!known)
            die("violation rule outside the closed set");
        if (is_warn != (strcmp(ev->rule, "pulse.period") == 0))
            die("severity does not match rule");
        if (is_warn) L->n_warn++; else L->n_err++;
        if (ev->evidence_count == 0)
            die("violation without evidence");
        for (i = 0; i < ev->evidence_count; i++) {
            uint64_t s = ev->evidence[i];
            unsigned char k;
            if (s < L->first_seq || s >= ev->seq)
                die("evidence cites a seq that was not emitted before the violation");
            for (j = 0; j < i; j++)
                if (ev->evidence[j] == s)
                    die("duplicate evidence seq");
            if (s - L->first_seq >= SEQ_LOG)
                continue;
            k = L->kind[s - L->first_seq];
            if (k == 0)
                die("evidence cites a reserved (non-engine) seq");
            if (k == KEEL_EV_VIOLATION && !(strcmp(ev->rule, "pulse.period") == 0 && i == 2))
                die("evidence cites a violation");
            if ((strcmp(ev->rule, "timing.no_reply") == 0 || strcmp(ev->rule, "pulse.missing") == 0) &&
                ev->t_ns < L->t[s - L->first_seq])
                die("tick violation timestamped before the event it cites");
        }
        break;
    }
    }
    check_json(ev);
}

/* ------------------------------------------------------------------------- observations */

static void fill_name(char *dst, size_t cap, const char *name)
{
    if (chance(30)) {                 /* fill the whole array, no NUL */
        memset(dst, 'Z', cap);
    } else {
        keel_strlcpy(dst, name, cap);
    }
}

static void random_endpoint(keel_endpoint *e)
{
    static const char *const comps[] = { "fusion", "brake_ctrl", "", "radar", "k\"e\\l\x01\xff" };
    memset(e, 0, sizeof *e);
    fill_name(e->comp, sizeof e->comp, comps[rn(5)]);
    if ((unsigned char)e->comp[0] == 'Z' && e->comp[KEEL_NAME_MAX - 1] == 'Z') {
        e->pid = 0x5A5A5A5A;          /* 'ZZZZ': an over-read would run on into these */
        e->tid = 0x5A5A5A5A;
        e->prio = chance(500) ? 0x5A5A5A5A : (int32_t)rn(64);
        return;
    }
    e->pid = chance(100) ? -1 : (int32_t)rn(100000);
    e->tid = chance(100) ? -1 : (int32_t)rn(64);
    e->prio = chance(100) ? -1 : (chance(20) ? (int32_t)(rnd() & 0xffffffffu) : (int32_t)rn(64));
}

static void put_le(unsigned char *p, uint64_t v, size_t w)
{
    size_t i;
    for (i = 0; i < w; i++)
        p[i] = (unsigned char)(v >> (8 * i));
}

/* A payload for message m (or random bytes when m is NULL). */
static size_t make_payload(const kmsg *m, unsigned char *buf, size_t cap)
{
    size_t len, i;
    for (i = 0; i < cap; i++)
        buf[i] = (unsigned char)rnd();
    if (m == NULL)
        return rn(chance(100) ? (uint32_t)cap : 24);
    if (chance(850)) {
        uint32_t span = m->size_max - m->size_min;
        len = m->size_min + (span > 300 ? rn(300) : rn(span + 1));
    } else {
        len = rn(300);
    }
    if (len > cap)
        len = cap;
    if (len >= 2)
        put_le(buf, m->type, 2);
    for (i = 0; i < m->nfields; i++) {
        const kfield *f = &m->fields[i];
        size_t w = kft_width(f->type);
        if ((uint64_t)f->offset + w > len || chance(300))
            continue;
        if (f->has_eq && chance(600)) {
            kval_encode(f->type, f->eq, buf + f->offset);
        } else if (f->has_range && chance(500)) {
            kval_encode(f->type, chance(500) ? f->lo : f->hi, buf + f->offset);
        } else if (f->oneof != NULL && chance(600)) {
            kval_encode(f->type, f->oneof[rn((uint32_t)f->noneof)], buf + f->offset);
        } else if (kft_is_float(f->type) && chance(300)) {
            static const uint64_t specials64[] = {
                0x7ff8000000000000ULL, 0x7ff0000000000000ULL, 0xfff0000000000000ULL,
                0x8000000000000000ULL, 0x0000000000000001ULL, 0x7fefffffffffffffULL
            };
            static const uint32_t specials32[] = {
                0x7fc00000u, 0x7f800000u, 0xff800000u, 0x80000000u, 0x00000001u, 0x7f7fffffu,
                0x411cf5c3u /* 9.81f */
            };
            if (f->type == KFT_F64)
                put_le(buf + f->offset, specials64[rn(6)], 8);
            else
                put_le(buf + f->offset, specials32[rn(7)], 4);
        } else if (f->monotonic && chance(500)) {
            static uint64_t ctr;
            put_le(buf + f->offset, chance(800) ? ++ctr : ctr - rn(3), w);
        }
    }
    return len;
}

typedef struct {
    uint64_t t;
    uint64_t corrs[256];
    size_t   ncorr;
    uint64_t next_corr;
} obs_state;

static uint64_t next_time(obs_state *st)
{
    uint32_t r = rn(1000);
    if (r < 5)
        st->t = UINT64_MAX - rn(1000000000u);          /* near the end of time */
    else if (r < 20 && st->t > 0)
        st->t -= rn(r < 10 ? 1000u : 50000000u);        /* time going backwards */
    else if (r < 30)
        st->t += (uint64_t)rn(1000000) * 1000000u;      /* gap of up to ~17 minutes */
    else if (st->t < UINT64_MAX - 30000000u)
        st->t += rn(30000000u);
    return st->t;
}

static const kservice *pick_service(const keel_contracts *c, char *name_out)
{
    uint32_t r = rn(100);
    if (c->nsvc > 0 && r < 85) {
        const kservice *s = c->svc[rn((uint32_t)c->nsvc)];
        keel_strlcpy(name_out, s->name, KEEL_SERVICE_MAX);
        return s;
    }
    if (r < 92)
        keel_strlcpy(name_out, "unknown/svc", KEEL_SERVICE_MAX);
    else
        memset(name_out, 'Z', KEEL_SERVICE_MAX);        /* no NUL at all */
    return NULL;
}

static void one_observation(keel_checker *k, const keel_contracts *c, obs_state *st)
{
    keel_observation o;
    unsigned char buf[320];
    const kservice *s;
    uint32_t r = rn(100);

    memset(&o, 0, sizeof o);
    s = pick_service(c, o.service);
    random_endpoint(&o.src);
    random_endpoint(&o.dst);
    o.t_ns = next_time(st);

    if (r < 40) {                                       /* SEND */
        const kmsg *m = NULL;
        size_t len;
        if (s != NULL && s->nmsgs > 0 && chance(900))
            m = &s->msgs[rn((uint32_t)s->nmsgs)];       /* sometimes a reply type */
        len = make_payload(m, buf, sizeof buf);
        o.kind = KEEL_OBS_SEND;
        if (chance(100) && st->ncorr > 0)
            o.corr = st->corrs[rn((uint32_t)st->ncorr)];   /* corr reuse */
        else
            o.corr = chance(20) ? rnd() : ++st->next_corr;
        if (st->ncorr < sizeof st->corrs / sizeof st->corrs[0])
            st->corrs[st->ncorr++] = o.corr;
        else
            st->corrs[rn((uint32_t)st->ncorr)] = o.corr;
        o.data = chance(10) ? NULL : arena_place(&g_payload, buf, len);
        o.len = chance(5) ? len + 7 : len;               /* data NULL with len > 0 */
        if (o.data != NULL)
            o.len = len;
    } else if (r < 75) {                                /* REPLY / ERROR, out of order */
        const kmsg *m = NULL;
        size_t len;
        if (s != NULL && s->nmsgs > 0 && chance(900))
            m = &s->msgs[rn((uint32_t)s->nmsgs)];
        len = make_payload(m, buf, sizeof buf);
        o.kind = chance(80) ? KEEL_OBS_ERROR : KEEL_OBS_REPLY;
        o.status = chance(100) ? -(int32_t)rn(400) : (int32_t)rn(16);
        if (chance(5))
            o.status = INT32_MIN;
        if (st->ncorr > 0 && chance(900)) {
            size_t i = rn((uint32_t)st->ncorr);
            o.corr = st->corrs[i];
            st->corrs[i] = st->corrs[--st->ncorr];
        } else {
            o.corr = rnd();
        }
        o.data = arena_place(&g_payload, buf, len);
        o.len = len;
    } else if (r < 92) {                                /* PULSE */
        o.kind = KEEL_OBS_PULSE;
        if (s != NULL && s->npulses > 0 && chance(850))
            o.pulse_code = s->pulses[rn((uint32_t)s->npulses)].code;
        else
            o.pulse_code = chance(100) ? (int32_t)(rnd() & 0xffffffffu) : (int32_t)rn(256) - 128;
        o.pulse_value = (int32_t)(rnd() & 0xffffffffu);
        if (chance(300)) {
            o.data = arena_place(&g_payload, buf, 8);
            o.len = 8;
        }
    } else if (r < 99) {
        keel_checker_tick(k, chance(900) ? o.t_ns : rnd());
        return;
    } else {
        uint64_t sq = keel_checker_reserve_seq(k);
        if (sq != g_log.next_seq)
            die("reserve_seq returned an unexpected seq");
        g_log.next_seq++;
        return;
    }
    if (chance(3))
        o.kind = (keel_obs_kind)(rn(3) == 0 ? 0 : 5 + rn(5));   /* invalid kind: ignored */
    keel_checker_observe(k, &o);
}

static void check_stub(const keel_contracts *c)
{
    unsigned char req[320];
    char mid[KEEL_NAME_MAX];
    size_t si, len, cap;
    const kservice *s;
    const kmsg *m = NULL;
    unsigned char *out;
    int n;

    if (c->nsvc == 0)
        return;
    si = rn((uint32_t)c->nsvc + 1);                     /* includes one out-of-range index */
    s = si < c->nsvc ? c->svc[si] : NULL;
    if (s != NULL && s->nmsgs > 0)
        m = &s->msgs[rn((uint32_t)s->nmsgs)];
    len = make_payload(m, req, sizeof req);
    cap = rn(chance(100) ? 4096 : 80);
    out = arena_place(&g_reply, NULL, cap);
    n = keel_contracts_build_stub_reply(c, si, arena_place(&g_payload, req, len), len, out, cap,
                                        chance(500) ? mid : NULL);
    if (n < -1 || (n > 0 && (size_t)n > cap))
        die("stub reply length out of range");
    if (n > 0 && s != NULL && m != NULL && !m->is_reply && m->reply >= 0 && len >= 2 &&
        (out[0] | (out[1] << 8)) != s->msgs[m->reply].type && m->type == (req[0] | (req[1] << 8)))
        die("stub reply does not start with the declared reply type");
}

static void run_contracts(const keel_contracts *c, size_t nobs)
{
    keel_checker *k;
    keel_checker_stats stt;
    obs_state st;
    size_t i;
    uint64_t first = chance(50) ? 1 + rnd() % 1000000000000ULL : 1;

    /* Reset only what the previous run used (the log is large). */
    if (g_log.next_seq > g_log.first_seq) {
        uint64_t used = g_log.next_seq - g_log.first_seq;
        memset(g_log.kind, 0, used < SEQ_LOG ? (size_t)used : SEQ_LOG);
    }
    g_log.n_msg = g_log.n_reply = g_log.n_pulse = g_log.n_err = g_log.n_warn = 0;
    g_log.overflowed = 0;
    memset(&st, 0, sizeof st);
    g_log.first_seq = g_log.next_seq = first;
    st.t = chance(900) ? 0 : rnd();
    k = keel_checker_new(c, first, on_event, NULL);
    if (k == NULL)
        die("keel_checker_new failed");
    for (i = 0; i < nobs; i++)
        one_observation(k, c, &st);
    if (chance(20)) {                                   /* overflow the pending table */
        keel_observation o;
        memset(&o, 0, sizeof o);
        o.kind = KEEL_OBS_SEND;
        if (c->nsvc > 0)
            keel_strlcpy(o.service, c->svc[0]->name, sizeof o.service);
        for (i = 0; i < 1500; i++) {
            unsigned char b[2] = { (unsigned char)rnd(), (unsigned char)rnd() };
            if (c->nsvc > 0 && c->svc[0]->nmsgs > 0)
                put_le(b, c->svc[0]->msgs[0].type, 2);
            o.t_ns = next_time(&st);
            o.corr = 0x100000000ULL + i;
            o.data = arena_place(&g_payload, b, 2);
            o.len = 2;
            keel_checker_observe(k, &o);
        }
        keel_checker_tick(k, UINT64_MAX);
        for (i = 0; i < 1500; i += 1 + rn(3)) {
            o.kind = KEEL_OBS_REPLY;
            o.corr = 0x100000000ULL + i;
            o.t_ns = next_time(&st);
            keel_checker_observe(k, &o);
        }
    }
    keel_checker_tick(k, st.t);
    keel_checker_get_stats(k, &stt);
    if (stt.msgs != g_log.n_msg || stt.replies != g_log.n_reply || stt.pulses != g_log.n_pulse ||
        stt.violations_error != g_log.n_err || stt.violations_warning != g_log.n_warn)
        die("statistics disagree with the events emitted");
    for (i = 0; i < c->nsvc; i++) {
        size_t m;
        for (m = 0; m < c->svc[i]->nmsgs; m++)
            (void)keel_checker_max_latency(k, c->svc[i]->name, c->svc[i]->msgs[m].id);
    }
    (void)keel_checker_max_latency(k, "nope", "nope");
    keel_checker_free(k);
}

static void fuzz_escape(void)
{
    char in[200], out[1400];
    size_t n = rn(sizeof in), i, m;
    for (i = 0; i < n; i++)
        in[i] = (char)(1 + rn(255));
    in[n] = '\0';
    out[0] = '"';
    m = keel_json_escape(in, out + 1, sizeof out - 3);
    if (m >= sizeof out - 3)
        die("keel_json_escape output too long");
    out[m + 1] = '"';
    out[m + 2] = '\0';
    if (!json_valid(out) || !utf8_ok((const unsigned char *)out, m + 2))
        die("keel_json_escape produced invalid JSON / UTF-8");
}

int main(int argc, char **argv)
{
    static char buf[TEXT_MAX];
    unsigned long iters = argc > 1 ? strtoul(argv[1], NULL, 0) : 200000ul;
    unsigned long parsed = 0, runs = 0;
    text t;
    char err[256];

    g_seed = argc > 2 ? strtoull(argv[2], NULL, 0) : 0x6b65656cULL;
    g_rng = g_seed ? g_seed : 1;
    arena_init(&g_text);
    arena_init(&g_payload);
    arena_init(&g_reply);
    t.b = buf;

    for (g_iter = 0; g_iter < iters; g_iter++) {
        keel_contracts *c = NULL;
        const char *seed = SEEDS[rn(NSEEDS)];
        int nmut = chance(150) ? 0 : 1 + (int)rn(4), i, rc;
        const char *p;

        t.n = strlen(seed);
        memcpy(t.b, seed, t.n);
        for (i = 0; i < nmut; i++)
            mutate(&t);
        g_cur_text = &t;

        /* The text is not NUL-terminated and ends at a guard page. */
        p = (const char *)arena_place(&g_text, t.b, t.n);
        rc = keel_contracts_parse(p, t.n, &c, chance(50) ? NULL : err, chance(50) ? 1 : sizeof err);
        if (rc == 0) {
            if (c == NULL)
                die("parse returned 0 without contracts");
            parsed++;
            if (nmut == 0 || chance(400)) {
                run_contracts(c, chance(5) ? 20000 : rn(200));
                runs++;
            }
            if (chance(200))
                check_stub(c);
            keel_contracts_free(c);
        } else {
            if (c != NULL)
                die("failed parse left *out set");
            if (strncmp(err, "line ", 5) != 0 && err[0] != '\0')
                ; /* err may be NULL / 1 byte in this iteration; checked below */
        }
        if (chance(50))
            fuzz_escape();
        if (rc != 0 && chance(100)) {               /* error text format */
            err[0] = '\0';
            p = (const char *)arena_place(&g_text, t.b, t.n);
            if (keel_contracts_parse(p, t.n, &c, err, sizeof err) == 0)
                die("parse is not deterministic");
            if (strncmp(err, "line ", 5) != 0)
                die("parse error does not start with 'line N: '");
        }
        g_cur_text = NULL;
    }
    printf("fuzz_engine: %lu iterations (seed 0x%" PRIx64 "), %lu bundles accepted, %lu checker "
           "runs, all invariants held\n", iters, g_seed, parsed, runs);
    return 0;
}
