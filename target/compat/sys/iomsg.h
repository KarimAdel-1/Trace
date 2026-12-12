/*
 * NOT A QNX HEADER. Host syntax-check stub only - see target/compat/README.md.
 * Only the message-type range constants Trace uses.
 */
#ifndef TRC_COMPAT_SYS_IOMSG_H
#define TRC_COMPAT_SYS_IOMSG_H

#include <stdint.h>

#define _IO_BASE     0x100
#define _IO_CONNECT  0x100
#define _IO_MAX      0x1FF

struct _io_hdr_min {   /* every QNX message starts with a uint16_t type */
    uint16_t type;
    uint16_t subtype;
};

#endif
