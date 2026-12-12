/*
 * test_parse.c - KCT v1 parser: happy paths, limits and every error class.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <stdlib.h>
#include <string.h>

#include "test_util.h"

/* Growable string for generated inputs (limit tests). */
typedef struct { char *s; size_t n, cap; } sbuf;

static void sb_add(sbuf *b, const char *t)
{
    size_t k = strlen(t);
    if (b->n + k + 1 > b->cap) {
        b->cap = (b->n + k + 1) * 2;
        b->s = (char *)realloc(b->s, b->cap);
        if (b->s == NULL)
            exit(2);
    }
    memcpy(b->s + b->n, t, k + 1);
    b->n += k;
}

#define HDR "kct 1\nservice svc/a a\n"
#define ACK "rmsg ACK type 0x1081 size 8 8\n"

/* Assert that `text` fails with an error that starts with "line N:" and contains `frag`. */
static void expect_error(const char *text, int line, const char *frag)
{
    const char *err = parse_err(text);
    char prefix[32];
    snprintf(prefix, sizeof prefix, "line %d: ", line);
    t_checks++;
    if (strncmp(err, prefix, strlen(prefix)) != 0)
        t_fail(__FILE__, __LINE__, "error \"%s\" should start with \"%s\"", err, prefix);
    CHECK_CONTAINS(err, frag);
}

/* ---------------------------------------------------------------- happy paths */

static void parse_protocol_example(void)
{
    /* The exact example from PROTOCOL.md section 2. */
    static const char kct[] =
        "kct 1\n"
        "service trace_demo/brake_ctrl brake_ctrl\n"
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
        "end\n";
    trc_contracts *c = parse_ok(kct);
    if (c == NULL)
        return;
    CHECK_INT(trc_contracts_service_count(c), 1);
    CHECK_STR(trc_contracts_service_name(c, 0), "trace_demo/brake_ctrl");
    CHECK_STR(trc_contracts_contract_id(c, 0), "brake_ctrl");
    CHECK_INT(trc_contracts_find_service(c, "trace_demo/brake_ctrl"), 0);
    CHECK_INT(trc_contracts_find_service(c, "trace_demo/nope"), -1);
    CHECK(trc_contracts_service_name(c, 1) == NULL);
    CHECK(trc_contracts_contract_id(c, 7) == NULL);
    trc_contracts_free(c);
}

static void parse_demo_two_services(void)
{
    trc_contracts *c = parse_ok(DEMO_KCT);
    if (c == NULL)
        return;
    CHECK_INT(trc_contracts_service_count(c), 2);
    CHECK_INT(trc_contracts_find_service(c, "trace_demo/fusion"), 1);
    CHECK_STR(trc_contracts_contract_id(c, 1), "fusion");
    trc_contracts_free(c);
}

static void parse_lexical_variants(void)
{
    /* CRLF, tabs, comments (full-line and trailing), blank lines, forward reply
     * reference, option order, decimal type, negative/float/hex numbers, no trailing
     * newline. */
    static const char kct[] =
        "# leading comment\r\n"
        "\r\n"
        "  kct\t1   # header\r\n"
        "service\tsvc/x\tx_1\r\n"
        "msg REQ type 4097 size 4 64 min_prio 10 within_us 100 reply ACK\r\n"
        "field REQ temp i16 2 range -40 125.5\r\n"
        "field REQ big u64 8 eq 0xFFFFFFFFFFFFFFFF\r\n"
        "field REQ ratio f64 16 range -1e3 2.5E+2 monotonic\r\n"
        "field REQ mode i8 24 oneof -1,0,0x7f\r\n"
        "rmsg ACK type 0x1081 size 2 2\r\n"
        "pulse P code -3\r\n"
        "pulse Q code 127 period_us 500\r\n"
        "end";
    trc_contracts *c = parse_ok(kct);
    if (c == NULL)
        return;
    CHECK_INT(trc_contracts_service_count(c), 1);
    CHECK_STR(trc_contracts_service_name(c, 0), "svc/x");
    trc_contracts_free(c);
}

static void parse_empty_contract_set(void)
{
    trc_contracts *c = parse_ok("kct 1\n# no services yet\n");
    if (c == NULL)
        return;
    CHECK_INT(trc_contracts_service_count(c), 0);
    trc_contracts_free(c);
    CHECK_INT(trc_contracts_service_count(NULL), 0);
    trc_contracts_free(NULL);
}

