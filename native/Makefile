PROTO_DIR := /usr/share/wayland-protocols/staging
TOPLEVEL_XML := $(PROTO_DIR)/ext-foreign-toplevel-list/ext-foreign-toplevel-list-v1.xml
SRC_XML := $(PROTO_DIR)/ext-image-capture-source/ext-image-capture-source-v1.xml
COPY_XML := $(PROTO_DIR)/ext-image-copy-capture/ext-image-copy-capture-v1.xml
GEN_DIR := gen
GEN_HDR := \
	$(GEN_DIR)/ext-foreign-toplevel-list-v1-client-protocol.h \
	$(GEN_DIR)/ext-image-capture-source-v1-client-protocol.h \
	$(GEN_DIR)/ext-image-copy-capture-v1-client-protocol.h
GEN_SRC := \
	$(GEN_DIR)/ext-foreign-toplevel-list-v1-protocol.c \
	$(GEN_DIR)/ext-image-capture-source-v1-protocol.c \
	$(GEN_DIR)/ext-image-copy-capture-v1-protocol.c
CFLAGS := -O2 -Wall -Wextra -std=c11 -D_GNU_SOURCE -I$(GEN_DIR) $(shell pkg-config --cflags wayland-client)
LDFLAGS := $(shell pkg-config --libs wayland-client)

.PHONY: all clean
all: oa_capture

$(GEN_DIR):
	mkdir -p $(GEN_DIR)

$(GEN_DIR)/ext-foreign-toplevel-list-v1-client-protocol.h: | $(GEN_DIR)
	wayland-scanner client-header "$(TOPLEVEL_XML)" "$@"
$(GEN_DIR)/ext-foreign-toplevel-list-v1-protocol.c: | $(GEN_DIR)
	wayland-scanner private-code "$(TOPLEVEL_XML)" "$@"

$(GEN_DIR)/ext-image-capture-source-v1-client-protocol.h: | $(GEN_DIR)
	wayland-scanner client-header "$(SRC_XML)" "$@"
$(GEN_DIR)/ext-image-capture-source-v1-protocol.c: | $(GEN_DIR)
	wayland-scanner private-code "$(SRC_XML)" "$@"

$(GEN_DIR)/ext-image-copy-capture-v1-client-protocol.h: | $(GEN_DIR)
	wayland-scanner client-header "$(COPY_XML)" "$@"
$(GEN_DIR)/ext-image-copy-capture-v1-protocol.c: | $(GEN_DIR)
	wayland-scanner private-code "$(COPY_XML)" "$@"

oa_capture: oa_capture.c $(GEN_HDR) $(GEN_SRC)
	$(CC) $(CFLAGS) oa_capture.c $(GEN_SRC) -o $@ $(LDFLAGS)

clean:
	rm -rf $(GEN_DIR) oa_capture
