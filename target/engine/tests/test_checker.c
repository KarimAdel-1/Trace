/*
 * test_checker.c - every violation rule (positive and negative), tick-based timing,
 * pending-table capacity, seq handling and statistics.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "test_util.h"

#define BRAKE  "keel_demo/brake_ctrl"
#define FUSION "keel_demo/fusion"

static keel_contracts *C;
static keel_checker *K;
static capture CAP;

static int setup(void)
{
    C = parse_ok(DEMO_KCT);
    cap_init(&CAP);
    K = keel_checker_new(C, 1, cap_emit, &CAP);
    CHECK(K != NULL);
    return C != NULL && K != NULL;
}

static void teardown(void)
{
    CHECK_INT(CAP.json_bad, 0);
    CHECK_INT(CAP.seq_bad, 0);
    if (t_failures > 0)
        cap_dump(&CAP);
    keel_checker_free(K);
    keel_contracts_free(C);
    cap_free(&CAP);
    K = NULL;
    C = NULL;
}

/* ---------------------------------------------------------------- observation helpers */

static void observe(keel_obs_kind kind, const char *svc, uint64_t corr, uint64_t t,
                    const void *data, size_t len, int32_t prio, int32_t status)
{
    keel_observation o = obs_make(kind, svc, corr, t, data, len);
    o.src.prio = prio;
    o.status = status;
    keel_checker_observe(K, &o);
}

static uint64_t last_seq(void) { return CAP.n ? CAP.ev[CAP.n - 1].seq : 0; }

static uint64_t send_init(uint64_t corr, uint64_t t, uint16_t version)
{
    unsigned char b[4];
    put_u16(b, 0x2000);
    put_u16(b + 2, version);
    observe(KEEL_OBS_SEND, BRAKE, corr, t, b, sizeof b, 20, 0);
    return cap_last_kind(&CAP, KEEL_EV_MSG)->seq;
}

static uint64_t send_req_len(uint64_t corr, uint64_t t, uint32_t seq, float decel, int32_t prio,
                             size_t len)
{
    unsigned char b[16];
    memset(b, 0, sizeof b);
    put_u16(b, 0x2001);
    put_u32(b + 4, seq);
    put_f32(b + 8, decel);
    put_u32(b + 12, 5000);
    observe(KEEL_OBS_SEND, BRAKE, corr, t, b, len, prio, 0);
    return cap_last_kind(&CAP, KEEL_EV_MSG)->seq;
}

static uint64_t send_req(uint64_t corr, uint64_t t, uint32_t seq, float decel, int32_t prio)
{
    return send_req_len(corr, t, seq, decel, prio, 16);
}

static uint64_t reply_raw(uint64_t corr, uint64_t t, uint16_t type, uint16_t status, uint32_t seq,
                          size_t len)
{
    unsigned char b[8];
    put_u16(b, type);
    put_u16(b + 2, status);
    put_u32(b + 4, seq);
    observe(KEEL_OBS_REPLY, BRAKE, corr, t, b, len, 20, (int32_t)len);
    return cap_last_kind(&CAP, KEEL_EV_REPLY)->seq;
}

static uint64_t reply_ack(uint64_t corr, uint64_t t, uint16_t status, uint32_t seq)
{
    return reply_raw(corr, t, 0x2081, status, seq, 8);
}

/* Put brake_ctrl into state 'armed' with a clean INIT/ACK exchange. */
static void arm(void)
{
    send_init(1, 0, 1);
    reply_ack(1, US(500), 0, 0);
}

static const keel_decoded_field *decoded(const keel_event *e, const char *name)
{
    size_t i;
    for (i = 0; i < e->decoded_count; i++)
        if (strcmp(e->decoded[i].name, name) == 0)
            return &e->decoded[i];
    return NULL;
}

/* ---------------------------------------------------------------- tests */

static void chk_happy_path(void)
{
    const keel_event *e;
    const keel_decoded_field *d;
    keel_checker_stats st;

    if (!setup()) return;
    send_init(1, 0, 1);
    reply_ack(1, US(800), 0, 0);
    send_req(2, MS(10), 1, 3.5f, 20);
    reply_ack(2, MS(10) + US(1200), 1, 1);
    keel_checker_tick(K, MS(20));

    CHECK_INT(CAP.n, 4);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);

    e = &CAP.ev[0];
    CHECK_INT(e->kind, KEEL_EV_MSG);
    CHECK_INT(e->seq, 1);
    CHECK_STR(e->msg_id, "BRAKE_INIT");
    CHECK_STR(e->service, BRAKE);
    CHECK_INT(e->type, 0x2000);
    CHECK_INT(e->size, 4);
    CHECK_INT(e->corr, 1);
    CHECK_INT(e->payload_len, 4);
    CHECK_INT(e->latency_ns, -1);
    d = decoded(e, "version");
    CHECK(d != NULL && !d->is_float && d->i == 1);

    e = &CAP.ev[1];
    CHECK_INT(e->kind, KEEL_EV_REPLY);
    CHECK_STR(e->msg_id, "BRAKE_ACK");
    CHECK_INT(e->latency_ns, 800000);
    CHECK_STR(e->src.comp, "brake_ctrl");      /* reply travels server -> client */
    CHECK_STR(e->dst.comp, "fusion");
    CHECK_INT(e->status, 8);

    e = &CAP.ev[2];
    d = decoded(e, "decel_mps2");
    CHECK(d != NULL && d->is_float && d->f == 3.5);
    d = decoded(e, "seq");
    CHECK(d != NULL && d->i == 1);
    CHECK_INT(e->decoded_count, 3);

    keel_checker_get_stats(K, &st);
    CHECK_INT(st.msgs, 2);
    CHECK_INT(st.replies, 2);
    CHECK_INT(st.pulses, 0);
    CHECK_INT(st.violations_error, 0);
    CHECK_INT(st.violations_warning, 0);
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "BRAKE_REQ"), 1200000);
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "BRAKE_INIT"), 800000);
    CHECK_INT(keel_checker_max_latency(K, FUSION, "RADAR_FRAME"), -1);
    CHECK_INT(keel_checker_max_latency(K, "nope", "BRAKE_REQ"), -1);
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "NOPE"), -1);
    teardown();
}

