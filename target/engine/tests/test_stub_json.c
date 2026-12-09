/*
 * test_stub_json.c - stub reply construction and event JSON serialisation.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <stdlib.h>
#include <string.h>

#include "test_util.h"

static uint16_t get_u16(const unsigned char *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t get_u32(const unsigned char *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* ---------------------------------------------------------------- stub */

static void stub_brake_ack_copies_seq(void)
{
    keel_contracts *c = parse_ok(DEMO_KCT);
    unsigned char req[16], rep[64];
    char id[KEEL_NAME_MAX];
    int svc, n;
    if (!c) return;
    svc = keel_contracts_find_service(c, "keel_demo/brake_ctrl");
    CHECK(svc >= 0);
    memset(req, 0, sizeof req);
    put_u16(req, 0x2001);
    put_u32(req + 4, 77);
    put_f32(req + 8, 3.5f);
    n = keel_contracts_build_stub_reply(c, (size_t)svc, req, sizeof req, rep, sizeof rep, id);
    CHECK_INT(n, 8);
    CHECK_STR(id, "BRAKE_ACK");
    CHECK_INT(get_u16(rep), 0x2081);
    CHECK_INT(get_u16(rep + 2), 0);
    CHECK_INT(get_u32(rep + 4), 77);
    keel_contracts_free(c);
}

static void stub_init_reply_and_unknowns(void)
{
    keel_contracts *c = parse_ok(DEMO_KCT);
    unsigned char req[16], rep[64];
    char id[KEEL_NAME_MAX];
    int svc, n;
    if (!c) return;
    svc = keel_contracts_find_service(c, "keel_demo/brake_ctrl");
    memset(req, 0, sizeof req);
    put_u16(req, 0x2000);
    put_u16(req + 2, 1);
    /* BRAKE_INIT has no seq field: the $req.seq copy is skipped, seq stays 0. */
    n = keel_contracts_build_stub_reply(c, (size_t)svc, req, 4, rep, sizeof rep, id);
    CHECK_INT(n, 8);
    CHECK_STR(id, "BRAKE_ACK");
    CHECK_INT(get_u32(rep + 4), 0);

    put_u16(req, 0x7777);
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 4, rep, sizeof rep, id), -1);
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 1, rep, sizeof rep, NULL), -1);
    CHECK_INT(keel_contracts_build_stub_reply(c, 99, req, 4, rep, sizeof rep, NULL), -1);
    CHECK_INT(keel_contracts_build_stub_reply(NULL, 0, req, 4, rep, sizeof rep, NULL), -1);
    keel_contracts_free(c);
}

static void stub_no_reply_and_small_buffer(void)
{
    keel_contracts *c = parse_ok(DEMO_KCT);
    unsigned char req[16], rep[8];
    int svc;
    if (!c) return;
    svc = keel_contracts_find_service(c, "keel_demo/fusion");
    CHECK(svc >= 0);
    memset(req, 0, sizeof req);
    put_u16(req, 0x1010);                         /* FUSION_LOG: no reply */
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 8, rep, sizeof rep, NULL), 0);
    put_u16(req, 0x1001);                         /* RADAR_FRAME -> RADAR_ACK (8 bytes) */
    put_u32(req + 4, 0x12345);
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 16, rep, 4, NULL), -1);
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 16, rep, 8, NULL), 8);
    /* RADAR_ACK.seq is u16: the u32 request value is converted, saturating at the u16 max. */
    CHECK_INT(get_u16(rep), 0x1081);
    CHECK_INT(get_u16(rep + 4), 0xffff);
    put_u32(req + 4, 0x1234);
    CHECK_INT(keel_contracts_build_stub_reply(c, (size_t)svc, req, 16, rep, 8, NULL), 8);
    CHECK_INT(get_u16(rep + 4), 0x1234);
    keel_contracts_free(c);
}

