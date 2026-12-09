/*
 * decode.c - field types, little-endian decode/encode, number parsing, comparison and
 * formatting of values.
 *
 * All payloads are little-endian regardless of the host (QNX x86_64 and aarch64le are
 * both LE, but the engine is also unit-tested elsewhere), so values are assembled byte
 * by byte. Floats are assumed to be IEEE-754 binary32/binary64 with the same byte order
 * as integers, which holds on every platform QNX supports.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include <ctype.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "keel_internal.h"

#define KEEL_FLT_MAX 3.40282346638528859811704183484516925e+38

static const size_t kft_widths[KFT_COUNT] = { 1, 2, 4, 8, 1, 2, 4, 8, 4, 8 };
static const char *const kft_names[KFT_COUNT] = {
    "u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "f32", "f64"
};

size_t kft_width(kft t) { return (unsigned)t < (unsigned)KFT_COUNT ? kft_widths[t] : 0; }
const char *kft_name(kft t) { return (unsigned)t < (unsigned)KFT_COUNT ? kft_names[t] : "?"; }
int kft_is_float(kft t) { return t == KFT_F32 || t == KFT_F64; }
int kft_is_signed(kft t) { return t >= KFT_I8 && t <= KFT_I64; }

int kft_from_name(const char *s)
{
    int i;
    for (i = 0; i < KFT_COUNT; i++)
        if (strcmp(s, kft_names[i]) == 0)
            return i;
    return -1;
}

/* ---------------------------------------------------------------- bounded strings */

size_t keel_strnlen(const char *s, size_t max)
{
    size_t n = 0;
    if (s == NULL)
        return 0;
    while (n < max && s[n] != '\0')
        n++;
    return n;
}

void keel_strlcpy(char *dst, const char *src, size_t cap)
{
    size_t n;
    if (cap == 0)
        return;
    n = keel_strnlen(src, cap - 1);
    if (n > 0)
        memcpy(dst, src, n);
    dst[n] = '\0';
}

/* ---------------------------------------------------------------- kval helpers */

static kval kv_int(int64_t i)
{
    kval v;
    v.kind = KV_INT; v.i = i; v.u = 0; v.f = (double)i;
    return v;
}

static kval kv_uint(uint64_t u)
{
    kval v;
    v.kind = KV_UINT; v.i = 0; v.u = u; v.f = (double)u;
    return v;
}

static kval kv_float(double f)
{
    kval v;
    v.kind = KV_FLOAT; v.i = 0; v.u = 0; v.f = f;
    return v;
}

double kval_as_double(kval v)
{
    switch (v.kind) {
    case KV_INT:  return (double)v.i;
    case KV_UINT: return (double)v.u;
    default:      return v.f;
    }
}

int kval_is_nan(kval v) { return v.kind == KV_FLOAT && isnan(v.f); }

/* Round a double to single precision without the undefined behaviour of converting an
 * out-of-range value to float. */
static double round_f32(double d)
{
    if (isnan(d))
        return d;
    if (d > KEEL_FLT_MAX)
        return HUGE_VAL;
    if (d < -KEEL_FLT_MAX)
        return -HUGE_VAL;
    return (double)(float)d;
}

/* ---------------------------------------------------------------- decode / encode */

kval kval_decode(kft t, const unsigned char *p)
{
    uint64_t raw = 0;
    size_t w = kft_width(t), i;

    for (i = 0; i < w; i++)
        raw |= (uint64_t)p[i] << (8u * i);

    switch (t) {
    case KFT_U8: case KFT_U16: case KFT_U32: case KFT_U64:
        return kv_uint(raw);
    case KFT_I8:  return kv_int((int64_t)(int8_t)(uint8_t)raw);
    case KFT_I16: return kv_int((int64_t)(int16_t)(uint16_t)raw);
    case KFT_I32: return kv_int((int64_t)(int32_t)(uint32_t)raw);
    case KFT_I64: {
        int64_t s;
        memcpy(&s, &raw, sizeof s);
        return kv_int(s);
    }
    case KFT_F32: {
        uint32_t r32 = (uint32_t)raw;
        float f;
        memcpy(&f, &r32, sizeof f);
        return kv_float((double)f);
    }
    case KFT_F64: {
        double d;
        memcpy(&d, &raw, sizeof d);
        return kv_float(d);
    }
    default:
        return kv_uint(0);
    }
}

/* Saturating conversions used by the encoder. */
static uint64_t sat_unsigned(kval v, uint64_t max)
{
    switch (v.kind) {
    case KV_INT:  return v.i < 0 ? 0 : ((uint64_t)v.i > max ? max : (uint64_t)v.i);
    case KV_UINT: return v.u > max ? max : v.u;
    default:
        if (isnan(v.f) || v.f <= 0.0)
            return 0;
        if (v.f >= (double)max)
            return max;
        return (uint64_t)v.f;
    }
}