static void chk_size(void)
{
    const keel_event *v;
    unsigned char log[70];
    uint64_t m;

    if (!setup()) return;
    arm();
    m = send_req_len(2, MS(1), 1, 1.0f, 20, 12);
    v = cap_find_rule(&CAP, "size");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "BRAKE_REQ is 12 bytes; contract requires exactly 16 bytes");
        CHECK_STR(v->expected, "16 bytes");
        CHECK_STR(v->observed, "12 bytes");
        CHECK_STR(v->msg_id, "BRAKE_REQ");
        CHECK_INT(v->evidence_count, 1);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->severity, KEEL_SEV_ERROR);
    }

    /* Variable-size message: within bounds is fine, above max is not. */
    cap_reset(&CAP);
    memset(log, 0, sizeof log);
    put_u16(log, 0x1010);
    observe(KEEL_OBS_SEND, FUSION, 50, MS(2), log, 10, 20, 0);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    observe(KEEL_OBS_SEND, FUSION, 51, MS(3), log, 70, 20, 0);
    v = cap_find_rule(&CAP, "size");
    CHECK(v != NULL);
    if (v)
        CHECK_STR(v->message, "FUSION_LOG is 70 bytes; contract requires between 4 and 64 bytes");

    /* Too short to carry a type at all: there is no message to hold to a size. */
    cap_reset(&CAP);
    observe(KEEL_OBS_SEND, BRAKE, 52, MS(4), log, 1, 20, 0);
    v = cap_find_rule(&CAP, "unknown_type");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->msg_id, "?");
        CHECK_STR(v->observed, "1-byte message");
        CHECK_STR(v->message, "1-byte message sent to keel_demo/brake_ctrl is too short to carry its 16-bit type");
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);
    teardown();
}

static void chk_unknown_type(void)
{
    const keel_event *v;
    unsigned char b[8];

    if (!setup()) return;
    memset(b, 0, sizeof b);
    put_u16(b, 0x3000);
    observe(KEEL_OBS_SEND, BRAKE, 1, 0, b, sizeof b, 20, 0);
    CHECK_STR(CAP.ev[0].msg_id, "?");
    v = cap_find_rule(&CAP, "unknown_type");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "Message type 0x3000 sent to keel_demo/brake_ctrl is not declared in contract brake_ctrl");
        CHECK_STR(v->observed, "0x3000");
        CHECK_INT(v->evidence[0], CAP.ev[0].seq);
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);   /* no size/protocol noise for unknown types */

    cap_reset(&CAP);
    put_u16(b, 0x2081);
    observe(KEEL_OBS_SEND, BRAKE, 2, 1, b, sizeof b, 20, 0);
    v = cap_find_rule(&CAP, "unknown_type");
    CHECK(v != NULL);
    if (v)
        CHECK_STR(v->message, "Type 0x2081 sent to keel_demo/brake_ctrl is the reply BRAKE_ACK, not a request");
    teardown();
}

static void chk_field_eq(void)
{
    const keel_event *v;
    if (!setup()) return;
    send_init(1, 0, 1);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    reply_ack(1, US(100), 0, 0);
    send_init(2, MS(1), 2);
    /* second INIT in 'armed' is also a protocol violation; check the field rule */
    v = cap_find_rule(&CAP, "field.eq");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->field, "version");
        CHECK_STR(v->message, "BRAKE_INIT.version is 2; contract requires 1");
        CHECK_STR(v->expected, "== 1");
        CHECK_STR(v->observed, "2");
    }
    CHECK_INT(cap_count_rule(&CAP, "field.eq"), 1);
    teardown();
}

static void chk_field_range(void)
{
    const keel_event *v;
    if (!setup()) return;
    arm();
    send_req(2, MS(1), 1, 12.4f, 20);
    v = cap_find_rule(&CAP, "field.range");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->field, "decel_mps2");
        CHECK_STR(v->message, "BRAKE_REQ.decel_mps2 is 12.4, outside the allowed range [0, 9.81]");
        CHECK_STR(v->expected, "[0, 9.81]");
        CHECK_STR(v->observed, "12.4");
    }

    cap_reset(&CAP);
    send_req(3, MS(2), 2, 9.81f, 20);   /* f32 bound comparison: exactly the limit passes */
    send_req(4, MS(3), 3, 0.0f, 20);
    send_req(5, MS(4), 4, 9.8f, 20);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);

    send_req(6, MS(5), 5, -0.5f, 20);
    CHECK_INT(cap_count_rule(&CAP, "field.range"), 1);
    send_req(7, MS(6), 6, 9.811f, 20);
    CHECK_INT(cap_count_rule(&CAP, "field.range"), 2);

    cap_reset(&CAP);
    send_req(8, MS(7), 7, (float)NAN, 20);
    v = cap_find_rule(&CAP, "field.range");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->observed, "NaN");
        CHECK_STR(v->message, "BRAKE_REQ.decel_mps2 is NaN; contract requires a value in [0, 9.81]");
    }
    teardown();
}