static void stub_reply_passes_checker(void)
{
    /* A stubbed reply must never cause violations by itself. */
    keel_contracts *c = parse_ok(DEMO_KCT);
    capture cap;
    keel_checker *k;
    unsigned char init[4], req[16], rep[64];
    keel_observation o;
    int svc, n;
    if (!c) return;
    cap_init(&cap);
    k = keel_checker_new(c, 1, cap_emit, &cap);
    svc = keel_contracts_find_service(c, "keel_demo/brake_ctrl");

    put_u16(init, 0x2000);
    put_u16(init + 2, 1);
    o = obs_make(KEEL_OBS_SEND, "keel_demo/brake_ctrl", 1, US(10), init, sizeof init);
    keel_checker_observe(k, &o);
    n = keel_contracts_build_stub_reply(c, (size_t)svc, init, sizeof init, rep, sizeof rep, NULL);
    o = obs_make(KEEL_OBS_REPLY, "keel_demo/brake_ctrl", 1, US(60), rep, (size_t)n);
    keel_checker_observe(k, &o);

    memset(req, 0, sizeof req);
    put_u16(req, 0x2001);
    put_u32(req + 4, 5);
    put_f32(req + 8, 2.0f);
    o = obs_make(KEEL_OBS_SEND, "keel_demo/brake_ctrl", 2, US(100), req, sizeof req);
    keel_checker_observe(k, &o);
    n = keel_contracts_build_stub_reply(c, (size_t)svc, req, sizeof req, rep, sizeof rep, NULL);
    o = obs_make(KEEL_OBS_REPLY, "keel_demo/brake_ctrl", 2, US(150), rep, (size_t)n);
    keel_checker_observe(k, &o);

    CHECK_INT(cap_count_rule(&cap, NULL), 0);
    CHECK_INT(cap_count_kind(&cap, KEEL_EV_REPLY), 2);
    CHECK_INT(cap.json_bad, 0);
    keel_checker_free(k);
    cap_free(&cap);
    keel_contracts_free(c);
}

void suite_stub(void)
{
    RUN(stub_brake_ack_copies_seq);
    RUN(stub_init_reply_and_unknowns);
    RUN(stub_no_reply_and_small_buffer);
    RUN(stub_reply_passes_checker);
}

/* ---------------------------------------------------------------- JSON */

static keel_event ev_base(keel_event_kind kind)
{
    keel_event ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = kind;
    ev.seq = 42;
    ev.t_ns = 1234567;
    strcpy(ev.service, "keel_demo/brake_ctrl");
    strcpy(ev.msg_id, "BRAKE_REQ");
    ev.type = 0x2001;
    ev.size = 16;
    strcpy(ev.src.comp, "fusion");
    ev.src.pid = 10;
    ev.src.tid = 2;
    ev.src.prio = 10;
    strcpy(ev.dst.comp, "brake_ctrl");
    ev.dst.pid = 11;
    ev.corr = 9;
    ev.latency_ns = -1;
    ev.interval_ns = -1;
    return ev;
}

static void json_msg_shape(void)
{
    char buf[4096];
    keel_event ev = ev_base(KEEL_EV_MSG);
    size_t n;
    ev.payload[0] = 0x01;
    ev.payload[1] = 0x20;
    ev.payload_len = 2;
    strcpy(ev.decoded[0].name, "seq");
    ev.decoded[0].i = 5;
    strcpy(ev.decoded[1].name, "decel_mps2");
    ev.decoded[1].is_float = 1;
    ev.decoded[1].f = 2.5;
    ev.decoded_count = 2;
    n = keel_event_to_json(&ev, "run_1", buf, sizeof buf);
    CHECK_INT(n, strlen(buf));
    CHECK(json_valid(buf));
    CHECK_CONTAINS(buf, "{\"seq\":42,\"t_ns\":1234567,\"kind\":\"msg\",\"run_id\":\"run_1\",\"simulated\":false");
    CHECK_CONTAINS(buf, "\"service\":\"keel_demo/brake_ctrl\"");
    CHECK_CONTAINS(buf, "\"msg_id\":\"BRAKE_REQ\"");
    CHECK_CONTAINS(buf, "\"type\":8193");
    CHECK_CONTAINS(buf, "\"src\":{\"comp\":\"fusion\",\"pid\":10,\"tid\":2,\"prio\":10}");
    CHECK_CONTAINS(buf, "\"dst\":{\"comp\":\"brake_ctrl\",\"pid\":11}");
    CHECK_CONTAINS(buf, "\"payload_hex\":\"0120\"");
    CHECK_CONTAINS(buf, "\"decoded\":{\"seq\":5,\"decel_mps2\":2.5}");
    CHECK_CONTAINS(buf, "\"corr\":9");
}

