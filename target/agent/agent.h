/*
 * agent.h - internal interfaces of trace-agent (QNX target side).
 *
 * Module map
 *   main.c      start-up, configuration, signal handling, process-wide resources
 *   net.c       TCP control protocol (PROTOCOL.md section 4), one session at a time
 *   outq.c      outbound byte queue + writer thread, so no producer ever blocks on TCP
 *   jsonw.c     tiny JSON object writer for agent-side events and acks
 *   kst.c       KST v1 scenario parser
 *   kidx.c      lightweight index over KCT text (types, fields, pulses) for faults/stats
 *   registry.c  "trace/agent" channel: shim registration, ring attachment
 *   run.c       run lifecycle, ring drain thread, checker feeding, event emission
 *   spawn.c     posix_spawn of components, output capture, reaping
 *   stub.c      stub servers for services the scenario says to stand in for
 *   replay.c    deterministic replay of recorded inputs (`send` lines)
 *   trace.c     tracelogger control and TraceEvent() markers
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#ifndef TRC_AGENT_H
#define TRC_AGENT_H

#include <limits.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#include "trc_engine.h"
#include "trc_ring.h"

#define TRC_AGENT_VERSION     "0.1.0"
#define TRC_AGENT_PORT        7878
#define TRC_PROTOCOL          "trace/1"

#ifndef PATH_MAX
#define PATH_MAX 1024
#endif

/* ------------------------------------------------------------------ jsonw.c */

typedef struct {
    char  *buf;
    size_t len, cap;
    int    first;      /* no member written yet in the current object */
    int    oom;
} jbuf;

void jb_init(jbuf *j);
void jb_free(jbuf *j);
void jb_raw(jbuf *j, const char *s);
void jb_rawn(jbuf *j, const char *s, size_t n);
void jb_begin(jbuf *j);                         /* "{" */
void jb_end(jbuf *j);                           /* "}" */
void jb_key(jbuf *j, const char *key);          /* ,"key": */
void jb_str(jbuf *j, const char *s);            /* escaped JSON string */
void jb_kstr(jbuf *j, const char *key, const char *val);
void jb_kint(jbuf *j, const char *key, int64_t v);
void jb_kuint(jbuf *j, const char *key, uint64_t v);
void jb_knum(jbuf *j, const char *key, double v);
void jb_kbool(jbuf *j, const char *key, int v);
void jb_knull(jbuf *j, const char *key);
void jb_kraw(jbuf *j, const char *key, const char *raw);
void jb_hex(jbuf *j, const void *data, size_t n);  /* lowercase hex string, quoted */

/* ------------------------------------------------------------------ outq.c */

int  outq_init(void);
void outq_attach(int fd);                       /* start writing to fd                     */
void outq_detach(void);                         /* flush (bounded), stop writer            */
int  outq_put_line(const char *data, size_t len);   /* appends '\n'; -1 if dropped         */
int  outq_put_file(int fd, size_t len);         /* queue len raw bytes from fd (owned)    */
int  outq_alive(void);                          /* attached and the socket is healthy     */
uint64_t outq_dropped(void);

/* ------------------------------------------------------------------ kidx.c */

typedef struct { char name[TRC_SERVICE_MAX]; char contract[TRC_NAME_MAX]; uint32_t type_at; } kidx_service_t;
typedef struct {
    int      svc;
    char     id[TRC_NAME_MAX];
    uint16_t type;
    int      is_reply;
    int      has_reply;
    char     reply[TRC_NAME_MAX];
    uint32_t size_min, size_max;
} kidx_msg_t;
typedef struct { int svc; char msg[TRC_NAME_MAX]; char name[TRC_NAME_MAX]; int ftype; uint32_t offset; } kidx_field_t;
typedef struct { int svc; char id[TRC_NAME_MAX]; int code; } kidx_pulse_t;

typedef struct {
    kidx_service_t *svcs;   size_t nsvcs;
    kidx_msg_t     *msgs;   size_t nmsgs;
    kidx_field_t   *fields; size_t nfields;
    kidx_pulse_t   *pulses; size_t npulses;
} kct_index;