static void chk_field_oneof(void)
{
    const keel_event *v;
    unsigned char log[8];
    if (!setup()) return;

    send_init(1, 0, 1);
    reply_ack(1, US(100), 7, 0);
    v = cap_find_rule(&CAP, "reply.field");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->field, "status");
        CHECK_STR(v->message, "BRAKE_ACK.status is 7; contract allows only {0, 1}");
        CHECK_STR(v->expected, "one of {0, 1}");
        CHECK_STR(v->msg_id, "BRAKE_ACK");
        CHECK_INT(v->evidence_count, 2);           /* the request, then the reply */
        CHECK_INT(v->evidence[0], CAP.ev[0].seq);
        CHECK_INT(v->evidence[1], CAP.ev[1].seq);
    }

    cap_reset(&CAP);
    send_req(2, MS(1), 1, 1.0f, 20);
    reply_ack(2, MS(2), 1, 1);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);

    memset(log, 0, sizeof log);
    put_u16(log, 0x1010);
    log[2] = 9;
    observe(KEEL_OBS_SEND, FUSION, 3, MS(3), log, sizeof log, 20, 0);
    v = cap_find_rule(&CAP, "field.oneof");
    CHECK(v != NULL);
    if (v)
        CHECK_STR(v->message, "FUSION_LOG.level is 9; contract allows only {0, 1, 2, 3}");
    log[2] = 3;
    observe(KEEL_OBS_SEND, FUSION, 4, MS(4), log, sizeof log, 20, 0);
    CHECK_INT(cap_count_rule(&CAP, "field.oneof"), 1);
    teardown();
}

static void chk_field_monotonic(void)
{
    const keel_event *v;
    uint64_t m2, m3;
    if (!setup()) return;
    arm();
    send_req(2, MS(1), 5, 1.0f, 20);
    m2 = send_req(3, MS(2), 6, 1.0f, 20);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    m3 = send_req(4, MS(3), 6, 1.0f, 20);
    v = cap_find_rule(&CAP, "field.monotonic");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->field, "seq");
        CHECK_STR(v->message, "BRAKE_REQ.seq is 6, not greater than 6 in the previous BRAKE_REQ");
        CHECK_STR(v->expected, "> 6");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], m2);
        CHECK_INT(v->evidence[1], m3);
    }
    send_req(5, MS(4), 4, 1.0f, 20);
    CHECK_INT(cap_count_rule(&CAP, "field.monotonic"), 2);
    send_req(6, MS(5), 5, 1.0f, 20);      /* increases from the last observed value (4) */
    CHECK_INT(cap_count_rule(&CAP, "field.monotonic"), 2);
    teardown();
}

static void chk_reply_type(void)
{
    const keel_event *v;
    uint64_t m, r;
    if (!setup()) return;
    m = send_init(1, 0, 1);
    r = reply_raw(1, US(300), 0x2099, 0, 0, 8);
    CHECK_STR(CAP.ev[1].msg_id, "?");
    v = cap_find_rule(&CAP, "reply.type");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "Reply to BRAKE_INIT has type 0x2099; contract expects BRAKE_ACK (0x2081)");
        CHECK_STR(v->expected, "BRAKE_ACK (0x2081)");
        CHECK_STR(v->observed, "0x2099");
        CHECK_STR(v->msg_id, "BRAKE_INIT");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->evidence[1], r);
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);

    /* Status-only MsgReply (no data) where the contract expects a reply message. */
    cap_reset(&CAP);
    send_req(2, MS(1), 1, 1.0f, 20);
    reply_raw(2, MS(2), 0, 0, 0, 0);
    v = cap_find_rule(&CAP, "reply.type");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "Reply to BRAKE_REQ is 0 bytes; contract expects BRAKE_ACK");
        CHECK_STR(v->observed, "0-byte reply");
        CHECK_STR(v->msg_id, "BRAKE_REQ");
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);
    teardown();
}

static void chk_reply_size(void)
{
    const keel_event *v;
    if (!setup()) return;
    send_init(1, 0, 1);
    reply_raw(1, US(300), 0x2081, 0, 0, 6);
    v = cap_find_rule(&CAP, "reply.size");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "BRAKE_ACK (reply to BRAKE_INIT) is 6 bytes; contract requires exactly 8 bytes");
        CHECK_STR(v->msg_id, "BRAKE_ACK");
        CHECK_STR(v->expected, "8 bytes");
        CHECK_STR(v->observed, "6 bytes");
        CHECK_INT(v->evidence_count, 2);
    }
    cap_reset(&CAP);
    send_req(3, MS(3), 2, 1.0f, 20);
    reply_ack(3, MS(4), 0, 2);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    teardown();
}

static void chk_timing_reply_within(void)
{
    const keel_event *v;
    uint64_t m, r;
    if (!setup()) return;
    arm();
    m = send_req(2, MS(1), 1, 1.0f, 20);
    r = reply_ack(2, MS(1) + US(7210), 0, 1);
    v = cap_find_rule(&CAP, "timing.reply_within");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "BRAKE_ACK arrived 7.21 ms after BRAKE_REQ; contract allows 5.00 ms");
        CHECK_STR(v->expected, "<= 5.00 ms");
        CHECK_STR(v->observed, "7.21 ms");
        CHECK_STR(v->msg_id, "BRAKE_REQ");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->evidence[1], r);
        CHECK_INT(v->corr, 2);
    }
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "BRAKE_REQ"), 7210000);

    cap_reset(&CAP);
    send_req(3, MS(10), 2, 1.0f, 20);
    reply_ack(3, MS(15), 0, 2);            /* exactly at the deadline */
    send_req(4, MS(20), 3, 1.0f, 20);
    reply_ack(4, MS(20) + US(4990), 0, 3);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    teardown();
}

