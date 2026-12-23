/* Minimal ext-image-copy-capture-v1 helper with double-buffered memfd (SCM_RIGHTS). */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>

#include "ext-image-capture-source-v1-client-protocol.h"
#include "ext-image-copy-capture-v1-client-protocol.h"

#define EXIT_STOPPED 42
#define MAX_DAMAGE 16

struct output_info {
    uint32_t global_name;
    struct wl_output *output;
    char name[64];
};

struct dmg_rect {
    int32_t x, y, w, h;
};

struct app_state {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_shm *shm;
    struct ext_output_image_capture_source_manager_v1 *src_mgr;
    struct ext_image_copy_capture_manager_v1 *cap_mgr;
    struct ext_image_capture_source_v1 *source;
    struct ext_image_copy_capture_session_v1 *session;
    struct ext_image_copy_capture_frame_v1 *frame;

    struct output_info outputs[8];
    int n_outputs;
    const char *want_output;
    uint32_t target_output_global;

    uint32_t width, height, stride;
    uint32_t shm_fmt;
    bool has_size, has_fmt, constraints_done;
    bool has_xrgb, has_argb, has_xbgr, has_abgr;
    bool stopped;

    int fds[2];
    struct wl_shm_pool *pools[2];
    struct wl_buffer *bufs[2];
    int cur_buf;
    bool captured_once;

    bool frame_done;
    bool frame_failed;
    uint32_t fail_reason;
    uint64_t frame_ts_ns;
    struct dmg_rect damage[MAX_DAMAGE];
    int n_damage;

    int sock_fd;
};

static uint64_t mono_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static bool send_all(int fd, const void *buf, size_t len) {
    const char *p = (const char *)buf;
    while (len > 0) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return false;
        }
        p += n;
        len -= (size_t)n;
    }
    return true;
}

static bool send_ready_with_fds(int sock_fd, const char *json, int fd0, int fd1) {
    struct iovec iov = { .iov_base = (void *)json, .iov_len = strlen(json) };
    char cbuf[CMSG_SPACE(sizeof(int) * 2)];
    memset(cbuf, 0, sizeof(cbuf));
    struct msghdr msg = {
        .msg_iov = &iov,
        .msg_iovlen = 1,
        .msg_control = cbuf,
        .msg_controllen = sizeof(cbuf),
    };
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    cmsg->cmsg_level = SOL_SOCKET;
    cmsg->cmsg_type = SCM_RIGHTS;
    cmsg->cmsg_len = CMSG_LEN(sizeof(int) * 2);
    int fds[2] = { fd0, fd1 };
    memcpy(CMSG_DATA(cmsg), fds, sizeof(fds));
    ssize_t n = sendmsg(sock_fd, &msg, MSG_NOSIGNAL);
    return n == (ssize_t)iov.iov_len;
}

static bool read_line(int fd, char *buf, size_t cap) {
    size_t pos = 0;
    while (pos + 1 < cap) {
        char ch;
        ssize_t n = recv(fd, &ch, 1, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return false;
        }
        if (ch == '\n') break;
        buf[pos++] = ch;
    }
    buf[pos] = '\0';
    return true;
}

static const char *fmt_name(uint32_t fmt) {
    switch (fmt) {
        case WL_SHM_FORMAT_XRGB8888: return "BGRX";
        case WL_SHM_FORMAT_ARGB8888: return "BGRA";
        case WL_SHM_FORMAT_XBGR8888: return "RGBX";
        case WL_SHM_FORMAT_ABGR8888: return "RGBA";
        default: return "BGRX";
    }
}

static void out_geometry(void *d, struct wl_output *o, int32_t x, int32_t y, int32_t pw, int32_t ph, int32_t sp, const char *mk, const char *md, int32_t tr) {
    (void)d; (void)o; (void)x; (void)y; (void)pw; (void)ph; (void)sp; (void)mk; (void)md; (void)tr;
}
static void out_mode(void *d, struct wl_output *o, uint32_t f, int32_t w, int32_t h, int32_t r) {
    (void)d; (void)o; (void)f; (void)w; (void)h; (void)r;
}
static void out_done(void *d, struct wl_output *o) { (void)d; (void)o; }
static void out_scale(void *d, struct wl_output *o, int32_t f) { (void)d; (void)o; (void)f; }
static void out_name(void *d, struct wl_output *o, const char *name) {
    (void)o;
    struct output_info *oi = (struct output_info *)d;
    snprintf(oi->name, sizeof(oi->name), "%s", name ? name : "");
}
static void out_desc(void *d, struct wl_output *o, const char *desc) { (void)d; (void)o; (void)desc; }