int  kidx_build(const char *text, size_t len, kct_index *out);
void kidx_free(kct_index *ix);
int  kidx_service(const kct_index *ix, const char *name);
const kidx_msg_t   *kidx_msg_by_id(const kct_index *ix, int svc, const char *id);
const kidx_field_t *kidx_field(const kct_index *ix, int svc, const char *msg, const char *field);
const kidx_pulse_t *kidx_pulse_by_id(const kct_index *ix, int svc, const char *id);
/* The 16-bit type of a message for `service`, 0 if it is too short to carry one. */
uint16_t kidx_read_type(const kct_index *ix, const char *service, const void *msg, size_t len);
/* Largest reply the contract allows for request `type` on `service`, 0 if unknown. */
size_t kidx_reply_capacity(const kct_index *ix, const char *service, uint16_t type);

/* ------------------------------------------------------------------ kst.c */

#define KST_MAX_LAUNCH   16
#define KST_MAX_ARGS     16
#define KST_MAX_STUBS    8
#define KST_MAX_FAULTS   TRC_FAULTS_MAX
#define KST_MAX_MARKS    64
#define KST_MAX_SENDS    100000
#define KST_ARG_MAX      256
#define KST_LABEL_MAX    160
#define KST_SEND_MAX     4096       /* bytes in one replayed message */

typedef struct {
    char comp[TRC_NAME_MAX];
    int  priority;                  /* -1 = inherit the agent's */
    int  observe;
    char path[PATH_MAX];
    int  nargs;
    char args[KST_MAX_ARGS][KST_ARG_MAX];
} kst_launch;

typedef struct {
    uint32_t at_ms;
    int      kind;                  /* TRC_FAULT_* */
    char     service[TRC_SERVICE_MAX];
    char     msg_id[TRC_NAME_MAX]; /* "*" = any */
    int      has_value;
    double   value;
    uint32_t count;                 /* 0 = all */
    char     field[TRC_NAME_MAX];
} kst_fault;

typedef struct { uint32_t at_ms; char label[KST_LABEL_MAX]; } kst_mark;

typedef struct {
    uint64_t       at_us;
    size_t         order;           /* position in the file (stable sort key) */
    char           service[TRC_SERVICE_MAX];
    size_t         len;
    unsigned char *payload;
} kst_send;

typedef struct {
    char       name[128];
    uint32_t   duration_ms;
    int        trace;
    kst_launch launch[KST_MAX_LAUNCH]; size_t nlaunch;
    char       stubs[KST_MAX_STUBS][TRC_SERVICE_MAX]; size_t nstubs;
    kst_fault  faults[KST_MAX_FAULTS]; size_t nfaults;
    kst_mark   marks[KST_MAX_MARKS];   size_t nmarks;
    kst_send  *sends;                  size_t nsends;
    size_t     nexpect;
} kst_scenario;

int  kst_parse(const char *text, size_t len, kst_scenario **out, char *err, size_t errlen);
void kst_free(kst_scenario *s);
const char *kst_fault_kind_name(int kind);

/* ------------------------------------------------------------------ agent state (main.c) */

typedef struct {
    /* configuration */
    int   port;
    int   drain_prio;
    int   replay_prio;
    int   verbose;
    char  shim_path[PATH_MAX];
    char  trace_dir[PATH_MAX];
    char  tracelogger[PATH_MAX];

    /* identity */
    pid_t pid;
    char  info_json[512];           /* HELLO info object */
    uint64_t start_ns;

    /* process-wide resources */
    trc_fault_table *faults;

    /* loaded configuration; changed only by the control thread, never during a run */
    pthread_mutex_t lock;
    char           *kct_text;
    size_t          kct_len;
    trc_contracts *contracts;
    kct_index       kidx;
    kst_scenario   *scenario;
} agent_t;

extern agent_t g_agent;
extern volatile int g_quit;         /* set by SIGTERM/SIGINT */

/* net.c: serve the control protocol until g_quit. */
int net_serve(int port);