static void chk_timing_no_reply_tick(void)
{
    const keel_event *v;
    uint64_t m, nr;
    unsigned char log[4];
    const keel_event *r;
    if (!setup()) return;
    arm();

    /* A merely late reply (inside the 100 ms grace) is timing.reply_within only. */
    send_req(2, MS(10), 1, 1.0f, 20);
    keel_checker_tick(K, MS(15) + US(500));
    keel_checker_tick(K, MS(50));
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    reply_ack(2, MS(57), 0, 1);
    CHECK_INT(cap_count_rule(&CAP, "timing.reply_within"), 1);
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 0);
    keel_checker_tick(K, MS(1000));
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);

    /* No reply at all: raised once within_us + max(within_us, 100 ms) has passed. */
    cap_reset(&CAP);
    m = send_req(3, MS(2000), 2, 1.0f, 20);
    keel_checker_tick(K, MS(2104));
    keel_checker_tick(K, MS(2105) - 1);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    keel_checker_tick(K, MS(2105) + US(700));
    v = cap_find_rule(&CAP, "timing.no_reply");
    CHECK(v != NULL);
    nr = last_seq();
    if (v) {
        CHECK_STR(v->message, "No BRAKE_ACK to BRAKE_REQ after 105.00 ms; contract requires one within 5.00 ms");
        CHECK_STR(v->expected, "BRAKE_ACK within 5.00 ms");
        CHECK_STR(v->observed, "no reply after 105.00 ms");
        CHECK_STR(v->msg_id, "BRAKE_REQ");
        CHECK_INT(v->evidence_count, 1);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->corr, 3);
        CHECK_INT(v->t_ns, MS(2105));       /* when the grace ran out, not when ticked */
        CHECK_STR(v->src.comp, "fusion");
        CHECK_STR(v->dst.comp, "brake_ctrl");
    }
    keel_checker_tick(K, MS(2106));
    keel_checker_tick(K, MS(3000));
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 1);

    /* A reply that still turns up is recorded with its latency but not reported twice. */
    reply_ack(3, MS(3000), 0, 2);
    r = cap_last_kind(&CAP, KEEL_EV_REPLY);
    CHECK_INT(r->latency_ns, MS(1000));
    CHECK(r->seq > nr);
    CHECK_INT(cap_count_rule(&CAP, "timing.reply_within"), 0);
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "BRAKE_REQ"), MS(1000));

    /* A long deadline gets a grace equal to itself. */
    {
        keel_contracts *c2 = parse_ok("kct 1\nservice s/slow slow\n"
                                      "msg Q type 0x1000 size 2 2 reply A within_us 500000\n"
                                      "rmsg A type 0x1001 size 2 2\nend\n");
        capture cap2;
        keel_checker *k2;
        unsigned char q[2] = { 0x00, 0x10 };
        keel_observation o = obs_make(KEEL_OBS_SEND, "s/slow", 1, 0, q, sizeof q);
        cap_init(&cap2);
        k2 = keel_checker_new(c2, 1, cap_emit, &cap2);
        keel_checker_observe(k2, &o);
        keel_checker_tick(k2, MS(999));
        CHECK_INT(cap_count_rule(&cap2, NULL), 0);
        keel_checker_tick(k2, MS(1000));
        CHECK_INT(cap_count_rule(&cap2, "timing.no_reply"), 1);
        keel_checker_free(k2);
        keel_contracts_free(c2);
        cap_free(&cap2);
    }

    /* Messages without a deadline never raise no_reply. */
    cap_reset(&CAP);
    put_u16(log, 0x1010);
    log[2] = 0;
    log[3] = 0;
    observe(KEEL_OBS_SEND, FUSION, 9, MS(200), log, sizeof log, 20, 0);
    keel_checker_tick(K, MS(5000));
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);

    /* Several expire in one tick: reported in send order. */
    cap_reset(&CAP);
    send_req(30, MS(6000), 10, 1.0f, 20);
    send_req(31, MS(6001), 11, 1.0f, 20);
    send_req(32, MS(6002), 12, 1.0f, 20);
    keel_checker_tick(K, MS(6200));
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 3);
    CHECK_INT(CAP.ev[3].corr, 30);
    CHECK_INT(CAP.ev[4].corr, 31);
    CHECK_INT(CAP.ev[5].corr, 32);
    teardown();
}

static uint64_t pulse(const char *svc, uint64_t t, int code, int value)
{
    keel_observation o = obs_make(KEEL_OBS_PULSE, svc, 0, t, NULL, 0);
    o.pulse_code = code;
    o.pulse_value = value;
    strcpy(o.src.comp, "radar");
    keel_checker_observe(K, &o);
    return cap_last_kind(&CAP, KEEL_EV_PULSE)->seq;
}

static void chk_pulse_period(void)
{
    const keel_event *v, *e;
    uint64_t p3, p4;
    if (!setup()) return;
    pulse(FUSION, 0, 1, 1);
    pulse(FUSION, MS(10), 1, 2);
    p3 = pulse(FUSION, MS(21) + US(900), 1, 3);   /* 11.9 ms: within +/- 2 ms */
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    e = &CAP.ev[0];
    CHECK_STR(e->msg_id, "SENSOR_TICK");
    CHECK_INT(e->interval_ns, -1);
    CHECK_INT(e->pulse_value, 1);
    CHECK_INT(CAP.ev[1].interval_ns, MS(10));

    p4 = pulse(FUSION, MS(36), 1, 4);             /* 14.1 ms: too late */
    v = cap_find_rule(&CAP, "pulse.period");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "SENSOR_TICK arrived 14.10 ms after the previous one; contract expects 10.00 ms +/- 2.00 ms");
        CHECK_STR(v->expected, "10.00 ms +/- 2.00 ms");
        CHECK_STR(v->observed, "14.10 ms");
        CHECK_INT(v->severity, KEEL_SEV_WARNING);
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], p3);
        CHECK_INT(v->evidence[1], p4);
    }
    pulse(FUSION, MS(44) + US(500), 1, 5);        /* 8.5 ms: fine */
    CHECK_INT(cap_count_rule(&CAP, "pulse.period"), 1);
    pulse(FUSION, MS(51), 1, 6);                  /* 6.5 ms: too early */
    CHECK_INT(cap_count_rule(&CAP, "pulse.period"), 2);

    /* Aperiodic pulse: no period checks. */
    pulse(FUSION, MS(52), 5, 0);
    pulse(FUSION, MS(900), 5, 0);
    CHECK_INT(cap_count_rule(&CAP, NULL), 2);
    teardown();
}