static int64_t sat_signed(kval v, int64_t min, int64_t max)
{
    switch (v.kind) {
    case KV_INT:  return v.i < min ? min : (v.i > max ? max : v.i);
    case KV_UINT: return v.u > (uint64_t)max ? max : (int64_t)v.u;
    default:
        if (isnan(v.f))
            return 0;
        if (v.f <= (double)min)
            return min;
        if (v.f >= (double)max)
            return max;
        return (int64_t)v.f;
    }
}

void kval_encode(kft t, kval v, unsigned char *p)
{
    uint64_t raw = 0;
    size_t w = kft_width(t), i;

    switch (t) {
    case KFT_U8:  raw = sat_unsigned(v, UINT8_MAX); break;
    case KFT_U16: raw = sat_unsigned(v, UINT16_MAX); break;
    case KFT_U32: raw = sat_unsigned(v, UINT32_MAX); break;
    case KFT_U64: raw = sat_unsigned(v, UINT64_MAX); break;
    case KFT_I8:  raw = (uint64_t)sat_signed(v, INT8_MIN, INT8_MAX); break;
    case KFT_I16: raw = (uint64_t)sat_signed(v, INT16_MIN, INT16_MAX); break;
    case KFT_I32: raw = (uint64_t)sat_signed(v, INT32_MIN, INT32_MAX); break;
    case KFT_I64: raw = (uint64_t)sat_signed(v, INT64_MIN, INT64_MAX); break;
    case KFT_F32: {
        float f = (float)round_f32(kval_as_double(v));
        uint32_t r32;
        memcpy(&r32, &f, sizeof r32);
        raw = r32;
        break;
    }
    case KFT_F64: {
        double d = kval_as_double(v);
        memcpy(&raw, &d, sizeof raw);
        break;
    }
    default:
        return;
    }
    for (i = 0; i < w; i++)
        p[i] = (unsigned char)(raw >> (8u * i));
}

/* ---------------------------------------------------------------- comparison */

int kval_cmp(kval a, kval b, kft t)
{
    if (a.kind == KV_FLOAT || b.kind == KV_FLOAT) {
        double x = kval_as_double(a), y = kval_as_double(b);
        if (t == KFT_F32) {
            x = round_f32(x);
            y = round_f32(y);
        }
        if (isnan(x) || isnan(y))
            return KV_UNORDERED;
        return x < y ? -1 : (x > y ? 1 : 0);
    }
    if (a.kind == KV_INT && b.kind == KV_INT)
        return a.i < b.i ? -1 : (a.i > b.i ? 1 : 0);
    if (a.kind == KV_UINT && b.kind == KV_UINT)
        return a.u < b.u ? -1 : (a.u > b.u ? 1 : 0);
    if (a.kind == KV_INT) {             /* a signed, b unsigned */
        if (a.i < 0)
            return -1;
        return (uint64_t)a.i < b.u ? -1 : ((uint64_t)a.i > b.u ? 1 : 0);
    }
    /* a unsigned, b signed */
    if (b.i < 0)
        return 1;
    return a.u < (uint64_t)b.i ? -1 : (a.u > (uint64_t)b.i ? 1 : 0);
}

int kval_fits(kval v, kft t)
{
    if (kft_is_float(t)) {
        double d = kval_as_double(v);
        if (!isfinite(d))
            return 0;
        return t == KFT_F64 || fabs(d) <= KEEL_FLT_MAX;
    }
    if (v.kind == KV_FLOAT)
        return 0;
    if (kft_is_signed(t)) {
        int64_t lo, hi;
        switch (t) {
        case KFT_I8:  lo = INT8_MIN;  hi = INT8_MAX;  break;
        case KFT_I16: lo = INT16_MIN; hi = INT16_MAX; break;
        case KFT_I32: lo = INT32_MIN; hi = INT32_MAX; break;
        default:      lo = INT64_MIN; hi = INT64_MAX; break;
        }
        if (v.kind == KV_UINT)
            return v.u <= (uint64_t)hi;
        return v.i >= lo && v.i <= hi;
    } else {
        uint64_t hi;
        switch (t) {
        case KFT_U8:  hi = UINT8_MAX;  break;
        case KFT_U16: hi = UINT16_MAX; break;
        case KFT_U32: hi = UINT32_MAX; break;
        default:      hi = UINT64_MAX; break;
        }
        if (v.kind == KV_INT)
            return v.i >= 0 && (uint64_t)v.i <= hi;
        return v.u <= hi;
    }
}

/* ---------------------------------------------------------------- formatting */

/* snprintf honours LC_NUMERIC; keep JSON valid even if a host program set a locale. */
static void fix_decimal_point(char *s)
{
    for (; *s; s++)
        if (*s == ',')
            *s = '.';
}