void agent_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void agent_debug(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

/* ------------------------------------------------------------------ run.c */

typedef struct run run_t;

/* Validate the loaded contracts + scenario for a new run. Returns 0 and fills *out, or -1
 * with err. No side effects other than allocation. */
int  run_prepare(const char *run_id, run_t **out, char *err, size_t errlen);
/* Bring the run up (spawn, stubs, trace, drain thread) and stream events. A failure here
 * is reported in-band (log + run_end reason "error"). */
void run_launch(run_t *r);
void run_request_stop(void);
/* Block until the current run (if any) has emitted run_end, then release it. */
void run_wait(void);
int  run_is_active(void);
int  run_is_current(const char *run_id);   /* active run with this id */
/* JSON object describing agent state for STATUS (caller frees). */
char *run_status_json(void);

/* Called by registry.c for a TRC_MSG_REGISTER message. Returns 0 or an errno value. */
int  run_register(const trc_reg_msg *msg);

/* Used by spawn.c / stub.c / replay.c (all lock internally). */
void run_log(run_t *r, const char *level, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
void run_component_event(run_t *r, const char *comp, pid_t pid, const char *state,
                         int priority, int has_exit, int exit_status, int signo);
trc_ring *run_internal_ring(run_t *r);
uint64_t   run_next_corr(void);         /* corr for internal-ring producers (stubs, replay) */
uint64_t   run_t0(const run_t *r);
const char *run_id_of(const run_t *r);
volatile int *run_stop_flag(run_t *r);

/* ------------------------------------------------------------------ registry.c */

int registry_start(void);           /* name_attach TRC_AGENT_SERVICE + thread */
void registry_stop(void);

/* ------------------------------------------------------------------ spawn.c */

typedef struct {
    char   comp[TRC_NAME_MAX];
    pid_t  pid;
    int    priority;
    int    observe;
    int    alive;
    int    out_fd, err_fd;          /* read ends of stdout/stderr pipes, -1 when closed */
} spawn_child;

int  spawn_component(run_t *r, const kst_launch *l, spawn_child *c, char *err, size_t errlen);
int  spawn_reap(run_t *r, spawn_child *kids, size_t n);            /* WNOHANG; returns #alive */
void spawn_terminate(run_t *r, spawn_child *kids, size_t n, int grace_ms);
int  spawn_output_start(run_t *r, spawn_child *kids, size_t n);
void spawn_output_stop(void);

/* ------------------------------------------------------------------ stub.c */

int  stub_start(run_t *r, const trc_contracts *c, const char *service, char *err, size_t errlen);
void stub_stop_all(void);              /* stops threads; names stay known until stub_reset */
void stub_reset(void);
int  stub_is_stubbed(const char *service);

/* ------------------------------------------------------------------ replay.c */

int  replay_start(run_t *r, const kst_scenario *sc, int prio);
void replay_stop(void);

/* ------------------------------------------------------------------ trace.c */

#define TRC_TRACE_CODE_RUN        (_NTO_TRACE_USERFIRST + 900)
#define TRC_TRACE_CODE_MARK       (_NTO_TRACE_USERFIRST + 901)
#define TRC_TRACE_CODE_FAULT      (_NTO_TRACE_USERFIRST + 902)
#define TRC_TRACE_CODE_VIOLATION  (_NTO_TRACE_USERFIRST + 903)

int  trace_start(const char *run_id, uint32_t duration_ms, char *path, size_t pathlen,
                 char *err, size_t errlen);
long trace_stop(void);              /* returns .kev size in bytes, or -1 */
void trace_marker(int code, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
int  trace_path_for(const char *run_id, char *path, size_t pathlen);

/* ------------------------------------------------------------------ util */

int  agent_valid_run_id(const char *s);
/* KCT/KST lexing (kst.c): split one line in place on spaces/tabs, dropping a '#'
 * comment. Returns the number of tokens (at most max). */
int  trc_tokenize(char *line, char **tok, int max);
/* Parse a KCT/KST number: decimal, 0x hex, or floating point. Returns 0 on success. */
int  trc_parse_number(const char *s, double *out);
int  trc_parse_u64(const char *s, uint64_t *out);
void agent_strlcpy(char *dst, const char *src, size_t cap);   /* engine has its own, internal */

#endif /* TRC_AGENT_H */