static void chk_pulse_missing(void)
{
    const keel_event *v;
    uint64_t p1, miss;
    if (!setup()) return;
    keel_checker_tick(K, MS(100));                /* not seen yet: no expectation */
    CHECK_INT(CAP.n, 0);

    p1 = pulse(FUSION, MS(100), 1, 1);
    keel_checker_tick(K, MS(111));
    keel_checker_tick(K, MS(112));                /* exactly period + jitter */
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    keel_checker_tick(K, MS(112) + US(500));
    v = cap_find_rule(&CAP, "pulse.missing");
    CHECK(v != NULL);
    miss = last_seq();
    if (v) {
        CHECK_STR(v->message, "SENSOR_TICK not seen for more than 12.00 ms; contract expects one every 10.00 ms +/- 2.00 ms");
        CHECK_STR(v->observed, "none for more than 12.00 ms");
        CHECK_INT(v->t_ns, MS(112));
        CHECK_INT(v->severity, KEEL_SEV_ERROR);
        CHECK_STR(v->msg_id, "SENSOR_TICK");
        CHECK_STR(v->service, FUSION);
        CHECK_INT(v->evidence_count, 1);
        CHECK_INT(v->evidence[0], p1);
    }
    keel_checker_tick(K, MS(115));
    keel_checker_tick(K, MS(120));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 1);

    /* It comes back late: pulse.period cites the missing alarm, monitoring re-arms. */
    pulse(FUSION, MS(125), 1, 2);
    v = cap_find_rule(&CAP, "pulse.period");
    CHECK(v != NULL);
    if (v) {
        CHECK_INT(v->evidence_count, 3);
        CHECK_INT(v->evidence[2], miss);
    }
    keel_checker_tick(K, MS(130));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 1);
    keel_checker_tick(K, MS(137) + US(500));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 2);
    teardown();
}

static void chk_pulse_sender_exited(void)
{
    keel_observation o;
    if (!setup()) return;
    pulse(FUSION, MS(100), 1, 1);                 /* sender pid 4242 */
    keel_checker_sender_exited(K, 999);           /* someone else: no effect */
    keel_checker_sender_exited(K, 4242);
    keel_checker_tick(K, MS(200));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 0);
    pulse(FUSION, MS(105), 1, 2);                 /* a late-drained record from the same pid */
    keel_checker_tick(K, MS(300));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 0);

    /* A new sender re-arms the check. */
    o = obs_make(KEEL_OBS_PULSE, FUSION, 0, MS(400), NULL, 0);
    o.pulse_code = 1;
    o.src.pid = 5151;
    keel_checker_observe(K, &o);
    keel_checker_tick(K, MS(411));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 0);
    keel_checker_tick(K, MS(413));
    CHECK_INT(cap_count_rule(&CAP, "pulse.missing"), 1);
    keel_checker_sender_exited(NULL, 1);          /* NULL-safe */
    teardown();
}

static void chk_unknown_pulse(void)
{
    const keel_event *v;
    if (!setup()) return;
    pulse(FUSION, 0, 9, 0);
    CHECK_STR(CAP.ev[0].msg_id, "?");
    v = cap_find_rule(&CAP, "unknown_type");
    CHECK(v != NULL);
    if (v)
        CHECK_STR(v->message, "Pulse code 9 sent to keel_demo/fusion is not declared in contract fusion");

    /* Negative codes are kernel pulses (e.g. _PULSE_CODE_DISCONNECT): observed, not judged. */
    cap_reset(&CAP);
    pulse(FUSION, MS(1), -33, 0);
    CHECK_INT(CAP.n, 1);
    CHECK_INT(CAP.ev[0].pulse_code, -33);
    CHECK_INT(CAP.ev[0].corr, 0);
    teardown();
}

static void chk_protocol_order(void)
{
    const keel_event *v;
    uint64_t r1, i2;
    unsigned char frame[16];
    if (!setup()) return;

    send_req(1, 0, 1, 1.0f, 20);                  /* BRAKE_REQ while idle */
    v = cap_find_rule(&CAP, "protocol.order");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "BRAKE_REQ arrived in state 'idle' but is only legal from 'armed'; "
                              "in 'idle' the contract allows BRAKE_INIT");
        CHECK_STR(v->observed, "BRAKE_REQ in state idle");
        CHECK_STR(v->expected, "BRAKE_INIT in state idle");
        CHECK_INT(v->evidence_count, 1);
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);

    cap_reset(&CAP);
    send_init(2, MS(1), 1);
    r1 = send_req(3, MS(2), 2, 1.0f, 20);
    send_req(4, MS(3), 3, 1.0f, 20);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    i2 = send_init(5, MS(4), 1);                  /* INIT again while armed */
    v = cap_find_rule(&CAP, "protocol.order");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "BRAKE_INIT arrived in state 'armed' but is only legal from 'idle'; "
                              "in 'armed' the contract allows BRAKE_REQ");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], r1 + 1);        /* the last REQ that kept us in 'armed' */
        CHECK_INT(v->evidence[1], i2);
    }

    /* fusion has no protocol section: any order is legal. */
    cap_reset(&CAP);
    memset(frame, 0, sizeof frame);
    put_u16(frame, 0x1001);
    put_u32(frame + 4, 1);
    observe(KEEL_OBS_SEND, FUSION, 9, MS(5), frame, sizeof frame, 20, 0);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    teardown();

    /* Messages that no transition mentions are legal in every state; a terminal state
     * accepts nothing; several sources are listed once each. */
    {
        keel_contracts *c2 = parse_ok(
            "kct 1\nservice s/p p\n"
            "msg OPEN type 0x1000 size 2 2\nmsg STATUS type 0x1001 size 2 2\n"
            "msg CLOSE type 0x1002 size 2 2\nmsg PING type 0x1003 size 2 2\n"
            "state initial closed\n"
            "trans closed OPEN open\ntrans open PING open\ntrans half PING open\n"
            "trans open CLOSE done\nend\n");
        capture cap2;
        keel_checker *k2;
        unsigned char b2[2];
        keel_observation o;
        const keel_event *x;
        uint64_t corr = 1;
        uint16_t seqs[] = { 0x1001, 0x1000, 0x1001, 0x1003, 0x1002, 0x1003 };
        size_t i;

        cap_init(&cap2);
        k2 = keel_checker_new(c2, 1, cap_emit, &cap2);
        for (i = 0; i < sizeof seqs / sizeof seqs[0]; i++) {
            put_u16(b2, seqs[i]);
            o = obs_make(KEEL_OBS_SEND, "s/p", corr++, MS(i), b2, sizeof b2);
            keel_checker_observe(k2, &o);
        }
        /* STATUS (ungoverned) twice, OPEN, PING, CLOSE -> done, then PING in 'done'. */
        CHECK_INT(cap_count_rule(&cap2, NULL), 1);
        x = cap_find_rule(&cap2, "protocol.order");
        CHECK(x != NULL);
        if (x) {
            CHECK_STR(x->message, "PING arrived in state 'done' but is only legal from "
                                  "'open, half'; no message is legal in 'done'");
            CHECK_STR(x->expected, "no message in state done");
            CHECK_INT(x->evidence_count, 2);
            CHECK_INT(x->evidence[0], cap2.ev[4].seq);   /* the CLOSE that entered 'done' */
        }
        keel_checker_free(k2);
        keel_contracts_free(c2);
        cap_free(&cap2);
    }
}

