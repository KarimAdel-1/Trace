/*
 * NOT A QNX HEADER. Host syntax-check stub only - see target/compat/README.md.
 * Prototypes follow the QNX SDP 8.0 C Library Reference; constant values are placeholders.
 */
#ifndef KEEL_COMPAT_SYS_NEUTRINO_H
#define KEEL_COMPAT_SYS_NEUTRINO_H

#include <stddef.h>
#include <stdint.h>
#include <signal.h>
#include <time.h>
#include <sys/types.h>
#include <sys/uio.h>

#define KEEL_COMPAT_SYNTAX_ONLY 1

/* QNX's <errno.h> defines EOK (0); musl does not. */
#ifndef EOK
#define EOK 0
#endif

typedef struct iovec iov_t;
typedef long rcvid_t;

#define SETIOV(_iov, _addr, _len) \
    ((_iov)->iov_base = (void *)(_addr), (_iov)->iov_len = (size_t)(_len))
#define GETIOVBASE(_iov) ((_iov)->iov_base)
#define GETIOVLEN(_iov)  ((_iov)->iov_len)

/* Pulse codes */
#define _PULSE_CODE_MINAVAIL     0
#define _PULSE_CODE_MAXAVAIL     127
#define _PULSE_CODE_UNBLOCK      (-32)
#define _PULSE_CODE_DISCONNECT   (-33)
#define _PULSE_CODE_COIDDEATH    (-34)
#define _PULSE_CODE_THREADDEATH  (-35)

/* ConnectAttach() flags / index */
#define _NTO_SIDE_CHANNEL        0x40000000
#define _NTO_COF_CLOEXEC         0x0001

/* ChannelCreate() flags */
#define _NTO_CHF_FIXED_PRIORITY  0x0001
#define _NTO_CHF_UNBLOCK         0x0002
#define _NTO_CHF_DISCONNECT      0x0008
#define _NTO_CHF_PRIVATE         0x0100

/* Thread states used by TimerTimeout() */
#define STATE_RECEIVE            5
#define STATE_SEND               6
#define STATE_REPLY              7
#define _NTO_TIMEOUT_RECEIVE     (1 << STATE_RECEIVE)
#define _NTO_TIMEOUT_SEND        (1 << STATE_SEND)
#define _NTO_TIMEOUT_REPLY       (1 << STATE_REPLY)

struct _pulse {
    uint16_t     type;
    uint16_t     subtype;
    int8_t       code;
    uint8_t      zero[3];
    union sigval value;
    int32_t      scoid;
};

/* SDP 8.0: struct _msg_info is #defined to _msg_info64 on 64-bit targets. There is no
 * nd/srcnd any more (Qnet is gone), and priority/flags are int16_t. _server_info is an
 * alias of the same structure. Layout copied from the 8.0 _msg_info reference page. */
struct _msg_info64 {
    uint32_t reserved[2];
    pid_t    pid;
    int32_t  tid;
    int32_t  chid;
    int32_t  scoid;
    int32_t  coid;
    int16_t  priority;
    int16_t  flags;
    int64_t  msglen;
    int64_t  srcmsglen;
    int64_t  dstmsglen;
    uint32_t type_id;
    uint32_t reserved2;
};
#define _msg_info    _msg_info64
#define _server_info _msg_info64

struct _cred_info {
    uid_t ruid, euid, suid;
    gid_t rgid, egid, sgid;
    uint32_t ngroups;
    gid_t grouplist[8];
};

struct _client_info {
    uint32_t          nd;
    pid_t             pid;
    pid_t             sid;
    uint32_t          flags;
    struct _cred_info cred;
};

/* Channels and connections */
extern int ChannelCreate(unsigned flags);
extern int ChannelDestroy(int chid);
extern int ConnectAttach(uint32_t reserved, pid_t pid, int chid, unsigned index, int flags);
extern int ConnectDetach(int coid);
extern int ConnectServerInfo(pid_t pid, int coid, struct _server_info *info);
extern int ConnectClientInfo(int scoid, struct _client_info *info, int ngroups);

/* Sending */
extern long MsgSend(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
extern long MsgSend_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
extern long MsgSendnc(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
extern long MsgSendnc_r(int coid, const void *smsg, size_t sbytes, void *rmsg, size_t rbytes);
extern long MsgSendv(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
extern long MsgSendv_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
extern long MsgSendvnc(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
extern long MsgSendvnc_r(int coid, const iov_t *siov, size_t sparts, const iov_t *riov, size_t rparts);
extern long MsgSendsv(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
extern long MsgSendsv_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
extern long MsgSendsvnc(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
extern long MsgSendsvnc_r(int coid, const void *smsg, size_t sbytes, const iov_t *riov, size_t rparts);
extern long MsgSendvs(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
extern long MsgSendvs_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
extern long MsgSendvsnc(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
extern long MsgSendvsnc_r(int coid, const iov_t *siov, size_t sparts, void *rmsg, size_t rbytes);
/* SDP 8.0: the pulse value is long (it was int before 7.1). */
extern int  MsgSendPulse(int coid, int priority, int code, long value);
extern int  MsgSendPulse_r(int coid, int priority, int code, long value);

/* Receiving and replying */
extern rcvid_t MsgReceive(int chid, void *msg, size_t bytes, struct _msg_info *info);
extern rcvid_t MsgReceive_r(int chid, void *msg, size_t bytes, struct _msg_info *info);
extern rcvid_t MsgReceivev(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
extern rcvid_t MsgReceivev_r(int chid, const iov_t *riov, size_t rparts, struct _msg_info *info);
extern int MsgReceivePulse(int chid, void *pulse, size_t bytes, struct _msg_info *info);
extern int MsgReceivePulse_r(int chid, void *pulse, size_t bytes, struct _msg_info *info);
extern int MsgReply(rcvid_t rcvid, long status, const void *msg, size_t bytes);
extern int MsgReply_r(rcvid_t rcvid, long status, const void *msg, size_t bytes);
extern int MsgReplyv(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
extern int MsgReplyv_r(rcvid_t rcvid, long status, const iov_t *riov, size_t rparts);
extern int MsgError(rcvid_t rcvid, int error);
extern int MsgError_r(rcvid_t rcvid, int error);
extern int MsgInfo(rcvid_t rcvid, struct _msg_info *info);
extern int MsgInfo_r(rcvid_t rcvid, struct _msg_info *info);

/* Timeouts */
extern int TimerTimeout(clockid_t id, uint32_t flags, const struct sigevent *notify,
                        const uint64_t *ntime, uint64_t *otime);

#endif