static const struct wl_output_listener output_listener = {
    .geometry = out_geometry,
    .mode = out_mode,
    .done = out_done,
    .scale = out_scale,
    .name = out_name,
    .description = out_desc,
};

static void reg_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver) {
    struct app_state *st = (struct app_state *)data;
    if (strcmp(iface, wl_shm_interface.name) == 0) {
        st->shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
    } else if (strcmp(iface, wl_output_interface.name) == 0 && st->n_outputs < 8) {
        uint32_t bind_ver = ver >= 4 ? 4 : 1;
        struct output_info *oi = &st->outputs[st->n_outputs++];
        oi->global_name = name;
        oi->output = wl_registry_bind(reg, name, &wl_output_interface, bind_ver);
        wl_output_add_listener(oi->output, &output_listener, oi);
    } else if (strcmp(iface, ext_output_image_capture_source_manager_v1_interface.name) == 0) {
        st->src_mgr = wl_registry_bind(reg, name, &ext_output_image_capture_source_manager_v1_interface, 1);
    } else if (strcmp(iface, ext_image_copy_capture_manager_v1_interface.name) == 0) {
        st->cap_mgr = wl_registry_bind(reg, name, &ext_image_copy_capture_manager_v1_interface, 1);
    }
}

static void reg_remove(void *data, struct wl_registry *reg, uint32_t name) {
    (void)reg;
    struct app_state *st = (struct app_state *)data;
    if (name == st->target_output_global) {
        st->stopped = true;
    }
}

static const struct wl_registry_listener reg_listener = {
    .global = reg_global,
    .global_remove = reg_remove,
};

static void sess_size(void *d, struct ext_image_copy_capture_session_v1 *s, uint32_t w, uint32_t h) {
    (void)s;
    struct app_state *st = (struct app_state *)d;
    st->width = w;
    st->height = h;
    st->has_size = true;
}
static void sess_shm_fmt(void *d, struct ext_image_copy_capture_session_v1 *s, uint32_t fmt) {
    (void)s;
    struct app_state *st = (struct app_state *)d;
    if (fmt == WL_SHM_FORMAT_XRGB8888) st->has_xrgb = true;
    else if (fmt == WL_SHM_FORMAT_ARGB8888) st->has_argb = true;
    else if (fmt == WL_SHM_FORMAT_XBGR8888) st->has_xbgr = true;
    else if (fmt == WL_SHM_FORMAT_ABGR8888) st->has_abgr = true;
}
static void sess_dmabuf_dev(void *d, struct ext_image_copy_capture_session_v1 *s, struct wl_array *a) { (void)d; (void)s; (void)a; }
static void sess_dmabuf_fmt(void *d, struct ext_image_copy_capture_session_v1 *s, uint32_t f, struct wl_array *m) { (void)d; (void)s; (void)f; (void)m; }
static void sess_done(void *d, struct ext_image_copy_capture_session_v1 *s) {
    (void)s;
    struct app_state *st = (struct app_state *)d;
    if (st->has_xrgb) { st->shm_fmt = WL_SHM_FORMAT_XRGB8888; st->has_fmt = true; }
    else if (st->has_argb) { st->shm_fmt = WL_SHM_FORMAT_ARGB8888; st->has_fmt = true; }
    else if (st->has_xbgr) { st->shm_fmt = WL_SHM_FORMAT_XBGR8888; st->has_fmt = true; }
    else if (st->has_abgr) { st->shm_fmt = WL_SHM_FORMAT_ABGR8888; st->has_fmt = true; }
    st->constraints_done = true;
}
static void sess_stopped(void *d, struct ext_image_copy_capture_session_v1 *s) {
    (void)s;
    ((struct app_state *)d)->stopped = true;
}

static const struct ext_image_copy_capture_session_v1_listener sess_listener = {
    .buffer_size = sess_size,
    .shm_format = sess_shm_fmt,
    .dmabuf_device = sess_dmabuf_dev,
    .dmabuf_format = sess_dmabuf_fmt,
    .done = sess_done,
    .stopped = sess_stopped,
};

