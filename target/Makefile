# Trace target build (QNX SDP 8.0).
#
#   make                       build x86_64 and aarch64le into build/<arch>/
#   make build-x86_64          one architecture (or build-aarch64le)
#   make install TARGET=root@10.0.2.15:/tmp/trace [INSTALL_ARCH=aarch64le]
#   make host-test             engine unit tests on the host (zig cc, no QNX needed)
#   make syntax-check          QNX sources against target/compat stubs (zig cc, no QNX needed)
#   make clean
#
# Products per architecture:
#   trace-agent  libtrace-shim.so  radar  fusion  brake_ctrl  cpu_hog
#
# Run from this directory (or `make -C target`) inside a QNX SDP environment:
#   Linux:   source ~/qnx800/qnxsdp-env.sh
#   Windows: C:\Users\<you>\qnx800\qnxsdp-env.bat
#
# SPDX-License-Identifier: Apache-2.0

TOP    := .
ARCHES ?= x86_64 aarch64le

include $(TOP)/common.mk

.PHONY: all clean install host-test syntax-check help
.DEFAULT_GOAL := all

all: $(addprefix build-,$(ARCHES))

$(foreach a,$(ARCHES),$(eval $(call ARCH_RULES,$(a))))

# ------------------------------------------------------------------ deployment

TARGET       ?=
INSTALL_ARCH ?= x86_64
SCP          ?= scp
SSH          ?= ssh
TARGET_HOST   = $(firstword $(subst :, ,$(TARGET)))
TARGET_DIR    = $(word 2,$(subst :, ,$(TARGET)))

install: build-$(INSTALL_ARCH)
	$(if $(TARGET_DIR),,$(error usage: make install TARGET=user@host:/tmp/trace [INSTALL_ARCH=x86_64|aarch64le]))
	$(SSH) $(TARGET_HOST) "mkdir -p $(TARGET_DIR)"
	$(SCP) $(PRODUCTS_$(INSTALL_ARCH)) $(TARGET)/
	$(SSH) $(TARGET_HOST) "chmod 755 $(addprefix $(TARGET_DIR)/,trace-agent $(DEMO_PROGS))"

# ------------------------------------------------------------------ host-side checks

ifeq ($(OS),Windows_NT)
POWERSHELL ?= powershell
else
POWERSHELL ?= pwsh
endif

host-test:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File $(TOP)/engine/host_test.ps1

syntax-check:
	$(POWERSHELL) -NoProfile -ExecutionPolicy Bypass -File $(TOP)/syntax_check.ps1

clean:
	$(RM_RF) $(BUILD_DIR)

help:
	@echo "targets: all build-x86_64 build-aarch64le install host-test syntax-check clean"
