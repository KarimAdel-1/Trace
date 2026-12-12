/*
 * kidx.c - a small, read-only index over KCT text.
 *
 * libtrace-engine is the authority on KCT (it validates and checks); its frozen API does
 * not expose message types or field layouts, which the agent needs to arm faults
 * (MSG_ID -> u16 type, field -> offset/type for `corrupt`, pulse id -> code) and to
 * report per-message latency stats. This index is built only from text the engine has
 * already accepted, so it tolerates anything it does not need and never re-validates.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <stdlib.h>
#include <string.h>

#include "agent.h"

#define KIDX_MAX_TOKENS 32

static int grow(void **arr, size_t n, size_t elem)
{
    if ((n & (n - 1)) == 0) {                   /* n is 0 or a power of two */
        size_t cap = n ? n * 2 : 8;
        void *p = realloc(*arr, cap * elem);
        if (p == NULL)
            return -1;
        *arr = p;
    }
    return 0;
}

int kidx_build(const char *text, size_t len, kct_index *ix)
{
    size_t pos = 0;
    int svc = -1;
    char *line = NULL;
    size_t linecap = 0;

    memset(ix, 0, sizeof *ix);
    while (pos < len) {
        size_t start = pos, n;
        char *t[KIDX_MAX_TOKENS];
        int nt;
        double v;

        while (pos < len && text[pos] != '\n')
            pos++;
        n = pos - start;
        pos++;
        if (n + 1 > linecap) {
            char *nl = (char *)realloc(line, n + 1);
            if (nl == NULL)
                goto oom;
            line = nl;
            linecap = n + 1;
        }
        memcpy(line, text + start, n);
        line[n] = '\0';
        nt = trc_tokenize(line, t, KIDX_MAX_TOKENS);
        if (nt <= 0)
            continue;
        if (nt > KIDX_MAX_TOKENS)
            nt = KIDX_MAX_TOKENS;

        if (strcmp(t[0], "service") == 0 && nt >= 3) {
            kidx_service_t *s;
            if (grow((void **)&ix->svcs, ix->nsvcs, sizeof *ix->svcs) != 0)
                goto oom;
            s = &ix->svcs[ix->nsvcs];
            agent_strlcpy(s->name, t[1], sizeof s->name);
            agent_strlcpy(s->contract, t[2], sizeof s->contract);
            s->type_at = nt >= 5 && strcmp(t[3], "type_at") == 0 && trc_parse_number(t[4], &v) == 0
                             ? (uint32_t)v : 0;
            svc = (int)ix->nsvcs++;
        } else if (strcmp(t[0], "end") == 0) {
            svc = -1;
        } else if (svc < 0) {
            continue;
        } else if ((strcmp(t[0], "msg") == 0 || strcmp(t[0], "rmsg") == 0) && nt >= 4) {
            kidx_msg_t *m;
            int i;
            if (grow((void **)&ix->msgs, ix->nmsgs, sizeof *ix->msgs) != 0)
                goto oom;
            m = &ix->msgs[ix->nmsgs];
            memset(m, 0, sizeof *m);
            m->svc = svc;
            agent_strlcpy(m->id, t[1], sizeof m->id);
            m->is_reply = t[0][0] == 'r';
            if (strcmp(t[2], "type") == 0 && trc_parse_number(t[3], &v) == 0)
                m->type = (uint16_t)v;
            for (i = 4; i < nt; i++) {
                if (strcmp(t[i], "reply") == 0 && i + 1 < nt) {
                    m->has_reply = 1;
                    agent_strlcpy(m->reply, t[i + 1], sizeof m->reply);
                } else if (strcmp(t[i], "size") == 0 && i + 2 < nt) {
                    double lo, hi;
                    if (trc_parse_number(t[i + 1], &lo) == 0 && trc_parse_number(t[i + 2], &hi) == 0 &&
                        lo >= 0 && hi >= lo) {
                        m->size_min = (uint32_t)lo;
                        m->size_max = (uint32_t)hi;
                    }
                }
            }
            ix->nmsgs++;
        } else if (strcmp(t[0], "field") == 0 && nt >= 5) {
            kidx_field_t *f;
            if (grow((void **)&ix->fields, ix->nfields, sizeof *ix->fields) != 0)
                goto oom;
            f = &ix->fields[ix->nfields];
            memset(f, 0, sizeof *f);
            f->svc = svc;
            agent_strlcpy(f->msg, t[1], sizeof f->msg);
            agent_strlcpy(f->name, t[2], sizeof f->name);
            f->ftype = trc_ft_from_name(t[3]);
            if (trc_parse_number(t[4], &v) == 0 && v >= 0)
                f->offset = (uint32_t)v;
            ix->nfields++;
        } else if (strcmp(t[0], "pulse") == 0 && nt >= 4) {
            kidx_pulse_t *p;
            if (grow((void **)&ix->pulses, ix->npulses, sizeof *ix->pulses) != 0)
                goto oom;
            p = &ix->pulses[ix->npulses];
            memset(p, 0, sizeof *p);
            p->svc = svc;
            agent_strlcpy(p->id, t[1], sizeof p->id);
            if (strcmp(t[2], "code") == 0 && trc_parse_number(t[3], &v) == 0)
                p->code = (int)v;
            ix->npulses++;
        }
    }
    free(line);
    return 0;

oom:
    free(line);
    kidx_free(ix);
    return -1;
}

