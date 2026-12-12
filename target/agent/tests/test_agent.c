/*
 * test_agent.c - host unit tests for the OS-independent parts of the target side:
 * the shared-memory ring (trc_ring.h, including a multi-producer stress test), the
 * fault table matching/corruption helpers, the KST parser, the KCT index and the JSON
 * writer. Built and run by agent/tests/run_tests.ps1 with zig cc; no QNX needed.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "agent.h"

static int g_failures, g_checks;

#define CHECK(cond)                                                                 \
    do {                                                                            \
        g_checks++;                                                                 \
        if (!(cond)) {                                                              \
            g_failures++;                                                           \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                           \
    } while (0)

/* ------------------------------------------------------------------ ring */

/* Static, cache-line aligned storage (portable; no posix_memalign on every host). */
static _Alignas(TRC_CACHELINE) unsigned char g_ring_mem[2][TRC_RING_BYTES];

static trc_ring *new_ring(int which)
{
    trc_ring *r = (trc_ring *)g_ring_mem[which];
    trc_ring_init(r, 1234, "unit");
    return r;
}

static void test_ring_basic(void)
{
    trc_ring *r = new_ring(0);
    trc_ring_record out;
    uint64_t pos;
    unsigned i;

    CHECK(r != NULL);
    CHECK(trc_ring_valid(r));
    CHECK(!trc_ring_pop(r, &out));

    /* Fill completely, then one more must overflow. */
    for (i = 0; i < TRC_RING_SLOTS; i++) {
        trc_ring_record *rec = trc_ring_reserve(r, &pos);
        CHECK(rec != NULL);
        if (rec == NULL)
            break;
        rec->corr = i;
        trc_ring_commit(r, pos);
    }
    CHECK(trc_ring_reserve(r, &pos) == NULL);
    CHECK(trc_ring_overflow(r) == 1);

    /* Drain in FIFO order, then wrap around several times. */
    for (i = 0; i < TRC_RING_SLOTS; i++) {
        CHECK(trc_ring_pop(r, &out));
        CHECK(out.corr == i);
    }
    CHECK(!trc_ring_pop(r, &out));
    for (i = 0; i < 5 * TRC_RING_SLOTS; i++) {
        trc_ring_record *rec = trc_ring_reserve(r, &pos);
        CHECK(rec != NULL);
        if (rec == NULL)
            break;
        rec->corr = 1000000u + i;
        trc_ring_commit(r, pos);
        CHECK(trc_ring_pop(r, &out) && out.corr == 1000000u + i);
    }

    /* A reserved but uncommitted slot blocks the consumer (and nothing after it). */
    {
        uint64_t p1, p2;
        trc_ring_record *a = trc_ring_reserve(r, &p1);
        trc_ring_record *b = trc_ring_reserve(r, &p2);
        CHECK(a != NULL && b != NULL);
        b->corr = 2;
        trc_ring_commit(r, p2);
        CHECK(!trc_ring_pop(r, &out));
        a->corr = 1;
        trc_ring_commit(r, p1);
        CHECK(trc_ring_pop(r, &out) && out.corr == 1);
        CHECK(trc_ring_pop(r, &out) && out.corr == 2);
    }
}

#define PRODUCERS     4
#define PER_PRODUCER  200000u

typedef struct { trc_ring *ring; uint32_t id; uint64_t dropped; } prod_arg;

static int g_producers_done;

static void *producer(void *arg)
{
    prod_arg *a = (prod_arg *)arg;
    uint32_t i;
    for (i = 0; i < PER_PRODUCER; i++) {
        uint64_t pos;
        trc_ring_record *rec = trc_ring_reserve(a->ring, &pos);
        if (rec == NULL) {
            a->dropped++;
            continue;
        }
        rec->src.pid = (int32_t)a->id;
        rec->corr = i;
        trc_ring_commit(a->ring, pos);
    }
    __atomic_add_fetch(&g_producers_done, 1, __ATOMIC_RELEASE);
    return NULL;
}