static void chk_prio_min(void)
{
    const keel_event *v;
    unsigned char b[16];
    keel_observation o;
    if (!setup()) return;
    arm();
    send_req(2, MS(1), 1, 1.0f, 10);
    v = cap_find_rule(&CAP, "prio.min");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "fusion sent BRAKE_REQ at priority 10; contract requires at least 15");
        CHECK_STR(v->expected, ">= 15");
        CHECK_STR(v->observed, "10");
        CHECK_INT(v->src.prio, 10);
    }
    send_req(3, MS(2), 2, 1.0f, 15);
    send_req(4, MS(3), 3, 1.0f, -1);              /* unknown priority: not judged */
    CHECK_INT(cap_count_rule(&CAP, "prio.min"), 1);

    memset(b, 0, sizeof b);
    put_u16(b, 0x2001);
    put_u32(b + 4, 9);
    o = obs_make(KEEL_OBS_SEND, BRAKE, 5, MS(4), b, sizeof b);
    o.src.comp[0] = '\0';
    o.src.pid = 77;
    o.src.prio = 3;
    keel_checker_observe(K, &o);
    CHECK_STR(cap_last_kind(&CAP, KEEL_EV_VIOLATION)->message,
              "pid 77 sent BRAKE_REQ at priority 3; contract requires at least 15");
    teardown();
}

static void chk_transport_error(void)
{
    const keel_event *v;
    uint64_t m, r;
    keel_observation o;
    if (!setup()) return;

    m = send_init(1, 0, 1);
    observe(KEEL_OBS_REPLY, BRAKE, 1, MS(3) + US(200), NULL, 0, 20, -260);
    r = last_seq() - 1;
    CHECK_INT(cap_last_kind(&CAP, KEEL_EV_REPLY)->status, -260);
    v = cap_find_rule(&CAP, "transport.error");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "MsgSend of BRAKE_INIT to keel_demo/brake_ctrl failed after 3.20 ms: "
                              "ETIMEDOUT (errno 260)");
        CHECK_STR(v->expected, "MsgSend completes");
        CHECK_STR(v->observed, "ETIMEDOUT (errno 260)");
        CHECK_STR(v->msg_id, "BRAKE_INIT");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->evidence[1], r);
    }
    CHECK_INT(cap_count_rule(&CAP, NULL), 1);     /* no reply.* checks on a failed MsgSend */
    CHECK_INT(keel_checker_max_latency(K, BRAKE, "BRAKE_INIT"), -1);

    /* ERROR observation (e.g. a dropped request): the round trip still ends with a reply
     * event carrying the status, and the pending send is retired. */
    cap_reset(&CAP);
    m = send_req(3, MS(10), 1, 1.0f, 20);         /* INIT moved the protocol to 'armed' */
    o = obs_make(KEEL_OBS_ERROR, BRAKE, 3, MS(11), NULL, 0);
    o.status = -3;
    keel_checker_observe(K, &o);
    CHECK_INT(CAP.n, 3);
    CHECK_INT(CAP.ev[1].kind, KEEL_EV_REPLY);
    CHECK_INT(CAP.ev[1].status, -3);
    CHECK_INT(CAP.ev[1].latency_ns, MS(1));
    CHECK_STR(CAP.ev[1].msg_id, "?");
    v = cap_find_rule(&CAP, "transport.error");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "MsgSend of BRAKE_REQ to keel_demo/brake_ctrl failed after 1.00 ms: "
                              "ESRCH (errno 3)");
        CHECK_INT(v->evidence_count, 2);
        CHECK_INT(v->evidence[0], m);
        CHECK_INT(v->evidence[1], CAP.ev[1].seq);
        CHECK_STR(v->msg_id, "BRAKE_REQ");
        CHECK_INT(v->corr, 3);
    }
    keel_checker_tick(K, MS(1000));
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 0);

    /* ERROR without a matching send; an errno without a name; no contract: no checks. */
    cap_reset(&CAP);
    o = obs_make(KEEL_OBS_ERROR, BRAKE, 999, MS(12), NULL, 0);
    o.status = -77;
    keel_checker_observe(K, &o);
    v = cap_find_rule(&CAP, "transport.error");
    CHECK(v != NULL);
    if (v) {
        CHECK_STR(v->message, "MsgSend to keel_demo/brake_ctrl failed: errno 77");
        CHECK_STR(v->msg_id, "?");
        CHECK_INT(v->evidence_count, 1);
    }
    cap_reset(&CAP);
    o = obs_make(KEEL_OBS_ERROR, "other/svc", 1000, MS(13), NULL, 0);
    o.status = -260;
    keel_checker_observe(K, &o);
    CHECK_INT(CAP.n, 1);
    CHECK_INT(CAP.ev[0].kind, KEEL_EV_REPLY);
    teardown();
}

