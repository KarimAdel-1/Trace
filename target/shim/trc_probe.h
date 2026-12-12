/*
 * trc_probe.h - explicit Trace observation for components LD_PRELOAD cannot reach.
 *
 * A statically linked QNX binary resolves MsgSend() & co. at link time, so
 * libtrace-shim.so can never interpose it. Such a component can still be observed by
 * compiling it with this header and linking libtrace-probe.a (the same code as the shim,
 * built with -DTRC_PROBE_STATIC):
 *
 *     qcc -Vgcc_ntoaarch64le -static -include trc_probe.h -I<trace>/target/shim \
 *         -I<trace>/target/common -I<trace>/target/engine/include \
 *         my_component.c <trace>/target/build/aarch64le/libtrace-probe.a -o my_component
 *
 * (or #include "trc_probe.h" after the system headers in each file that does IPC).
 *
 * Behaviour is identical to the shim: inactive and pass-through unless trace-agent
 * launched the process (it sets TRACE_COMP) and accepts its registration. Without an agent
 * the overhead is one branch per call.
 *
 * The redirections are function-like macros, so struct members or designated
 * initialisers that happen to be named e.g. `close` are left alone. Taking the address of
 * a function (&MsgSend) is not redirected; call through the name instead.
 *
 * Define TRC_PROBE_NO_REDIRECT to get the prototypes only and call trc_probe_*()
 * explicitly.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef TRC_PROBE_H
#define TRC_PROBE_H

#include <stddef.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#ifdef __cplusplus
extern "C" {
#endif

long trc_probe_MsgSend(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long trc_probe_MsgSend_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long trc_probe_MsgSendnc(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long trc_probe_MsgSendnc_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
long trc_probe_MsgSendv(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendv_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendvnc(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendvnc_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendsv(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendsv_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendsvnc(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendsvnc_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
long trc_probe_MsgSendvs(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long trc_probe_MsgSendvs_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long trc_probe_MsgSendvsnc(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
long trc_probe_MsgSendvsnc_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
int  trc_probe_MsgSendPulse(int coid, int priority, int code, long value);
int  trc_probe_MsgSendPulse_r(int coid, int priority, int code, long value);
rcvid_t trc_probe_MsgReceive(int chid, void *msg, size_t bytes, struct _msg_info *info);
rcvid_t trc_probe_MsgReceive_r(int chid, void *msg, size_t bytes, struct _msg_info *info);
rcvid_t trc_probe_MsgReceivev(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
rcvid_t trc_probe_MsgReceivev_r(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
int  trc_probe_MsgReceivePulse(int chid, void *pulse, size_t bytes, struct _msg_info *info);
int  trc_probe_MsgReceivePulse_r(int chid, void *pulse, size_t bytes, struct _msg_info *info);
int  trc_probe_MsgReply(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int  trc_probe_MsgReply_r(rcvid_t rcvid, long status, const void *msg, size_t bytes);
int  trc_probe_MsgReplyv(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
int  trc_probe_MsgReplyv_r(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
int  trc_probe_MsgError(rcvid_t rcvid, int error);
int  trc_probe_MsgError_r(rcvid_t rcvid, int error);
name_attach_t *trc_probe_name_attach(dispatch_t *dpp, const char *path, unsigned flags);
int  trc_probe_name_detach(name_attach_t *attach, unsigned flags);
int  trc_probe_name_open(const char *name, int flags);
int  trc_probe_name_close(int coid);
int  trc_probe_ConnectDetach(int coid);
int  trc_probe_close(int fd);

#ifndef TRC_PROBE_NO_REDIRECT
#define MsgSend(...)            trc_probe_MsgSend(__VA_ARGS__)
#define MsgSend_r(...)          trc_probe_MsgSend_r(__VA_ARGS__)
#define MsgSendnc(...)          trc_probe_MsgSendnc(__VA_ARGS__)
#define MsgSendnc_r(...)        trc_probe_MsgSendnc_r(__VA_ARGS__)
#define MsgSendv(...)           trc_probe_MsgSendv(__VA_ARGS__)
#define MsgSendv_r(...)         trc_probe_MsgSendv_r(__VA_ARGS__)
#define MsgSendvnc(...)         trc_probe_MsgSendvnc(__VA_ARGS__)
#define MsgSendvnc_r(...)       trc_probe_MsgSendvnc_r(__VA_ARGS__)
#define MsgSendsv(...)          trc_probe_MsgSendsv(__VA_ARGS__)
#define MsgSendsv_r(...)        trc_probe_MsgSendsv_r(__VA_ARGS__)
#define MsgSendsvnc(...)        trc_probe_MsgSendsvnc(__VA_ARGS__)
#define MsgSendsvnc_r(...)      trc_probe_MsgSendsvnc_r(__VA_ARGS__)
#define MsgSendvs(...)          trc_probe_MsgSendvs(__VA_ARGS__)
#define MsgSendvs_r(...)        trc_probe_MsgSendvs_r(__VA_ARGS__)
#define MsgSendvsnc(...)        trc_probe_MsgSendvsnc(__VA_ARGS__)
#define MsgSendvsnc_r(...)      trc_probe_MsgSendvsnc_r(__VA_ARGS__)
#define MsgSendPulse(...)       trc_probe_MsgSendPulse(__VA_ARGS__)
#define MsgSendPulse_r(...)     trc_probe_MsgSendPulse_r(__VA_ARGS__)
#define MsgReceive(...)         trc_probe_MsgReceive(__VA_ARGS__)
#define MsgReceive_r(...)       trc_probe_MsgReceive_r(__VA_ARGS__)
#define MsgReceivev(...)        trc_probe_MsgReceivev(__VA_ARGS__)
#define MsgReceivev_r(...)      trc_probe_MsgReceivev_r(__VA_ARGS__)
#define MsgReceivePulse(...)    trc_probe_MsgReceivePulse(__VA_ARGS__)
#define MsgReceivePulse_r(...)  trc_probe_MsgReceivePulse_r(__VA_ARGS__)
#define MsgReply(...)           trc_probe_MsgReply(__VA_ARGS__)
#define MsgReply_r(...)         trc_probe_MsgReply_r(__VA_ARGS__)
#define MsgReplyv(...)          trc_probe_MsgReplyv(__VA_ARGS__)
#define MsgReplyv_r(...)        trc_probe_MsgReplyv_r(__VA_ARGS__)
#define MsgError(...)           trc_probe_MsgError(__VA_ARGS__)
#define MsgError_r(...)         trc_probe_MsgError_r(__VA_ARGS__)
#define name_attach(...)        trc_probe_name_attach(__VA_ARGS__)
#define name_detach(...)        trc_probe_name_detach(__VA_ARGS__)
#define name_open(...)          trc_probe_name_open(__VA_ARGS__)
#define name_close(...)         trc_probe_name_close(__VA_ARGS__)
#define ConnectDetach(...)      trc_probe_ConnectDetach(__VA_ARGS__)
#define close(...)              trc_probe_close(__VA_ARGS__)
#endif

#ifdef __cplusplus
}
#endif
#endif /* TRC_PROBE_H */