static void parse_at_limits(void)
{
    sbuf b = { NULL, 0, 0 };
    char line[256];
    int i;
    trc_contracts *c;

    /* 32 services, the first with 64 messages, 32 fields, 16 pulses, 32 states and
     * 128 transitions; 63-character ids and a 127-character service name. */
    char id63[64];

    memset(id63, 'M', 63);
    id63[63] = '\0';
    sb_add(&b, "kct 1\nservice ");
    for (i = 0; i < 127; i++)
        sb_add(&b, "s");
    sb_add(&b, " big\n");
    snprintf(line, sizeof line, "msg %s type 0x1000 size 2 512\n", id63);
    sb_add(&b, line);
    for (i = 0; i < 32; i++) {
        snprintf(line, sizeof line, "field %s f%d u32 %d\n", id63, i, 4 + 4 * i);
        sb_add(&b, line);
    }
    for (i = 1; i < 64; i++) {
        snprintf(line, sizeof line, "msg MSG%d type %d size 2 2\n", i, 0x1000 + i);
        sb_add(&b, line);
    }
    for (i = 0; i < 16; i++) {
        snprintf(line, sizeof line, "pulse P%d code %d\n", i, i);
        sb_add(&b, line);
    }
    sb_add(&b, "state initial S0\n");
    for (i = 0; i < 128; i++) {
        snprintf(line, sizeof line, "trans S%d MSG%d S%d\n", i % 32, 1 + i / 32, (i + 1) % 32);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    for (i = 1; i < 32; i++) {
        snprintf(line, sizeof line, "service svc/%d c%d\nend\n", i, i);
        sb_add(&b, line);
    }
    c = parse_ok(b.s);
    if (c != NULL) {
        CHECK_INT(trc_contracts_service_count(c), 32);
        trc_contracts_free(c);
    }
    free(b.s);
}

/* ---------------------------------------------------------------- lexical / structure errors */

static void err_structure(void)
{
    expect_error("", 1, "empty input; expected 'kct 1' header");
    expect_error("# only a comment\n\n", 2, "expected 'kct 1' header");
    expect_error("service a/b c\nend\n", 1, "expected 'kct 1' header before 'service'");
    expect_error("kct 2\n", 1, "unsupported KCT version 2");
    expect_error("kct\n", 1, "expected 'kct 1'");
    expect_error("kct one\n", 1, "'one' is not a number");
    expect_error("kct 1\nkct 1\n", 2, "duplicate 'kct' header");
    expect_error("kct 1\nfrobnicate 3\n", 2, "unknown directive 'frobnicate'");
    expect_error("kct 1\nmsg A type 1 size 2 2\n", 2, "'msg' outside of a service block");
    expect_error("kct 1\nend\n", 2, "'end' outside of a service block");
    expect_error(HDR "service svc/b b\n", 3, "service 'svc/a' (opened on line 2) is still open");
    expect_error(HDR "msg A type 0x1000 size 2 2\n", 3, "service 'svc/a' (opened on line 2) is missing 'end'");
    expect_error(HDR "end now\n", 3, "unexpected 'now' after 'end'");
    expect_error("kct 1\nservice svc/a a\nend\nservice svc/a b\nend\n", 4,
                 "duplicate service 'svc/a' (already declared on line 2)");
    expect_error("kct 1\nservice svc/a\n", 2, "expected 'service <service-name> <contract-id> [type_at <offset>]'");
    expect_error("kct 1\nservice svc/a a type_at\n", 2, "expected 'service");
    expect_error("kct 1\nservice svc/a a type_at 63\n", 2, "type_at 63 is too large; the limit is 62");
    expect_error("kct 1\nservice svc/a a type_at 6\nmsg A type 1 size 7 7\nend\n", 3,
                 "every message has its 2-byte type at offset 6");
    expect_error("kct 1\nservice svc/a bad-id\nend\n", 2, "contract id 'bad-id' may only contain");
}

static void err_lexical(void)
{
    static const char with_nul[] = "kct 1\nservice a\0b c\nend\n";
    trc_contracts *c = (trc_contracts *)1;
    char err[128];
    sbuf b = { NULL, 0, 0 };
    int i;

    CHECK_INT(trc_contracts_parse(with_nul, sizeof with_nul - 1, &c, err, sizeof err), -1);
    CHECK(c == NULL);
    CHECK_STR(err, "line 2: NUL byte in input");

    expect_error("kct 1\nservice svc/a a\vb\nend\n", 2, "unexpected control character 0x0b");

    sb_add(&b, "kct 1\n#");
    for (i = 0; i < 5000; i++)
        sb_add(&b, "x");
    sb_add(&b, "\n");
    expect_error(b.s, 2, "line is longer than 4095 characters");
    free(b.s);

    expect_error("kct 1\nservice svc/a a\nmsg A type 1 size 2 2 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 "
                 "16 17 18 19 20 21 22 23 24 25 26\nend\n", 3, "too many tokens on one line (limit 32)");
}

static void err_names_and_limits_of_names(void)
{
    sbuf b = { NULL, 0, 0 };
    int i;

    trc_contracts *c;

    /* Message ids follow the YAML rule [A-Z0-9_]+, so a leading digit is fine there... */
    c = parse_ok(HDR "msg 9LIVES type 0x1000 size 2 2\npulse 2HZ code 3\nend\n");
    trc_contracts_free(c);
    /* ...but field and state names are C-like identifiers. */
    expect_error(HDR "msg A type 0x1000 size 4 4\nfield A 2nd u16 2\nend\n", 4,
                 "field name '2nd' is not a valid name (use letters, digits and '_', not starting with a digit)");
    expect_error(HDR "msg A type 0x1000 size 2 2\nstate initial 0idle\nend\n", 4,
                 "state '0idle' is not a valid name");
    expect_error(HDR "msg BR-AKE type 0x1000 size 2 2\nend\n", 3,
                 "message id 'BR-AKE' is not a valid name (use letters, digits and '_')");
    sb_add(&b, HDR "msg ");
    for (i = 0; i < 64; i++)
        sb_add(&b, "M");
    sb_add(&b, " type 1 size 2 2\nend\n");
    expect_error(b.s, 3, "is 64 characters long; the limit is 63");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, "kct 1\nservice ");
    for (i = 0; i < 128; i++)
        sb_add(&b, "s");
    sb_add(&b, " big\nend\n");
    expect_error(b.s, 2, "is 128 characters long; the limit is 127");
    free(b.s);
}