static void test_ring_mpsc(void)
{
    trc_ring *r = new_ring(1);
    pthread_t th[PRODUCERS];
    prod_arg args[PRODUCERS];
    uint64_t last[PRODUCERS], got = 0, dropped = 0, ordered = 1;
    trc_ring_record out;
    int i;

    g_producers_done = 0;
    for (i = 0; i < PRODUCERS; i++) {
        args[i].ring = r;
        args[i].id = (uint32_t)i;
        args[i].dropped = 0;
        last[i] = UINT64_MAX;
        pthread_create(&th[i], NULL, producer, &args[i]);
    }
    /* Consume concurrently with the producers, then drain what is left. */
    for (;;) {
        int done = __atomic_load_n(&g_producers_done, __ATOMIC_ACQUIRE) == PRODUCERS;
        if (trc_ring_pop(r, &out)) {
            uint32_t id = (uint32_t)out.src.pid;
            if (id >= PRODUCERS) {
                ordered = 0;
                continue;
            }
            if (last[id] != UINT64_MAX && out.corr <= last[id])
                ordered = 0;                 /* per-producer FIFO must hold */
            last[id] = out.corr;
            got++;
        } else if (done) {
            break;                           /* producers finished and ring is empty */
        }
    }
    for (i = 0; i < PRODUCERS; i++) {
        pthread_join(th[i], NULL);
        dropped += args[i].dropped;
    }
    CHECK(ordered);
    CHECK(dropped == trc_ring_overflow(r));
    CHECK(got + dropped == (uint64_t)PRODUCERS * PER_PRODUCER);
    printf("  mpsc: %llu delivered, %llu dropped (ring full) of %u\n",
           (unsigned long long)got, (unsigned long long)dropped, PRODUCERS * PER_PRODUCER);
}

/* ------------------------------------------------------------------ faults */