void kidx_free(kct_index *ix)
{
    free(ix->svcs);
    free(ix->msgs);
    free(ix->fields);
    free(ix->pulses);
    memset(ix, 0, sizeof *ix);
}

int kidx_service(const kct_index *ix, const char *name)
{
    size_t i;
    for (i = 0; i < ix->nsvcs; i++)
        if (strcmp(ix->svcs[i].name, name) == 0)
            return (int)i;
    return -1;
}

const kidx_msg_t *kidx_msg_by_id(const kct_index *ix, int svc, const char *id)
{
    size_t i;
    for (i = 0; i < ix->nmsgs; i++)
        if (ix->msgs[i].svc == svc && strcmp(ix->msgs[i].id, id) == 0)
            return &ix->msgs[i];
    return NULL;
}

const kidx_field_t *kidx_field(const kct_index *ix, int svc, const char *msg, const char *field)
{
    size_t i;
    for (i = 0; i < ix->nfields; i++)
        if (ix->fields[i].svc == svc && strcmp(ix->fields[i].msg, msg) == 0 &&
            strcmp(ix->fields[i].name, field) == 0)
            return &ix->fields[i];
    return NULL;
}

const kidx_pulse_t *kidx_pulse_by_id(const kct_index *ix, int svc, const char *id)
{
    size_t i;
    for (i = 0; i < ix->npulses; i++)
        if (ix->pulses[i].svc == svc && strcmp(ix->pulses[i].id, id) == 0)
            return &ix->pulses[i];
    return NULL;
}

uint16_t kidx_read_type(const kct_index *ix, const char *service, const void *msg, size_t len)
{
    int svc = kidx_service(ix, service);
    size_t at = svc >= 0 ? ix->svcs[svc].type_at : 0;
    return len >= at + 2 ? trc_read_u16le((const unsigned char *)msg + at) : 0;
}

size_t kidx_reply_capacity(const kct_index *ix, const char *service, uint16_t type)
{
    int svc = kidx_service(ix, service);
    size_t i;
    if (svc < 0)
        return 0;
    for (i = 0; i < ix->nmsgs; i++) {
        const kidx_msg_t *m = &ix->msgs[i];
        if (m->svc == svc && !m->is_reply && m->type == type && m->has_reply) {
            const kidx_msg_t *r = kidx_msg_by_id(ix, svc, m->reply);
            return r != NULL ? r->size_max : 0;
        }
    }
    return 0;
}