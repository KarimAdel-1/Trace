/*
 * emit_samples.c - print libkeel-engine evidence events as JSON Lines for a scripted exchange.
 *
 * Used by the host test suite (host/tests/test_event_shapes.py) to prove that the C engine
 * and the Python simulator serialise every engine event kind field-for-field identically.
 *
 *   emit_samples <bundle.kct>
 *
 * The script exercises: a clean BRAKE_INIT/BRAKE_ACK exchange, a BRAKE_REQ at low priority with
 * an out-of-range decel answered late (prio.min, field.range, timing.reply_within), two periodic
 * SENSOR_TICK pulses (the second carries interval_ns), and a request that is never answered
 * (timing.no_reply via keel_checker_tick).
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "keel_engine.h"

static void emit(void *ctx, const keel_event *ev)
{
    char buf[8192];
    (void)ctx;
    if (keel_event_to_json(ev, "samples", buf, sizeof buf) < sizeof buf)
        printf("%s\n", buf);
}

static void put16(unsigned char *p, unsigned v) { p[0] = (unsigned char)v; p[1] = (unsigned char)(v >> 8); }
static void put32(unsigned char *p, unsigned long v)
{
    int i;
    for (i = 0; i < 4; i++)
        p[i] = (unsigned char)(v >> (8 * i));
}
static void putf(unsigned char *p, float f)
{
    unsigned long u = 0;
    unsigned char b[4];
    memcpy(b, &f, 4);
    u = (unsigned long)b[0] | ((unsigned long)b[1] << 8) | ((unsigned long)b[2] << 16) | ((unsigned long)b[3] << 24);
    put32(p, u);
}

static keel_observation obs(keel_obs_kind kind, const char *service, uint64_t corr, uint64_t t_ns,
                            int prio, const void *data, size_t len)
{
    keel_observation o;
    memset(&o, 0, sizeof o);
    o.kind = kind;
    o.t_ns = t_ns;
    strcpy(o.service, service);
    strcpy(o.src.comp, "fusion");
    o.src.pid = 100;
    o.src.tid = 2;
    o.src.prio = prio;
    strcpy(o.dst.comp, "brake_ctrl");
    o.dst.pid = 101;
    o.dst.tid = -1;
    o.dst.prio = -1;
    o.corr = corr;
    o.data = data;
    o.len = len;
    return o;
}

int main(int argc, char **argv)
{
    static char text[1 << 16];
    char err[256];
    keel_contracts *c = NULL;
    keel_checker *k;
    keel_observation o;
    unsigned char init[4], ack[8], req[16];
    size_t n;
    FILE *f;
    const char *brake = "keel_demo/brake_ctrl", *fusion = "keel_demo/fusion";

    if (argc != 2 || (f = fopen(argv[1], "rb")) == NULL) {
        fprintf(stderr, "usage: emit_samples <bundle.kct>\n");
        return 2;
    }
    n = fread(text, 1, sizeof text - 1, f);
    fclose(f);
    if (keel_contracts_parse(text, n, &c, err, sizeof err) != 0) {
        fprintf(stderr, "KCT rejected: %s\n", err);
        return 1;
    }
    k = keel_checker_new(c, 1, emit, NULL);

    put16(init, 0x2000); put16(init + 2, 1);
    o = obs(KEEL_OBS_SEND, brake, 1, 1000000, 40, init, sizeof init);
    keel_checker_observe(k, &o);
    put16(ack, 0x2081); put16(ack + 2, 0); put32(ack + 4, 0);
    o = obs(KEEL_OBS_REPLY, brake, 1, 1200000, 40, ack, sizeof ack);
    keel_checker_observe(k, &o);

    memset(req, 0, sizeof req);
    put16(req, 0x2001); put32(req + 4, 7); putf(req + 8, 12.5f); put32(req + 12, 5000);
    o = obs(KEEL_OBS_SEND, brake, 2, 2000000, 10, req, sizeof req);
    keel_checker_observe(k, &o);
    put32(ack + 4, 7);
    o = obs(KEEL_OBS_REPLY, brake, 2, 9000000, 10, ack, sizeof ack);
    keel_checker_observe(k, &o);

    o = obs(KEEL_OBS_PULSE, fusion, 0, 10000000, 25, NULL, 0);
    o.pulse_code = 1; o.pulse_value = 1;
    keel_checker_observe(k, &o);
    o.t_ns = 20000000; o.pulse_value = 2;
    keel_checker_observe(k, &o);

    put32(req + 4, 8); putf(req + 8, 1.0f);
    o = obs(KEEL_OBS_SEND, brake, 3, 21000000, 40, req, sizeof req);
    keel_checker_observe(k, &o);
    /* timing.no_reply fires once within_us + max(within_us, 100 ms) has elapsed since the send. */
    keel_checker_tick(k, 200000000);

    keel_checker_free(k);
    keel_contracts_free(c);
    return 0;
}