static void test_faults(void)
{
    trc_fault_table *t = (trc_fault_table *)calloc(1, sizeof *t);
    trc_fault_plan plan;
    unsigned char msg[16];
    float f;

    t->magic = TRC_FAULTS_MAGIC;
    t->version = TRC_FAULTS_VERSION;
    CHECK(trc_faults_valid(t));

    /* 0: delay BRAKE_REQ (0x2001) once from t=100. 1: corrupt decel (f32 @8) always.
     * 2: drop pulse code 1 twice. */
    t->faults[0].kind = TRC_FAULT_DELAY;
    t->faults[0].match = TRC_MATCH_MSG;
    t->faults[0].type_or_code = 0x2001;
    t->faults[0].at_mono_ns = 100;
    t->faults[0].remaining = 1;
    t->faults[0].value_i = 7000;
    strcpy(t->faults[0].service, "trace_demo/brake_ctrl");
    t->faults[1].kind = TRC_FAULT_CORRUPT;
    t->faults[1].match = TRC_MATCH_MSG;
    t->faults[1].type_or_code = 0x2001;
    t->faults[1].remaining = -1;
    t->faults[1].field_offset = 8;
    t->faults[1].field_type = TRC_FT_F32;
    t->faults[1].value_f = 12.5;
    strcpy(t->faults[1].service, "trace_demo/brake_ctrl");
    t->faults[2].kind = TRC_FAULT_DROP;
    t->faults[2].match = TRC_MATCH_PULSE;
    t->faults[2].type_or_code = 1;
    t->faults[2].remaining = 2;
    strcpy(t->faults[2].service, "trace_demo/fusion");
    t->faults[0].state = t->faults[1].state = t->faults[2].state = TRC_FSTATE_ARMED;
    t->fault_count = 3;

    /* Not active yet: nothing applies. */
    CHECK(trc_faults_type_at(t, "trace_demo/brake_ctrl") == 0);
    CHECK(trc_faults_plan(t, "trace_demo/brake_ctrl", 0, 0x2001, 200, &plan) == 0);
    t->run_active = 1;

    /* Before at_mono_ns only the corrupt fault applies. */
    CHECK(trc_faults_plan(t, "trace_demo/brake_ctrl", 0, 0x2001, 50, &plan) == 1);
    CHECK(plan.ncorrupt == 1 && plan.delay_ns == 0);
    CHECK(trc_faults_plan(t, "trace_demo/brake_ctrl", 0, 0x2001, 150, &plan) == 2);
    CHECK(plan.delay_ns == 7000000u);
    /* count 1 is used up */
    CHECK(trc_faults_plan(t, "trace_demo/brake_ctrl", 0, 0x2001, 160, &plan) == 1);
    CHECK(plan.delay_ns == 0);
    /* Other type / other service / pulse vs message do not match. */
    CHECK(trc_faults_plan(t, "trace_demo/brake_ctrl", 0, 0x2000, 160, &plan) == 0);
    CHECK(trc_faults_plan(t, "trace_demo/other", 0, 0x2001, 160, &plan) == 0);
    CHECK(trc_faults_plan(t, "trace_demo/fusion", 0, 1, 160, &plan) == 0);
    CHECK(trc_faults_plan(t, "trace_demo/fusion", 1, 1, 160, &plan) == 1 && plan.drop);
    CHECK(trc_faults_plan(t, "trace_demo/fusion", 1, 1, 160, &plan) == 1);
    CHECK(trc_faults_plan(t, "trace_demo/fusion", 1, 1, 160, &plan) == 0);
    CHECK(t->faults[2].applied == 2);

    /* Corruption writes little-endian at the field offset, bounds-checked. */
    memset(msg, 0, sizeof msg);
    CHECK(trc_fault_corrupt(&t->faults[1], msg, sizeof msg) == 1);
    memcpy(&f, msg + 8, 4);
    CHECK(f == 12.5f);
    CHECK(trc_fault_corrupt(&t->faults[1], msg, 10) == 0);
    t->faults[1].field_type = TRC_FT_U16;
    t->faults[1].field_offset = 2;
    t->faults[1].value_i = 0x1234;
    CHECK(trc_fault_corrupt(&t->faults[1], msg, sizeof msg) == 1);
    CHECK(msg[2] == 0x34 && msg[3] == 0x12);

    /* Observed pid set. */
    t->observed_pids[0] = 42;
    t->observed_count = 1;
    CHECK(trc_faults_pid_observed(t, 42));
    CHECK(!trc_faults_pid_observed(t, 43));
    free(t);
}

/* ------------------------------------------------------------------ KST */

static const char *kst_example =
    "kst 1\n"
    "# compiled from priority_inversion_under_load.yaml\n"
    "name priority_inversion_under_load\n"
    "duration_ms 5000\n"
    "trace on\n"
    "launch brake_ctrl 20 1 /tmp/trace/brake_ctrl\n"
    "launch fusion - 1 /tmp/trace/fusion -p 10\n"
    "launch radar - 1 /tmp/trace/radar\n"
    "launch cpu_hog - 0 /tmp/trace/cpu_hog -p 30 -b 8 -i 500\n"
    "fault 2000 delay_us trace_demo/brake_ctrl BRAKE_REQ 7000 1\n"
    "fault 3000 corrupt trace_demo/brake_ctrl BRAKE_REQ 12.5 0 decel_mps2\n"
    "mark 1000 load phase   begins\n"
    "send 3500 trace_demo/brake_ctrl 01200000\n"
    "send 2500 trace_demo/brake_ctrl 0020\n"
    "send 2500 trace_demo/brake_ctrl 0120\n"
    "expect no_violation timing.reply_within BRAKE_REQ\n"
    "expect max_latency_us BRAKE_REQ 5000\n"
    "end\n";

