/*
 * demo_msgs.h - wire formats of the fictional brake-by-wire demo system
 * (docs/ARCHITECTURE.md section 5). FOR DEMONSTRATION ONLY - not a real brake system.
 *
 * Every message is little-endian, packed, and starts with a uint16_t type. User types are
 * >= 0x1000, well clear of the QNX _IO_* range (_IO_BASE 0x100 .. _IO_MAX 0x1FF), so a
 * server can tell its own messages from resource-manager traffic such as _IO_CONNECT.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef KEEL_DEMO_MSGS_H
#define KEEL_DEMO_MSGS_H

#include <stdint.h>

#define DEMO_FUSION_SERVICE      "keel_demo/fusion"
#define DEMO_BRAKE_SERVICE       "keel_demo/brake_ctrl"

/* Message types */
#define RADAR_FRAME_TYPE         0x1001u
#define RADAR_ACK_TYPE           0x1081u
#define BRAKE_INIT_TYPE          0x2000u
#define BRAKE_REQ_TYPE           0x2001u
#define BRAKE_ACK_TYPE           0x2081u

/* Pulses */
#define SENSOR_TICK_CODE         1          /* _PULSE_CODE_MINAVAIL + 1 */
#define SENSOR_TICK_PERIOD_US    10000u

/* Protocol constants */
#define BRAKE_PROTOCOL_VERSION   1u
#define BRAKE_STATUS_OK          0u
#define BRAKE_STATUS_REJECTED    1u         /* not armed, or out-of-range request */
#define BRAKE_FLAG_EMERGENCY     0x0001u
#define BRAKE_DECEL_MAX_MPS2     9.81f      /* contract: decel_mps2 in [0, 9.81]  */
#define BRAKE_REQ_DEADLINE_US    5000u      /* contract: BRAKE_ACK within 5 ms     */

#if defined(__GNUC__) || defined(__clang__)
#define DEMO_PACKED __attribute__((packed))
#else
#error "demo_msgs.h needs a compiler that supports __attribute__((packed))"
#endif

/* 0:u16 type, 2:u16 pad, 4:u32 seq, 8:f32 range_m, 12:f32 closing_mps -> RADAR_ACK <= 2 ms */
typedef struct DEMO_PACKED {
    uint16_t type;
    uint16_t pad;
    uint32_t seq;
    float    range_m;
    float    closing_mps;
} radar_frame_t;

/* 0:u16 type, 2:u16 status, 4:u32 seq */
typedef struct DEMO_PACKED {
    uint16_t type;
    uint16_t status;
    uint32_t seq;
} radar_ack_t;

/* 0:u16 type, 2:u16 version (eq 1) -> BRAKE_ACK <= 5 ms */
typedef struct DEMO_PACKED {
    uint16_t type;
    uint16_t version;
} brake_init_t;

/* 0:u16 type, 2:u16 flags, 4:u32 seq (monotonic), 8:f32 decel_mps2 [0, 9.81],
 * 12:u32 deadline_us -> BRAKE_ACK <= 5 ms, sender priority >= 15 */
typedef struct DEMO_PACKED {
    uint16_t type;
    uint16_t flags;
    uint32_t seq;
    float    decel_mps2;
    uint32_t deadline_us;
} brake_req_t;

/* 0:u16 type, 2:u16 status (oneof 0,1), 4:u32 seq */
typedef struct DEMO_PACKED {
    uint16_t type;
    uint16_t status;
    uint32_t seq;
} brake_ack_t;

/* Any message: peek at the type first. */
typedef union {
    uint16_t      type;
    radar_frame_t radar_frame;
    brake_init_t  brake_init;
    brake_req_t   brake_req;
} demo_msg_t;

_Static_assert(sizeof(radar_frame_t) == 16, "RADAR_FRAME is 16 bytes");
_Static_assert(sizeof(radar_ack_t) == 8, "RADAR_ACK is 8 bytes");
_Static_assert(sizeof(brake_init_t) == 4, "BRAKE_INIT is 4 bytes");
_Static_assert(sizeof(brake_req_t) == 16, "BRAKE_REQ is 16 bytes");
_Static_assert(sizeof(brake_ack_t) == 8, "BRAKE_ACK is 8 bytes");
_Static_assert(sizeof(float) == 4, "f32 fields need a 32-bit float");

#endif /* KEEL_DEMO_MSGS_H */
