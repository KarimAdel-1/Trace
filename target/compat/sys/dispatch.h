/*
 * NOT A QNX HEADER. Host syntax-check stub only - see target/compat/README.md.
 * Prototypes follow the QNX SDP 8.0 C Library Reference; constant values are placeholders.
 */
#ifndef KEEL_COMPAT_SYS_DISPATCH_H
#define KEEL_COMPAT_SYS_DISPATCH_H

#include <sys/neutrino.h>

typedef struct _dispatch dispatch_t;

typedef struct _name_attach {
    dispatch_t *dpp;
    int         chid;
    int         mntid;
    int         zero[2];
} name_attach_t;

#define NAME_FLAG_ATTACH_GLOBAL  0x00000002
#define NAME_FLAG_DETACH_SAVEDPP 0x00000001

extern name_attach_t *name_attach(dispatch_t *dpp, const char *path, unsigned flags);
extern int name_detach(name_attach_t *attach, unsigned flags);
extern int name_open(const char *name, int flags);
extern int name_close(int coid);

#endif