static void test_kst(void)
{
    kst_scenario *s = NULL;
    char err[256];
    int rc = kst_parse(kst_example, strlen(kst_example), &s, err, sizeof err);

    CHECK(rc == 0);
    if (rc != 0) {
        fprintf(stderr, "  kst error: %s\n", err);
        return;
    }
    CHECK(strcmp(s->name, "priority_inversion_under_load") == 0);
    CHECK(s->duration_ms == 5000 && s->trace == 1);
    CHECK(s->nlaunch == 4);
    CHECK(s->launch[0].priority == 20 && s->launch[0].observe == 1 && s->launch[0].nargs == 0);
    CHECK(s->launch[1].priority == -1 && s->launch[1].nargs == 2);
    CHECK(strcmp(s->launch[1].args[1], "10") == 0);
    CHECK(s->launch[3].observe == 0 && s->launch[3].nargs == 6);
    CHECK(s->nfaults == 2);
    CHECK(s->faults[0].kind == TRC_FAULT_DELAY && s->faults[0].value == 7000 &&
          s->faults[0].count == 1 && s->faults[0].at_ms == 2000);
    CHECK(s->faults[1].kind == TRC_FAULT_CORRUPT && strcmp(s->faults[1].field, "decel_mps2") == 0 &&
          s->faults[1].count == 0);
    CHECK(s->nmarks == 1 && strcmp(s->marks[0].label, "load phase begins") == 0);
    /* Sends are sorted by time, keeping file order for ties. */
    CHECK(s->nsends == 3);
    CHECK(s->sends[0].at_us == 2500 && s->sends[0].payload[0] == 0x00);
    CHECK(s->sends[1].at_us == 2500 && s->sends[1].payload[0] == 0x01);
    CHECK(s->sends[2].at_us == 3500 && s->sends[2].len == 4);
    CHECK(s->nexpect == 2);
    kst_free(s);

    /* Errors carry the line number. */
    {
        const char *rel = "kst 1\nname x\nduration_ms 10\nlaunch a 5 1 relative/path\nend\n";
        CHECK(kst_parse(rel, strlen(rel), &s, err, sizeof err) != 0);
        CHECK(strncmp(err, "line 4:", 7) == 0);
    }
    {
        const char *bad = "kst 1\nname x\nduration_ms 10\nfault 1 explode svc M - 1\nend\n";
        CHECK(kst_parse(bad, strlen(bad), &s, err, sizeof err) != 0 && strstr(err, "line 4") != NULL);
    }
    {
        const char *noend = "kst 1\nname x\nduration_ms 10\n";
        CHECK(kst_parse(noend, strlen(noend), &s, err, sizeof err) != 0 && strstr(err, "end") != NULL);
    }
    {
        const char *hex = "kst 1\nname x\nduration_ms 10\nsend 0 svc 0g\nend\n";
        CHECK(kst_parse(hex, strlen(hex), &s, err, sizeof err) != 0);
    }
    {
        const char *v2 = "kst 2\nend\n";
        CHECK(kst_parse(v2, strlen(v2), &s, err, sizeof err) != 0 && strstr(err, "version") != NULL);
    }
}

/* ------------------------------------------------------------------ KCT index */

static const char *kct_example =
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
    "end\n"
    "service trace_demo/fusion radar_fusion\n"
    "msg RADAR_FRAME type 0x1001 size 16 16 reply RADAR_ACK within_us 2000\n"
    "rmsg RADAR_ACK type 0x1081 size 8 8\n"
    "end\n";