/* ---------------------------------------------------------------- msg / rmsg errors */

static void err_messages(void)
{
    expect_error(HDR "msg A type 0x1000\nend\n", 3, "expected 'msg <ID> type <u16> size <min> <max>");
    expect_error(HDR "msg A kind 0x1000 size 2 2\nend\n", 3, "expected 'msg <ID>");
    expect_error(HDR "msg A type 0x10000 size 2 2\nend\n", 3, "type 0x10000 does not fit in 16 bits");
    expect_error(HDR "msg A type zz size 2 2\nend\n", 3, "type: 'zz' is not a number");
    expect_error(HDR "msg A type 1.5 size 2 2\nend\n", 3, "type must be an integer, got '1.5'");
    expect_error(HDR "msg A type 0x1FFFFFFFFFFFFFFFF size 2 2\nend\n", 3, "out of range");
    expect_error(HDR "msg A type -1 size 2 2\nend\n", 3, "type -1 is out of range");
    expect_error(HDR "msg A type 0x1000 size 2 2\nmsg B type 4096 size 2 2\nend\n", 4,
                 "msg B: type 0x1000 is already used by A (line 3)");
    expect_error(HDR "msg A type 0x1000 size 2 2\nrmsg A type 0x1001 size 2 2\nend\n", 4,
                 "duplicate id 'A' (already declared on line 3)");
    expect_error(HDR "pulse A code 1\nmsg A type 0x1000 size 2 2\nend\n", 4,
                 "duplicate id 'A' (already declared as a pulse)");
    expect_error(HDR "msg A type 0x1000 size 1 4\nend\n", 3, "minimum size 1 is too small");
    expect_error(HDR "msg A type 0x1000 size 8 4\nend\n", 3, "minimum size 8 is greater than maximum size 4");
    expect_error(HDR "msg A type 0x1000 size 2 2 colour red\nend\n", 3, "msg A: unknown option 'colour'");
    expect_error(HDR "msg A type 0x1000 size 2 2 reply\nend\n", 3, "msg A: 'reply' needs a value");
    expect_error(HDR ACK "msg A type 0x1000 size 2 2 reply ACK reply ACK\nend\n", 4, "msg A: duplicate 'reply'");
    expect_error(HDR "msg A type 0x1000 size 2 2 within_us 50\nend\n", 3, "within_us needs a 'reply'");
    expect_error(HDR ACK "msg A type 0x1000 size 2 2 reply ACK within_us 0\nend\n", 4, "within_us must be at least 1");
    expect_error(HDR ACK "msg A type 0x1000 size 2 2 reply ACK within_us 1 within_us 2\nend\n", 4,
                 "duplicate 'within_us'");
    expect_error(HDR "msg A type 0x1000 size 2 2 min_prio 256\nend\n", 3, "min_prio 256 is out of range (0..255)");
    expect_error(HDR "msg A type 0x1000 size 2 2 min_prio 1 min_prio 2\nend\n", 3, "duplicate 'min_prio'");
    expect_error(HDR "rmsg R type 0x1000 size 2 2 reply X\nend\n", 3, "rmsg R: unexpected 'reply' (rmsg takes no options)");

    /* Reply references are resolved at `end` but reported on the msg line. */
    expect_error(HDR "msg A type 0x1000 size 2 2 reply ACKK\n" ACK "end\n", 3,
                 "msg A: reply 'ACKK' is not declared in service svc/a");
    expect_error(HDR "msg A type 0x1000 size 2 2 reply B\nmsg B type 0x1001 size 2 2\nend\n", 3,
                 "msg A: reply 'B' is a request message, not an rmsg");
}

