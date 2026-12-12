# common.mk - shared settings and per-architecture rules for the Trace target build.
#
# Included by target/Makefile. Works with the GNU make shipped in QNX SDP 8.0 on Linux
# (source qnxsdp-env.sh) and Windows (run qnxsdp-env.bat); both put qcc, make and the
# small POSIX tool set (mkdir, rm, scp/ssh if installed) on PATH.
#
# SPDX-License-Identifier: Apache-2.0

TOP        ?= .
BUILD_DIR  ?= $(TOP)/build
QCC        ?= qcc
MKDIR_P    ?= mkdir -p
RM_RF      ?= rm -rf

# qcc compiler variants
QCC_VARIANT_x86_64    := gcc_ntox86_64
QCC_VARIANT_aarch64le := gcc_ntoaarch64le
# Binutils archivers shipped with SDP 8.0 (host/<os>/x86_64/usr/bin).
AR_PREFIX_x86_64      ?= ntox86_64-
AR_PREFIX_aarch64le   ?= ntoaarch64-
RM_F       ?= rm -f

CSTD       ?= -std=gnu11
OPT        ?= -O2 -g
# -Wno-format-truncation: every snprintf into the engine's fixed-size event strings is
# deliberately bounded (human messages are truncated, never overflowed); gcc's estimate of
# worst-case %s lengths would otherwise flag each of them.
WARN       ?= -Wall -Wextra -Wno-unused-parameter -Wno-format-truncation
DEFS       ?= -D_QNX_SOURCE
INCLUDES   := -I$(TOP)/engine/include -I$(TOP)/common
# Header dependencies via the preprocessor (-MT: the .d must name the object with its directory); -Wp is documented qcc pass-through. Set DEPFLAGS= to disable.
DEPFLAGS   ?= -Wp,-MMD,$(@:.o=.d),-MT,$@
CFLAGS_ALL  = $(CSTD) $(OPT) $(WARN) $(DEFS) $(INCLUDES) $(DEPFLAGS) $(EXTRA_CFLAGS)

AGENT_LIBS ?= -lsocket -lm
DEMO_PROGS := radar fusion brake_ctrl cpu_hog

ENGINE_SRCS := $(notdir $(wildcard $(TOP)/engine/src/*.c))
AGENT_SRCS  := $(notdir $(wildcard $(TOP)/agent/*.c))
SHIM_SRCS   := $(notdir $(wildcard $(TOP)/shim/*.c))

# ARCH_RULES(arch): objects under build/<arch>/obj, products under build/<arch>/.
define ARCH_RULES
OUT_$(1)    := $(BUILD_DIR)/$(1)
OBJ_$(1)    := $(BUILD_DIR)/$(1)/obj
CC_$(1)     := $(QCC) -V$(QCC_VARIANT_$(1))
AR_$(1)     := $(AR_PREFIX_$(1))ar

ENGINE_OBJS_$(1) := $$(addprefix $$(OBJ_$(1))/engine/,$(ENGINE_SRCS:.c=.o))
AGENT_OBJS_$(1)  := $$(addprefix $$(OBJ_$(1))/agent/,$(AGENT_SRCS:.c=.o))
SHIM_OBJS_$(1)   := $$(addprefix $$(OBJ_$(1))/shim/,$(SHIM_SRCS:.c=.o))
PROBE_OBJS_$(1)  := $$(addprefix $$(OBJ_$(1))/probe/,$(SHIM_SRCS:.c=.o))
PRODUCTS_$(1)    := $$(OUT_$(1))/trace-agent $$(OUT_$(1))/libtrace-shim.so \
                    $$(OUT_$(1))/libtrace-probe.a \
                    $$(addprefix $$(OUT_$(1))/,$(DEMO_PROGS))

.PHONY: build-$(1)
build-$(1): $$(PRODUCTS_$(1))

$$(OBJ_$(1))/engine/%.o: $(TOP)/engine/src/%.c
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) $$(CFLAGS_ALL) -c $$< -o $$@

$$(OBJ_$(1))/agent/%.o: $(TOP)/agent/%.c
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) $$(CFLAGS_ALL) -c $$< -o $$@

# The shim is position-independent and exports only the interposed QNX symbols.
$$(OBJ_$(1))/shim/%.o: $(TOP)/shim/%.c
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) $$(CFLAGS_ALL) -fPIC -fvisibility=hidden -c $$< -o $$@

# The same source built as trc_probe_* functions for statically linked components
# (see shim/trc_probe.h).
$$(OBJ_$(1))/probe/%.o: $(TOP)/shim/%.c
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) $$(CFLAGS_ALL) -DTRC_PROBE_STATIC -c $$< -o $$@

$$(OBJ_$(1))/demo/%.o: $(TOP)/demo/%.c
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) $$(CFLAGS_ALL) -c $$< -o $$@

$$(OUT_$(1))/trace-agent: $$(AGENT_OBJS_$(1)) $$(ENGINE_OBJS_$(1))
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) -o $$@ $$^ $(AGENT_LIBS)

$$(OUT_$(1))/libtrace-shim.so: $$(SHIM_OBJS_$(1))
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) -shared -Wl,-soname,libtrace-shim.so -o $$@ $$^

$$(OUT_$(1))/libtrace-probe.a: $$(PROBE_OBJS_$(1))
	@$(MKDIR_P) $$(@D)
	$(RM_F) $$@
	$$(AR_$(1)) rcs $$@ $$^

$$(addprefix $$(OUT_$(1))/,$(DEMO_PROGS)): $$(OUT_$(1))/%: $$(OBJ_$(1))/demo/%.o
	@$(MKDIR_P) $$(@D)
	$$(CC_$(1)) -o $$@ $$^

-include $$(ENGINE_OBJS_$(1):.o=.d) $$(AGENT_OBJS_$(1):.o=.d) $$(SHIM_OBJS_$(1):.o=.d) $$(PROBE_OBJS_$(1):.o=.d) \
         $$(addprefix $$(OBJ_$(1))/demo/,$(DEMO_PROGS:=.d))
endef
