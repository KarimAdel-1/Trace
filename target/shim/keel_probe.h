/*
 * keel_probe.h - explicit Keel observation for components LD_PRELOAD cannot reach.
 *
 * A statically linked QNX binary resolves MsgSend() & co. at link time, so
 * libkeel-shim.so can never interpose it. Such a component can still be observed by
 * compiling it with this header and linking libkeel-probe.a (the same code as the shim,
 * built with -DKEEL_PROBE_STATIC):
 *
 *     qcc -Vgcc_ntoaarch64le -static -include keel_probe.h -I<keel>/target/shim \
 *         -I<keel>/target/common -I<keel>/target/engine/include \
 *         my_component.c <keel>/target/build/aarch64le/libkeel-probe.a -o my_component
 *
 * (or #include "keel_probe.h" after the system headers in each file that does IPC).
 *
 * Behaviour is identical to the shim: inactive and pass-through unless keel-agent
 * launched the process (it sets KEEL_COMP) and accepts its registration. Without an agent
 * the overhead is one branch per call.
 *
 * The redirections are function-like macros, so struct members or designated
 * initialisers that happen to be named e.g. `close` are left alone. Taking the address of
 * a function (&MsgSend) is not redirected; call through the name instead.
 *
 * Define KEEL_PROBE_NO_REDIRECT to get the prototypes only and call keel_probe_*()
 * explicitly.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef KEEL_PROBE_H
#define KEEL_PROBE_H

#include <stddef.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#ifdef __cplusplus
extern "C" {
#endif

long keel_probe_MsgSend(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long keel_probe_MsgSend_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long keel_probe_MsgSendnc(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long keel_probe_MsgSendnc_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long keel_probe_MsgSendv(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendv_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendvnc(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendvnc_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendsv(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendsv_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendsvnc(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendsvnc_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long keel_probe_MsgSendvs(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long keel_probe_MsgSendvs_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long keel_probe_MsgSendvsnc(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long keel_probe_MsgSendvsnc_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
int  keel_probe_MsgSendPulse(int coid, int priority, int code, long value);
int  keel_probe_MsgSendPulse_r(int coid, int priority, int code, long value);
rcvid_t keel_probe_MsgReceive(int chid, void *msg, size_t bytes, struct _msg_info *info);
rcvid_t keel_probe_MsgReceive_r(int chid, void *msg, size_t bytes, struct _msg_info *info);
rcvid_t keel_probe_MsgReceivev(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
rcvid_t keel_probe_MsgReceivev_r(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
int  keel_probe_MsgReceivePulse(int chid, void *pulse, size_t bytes, struct _msg_info *info);
int  keel_probe_MsgReceivePulse_r(int chid, void *pulse, size_t bytes, struct _msg_info *info);
int  keel_probe_MsgReply(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int  keel_probe_MsgReply_r(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int  keel_probe_MsgReplyv(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
int  keel_probe_MsgReplyv_r(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
int  keel_probe_MsgError(rcvid_t rcvid, int error);
int  keel_probe_MsgError_r(rcvid_t rcvid, int error);
name_attach_t *keel_probe_name_attach(dispatch_t *dpp, const char *path, unsigned flags);
int  keel_probe_name_detach(name_attach_t *attach, unsigned flags);
int  keel_probe_name_open(const char *name, int flags);
int  keel_probe_name_close(int coid);
int  keel_probe_ConnectDetach(int coid);
int  keel_probe_close(int fd);

#ifndef KEEL_PROBE_NO_REDIRECT
#define MsgSend(...)            keel_probe_MsgSend(__VA_ARGS__)
#define MsgSend_r(...)          keel_probe_MsgSend_r(__VA_ARGS__)
#define MsgSendnc(...)          keel_probe_MsgSendnc(__VA_ARGS__)
#define MsgSendnc_r(...)        keel_probe_MsgSendnc_r(__VA_ARGS__)
#define MsgSendv(...)           keel_probe_MsgSendv(__VA_ARGS__)
#define MsgSendv_r(...)         keel_probe_MsgSendv_r(__VA_ARGS__)
#define MsgSendvnc(...)         keel_probe_MsgSendvnc(__VA_ARGS__)
#define MsgSendvnc_r(...)       keel_probe_MsgSendvnc_r(__VA_ARGS__)
#define MsgSendsv(...)          keel_probe_MsgSendsv(__VA_ARGS__)
#define MsgSendsv_r(...)        keel_probe_MsgSendsv_r(__VA_ARGS__)
#define MsgSendsvnc(...)        keel_probe_MsgSendsvnc(__VA_ARGS__)
#define MsgSendsvnc_r(...)      keel_probe_MsgSendsvnc_r(__VA_ARGS__)
#define MsgSendvs(...)          keel_probe_MsgSendvs(__VA_ARGS__)
#define MsgSendvs_r(...)        keel_probe_MsgSendvs_r(__VA_ARGS__)
#define MsgSendvsnc(...)        keel_probe_MsgSendvsnc(__VA_ARGS__)
#define MsgSendvsnc_r(...)      keel_probe_MsgSendvsnc_r(__VA_ARGS__)
#define MsgSendPulse(...)       keel_probe_MsgSendPulse(__VA_ARGS__)
#define MsgSendPulse_r(...)     keel_probe_MsgSendPulse_r(__VA_ARGS__)
#define MsgReceive(...)         keel_probe_MsgReceive(__VA_ARGS__)
#define MsgReceive_r(...)       keel_probe_MsgReceive_r(__VA_ARGS__)
#define MsgReceivev(...)        keel_probe_MsgReceivev(__VA_ARGS__)
#define MsgReceivev_r(...)      keel_probe_MsgReceivev_r(__VA_ARGS__)
#define MsgReceivePulse(...)    keel_probe_MsgReceivePulse(__VA_ARGS__)
#define MsgReceivePulse_r(...)  keel_probe_MsgReceivePulse_r(__VA_ARGS__)
#define MsgReply(...)           keel_probe_MsgReply(__VA_ARGS__)
#define MsgReply_r(...)         keel_probe_MsgReply_r(__VA_ARGS__)
#define MsgReplyv(...)          keel_probe_MsgReplyv(__VA_ARGS__)
#define MsgReplyv_r(...)        keel_probe_MsgReplyv_r(__VA_ARGS__)
#define MsgError(...)           keel_probe_MsgError(__VA_ARGS__)
#define MsgError_r(...)         keel_probe_MsgError_r(__VA_ARGS__)
#define name_attach(...)        keel_probe_name_attach(__VA_ARGS__)
#define name_detach(...)        keel_probe_name_detach(__VA_ARGS__)
#define name_open(...)          keel_probe_name_open(__VA_ARGS__)
#define name_close(...)         keel_probe_name_close(__VA_ARGS__)
#define ConnectDetach(...)      keel_probe_ConnectDetach(__VA_ARGS__)
#define close(...)              keel_probe_close(__VA_ARGS__)
#endif

#ifdef __cplusplus
}
#endif
#endif /* KEEL_PROBE_H */