static void frm_transform(void *d, struct ext_image_copy_capture_frame_v1 *f, uint32_t tr) { (void)d; (void)f; (void)tr; }
static void frm_damage(void *d, struct ext_image_copy_capture_frame_v1 *f, int32_t x, int32_t y, int32_t w, int32_t h) {
    (void)f;
    struct app_state *st = (struct app_state *)d;
    if (st->n_damage < MAX_DAMAGE) {
        st->damage[st->n_damage++] = (struct dmg_rect){ x, y, w, h };
    }
}
static void frm_ptime(void *d, struct ext_image_copy_capture_frame_v1 *f, uint32_t hi, uint32_t lo, uint32_t ns) {
    (void)f;
    uint64_t sec = ((uint64_t)hi << 32) | (uint64_t)lo;
    ((struct app_state *)d)->frame_ts_ns = sec * 1000000000ULL + (uint64_t)ns;
}
static void frm_ready(void *d, struct ext_image_copy_capture_frame_v1 *f) {
    (void)f;
    ((struct app_state *)d)->frame_done = true;
}
static void frm_failed(void *d, struct ext_image_copy_capture_frame_v1 *f, uint32_t reason) {
    (void)f;
    struct app_state *st = (struct app_state *)d;
    st->frame_failed = true;
    st->fail_reason = reason;
}

static const struct ext_image_copy_capture_frame_v1_listener frm_listener = {
    .transform = frm_transform,
    .damage = frm_damage,
    .presentation_time = frm_ptime,
    .ready = frm_ready,
    .failed = frm_failed,
};

static bool alloc_buffers(struct app_state *st) {
    st->stride = st->width * 4U;
    size_t sz = (size_t)st->stride * (size_t)st->height;
    for (int i = 0; i < 2; i++) {
        int fd = memfd_create("oa_capture", MFD_CLOEXEC);
        if (fd < 0 || ftruncate(fd, (off_t)sz) != 0) {
            if (fd >= 0) close(fd);
            return false;
        }
        st->fds[i] = fd;
        st->pools[i] = wl_shm_create_pool(st->shm, fd, (int32_t)sz);
        st->bufs[i] = wl_shm_pool_create_buffer(st->pools[i], 0, (int32_t)st->width, (int32_t)st->height, (int32_t)st->stride, st->shm_fmt);
        if (!st->pools[i] || !st->bufs[i]) return false;
    }
    return true;
}

static void start_frame(struct app_state *st) {
    st->frame_done = false;
    st->frame_failed = false;
    st->fail_reason = 0;
    st->frame_ts_ns = 0;
    st->n_damage = 0;
    st->frame = ext_image_copy_capture_session_v1_create_frame(st->session);
    ext_image_copy_capture_frame_v1_add_listener(st->frame, &frm_listener, st);
    ext_image_copy_capture_frame_v1_attach_buffer(st->frame, st->bufs[st->cur_buf]);
    ext_image_copy_capture_frame_v1_damage_buffer(st->frame, 0, 0, (int32_t)st->width, (int32_t)st->height);
    ext_image_copy_capture_frame_v1_capture(st->frame);
    wl_display_flush(st->display);
}