static void test_kidx(void)
{
    kct_index ix;
    int b, f;
    const kidx_msg_t *m;
    const kidx_field_t *fd;
    const kidx_pulse_t *p;

    CHECK(kidx_build(kct_example, strlen(kct_example), &ix) == 0);
    CHECK(ix.nsvcs == 2);
    b = kidx_service(&ix, "trace_demo/brake_ctrl");
    f = kidx_service(&ix, "trace_demo/fusion");
    CHECK(b == 0 && f == 1);
    CHECK(strcmp(ix.svcs[f].contract, "radar_fusion") == 0);
    m = kidx_msg_by_id(&ix, b, "BRAKE_REQ");
    CHECK(m != NULL && m->type == 0x2001 && !m->is_reply && m->has_reply &&
          strcmp(m->reply, "BRAKE_ACK") == 0 && m->size_max == 16);
    {
        static const char *hdr = "kct 1\nservice arm arm type_at 6\nmsg MOVE type 1 size 8 8 reply ACK\n"
                                 "rmsg ACK type 1 size 108 108\nend\n";
        const unsigned char mv[8] = { 0x43, 0x52, 0x43, 0x56, 1, 0, 1, 0 };
        kct_index hx;
        CHECK(kidx_build(hdr, strlen(hdr), &hx) == 0);
        CHECK(hx.svcs[0].type_at == 6);
        CHECK(kidx_read_type(&hx, "arm", mv, sizeof mv) == 1);
        CHECK(kidx_read_type(&hx, "arm", mv, 7) == 0);
        CHECK(kidx_read_type(&hx, "other", mv, sizeof mv) == 0x5243);
        CHECK(kidx_reply_capacity(&hx, "arm", 1) == 108);
        kidx_free(&hx);
    }
    m = kidx_msg_by_id(&ix, b, "BRAKE_ACK");
    CHECK(m != NULL && m->is_reply && m->type == 0x2081);
    CHECK(kidx_msg_by_id(&ix, f, "BRAKE_REQ") == NULL);
    fd = kidx_field(&ix, b, "BRAKE_REQ", "decel_mps2");
    CHECK(fd != NULL && fd->offset == 8 && fd->ftype == TRC_FT_F32);
    p = kidx_pulse_by_id(&ix, b, "SENSOR_TICK");
    CHECK(p != NULL && p->code == 1);
    CHECK(kidx_reply_capacity(&ix, "trace_demo/brake_ctrl", 0x2001) == 8);
    CHECK(kidx_reply_capacity(&ix, "trace_demo/fusion", 0x1001) == 8);
    CHECK(kidx_reply_capacity(&ix, "trace_demo/fusion", 0x9999) == 0);
    kidx_free(&ix);
}

/* ------------------------------------------------------------------ JSON */

static void test_json(void)
{
    jbuf j;
    const unsigned char bytes[] = { 0x01, 0x20, 0xff };
    jb_init(&j);
    jb_begin(&j);
    jb_kstr(&j, "text", "a\"b\\c\nd\te\x01");
    jb_kint(&j, "neg", -5);
    jb_kuint(&j, "big", 18446744073709551615ull);
    jb_knum(&j, "f", 9.81);
    jb_knum(&j, "i", 3.0);
    jb_kbool(&j, "t", 1);
    jb_knull(&j, "n");
    jb_key(&j, "hex");
    jb_hex(&j, bytes, sizeof bytes);
    jb_end(&j);
    CHECK(!j.oom);
    CHECK(strcmp(j.buf, "{\"text\":\"a\\\"b\\\\c\\nd\\te\\u0001\",\"neg\":-5,"
                        "\"big\":18446744073709551615,\"f\":9.8100000000000005,\"i\":3,"
                        "\"t\":true,\"n\":null,\"hex\":\"0120ff\"}") == 0);
    if (j.buf != NULL && strchr(j.buf, '\n') != NULL)
        CHECK(0);                                /* JSON Lines: never a raw newline */
    jb_free(&j);

    CHECK(agent_valid_run_id("run_2026-12-09_abc"));
    CHECK(!agent_valid_run_id(""));
    CHECK(!agent_valid_run_id("../etc"));
    CHECK(!agent_valid_run_id("x2345678901234567890123456789012345678901"));
}

/* Symbols agent.h declares but the tested modules never reach on the host. */
void agent_log(const char *fmt, ...) { (void)fmt; }
void agent_debug(const char *fmt, ...) { (void)fmt; }

int main(void)
{
    printf("trace target-side unit tests\n");
    test_ring_basic();
    test_ring_mpsc();
    test_faults();
    test_kst();
    test_kidx();
    test_json();
    printf("%d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
