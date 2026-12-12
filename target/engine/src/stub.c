/*
 * stub.c - build the reply a stub server sends on behalf of a missing component.
 *
 * Reply layout comes from the contract's rmsg. Values, in increasing priority:
 *   1. zero bytes, with the 16-bit reply type at the service's type offset;
 *   2. a contract-valid default for constrained fields that have no stub line
 *      (eq value, else first oneof value, else range lower bound when 0 is out of range),
 *      so a stub never trips the checker on its own replies;
 *   3. `stub` lines: a constant, or $req.<field> copied (with numeric conversion if the
 *      types differ) from the request being answered. A request that lacks the field, or
 *      is too short to contain it, leaves the value from steps 1-2.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <limits.h>
#include <string.h>

#include "trc_internal.h"

static int default_value(const kfield *f, kval *out)
{
    kval zero;
    memset(&zero, 0, sizeof zero);
    zero.kind = KV_UINT;

    if (f->has_eq) {
        *out = f->eq;
        return 1;
    }
    if (f->oneof != NULL && f->noneof > 0) {
        *out = f->oneof[0];
        return 1;
    }
    if (f->has_range && (kval_cmp(zero, f->lo, f->type) < 0 || kval_cmp(zero, f->hi, f->type) > 0)) {
        *out = f->lo;
        return 1;
    }
    return 0;
}

int trc_contracts_build_stub_reply(const trc_contracts *c, size_t service_idx,
                                    const void *request, size_t request_len,
                                    void *reply, size_t reply_cap,
                                    char *msg_id_out)
{
    const unsigned char *rq = (const unsigned char *)request;
    unsigned char *out = (unsigned char *)reply;
    const kservice *s;
    const kmsg *req, *r;
    uint16_t type;
    uint64_t size;
    size_t i;
    int mi;

    if (msg_id_out != NULL)
        msg_id_out[0] = '\0';
    if (c == NULL || service_idx >= c->nsvc || rq == NULL)
        return -1;
    s = c->svc[service_idx];
    if (!kservice_has_type(s, request_len))
        return -1;
    type = kservice_read_type(s, rq, request_len);
    mi = kservice_find_type(s, type, 0);
    if (mi < 0)
        return -1;
    req = &s->msgs[mi];
    if (req->reply < 0)
        return 0;
    r = &s->msgs[req->reply];
    if (msg_id_out != NULL)
        trc_strlcpy(msg_id_out, r->id, TRC_NAME_MAX);

    /* Minimum size, grown to cover every stubbed field (always <= size_max: the parser
     * rejects fields that do not fit). */
    size = r->size_min;
    for (i = 0; i < r->nstubs; i++) {
        const kfield *f = &r->fields[r->stubs[i].field];
        uint64_t end = (uint64_t)f->offset + kft_width(f->type);
        if (end > size)
            size = end;
    }
    if (out == NULL || size > reply_cap || size > (uint64_t)INT_MAX)
        return -1;

    memset(out, 0, (size_t)size);
    out[s->type_at] = (unsigned char)(r->type & 0xffu);
    out[s->type_at + 1] = (unsigned char)(r->type >> 8);

    for (i = 0; i < r->nfields; i++) {
        const kfield *f = &r->fields[i];
        kval v;
        if ((uint64_t)f->offset + kft_width(f->type) <= size && default_value(f, &v))
            kval_encode(f->type, v, out + f->offset);
    }

    for (i = 0; i < r->nstubs; i++) {
        const kstub *st = &r->stubs[i];
        const kfield *f = &r->fields[st->field];
        if (!st->is_copy) {
            kval_encode(f->type, st->value, out + f->offset);
        } else {
            int fi = kmsg_find_field(req, st->src);
            if (fi >= 0) {
                const kfield *sf = &req->fields[fi];
                if ((uint64_t)sf->offset + kft_width(sf->type) <= request_len) {
                    kval v = kval_decode(sf->type, rq + sf->offset);
                    kval_encode(f->type, v, out + f->offset);
                }
            }
        }
    }
    return (int)size;
}