/* ---------------------------------------------------------------- field errors */

static void err_fields(void)
{
    expect_error(HDR "field A x u8 2\nend\n", 3, "field for unknown message 'A'");
    expect_error(HDR "pulse P code 1\nfield P x u8 2\nend\n", 4, "'P' is a pulse; pulses have no fields");
    expect_error(HDR "msg A type 0x1000 size 4 4\nfield A x u24 2\nend\n", 4, "unknown field type 'u24'");
    expect_error(HDR "msg A type 0x1000 size 4 4\nfield A x u8\nend\n", 4, "expected 'field <MSG_OR_REPLY_ID>");
    expect_error(HDR "msg A type 0x1000 size 4 4\nfield A 1x u8 2\nend\n", 4, "field name '1x' is not a valid name");
    expect_error(HDR "msg A type 0x1000 size 4 8\nfield A x u32 6\nend\n", 4,
                 "field A.x (u32 at offset 6) extends past the maximum size of A (8 bytes)");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4\nfield A y u16 6\nend\n", 5,
                 "field A.y (bytes 6..7) overlaps A.x (bytes 4..7)");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4\nfield A x u32 8\nend\n", 5,
                 "duplicate field 'x' in A");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 range 10 5\nend\n", 4,
                 "range lower bound 10 is greater than upper bound 5");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 range 10\nend\n", 4,
                 "'range' needs two values <lo> <hi>");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 eq\nend\n", 4, "field x: 'eq' needs a value");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 eq one\nend\n", 4, "eq value 'one' is not a number");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 eq 1 eq 2\nend\n", 4, "field x: duplicate 'eq'");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 monotonic monotonic\nend\n", 4,
                 "duplicate 'monotonic'");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 oneof 0,,1\nend\n", 4, "empty value in oneof list");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 oneof 0,1,\nend\n", 4, "empty value in oneof list");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 oneof 0,b\nend\n", 4, "oneof value 'b' is not a number");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 oneof "
                 "0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32\nend\n",
                 4, "oneof list has more than 32 values");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x u32 4 between 1 2\nend\n", 4,
                 "unknown constraint 'between'");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x f64 4 eq 1e999\nend\n", 4, "eq value '1e999' is out of range");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x f64 4 eq nan\nend\n", 4, "eq value 'nan' is not a number");
    expect_error(HDR "msg A type 0x1000 size 16 16\nfield A x f64 4 eq inf\nend\n", 4, "eq value 'inf' is not a number");
}

/* ---------------------------------------------------------------- stub errors */