static bool wait_frame(struct app_state *st, int timeout_ms) {
    uint64_t deadline = mono_ns() + (uint64_t)timeout_ms * 1000000ULL;
    int wl_fd = wl_display_get_fd(st->display);
    while (!st->frame_done && !st->frame_failed && !st->stopped) {
        if (wl_display_dispatch_pending(st->display) < 0) return false;
        if (st->frame_done || st->frame_failed || st->stopped) break;
        wl_display_flush(st->display);
        int64_t rem = (int64_t)(deadline - mono_ns()) / 1000000LL;
        if (rem <= 0) return false;
        struct pollfd pfd = { .fd = wl_fd, .events = POLLIN };
        int rc = poll(&pfd, 1, (int)rem);
        if (rc < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (rc == 0) return false;
        if (wl_display_dispatch(st->display) < 0) return false;
    }
    return true;
}

static bool emit_frame_json(struct app_state *st) {
    char out[2048];
    uint64_t ts = st->frame_ts_ns ? st->frame_ts_ns : mono_ns();
    int off = snprintf(out, sizeof(out), "{\"type\":\"frame\",\"buf\":%d,\"w\":%u,\"h\":%u,\"stride\":%u,\"ts_ns\":%llu,\"damage\":[",
        st->cur_buf, st->width, st->height, st->stride, (unsigned long long)ts);
    for (int i = 0; i < st->n_damage && off < (int)sizeof(out) - 64; i++) {
        off += snprintf(out + off, sizeof(out) - (size_t)off, "%s[%d,%d,%d,%d]",
            i ? "," : "", st->damage[i].x, st->damage[i].y, st->damage[i].w, st->damage[i].h);
    }
    off += snprintf(out + off, sizeof(out) - (size_t)off, "]}\n");
    return send_all(st->sock_fd, out, (size_t)off);
}

int main(int argc, char **argv) {
    struct app_state st;
    memset(&st, 0, sizeof(st));
    st.sock_fd = -1;
    st.fds[0] = st.fds[1] = -1;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--fd") == 0 && i + 1 < argc) st.sock_fd = atoi(argv[++i]);
        else if (strcmp(argv[i], "--output") == 0 && i + 1 < argc) st.want_output = argv[++i];
    }
    if (st.sock_fd < 0) {
        fprintf(stderr, "usage: oa_capture --fd <sock_fd> [--output <name>]\n");
        return 2;
    }

    st.display = wl_display_connect(NULL);
    if (!st.display) return 1;
    st.registry = wl_display_get_registry(st.display);
    wl_registry_add_listener(st.registry, &reg_listener, &st);
    wl_display_roundtrip(st.display);
    wl_display_roundtrip(st.display);

    if (!st.shm || !st.src_mgr || !st.cap_mgr || st.n_outputs == 0) return 3;

    struct output_info *chosen = &st.outputs[0];
    if (st.want_output && st.want_output[0]) {
        for (int i = 0; i < st.n_outputs; i++) {
            if (strcmp(st.outputs[i].name, st.want_output) == 0) { chosen = &st.outputs[i]; break; }
        }
    }
    st.target_output_global = chosen->global_name;
    st.source = ext_output_image_capture_source_manager_v1_create_source(st.src_mgr, chosen->output);
    st.session = ext_image_copy_capture_manager_v1_create_session(st.cap_mgr, st.source, 0);
    ext_image_copy_capture_session_v1_add_listener(st.session, &sess_listener, &st);
    wl_display_roundtrip(st.display);
    while (!st.constraints_done && !st.stopped) {
        if (wl_display_dispatch(st.display) < 0) break;
    }
    if (st.stopped) return EXIT_STOPPED;
    if (!st.has_size || !st.has_fmt || !alloc_buffers(&st)) return 4;

    char ready[256];
    snprintf(ready, sizeof(ready), "{\"type\":\"ready\",\"w\":%u,\"h\":%u,\"stride\":%u,\"fmt\":\"%s\",\"proto\":\"ext\"}\n",
        st.width, st.height, st.stride, fmt_name(st.shm_fmt));
    if (!send_ready_with_fds(st.sock_fd, ready, st.fds[0], st.fds[1])) return 5;

    char cmd[64];
    int exit_code = 0;
    while (read_line(st.sock_fd, cmd, sizeof(cmd))) {
        if (strcmp(cmd, "quit") == 0) break;
        if (strcmp(cmd, "grab") != 0) continue;
        if (st.stopped) { exit_code = EXIT_STOPPED; break; }
        if (!st.frame) start_frame(&st);
        wait_frame(&st, st.captured_once ? 180 : 2000);
        if (st.stopped) { exit_code = EXIT_STOPPED; break; }
        if (st.frame_failed) {
            ext_image_copy_capture_frame_v1_destroy(st.frame);
            st.frame = NULL;
            if (st.fail_reason == EXT_IMAGE_COPY_CAPTURE_FRAME_V1_FAILURE_REASON_STOPPED ||
                st.fail_reason == EXT_IMAGE_COPY_CAPTURE_FRAME_V1_FAILURE_REASON_BUFFER_CONSTRAINTS) {
                exit_code = EXIT_STOPPED;
                break;
            }
            char msg[128];
            snprintf(msg, sizeof(msg), "{\"type\":\"unchanged\",\"ts_ns\":%llu}\n", (unsigned long long)mono_ns());
            if (!send_all(st.sock_fd, msg, strlen(msg))) break;
            continue;
        }
        if (st.frame_done) {
            ext_image_copy_capture_frame_v1_destroy(st.frame);
            st.frame = NULL;
            st.captured_once = true;
            if (!emit_frame_json(&st)) break;
            st.cur_buf ^= 1;
        } else {
            char msg[128];
            snprintf(msg, sizeof(msg), "{\"type\":\"unchanged\",\"ts_ns\":%llu}\n", (unsigned long long)mono_ns());
            if (!send_all(st.sock_fd, msg, strlen(msg))) break;
        }
    }

    if (st.frame) ext_image_copy_capture_frame_v1_destroy(st.frame);
    if (st.session) ext_image_copy_capture_session_v1_destroy(st.session);
    if (st.source) ext_image_capture_source_v1_destroy(st.source);
    for (int i = 0; i < 2; i++) {
        if (st.bufs[i]) wl_buffer_destroy(st.bufs[i]);
        if (st.pools[i]) wl_shm_pool_destroy(st.pools[i]);
        if (st.fds[i] >= 0) close(st.fds[i]);
    }
    wl_display_disconnect(st.display);
    return exit_code;
}
