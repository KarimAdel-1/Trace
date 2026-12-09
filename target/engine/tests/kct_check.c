/*
 * kct_check.c - validate a compiled contract bundle (KCT v1) with the real engine parser.
 *
 *   kct-check [-v] <bundle.kct | ->
 *
 * Prints one line per service ("<service-name>  contract <id>"); with -v also every
 * message, reply, field, stub, pulse and protocol transition as the engine understood
 * them. Exit status: 0 valid, 1 rejected (the engine's "line N: reason" on stderr),
 * 2 usage or I/O error.
 *
 * The host team uses it to prove that what keel's Python compiler emits is accepted by
 * the exact code that runs inside keel-agent on the QNX target.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "keel_engine.h"
#include "keel_internal.h"   /* -v walks the parsed model; tool lives in-tree */

static char *read_all(FILE *f, size_t *len)
{
    size_t cap = 1 << 14, n = 0;
    char *buf = (char *)malloc(cap);
    while (buf != NULL) {
        size_t got = fread(buf + n, 1, cap - n, f);
        n += got;
        if (got == 0)
            break;
        if (n == cap) {
            char *nb = (char *)realloc(buf, cap * 2);
            if (nb == NULL) {
                free(buf);
                return NULL;
            }
            buf = nb;
            cap *= 2;
        }
    }
    if (buf != NULL && ferror(f)) {
        free(buf);
        return NULL;
    }
    *len = n;
    return buf;
}

static void print_value(kval v, kft t)
{
    char b[48];
    kval_format(v, t, b, sizeof b);
    fputs(b, stdout);
}

static void print_field(const kfield *f)
{
    size_t i;
    printf("      %-16s %-3s @%-3lu", f->name, kft_name(f->type), (unsigned long)f->offset);
    if (f->has_eq) {
        fputs(" eq ", stdout);
        print_value(f->eq, f->type);
    }
    if (f->has_range) {
        fputs(" range [", stdout);
        print_value(f->lo, f->type);
        fputs(", ", stdout);
        print_value(f->hi, f->type);
        fputs("]", stdout);
    }
    if (f->oneof != NULL) {
        fputs(" oneof {", stdout);
        for (i = 0; i < f->noneof; i++) {
            if (i > 0)
                fputs(", ", stdout);
            print_value(f->oneof[i], f->type);
        }
        fputs("}", stdout);
    }
    if (f->monotonic)
        fputs(" monotonic", stdout);
    fputs("\n", stdout);
}

static void print_service(const kservice *s)
{
    size_t i, j;
    for (i = 0; i < s->nmsgs; i++) {
        const kmsg *m = &s->msgs[i];
        printf("    %s %-20s type 0x%04x size %lu", m->is_reply ? "rmsg" : "msg ", m->id,
               (unsigned)m->type, (unsigned long)m->size_min);
        if (m->size_max != m->size_min)
            printf("..%lu", (unsigned long)m->size_max);
        if (m->reply >= 0)
            printf(" -> %s", s->msgs[m->reply].id);
        if (m->has_within)
            printf(" within %llu us", (unsigned long long)m->within_us);
        if (m->min_prio >= 0)
            printf(" min_prio %d", m->min_prio);
        fputs("\n", stdout);
        for (j = 0; j < m->nfields; j++)
            print_field(&m->fields[j]);
        for (j = 0; j < m->nstubs; j++) {
            const kstub *st = &m->stubs[j];
            const kfield *f = &m->fields[st->field];
            printf("      stub %s = ", f->name);
            if (st->is_copy)
                printf("$req.%s", st->src);
            else
                print_value(st->value, f->type);
            fputs("\n", stdout);
        }
    }
    for (i = 0; i < s->npulses; i++) {
        const kpulse *p = &s->pulses[i];
        printf("    pulse %-19s code %d", p->id, p->code);
        if (p->has_period)
            printf(" every %llu us +/- %llu us", (unsigned long long)p->period_us,
                   (unsigned long long)p->jitter_us);
        fputs("\n", stdout);
    }
    if (kservice_has_protocol(s)) {
        printf("    protocol: initial '%s', %lu states, %lu transitions\n",
               s->states[s->initial], (unsigned long)s->nstates, (unsigned long)s->ntrans);
        for (i = 0; i < s->ntrans; i++)
            printf("      %s --%s--> %s\n", s->states[s->trans[i].from],
                   s->msgs[s->trans[i].msg].id, s->states[s->trans[i].to]);
    }
}

int main(int argc, char **argv)
{
    const char *path = NULL;
    int verbose = 0, i, rc;
    FILE *f;
    char *text, err[512];
    size_t len = 0, n;
    keel_contracts *c = NULL;

    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-v") == 0) {
            verbose = 1;
        } else if (path == NULL) {
            path = argv[i];
        } else {
            path = NULL;             /* more than one input */
            break;
        }
    }
    if (path == NULL) {
        fprintf(stderr, "usage: kct-check [-v] <bundle.kct | ->\n");
        return 2;
    }
    f = strcmp(path, "-") == 0 ? stdin : fopen(path, "rb");
    if (f == NULL) {
        fprintf(stderr, "kct-check: cannot open %s\n", path);
        return 2;
    }
    text = read_all(f, &len);
    if (f != stdin)
        fclose(f);
    if (text == NULL) {
        fprintf(stderr, "kct-check: cannot read %s\n", path);
        return 2;
    }

    rc = keel_contracts_parse(text, len, &c, err, sizeof err);
    free(text);
    if (rc != 0) {
        fprintf(stderr, "%s: %s\n", path, err);
        return 1;
    }
    n = keel_contracts_service_count(c);
    for (i = 0; (size_t)i < n; i++) {
        printf("%s  contract %s\n", keel_contracts_service_name(c, (size_t)i),
               keel_contracts_contract_id(c, (size_t)i));
        if (verbose)
            print_service(c->svc[i]);
    }
    printf("OK: %lu service%s (libkeel-engine %s)\n", (unsigned long)n, n == 1 ? "" : "s",
           KEEL_ENGINE_VERSION);
    keel_contracts_free(c);
    return 0;
}