static void err_stubs(void)
{
    const char *base = HDR "msg REQ type 0x1000 size 8 8 reply ACK\nfield REQ seq u32 4\n"
                       ACK "field ACK status u16 2\nfield ACK seq u32 4\n";
    char buf[1024];

#define WITH(tail) (snprintf(buf, sizeof buf, "%s%s", base, tail), buf)
    expect_error(WITH("stub NOPE status 0\nend\n"), 8, "stub for unknown reply 'NOPE'");
    expect_error(WITH("stub REQ seq 0\nend\n"), 8, "stub target 'REQ' is a request message");
    expect_error(WITH("stub ACK colour 0\nend\n"), 8, "stub refers to unknown field 'colour' of ACK");
    expect_error(WITH("stub ACK status 0\nstub ACK status 1\nend\n"), 9,
                 "duplicate stub for ACK.status (first on line 8)");
    expect_error(WITH("stub ACK status 70000\nend\n"), 8, "stub value 70000 does not fit ACK.status (u16)");
    expect_error(WITH("stub ACK status -1\nend\n"), 8, "stub value -1 does not fit ACK.status (u16)");
    expect_error(WITH("stub ACK status 1.5\nend\n"), 8, "stub value 1.5 does not fit ACK.status (u16)");
    expect_error(WITH("stub ACK status $request.seq\nend\n"), 8, "must be a number or $req.<request-field>");
    expect_error(WITH("stub ACK status\nend\n"), 8, "expected 'stub <REPLY_ID> <field-name>");
    expect_error(WITH("stub ACK seq $req.sequence\nend\n"), 8,
                 "stub ACK.seq refers to unknown request field 'sequence'");
#undef WITH
    expect_error(HDR ACK "field ACK seq u32 4\nstub ACK seq $req.seq\nend\n", 5,
                 "stub ACK.seq copies $req.seq, but no message declares ACK as its reply");
}

/* ---------------------------------------------------------------- pulse errors */

static void err_pulses(void)
{
    expect_error(HDR "pulse P\nend\n", 3, "expected 'pulse <ID> code <n>");
    expect_error(HDR "pulse P code 128\nend\n", 3, "pulse code 128 is out of range (-128..127)");
    expect_error(HDR "pulse P code -129\nend\n", 3, "pulse code -129 is out of range");
    expect_error(HDR "pulse P code 1\npulse Q code 1\nend\n", 4, "pulse Q: code 1 is already used by pulse P");
    expect_error(HDR "pulse P code 1\npulse P code 2\nend\n", 4, "duplicate id 'P'");
    expect_error(HDR "pulse P code 1 jitter_us 5\nend\n", 3, "pulse P: jitter_us needs period_us");
    expect_error(HDR "pulse P code 1 period_us 0\nend\n", 3, "pulse P: period_us must be at least 1");
    expect_error(HDR "pulse P code 1 period_us 10 rate 5\nend\n", 3, "pulse P: unknown option 'rate'");
    expect_error(HDR "pulse P code 1 period_us\nend\n", 3, "pulse P: 'period_us' needs a value");
}

/* ---------------------------------------------------------------- protocol errors */

static void err_protocol(void)
{
    const char *base = HDR "msg A type 0x1000 size 2 2\n" ACK;
    char buf[512];

#define WITH(tail) (snprintf(buf, sizeof buf, "%s%s", base, tail), buf)
    expect_error(WITH("state idle\nend\n"), 5, "expected 'state initial <STATE>'");
    expect_error(WITH("state initial a\nstate initial b\nend\n"), 6, "duplicate 'state initial' (already 'a')");
    expect_error(WITH("state initial 1st\nend\n"), 5, "state '1st' is not a valid name");
    expect_error(WITH("state initial s\ntrans s B s\nend\n"), 6, "transition on unknown message 'B'");
    expect_error(WITH("state initial s\ntrans s ACK s\nend\n"), 6, "transition on reply 'ACK'");
    expect_error(WITH("state initial s\ntrans s A t\ntrans s A u\nend\n"), 7,
                 "duplicate transition from 's' on A (first on line 6)");
    expect_error(WITH("trans s A t\nend\n"), 6, "service svc/a has transitions but no 'state initial <STATE>'");
    expect_error(WITH("trans s A\nend\n"), 5, "expected 'trans <FROM> <MSG_ID> <TO>'");
#undef WITH
}

/* ---------------------------------------------------------------- count limits */

