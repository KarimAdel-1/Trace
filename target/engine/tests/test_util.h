/*
 * test_util.h - tiny dependency-free test harness for libkeel-engine.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef KEEL_TEST_UTIL_H
#define KEEL_TEST_UTIL_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "keel_engine.h"

extern int t_checks;
extern int t_failures;

void t_fail(const char *file, int line, const char *fmt, const char *a, const char *b);

#define CHECK(cond) \
    do { t_checks++; if (!(cond)) t_fail(__FILE__, __LINE__, "%s", #cond, ""); } while (0)

#define CHECK_INT(actual, expected) \
    do { long long a_ = (long long)(actual), e_ = (long long)(expected); char sa_[32], se_[32]; \
         t_checks++; if (a_ != e_) { snprintf(sa_, sizeof sa_, "%lld", a_); \
         snprintf(se_, sizeof se_, "%lld", e_); \
         t_fail(__FILE__, __LINE__, #actual " == %s, expected %s", sa_, se_); } } while (0)

#define CHECK_STR(actual, expected) \
    do { const char *a_ = (actual), *e_ = (expected); t_checks++; \
         if (a_ == NULL || strcmp(a_, e_) != 0) \
             t_fail(__FILE__, __LINE__, #actual " == \"%s\", expected \"%s\"", a_ ? a_ : "(null)", e_); } while (0)

#define CHECK_CONTAINS(hay, needle) \
    do { const char *h_ = (hay), *n_ = (needle); t_checks++; \
         if (h_ == NULL || strstr(h_, n_) == NULL) \
             t_fail(__FILE__, __LINE__, "\"%s\" does not contain \"%s\"", h_ ? h_ : "(null)", n_); } while (0)

/* ---------------------------------------------------------------- event capture */

#define CAP_MAX 4096

typedef struct {
    keel_event *ev;          /* CAP_MAX entries */
    size_t      n;
    int         json_bad;    /* events whose JSON failed validation */
    uint64_t    last_seq;
    int         seq_bad;     /* seq not strictly increasing */
} capture;

void cap_init(capture *c);
void cap_free(capture *c);
void cap_reset(capture *c);
void cap_emit(void *ctx, const keel_event *ev);   /* keel_emit_fn */
size_t cap_count_rule(const capture *c, const char *rule);
size_t cap_count_kind(const capture *c, keel_event_kind kind);
const keel_event *cap_find_rule(const capture *c, const char *rule);
const keel_event *cap_last_kind(const capture *c, keel_event_kind kind);
void cap_dump(const capture *c);

/* ---------------------------------------------------------------- helpers */

int json_valid(const char *s);

keel_contracts *parse_ok(const char *text);
/* Parse text expected to fail; returns the error string (static buffer). */
const char *parse_err(const char *text);

void put_u16(unsigned char *p, uint16_t v);
void put_u32(unsigned char *p, uint32_t v);
void put_f32(unsigned char *p, float v);

keel_observation obs_make(keel_obs_kind kind, const char *service, uint64_t corr, uint64_t t_ns,
                          const void *data, size_t len);

/* Demo contracts used by the checker / stub tests (brake_ctrl + fusion). */
extern const char *const DEMO_KCT;

#define US(x) ((uint64_t)(x) * 1000u)
#define MS(x) ((uint64_t)(x) * 1000000u)

/* Test suites */
void suite_parse(void);
void suite_checker(void);
void suite_stub(void);
void suite_json(void);

void run_test(const char *name, void (*fn)(void));
#define RUN(fn) run_test(#fn, fn)

#endif