size_t keel_format_double(double d, char *buf, size_t cap)
{
    char tmp[40];
    int prec;

    tmp[0] = '\0';
    for (prec = 1; prec <= 17; prec++) {
        snprintf(tmp, sizeof tmp, "%.*g", prec, d);
        fix_decimal_point(tmp);
        if (strtod(tmp, NULL) == d)
            break;
    }
    keel_strlcpy(buf, tmp, cap);
    return strlen(tmp);
}

static size_t format_f32(double d, char *buf, size_t cap)
{
    char tmp[40];
    int prec;

    tmp[0] = '\0';
    for (prec = 1; prec <= 9; prec++) {
        snprintf(tmp, sizeof tmp, "%.*g", prec, d);
        fix_decimal_point(tmp);
        if (round_f32(strtod(tmp, NULL)) == d)
            break;
    }
    keel_strlcpy(buf, tmp, cap);
    return strlen(tmp);
}

size_t kval_format(kval v, kft t, char *buf, size_t cap)
{
    char tmp[40];

    switch (v.kind) {
    case KV_INT:
        snprintf(tmp, sizeof tmp, "%" PRId64, v.i);
        break;
    case KV_UINT:
        snprintf(tmp, sizeof tmp, "%" PRIu64, v.u);
        break;
    default:
        if (isnan(v.f)) {
            strcpy(tmp, "NaN");
        } else if (isinf(v.f)) {
            strcpy(tmp, v.f > 0 ? "inf" : "-inf");
        } else if (t == KFT_F32 && round_f32(v.f) == v.f) {
            format_f32(v.f, tmp, sizeof tmp);
        } else {
            keel_format_double(v.f, tmp, sizeof tmp);
        }
        break;
    }
    keel_strlcpy(buf, tmp, cap);
    return strlen(tmp);
}

void kval_to_decoded(kval v, const char *name, keel_decoded_field *out)
{
    memset(out, 0, sizeof *out);
    keel_strlcpy(out->name, name, sizeof out->name);
    switch (v.kind) {
    case KV_INT:
        out->i = v.i;
        break;
    case KV_UINT:
        out->i = v.u > (uint64_t)INT64_MAX ? INT64_MAX : (int64_t)v.u;
        break;
    default:
        out->is_float = 1;
        out->f = v.f;
        break;
    }
}

/* ---------------------------------------------------------------- number parsing */

static int hex_digit(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int make_integer(int neg, uint64_t mag, kval *out)
{
    if (!neg || mag == 0) {
        *out = kv_uint(mag);
        return 0;
    }
    if (mag > (uint64_t)INT64_MAX + 1u)
        return -2;
    *out = kv_int(mag == (uint64_t)INT64_MAX + 1u ? INT64_MIN : -(int64_t)mag);
    return 0;
}

int kval_parse(const char *s, kval *out)
{
    const char *p = s, *q;
    int neg = 0, mant = 0;
    uint64_t v = 0;
    char *end;
    double d;

    if (s == NULL || *s == '\0')
        return -1;
    if (*p == '+' || *p == '-') {
        neg = (*p == '-');
        p++;
    }

    if (p[0] == '0' && (p[1] == 'x' || p[1] == 'X')) {
        p += 2;
        if (*p == '\0')
            return -1;
        for (; *p; p++) {
            int dgt = hex_digit((unsigned char)*p);
            if (dgt < 0)
                return -1;
            if (v > (UINT64_MAX >> 4))
                return -2;
            v = (v << 4) | (uint64_t)dgt;
        }
        return make_integer(neg, v, out);
    }

    /* Plain decimal integer? */
    for (q = p; isdigit((unsigned char)*q); q++)
        ;
    if (q != p && *q == '\0') {
        for (q = p; *q; q++) {
            uint64_t dgt = (uint64_t)(*q - '0');
            if (v > (UINT64_MAX - dgt) / 10u)
                return -2;
            v = v * 10u + dgt;
        }
        return make_integer(neg, v, out);
    }

    /* Decimal float: digits [. digits] [e[+-]digits], at least one mantissa digit.
     * Validated by hand so strtod's extensions (inf, nan, hex floats) are not accepted. */
    for (q = p; isdigit((unsigned char)*q); q++)
        mant++;
    if (*q == '.') {
        for (q++; isdigit((unsigned char)*q); q++)
            mant++;
    }
    if (mant == 0)
        return -1;
    if (*q == 'e' || *q == 'E') {
        int ed = 0;
        q++;
        if (*q == '+' || *q == '-')
            q++;
        for (; isdigit((unsigned char)*q); q++)
            ed++;
        if (ed == 0)
            return -1;
    }
    if (*q != '\0')
        return -1;

    d = strtod(s, &end);
    if (*end != '\0')
        return -1;          /* e.g. a locale whose decimal point is not '.' */
    if (!isfinite(d))
        return -2;
    *out = kv_float(d);
    return 0;
}