static void chk_unknown_service(void)
{
    unsigned char b[6] = { 1, 2, 3, 4, 5, 6 };
    if (!setup()) return;
    observe(KEEL_OBS_SEND, "other/svc", 9, 0, b, sizeof b, 1, 0);
    observe(KEEL_OBS_REPLY, "other/svc", 9, MS(3), b, 2, 1, 2);
    keel_checker_tick(K, MS(1000));
    CHECK_INT(CAP.n, 2);
    CHECK_STR(CAP.ev[0].msg_id, "?");
    CHECK_INT(CAP.ev[0].type, 0x0201);
    CHECK_STR(CAP.ev[1].msg_id, "?");
    CHECK_INT(CAP.ev[1].latency_ns, MS(3));
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    teardown();
}

static void chk_untracked_reply(void)
{
    const keel_event *v;
    if (!setup()) return;
    reply_ack(12345, MS(1), 7, 0);               /* no matching send */
    CHECK_STR(CAP.ev[0].msg_id, "BRAKE_ACK");    /* still identified and decoded... */
    CHECK_INT(CAP.ev[0].latency_ns, -1);
    CHECK_INT(CAP.ev[0].decoded_count, 2);
    v = cap_find_rule(&CAP, "reply.field");      /* ...but not judged without its request */
    CHECK(v == NULL);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    CHECK_INT(CAP.ev[0].src.tid, -1);            /* server side of a reply: thread unknown */
    CHECK_INT(CAP.ev[0].src.prio, -1);
    CHECK_INT(CAP.ev[0].dst.pid, 4242);
    teardown();
}

static void frame_send(uint64_t corr, uint64_t t, uint32_t seq)
{
    unsigned char f[16];
    memset(f, 0, sizeof f);
    put_u16(f, 0x1001);
    put_u32(f + 4, seq);
    put_f32(f + 8, 10.0f);
    observe(KEEL_OBS_SEND, FUSION, corr, t, f, sizeof f, 20, 0);
}

static void chk_many_outstanding(void)
{
    unsigned char ack[8];
    size_t i, good = 0;
    if (!setup()) return;

    /* 1000 outstanding sends, answered in reverse order. */
    for (i = 0; i < 1000; i++)
        frame_send(1000 + i, US(i), (uint32_t)(i + 1));
    memset(ack, 0, sizeof ack);
    put_u16(ack, 0x1081);
    for (i = 1000; i-- > 0; ) {
        const keel_event *r;
        observe(KEEL_OBS_REPLY, FUSION, 1000 + i, US(1500), ack, sizeof ack, 20, 8);
        r = cap_last_kind(&CAP, KEEL_EV_REPLY);
        if (r->latency_ns == (int64_t)(US(1500) - US(i)) && strcmp(r->msg_id, "RADAR_ACK") == 0)
            good++;
    }
    CHECK_INT(good, 1000);
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);
    keel_checker_tick(K, MS(1000));
    CHECK_INT(cap_count_rule(&CAP, NULL), 0);     /* table drained: nothing outstanding */
    CHECK_INT(keel_checker_max_latency(K, FUSION, "RADAR_FRAME"), US(1500));

    /* More outstanding sends than slots: the table saturates gracefully. */
    cap_reset(&CAP);
    for (i = 0; i < 1100; i++)
        frame_send(50000 + i, MS(2000), (uint32_t)(5000 + i));
    keel_checker_tick(K, MS(3000));
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 1024);
    /* The 76 oldest were evicted to make room: their replies are unpaired. */
    observe(KEEL_OBS_REPLY, FUSION, 50000, MS(3001), ack, sizeof ack, 20, 8);
    CHECK_INT(cap_last_kind(&CAP, KEEL_EV_REPLY)->latency_ns, -1);
    observe(KEEL_OBS_REPLY, FUSION, 50076, MS(3001), ack, sizeof ack, 20, 8);
    CHECK_INT(cap_last_kind(&CAP, KEEL_EV_REPLY)->latency_ns, MS(1001));
    observe(KEEL_OBS_REPLY, FUSION, 51099, MS(3001), ack, sizeof ack, 20, 8);
    CHECK_INT(cap_last_kind(&CAP, KEEL_EV_REPLY)->latency_ns, MS(1001));
    CHECK_INT(cap_count_rule(&CAP, "timing.reply_within"), 0);   /* already reported */
    teardown();
}

static void chk_seq_space(void)
{
    if (!setup()) return;
    keel_checker_free(K);
    K = keel_checker_new(C, 100, cap_emit, &CAP);
    CHECK_INT(keel_checker_reserve_seq(K), 100);
    send_init(1, 0, 1);
    CHECK_INT(CAP.ev[0].seq, 101);
    CHECK_INT(keel_checker_reserve_seq(K), 102);
    send_init(2, 1, 9);                            /* emits msg + field.eq + protocol.order */
    CHECK_INT(CAP.ev[1].seq, 103);
    CHECK_INT(CAP.ev[2].seq, 104);
    CHECK_INT(CAP.ev[3].seq, 105);
    teardown();
}

static void chk_null_contracts_and_emitter(void)
{
    keel_checker *k = keel_checker_new(NULL, 1, cap_emit, &CAP);
    unsigned char b[4] = { 0, 0x20, 1, 0 };
    keel_observation o = obs_make(KEEL_OBS_SEND, BRAKE, 1, 0, b, sizeof b);
    keel_checker_stats st;

    cap_init(&CAP);
    CHECK(k != NULL);
    keel_checker_observe(k, &o);
    keel_checker_tick(k, MS(100));
    CHECK_INT(CAP.n, 1);
    CHECK_STR(CAP.ev[0].msg_id, "?");
    keel_checker_free(k);

    /* NULL emitter: events are counted but not delivered. */
    C = parse_ok(DEMO_KCT);
    k = keel_checker_new(C, 1, NULL, NULL);
    CHECK(k != NULL);
    keel_checker_observe(k, &o);
    keel_checker_get_stats(k, &st);
    CHECK_INT(st.msgs, 1);
    keel_checker_free(k);
    keel_contracts_free(C);
    C = NULL;
    cap_free(&CAP);
    keel_checker_observe(NULL, &o);
    keel_checker_tick(NULL, 0);
    keel_checker_free(NULL);
}