static void json_reply_pulse_violation(void)
{
    char buf[4096];
    keel_event ev = ev_base(KEEL_EV_REPLY);
    strcpy(ev.msg_id, "BRAKE_ACK");
    ev.latency_ns = 6100000;
    ev.status = 0;
    keel_event_to_json(&ev, "r", buf, sizeof buf);
    CHECK(json_valid(buf));
    CHECK_CONTAINS(buf, "\"kind\":\"reply\"");
    CHECK_CONTAINS(buf, "\"latency_ns\":6100000");
    CHECK_CONTAINS(buf, "\"status\":0");

    ev.latency_ns = -1;
    keel_event_to_json(&ev, "r", buf, sizeof buf);
    CHECK_CONTAINS(buf, "\"latency_ns\":null");

    ev = ev_base(KEEL_EV_PULSE);
    strcpy(ev.msg_id, "SENSOR_TICK");
    ev.pulse_code = 1;
    ev.pulse_value = 300;
    ev.interval_ns = 10000000;
    keel_event_to_json(&ev, "r", buf, sizeof buf);
    CHECK(json_valid(buf));
    CHECK_CONTAINS(buf, "\"pulse_id\":\"SENSOR_TICK\",\"code\":1,\"value\":300");
    CHECK_CONTAINS(buf, "\"interval_ns\":10000000");

    ev = ev_base(KEEL_EV_VIOLATION);
    strcpy(ev.rule, "field.range");
    strcpy(ev.field, "decel_mps2");
    strcpy(ev.expected, "0 <= decel_mps2 <= 9.81");
    strcpy(ev.observed, "12.4");
    strcpy(ev.message, "BRAKE_REQ \"decel\" out of range");
    ev.evidence[0] = 40;
    ev.evidence[1] = 41;
    ev.evidence_count = 2;
    keel_event_to_json(&ev, "r", buf, sizeof buf);
    CHECK(json_valid(buf));
    CHECK_CONTAINS(buf, "\"rule\":\"field.range\",\"severity\":\"error\"");
    CHECK_CONTAINS(buf, "\"field\":\"decel_mps2\"");
    CHECK_CONTAINS(buf, "\"message\":\"BRAKE_REQ \\\"decel\\\" out of range\"");
    CHECK_CONTAINS(buf, "\"evidence\":[40,41]");
}

static void json_escaping_and_truncation(void)
{
    char buf[64], small[8];
    keel_event ev = ev_base(KEEL_EV_MSG);
    size_t full, n;

    CHECK_INT(keel_json_escape("a\"b\\c\n\x01", buf, sizeof buf), strlen("a\\\"b\\\\c\\n\\u0001"));
    CHECK_STR(buf, "a\\\"b\\\\c\\n\\u0001");
    keel_json_escape("\xff ok", buf, sizeof buf);       /* invalid UTF-8 -> U+FFFD escape */
    CHECK_STR(buf, "\\ufffd ok");
    keel_json_escape("\xc3\xa9", buf, sizeof buf);      /* valid UTF-8 kept verbatim */
    CHECK_STR(buf, "\xc3\xa9");

    full = keel_event_to_json(&ev, "run", NULL, 0);
    CHECK(full > sizeof small);
    n = keel_event_to_json(&ev, "run", small, sizeof small);
    CHECK_INT(n, full);
    CHECK_INT(strlen(small), sizeof small - 1);

    ev.decoded_count = 1;
    strcpy(ev.decoded[0].name, "x");
    ev.decoded[0].is_float = 1;
    ev.decoded[0].f = 0.0 / 0.0;                       /* NaN -> null */
    {
        char big[4096];
        keel_event_to_json(&ev, "run", big, sizeof big);
        CHECK(json_valid(big));
        CHECK_CONTAINS(big, "\"decoded\":{\"x\":null}");
    }
}

void suite_json(void)
{
    RUN(json_msg_shape);
    RUN(json_reply_pulse_violation);
    RUN(json_escaping_and_truncation);
}