static void err_count_limits(void)
{
    sbuf b = { NULL, 0, 0 };
    char line[160];
    int i;

    sb_add(&b, "kct 1\n");
    for (i = 0; i < 33; i++) {
        snprintf(line, sizeof line, "service s/%d c%d\nend\n", i, i);
        sb_add(&b, line);
    }
    expect_error(b.s, 66, "too many services (limit 32)");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, HDR);
    for (i = 0; i < 65; i++) {
        snprintf(line, sizeof line, "msg M%d type %d size 2 2\n", i, 0x1000 + i);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    expect_error(b.s, 67, "too many messages and replies in service svc/a (limit 64)");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, HDR "msg M type 0x1000 size 2 200\n");
    for (i = 0; i < 33; i++) {
        snprintf(line, sizeof line, "field M f%d u8 %d\n", i, 2 + i);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    expect_error(b.s, 36, "too many fields in M (limit 32)");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, HDR);
    for (i = 0; i < 17; i++) {
        snprintf(line, sizeof line, "pulse P%d code %d\n", i, i);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    expect_error(b.s, 19, "too many pulses in service svc/a (limit 16)");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, HDR "msg M type 0x1000 size 2 2\nstate initial S0\n");
    for (i = 0; i < 32; i++) {
        snprintf(line, sizeof line, "trans S%d M S%d\n", i, i + 1);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    expect_error(b.s, 36, "too many protocol states in service svc/a (limit 32)");
    free(b.s);

    memset(&b, 0, sizeof b);
    sb_add(&b, HDR);
    for (i = 0; i < 5; i++) {
        snprintf(line, sizeof line, "msg M%d type %d size 2 2\n", i, 0x1000 + i);
        sb_add(&b, line);
    }
    sb_add(&b, "state initial S0\n");
    for (i = 0; i < 129; i++) {
        snprintf(line, sizeof line, "trans S%d M%d S%d\n", i % 32, i / 32, (i + 1) % 32);
        sb_add(&b, line);
    }
    sb_add(&b, "end\n");
    expect_error(b.s, 8 + 128 + 1, "too many transitions in service svc/a (limit 128)");
    free(b.s);
}

static void err_buffer_handling(void)
{
    trc_contracts *c = (trc_contracts *)1;
    char tiny[12];
    /* Truncated error buffer stays NUL-terminated; NULL error buffer is accepted. */
    CHECK_INT(trc_contracts_parse("kct 7\n", 6, &c, tiny, sizeof tiny), -1);
    CHECK(c == NULL);
    CHECK_INT((long long)strlen(tiny), (long long)sizeof tiny - 1);
    CHECK_CONTAINS(tiny, "line 1: ");
    c = (trc_contracts *)1;
    CHECK_INT(trc_contracts_parse("kct 7\n", 6, &c, NULL, 0), -1);
    CHECK(c == NULL);
    CHECK_INT(trc_contracts_parse("kct 1\n", 6, NULL, NULL, 0), -1);
    /* Length is honoured: text after len is ignored. */
    c = NULL;
    CHECK_INT(trc_contracts_parse("kct 1\ngarbage", 6, &c, tiny, sizeof tiny), 0);
    trc_contracts_free(c);
}

/* A UTF-8 byte order mark (Windows editors, PowerShell's UTF-8 encoding) is skipped; one that
 * is not at the very start is an ordinary byte and still an error. */
static void parse_bom(void)
{
    trc_contracts *c = parse_ok("\xEF\xBB\xBFkct 1\r\nservice svc/b b\r\nmsg M type 0x200 size 2 2\r\nend\r\n");
    if (c != NULL) {
        CHECK_INT(trc_contracts_service_count(c), 1);
        trc_contracts_free(c);
    }
    CHECK_CONTAINS(parse_err("\xEF\xBB\xBF"), "line 1: empty input");
    CHECK_CONTAINS(parse_err("kct 1\n\xEF\xBB\xBFservice a b\nend\n"), "line 2: unknown directive");
}

void suite_parse(void)
{
    RUN(parse_protocol_example);
    RUN(parse_demo_two_services);
    RUN(parse_lexical_variants);
    RUN(parse_bom);
    RUN(parse_empty_contract_set);
    RUN(parse_at_limits);
    RUN(err_structure);
    RUN(err_lexical);
    RUN(err_names_and_limits_of_names);
    RUN(err_messages);
    RUN(err_fields);
    RUN(err_stubs);
    RUN(err_pulses);
    RUN(err_protocol);
    RUN(err_count_limits);
    RUN(err_buffer_handling);
}