static void chk_stats(void)
{
    keel_checker_stats st;
    if (!setup()) return;
    send_req(1, 0, 1, 20.0f, 5);                  /* protocol.order + field.range + prio.min */
    pulse(FUSION, MS(1), 1, 1);
    keel_checker_get_stats(K, &st);
    CHECK_INT(st.msgs, 1);
    CHECK_INT(st.pulses, 1);
    CHECK_INT(st.violations_error, 3);
    CHECK_INT(cap_count_rule(&CAP, NULL), 3);
    teardown();
}

/* Regressions found by tests/fuzz/fuzz_engine.c. */

/* A component name that fills keel_endpoint.comp without a NUL must not be read past its
 * array (it used to run on into pid/tid in the prio.min message). */
static void chk_unterminated_comp(void)
{
    unsigned char b[16];
    keel_observation o;
    const keel_event *v;
    char want[192];
    if (!setup()) return;
    arm();
    memset(b, 0, sizeof b);
    put_u16(b, 0x2001);
    put_u32(b + 4, 1);
    o = obs_make(KEEL_OBS_SEND, BRAKE, 7, MS(1), b, sizeof b);
    memset(o.src.comp, 'Z', sizeof o.src.comp);
    o.src.pid = 0x5A5A5A5A;
    o.src.tid = 0x5A5A5A5A;
    o.src.prio = 3;
    keel_checker_observe(K, &o);
    v = cap_find_rule(&CAP, "prio.min");
    CHECK(v != NULL);
    if (v) {
        memset(want, 'Z', KEEL_NAME_MAX - 1);
        strcpy(want + KEEL_NAME_MAX - 1, " sent BRAKE_REQ at priority 3; contract requires at least 15");
        CHECK_STR(v->message, want);
        CHECK_INT(strlen(cap_last_kind(&CAP, KEEL_EV_MSG)->src.comp), KEEL_NAME_MAX - 1);
    }
    teardown();
}

/* errno INT32_MIN: negating it overflowed a 32-bit long (undefined behaviour on Windows). */
static void chk_errno_int32_min(void)
{
    keel_observation o;
    const keel_event *v;
    if (!setup()) return;
    o = obs_make(KEEL_OBS_ERROR, BRAKE, 5, MS(1), NULL, 0);
    o.status = INT32_MIN;
    keel_checker_observe(K, &o);
    v = cap_find_rule(&CAP, "transport.error");
    CHECK(v != NULL);
    if (v)
        CHECK_STR(v->observed, "errno 2147483648");
    teardown();
}

/* Timestamps near UINT64_MAX: the no_reply deadline saturates instead of wrapping (a wrapped
 * deadline fired on the next tick, stamped before its own request), and latencies / pulse
 * intervals beyond INT64_MAX clamp instead of turning negative (null latency, bogus late). */
static void chk_time_saturation(void)
{
    keel_observation o;
    const keel_event *v;
    uint64_t m;
    if (!setup()) return;
    m = send_init(1, UINT64_MAX - 1000, 1);
    keel_checker_tick(K, 1000);
    keel_checker_tick(K, UINT64_MAX - 1);
    CHECK_INT(cap_count_rule(&CAP, "timing.no_reply"), 0);
    keel_checker_tick(K, UINT64_MAX);
    v = cap_find_rule(&CAP, "timing.no_reply");
    CHECK(v != NULL);
    if (v) {
        CHECK(v->t_ns == UINT64_MAX);
        CHECK_INT(v->evidence[0], m);
    }

    cap_reset(&CAP);
    send_init(2, 5, 1);
    reply_ack(2, UINT64_MAX, 0, 0);
    CHECK(cap_last_kind(&CAP, KEEL_EV_REPLY)->latency_ns == INT64_MAX);
    CHECK(cap_find_rule(&CAP, "timing.reply_within") != NULL);
    CHECK(keel_checker_max_latency(K, BRAKE, "BRAKE_INIT") == INT64_MAX);

    cap_reset(&CAP);
    o = obs_make(KEEL_OBS_PULSE, FUSION, 0, 0, NULL, 0);
    o.pulse_code = 1;
    keel_checker_observe(K, &o);
    o.t_ns = UINT64_MAX;
    keel_checker_observe(K, &o);
    CHECK(cap_last_kind(&CAP, KEEL_EV_PULSE)->interval_ns == INT64_MAX);
    o.t_ns = UINT64_MAX - 20000000u;               /* time went backwards: interval 0 */
    keel_checker_observe(K, &o);
    CHECK(cap_last_kind(&CAP, KEEL_EV_PULSE)->interval_ns == 0);
    keel_checker_tick(K, UINT64_MAX);
    v = cap_find_rule(&CAP, "pulse.missing");
    CHECK(v != NULL);
    if (v)
        CHECK(v->t_ns == UINT64_MAX - 20000000u + 12000000u);
    teardown();
}

void suite_checker(void)
{
    RUN(chk_happy_path);
    RUN(chk_size);
    RUN(chk_unknown_type);
    RUN(chk_field_eq);
    RUN(chk_field_range);
    RUN(chk_field_oneof);
    RUN(chk_field_monotonic);
    RUN(chk_reply_type);
    RUN(chk_reply_size);
    RUN(chk_timing_reply_within);
    RUN(chk_timing_no_reply_tick);
    RUN(chk_pulse_period);
    RUN(chk_pulse_missing);
    RUN(chk_pulse_sender_exited);
    RUN(chk_unknown_pulse);
    RUN(chk_protocol_order);
    RUN(chk_prio_min);
    RUN(chk_transport_error);
    RUN(chk_unknown_service);
    RUN(chk_untracked_reply);
    RUN(chk_many_outstanding);
    RUN(chk_seq_space);
    RUN(chk_null_contracts_and_emitter);
    RUN(chk_stats);
    RUN(chk_unterminated_comp);
    RUN(chk_errno_int32_min);
    RUN(chk_time_saturation);
}
