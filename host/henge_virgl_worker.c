/* SPDX-License-Identifier: GPL-3.0-or-later */
#if !defined(__APPLE__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "henge_virgl_worker.h"
#include "henge_txm_jit.h"

#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/uio.h>
#include <time.h>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#include <dlfcn.h>
#endif

#if defined(__has_include)
#if __has_include(<virglrenderer.h>)
#ifndef VIRGL_RENDERER_UNSTABLE_APIS
#define VIRGL_RENDERER_UNSTABLE_APIS 1
#endif
#include <virglrenderer.h>
#define HENGE_WORKER_HAS_VIRGL 1
#if defined(VIRGL_RENDERER_CALLBACKS_VERSION) && (VIRGL_RENDERER_CALLBACKS_VERSION >= 3)
#define HENGE_WORKER_HAS_VIRGL_BLOBS 1
#else
#define HENGE_WORKER_HAS_VIRGL_BLOBS 0
#endif
#if HENGE_WORKER_HAS_VIRGL_BLOBS && defined(VIRGL_RENDERER_VENUS)
#define HENGE_WORKER_HAS_VENUS 1
#else
#define HENGE_WORKER_HAS_VENUS 0
#endif
/* virglrenderer.h forward-declares struct virgl_box; define its standard 6x u32 layout. */
struct virgl_box {
    uint32_t x, y, z;
    uint32_t w, h, d;
};
#endif
#if __has_include(<EGL/egl.h>) && __has_include(<EGL/eglext.h>) && __has_include(<GLES3/gl3.h>)
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#define HENGE_WORKER_HAS_ANGLE_EGL 1
#endif
#endif

#ifndef HENGE_WORKER_HAS_VIRGL
#define HENGE_WORKER_HAS_VIRGL 0
#endif
#ifndef HENGE_WORKER_HAS_VIRGL_BLOBS
#define HENGE_WORKER_HAS_VIRGL_BLOBS 0
#endif
#ifndef HENGE_WORKER_HAS_VENUS
#define HENGE_WORKER_HAS_VENUS 0
#endif
#ifndef HENGE_WORKER_HAS_ANGLE_EGL
#define HENGE_WORKER_HAS_ANGLE_EGL 0
#endif

#if HENGE_WORKER_HAS_ANGLE_EGL
#ifndef EGL_PLATFORM_ANGLE_ANGLE
#define EGL_PLATFORM_ANGLE_ANGLE 0x3202
#endif
#ifndef EGL_PLATFORM_ANGLE_TYPE_ANGLE
#define EGL_PLATFORM_ANGLE_TYPE_ANGLE 0x3203
#endif
#ifndef EGL_PLATFORM_ANGLE_TYPE_METAL_ANGLE
#define EGL_PLATFORM_ANGLE_TYPE_METAL_ANGLE 0x3489
#endif
#ifndef EGL_IOSURFACE_ANGLE
#define EGL_IOSURFACE_ANGLE 0x3454
#endif
#ifndef EGL_IOSURFACE_PLANE_ANGLE
#define EGL_IOSURFACE_PLANE_ANGLE 0x345A
#endif
#ifndef EGL_TEXTURE_INTERNAL_FORMAT_ANGLE
#define EGL_TEXTURE_INTERNAL_FORMAT_ANGLE 0x345D
#endif
#ifndef EGL_TEXTURE_TYPE_ANGLE
#define EGL_TEXTURE_TYPE_ANGLE 0x345C
#endif
#ifndef EGL_SYNC_METAL_SHARED_EVENT_ANGLE
#define EGL_SYNC_METAL_SHARED_EVENT_ANGLE 0x34D8
#endif
#ifndef EGL_SYNC_METAL_SHARED_EVENT_SIGNALED_VALUE_LO_ANGLE
#define EGL_SYNC_METAL_SHARED_EVENT_SIGNALED_VALUE_LO_ANGLE 0x34DB
#endif
#ifndef EGL_SYNC_METAL_SHARED_EVENT_SIGNALED_VALUE_HI_ANGLE
#define EGL_SYNC_METAL_SHARED_EVENT_SIGNALED_VALUE_HI_ANGLE 0x34DC
#endif
#ifndef GL_BGRA_EXT
#define GL_BGRA_EXT 0x80E1
#endif
#ifndef GL_NUM_EXTENSIONS
#define GL_NUM_EXTENSIONS 0x821D
#endif
#ifndef HENGE_GL_DEBUG_OUTPUT
#define HENGE_GL_DEBUG_OUTPUT 0x92E0
#endif
#ifndef HENGE_GL_DEBUG_TYPE_ERROR
#define HENGE_GL_DEBUG_TYPE_ERROR 0x824C
#endif
#ifndef HENGE_GL_DEBUG_SEVERITY_HIGH
#define HENGE_GL_DEBUG_SEVERITY_HIGH 0x9146
#endif
typedef void (*HengeEglSetBlobCacheFuncsFn)(EGLDisplay dpy,
                                            EGLSetBlobFuncANDROID set,
                                            EGLGetBlobFuncANDROID get);
typedef void *(*HengeEglCopyMetalSharedEventFn)(EGLDisplay dpy, EGLSync sync);
typedef void (*HengeGlDebugProc)(GLenum source,
                                 GLenum type,
                                 GLuint id,
                                 GLenum severity,
                                 GLsizei length,
                                 const GLchar *message,
                                 const void *userParam);
typedef void (*HengeGlDebugMessageCallbackFn)(HengeGlDebugProc callback,
                                              const void *userParam);

typedef struct {
    void      *iosurface_ref;
    uint64_t   alloc_generation;
    EGLSurface pbuffer;
    GLuint     tex_id;
    GLuint     fbo_id;
    uint32_t   width;
    uint32_t   height;
} HengeAngleSurfaceBinding;
#endif

#define HENGE_VIRGL_MAX_QUEUE_DEPTH 4096U
#define HENGE_VIRGL_MAX_PAYLOAD_LEN (16U * 1024U * 1024U)
#define HENGE_VIRGL_MAX_BACKING     16384U
#define HENGE_VIRGL_THREAD_STACK_SZ (8U * 1024U * 1024U)

typedef enum {
    HENGE_WORK_CMD    = 0,
    HENGE_WORK_RESET  = 1,
    HENGE_WORK_DRAIN  = 2,
    HENGE_WORK_MEMPR  = 3
} HengeWorkKind;

typedef struct HengeWorkNode {
    struct HengeWorkNode *next;
    HengeWorkKind         kind;
    uint32_t              queue_index;
    uint32_t              cmd_type;
    uint32_t              flags;
    uint64_t              fence_id;
    uint32_t              ctx_id;
    uint8_t               ring_idx;
    uint64_t              generation;
    void                 *cmd_tag;
    uint8_t              *payload;
    size_t                payload_len;
    HengeGpuBackingEntry *backing;
    uint32_t              backing_count;
} HengeWorkNode;

typedef struct HengePendingFence {
    struct HengePendingFence *next;
    uint64_t                  fence_id;
    uint64_t                  generation;
    uint32_t                  ctx_id;
    uint8_t                   ring_idx;
    bool                      per_context;
    void                     *cmd_tag;
    uint8_t                  *resp_bytes;
    size_t                    resp_len;
} HengePendingFence;

#if HENGE_WORKER_HAS_VIRGL
typedef struct HengeVirglIovEntry {
    struct HengeVirglIovEntry *next;
    uint32_t                   resource_id;
    struct iovec              *iovs;
    int                        num_iovs;
} HengeVirglIovEntry;
#endif

struct HengeVirglWorker {
    pthread_mutex_t          mu;
    pthread_cond_t           cv;
    pthread_cond_t           drain_cv;
    pthread_t                thread;
    bool                     thread_started;
    bool                     init_done;
    bool                     stop;
    bool                     enable_virgl;
    bool                     enable_venus;
    bool                     defer_fences_for_test;
    bool                     virgl_initialized;
    bool                     venus_initialized;
    uint32_t                 vram_mib;
    HengeVirtioGpuDevice    *gpu;
    void                    *callback_opaque;
    HengeVirglCompleteFn     on_complete;
    HengeVirglDisplayEventFn on_display_event;
    HengeVirglHostMemMapFn   on_hostmem_map;
    HengeVirglHostMemUnmapFn on_hostmem_unmap;

    HengeWorkNode           *q_head;
    HengeWorkNode           *q_tail;
    uint32_t                 q_depth;
    uint64_t                 drain_epoch_req;
    uint64_t                 drain_epoch_done;
    uint64_t                 active_generation;

    /* Pending async fences waiting for virglrenderer write_fence callback. */
    pthread_mutex_t          fence_mu;
    HengePendingFence       *fence_head;
    HengePendingFence       *fence_tail;
    uint32_t                 fence_count;
    uint64_t                 last_signaled_fence;

    /* Telemetry counters (protected by mu). */
    uint64_t                 cmds_enqueued;
    uint64_t                 cmds_completed;
    uint64_t                 fences_retired;
    uint64_t                 resets_processed;
    uint64_t                 flushes_3d;

    /* Per-worker diagnostic log rate limits (reset cleanly on each VM boot). */
    uint32_t                 logged_c3d;
    uint32_t                 logged_attach;
    uint32_t                 logged_sub;
    uint32_t                 logged_fbo;
    uint32_t                 logged_blit;
    uint32_t                 logged_sanitized;
    uint32_t                 logged_caps_sanitized;
    uint32_t                 logged_gl_debug;

    /* Zero-copy double-buffered IOSurface swapchains per scanout. */
    HengeGpuSwapchain       *swapchains[HENGE_VIRTIO_GPU_MAX_SCANOUTS];
    uint64_t                 swapchain_signal_seq;

#if HENGE_WORKER_HAS_VIRGL
    HengeVirglIovEntry             *iov_head;
    struct virgl_renderer_callbacks virgl_cbs;
#endif
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_ANGLE_EGL
    EGLDisplay               egl_dpy;
    EGLConfig                egl_cfg;
    EGLContext               egl_root_ctx;
    EGLContext               egl_blit_ctx;
    EGLSurface               egl_dummy_surf;
    GLuint                   blit_src_fbo;
    bool                     egl_supports_border_clamp;
    bool                     egl_supports_mirror_clamp;
    bool                     egl_debug_armed;
    HengeEglCopyMetalSharedEventFn egl_copy_shared_event;
    HengeGlDebugMessageCallbackFn  gl_debug_msg_cb;
    HengeAngleSurfaceBinding surface_bindings[HENGE_VIRTIO_GPU_MAX_SCANOUTS][HENGE_GPU_SWAPCHAIN_SLOTS];
#endif
};

static pthread_mutex_t g_active_worker_mu = PTHREAD_MUTEX_INITIALIZER;
static HengeVirglWorker *g_active_worker = NULL;
static atomic_uint g_venus_dev_creates = 0U;
static atomic_uint g_venus_dev_destroys = 0U;
static atomic_uint g_venus_inst_creates = 0U;
static atomic_uint g_venus_inst_destroys = 0U;

static void free_work_node(HengeWorkNode *node) {
    if (node == NULL) {
        return;
    }
    free(node->payload);
    free(node->backing);
    free(node);
}

static void free_pending_fence(HengePendingFence *pf) {
    if (pf == NULL) {
        return;
    }
    free(pf->resp_bytes);
    free(pf);
}

static uint32_t read_le32(const uint8_t *p) {
    uint32_t v = 0U;
    memcpy(&v, p, sizeof(v));
    return v;
}

static uint64_t read_le64(const uint8_t *p) {
    uint64_t v = 0ULL;
    memcpy(&v, p, sizeof(v));
    return v;
}

static void write_ctrl_hdr(uint8_t out[24],
                           uint32_t resp_type,
                           uint32_t flags,
                           uint64_t fence_id,
                           uint32_t ctx_id,
                           uint8_t ring_idx) {
    memset(out, 0, 24U);
    uint32_t rflags = flags & (HENGE_VIRTIO_GPU_FLAG_FENCE | HENGE_VIRTIO_GPU_FLAG_INFO_RING_IDX);
    memcpy(out + 0U, &resp_type, 4U);
    memcpy(out + 4U, &rflags, 4U);
    memcpy(out + 8U, &fence_id, 8U);
    memcpy(out + 16U, &ctx_id, 4U);
    out[20] = ring_idx;
}

static void retire_fences(HengeVirglWorker *w,
                          bool per_context,
                          uint32_t ctx_id,
                          uint8_t ring_idx,
                          uint64_t fence_id) {
    if (w == NULL) {
        return;
    }

    HengePendingFence *ready_head = NULL;
    HengePendingFence *ready_tail = NULL;
    uint64_t retired = 0ULL;

    pthread_mutex_lock(&w->fence_mu);
    if (!per_context && fence_id > w->last_signaled_fence) {
        w->last_signaled_fence = fence_id;
    }
    HengePendingFence **pp = &w->fence_head;
    HengePendingFence *prev = NULL;
    while (*pp != NULL) {
        HengePendingFence *cur = *pp;
        bool matches = per_context
            ? (cur->per_context && cur->ctx_id == ctx_id && cur->ring_idx == ring_idx && cur->fence_id <= fence_id)
            : (!cur->per_context && cur->fence_id <= fence_id);
        if (matches) {
            *pp = cur->next;
            if (w->fence_tail == cur) {
                w->fence_tail = prev;
            }
            if (w->fence_count > 0U) {
                w->fence_count--;
            }
            cur->next = NULL;
            if (ready_tail == NULL) {
                ready_head = cur;
                ready_tail = cur;
            } else {
                ready_tail->next = cur;
                ready_tail = cur;
            }
            retired++;
        } else {
            prev = cur;
            pp = &cur->next;
        }
    }
    pthread_mutex_unlock(&w->fence_mu);

    if (retired > 0ULL) {
        pthread_mutex_lock(&w->mu);
        w->fences_retired += retired;
        w->cmds_completed += retired;
        pthread_mutex_unlock(&w->mu);
    }

    while (ready_head != NULL) {
        HengePendingFence *pf = ready_head;
        ready_head = pf->next;
        if (w->on_complete != NULL) {
            w->on_complete(w->callback_opaque, pf->cmd_tag, pf->generation,
                           pf->resp_bytes, pf->resp_len);
        }
        free_pending_fence(pf);
    }
}

#if HENGE_WORKER_HAS_VIRGL
static void virgl_iov_replace(HengeVirglWorker *w,
                              uint32_t resource_id,
                              struct iovec *iovs,
                              int num_iovs) {
    HengeVirglIovEntry **pp = &w->iov_head;
    while (*pp != NULL) {
        if ((*pp)->resource_id == resource_id) {
            HengeVirglIovEntry *old = *pp;
            free(old->iovs);
            if (iovs == NULL || num_iovs <= 0) {
                *pp = old->next;
                free(old);
            } else {
                old->iovs = iovs;
                old->num_iovs = num_iovs;
            }
            return;
        }
        pp = &(*pp)->next;
    }
    if (iovs != NULL && num_iovs > 0) {
        HengeVirglIovEntry *ent = calloc(1U, sizeof(*ent));
        if (ent != NULL) {
            ent->resource_id = resource_id;
            ent->iovs = iovs;
            ent->num_iovs = num_iovs;
            ent->next = w->iov_head;
            w->iov_head = ent;
        } else {
            free(iovs);
        }
    }
}

static void virgl_iov_clear_all(HengeVirglWorker *w) {
    HengeVirglIovEntry *cur = w->iov_head;
    w->iov_head = NULL;
    while (cur != NULL) {
        HengeVirglIovEntry *next = cur->next;
        free(cur->iovs);
        free(cur);
        cur = next;
    }
}

static void virgl_cb_write_fence(void *cookie, uint32_t fence) {
    retire_fences((HengeVirglWorker *)cookie, false, 0U, 0U, (uint64_t)fence);
}

#if HENGE_WORKER_HAS_VIRGL_BLOBS
static void virgl_cb_write_context_fence(void *cookie,
                                         uint32_t ctx_id,
                                         uint32_t ring_idx,
                                         uint64_t fence_id) {
    retire_fences((HengeVirglWorker *)cookie, true, ctx_id, (uint8_t)(ring_idx & 0xFFU), fence_id);
}
#endif

#if HENGE_WORKER_HAS_ANGLE_EGL
static void henge_egl_blob_set(const void *key, EGLsizeiANDROID key_size,
                               const void *value, EGLsizeiANDROID value_size) {
    if (key != NULL && key_size > 0 && value != NULL && value_size > 0) {
        (void)henge_shader_cache_put(key, (size_t)key_size, value, (size_t)value_size);
    }
}

static EGLsizeiANDROID henge_egl_blob_get(const void *key, EGLsizeiANDROID key_size,
                                          void *value, EGLsizeiANDROID value_size) {
    if (key == NULL || key_size <= 0) {
        return 0;
    }
    return (EGLsizeiANDROID)henge_shader_cache_get(
        key, (size_t)key_size, value, (value_size > 0) ? (size_t)value_size : 0U);
}

static void henge_angle_debug_cb(GLenum source,
                                 GLenum type,
                                 GLuint id,
                                 GLenum severity,
                                 GLsizei length,
                                 const GLchar *message,
                                 const void *userParam) {
    (void)source;
    (void)length;
    if (type != HENGE_GL_DEBUG_TYPE_ERROR && severity != HENGE_GL_DEBUG_SEVERITY_HIGH) {
        return;
    }
    HengeVirglWorker *w = (HengeVirglWorker *)userParam;
    if (w != NULL) {
        if (w->logged_gl_debug >= 24U) {
            return;
        }
        w->logged_gl_debug++;
    }
    fprintf(stderr, "virgl-worker: ANGLE GL debug (type=0x%x id=0x%x sev=0x%x): %s\n",
            (unsigned)type, (unsigned)id, (unsigned)severity,
            (message != NULL) ? message : "(null)");
}

static bool angle_ext_list_contains(const char *exts, const char *name) {
    if (exts == NULL || name == NULL || name[0] == '\0') {
        return false;
    }
    size_t nlen = strlen(name);
    const char *p = exts;
    while (*p != '\0') {
        while (*p == ' ') {
            p++;
        }
        if (*p == '\0') {
            break;
        }
        const char *end = p;
        while (*end != '\0' && *end != ' ') {
            end++;
        }
        if ((size_t)(end - p) == nlen && memcmp(p, name, nlen) == 0) {
            return true;
        }
        p = end;
    }
    return false;
}

static bool angle_has_gl_extension(const char *exts_str, GLint num_exts, const char *name) {
    if (exts_str != NULL) {
        return angle_ext_list_contains(exts_str, name);
    }
    for (GLint i = 0; i < num_exts; i++) {
        const char *e = (const char *)glGetStringi(GL_EXTENSIONS, (GLuint)i);
        if (e != NULL && strcmp(e, name) == 0) {
            return true;
        }
    }
    return false;
}

static void angle_enable_debug_current(HengeVirglWorker *w) {
    if (w == NULL || !w->egl_debug_armed || w->gl_debug_msg_cb == NULL) {
        return;
    }
    if (!glIsEnabled(HENGE_GL_DEBUG_OUTPUT)) {
        glEnable(HENGE_GL_DEBUG_OUTPUT);
        w->gl_debug_msg_cb(henge_angle_debug_cb, w);
        while (glGetError() != GL_NO_ERROR) {}
    }
}

static void angle_release_surface_binding(HengeVirglWorker *w, HengeAngleSurfaceBinding *b) {
    if (w == NULL || b == NULL) {
        return;
    }
    if (b->fbo_id != 0U) {
        glDeleteFramebuffers(1, &b->fbo_id);
        b->fbo_id = 0U;
    }
    if (b->pbuffer != EGL_NO_SURFACE && w->egl_dpy != EGL_NO_DISPLAY) {
        eglReleaseTexImage(w->egl_dpy, b->pbuffer, EGL_BACK_BUFFER);
        eglDestroySurface(w->egl_dpy, b->pbuffer);
        b->pbuffer = EGL_NO_SURFACE;
    }
    if (b->tex_id != 0U) {
        glDeleteTextures(1, &b->tex_id);
        b->tex_id = 0U;
    }
    b->iosurface_ref = NULL;
    b->alloc_generation = 0ULL;
    b->width = 0U;
    b->height = 0U;
}

static void angle_release_scanout_bindings(HengeVirglWorker *w, uint32_t scanout_id) {
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY || scanout_id >= HENGE_VIRTIO_GPU_MAX_SCANOUTS) {
        return;
    }
    bool any = false;
    for (uint32_t i = 0U; i < HENGE_GPU_SWAPCHAIN_SLOTS; i++) {
        HengeAngleSurfaceBinding *b = &w->surface_bindings[scanout_id][i];
        if (b->iosurface_ref != NULL || b->pbuffer != EGL_NO_SURFACE ||
            b->fbo_id != 0U || b->tex_id != 0U) {
            any = true;
            break;
        }
    }
    if (!any) {
        return;
    }
    EGLContext ctx = (w->egl_blit_ctx != EGL_NO_CONTEXT) ? w->egl_blit_ctx : w->egl_root_ctx;
    if (ctx != EGL_NO_CONTEXT) {
        eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, ctx);
    }
    for (uint32_t i = 0U; i < HENGE_GPU_SWAPCHAIN_SLOTS; i++) {
        angle_release_surface_binding(w, &w->surface_bindings[scanout_id][i]);
    }
    glFinish();
    virgl_renderer_force_ctx_0();
}

static void angle_release_all_bindings(HengeVirglWorker *w) {
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY) {
        return;
    }
    EGLContext ctx = (w->egl_blit_ctx != EGL_NO_CONTEXT) ? w->egl_blit_ctx : w->egl_root_ctx;
    if (ctx != EGL_NO_CONTEXT) {
        eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, ctx);
    }
    for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
        for (uint32_t i = 0U; i < HENGE_GPU_SWAPCHAIN_SLOTS; i++) {
            angle_release_surface_binding(w, &w->surface_bindings[s][i]);
        }
    }
    if (w->egl_root_ctx != EGL_NO_CONTEXT && ctx != w->egl_root_ctx) {
        eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, w->egl_root_ctx);
    }
}

static bool angle_init_metal_egl(HengeVirglWorker *w) {
    const EGLAttrib disp_attrs[] = {
        EGL_PLATFORM_ANGLE_TYPE_ANGLE, EGL_PLATFORM_ANGLE_TYPE_METAL_ANGLE,
        EGL_NONE
    };
    EGLDisplay dpy = eglGetPlatformDisplay(EGL_PLATFORM_ANGLE_ANGLE,
                                           (void *)(uintptr_t)EGL_DEFAULT_DISPLAY,
                                           disp_attrs);
    if (dpy == EGL_NO_DISPLAY) {
        dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    }
    if (dpy == EGL_NO_DISPLAY) {
        return false;
    }
    EGLint major = 0, minor = 0;
    if (!eglInitialize(dpy, &major, &minor)) {
        return false;
    }
    if (!eglBindAPI(EGL_OPENGL_ES_API)) {
        eglTerminate(dpy);
        return false;
    }
    /* Wire EGL_ANDROID_blob_cache to bounded 128 MiB LRU shader disk cache (Pitfall #2). */
    HengeEglSetBlobCacheFuncsFn set_blob =
        (HengeEglSetBlobCacheFuncsFn)eglGetProcAddress("eglSetBlobCacheFuncsANDROID");
    if (set_blob != NULL && henge_shader_cache_is_ready()) {
        set_blob(dpy, henge_egl_blob_set, henge_egl_blob_get);
    }

    const EGLint cfg_attrs[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
        EGL_RED_SIZE, 8,
        EGL_GREEN_SIZE, 8,
        EGL_BLUE_SIZE, 8,
        EGL_ALPHA_SIZE, 8,
        EGL_NONE
    };
    EGLConfig cfg = NULL;
    EGLint num_cfg = 0;
    if (!eglChooseConfig(dpy, cfg_attrs, &cfg, 1, &num_cfg) || num_cfg < 1) {
        eglTerminate(dpy);
        return false;
    }
    const EGLint pbuf_attrs[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
    EGLSurface dummy = eglCreatePbufferSurface(dpy, cfg, pbuf_attrs);
    const EGLint ctx_attrs[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE };
    EGLContext root_ctx = eglCreateContext(dpy, cfg, EGL_NO_CONTEXT, ctx_attrs);
    if (root_ctx == EGL_NO_CONTEXT) {
        if (dummy != EGL_NO_SURFACE) eglDestroySurface(dpy, dummy);
        eglTerminate(dpy);
        return false;
    }
    /* Dedicated shared EGLContext for scanout-to-IOSurface blits so glBlitFramebuffer
     * and FBO/texture binds never clobber virglrenderer ctx0's cached GL state or
     * inherit an active guest scissor box. */
    EGLContext blit_ctx = eglCreateContext(dpy, cfg, root_ctx, ctx_attrs);
    if (blit_ctx == EGL_NO_CONTEXT) {
        eglDestroyContext(dpy, root_ctx);
        if (dummy != EGL_NO_SURFACE) eglDestroySurface(dpy, dummy);
        eglTerminate(dpy);
        return false;
    }
    if (!eglMakeCurrent(dpy, dummy, dummy, blit_ctx)) {
        eglDestroyContext(dpy, blit_ctx);
        eglDestroyContext(dpy, root_ctx);
        if (dummy != EGL_NO_SURFACE) eglDestroySurface(dpy, dummy);
        eglTerminate(dpy);
        return false;
    }
    glGenFramebuffers(1, &w->blit_src_fbo);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_BLEND);
    glDisable(GL_DITHER);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_STENCIL_TEST);

    if (!eglMakeCurrent(dpy, dummy, dummy, root_ctx)) {
        if (w->blit_src_fbo != 0U) {
            eglMakeCurrent(dpy, dummy, dummy, blit_ctx);
            glDeleteFramebuffers(1, &w->blit_src_fbo);
            w->blit_src_fbo = 0U;
            eglMakeCurrent(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        }
        eglDestroyContext(dpy, blit_ctx);
        eglDestroyContext(dpy, root_ctx);
        if (dummy != EGL_NO_SURFACE) eglDestroySurface(dpy, dummy);
        eglTerminate(dpy);
        return false;
    }
    w->egl_dpy = dpy;
    w->egl_cfg = cfg;
    w->egl_root_ctx = root_ctx;
    w->egl_blit_ctx = blit_ctx;
    w->egl_dummy_surf = dummy;
    w->egl_copy_shared_event =
        (HengeEglCopyMetalSharedEventFn)eglGetProcAddress("eglCopyMetalSharedEventANGLE");
    w->gl_debug_msg_cb =
        (HengeGlDebugMessageCallbackFn)eglGetProcAddress("glDebugMessageCallbackKHR");
    if (w->gl_debug_msg_cb == NULL) {
        w->gl_debug_msg_cb =
            (HengeGlDebugMessageCallbackFn)eglGetProcAddress("glDebugMessageCallback");
    }

    /* Empirically probe ANGLE ES 3.0 sampler wrap-mode support so virgl_renderer_submit_cmd()
     * never triggers GL_INVALID_ENUM (1280) on PIPE_TEX_WRAP_CLAMP_TO_BORDER / MIRROR_CLAMP. */
    GLuint probe_sampler = 0U;
    glGenSamplers(1, &probe_sampler);
    while (glGetError() != GL_NO_ERROR) {}
    glSamplerParameteri(probe_sampler, GL_TEXTURE_WRAP_S, 0x812D /* GL_CLAMP_TO_BORDER */);
    GLenum err_border_wrap = glGetError();
    const GLfloat zero_border[4] = { 0.0f, 0.0f, 0.0f, 0.0f };
    glSamplerParameterfv(probe_sampler, 0x1004 /* GL_TEXTURE_BORDER_COLOR */, zero_border);
    GLenum err_border_col = glGetError();
    w->egl_supports_border_clamp = (err_border_wrap == GL_NO_ERROR && err_border_col == GL_NO_ERROR);
    glSamplerParameteri(probe_sampler, GL_TEXTURE_WRAP_S, 0x8743 /* GL_MIRROR_CLAMP_TO_EDGE */);
    w->egl_supports_mirror_clamp = (glGetError() == GL_NO_ERROR);
    while (glGetError() != GL_NO_ERROR) {}
    glDeleteSamplers(1, &probe_sampler);

    GLint max_vs_ubos = 0, max_fs_ubos = 0, max_ubo_sz = 0, max_samples = 0, num_exts = 0;
    glGetIntegerv(0x8A2B /* GL_MAX_VERTEX_UNIFORM_BLOCKS */, &max_vs_ubos);
    glGetIntegerv(0x8A2D /* GL_MAX_FRAGMENT_UNIFORM_BLOCKS */, &max_fs_ubos);
    glGetIntegerv(0x8A30 /* GL_MAX_UNIFORM_BLOCK_SIZE */, &max_ubo_sz);
    glGetIntegerv(0x8D57 /* GL_MAX_SAMPLES */, &max_samples);
    glGetIntegerv(GL_NUM_EXTENSIONS, &num_exts);
    const char *gl_exts = (const char *)glGetString(GL_EXTENSIONS);
    while (glGetError() != GL_NO_ERROR) {}

    bool has_srgb_ctrl = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_sRGB_write_control");
    bool has_tbo = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_texture_buffer") ||
                   angle_has_gl_extension(gl_exts, num_exts, "GL_OES_texture_buffer");
    bool has_cond_rend = angle_has_gl_extension(gl_exts, num_exts, "GL_NV_conditional_render");
    bool has_rgtc = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_texture_compression_rgtc");
    bool has_draw_idx = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_draw_buffers_indexed") ||
                        angle_has_gl_extension(gl_exts, num_exts, "GL_OES_draw_buffers_indexed");
    bool has_dual_src = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_blend_func_extended");
    bool has_msaa_tex = angle_has_gl_extension(gl_exts, num_exts, "GL_ANGLE_texture_multisample");
    bool has_cb_float = angle_has_gl_extension(gl_exts, num_exts, "GL_EXT_color_buffer_float");

    const char *gl_ven = (const char *)glGetString(GL_VENDOR);
    const char *gl_ver = (const char *)glGetString(GL_VERSION);
    const char *gl_ren = (const char *)glGetString(GL_RENDERER);
    fprintf(stderr, "virgl-worker: ANGLE EGL %d.%d ready: GL_VENDOR='%s' GL_VERSION='%s' GL_RENDERER='%s' (border_clamp=%d mirror_clamp=%d ubos=%d/%d ubo_sz=%d samples=%d dbg=%d)\n",
            (int)major, (int)minor, gl_ven ? gl_ven : "?", gl_ver ? gl_ver : "?", gl_ren ? gl_ren : "?",
            w->egl_supports_border_clamp ? 1 : 0, w->egl_supports_mirror_clamp ? 1 : 0,
            (int)max_vs_ubos, (int)max_fs_ubos, (int)max_ubo_sz, (int)max_samples,
            (w->gl_debug_msg_cb != NULL) ? 1 : 0);
    fprintf(stderr, "virgl-worker: ANGLE exts (n=%d): srgb_ctrl=%d cond_rend=%d tbo=%d rgtc=%d draw_idx=%d dual_src=%d msaa_tex=%d cb_float=%d\n",
            (int)num_exts, has_srgb_ctrl ? 1 : 0, has_cond_rend ? 1 : 0, has_tbo ? 1 : 0,
            has_rgtc ? 1 : 0, has_draw_idx ? 1 : 0, has_dual_src ? 1 : 0,
            has_msaa_tex ? 1 : 0, has_cb_float ? 1 : 0);
    return true;
}

static void angle_teardown_metal_egl(HengeVirglWorker *w) {
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY) {
        return;
    }
    angle_release_all_bindings(w);
    if (w->egl_blit_ctx != EGL_NO_CONTEXT) {
        eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, w->egl_blit_ctx);
        glFinish();
    } else if (w->egl_root_ctx != EGL_NO_CONTEXT) {
        eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, w->egl_root_ctx);
        glFinish();
    }
    if (w->blit_src_fbo != 0U) {
        glDeleteFramebuffers(1, &w->blit_src_fbo);
        w->blit_src_fbo = 0U;
    }
    eglMakeCurrent(w->egl_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    if (w->egl_blit_ctx != EGL_NO_CONTEXT) {
        eglDestroyContext(w->egl_dpy, w->egl_blit_ctx);
        w->egl_blit_ctx = EGL_NO_CONTEXT;
    }
    if (w->egl_root_ctx != EGL_NO_CONTEXT) {
        eglDestroyContext(w->egl_dpy, w->egl_root_ctx);
        w->egl_root_ctx = EGL_NO_CONTEXT;
    }
    if (w->egl_dummy_surf != EGL_NO_SURFACE) {
        eglDestroySurface(w->egl_dpy, w->egl_dummy_surf);
        w->egl_dummy_surf = EGL_NO_SURFACE;
    }
    eglTerminate(w->egl_dpy);
    eglReleaseThread();
    w->egl_dpy = EGL_NO_DISPLAY;
}

static virgl_renderer_gl_context virgl_cb_create_gl_context(void *cookie,
                                                            int scanout_idx,
                                                            struct virgl_renderer_gl_ctx_param *param) {
    HengeVirglWorker *w = (HengeVirglWorker *)cookie;
    (void)scanout_idx;
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY) {
        return NULL;
    }
    EGLint major = (param != NULL && param->major_ver >= 2) ? param->major_ver : 3;
    EGLint minor = (param != NULL && param->minor_ver >= 0) ? param->minor_ver : 0;
    if (major > 3) {
        major = 3;
        minor = 0;
    }
    const EGLint attrs[] = {
        EGL_CONTEXT_MAJOR_VERSION, major,
        EGL_CONTEXT_MINOR_VERSION, minor,
        EGL_NONE
    };
    EGLContext ctx = eglCreateContext(w->egl_dpy, w->egl_cfg, w->egl_root_ctx, attrs);
    if (ctx == EGL_NO_CONTEXT) {
        const EGLint fallback[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE };
        ctx = eglCreateContext(w->egl_dpy, w->egl_cfg, w->egl_root_ctx, fallback);
    }
    return (virgl_renderer_gl_context)ctx;
}

static void virgl_cb_destroy_gl_context(void *cookie, virgl_renderer_gl_context ctx) {
    HengeVirglWorker *w = (HengeVirglWorker *)cookie;
    if (w != NULL && w->egl_dpy != EGL_NO_DISPLAY && ctx != NULL) {
        eglDestroyContext(w->egl_dpy, (EGLContext)ctx);
    }
}

static int virgl_cb_make_current(void *cookie, int scanout_idx, virgl_renderer_gl_context ctx) {
    HengeVirglWorker *w = (HengeVirglWorker *)cookie;
    (void)scanout_idx;
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY) {
        return -1;
    }
    EGLContext egl_ctx = (ctx != NULL) ? (EGLContext)ctx : w->egl_root_ctx;
    EGLSurface surf = (egl_ctx != EGL_NO_CONTEXT) ? w->egl_dummy_surf : EGL_NO_SURFACE;
    if (!eglMakeCurrent(w->egl_dpy, surf, surf, egl_ctx)) {
        return -1;
    }
    if (egl_ctx != EGL_NO_CONTEXT) {
        angle_enable_debug_current(w);
    }
    return 0;
}

static bool angle_blit_scanout_to_iosurface(HengeVirglWorker *w,
                                            uint32_t scanout_id,
                                            uint32_t slot_idx,
                                            uint32_t res_id,
                                            const HengeGpuSwapchainSlot *slot,
                                            void **out_shared_event,
                                            uint64_t *out_signal_value) {
    if (out_shared_event != NULL) *out_shared_event = NULL;
    if (out_signal_value != NULL) *out_signal_value = 0ULL;
    if (w == NULL || w->egl_dpy == EGL_NO_DISPLAY || slot == NULL || slot->iosurface == NULL ||
        scanout_id >= HENGE_VIRTIO_GPU_MAX_SCANOUTS || slot_idx >= HENGE_GPU_SWAPCHAIN_SLOTS) {
        return false;
    }
    struct virgl_renderer_resource_info rinfo;
    memset(&rinfo, 0, sizeof(rinfo));
    if (virgl_renderer_resource_get_info((int)res_id, &rinfo) != 0 || rinfo.tex_id == 0U) {
        return false;
    }

    /* Flush pending guest VirGL draws on whichever context is currently active before
     * switching to our isolated shared blit context so ANGLE Metal submits them first. */
    if (eglGetCurrentContext() != EGL_NO_CONTEXT) {
        glFlush();
    }

    EGLContext blit_ctx = (w->egl_blit_ctx != EGL_NO_CONTEXT) ? w->egl_blit_ctx : w->egl_root_ctx;
    if (!eglMakeCurrent(w->egl_dpy, w->egl_dummy_surf, w->egl_dummy_surf, blit_ctx)) {
        virgl_renderer_force_ctx_0();
        return false;
    }

    HengeAngleSurfaceBinding *b = &w->surface_bindings[scanout_id][slot_idx];
    if (b->iosurface_ref != slot->iosurface ||
        b->alloc_generation != slot->alloc_generation ||
        b->width != slot->width ||
        b->height != slot->height) {
        angle_release_surface_binding(w, b);
        const EGLint surf_attrs[] = {
            EGL_WIDTH, (EGLint)slot->width,
            EGL_HEIGHT, (EGLint)slot->height,
            EGL_IOSURFACE_PLANE_ANGLE, 0,
            EGL_TEXTURE_TARGET, EGL_TEXTURE_2D,
            EGL_TEXTURE_INTERNAL_FORMAT_ANGLE, GL_BGRA_EXT,
            EGL_TEXTURE_FORMAT, EGL_TEXTURE_RGBA,
            EGL_TEXTURE_TYPE_ANGLE, GL_UNSIGNED_BYTE,
            EGL_NONE
        };
        EGLSurface pbuf = eglCreatePbufferFromClientBuffer(
            w->egl_dpy, EGL_IOSURFACE_ANGLE, slot->iosurface, w->egl_cfg, surf_attrs);
        if (pbuf == EGL_NO_SURFACE) {
            fprintf(stderr, "virgl-worker: eglCreatePbufferFromClientBuffer failed (err=0x%x, %ux%u)\n",
                    (unsigned)eglGetError(), slot->width, slot->height);
            virgl_renderer_force_ctx_0();
            return false;
        }
        GLuint dst_tex = 0U;
        glGenTextures(1, &dst_tex);
        glBindTexture(GL_TEXTURE_2D, dst_tex);
        if (!eglBindTexImage(w->egl_dpy, pbuf, EGL_BACK_BUFFER)) {
            fprintf(stderr, "virgl-worker: eglBindTexImage failed (err=0x%x)\n", (unsigned)eglGetError());
            glDeleteTextures(1, &dst_tex);
            eglDestroySurface(w->egl_dpy, pbuf);
            virgl_renderer_force_ctx_0();
            return false;
        }
        GLuint dst_fbo = 0U;
        glGenFramebuffers(1, &dst_fbo);
        glBindFramebuffer(GL_FRAMEBUFFER, dst_fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, dst_tex, 0);
        b->iosurface_ref = slot->iosurface;
        b->alloc_generation = slot->alloc_generation;
        b->pbuffer = pbuf;
        b->tex_id = dst_tex;
        b->fbo_id = dst_fbo;
        b->width = slot->width;
        b->height = slot->height;
    }

    glBindFramebuffer(GL_READ_FRAMEBUFFER, w->blit_src_fbo);
    glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, rinfo.tex_id, 0);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, b->fbo_id);

    GLenum read_status = glCheckFramebufferStatus(GL_READ_FRAMEBUFFER);
    GLenum draw_status = glCheckFramebufferStatus(GL_DRAW_FRAMEBUFFER);
    if (read_status != GL_FRAMEBUFFER_COMPLETE || draw_status != GL_FRAMEBUFFER_COMPLETE) {
        if (w->logged_fbo < 4U) {
            w->logged_fbo++;
            fprintf(stderr, "virgl-worker: incomplete blit FBO (read=0x%x draw=0x%x res=%u tex=%u)\n",
                    (unsigned)read_status, (unsigned)draw_status, res_id, rinfo.tex_id);
        }
        glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);
        virgl_renderer_force_ctx_0();
        return false;
    }

    uint32_t tex_w = (rinfo.width > 0U) ? rinfo.width : slot->width;
    uint32_t tex_h = (rinfo.height > 0U) ? rinfo.height : slot->height;
    uint32_t sx = 0U, sy = 0U, sw = tex_w, sh = tex_h;
    if (henge_virtio_gpu_get_scanout_rect(w->gpu, scanout_id, &sx, &sy, &sw, &sh) == 0) {
        if (sx >= tex_w) sx = 0U;
        if (sy >= tex_h) sy = 0U;
        if (sw == 0U || sw > tex_w - sx) sw = tex_w - sx;
        if (sh == 0U || sh > tex_h - sy) sh = tex_h - sy;
    }
    glDisable(GL_SCISSOR_TEST);
    glBlitFramebuffer((GLint)sx, (GLint)sy, (GLint)(sx + sw), (GLint)(sy + sh),
                      0, 0, (GLint)slot->width, (GLint)slot->height,
                      GL_COLOR_BUFFER_BIT, GL_LINEAR);
    glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, 0, 0);
    glBindFramebuffer(GL_READ_FRAMEBUFFER, 0);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, 0);

    /* Guarantee IOSurface backing store completion before Metal consumer samples it,
     * then restore virglrenderer's ctx0 with its GL state untouched. */
    glFinish();
    virgl_renderer_force_ctx_0();

    uint64_t next_sig = ++w->swapchain_signal_seq;
    if (out_shared_event != NULL) *out_shared_event = NULL;
    if (out_signal_value != NULL) *out_signal_value = next_sig;
    return true;
}
#endif /* HENGE_WORKER_HAS_ANGLE_EGL */
#endif /* HENGE_WORKER_HAS_VIRGL */

static void flush_stale_fences(HengeVirglWorker *w, uint64_t min_generation, bool drop_all) {
    HengePendingFence *drop_head = NULL;
    pthread_mutex_lock(&w->fence_mu);
    HengePendingFence **pp = &w->fence_head;
    HengePendingFence *prev = NULL;
    while (*pp != NULL) {
        HengePendingFence *cur = *pp;
        if (drop_all || cur->generation < min_generation) {
            *pp = cur->next;
            if (w->fence_tail == cur) {
                w->fence_tail = prev;
            }
            if (w->fence_count > 0U) {
                w->fence_count--;
            }
            cur->next = drop_head;
            drop_head = cur;
        } else {
            prev = cur;
            pp = &cur->next;
        }
    }
    pthread_mutex_unlock(&w->fence_mu);

    while (drop_head != NULL) {
        HengePendingFence *pf = drop_head;
        drop_head = pf->next;
        if (w->on_complete != NULL) {
            w->on_complete(w->callback_opaque, pf->cmd_tag, pf->generation, NULL, 0U);
        }
        free_pending_fence(pf);
    }
}

static void complete_or_fence_cmd(HengeVirglWorker *w,
                                  const HengeWorkNode *node,
                                  const uint8_t *resp_bytes,
                                  size_t resp_len,
                                  uint32_t resp_type) {
    bool is_fenced = ((node->flags & HENGE_VIRTIO_GPU_FLAG_FENCE) != 0U) &&
                     (resp_type < 0x1200U);
    bool is_per_ctx = is_fenced &&
                      ((node->flags & HENGE_VIRTIO_GPU_FLAG_INFO_RING_IDX) != 0U) &&
                      (node->ctx_id != 0U);

    if (is_fenced && (w->virgl_initialized || w->defer_fences_for_test)) {
        HengePendingFence *pf = calloc(1U, sizeof(*pf));
        if (pf != NULL) {
            pf->fence_id = node->fence_id;
            pf->generation = node->generation;
            pf->ctx_id = node->ctx_id;
            pf->ring_idx = node->ring_idx;
            pf->per_context = is_per_ctx;
            pf->cmd_tag = node->cmd_tag;
            pf->resp_len = resp_len;
            if (resp_len > 0U) {
                pf->resp_bytes = malloc(resp_len);
                if (pf->resp_bytes != NULL) {
                    memcpy(pf->resp_bytes, resp_bytes, resp_len);
                } else {
                    free(pf);
                    pf = NULL;
                }
            }
        }
        if (pf != NULL) {
            pthread_mutex_lock(&w->fence_mu);
            if (w->fence_tail == NULL) {
                w->fence_head = pf;
                w->fence_tail = pf;
            } else {
                w->fence_tail->next = pf;
                w->fence_tail = pf;
            }
            w->fence_count++;
            pthread_mutex_unlock(&w->fence_mu);

            if (w->defer_fences_for_test && !w->virgl_initialized) {
                return;
            }
#if HENGE_WORKER_HAS_VIRGL
            int fence_rc = -1;
#if HENGE_WORKER_HAS_VIRGL_BLOBS
            if (is_per_ctx) {
                fence_rc = virgl_renderer_context_create_fence(
                    node->ctx_id, VIRGL_RENDERER_FENCE_FLAG_MERGEABLE,
                    (uint32_t)node->ring_idx, node->fence_id);
            } else {
                fence_rc = virgl_renderer_create_fence((int)node->fence_id, node->ctx_id);
            }
#else
            if (!is_per_ctx) {
                fence_rc = virgl_renderer_create_fence((int)node->fence_id, node->ctx_id);
            }
#endif
            if (fence_rc == 0) {
                virgl_renderer_poll();
                return;
            }
            /* Fallback: virgl_renderer fence creation rejected -> retire immediately. */
            retire_fences(w, is_per_ctx, node->ctx_id, node->ring_idx, node->fence_id);
            return;
#endif
        }
    }

    pthread_mutex_lock(&w->mu);
    w->cmds_completed++;
    if (is_fenced) {
        w->fences_retired++;
    }
    pthread_mutex_unlock(&w->mu);

    if (w->on_complete != NULL) {
        w->on_complete(w->callback_opaque, node->cmd_tag, node->generation,
                       resp_bytes, resp_len);
    }
}

static void execute_work_cmd(HengeVirglWorker *w, HengeWorkNode *node) {
    uint8_t stack_resp[32];
    uint8_t *heap_resp = NULL;
    const uint8_t *resp_ptr = stack_resp;
    size_t resp_len = 24U;
    uint32_t resp_type = HENGE_VIRTIO_GPU_RESP_OK_NODATA;

    if (w->gpu == NULL) {
        resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
        write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
        complete_or_fence_cmd(w, node, resp_ptr, resp_len, resp_type);
        return;
    }

    if (node->queue_index == 1U) {
        /* cursorq: UPDATE_CURSOR / MOVE_CURSOR */
        if (node->payload != NULL && node->payload_len >= 28U) {
            uint32_t scanout_id = read_le32(node->payload + 0U);
            uint32_t cx = read_le32(node->payload + 4U);
            uint32_t cy = read_le32(node->payload + 8U);
            uint32_t res_id = read_le32(node->payload + 16U);
            uint32_t hot_x = read_le32(node->payload + 20U);
            uint32_t hot_y = read_le32(node->payload + 24U);
            bool move_only = (node->cmd_type == HENGE_VIRTIO_GPU_CMD_MOVE_CURSOR);
            henge_virtio_gpu_update_cursor(w->gpu, scanout_id, res_id, cx, cy, hot_x, hot_y, move_only);
            if (scanout_id == 0U && w->on_display_event != NULL) {
                w->on_display_event(w->callback_opaque, 0U, true, false);
            }
        }
        write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
        complete_or_fence_cmd(w, node, resp_ptr, resp_len, resp_type);
        return;
    }

    switch ((HengeVirtioGpuCmdType)node->cmd_type) {
        case HENGE_VIRTIO_GPU_CMD_GET_DISPLAY_INFO: {
            heap_resp = calloc(1U, 24U + 16U * 24U);
            if (heap_resp == NULL) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                break;
            }
            resp_type = HENGE_VIRTIO_GPU_RESP_OK_DISPLAY_INFO;
            write_ctrl_hdr(heap_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
                uint32_t dw = 0U, dh = 0U;
                bool den = false;
                if (henge_virtio_gpu_get_display_info(w->gpu, s, &dw, &dh, &den) == 0) {
                    size_t off = 24U + (size_t)s * 24U;
                    memcpy(heap_resp + off + 8U, &dw, 4U);
                    memcpy(heap_resp + off + 12U, &dh, 4U);
                    uint32_t en32 = den ? 1U : 0U;
                    memcpy(heap_resp + off + 16U, &en32, 4U);
                }
            }
            resp_ptr = heap_resp;
            resp_len = 24U + 16U * 24U;
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_GET_EDID: {
            heap_resp = calloc(1U, 24U + 8U + 1024U);
            if (heap_resp == NULL) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                break;
            }
            uint32_t scanout = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            if (henge_virtio_gpu_get_edid(w->gpu, scanout, heap_resp + 32U) == 0) {
                resp_type = HENGE_VIRTIO_GPU_RESP_OK_EDID;
                uint32_t edid_sz = 128U;
                memcpy(heap_resp + 24U, &edid_sz, 4U);
            } else {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_SCANOUT;
            }
            write_ctrl_hdr(heap_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            resp_ptr = heap_resp;
            resp_len = 24U + 8U + 1024U;
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_GET_CAPSET_INFO: {
            uint32_t cap_index = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, 0U, 0U, 0U, 0U, 0U, NULL, 0U);
            uint32_t cap_ids[3];
            uint32_t ncaps = 0U;
            HengeVirtioGpuConfig gcfg;
            memset(&gcfg, 0, sizeof(gcfg));
            (void)henge_virtio_gpu_get_config(w->gpu, &gcfg);
            if ((gcfg.capset_mask & (1U << HENGE_VIRTIO_GPU_CAPSET_VIRGL)) != 0U) {
                cap_ids[ncaps++] = HENGE_VIRTIO_GPU_CAPSET_VIRGL;
            }
            if ((gcfg.capset_mask & (1U << HENGE_VIRTIO_GPU_CAPSET_VIRGL2)) != 0U) {
                cap_ids[ncaps++] = HENGE_VIRTIO_GPU_CAPSET_VIRGL2;
            }
            if ((gcfg.capset_mask & (1U << HENGE_VIRTIO_GPU_CAPSET_VENUS)) != 0U &&
                (w->venus_initialized || !w->virgl_initialized)) {
                cap_ids[ncaps++] = HENGE_VIRTIO_GPU_CAPSET_VENUS;
            }
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_CAPSET_INFO && cap_index < ncaps) {
                uint32_t capset_id = cap_ids[cap_index];
                uint32_t max_ver = 0U;
                uint32_t max_size = 0U;
#if HENGE_WORKER_HAS_VIRGL
                if (w->virgl_initialized) {
                    virgl_renderer_get_cap_set(capset_id, &max_ver, &max_size);
                } else {
                    max_ver = (capset_id == HENGE_VIRTIO_GPU_CAPSET_VENUS) ? 0U
                            : (capset_id == HENGE_VIRTIO_GPU_CAPSET_VIRGL2) ? 2U : 1U;
                    max_size = 64U;
                }
#else
                max_ver = (capset_id == HENGE_VIRTIO_GPU_CAPSET_VENUS) ? 0U
                        : (capset_id == HENGE_VIRTIO_GPU_CAPSET_VIRGL2) ? 2U : 1U;
                max_size = 64U;
#endif
                heap_resp = calloc(1U, 24U + 16U);
                if (heap_resp != NULL) {
                    write_ctrl_hdr(heap_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                    memcpy(heap_resp + 24U, &capset_id, 4U);
                    memcpy(heap_resp + 28U, &max_ver, 4U);
                    memcpy(heap_resp + 32U, &max_size, 4U);
                    resp_ptr = heap_resp;
                    resp_len = 24U + 16U;
                } else {
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                    write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                }
            } else {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            }
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_GET_CAPSET: {
            uint32_t capset_id = (node->payload != NULL && node->payload_len >= 8U)
                ? read_le32(node->payload + 0U)
                : 0U;
            uint32_t capset_ver = (node->payload != NULL && node->payload_len >= 8U)
                ? read_le32(node->payload + 4U)
                : 0U;
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, 0U, 0U, 0U, 0U, 0U, NULL, 0U);
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_CAPSET &&
                (capset_id == HENGE_VIRTIO_GPU_CAPSET_VIRGL ||
                 capset_id == HENGE_VIRTIO_GPU_CAPSET_VIRGL2 ||
                 (capset_id == HENGE_VIRTIO_GPU_CAPSET_VENUS &&
                  (w->venus_initialized || !w->virgl_initialized)))) {
                uint32_t max_ver = 0U;
                uint32_t max_size = 64U;
#if HENGE_WORKER_HAS_VIRGL
                if (w->virgl_initialized) {
                    virgl_renderer_get_cap_set(capset_id, &max_ver, &max_size);
                }
#else
                (void)max_ver;
#endif
                if (max_size > 65536U) {
                    max_size = 65536U;
                }
                heap_resp = calloc(1U, 24U + (size_t)max_size);
                if (heap_resp != NULL) {
                    write_ctrl_hdr(heap_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
#if HENGE_WORKER_HAS_VIRGL
                    if (w->virgl_initialized && max_size > 0U) {
                        virgl_renderer_fill_caps(capset_id, capset_ver, heap_resp + 24U);
#if HENGE_WORKER_HAS_ANGLE_EGL
                        /* Only apply ANGLE ES 3.0 sanitization to VirGL capsets; never mutate Venus caps. */
                        if (capset_id != HENGE_VIRTIO_GPU_CAPSET_VENUS) {
                            uint32_t orig_dual = (max_size >= 308U) ? read_le32(heap_resp + 24U + 276U) : 0U;
                            uint32_t orig_ubos = (max_size >= 308U) ? read_le32(heap_resp + 24U + 296U) : 0U;
                            bool caps_mod = henge_virgl_sanitize_caps(heap_resp + 24U, (size_t)max_size);
                            if (w->logged_caps_sanitized < 2U && max_size >= 308U) {
                                w->logged_caps_sanitized++;
                                uint32_t bset = read_le32(heap_resp + 24U + 260U);
                                uint32_t glsl_lvl = read_le32(heap_resp + 24U + 264U);
                                uint32_t max_so = read_le32(heap_resp + 24U + 272U);
                                uint32_t new_dual = read_le32(heap_resp + 24U + 276U);
                                uint32_t max_rt = read_le32(heap_resp + 24U + 280U);
                                uint32_t max_smp = read_le32(heap_resp + 24U + 284U);
                                uint32_t max_tbo = read_le32(heap_resp + 24U + 292U);
                                uint32_t new_ubos = read_le32(heap_resp + 24U + 296U);
                                fprintf(stderr, "virgl-worker: capset=%u size=%u mod=%d glsl=%u bset=0x%08x rt=%u smp=%u so=%u tbo=%u dual=%u->%u ubos=%u->%u\n",
                                        capset_id, max_size, caps_mod ? 1 : 0, glsl_lvl, bset,
                                        max_rt, max_smp, max_so, max_tbo, orig_dual, new_dual, orig_ubos, new_ubos);
                            }
                        } else if (max_size >= 20U) {
                            uint32_t wire_fmt = read_le32(heap_resp + 24U + 0U);
                            uint32_t vk_xml = read_le32(heap_resp + 24U + 4U);
                            uint32_t cmd_ser = read_le32(heap_resp + 24U + 8U);
                            uint32_t venus_proto = read_le32(heap_resp + 24U + 12U);
                            uint32_t blob0 = read_le32(heap_resp + 24U + 16U);
                            fprintf(stderr, "virgl-worker: capset=4 (venus) size=%u wire_fmt=%u vk_xml=0x%x cmd_ser=%u proto=%u blob0=%u\n",
                                    max_size, wire_fmt, vk_xml, cmd_ser, venus_proto, blob0);
                        }
#endif
                    }
#else
                    (void)capset_ver;
#endif
                    resp_ptr = heap_resp;
                    resp_len = 24U + (size_t)max_size;
                } else {
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                    write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                }
            } else {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            }
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_CTX_CREATE: {
            uint32_t nlen = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload + 0U)
                : 0U;
            uint32_t context_init = (node->payload != NULL && node->payload_len >= 8U)
                ? read_le32(node->payload + 4U)
                : 0U;
            char debug_name[65];
            memset(debug_name, 0, sizeof(debug_name));
            if (nlen > 64U) {
                nlen = 64U;
            }
            if (node->payload != NULL && node->payload_len >= 8U + (size_t)nlen && nlen > 0U) {
                memcpy(debug_name, node->payload + 8U, nlen);
            } else {
                snprintf(debug_name, sizeof(debug_name), "henge-ctx-%u", node->ctx_id);
                nlen = (uint32_t)strlen(debug_name);
            }
            resp_type = (uint32_t)henge_virtio_gpu_ctx_create(w->gpu, node->ctx_id, context_init);
#if HENGE_WORKER_HAS_VIRGL
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                int ctx_rc = 0;
#if HENGE_WORKER_HAS_VIRGL_BLOBS
                if (context_init != 0U) {
                    ctx_rc = virgl_renderer_context_create_with_flags(
                        node->ctx_id, context_init, nlen, debug_name);
                } else if (w->enable_virgl) {
                    ctx_rc = virgl_renderer_context_create(node->ctx_id, nlen, debug_name);
                } else {
                    ctx_rc = EINVAL;
                }
#else
                ctx_rc = w->enable_virgl
                    ? virgl_renderer_context_create(node->ctx_id, nlen, debug_name)
                    : EINVAL;
#endif
                if (ctx_rc != 0) {
                    fprintf(stderr, "virgl-worker: CTX_CREATE failed (ctx=%u init=0x%x name=%s rc=%d)\n",
                            node->ctx_id, context_init, debug_name, ctx_rc);
                    (void)henge_virtio_gpu_process_ctrl(
                        w->gpu, HENGE_VIRTIO_GPU_CMD_CTX_DESTROY, node->ctx_id, 0U, 0U, 0U, 0U, 0U, NULL, 0U);
                    resp_type = (ctx_rc == EINVAL || ctx_rc == -EINVAL)
                        ? HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM
                        : HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                }
            }
#endif
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_CTX_DESTROY: {
            uint32_t capset = henge_virtio_gpu_context_capset(w->gpu, node->ctx_id);
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, 0U, 0U, 0U, 0U, 0U, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                virgl_renderer_context_destroy(node->ctx_id);
            }
            if (capset == HENGE_VIRTIO_GPU_CAPSET_VENUS) {
                fprintf(stderr, "virgl-worker: Venus CTX_DESTROY (ctx=%u resp=0x%x vk_devs=%u)\n",
                        node->ctx_id, resp_type, henge_venus_tracked_device_count());
            }
#else
            (void)capset;
#endif
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_CTX_ATTACH_RESOURCE:
        case HENGE_VIRTIO_GPU_CMD_CTX_DETACH_RESOURCE: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, 0U, 0U, 0U, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                if (node->cmd_type == HENGE_VIRTIO_GPU_CMD_CTX_ATTACH_RESOURCE) {
                    virgl_renderer_ctx_attach_resource((int)node->ctx_id, (int)res_id);
                } else {
                    virgl_renderer_ctx_detach_resource((int)node->ctx_id, (int)res_id);
                }
            }
#endif
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_2D: {
            if (node->payload == NULL || node->payload_len < 16U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t res_id = read_le32(node->payload + 0U);
                uint32_t fmt = read_le32(node->payload + 4U);
                uint32_t rw = read_le32(node->payload + 8U);
                uint32_t rh = read_le32(node->payload + 12U);
                resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                    w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, rw, rh, fmt, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized && w->enable_virgl) {
                    struct virgl_renderer_resource_create_args args;
                    memset(&args, 0, sizeof(args));
                    args.handle = res_id;
                    args.target = 2U; /* PIPE_TEXTURE_2D */
                    args.format = fmt;
                    args.bind = (1U << 1) | (1U << 3); /* VIRGL_BIND_RENDER_TARGET | VIRGL_BIND_SAMPLER_VIEW */
                    args.width = rw;
                    args.height = rh;
                    args.depth = 1U;
                    args.array_size = 1U;
                    args.last_level = 0U;
                    args.nr_samples = 0U;
                    args.flags = 0U;
                    (void)virgl_renderer_resource_create(&args, NULL, 0);
                }
#endif
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_3D: {
            if (node->payload == NULL || node->payload_len < 44U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t res_id = read_le32(node->payload + 0U);
                uint32_t target = read_le32(node->payload + 4U);
                uint32_t fmt = read_le32(node->payload + 8U);
                uint32_t bind = read_le32(node->payload + 12U);
                uint32_t rw = read_le32(node->payload + 16U);
                uint32_t rh = read_le32(node->payload + 20U);
                uint32_t depth = read_le32(node->payload + 24U);
                uint32_t array_sz = read_le32(node->payload + 28U);
                uint32_t last_lvl = read_le32(node->payload + 32U);
                uint32_t nr_samples = read_le32(node->payload + 36U);
                uint32_t rflags = read_le32(node->payload + 40U);
                (void)target; (void)bind; (void)depth; (void)array_sz; (void)last_lvl; (void)nr_samples; (void)rflags;
                resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                    w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, rw, rh, fmt, NULL, 0U);
                if (resp_type != HENGE_VIRTIO_GPU_RESP_OK_NODATA) {
                    if (w->logged_c3d < 8U) {
                        w->logged_c3d++;
                        uint64_t vram_mib = henge_virtio_gpu_vram_used_bytes(w->gpu) >> 20;
                        uint64_t avail_mib = henge_available_memory_bytes() >> 20;
                        fprintf(stderr, "virgl-worker: create_3d rejected (res=%u target=%u fmt=%u %ux%ux%u resp=0x%x vram=%lluM avail=%lluM active=%u)\n",
                                res_id, target, fmt, rw, rh, depth, resp_type,
                                (unsigned long long)vram_mib, (unsigned long long)avail_mib,
                                henge_virtio_gpu_active_resources(w->gpu));
                    }
                }
#if HENGE_WORKER_HAS_VIRGL
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                    struct virgl_renderer_resource_create_args args;
                    memset(&args, 0, sizeof(args));
                    args.handle = res_id;
                    args.target = target;
                    args.format = fmt;
                    args.bind = bind;
                    args.width = rw;
                    args.height = rh;
                    args.depth = depth;
                    args.array_size = array_sz;
                    args.last_level = last_lvl;
                    args.nr_samples = nr_samples;
                    args.flags = rflags;
                    int rc_c3d = virgl_renderer_resource_create(&args, NULL, 0);
                    if (rc_c3d != 0) {
                        if (w->logged_c3d < 8U) {
                            w->logged_c3d++;
                            fprintf(stderr, "virgl-worker: create_3d failed (res=%u target=%u fmt=%u %ux%ux%u rc=%d)\n",
                                    res_id, target, fmt, rw, rh, depth, rc_c3d);
                        }
                        (void)henge_virtio_gpu_process_ctrl(
                            w->gpu, HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF, 0U, res_id, 0U, 0U, 0U, 0U, NULL, 0U);
                        resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                    }
                }
#endif
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            bool was_blob = henge_virtio_gpu_resource_is_blob(w->gpu, res_id);
            bool was_mapped = henge_virtio_gpu_resource_is_mapped(w->gpu, res_id, NULL, NULL);
            bool was_scanout0 = (res_id != 0U &&
                                 res_id == henge_virtio_gpu_scanout_resource(w->gpu, 0U));
            HengeGpuCursorState cur_st;
            bool was_cursor0 = (res_id != 0U &&
                                henge_virtio_gpu_get_cursor_state(w->gpu, 0U, &cur_st) == 0 &&
                                cur_st.resource_id == res_id);
            if (was_mapped) {
                (void)henge_virtio_gpu_set_blob_host_ptr(w->gpu, res_id, NULL, 0ULL);
            }
            if (was_scanout0) {
                /* Detach scanout0 and synchronously clear HvFbDisplay's cached pointer BEFORE
                 * freeing 2D pixels or unmapping blob memory in virglrenderer. */
                (void)henge_virtio_gpu_set_scanout_rect(w->gpu, 0U, 0U, 0U, 0U, 0U, 0U);
                if (w->on_display_event != NULL) {
                    w->on_display_event(w->callback_opaque, 0U, false, true);
                }
            }
            if (was_cursor0) {
                henge_virtio_gpu_update_cursor(w->gpu, 0U, 0U, 0U, 0U, 0U, 0U, false);
                if (w->on_display_event != NULL) {
                    w->on_display_event(w->callback_opaque, 0U, true, false);
                }
            }
            if (was_mapped && w->on_hostmem_unmap != NULL) {
                /* Execute 3-step cross-vCPU TLB shootdown BEFORE virglrenderer frees host memory. */
                (void)w->on_hostmem_unmap(w->callback_opaque, res_id);
            }
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, 0U, 0U, 0U, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized &&
                (w->enable_virgl || was_blob)) {
#if HENGE_WORKER_HAS_VIRGL_BLOBS
                if (was_mapped) {
                    (void)virgl_renderer_resource_unmap(res_id);
                }
#endif
                struct iovec *detached = NULL;
                int detached_n = 0;
                virgl_renderer_resource_detach_iov((int)res_id, &detached, &detached_n);
                virgl_iov_replace(w, res_id, NULL, 0);
                virgl_renderer_resource_unref(res_id);
            }
#else
            (void)was_blob;
#endif
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_ASSIGN_UUID: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            uint8_t uuid[16];
            memset(uuid, 0, sizeof(uuid));
            resp_type = (uint32_t)henge_virtio_gpu_assign_uuid(w->gpu, res_id, uuid);
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_RESOURCE_UUID) {
                heap_resp = calloc(1U, 24U + 16U);
                if (heap_resp != NULL) {
                    write_ctrl_hdr(heap_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                    memcpy(heap_resp + 24U, uuid, 16U);
                    resp_ptr = heap_resp;
                    resp_len = 24U + 16U;
                } else {
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                    write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                }
            } else {
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            }
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_BLOB: {
            /* Payload after 24B hdr: resource_id(4), blob_mem(4), blob_flags(4), nr_entries(4), blob_id(8), size(8) = 32B. */
            if (node->payload == NULL || node->payload_len < 32U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t res_id = read_le32(node->payload + 0U);
                uint32_t blob_mem = read_le32(node->payload + 4U);
                uint32_t blob_flags = read_le32(node->payload + 8U);
                uint64_t blob_id = read_le64(node->payload + 16U);
                uint64_t size = read_le64(node->payload + 24U);
                resp_type = (uint32_t)henge_virtio_gpu_create_blob(
                    w->gpu, node->ctx_id, res_id, blob_mem, blob_flags, blob_id, size);
                if (resp_type != HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->logged_c3d < 8U) {
                    w->logged_c3d++;
                    fprintf(stderr, "virgl-worker: CREATE_BLOB rejected (res=%u ctx=%u mem=%u flags=0x%x size=%llu resp=0x%x vram_used=%llu MiB cap=%u MiB avail=%llu MiB)\n",
                            res_id, node->ctx_id, blob_mem, blob_flags,
                            (unsigned long long)size, resp_type,
                            (unsigned long long)(henge_virtio_gpu_vram_used_bytes(w->gpu) >> 20),
                            w->vram_mib,
                            (unsigned long long)(henge_available_memory_bytes() >> 20));
                }
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA &&
                    node->backing_count > 0U && node->backing != NULL) {
                    (void)henge_virtio_gpu_attach_backing(w->gpu, res_id, node->backing, node->backing_count);
                }
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_VIRGL_BLOBS
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                    struct iovec *iovs = NULL;
                    int valid_iovs = 0;
                    if (node->backing_count > 0U && node->backing != NULL) {
                        iovs = calloc((size_t)node->backing_count, sizeof(*iovs));
                        if (iovs != NULL) {
                            for (uint32_t i = 0U; i < node->backing_count; i++) {
                                if (node->backing[i].host_ptr != NULL && node->backing[i].length > 0U) {
                                    iovs[valid_iovs].iov_base = (void *)(uintptr_t)node->backing[i].host_ptr;
                                    iovs[valid_iovs].iov_len = (size_t)node->backing[i].length;
                                    valid_iovs++;
                                }
                            }
                        }
                    }
                    struct virgl_renderer_resource_create_blob_args bargs;
                    memset(&bargs, 0, sizeof(bargs));
                    bargs.res_handle = res_id;
                    bargs.ctx_id = node->ctx_id;
                    bargs.blob_mem = blob_mem;
                    bargs.blob_flags = blob_flags;
                    bargs.blob_id = blob_id;
                    bargs.size = size;
                    bargs.iovecs = (valid_iovs > 0) ? iovs : NULL;
                    bargs.num_iovs = (uint32_t)valid_iovs;
                    int brc = virgl_renderer_resource_create_blob(&bargs);
                    if (brc == 0) {
                        if (valid_iovs > 0) {
                            virgl_iov_replace(w, res_id, iovs, valid_iovs);
                        } else {
                            free(iovs);
                        }
                    } else {
                        if (w->logged_c3d < 8U) {
                            w->logged_c3d++;
                            fprintf(stderr, "virgl-worker: CREATE_BLOB failed (res=%u ctx=%u mem=%u flags=0x%x blob_id=%llu size=%llu rc=%d)\n",
                                    res_id, node->ctx_id, blob_mem, blob_flags,
                                    (unsigned long long)blob_id, (unsigned long long)size, brc);
                        }
                        free(iovs);
                        (void)henge_virtio_gpu_process_ctrl(
                            w->gpu, HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF, 0U, res_id, 0U, 0U, 0U, 0U, NULL, 0U);
                        resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                    }
                }
#endif
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_MAP_BLOB: {
            /* Payload after 24B hdr: resource_id(4), padding(4), offset(8) = 16B. */
            if (node->payload == NULL || node->payload_len < 16U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
                write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            } else {
                uint32_t res_id = read_le32(node->payload + 0U);
                uint64_t shm_off = read_le64(node->payload + 8U);
                uint32_t map_info = HENGE_VIRTIO_GPU_MAP_CACHE_CACHED;
                resp_type = (uint32_t)henge_virtio_gpu_map_blob(w->gpu, res_id, shm_off, &map_info);
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_MAP_INFO) {
                    /* Note: w->virgl_initialized covers libvirglrenderer initialization in ALL
                     * 3D modes — VirGL, Hybrid, and Venus-only (VIRGL_RENDERER_NO_VIRGL) — because
                     * libvirglrenderer owns virgl_renderer_resource_map() for both VirGL and Venus.
                     * Without an active libvirglrenderer runtime, MAP_BLOB has no host mapping to
                     * expose and must roll back cleanly rather than returning OK with host_ptr=NULL. */
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_VIRGL_BLOBS
                    void *host_ptr = NULL;
                    uint64_t map_size = 0ULL;
                    int mrc = w->virgl_initialized
                        ? virgl_renderer_resource_map(res_id, &host_ptr, &map_size)
                        : -1;
                    if (!w->virgl_initialized || mrc != 0 ||
                        host_ptr == NULL || map_size == 0ULL) {
                        if (w->logged_c3d < 8U) {
                            w->logged_c3d++;
                            fprintf(stderr, "virgl-worker: MAP_BLOB virgl_map failed (res=%u off=0x%llx rc=%d ptr=%p sz=%llu)\n",
                                    res_id, (unsigned long long)shm_off, mrc, host_ptr,
                                    (unsigned long long)map_size);
                        }
                        (void)henge_virtio_gpu_unmap_blob(w->gpu, res_id);
                        resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
                    } else {
                        /* Re-check generation right before installing into the guest SHM BAR
                         * in case vgpu_reset() advanced active_generation while MAP_BLOB was in flight. */
                        pthread_mutex_lock(&w->mu);
                        bool stale_gen = (node->generation < w->active_generation);
                        pthread_mutex_unlock(&w->mu);
                        if (stale_gen) {
                            (void)virgl_renderer_resource_unmap(res_id);
                            (void)henge_virtio_gpu_unmap_blob(w->gpu, res_id);
                            resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
                        } else if (w->on_hostmem_map != NULL &&
                                   w->on_hostmem_map(w->callback_opaque, res_id, shm_off, map_size, host_ptr, 0U, node->generation) != 0) {
                            if (w->logged_c3d < 8U) {
                                w->logged_c3d++;
                                fprintf(stderr, "virgl-worker: MAP_BLOB hostmem_map failed (res=%u off=0x%llx sz=%llu)\n",
                                        res_id, (unsigned long long)shm_off,
                                        (unsigned long long)map_size);
                            }
                            (void)virgl_renderer_resource_unmap(res_id);
                            (void)henge_virtio_gpu_unmap_blob(w->gpu, res_id);
                            resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                        } else {
                            (void)henge_virtio_gpu_set_blob_host_ptr(w->gpu, res_id, host_ptr, map_size);
                        }
                    }
#else
                    (void)henge_virtio_gpu_unmap_blob(w->gpu, res_id);
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
#endif
                }
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_MAP_INFO) {
                    memset(stack_resp, 0, sizeof(stack_resp));
                    write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                    memcpy(stack_resp + 24U, &map_info, 4U);
                    resp_ptr = stack_resp;
                    resp_len = 24U + 8U;
                } else {
                    write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
                }
            }
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_UNMAP_BLOB: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            if (henge_virtio_gpu_resource_is_mapped(w->gpu, res_id, NULL, NULL)) {
                bool was_scanout0 = (res_id != 0U &&
                                     res_id == henge_virtio_gpu_scanout_resource(w->gpu, 0U));
                (void)henge_virtio_gpu_set_blob_host_ptr(w->gpu, res_id, NULL, 0ULL);
                if (was_scanout0 && w->on_display_event != NULL) {
                    /* Synchronously clear HvFbDisplay's cached vgpu_host pointer BEFORE unmap. */
                    w->on_display_event(w->callback_opaque, 0U, false, true);
                }
                if (w->on_hostmem_unmap != NULL) {
                    /* 3-step cross-vCPU TLB shootdown BEFORE virgl_renderer_resource_unmap(). */
                    (void)w->on_hostmem_unmap(w->callback_opaque, res_id);
                }
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_VIRGL_BLOBS
                if (w->virgl_initialized) {
                    (void)virgl_renderer_resource_unmap(res_id);
                }
#endif
            }
            resp_type = (uint32_t)henge_virtio_gpu_unmap_blob(w->gpu, res_id);
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_SET_SCANOUT_BLOB: {
            /* Payload after 24B hdr: rect(16), scanout_id(4), resource_id(4), width(4), height(4),
             * format(4), padding(4), strides[4](16), offsets[4](16) = 72B. */
            if (node->payload == NULL || node->payload_len < 72U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t rx = read_le32(node->payload + 0U);
                uint32_t ry = read_le32(node->payload + 4U);
                uint32_t rw = read_le32(node->payload + 8U);
                uint32_t rh = read_le32(node->payload + 12U);
                uint32_t scanout_id = read_le32(node->payload + 16U);
                uint32_t res_id = read_le32(node->payload + 20U);
                uint32_t b_w = read_le32(node->payload + 24U);
                uint32_t b_h = read_le32(node->payload + 28U);
                uint32_t fmt = read_le32(node->payload + 32U);
                uint32_t stride0 = read_le32(node->payload + 40U);
                uint32_t offset0 = read_le32(node->payload + 56U);
                resp_type = (uint32_t)henge_virtio_gpu_set_scanout_blob(
                    w->gpu, scanout_id, res_id, rx, ry, rw, rh, b_w, b_h, fmt, stride0, offset0);
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA &&
                    scanout_id < HENGE_VIRTIO_GPU_MAX_SCANOUTS) {
                    /* Clear stale VirGL IOSurface front slot so fb_metal presents the live blob scanout. */
                    if (w->swapchains[scanout_id] != NULL) {
                        henge_gpu_swapchain_clear_front(w->swapchains[scanout_id]);
                    }
                    if (scanout_id == 0U && w->on_display_event != NULL) {
                        w->on_display_event(w->callback_opaque, 0U, false, true);
                    }
                }
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_ATTACH_BACKING: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            if (henge_virtio_gpu_attach_backing(w->gpu, res_id, node->backing, node->backing_count) == 0) {
                resp_type = HENGE_VIRTIO_GPU_RESP_OK_NODATA;
#if HENGE_WORKER_HAS_VIRGL
                if (w->virgl_initialized &&
                    (w->enable_virgl || henge_virtio_gpu_resource_is_blob(w->gpu, res_id)) &&
                    node->backing_count > 0U && node->backing != NULL) {
                    struct iovec *iovs = calloc((size_t)node->backing_count, sizeof(*iovs));
                    if (iovs != NULL) {
                        int valid_iovs = 0;
                        for (uint32_t i = 0U; i < node->backing_count; i++) {
                            if (node->backing[i].host_ptr != NULL && node->backing[i].length > 0U) {
                                iovs[valid_iovs].iov_base = (void *)(uintptr_t)node->backing[i].host_ptr;
                                iovs[valid_iovs].iov_len = (size_t)node->backing[i].length;
                                valid_iovs++;
                            }
                        }
                        int rc_iov = (valid_iovs > 0)
                            ? virgl_renderer_resource_attach_iov((int)res_id, iovs, valid_iovs)
                            : -1;
                        if (rc_iov == 0) {
                            virgl_iov_replace(w, res_id, iovs, valid_iovs);
                        } else {
                            if (w->logged_attach < 8U) {
                                w->logged_attach++;
                                fprintf(stderr, "virgl-worker: attach_iov failed (res=%u n=%u valid=%d rc=%d)\n",
                                        res_id, node->backing_count, valid_iovs, rc_iov);
                            }
                            free(iovs);
                        }
                    }
                }
#endif
            } else {
                if (w->logged_attach < 8U) {
                    w->logged_attach++;
                    fprintf(stderr, "virgl-worker: attach_backing failed (res=%u n=%u active=%u)\n",
                            res_id, node->backing_count, henge_virtio_gpu_active_resources(w->gpu));
                }
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_RESOURCE;
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_DETACH_BACKING: {
            uint32_t res_id = (node->payload != NULL && node->payload_len >= 4U)
                ? read_le32(node->payload)
                : 0U;
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, 0U, 0U, 0U, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
            bool detach_virgl = w->virgl_initialized &&
                (w->enable_virgl || henge_virtio_gpu_resource_is_blob(w->gpu, res_id));
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && detach_virgl) {
                struct iovec *detached = NULL;
                int detached_n = 0;
                virgl_renderer_resource_detach_iov((int)res_id, &detached, &detached_n);
                virgl_iov_replace(w, res_id, NULL, 0);
            }
#endif
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_2D: {
            if (node->payload == NULL || node->payload_len < 28U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t rx = read_le32(node->payload + 0U);
                uint32_t ry = read_le32(node->payload + 4U);
                uint32_t rw = read_le32(node->payload + 8U);
                uint32_t rh = read_le32(node->payload + 12U);
                uint64_t off = read_le64(node->payload + 16U);
                uint32_t res_id = read_le32(node->payload + 24U);
                resp_type = (henge_virtio_gpu_transfer_to_host_2d(w->gpu, res_id, rx, ry, rw, rh, off) == 0)
                    ? HENGE_VIRTIO_GPU_RESP_OK_NODATA
                    : HENGE_VIRTIO_GPU_RESP_ERR_INVALID_RESOURCE;
#if HENGE_WORKER_HAS_VIRGL
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized && w->enable_virgl) {
                    struct virgl_box box = { .x = rx, .y = ry, .z = 0U, .w = rw, .h = rh, .d = 1U };
                    (void)virgl_renderer_transfer_write_iov(
                        res_id, 0U, 0, 0U, 0U, &box, off, NULL, 0U);
                }
#endif
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->on_display_event != NULL) {
                    HengeGpuCursorState cur_st;
                    if (henge_virtio_gpu_get_cursor_state(w->gpu, 0U, &cur_st) == 0 &&
                        cur_st.resource_id == res_id && cur_st.visible) {
                        w->on_display_event(w->callback_opaque, 0U, true, false);
                    }
                }
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_3D:
        case HENGE_VIRTIO_GPU_CMD_TRANSFER_FROM_HOST_3D: {
            if (node->payload == NULL || node->payload_len < 48U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t bx = read_le32(node->payload + 0U);
                uint32_t by = read_le32(node->payload + 4U);
                uint32_t bz = read_le32(node->payload + 8U);
                uint32_t bw = read_le32(node->payload + 12U);
                uint32_t bh = read_le32(node->payload + 16U);
                uint32_t bd = read_le32(node->payload + 20U);
                uint64_t off = read_le64(node->payload + 24U);
                uint32_t res_id = read_le32(node->payload + 32U);
                uint32_t level = read_le32(node->payload + 36U);
                uint32_t stride = read_le32(node->payload + 40U);
                uint32_t layer_stride = read_le32(node->payload + 44U);
                (void)bx; (void)by; (void)bz; (void)bw; (void)bh; (void)bd;
                (void)off; (void)level; (void)stride; (void)layer_stride;
                resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                    w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, bw, bh, 0U, NULL, 0U);
#if HENGE_WORKER_HAS_VIRGL
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && w->virgl_initialized) {
                    struct virgl_box box = { .x = bx, .y = by, .z = bz, .w = bw, .h = bh, .d = bd };
                    int rc = (node->cmd_type == HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_3D)
                        ? virgl_renderer_transfer_write_iov(
                              res_id, node->ctx_id, (int)level, stride, layer_stride, &box, off, NULL, 0U)
                        : virgl_renderer_transfer_read_iov(
                              res_id, node->ctx_id, level, stride, layer_stride, &box, off, NULL, 0);
                    if (rc != 0) {
                        resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
                    }
                }
#endif
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_SUBMIT_3D: {
            if (node->payload == NULL || node->payload_len < 4U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t cmd_bytes = read_le32(node->payload + 0U);
                if ((cmd_bytes & 3U) != 0U || (size_t)cmd_bytes > node->payload_len - 4U) {
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
                } else {
                    const uint8_t *cmd_buf = node->payload + 4U;
                    resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                        w->gpu, node->cmd_type, node->ctx_id, 0U, 0U, 0U, 0U, 0U, cmd_buf, (size_t)cmd_bytes);
#if HENGE_WORKER_HAS_VIRGL
                    if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA &&
                        w->virgl_initialized && cmd_bytes > 0U) {
                        uint32_t *aligned_cmd = malloc(cmd_bytes);
                        if (aligned_cmd == NULL) {
                            resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                        } else {
                            memcpy(aligned_cmd, cmd_buf, cmd_bytes);
#if HENGE_WORKER_HAS_ANGLE_EGL
                            if (henge_virtio_gpu_context_capset(w->gpu, node->ctx_id) != HENGE_VIRTIO_GPU_CAPSET_VENUS) {
                                uint32_t sanitized = henge_virgl_sanitize_cmd_stream(
                                    aligned_cmd, (size_t)(cmd_bytes / 4U),
                                    w->egl_supports_border_clamp, w->egl_supports_mirror_clamp);
                                uint32_t blend_sanitized = henge_virgl_sanitize_blend_stream(
                                    aligned_cmd, (size_t)(cmd_bytes / 4U));
                                if ((sanitized > 0U || blend_sanitized > 0U) && w->logged_sanitized < 4U) {
                                    w->logged_sanitized++;
                                    fprintf(stderr, "virgl-worker: sanitized %u sampler wrap(s) + %u dual-src blend(s) for ES 3.0 (ctx=%u)\n",
                                            sanitized, blend_sanitized, node->ctx_id);
                                }
                            }
#endif
                            int rc_sub = virgl_renderer_submit_cmd(aligned_cmd, (int)node->ctx_id, (int)(cmd_bytes / 4U));
                            if (rc_sub != 0) {
                                if (w->logged_sub < 8U) {
                                    w->logged_sub++;
                                    uint32_t ndw = cmd_bytes / 4U;
                                    fprintf(stderr, "virgl-worker: submit_cmd failed (ctx=%u bytes=%u ndw=%u hdr0=0x%08x rc=%d)\n",
                                            node->ctx_id, cmd_bytes, ndw, aligned_cmd[0], rc_sub);
                                    if (w->logged_sub <= 2U) {
                                        uint32_t off = 0U;
                                        uint32_t seen = 0U;
                                        uint32_t printed = 0U;
                                        uint32_t printed_draws = 0U;
                                        uint32_t prev_off = 0U;
                                        uint32_t prev_h = 0U;
                                        while (off < ndw) {
                                            uint32_t h = aligned_cmd[off];
                                            uint32_t clen = h >> 16;
                                            uint32_t cobj = (h >> 8) & 0xFFU;
                                            uint32_t ccmd = h & 0xFFU;
                                            if (off + 1U + clen > ndw) {
                                                fprintf(stderr, "virgl-worker:   [off=%u #%u] TRUNCATED hdr=0x%08x (cmd=%u obj=%u len=%u ndw=%u)\n",
                                                        off, seen, h, ccmd, cobj, clen, ndw);
                                                break;
                                            }
                                            bool is_draw = (ccmd == 8U);
                                            bool want_print = (is_draw && printed_draws < 4U) ||
                                                              (printed < 10U && (ccmd == 1U || seen < 2U));
                                            if (want_print) {
                                                if ((ccmd == 1U || is_draw) && seen > 0U) {
                                                    fprintf(stderr, "virgl-worker:   [prev off=%u] hdr=0x%08x (cmd=%u obj=%u len=%u)\n",
                                                            prev_off, prev_h, prev_h & 0xFFU, (prev_h >> 8) & 0xFFU, prev_h >> 16);
                                                }
                                                fprintf(stderr, "virgl-worker:   [off=%u #%u] hdr=0x%08x (cmd=%u obj=%u len=%u)",
                                                        off, seen, h, ccmd, cobj, clen);
                                                uint32_t dump_n = (clen < 14U) ? clen : 14U;
                                                for (uint32_t k = 1U; k <= dump_n; k++) {
                                                    fprintf(stderr, " w%u=0x%08x", k, aligned_cmd[off + k]);
                                                }
                                                fprintf(stderr, "\n");
                                                if (is_draw) {
                                                    printed_draws++;
                                                } else {
                                                    printed++;
                                                }
                                            }
                                            prev_off = off;
                                            prev_h = h;
                                            off += 1U + clen;
                                            seen++;
                                        }
                                    }
                                }
                                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
                            }
                            free(aligned_cmd);
                        }
                    }
#endif
                }
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_SET_SCANOUT: {
            if (node->payload == NULL || node->payload_len < 24U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t rx = read_le32(node->payload + 0U);
                uint32_t ry = read_le32(node->payload + 4U);
                uint32_t rw = read_le32(node->payload + 8U);
                uint32_t rh = read_le32(node->payload + 12U);
                uint32_t scanout_id = read_le32(node->payload + 16U);
                uint32_t res_id = read_le32(node->payload + 20U);
                resp_type = (uint32_t)henge_virtio_gpu_set_scanout_rect(
                    w->gpu, scanout_id, res_id, rx, ry, rw, rh);
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA &&
                    scanout_id < HENGE_VIRTIO_GPU_MAX_SCANOUTS) {
                    if (w->virgl_initialized && w->enable_virgl && res_id != 0U && rw > 0U && rh > 0U &&
                        w->swapchains[scanout_id] != NULL) {
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_ANGLE_EGL
                        bool dims_changed = false;
                        for (uint32_t bi = 0U; bi < HENGE_GPU_SWAPCHAIN_SLOTS; bi++) {
                            HengeAngleSurfaceBinding *sb = &w->surface_bindings[scanout_id][bi];
                            if (sb->iosurface_ref != NULL &&
                                (sb->width != rw || sb->height != rh)) {
                                dims_changed = true;
                                break;
                            }
                        }
                        if (dims_changed) {
                            angle_release_scanout_bindings(w, scanout_id);
                        }
#endif
                        if (henge_gpu_swapchain_resize(w->swapchains[scanout_id], rw, rh, false) == 0) {
                            uint32_t slot_idx = 0U;
                            HengeGpuSwapchainSlot slot;
                            if (henge_gpu_swapchain_acquire_back(w->swapchains[scanout_id], &slot_idx, &slot) == 0) {
                                void *shared_ev = NULL;
                                uint64_t sig = 0ULL;
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_ANGLE_EGL
                                if (angle_blit_scanout_to_iosurface(w, scanout_id, slot_idx, res_id, &slot, &shared_ev, &sig)) {
                                    (void)henge_gpu_swapchain_publish(w->swapchains[scanout_id], slot_idx, shared_ev, sig, slot.is_srgb);
                                }
#else
                                sig = ++w->swapchain_signal_seq;
                                (void)henge_gpu_swapchain_publish(w->swapchains[scanout_id], slot_idx, shared_ev, sig, slot.is_srgb);
#endif
                            }
                        }
                    }
                    if (scanout_id == 0U && w->on_display_event != NULL) {
                        w->on_display_event(w->callback_opaque, 0U, false, true);
                    }
                }
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        case HENGE_VIRTIO_GPU_CMD_RESOURCE_FLUSH: {
            if (node->payload == NULL || node->payload_len < 20U) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM;
            } else {
                uint32_t rw = read_le32(node->payload + 8U);
                uint32_t rh = read_le32(node->payload + 12U);
                uint32_t res_id = read_le32(node->payload + 16U);
                resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                    w->gpu, node->cmd_type, node->ctx_id, res_id, 0U, rw, rh, 0U, NULL, 0U);
                if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA) {
                    if (w->virgl_initialized) {
                        pthread_mutex_lock(&w->mu);
                        w->flushes_3d++;
                        pthread_mutex_unlock(&w->mu);
                        henge_gpu_telemetry_inc_3d_flushes();
                        if (w->enable_virgl) {
                            for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
                                if (res_id == henge_virtio_gpu_scanout_resource(w->gpu, s) &&
                                    w->swapchains[s] != NULL &&
                                    !henge_virtio_gpu_resource_is_mapped(w->gpu, res_id, NULL, NULL)) {
                                    uint32_t slot_idx = 0U;
                                    HengeGpuSwapchainSlot slot;
                                    if (henge_gpu_swapchain_acquire_back(w->swapchains[s], &slot_idx, &slot) == 0) {
                                        void *shared_ev = NULL;
                                        uint64_t sig = 0ULL;
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_ANGLE_EGL
                                        if (angle_blit_scanout_to_iosurface(w, s, slot_idx, res_id, &slot, &shared_ev, &sig)) {
                                            if (w->logged_blit == 0U) {
                                                w->logged_blit = 1U;
                                                fprintf(stderr, "virgl-worker: first 3D IOSurface blit succeeded (scanout=%u res=%u %ux%u)\n",
                                                        s, res_id, slot.width, slot.height);
                                            }
                                            (void)henge_gpu_swapchain_publish(w->swapchains[s], slot_idx, shared_ev, sig, slot.is_srgb);
                                        }
#else
                                        sig = ++w->swapchain_signal_seq;
                                        (void)henge_gpu_swapchain_publish(w->swapchains[s], slot_idx, shared_ev, sig, slot.is_srgb);
#endif
                                    }
                                }
                            }
                        }
                    }
                    if (res_id == henge_virtio_gpu_scanout_resource(w->gpu, 0U) &&
                        w->on_display_event != NULL) {
                        w->on_display_event(w->callback_opaque, 0U, false, false);
                    }
                }
            }
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
        }

        default:
            resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
            write_ctrl_hdr(stack_resp, resp_type, node->flags, node->fence_id, node->ctx_id, node->ring_idx);
            break;
    }

    complete_or_fence_cmd(w, node, resp_ptr, resp_len, resp_type);
    free(heap_resp);
}

static void *virgl_worker_thread_main(void *arg) {
    HengeVirglWorker *w = (HengeVirglWorker *)arg;

#if HENGE_WORKER_HAS_VIRGL
    bool virgl_ok = false;
    bool venus_ok = false;
    if (w->enable_virgl || w->enable_venus) {
        /* virgl_renderer_init() stores the callbacks pointer without copying it, so
         * the struct must live on the heap inside HengeVirglWorker for the full lifetime. */
        memset(&w->virgl_cbs, 0, sizeof(w->virgl_cbs));
#if HENGE_WORKER_HAS_VIRGL_BLOBS
        w->virgl_cbs.version = 3;
        w->virgl_cbs.write_context_fence = virgl_cb_write_context_fence;
#else
        w->virgl_cbs.version = 1;
#endif
        w->virgl_cbs.write_fence = virgl_cb_write_fence;

        /* Ensure virglrenderer/Venus os_create_anonymous_file() uses writable iOS container TMPDIR. */
        const char *xdg_dir = getenv("XDG_RUNTIME_DIR");
        if (xdg_dir == NULL || xdg_dir[0] == '\0') {
            const char *tmp_dir = getenv("TMPDIR");
            if (tmp_dir != NULL && tmp_dir[0] != '\0') {
                (void)setenv("XDG_RUNTIME_DIR", tmp_dir, 0);
            }
        }

        /* Keep all virglrenderer + ANGLE Metal GL calls strictly single-threaded on virgl_thread
         * (VIRGL_RENDERER_THREAD_SYNC spawns a second thread that collides on EGLSurface). */
        int flags = w->enable_virgl ? VIRGL_RENDERER_USE_GLES : 0;
        bool try_venus = false;
#if HENGE_WORKER_HAS_VENUS
        if (w->enable_venus) {
            HengeVulkanActiveIcd selected_icd = henge_venus_prepare_active_icd();
            if (selected_icd != HENGE_VK_ICD_ACTIVE_NONE) {
                try_venus = true;
                flags |= VIRGL_RENDERER_VENUS;
#if defined(VIRGL_RENDERER_NO_VIRGL)
                if (!w->enable_virgl) {
                    flags |= VIRGL_RENDERER_NO_VIRGL;
                }
#endif
                fprintf(stderr, "virgl-worker: Vulkan ICD selected: %s (pref=%d, ios26_apple7=%d)\n",
                        henge_venus_active_icd_name(),
                        (int)henge_venus_get_icd_preference(),
                        henge_venus_is_host_kosmickrisp_capable() ? 1 : 0);
            } else {
                fprintf(stderr, "virgl-worker: no Vulkan ICD framework loaded; Venus inactive (falling back to %s)\n",
                        w->enable_virgl ? "VirGL 3D" : "2D KMS");
            }
        }
#endif
        if (w->enable_virgl || try_venus) {
#if HENGE_WORKER_HAS_ANGLE_EGL
            bool egl_ok = w->enable_virgl ? angle_init_metal_egl(w) : true;
            if (egl_ok && w->enable_virgl) {
                w->virgl_cbs.create_gl_context = virgl_cb_create_gl_context;
                w->virgl_cbs.destroy_gl_context = virgl_cb_destroy_gl_context;
                w->virgl_cbs.make_current = virgl_cb_make_current;
            }
            int init_rc = egl_ok ? virgl_renderer_init(w, flags, &w->virgl_cbs) : -1;
#if HENGE_WORKER_HAS_VENUS
            if (init_rc != 0 && try_venus && w->enable_virgl && egl_ok) {
                fprintf(stderr, "virgl-worker: Venus init failed (rc=%d); retrying VirGL 3D without Venus\n", init_rc);
                virgl_renderer_cleanup(w);
                try_venus = false;
                flags &= ~VIRGL_RENDERER_VENUS;
                init_rc = virgl_renderer_init(w, flags, &w->virgl_cbs);
            }
#endif
            if (init_rc == 0) {
                virgl_ok = true;
                venus_ok = try_venus;
                /* Arm GL_KHR_debug only after startup format/sampler probes complete so
                 * ANGLE's per-context validation message budget is reserved for runtime errors. */
                if (w->enable_virgl) {
                    w->egl_debug_armed = true;
                    w->logged_gl_debug = 0U;
                    angle_enable_debug_current(w);
                }
                fprintf(stderr, "virgl-worker: initialized libvirglrenderer%s on virgl_thread (flags=0x%x, venus=%d, vram=%u MiB)\n",
                        w->enable_virgl ? " + ANGLE Metal" : " (Venus-only)",
                        flags, venus_ok ? 1 : 0, w->vram_mib);
            } else {
                angle_teardown_metal_egl(w);
                fprintf(stderr, "virgl-worker: ANGLE Metal / virgl_renderer_init failed; staying on 2D KMS fallback\n");
            }
#else
            if (virgl_renderer_init(w, flags, &w->virgl_cbs) == 0) {
                virgl_ok = true;
                venus_ok = try_venus;
                fprintf(stderr, "virgl-worker: initialized libvirglrenderer on dedicated virgl_thread (flags=0x%x, venus=%d, vram=%u MiB)\n",
                        flags, venus_ok ? 1 : 0, w->vram_mib);
            } else {
                fprintf(stderr, "virgl-worker: virgl_renderer_init failed; staying on 2D KMS fallback\n");
            }
#endif
        }
    }
#else
    bool virgl_ok = false;
    bool venus_ok = false;
#endif

    pthread_mutex_lock(&w->mu);
    w->virgl_initialized = virgl_ok;
    w->venus_initialized = venus_ok;
    w->init_done = true;
    pthread_cond_broadcast(&w->drain_cv);

    for (;;) {
        while (!w->stop && w->q_head == NULL) {
#if HENGE_WORKER_HAS_VIRGL
            uint32_t pending_f = 0U;
            if (w->virgl_initialized) {
                pthread_mutex_lock(&w->fence_mu);
                pending_f = w->fence_count;
                pthread_mutex_unlock(&w->fence_mu);
            }
            if (pending_f > 0U) {
                struct timespec ts;
                clock_gettime(CLOCK_REALTIME, &ts);
                ts.tv_nsec += 2000000L; /* 2 ms poll cadence while fences are in flight */
                if (ts.tv_nsec >= 1000000000L) {
                    ts.tv_sec += 1;
                    ts.tv_nsec -= 1000000000L;
                }
                (void)pthread_cond_timedwait(&w->cv, &w->mu, &ts);
                if (w->q_head == NULL && !w->stop) {
                    pthread_mutex_unlock(&w->mu);
                    virgl_renderer_poll();
                    pthread_mutex_lock(&w->mu);
                }
                continue;
            }
#endif
            pthread_cond_wait(&w->cv, &w->mu);
        }

        if (w->stop && w->q_head == NULL) {
            break;
        }

        HengeWorkNode *node = w->q_head;
        w->q_head = node->next;
        if (w->q_head == NULL) {
            w->q_tail = NULL;
        }
        if (w->q_depth > 0U) {
            w->q_depth--;
        }
        uint64_t active_gen = w->active_generation;
        pthread_mutex_unlock(&w->mu);

        if (node->kind == HENGE_WORK_RESET) {
            flush_stale_fences(w, node->generation, false);
            if (w->gpu != NULL) {
                henge_virtio_gpu_reset(w->gpu);
            }
            for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
                if (w->swapchains[s] != NULL) {
                    henge_gpu_swapchain_clear_front(w->swapchains[s]);
                }
            }
            if (w->on_display_event != NULL) {
                w->on_display_event(w->callback_opaque, 0U, false, true);
            }
#if HENGE_WORKER_HAS_VIRGL && HENGE_WORKER_HAS_ANGLE_EGL
            angle_release_all_bindings(w);
#endif
            for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
                if (w->swapchains[s] != NULL) {
                    henge_gpu_swapchain_destroy(w->swapchains[s]);
                    w->swapchains[s] = henge_gpu_swapchain_create();
                }
            }
#if HENGE_WORKER_HAS_VIRGL
            if (w->virgl_initialized) {
                virgl_renderer_reset();
                virgl_iov_clear_all(w);
            }
#endif
            pthread_mutex_lock(&w->mu);
            w->resets_processed++;
            pthread_mutex_unlock(&w->mu);
        } else if (node->kind == HENGE_WORK_MEMPR) {
#if HENGE_WORKER_HAS_VIRGL
            if (w->virgl_initialized) {
                virgl_renderer_poll();
                if (w->enable_virgl) {
                    virgl_renderer_force_ctx_0();
                }
            }
#endif
        } else if (node->kind == HENGE_WORK_DRAIN) {
#if HENGE_WORKER_HAS_VIRGL
            if (w->virgl_initialized) {
                virgl_renderer_poll();
                if (w->enable_virgl) {
                    virgl_renderer_force_ctx_0();
                }
            }
#endif
            pthread_mutex_lock(&w->mu);
            if (node->generation > w->drain_epoch_done) {
                w->drain_epoch_done = node->generation;
            }
            pthread_cond_broadcast(&w->drain_cv);
            pthread_mutex_unlock(&w->mu);
        } else {
            if (node->generation < active_gen) {
                if (w->on_complete != NULL) {
                    w->on_complete(w->callback_opaque, node->cmd_tag, node->generation, NULL, 0U);
                }
            } else {
                execute_work_cmd(w, node);
            }
        }

        free_work_node(node);
        pthread_mutex_lock(&w->mu);
    }

    pthread_mutex_unlock(&w->mu);

    flush_stale_fences(w, 0ULL, true);
#if HENGE_WORKER_HAS_VIRGL
#if HENGE_WORKER_HAS_ANGLE_EGL
    angle_release_all_bindings(w);
#endif
    if (w->virgl_initialized) {
        /* Destroy all live VirGL & Venus contexts/resources before virgl_renderer_cleanup()
         * so vkr_context/VkDevice/VkDeviceMemory blobs and GL textures are freed on VM stop. */
        uint32_t vk_before_reset = w->enable_venus ? henge_venus_tracked_device_count() : 0U;
        virgl_renderer_reset();
        uint32_t vk_after_reset = w->enable_venus ? henge_venus_tracked_device_count() : 0U;
        virgl_renderer_cleanup(w);
        uint32_t vk_after_cleanup = w->enable_venus ? henge_venus_tracked_device_count() : 0U;
        if (w->enable_venus && (vk_before_reset > 0U || vk_after_reset > 0U || vk_after_cleanup > 0U)) {
            fprintf(stderr, "virgl-worker: Venus teardown vk_devs: before_reset=%u after_reset=%u after_cleanup=%u\n",
                    vk_before_reset, vk_after_reset, vk_after_cleanup);
        }
        virgl_iov_clear_all(w);
        pthread_mutex_lock(&w->mu);
        w->virgl_initialized = false;
        w->venus_initialized = false;
        pthread_mutex_unlock(&w->mu);
    }
#if HENGE_WORKER_HAS_ANGLE_EGL
    angle_teardown_metal_egl(w);
#endif
#endif
    return NULL;
}

HengeVirglWorker *henge_virgl_worker_create(const HengeVirglWorkerConfig *cfg) {
    if (cfg == NULL || cfg->gpu == NULL) {
        return NULL;
    }

    HengeVirglWorker *w = calloc(1U, sizeof(*w));
    if (w == NULL) {
        return NULL;
    }

    pthread_mutex_init(&w->mu, NULL);
    pthread_cond_init(&w->cv, NULL);
    pthread_cond_init(&w->drain_cv, NULL);
    pthread_mutex_init(&w->fence_mu, NULL);

    w->gpu = cfg->gpu;
    w->enable_virgl = cfg->enable_virgl;
    w->enable_venus = cfg->enable_venus;
    w->defer_fences_for_test = cfg->defer_fences_for_test;
    w->vram_mib = (cfg->vram_mib >= HENGE_GPU_MIN_VRAM_CAP_MIB &&
                   cfg->vram_mib <= HENGE_GPU_MAX_VRAM_CAP_MIB)
        ? cfg->vram_mib
        : 512U;
    henge_venus_set_vram_cap_bytes((uint64_t)w->vram_mib * 1024ULL * 1024ULL);
    w->callback_opaque = cfg->callback_opaque;
    w->on_complete = cfg->on_complete;
    w->on_display_event = cfg->on_display_event;
    w->on_hostmem_map = cfg->on_hostmem_map;
    w->on_hostmem_unmap = cfg->on_hostmem_unmap;
    for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
        w->swapchains[s] = henge_gpu_swapchain_create();
    }

    /* iOS secondary pthreads default to a 512 KiB stack, which ANGLE's GLSL->MSL compiler
     * and virglrenderer's TGSI translator easily overflow. Allocate an 8 MiB stack explicitly. */
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    (void)pthread_attr_setstacksize(&attr, HENGE_VIRGL_THREAD_STACK_SZ);
    int create_rc = pthread_create(&w->thread, &attr, virgl_worker_thread_main, w);
    pthread_attr_destroy(&attr);
    if (create_rc != 0) {
        for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
            henge_gpu_swapchain_destroy(w->swapchains[s]);
            w->swapchains[s] = NULL;
        }
        pthread_mutex_destroy(&w->fence_mu);
        pthread_cond_destroy(&w->drain_cv);
        pthread_cond_destroy(&w->cv);
        pthread_mutex_destroy(&w->mu);
        free(w);
        return NULL;
    }
    w->thread_started = true;

    pthread_mutex_lock(&w->mu);
    while (!w->init_done) {
        pthread_cond_wait(&w->drain_cv, &w->mu);
    }
    pthread_mutex_unlock(&w->mu);
    return w;
}

void henge_virgl_worker_destroy(HengeVirglWorker *worker) {
    if (worker == NULL) {
        return;
    }
    henge_virgl_unregister_active_worker(worker);

    pthread_mutex_lock(&worker->mu);
    worker->stop = true;
    pthread_cond_broadcast(&worker->cv);
    pthread_cond_broadcast(&worker->drain_cv);
    pthread_mutex_unlock(&worker->mu);

    if (worker->thread_started) {
        pthread_join(worker->thread, NULL);
        worker->thread_started = false;
    }
    if (worker->enable_venus) {
        uint32_t orphaned_devs = 0U;
        uint32_t orphaned_insts = 0U;
        (void)henge_venus_reclaim_orphaned_handles(&orphaned_devs, &orphaned_insts);
        if (orphaned_devs > 0U || orphaned_insts > 0U) {
            fprintf(stderr, "virgl-worker: warning: reclaimed orphaned Venus handles after teardown (devs=%u insts=%u, dev_c=%u dev_d=%u, inst_c=%u inst_d=%u)\n",
                    orphaned_devs, orphaned_insts,
                    atomic_load_explicit(&g_venus_dev_creates, memory_order_acquire),
                    atomic_load_explicit(&g_venus_dev_destroys, memory_order_acquire),
                    atomic_load_explicit(&g_venus_inst_creates, memory_order_acquire),
                    atomic_load_explicit(&g_venus_inst_destroys, memory_order_acquire));
        }
    }

    while (worker->q_head != NULL) {
        HengeWorkNode *node = worker->q_head;
        worker->q_head = node->next;
        free_work_node(node);
    }
    flush_stale_fences(worker, 0ULL, true);
    for (uint32_t s = 0U; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
        henge_gpu_swapchain_destroy(worker->swapchains[s]);
        worker->swapchains[s] = NULL;
    }

    pthread_mutex_destroy(&worker->fence_mu);
    pthread_cond_destroy(&worker->drain_cv);
    pthread_cond_destroy(&worker->cv);
    pthread_mutex_destroy(&worker->mu);
    free(worker);
}

bool henge_virgl_worker_is_virgl_active(const HengeVirglWorker *worker) {
    return worker != NULL && worker->virgl_initialized;
}

bool henge_virgl_worker_is_venus_active(const HengeVirglWorker *worker) {
    return worker != NULL && worker->venus_initialized;
}

bool henge_virgl_worker_supports_blobs(const HengeVirglWorker *worker) {
    return worker != NULL && worker->virgl_initialized && (HENGE_WORKER_HAS_VIRGL_BLOBS != 0);
}

uint32_t henge_virgl_worker_num_capsets(const HengeVirglWorker *worker) {
    if (worker == NULL || !worker->virgl_initialized) {
        return 0U;
    }
    uint32_t n = 0U;
    if (worker->enable_virgl) {
        n += 2U;
    }
    if (worker->venus_initialized) {
        n += 1U;
    }
    return n;
}

void henge_virgl_worker_signal_fence(HengeVirglWorker *worker,
                                     bool per_context,
                                     uint32_t ctx_id,
                                     uint8_t ring_idx,
                                     uint64_t fence_id) {
    retire_fences(worker, per_context, ctx_id, ring_idx, fence_id);
}

int henge_virgl_worker_enqueue(HengeVirglWorker *worker, const HengeVirglCommand *cmd) {
    if (worker == NULL || cmd == NULL) {
        return -1;
    }
    if (cmd->payload_len > HENGE_VIRGL_MAX_PAYLOAD_LEN ||
        (cmd->payload_len > 0U && cmd->payload == NULL)) {
        return -1;
    }
    if (cmd->backing_count > HENGE_VIRGL_MAX_BACKING ||
        (cmd->backing_count > 0U && cmd->backing == NULL)) {
        return -1;
    }

    HengeWorkNode *node = calloc(1U, sizeof(*node));
    if (node == NULL) {
        return -1;
    }
    node->kind = HENGE_WORK_CMD;
    node->queue_index = cmd->queue_index;
    node->cmd_type = cmd->cmd_type;
    node->flags = cmd->flags;
    node->fence_id = cmd->fence_id;
    node->ctx_id = cmd->ctx_id;
    node->ring_idx = cmd->ring_idx;
    node->generation = cmd->generation;
    node->cmd_tag = cmd->cmd_tag;

    if (cmd->payload_len > 0U) {
        node->payload = malloc(cmd->payload_len);
        if (node->payload == NULL) {
            free_work_node(node);
            return -1;
        }
        memcpy(node->payload, cmd->payload, cmd->payload_len);
        node->payload_len = cmd->payload_len;
    }
    if (cmd->backing_count > 0U) {
        node->backing = malloc((size_t)cmd->backing_count * sizeof(*node->backing));
        if (node->backing == NULL) {
            free_work_node(node);
            return -1;
        }
        memcpy(node->backing, cmd->backing, (size_t)cmd->backing_count * sizeof(*node->backing));
        node->backing_count = cmd->backing_count;
    }

    pthread_mutex_lock(&worker->mu);
    if (worker->stop || worker->q_depth >= HENGE_VIRGL_MAX_QUEUE_DEPTH) {
        pthread_mutex_unlock(&worker->mu);
        free_work_node(node);
        return -1;
    }
    if (worker->q_tail == NULL) {
        worker->q_head = node;
        worker->q_tail = node;
    } else {
        worker->q_tail->next = node;
        worker->q_tail = node;
    }
    worker->q_depth++;
    worker->cmds_enqueued++;
    pthread_cond_signal(&worker->cv);
    pthread_mutex_unlock(&worker->mu);
    return 0;
}

void henge_virgl_worker_advance_generation(HengeVirglWorker *worker, uint64_t new_generation) {
    if (worker == NULL) {
        return;
    }
    pthread_mutex_lock(&worker->mu);
    if (new_generation > worker->active_generation) {
        worker->active_generation = new_generation;
    }
    pthread_mutex_unlock(&worker->mu);
}

int henge_virgl_worker_enqueue_reset(HengeVirglWorker *worker, uint64_t new_generation) {
    if (worker == NULL) {
        return -1;
    }
    HengeWorkNode *node = calloc(1U, sizeof(*node));
    if (node == NULL) {
        return -1;
    }
    node->kind = HENGE_WORK_RESET;
    node->generation = new_generation;

    pthread_mutex_lock(&worker->mu);
    if (worker->stop) {
        pthread_mutex_unlock(&worker->mu);
        free_work_node(node);
        return -1;
    }
    if (new_generation > worker->active_generation) {
        worker->active_generation = new_generation;
    }
    if (worker->q_tail == NULL) {
        worker->q_head = node;
        worker->q_tail = node;
    } else {
        worker->q_tail->next = node;
        worker->q_tail = node;
    }
    worker->q_depth++;
    pthread_cond_signal(&worker->cv);
    pthread_mutex_unlock(&worker->mu);
    return 0;
}

int henge_virgl_worker_drain(HengeVirglWorker *worker, uint32_t timeout_ms) {
    if (worker == NULL) {
        return 0;
    }
    HengeWorkNode *node = calloc(1U, sizeof(*node));
    if (node == NULL) {
        return -1;
    }
    node->kind = HENGE_WORK_DRAIN;

    pthread_mutex_lock(&worker->mu);
    if (worker->stop) {
        pthread_mutex_unlock(&worker->mu);
        free_work_node(node);
        return 0;
    }
    uint64_t target_epoch = ++worker->drain_epoch_req;
    node->generation = target_epoch;
    if (worker->q_tail == NULL) {
        worker->q_head = node;
        worker->q_tail = node;
    } else {
        worker->q_tail->next = node;
        worker->q_tail = node;
    }
    worker->q_depth++;
    pthread_cond_signal(&worker->cv);

    int rc = 0;
    if (timeout_ms == 0U) {
        while (!worker->stop && worker->drain_epoch_done < target_epoch) {
            pthread_cond_wait(&worker->drain_cv, &worker->mu);
        }
    } else {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_sec += (time_t)(timeout_ms / 1000U);
        ts.tv_nsec += (long)(timeout_ms % 1000U) * 1000000L;
        if (ts.tv_nsec >= 1000000000L) {
            ts.tv_sec += 1;
            ts.tv_nsec -= 1000000000L;
        }
        while (!worker->stop && worker->drain_epoch_done < target_epoch) {
            int wrc = pthread_cond_timedwait(&worker->drain_cv, &worker->mu, &ts);
            if (wrc == ETIMEDOUT) {
                rc = -1;
                break;
            }
        }
    }
    pthread_mutex_unlock(&worker->mu);
    return rc;
}

void henge_virgl_worker_get_stats(const HengeVirglWorker *worker,
                                  HengeVirglWorkerStats *out_stats) {
    if (out_stats == NULL) {
        return;
    }
    memset(out_stats, 0, sizeof(*out_stats));
    if (worker == NULL) {
        return;
    }
    HengeVirglWorker *mut = (HengeVirglWorker *)worker;
    pthread_mutex_lock(&mut->mu);
    out_stats->cmds_enqueued = mut->cmds_enqueued;
    out_stats->cmds_completed = mut->cmds_completed;
    out_stats->fences_retired = mut->fences_retired;
    out_stats->resets_processed = mut->resets_processed;
    out_stats->flushes_3d = mut->flushes_3d;
    out_stats->pending_queue_depth = mut->q_depth;
    out_stats->virgl_initialized = mut->virgl_initialized;
    pthread_mutex_unlock(&mut->mu);

    pthread_mutex_lock(&mut->fence_mu);
    out_stats->pending_fence_count = mut->fence_count;
    pthread_mutex_unlock(&mut->fence_mu);
}

int henge_virgl_worker_get_front_surface(const HengeVirglWorker *worker,
                                         uint32_t scanout_id,
                                         HengeGpuSwapchainSlot *out_slot) {
    if (worker == NULL || out_slot == NULL || scanout_id >= HENGE_VIRTIO_GPU_MAX_SCANOUTS) {
        return -1;
    }
    if (worker->swapchains[scanout_id] == NULL) {
        return -1;
    }
    return henge_gpu_swapchain_get_front(worker->swapchains[scanout_id], out_slot);
}

int henge_virgl_worker_notify_memory_pressure(HengeVirglWorker *worker) {
    if (worker == NULL) {
        return 0;
    }
    HengeWorkNode *node = calloc(1U, sizeof(*node));
    if (node == NULL) {
        return -1;
    }
    node->kind = HENGE_WORK_MEMPR;
    pthread_mutex_lock(&worker->mu);
    if (worker->stop) {
        pthread_mutex_unlock(&worker->mu);
        free_work_node(node);
        return 0;
    }
    if (worker->q_tail == NULL) {
        worker->q_head = node;
        worker->q_tail = node;
    } else {
        worker->q_tail->next = node;
        worker->q_tail = node;
    }
    worker->q_depth++;
    pthread_cond_signal(&worker->cv);
    pthread_mutex_unlock(&worker->mu);
    return 0;
}

static uint32_t sanitize_pipe_tex_wrap(uint32_t wrap,
                                       bool allow_border_clamp,
                                       bool allow_mirror_clamp) {
    /* PIPE_TEX_WRAP_CLAMP_TO_EDGE = 2, CLAMP_TO_BORDER = 3,
     * MIRROR_CLAMP = 5, MIRROR_CLAMP_TO_EDGE = 6, MIRROR_CLAMP_TO_BORDER = 7. */
    if (!allow_border_clamp && (wrap == 3U || wrap == 7U)) {
        return 2U;
    }
    if (!allow_mirror_clamp && (wrap == 5U || wrap == 6U || wrap == 7U)) {
        return 2U;
    }
    return wrap;
}

uint32_t henge_virgl_sanitize_cmd_stream(uint32_t *cmds,
                                         size_t ndw,
                                         bool allow_border_clamp,
                                         bool allow_mirror_clamp) {
    if (cmds == NULL || ndw == 0U || (allow_border_clamp && allow_mirror_clamp)) {
        return 0U;
    }
    uint32_t rewritten = 0U;
    size_t off = 0U;
    while (off < ndw) {
        uint32_t h = cmds[off];
        uint32_t clen = h >> 16;
        uint32_t cobj = (h >> 8) & 0xFFU;
        uint32_t ccmd = h & 0xFFU;
        if ((size_t)clen > ndw - off - 1U) {
            break;
        }
        /* VIRGL_CCMD_CREATE_OBJECT (1), VIRGL_OBJECT_SAMPLER_STATE (7), length 9. */
        if (ccmd == 1U && cobj == 7U && clen == 9U) {
            uint32_t s0 = cmds[off + 2U];
            uint32_t ws = sanitize_pipe_tex_wrap((s0 >> 0U) & 0x7U, allow_border_clamp, allow_mirror_clamp);
            uint32_t wt = sanitize_pipe_tex_wrap((s0 >> 3U) & 0x7U, allow_border_clamp, allow_mirror_clamp);
            uint32_t wr = sanitize_pipe_tex_wrap((s0 >> 6U) & 0x7U, allow_border_clamp, allow_mirror_clamp);
            uint32_t new_s0 = (s0 & ~0x1FFU) | ws | (wt << 3U) | (wr << 6U);
            if (new_s0 != s0) {
                cmds[off + 2U] = new_s0;
                rewritten++;
            }
        }
        off += 1U + (size_t)clen;
    }
    return rewritten;
}

bool henge_virgl_sanitize_caps(void *caps_buf, size_t caps_len) {
    /*
     * struct virgl_caps_v1 (embedded at offset 0 of both VIRGL v1 [308B] and
     * VIRGL2 v2 [1408B] capsets):
     *   dword  0: max_version
     *   dwords 1..64: sampler/render/depthstencil/vertexbuffer format bitmasks (4 * 16)
     *   dword 65: virgl_caps_bool_set1 bset (offset 260)
     *   dword 66: glsl_level (offset 264)
     *   dword 67: max_texture_array_layers (offset 268)
     *   dword 68: max_streamout_buffers (offset 272)
     *   dword 69: max_dual_source_render_targets (offset 276)
     *   dword 70: max_render_targets (offset 280)
     *   dword 71: max_samples (offset 284)
     *   dword 72: prim_mask (offset 288)
     *   dword 73: max_tbo_size (offset 292)
     *   dword 74: max_uniform_blocks (offset 296)
     *   dword 75: max_viewports (offset 300)
     *   dword 76: max_texture_gather_components (offset 304)
     */
    const size_t kGlslLevelOffset = 66U * 4U; /* 264 */
    const size_t kDualSrcOffset = 69U * 4U;   /* 276 */
    const size_t kMaxUboOffset = 74U * 4U;    /* 296 */
    if (caps_buf == NULL || caps_len < 308U) {
        return false;
    }
    uint8_t *bytes = (uint8_t *)caps_buf;
    bool modified = false;
    uint32_t dual_src = read_le32(bytes + kDualSrcOffset);
    if (dual_src != 0U) {
        uint32_t zero = 0U;
        memcpy(bytes + kDualSrcOffset, &zero, sizeof(zero));
        modified = true;
    }
    /*
     * ANGLE Metal reports the ES 3.0 minimum of 12 uniform blocks per stage,
     * which virglrenderer forwards as v1.max_uniform_blocks = 12 (max + 1 - 1).
     * Guest Mesa Gallium reserves constant buffer slot 0 for default uniforms,
     * leaving 11 UBO slots (< 12) and downgrading the guest from OpenGL ES 3.0
     * to OpenGL ES 2.0 / OpenGL 2.1 with GL_MAX_UNIFORM_BLOCK_SIZE = 0.
     * Raising 12 -> 13 restores 12 guest UBO slots and native OpenGL ES 3.0.
     */
    uint32_t glsl_level = read_le32(bytes + kGlslLevelOffset);
    uint32_t max_ubos = read_le32(bytes + kMaxUboOffset);
    if (glsl_level >= 130U && max_ubos == 12U) {
        uint32_t lifted = 13U;
        memcpy(bytes + kMaxUboOffset, &lifted, sizeof(lifted));
        modified = true;
    }
    return modified;
}

static uint32_t sanitize_pipe_blend_factor(uint32_t factor) {
    /* Map dual-source factors (SRC1_COLOR/ALPHA, INV_SRC1_COLOR/ALPHA) to single-source. */
    switch (factor) {
        case 0x09U: return 0x02U; /* SRC1_COLOR -> SRC_COLOR */
        case 0x0AU: return 0x03U; /* SRC1_ALPHA -> SRC_ALPHA */
        case 0x19U: return 0x12U; /* INV_SRC1_COLOR -> INV_SRC_COLOR */
        case 0x1AU: return 0x13U; /* INV_SRC1_ALPHA -> INV_SRC_ALPHA */
        default:    return factor;
    }
}

uint32_t henge_virgl_sanitize_blend_stream(uint32_t *cmds, size_t ndw) {
    if (cmds == NULL || ndw == 0U) {
        return 0U;
    }
    uint32_t rewritten = 0U;
    size_t off = 0U;
    while (off < ndw) {
        uint32_t h = cmds[off];
        uint32_t clen = h >> 16;
        uint32_t cobj = (h >> 8) & 0xFFU;
        uint32_t ccmd = h & 0xFFU;
        if ((size_t)clen > ndw - off - 1U) {
            break;
        }
        /* VIRGL_CCMD_CREATE_OBJECT (1), VIRGL_OBJECT_BLEND (1), length 11 (w4..w11 = S2[0..7]). */
        if (ccmd == 1U && cobj == 1U && clen == 11U) {
            bool modified = false;
            for (size_t rt = 0U; rt < 8U; rt++) {
                uint32_t s2 = cmds[off + 4U + rt];
                uint32_t rsrc = sanitize_pipe_blend_factor((s2 >> 4U) & 0x1FU);
                uint32_t rdst = sanitize_pipe_blend_factor((s2 >> 9U) & 0x1FU);
                uint32_t asrc = sanitize_pipe_blend_factor((s2 >> 17U) & 0x1FU);
                uint32_t adst = sanitize_pipe_blend_factor((s2 >> 22U) & 0x1FU);
                uint32_t mask = (0x1FU << 4U) | (0x1FU << 9U) | (0x1FU << 17U) | (0x1FU << 22U);
                uint32_t new_s2 = (s2 & ~mask) | (rsrc << 4U) | (rdst << 9U) | (asrc << 17U) | (adst << 22U);
                if (new_s2 != s2) {
                    cmds[off + 4U + rt] = new_s2;
                    modified = true;
                }
            }
            if (modified) {
                rewritten++;
            }
        }
        off += 1U + (size_t)clen;
    }
    return rewritten;
}

void henge_virgl_register_active_worker(HengeVirglWorker *worker) {
    pthread_mutex_lock(&g_active_worker_mu);
    g_active_worker = worker;
    pthread_mutex_unlock(&g_active_worker_mu);
}

void henge_virgl_unregister_active_worker(HengeVirglWorker *worker) {
    pthread_mutex_lock(&g_active_worker_mu);
    if (g_active_worker == worker) {
        g_active_worker = NULL;
    }
    pthread_mutex_unlock(&g_active_worker_mu);
}

void henge_virgl_drain_active_worker(uint32_t timeout_ms) {
    pthread_mutex_lock(&g_active_worker_mu);
    HengeVirglWorker *w = g_active_worker;
    if (w != NULL) {
        (void)henge_virgl_worker_drain(w, timeout_ms);
    }
    pthread_mutex_unlock(&g_active_worker_mu);
}

void henge_virgl_notify_active_memory_pressure(void) {
    pthread_mutex_lock(&g_active_worker_mu);
    HengeVirglWorker *w = g_active_worker;
    if (w != NULL) {
        (void)henge_virgl_worker_notify_memory_pressure(w);
    }
    pthread_mutex_unlock(&g_active_worker_mu);
}

bool henge_virgl_active_worker_is_venus_active(void) {
    pthread_mutex_lock(&g_active_worker_mu);
    HengeVirglWorker *w = g_active_worker;
    bool active = (w != NULL) && henge_virgl_worker_is_venus_active(w);
    pthread_mutex_unlock(&g_active_worker_mu);
    return active;
}

/* ===================== Multi-Threaded Venus Lifecycle Gate & Vulkan Loader ===================== */

static pthread_mutex_t      g_venus_pause_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t       g_venus_pause_cv = PTHREAD_COND_INITIALIZER;
static atomic_bool          g_venus_paused = false;
static uint32_t             g_venus_active_submits = 0U;
static atomic_uint_fast64_t g_venus_vram_cap_bytes = (512ULL * 1024ULL * 1024ULL);

#define HENGE_VENUS_DRAIN_STACK_SZ       (2U * 1024U * 1024U)
#define HENGE_VENUS_DESTROY_WAIT_MS      250U
typedef int32_t (*HengeVkDeviceWaitIdleFn)(void *device);
typedef void (*HengeVkDestroyDeviceFn)(void *device, const void *pAlloc);
typedef void (*HengeVkDestroyInstanceFn)(void *instance, const void *pAlloc);
typedef struct HengeTrackedVkDevice {
    struct HengeTrackedVkDevice *next;
    void                        *device;
    HengeVkDeviceWaitIdleFn      wait_idle;
    HengeVkDestroyDeviceFn       destroy_dev;
    HengeVkDestroyDeviceFn       pending_destroy_fn;
    const void                  *pending_destroy_alloc;
    bool                         draining;
    bool                         drain_done;
    bool                         pending_destroy;
    bool                         need_wait_idle;
} HengeTrackedVkDevice;

typedef struct HengeTrackedVkInstance {
    struct HengeTrackedVkInstance *next;
    void                          *instance;
    HengeVkDestroyInstanceFn       destroy_inst;
    HengeVkDestroyInstanceFn       pending_destroy_fn;
    const void                    *pending_destroy_alloc;
    bool                           pending_destroy;
    bool                           from_orphan_reclaim;
} HengeTrackedVkInstance;

/* Protected by g_venus_pause_mu (no Vulkan calls are ever executed while holding the lock). */
static HengeTrackedVkDevice   *g_venus_devices_head = NULL;
static HengeTrackedVkInstance *g_venus_instances_head = NULL;
static uint32_t                g_venus_untracked_live_devices = 0U;
static uint32_t                g_venus_draining_devices = 0U;
static bool                    g_venus_drain_pending = false;

static void venus_make_deadline(struct timespec *out_ts, uint32_t timeout_ms) {
    clock_gettime(CLOCK_REALTIME, out_ts);
    uint64_t add_ns = (uint64_t)timeout_ms * 1000000ULL;
    uint64_t total_ns = (uint64_t)out_ts->tv_nsec + add_ns;
    out_ts->tv_sec += (time_t)(total_ns / 1000000000ULL);
    out_ts->tv_nsec = (long)(total_ns % 1000000000ULL);
}

static bool venus_deadline_expired(const struct timespec *deadline) {
    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    return (now.tv_sec > deadline->tv_sec) ||
           (now.tv_sec == deadline->tv_sec && now.tv_nsec >= deadline->tv_nsec);
}

static void *venus_drain_thread_main(void *arg) {
    (void)arg;
    for (;;) {
        void *dev = NULL;
        HengeVkDeviceWaitIdleFn wi = NULL;
        pthread_mutex_lock(&g_venus_pause_mu);
        for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
            if (cur->draining && !cur->drain_done && cur->device != NULL && cur->wait_idle != NULL) {
                cur->drain_done = true;
                dev = cur->device;
                wi = cur->wait_idle;
                break;
            }
        }
        pthread_mutex_unlock(&g_venus_pause_mu);
        if (dev == NULL) {
            break;
        }
        (void)wi(dev);
    }

    HengeTrackedVkInstance *deferred_insts = NULL;
    uint32_t preserved_orphan_insts = 0U;

    pthread_mutex_lock(&g_venus_pause_mu);
    for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
        if (cur->draining) {
            cur->draining = false;
            cur->drain_done = false;
        }
    }
    /* Keep g_venus_draining_devices > 0 while draining any deferred VkDevice destructions so
     * parent VkInstances are guaranteed to outlive every child VkDevice drain and destroy. */
    for (;;) {
        HengeTrackedVkDevice *deferred_devs = NULL;
        HengeTrackedVkDevice **dpp = &g_venus_devices_head;
        while (*dpp != NULL) {
            HengeTrackedVkDevice *cur = *dpp;
            if (cur->pending_destroy) {
                *dpp = cur->next;
                cur->next = deferred_devs;
                deferred_devs = cur;
            } else {
                dpp = &cur->next;
            }
        }
        if (deferred_devs == NULL) {
            break;
        }
        pthread_mutex_unlock(&g_venus_pause_mu);
        uint32_t undestroyed_devs = 0U;
        while (deferred_devs != NULL) {
            HengeTrackedVkDevice *cur = deferred_devs;
            deferred_devs = cur->next;
            if (cur->need_wait_idle && cur->wait_idle != NULL && cur->device != NULL) {
                (void)cur->wait_idle(cur->device);
            }
            HengeVkDestroyDeviceFn fn = (cur->pending_destroy_fn != NULL)
                ? cur->pending_destroy_fn
                : cur->destroy_dev;
            if (fn != NULL && cur->device != NULL) {
                uint32_t destroys = atomic_fetch_add_explicit(&g_venus_dev_destroys, 1U, memory_order_acq_rel) + 1U;
                uint32_t creates = atomic_load_explicit(&g_venus_dev_creates, memory_order_acquire);
                fprintf(stderr, "virgl-worker: vkDestroyDevice deferred dev=%p (creates=%u destroys=%u)\n",
                        cur->device, creates, destroys);
                fn(cur->device, cur->pending_destroy_alloc);
            } else if (cur->device != NULL) {
                undestroyed_devs++;
            }
            free(cur);
        }
        pthread_mutex_lock(&g_venus_pause_mu);
        g_venus_untracked_live_devices += undestroyed_devs;
    }

    bool safe_for_orphan_insts = (g_venus_untracked_live_devices == 0U && g_venus_devices_head == NULL);
    HengeTrackedVkInstance **ipp = &g_venus_instances_head;
    while (*ipp != NULL) {
        HengeTrackedVkInstance *cur = *ipp;
        if (cur->pending_destroy) {
            if (!cur->from_orphan_reclaim || safe_for_orphan_insts) {
                *ipp = cur->next;
                cur->next = deferred_insts;
                deferred_insts = cur;
            } else {
                cur->pending_destroy = false;
                cur->from_orphan_reclaim = false;
                preserved_orphan_insts++;
                ipp = &cur->next;
            }
        } else {
            ipp = &cur->next;
        }
    }
    if (g_venus_draining_devices > 0U) {
        g_venus_draining_devices--;
    }
    pthread_cond_broadcast(&g_venus_pause_cv);
    pthread_mutex_unlock(&g_venus_pause_mu);

    if (preserved_orphan_insts > 0U) {
        fprintf(stderr, "virgl-worker: warning: preserved %u orphaned VkInstance(s) because live untracked/undestroyed VkDevice(s) remain\n",
                preserved_orphan_insts);
    }

    while (deferred_insts != NULL) {
        HengeTrackedVkInstance *cur = deferred_insts;
        deferred_insts = cur->next;
        HengeVkDestroyInstanceFn fn = (cur->pending_destroy_fn != NULL)
            ? cur->pending_destroy_fn
            : cur->destroy_inst;
        if (fn != NULL && cur->instance != NULL) {
            uint32_t destroys = atomic_fetch_add_explicit(&g_venus_inst_destroys, 1U, memory_order_acq_rel) + 1U;
            uint32_t creates = atomic_load_explicit(&g_venus_inst_creates, memory_order_acquire);
            fprintf(stderr, "virgl-worker: vkDestroyInstance deferred inst=%p (creates=%u destroys=%u)\n",
                    cur->instance, creates, destroys);
            fn(cur->instance, cur->pending_destroy_alloc);
        }
        free(cur);
    }
    return NULL;
}

static void venus_spawn_drain_thread_locked(void) {
    if (g_venus_draining_devices > 0U) {
        return;
    }
    bool has_devices = false;
    for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
        if (cur->device != NULL && cur->wait_idle != NULL && !cur->draining) {
            has_devices = true;
            break;
        }
    }
    if (!has_devices) {
        return;
    }
    for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
        if (cur->device != NULL && cur->wait_idle != NULL) {
            cur->draining = true;
            cur->drain_done = false;
        }
    }
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    (void)pthread_attr_setstacksize(&attr, HENGE_VENUS_DRAIN_STACK_SZ);
    g_venus_draining_devices++;
    pthread_t tid;
    if (pthread_create(&tid, &attr, venus_drain_thread_main, NULL) != 0) {
        for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
            cur->draining = false;
            cur->drain_done = false;
        }
        g_venus_draining_devices--;
        pthread_cond_broadcast(&g_venus_pause_cv);
    }
    pthread_attr_destroy(&attr);
}

void henge_venus_gate_pause(uint32_t timeout_ms) {
    struct timespec deadline;
    venus_make_deadline(&deadline, timeout_ms);

    /* 1. Block all new vkQueueSubmit* calls and wait (bounded by timeout_ms) for active submits. */
    pthread_mutex_lock(&g_venus_pause_mu);
    atomic_store_explicit(&g_venus_paused, true, memory_order_release);
    while (g_venus_active_submits > 0U) {
        if (timeout_ms == 0U || venus_deadline_expired(&deadline)) {
            break;
        }
        int wrc = pthread_cond_timedwait(&g_venus_pause_cv, &g_venus_pause_mu, &deadline);
        if (wrc != 0 && wrc != EINTR) {
            break;
        }
    }

    /* 2. Drain active VkDevices via vkDeviceWaitIdle() off the lifecycle thread, bounded by
     *    the remaining deadline. If an in-flight submit outlived the deadline, arm
     *    g_venus_drain_pending so henge_venus_gate_end_submit() triggers the drain as soon as
     *    the last submit retires while still paused. */
    if (g_venus_active_submits == 0U) {
        g_venus_drain_pending = false;
        venus_spawn_drain_thread_locked();
    } else {
        g_venus_drain_pending = true;
    }
    while (g_venus_draining_devices > 0U) {
        if (timeout_ms == 0U || venus_deadline_expired(&deadline)) {
            break;
        }
        int wrc = pthread_cond_timedwait(&g_venus_pause_cv, &g_venus_pause_mu, &deadline);
        if (wrc != 0 && wrc != EINTR) {
            break;
        }
    }
    pthread_mutex_unlock(&g_venus_pause_mu);
}

void henge_venus_gate_resume(void) {
    pthread_mutex_lock(&g_venus_pause_mu);
    g_venus_drain_pending = false;
    atomic_store_explicit(&g_venus_paused, false, memory_order_release);
    pthread_cond_broadcast(&g_venus_pause_cv);
    pthread_mutex_unlock(&g_venus_pause_mu);
}

bool henge_venus_gate_is_paused(void) {
    return atomic_load_explicit(&g_venus_paused, memory_order_acquire);
}

void henge_venus_gate_begin_submit(void) {
    pthread_mutex_lock(&g_venus_pause_mu);
    /* Wait while paused OR while an async vkDeviceWaitIdle() drain is still finishing so
     * vkQueueSubmit* never races concurrently with vkDeviceWaitIdle(). */
    while (atomic_load_explicit(&g_venus_paused, memory_order_acquire) ||
           g_venus_draining_devices > 0U) {
        pthread_cond_wait(&g_venus_pause_cv, &g_venus_pause_mu);
    }
    g_venus_active_submits++;
    pthread_mutex_unlock(&g_venus_pause_mu);
}

void henge_venus_gate_end_submit(void) {
    pthread_mutex_lock(&g_venus_pause_mu);
    if (g_venus_active_submits > 0U) {
        g_venus_active_submits--;
        if (g_venus_active_submits == 0U) {
            if (g_venus_drain_pending && atomic_load_explicit(&g_venus_paused, memory_order_acquire)) {
                g_venus_drain_pending = false;
                venus_spawn_drain_thread_locked();
            }
            pthread_cond_broadcast(&g_venus_pause_cv);
        }
    }
    pthread_mutex_unlock(&g_venus_pause_mu);
}

uint32_t henge_venus_tracked_device_count(void) {
    uint32_t count = 0U;
    pthread_mutex_lock(&g_venus_pause_mu);
    for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
        if (cur->device != NULL) {
            count++;
        }
    }
    count += g_venus_untracked_live_devices;
    pthread_mutex_unlock(&g_venus_pause_mu);
    return count;
}

uint32_t henge_venus_tracked_instance_count(void) {
    uint32_t count = 0U;
    pthread_mutex_lock(&g_venus_pause_mu);
    for (HengeTrackedVkInstance *cur = g_venus_instances_head; cur != NULL; cur = cur->next) {
        if (cur->instance != NULL) {
            count++;
        }
    }
    pthread_mutex_unlock(&g_venus_pause_mu);
    return count;
}

uint32_t henge_venus_reclaim_orphaned_handles(uint32_t *out_devices, uint32_t *out_instances) {
    HengeTrackedVkDevice   *reclaim_devs = NULL;
    HengeTrackedVkInstance *reclaim_insts = NULL;
    uint32_t dev_count = 0U;
    uint32_t inst_count = 0U;

    pthread_mutex_lock(&g_venus_pause_mu);
    if (g_venus_draining_devices > 0U) {
        struct timespec deadline;
        venus_make_deadline(&deadline, HENGE_VENUS_DESTROY_WAIT_MS);
        while (g_venus_draining_devices > 0U) {
            if (venus_deadline_expired(&deadline)) {
                break;
            }
            int wrc = pthread_cond_timedwait(&g_venus_pause_cv, &g_venus_pause_mu, &deadline);
            if (wrc != 0 && wrc != EINTR) {
                break;
            }
        }
    }
    if (g_venus_draining_devices > 0U) {
        /* A detached drain/destroy thread is still active after the bounded wait. Defer all
         * remaining orphaned devices and parent instances to that thread so vkDestroyInstance
         * never executes while any child VkDevice is still draining or being destroyed. */
        for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
            if (cur->device != NULL) {
                if (!cur->pending_destroy) {
                    cur->pending_destroy = true;
                    cur->pending_destroy_fn = cur->destroy_dev;
                    cur->pending_destroy_alloc = NULL;
                    cur->need_wait_idle = !cur->draining;
                }
                dev_count++;
            }
        }
        for (HengeTrackedVkInstance *cur = g_venus_instances_head; cur != NULL; cur = cur->next) {
            if (cur->instance != NULL) {
                if (!cur->pending_destroy) {
                    cur->pending_destroy = true;
                    cur->from_orphan_reclaim = true;
                    cur->pending_destroy_fn = cur->destroy_inst;
                    cur->pending_destroy_alloc = NULL;
                }
                inst_count++;
            }
        }
        pthread_mutex_unlock(&g_venus_pause_mu);
        if (out_devices != NULL) {
            *out_devices = dev_count;
        }
        if (out_instances != NULL) {
            *out_instances = inst_count;
        }
        return dev_count + inst_count;
    }

    reclaim_devs = g_venus_devices_head;
    g_venus_devices_head = NULL;
    pthread_mutex_unlock(&g_venus_pause_mu);

    /* Host safety net: destroy every orphaned VkDevice first, and only destroy parent
     * VkInstances if every child VkDevice was tracked and destroyed cleanly. */
    uint32_t undestroyed_devs = 0U;
    while (reclaim_devs != NULL) {
        HengeTrackedVkDevice *cur = reclaim_devs;
        reclaim_devs = cur->next;
        if (cur->wait_idle != NULL && cur->device != NULL) {
            (void)cur->wait_idle(cur->device);
        }
        HengeVkDestroyDeviceFn fn = (cur->pending_destroy_fn != NULL)
            ? cur->pending_destroy_fn
            : cur->destroy_dev;
        if (fn != NULL && cur->device != NULL) {
            fn(cur->device, cur->pending_destroy_alloc);
            atomic_fetch_add_explicit(&g_venus_dev_destroys, 1U, memory_order_acq_rel);
            dev_count++;
        } else if (cur->device != NULL) {
            undestroyed_devs++;
        }
        free(cur);
    }

    uint32_t preserved_insts = 0U;
    pthread_mutex_lock(&g_venus_pause_mu);
    g_venus_untracked_live_devices += undestroyed_devs;
    if (g_venus_untracked_live_devices == 0U &&
        g_venus_devices_head == NULL &&
        g_venus_draining_devices == 0U) {
        reclaim_insts = g_venus_instances_head;
        g_venus_instances_head = NULL;
    } else {
        for (HengeTrackedVkInstance *cur = g_venus_instances_head; cur != NULL; cur = cur->next) {
            if (cur->instance != NULL) {
                preserved_insts++;
            }
        }
    }
    pthread_mutex_unlock(&g_venus_pause_mu);

    if (preserved_insts > 0U) {
        fprintf(stderr, "virgl-worker: warning: preserved %u orphaned VkInstance(s) because live untracked/undestroyed VkDevice(s) remain\n",
                preserved_insts);
    }

    while (reclaim_insts != NULL) {
        HengeTrackedVkInstance *cur = reclaim_insts;
        reclaim_insts = cur->next;
        HengeVkDestroyInstanceFn fn = (cur->pending_destroy_fn != NULL)
            ? cur->pending_destroy_fn
            : cur->destroy_inst;
        if (fn != NULL && cur->instance != NULL) {
            fn(cur->instance, cur->pending_destroy_alloc);
            atomic_fetch_add_explicit(&g_venus_inst_destroys, 1U, memory_order_acq_rel);
            inst_count++;
        }
        free(cur);
    }

    if (out_devices != NULL) {
        *out_devices = dev_count;
    }
    if (out_instances != NULL) {
        *out_instances = inst_count;
    }
    return dev_count + inst_count;
}

uint32_t henge_venus_clear_orphaned_devices(void) {
    uint32_t devs = 0U;
    (void)henge_venus_reclaim_orphaned_handles(&devs, NULL);
    return devs;
}

void henge_venus_set_vram_cap_bytes(uint64_t vram_cap_bytes) {
    atomic_store_explicit(&g_venus_vram_cap_bytes, vram_cap_bytes, memory_order_release);
}

uint64_t henge_venus_get_vram_cap_bytes(void) {
    return atomic_load_explicit(&g_venus_vram_cap_bytes, memory_order_acquire);
}

static _Atomic int g_venus_host_kk_capable = 0;
static _Atomic int g_venus_icd_pref = (int)HENGE_VK_ICD_AUTO;
static _Atomic int g_venus_active_icd = (int)HENGE_VK_ICD_ACTIVE_NONE;

void henge_venus_set_host_kosmickrisp_capable(bool capable) {
    atomic_store_explicit(&g_venus_host_kk_capable, capable ? 1 : 0, memory_order_release);
}

bool henge_venus_is_host_kosmickrisp_capable(void) {
    return atomic_load_explicit(&g_venus_host_kk_capable, memory_order_acquire) != 0;
}

void henge_venus_set_icd_preference(HengeVulkanIcdPref pref) {
    int p = (int)pref;
    if (p < (int)HENGE_VK_ICD_AUTO || p > (int)HENGE_VK_ICD_KOSMICKRISP) {
        p = (int)HENGE_VK_ICD_AUTO;
    }
    atomic_store_explicit(&g_venus_icd_pref, p, memory_order_release);
}

HengeVulkanIcdPref henge_venus_get_icd_preference(void) {
    int p = atomic_load_explicit(&g_venus_icd_pref, memory_order_acquire);
    if (p < (int)HENGE_VK_ICD_AUTO || p > (int)HENGE_VK_ICD_KOSMICKRISP) {
        return HENGE_VK_ICD_AUTO;
    }
    return (HengeVulkanIcdPref)p;
}

HengeVulkanActiveIcd henge_venus_select_icd(HengeVulkanIcdPref pref,
                                            bool host_supports_kosmickrisp,
                                            bool has_kosmickrisp_fw,
                                            bool has_moltenvk_fw) {
    switch (pref) {
        case HENGE_VK_ICD_MOLTENVK:
            return has_moltenvk_fw ? HENGE_VK_ICD_ACTIVE_MOLTENVK : HENGE_VK_ICD_ACTIVE_NONE;
        case HENGE_VK_ICD_KOSMICKRISP:
            if (host_supports_kosmickrisp && has_kosmickrisp_fw) {
                return HENGE_VK_ICD_ACTIVE_KOSMICKRISP;
            }
            return has_moltenvk_fw ? HENGE_VK_ICD_ACTIVE_MOLTENVK : HENGE_VK_ICD_ACTIVE_NONE;
        case HENGE_VK_ICD_AUTO:
        default:
            if (host_supports_kosmickrisp && has_kosmickrisp_fw) {
                return HENGE_VK_ICD_ACTIVE_KOSMICKRISP;
            }
            return has_moltenvk_fw ? HENGE_VK_ICD_ACTIVE_MOLTENVK : HENGE_VK_ICD_ACTIVE_NONE;
    }
}

HengeVulkanActiveIcd henge_venus_active_icd(void) {
    return (HengeVulkanActiveIcd)atomic_load_explicit(&g_venus_active_icd, memory_order_acquire);
}

const char *henge_venus_active_icd_name(void) {
    switch (henge_venus_active_icd()) {
        case HENGE_VK_ICD_ACTIVE_KOSMICKRISP: return "KosmicKrisp";
        case HENGE_VK_ICD_ACTIVE_MOLTENVK:    return "MoltenVK";
        default:                              return "None";
    }
}

static atomic_bool g_venus_synth_ext_mem_fd = false;

__attribute__((visibility("default")))
void henge_venus_set_synthetic_ext_mem_fd(bool enabled) {
    atomic_store_explicit(&g_venus_synth_ext_mem_fd, enabled, memory_order_release);
}

bool henge_venus_is_synthetic_ext_mem_fd(void) {
    return atomic_load_explicit(&g_venus_synth_ext_mem_fd, memory_order_acquire);
}

uint32_t henge_venus_filter_device_extensions(const char *const *in_exts,
                                              uint32_t in_count,
                                              bool strip_ext_mem_fd,
                                              const char **out_exts,
                                              uint32_t out_cap) {
    if (in_exts == NULL || out_exts == NULL || in_count == 0U || out_cap == 0U) {
        return 0U;
    }
    uint32_t out_count = 0U;
    for (uint32_t i = 0U; i < in_count && out_count < out_cap; i++) {
        const char *name = in_exts[i];
        if (name == NULL) {
            continue;
        }
        if (strip_ext_mem_fd && strcmp(name, "VK_KHR_external_memory_fd") == 0) {
            continue;
        }
        out_exts[out_count++] = name;
    }
    return out_count;
}

#if defined(__APPLE__) && TARGET_OS_IPHONE
/* Match VK_DEFINE_NON_DISPATCHABLE_HANDLE(VkFence): pointer on 64-bit, uint64_t on 32-bit. */
#if defined(__LP64__) || defined(_WIN64) || defined(__aarch64__) || defined(__x86_64__)
typedef void *HengeVkFence;
#else
typedef uint64_t HengeVkFence;
#endif
typedef void (*HengeVkVoidFn)(void);
typedef HengeVkVoidFn (*HengeVkGetInstanceProcAddrFn)(void *instance, const char *pName);
typedef HengeVkVoidFn (*HengeVkGetDeviceProcAddrFn)(void *device, const char *pName);
typedef int32_t (*HengeVkQueueSubmitFn)(void *queue, uint32_t submitCount, const void *pSubmits, HengeVkFence fence);
typedef int32_t (*HengeVkQueueSubmit2Fn)(void *queue, uint32_t submitCount, const void *pSubmits, HengeVkFence fence);
typedef int32_t (*HengeVkQueuePresentKhrFn)(void *queue, const void *pPresentInfo);
typedef int32_t (*HengeVkCreateInstanceFn)(const void *pCreateInfo, const void *pAlloc, void **pInstance);
typedef int32_t (*HengeVkCreateDeviceFn)(void *physDev, const void *pCreateInfo, const void *pAlloc, void **pDevice);
typedef void (*HengeVkGetPhysDevMemProps2Fn)(void *physDev, void *pMemoryProperties);
typedef void (*HengeVkGetPhysDevExtBufPropsFn)(void *physDev, const void *pExternalBufferInfo, void *pExternalBufferProperties);
typedef int32_t (*HengeVkAllocateMemoryFn)(void *device, const void *pAllocateInfo, const void *pAlloc, void **pMemory);
typedef int32_t (*HengeVkCreateBufferFn)(void *device, const void *pCreateInfo, const void *pAlloc, void **pBuffer);
typedef int32_t (*HengeVkCreateImageFn)(void *device, const void *pCreateInfo, const void *pAlloc, void **pImage);

typedef struct HengeVkBaseOutStruct {
    uint32_t                     sType;
    struct HengeVkBaseOutStruct *pNext;
} HengeVkBaseOutStruct;

/* VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT = 1000237000;
 * VK_MAX_MEMORY_HEAPS = 16U per Khronos vulkan_core.h. */
#define HENGE_VK_MAX_MEMORY_HEAPS 16U
typedef struct {
    uint32_t sType;
    void    *pNext;
    uint64_t heapBudget[HENGE_VK_MAX_MEMORY_HEAPS];
    uint64_t heapUsage[HENGE_VK_MAX_MEMORY_HEAPS];
} HengeVkMemoryBudgetPropsExt;

/* Vulkan external memory constants for Mesa 25.2 VK_KHR_external_memory_fd host shim. */
#define HENGE_VK_STYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO 1000072000U
#define HENGE_VK_STYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO  1000072001U
#define HENGE_VK_STYPE_EXPORT_MEMORY_ALLOCATE_INFO        1000072002U
#define HENGE_VK_EXT_MEM_HANDLE_OPAQUE_FD_BIT             0x00000001U
#define HENGE_VK_EXT_MEM_HANDLE_DMA_BUF_BIT               0x00000200U
#define HENGE_VK_EXT_MEM_LINUX_FD_BITS                    (HENGE_VK_EXT_MEM_HANDLE_OPAQUE_FD_BIT | HENGE_VK_EXT_MEM_HANDLE_DMA_BUF_BIT)
#define HENGE_VK_EXT_MEM_FEATURE_EXPORTABLE_BIT           0x00000002U
#define HENGE_VK_EXT_MEM_FEATURE_IMPORTABLE_BIT           0x00000004U

typedef struct {
    uint32_t           sType;
    const void        *pNext;
    uint32_t           flags;
    uint32_t           queueCreateInfoCount;
    const void        *pQueueCreateInfos;
    uint32_t           enabledLayerCount;
    const char *const *ppEnabledLayerNames;
    uint32_t           enabledExtensionCount;
    const char *const *ppEnabledExtensionNames;
    const void        *pEnabledFeatures;
} HengeVkDeviceCreateInfo;

typedef struct {
    uint32_t    sType;
    const void *pNext;
    uint32_t    handleTypes;
} HengeVkExternalHandleInfo;

typedef struct {
    uint32_t    sType;
    const void *pNext;
    uint64_t    allocationSize;
    uint32_t    memoryTypeIndex;
} HengeVkMemoryAllocateInfo;

typedef struct {
    uint32_t        sType;
    const void     *pNext;
    uint32_t        flags;
    uint64_t        size;
    uint32_t        usage;
    uint32_t        sharingMode;
    uint32_t        queueFamilyIndexCount;
    const uint32_t *pQueueFamilyIndices;
} HengeVkBufferCreateInfo;

typedef struct {
    uint32_t        sType;
    const void     *pNext;
    uint32_t        flags;
    uint32_t        imageType;
    uint32_t        format;
    uint32_t        extent_width;
    uint32_t        extent_height;
    uint32_t        extent_depth;
    uint32_t        mipLevels;
    uint32_t        arrayLayers;
    uint32_t        samples;
    uint32_t        tiling;
    uint32_t        usage;
    uint32_t        sharingMode;
    uint32_t        queueFamilyIndexCount;
    const uint32_t *pQueueFamilyIndices;
    uint32_t        initialLayout;
} HengeVkImageCreateInfo;

typedef struct {
    uint32_t    sType;
    const void *pNext;
    uint32_t    flags;
    uint32_t    usage;
    uint32_t    handleType;
} HengeVkPhysDevExternalBufferInfo;

typedef struct {
    uint32_t externalMemoryFeatures;
    uint32_t exportFromImportedHandleTypes;
    uint32_t compatibleHandleTypes;
} HengeVkExternalMemoryProperties;

typedef struct {
    uint32_t                        sType;
    void                           *pNext;
    HengeVkExternalMemoryProperties externalMemoryProperties;
} HengeVkExternalBufferProperties;

static pthread_mutex_t                         g_vk_loader_mu = PTHREAD_MUTEX_INITIALIZER;
static bool                                    g_vk_mvk_probed = false;
static void                                   *g_vk_mvk_handle = NULL;
static HengeVkGetInstanceProcAddrFn            g_vk_mvk_gipa = NULL;
static bool                                    g_vk_kk_probed = false;
static void                                   *g_vk_kk_handle = NULL;
static HengeVkGetInstanceProcAddrFn            g_vk_kk_gipa = NULL;
static HengeVulkanActiveIcd                    g_vk_bound_icd = HENGE_VK_ICD_ACTIVE_NONE;

static _Atomic(HengeVkGetInstanceProcAddrFn)   g_mvk_gipa = NULL;
static _Atomic(HengeVkGetDeviceProcAddrFn)     g_mvk_gdpa = NULL;
static _Atomic(HengeVkCreateInstanceFn)        g_mvk_create_inst = NULL;
static _Atomic(HengeVkDestroyInstanceFn)       g_mvk_destroy_inst = NULL;
static _Atomic(HengeVkCreateDeviceFn)          g_mvk_create_dev = NULL;
static _Atomic(HengeVkDestroyDeviceFn)         g_mvk_destroy_dev = NULL;
static _Atomic(HengeVkDeviceWaitIdleFn)        g_mvk_dev_wait_idle = NULL;
static _Atomic(HengeVkQueueSubmitFn)           g_mvk_queue_submit = NULL;
static _Atomic(HengeVkQueueSubmit2Fn)          g_mvk_queue_submit2 = NULL;
static _Atomic(HengeVkQueueSubmit2Fn)          g_mvk_queue_submit2_khr = NULL;
static _Atomic(HengeVkQueuePresentKhrFn)       g_mvk_queue_present = NULL;
static _Atomic(HengeVkGetPhysDevMemProps2Fn)   g_mvk_get_mem_props2 = NULL;
static _Atomic(HengeVkGetPhysDevMemProps2Fn)   g_mvk_get_mem_props2_khr = NULL;
static _Atomic(HengeVkGetPhysDevExtBufPropsFn) g_mvk_get_ext_buf_props = NULL;
static _Atomic(HengeVkGetPhysDevExtBufPropsFn) g_mvk_get_ext_buf_props_khr = NULL;
static _Atomic(HengeVkAllocateMemoryFn)        g_mvk_alloc_mem = NULL;
static _Atomic(HengeVkCreateBufferFn)          g_mvk_create_buf = NULL;
static _Atomic(HengeVkCreateImageFn)           g_mvk_create_img = NULL;

static void henge_vk_probe_moltenvk_locked(void) {
    if (g_vk_mvk_probed) {
        return;
    }
    g_vk_mvk_probed = true;
    /* Prevent cross-submission Metal command buffer coalescing on compute queues (~2 s iOS watchdog). */
    setenv("MVK_CONFIG_PREFILL_METAL_COMMAND_BUFFERS", "0", 0);
    setenv("MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS", "1", 0);
    const char *candidates[] = {
        "@rpath/MoltenVK.framework/MoltenVK",
        "Frameworks/MoltenVK.framework/MoltenVK",
        NULL
    };
    for (int i = 0; candidates[i] != NULL; i++) {
        g_vk_mvk_handle = dlopen(candidates[i], RTLD_NOW | RTLD_LOCAL);
        if (g_vk_mvk_handle != NULL) {
            break;
        }
    }
    if (g_vk_mvk_handle != NULL) {
        HengeVkGetInstanceProcAddrFn gipa =
            (HengeVkGetInstanceProcAddrFn)dlsym(g_vk_mvk_handle, "vkGetInstanceProcAddr");
        if (gipa == NULL) {
            gipa = (HengeVkGetInstanceProcAddrFn)dlsym(g_vk_mvk_handle, "vk_icdGetInstanceProcAddr");
        }
        g_vk_mvk_gipa = gipa;
    }
}

static void henge_vk_probe_kosmickrisp_locked(void) {
    if (g_vk_kk_probed) {
        return;
    }
    /* Never dlopen KosmicKrisp.framework (Metal 4) on iOS 18-25 or pre-Apple7 GPUs. */
    if (!henge_venus_is_host_kosmickrisp_capable()) {
        return;
    }
    g_vk_kk_probed = true;
    const char *candidates[] = {
        "@rpath/KosmicKrisp.framework/KosmicKrisp",
        "Frameworks/KosmicKrisp.framework/KosmicKrisp",
        NULL
    };
    for (int i = 0; candidates[i] != NULL; i++) {
        g_vk_kk_handle = dlopen(candidates[i], RTLD_NOW | RTLD_LOCAL);
        if (g_vk_kk_handle != NULL) {
            break;
        }
    }
    if (g_vk_kk_handle != NULL) {
        /* Mesa KosmicKrisp compiles with hidden visibility and exports vk_icdGetInstanceProcAddr. */
        HengeVkGetInstanceProcAddrFn gipa =
            (HengeVkGetInstanceProcAddrFn)dlsym(g_vk_kk_handle, "vk_icdGetInstanceProcAddr");
        if (gipa == NULL) {
            gipa = (HengeVkGetInstanceProcAddrFn)dlsym(g_vk_kk_handle, "vkGetInstanceProcAddr");
        }
        g_vk_kk_gipa = gipa;
    }
}

static void henge_vk_bind_icd_locked(HengeVulkanActiveIcd chosen) {
    if (chosen == g_vk_bound_icd && chosen != HENGE_VK_ICD_ACTIVE_NONE) {
        return;
    }
    atomic_store_explicit(&g_mvk_gipa, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_gdpa, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_create_inst, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_destroy_inst, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_create_dev, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_destroy_dev, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_dev_wait_idle, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_queue_submit, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_queue_submit2, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_queue_submit2_khr, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_queue_present, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_get_mem_props2, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_get_mem_props2_khr, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_get_ext_buf_props, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_get_ext_buf_props_khr, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_alloc_mem, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_create_buf, NULL, memory_order_release);
    atomic_store_explicit(&g_mvk_create_img, NULL, memory_order_release);
    atomic_store_explicit(&g_venus_synth_ext_mem_fd, false, memory_order_release);

    if (chosen == HENGE_VK_ICD_ACTIVE_MOLTENVK && g_vk_mvk_handle != NULL && g_vk_mvk_gipa != NULL) {
        /* Resolve exported Vulkan entry points directly via dlsym so wrapped commands remain
         * available even when vkGetInstanceProcAddr(NULL, name) returns NULL per Vulkan spec. */
        atomic_store_explicit(&g_mvk_gipa, g_vk_mvk_gipa, memory_order_release);
        atomic_store_explicit(&g_mvk_gdpa,
                              (HengeVkGetDeviceProcAddrFn)dlsym(g_vk_mvk_handle, "vkGetDeviceProcAddr"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_create_inst,
                              (HengeVkCreateInstanceFn)dlsym(g_vk_mvk_handle, "vkCreateInstance"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_destroy_inst,
                              (HengeVkDestroyInstanceFn)dlsym(g_vk_mvk_handle, "vkDestroyInstance"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_create_dev,
                              (HengeVkCreateDeviceFn)dlsym(g_vk_mvk_handle, "vkCreateDevice"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_destroy_dev,
                              (HengeVkDestroyDeviceFn)dlsym(g_vk_mvk_handle, "vkDestroyDevice"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_dev_wait_idle,
                              (HengeVkDeviceWaitIdleFn)dlsym(g_vk_mvk_handle, "vkDeviceWaitIdle"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_queue_submit,
                              (HengeVkQueueSubmitFn)dlsym(g_vk_mvk_handle, "vkQueueSubmit"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_queue_submit2,
                              (HengeVkQueueSubmit2Fn)dlsym(g_vk_mvk_handle, "vkQueueSubmit2"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_queue_submit2_khr,
                              (HengeVkQueueSubmit2Fn)dlsym(g_vk_mvk_handle, "vkQueueSubmit2KHR"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_queue_present,
                              (HengeVkQueuePresentKhrFn)dlsym(g_vk_mvk_handle, "vkQueuePresentKHR"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_get_mem_props2,
                              (HengeVkGetPhysDevMemProps2Fn)dlsym(g_vk_mvk_handle, "vkGetPhysicalDeviceMemoryProperties2"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_get_mem_props2_khr,
                              (HengeVkGetPhysDevMemProps2Fn)dlsym(g_vk_mvk_handle, "vkGetPhysicalDeviceMemoryProperties2KHR"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_get_ext_buf_props,
                              (HengeVkGetPhysDevExtBufPropsFn)dlsym(g_vk_mvk_handle, "vkGetPhysicalDeviceExternalBufferProperties"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_get_ext_buf_props_khr,
                              (HengeVkGetPhysDevExtBufPropsFn)dlsym(g_vk_mvk_handle, "vkGetPhysicalDeviceExternalBufferPropertiesKHR"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_alloc_mem,
                              (HengeVkAllocateMemoryFn)dlsym(g_vk_mvk_handle, "vkAllocateMemory"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_create_buf,
                              (HengeVkCreateBufferFn)dlsym(g_vk_mvk_handle, "vkCreateBuffer"),
                              memory_order_release);
        atomic_store_explicit(&g_mvk_create_img,
                              (HengeVkCreateImageFn)dlsym(g_vk_mvk_handle, "vkCreateImage"),
                              memory_order_release);
        g_vk_bound_icd = HENGE_VK_ICD_ACTIVE_MOLTENVK;
    } else if (chosen == HENGE_VK_ICD_ACTIVE_KOSMICKRISP && g_vk_kk_handle != NULL && g_vk_kk_gipa != NULL) {
        /* KosmicKrisp resolves instance/device commands dynamically via vk_icdGetInstanceProcAddr
         * and vkGetDeviceProcAddr as contexts are created. */
        atomic_store_explicit(&g_mvk_gipa, g_vk_kk_gipa, memory_order_release);
        g_vk_bound_icd = HENGE_VK_ICD_ACTIVE_KOSMICKRISP;
    } else {
        g_vk_bound_icd = HENGE_VK_ICD_ACTIVE_NONE;
    }
    atomic_store_explicit(&g_venus_active_icd, (int)g_vk_bound_icd, memory_order_release);
}

HengeVulkanActiveIcd henge_venus_prepare_active_icd(void) {
    pthread_mutex_lock(&g_vk_loader_mu);
    bool host_kk = henge_venus_is_host_kosmickrisp_capable();
    HengeVulkanIcdPref pref = henge_venus_get_icd_preference();
    henge_vk_probe_moltenvk_locked();
    if (host_kk) {
        henge_vk_probe_kosmickrisp_locked();
    }
    HengeVulkanActiveIcd chosen = henge_venus_select_icd(
        pref,
        host_kk,
        g_vk_kk_gipa != NULL,
        g_vk_mvk_gipa != NULL);
    henge_vk_bind_icd_locked(chosen);
    HengeVulkanActiveIcd result = g_vk_bound_icd;
    pthread_mutex_unlock(&g_vk_loader_mu);
    return result;
}

static void henge_vk_ensure_bound(void) {
    if (atomic_load_explicit(&g_mvk_gipa, memory_order_acquire) == NULL) {
        (void)henge_venus_prepare_active_icd();
    }
}

static int32_t henge_wrap_vkCreateInstance(const void *pCreateInfo, const void *pAlloc, void **pInstance) {
    HengeVkCreateInstanceFn create_inst = atomic_load_explicit(&g_mvk_create_inst, memory_order_acquire);
    if (create_inst == NULL) return -13 /* VK_ERROR_UNKNOWN */;
    int32_t res = create_inst(pCreateInfo, pAlloc, pInstance);
    if (res == 0 && pInstance != NULL && *pInstance != NULL) {
        HengeVkGetInstanceProcAddrFn gipa = atomic_load_explicit(&g_mvk_gipa, memory_order_acquire);
        HengeVkDestroyInstanceFn di = (gipa != NULL)
            ? (HengeVkDestroyInstanceFn)gipa(*pInstance, "vkDestroyInstance")
            : NULL;
        if (di != NULL) {
            atomic_store_explicit(&g_mvk_destroy_inst, di, memory_order_release);
        } else {
            di = atomic_load_explicit(&g_mvk_destroy_inst, memory_order_acquire);
        }
        atomic_fetch_add_explicit(&g_venus_inst_creates, 1U, memory_order_acq_rel);
        HengeTrackedVkInstance *node = (HengeTrackedVkInstance *)calloc(1U, sizeof(*node));
        if (node != NULL) {
            node->instance = *pInstance;
            node->destroy_inst = di;
            pthread_mutex_lock(&g_venus_pause_mu);
            node->next = g_venus_instances_head;
            g_venus_instances_head = node;
            pthread_mutex_unlock(&g_venus_pause_mu);
        } else {
            fprintf(stderr, "virgl-worker: warning: failed to track VkInstance %p (OOM)\n", *pInstance);
        }
    }
    return res;
}

static HengeTrackedVkInstance **venus_find_instance_locked(void *instance) {
    HengeTrackedVkInstance **pp = &g_venus_instances_head;
    while (*pp != NULL) {
        if ((*pp)->instance == instance) {
            return pp;
        }
        pp = &(*pp)->next;
    }
    return NULL;
}

static void henge_wrap_vkDestroyInstance(void *instance, const void *pAlloc) {
    HengeVkDestroyInstanceFn destroy_inst = atomic_load_explicit(&g_mvk_destroy_inst, memory_order_acquire);
    HengeTrackedVkInstance *to_free = NULL;
    if (instance != NULL) {
        pthread_mutex_lock(&g_venus_pause_mu);
        HengeTrackedVkInstance **pp = venus_find_instance_locked(instance);
        bool had_node = (pp != NULL);
        if (had_node && (*pp)->destroy_inst != NULL) {
            destroy_inst = (*pp)->destroy_inst;
        }
        if (g_venus_draining_devices > 0U) {
            struct timespec deadline;
            venus_make_deadline(&deadline, HENGE_VENUS_DESTROY_WAIT_MS);
            while (g_venus_draining_devices > 0U) {
                if (venus_deadline_expired(&deadline)) {
                    break;
                }
                int wrc = pthread_cond_timedwait(&g_venus_pause_cv, &g_venus_pause_mu, &deadline);
                if (wrc != 0 && wrc != EINTR) {
                    break;
                }
            }
            pp = venus_find_instance_locked(instance);
            if (had_node && pp == NULL) {
                /* Drain thread already claimed and destroyed this instance. */
                pthread_mutex_unlock(&g_venus_pause_mu);
                return;
            }
            if (g_venus_draining_devices > 0U) {
                if (pp != NULL) {
                    if (!(*pp)->pending_destroy) {
                        (*pp)->pending_destroy = true;
                        (*pp)->pending_destroy_fn = destroy_inst;
                        (*pp)->pending_destroy_alloc = pAlloc;
                    }
                    pthread_mutex_unlock(&g_venus_pause_mu);
                    return;
                }
                /* Untracked instance while a device drain is still active: enqueue onto the
                 * drain thread's deferred list, or wait for drain completion under OOM. */
                HengeTrackedVkInstance *deferred = (HengeTrackedVkInstance *)calloc(1U, sizeof(*deferred));
                if (deferred != NULL) {
                    deferred->instance = instance;
                    deferred->destroy_inst = destroy_inst;
                    deferred->pending_destroy = true;
                    deferred->pending_destroy_fn = destroy_inst;
                    deferred->pending_destroy_alloc = pAlloc;
                    deferred->next = g_venus_instances_head;
                    g_venus_instances_head = deferred;
                    pthread_mutex_unlock(&g_venus_pause_mu);
                    return;
                }
                while (g_venus_draining_devices > 0U) {
                    pthread_cond_wait(&g_venus_pause_cv, &g_venus_pause_mu);
                }
                pp = venus_find_instance_locked(instance);
            }
        }
        if (pp != NULL) {
            to_free = *pp;
            if (to_free->destroy_inst != NULL) {
                destroy_inst = to_free->destroy_inst;
            }
            *pp = to_free->next;
            to_free->next = NULL;
        }
        pthread_mutex_unlock(&g_venus_pause_mu);
        free(to_free);
        atomic_fetch_add_explicit(&g_venus_inst_destroys, 1U, memory_order_acq_rel);
    }
    if (destroy_inst != NULL) {
        destroy_inst(instance, pAlloc);
    }
}

static HengeTrackedVkDevice **venus_find_device_locked(void *device) {
    HengeTrackedVkDevice **pp = &g_venus_devices_head;
    while (*pp != NULL) {
        if ((*pp)->device == device) {
            return pp;
        }
        pp = &(*pp)->next;
    }
    return NULL;
}

static int32_t henge_wrap_vkCreateDevice(void *physDev, const void *pCreateInfo, const void *pAlloc, void **pDevice) {
    HengeVkCreateDeviceFn create_dev = atomic_load_explicit(&g_mvk_create_dev, memory_order_acquire);
    if (create_dev == NULL) return -13 /* VK_ERROR_UNKNOWN */;
    const void *effective_ci = pCreateInfo;
    HengeVkDeviceCreateInfo filtered_ci;
    const char **filtered_exts = NULL;
    if (pCreateInfo != NULL && henge_venus_is_synthetic_ext_mem_fd()) {
        const HengeVkDeviceCreateInfo *ci = (const HengeVkDeviceCreateInfo *)pCreateInfo;
        bool has_synth = false;
        if (ci->enabledExtensionCount > 0U && ci->ppEnabledExtensionNames != NULL) {
            for (uint32_t i = 0U; i < ci->enabledExtensionCount; i++) {
                if (ci->ppEnabledExtensionNames[i] != NULL &&
                    strcmp(ci->ppEnabledExtensionNames[i], "VK_KHR_external_memory_fd") == 0) {
                    has_synth = true;
                    break;
                }
            }
        }
        if (has_synth) {
            filtered_ci = *ci;
            filtered_exts = (const char **)calloc(ci->enabledExtensionCount, sizeof(const char *));
            if (filtered_exts != NULL) {
                filtered_ci.enabledExtensionCount = henge_venus_filter_device_extensions(
                    ci->ppEnabledExtensionNames,
                    ci->enabledExtensionCount,
                    true,
                    filtered_exts,
                    ci->enabledExtensionCount);
                filtered_ci.ppEnabledExtensionNames =
                    (filtered_ci.enabledExtensionCount > 0U) ? filtered_exts : NULL;
                effective_ci = &filtered_ci;
            }
        }
    }
    int32_t res = create_dev(physDev, effective_ci, pAlloc, pDevice);
    free(filtered_exts);
    if (res == 0 && pDevice != NULL && *pDevice != NULL) {
        HengeVkGetDeviceProcAddrFn gdpa = atomic_load_explicit(&g_mvk_gdpa, memory_order_acquire);
        HengeVkDestroyDeviceFn dd = (gdpa != NULL)
            ? (HengeVkDestroyDeviceFn)gdpa(*pDevice, "vkDestroyDevice")
            : NULL;
        if (dd != NULL) {
            atomic_store_explicit(&g_mvk_destroy_dev, dd, memory_order_release);
        } else {
            dd = atomic_load_explicit(&g_mvk_destroy_dev, memory_order_acquire);
        }
        HengeVkDeviceWaitIdleFn wi = (gdpa != NULL)
            ? (HengeVkDeviceWaitIdleFn)gdpa(*pDevice, "vkDeviceWaitIdle")
            : NULL;
        if (wi == NULL) {
            wi = atomic_load_explicit(&g_mvk_dev_wait_idle, memory_order_acquire);
        }
        uint32_t creates = atomic_fetch_add_explicit(&g_venus_dev_creates, 1U, memory_order_acq_rel) + 1U;
        uint32_t destroys = atomic_load_explicit(&g_venus_dev_destroys, memory_order_acquire);
        uint32_t tracked = 0U;
        if (wi == NULL) {
            fprintf(stderr, "virgl-worker: warning: vkDeviceWaitIdle unresolved; VkDevice %p will not be drained on pause\n",
                    *pDevice);
        }
        /* Always track created VkDevices (even when wi == NULL) so VM-stop orphan reclamation
         * can destroy every child VkDevice before destroying its parent VkInstance. */
        HengeTrackedVkDevice *node = (HengeTrackedVkDevice *)calloc(1U, sizeof(*node));
        pthread_mutex_lock(&g_venus_pause_mu);
        if (node != NULL) {
            node->device = *pDevice;
            node->wait_idle = wi;
            node->destroy_dev = dd;
            node->next = g_venus_devices_head;
            g_venus_devices_head = node;
        } else {
            g_venus_untracked_live_devices++;
        }
        for (HengeTrackedVkDevice *cur = g_venus_devices_head; cur != NULL; cur = cur->next) {
            if (cur->device != NULL) {
                tracked++;
            }
        }
        tracked += g_venus_untracked_live_devices;
        pthread_mutex_unlock(&g_venus_pause_mu);
        if (node == NULL) {
            fprintf(stderr, "virgl-worker: warning: failed to track VkDevice %p (OOM)\n", *pDevice);
        }
        fprintf(stderr, "virgl-worker: vkCreateDevice dev=%p (wi=%d dd=%d tracked=%u creates=%u destroys=%u)\n",
                *pDevice, wi != NULL ? 1 : 0, dd != NULL ? 1 : 0, tracked, creates, destroys);
    }
    return res;
}

static void henge_wrap_vkDestroyDevice(void *device, const void *pAlloc) {
    HengeVkDestroyDeviceFn destroy_dev = atomic_load_explicit(&g_mvk_destroy_dev, memory_order_acquire);
    HengeTrackedVkDevice *to_free = NULL;
    bool slot_found = false;
    if (device != NULL) {
        pthread_mutex_lock(&g_venus_pause_mu);
        HengeTrackedVkDevice **pp = venus_find_device_locked(device);
        bool had_node = (pp != NULL);
        if (had_node) {
            slot_found = true;
            if ((*pp)->destroy_dev != NULL) {
                destroy_dev = (*pp)->destroy_dev;
            }
            if ((*pp)->draining) {
                /* Wait with a bounded deadline for an active vkDeviceWaitIdle() drain to finish.
                 * If it stalls past the deadline, hand off destruction to the drain thread so
                 * teardown never hangs AND vkDeviceWaitIdle() never hits a use-after-free. */
                struct timespec deadline;
                venus_make_deadline(&deadline, HENGE_VENUS_DESTROY_WAIT_MS);
                while (pp != NULL && (*pp)->draining) {
                    if (venus_deadline_expired(&deadline)) {
                        break;
                    }
                    int wrc = pthread_cond_timedwait(&g_venus_pause_cv, &g_venus_pause_mu, &deadline);
                    pp = venus_find_device_locked(device);
                    if (wrc != 0 && wrc != EINTR) {
                        break;
                    }
                }
                pp = venus_find_device_locked(device);
                if (pp == NULL) {
                    /* Drain thread already claimed and destroyed this device. */
                    pthread_mutex_unlock(&g_venus_pause_mu);
                    return;
                }
                if ((*pp)->draining) {
                    if (!(*pp)->pending_destroy) {
                        (*pp)->pending_destroy = true;
                        (*pp)->pending_destroy_fn = destroy_dev;
                        (*pp)->pending_destroy_alloc = pAlloc;
                        (*pp)->need_wait_idle = false;
                    }
                    pthread_mutex_unlock(&g_venus_pause_mu);
                    return;
                }
            }
            if (pp != NULL) {
                to_free = *pp;
                if (to_free->destroy_dev != NULL) {
                    destroy_dev = to_free->destroy_dev;
                }
                *pp = to_free->next;
                to_free->next = NULL;
            }
        } else if (g_venus_untracked_live_devices > 0U && destroy_dev != NULL) {
            g_venus_untracked_live_devices--;
        }
        if (had_node && destroy_dev == NULL) {
            g_venus_untracked_live_devices++;
        }
        pthread_mutex_unlock(&g_venus_pause_mu);
        free(to_free);
        uint32_t destroys = atomic_fetch_add_explicit(&g_venus_dev_destroys, 1U, memory_order_acq_rel) + 1U;
        uint32_t creates = atomic_load_explicit(&g_venus_dev_creates, memory_order_acquire);
        fprintf(stderr, "virgl-worker: vkDestroyDevice dev=%p (slot_found=%d dd=%d creates=%u destroys=%u)\n",
                device, slot_found ? 1 : 0, destroy_dev != NULL ? 1 : 0, creates, destroys);
    }
    if (destroy_dev != NULL) {
        destroy_dev(device, pAlloc);
    }
}

static int32_t henge_wrap_vkQueueSubmit(void *queue, uint32_t submitCount, const void *pSubmits, HengeVkFence fence) {
    HengeVkQueueSubmitFn fn = atomic_load_explicit(&g_mvk_queue_submit, memory_order_acquire);
    if (fn == NULL) return -4 /* VK_ERROR_DEVICE_LOST */;
    henge_venus_gate_begin_submit();
    int32_t res = fn(queue, submitCount, pSubmits, fence);
    henge_venus_gate_end_submit();
    return res;
}

static int32_t henge_wrap_vkQueueSubmit2_impl(HengeVkQueueSubmit2Fn fn,
                                              void *queue,
                                              uint32_t submitCount,
                                              const void *pSubmits,
                                              HengeVkFence fence) {
    if (fn == NULL) return -4 /* VK_ERROR_DEVICE_LOST */;
    henge_venus_gate_begin_submit();
    int32_t res = fn(queue, submitCount, pSubmits, fence);
    henge_venus_gate_end_submit();
    return res;
}

static int32_t henge_wrap_vkQueueSubmit2(void *queue, uint32_t submitCount, const void *pSubmits, HengeVkFence fence) {
    return henge_wrap_vkQueueSubmit2_impl(
        atomic_load_explicit(&g_mvk_queue_submit2, memory_order_acquire),
        queue, submitCount, pSubmits, fence);
}

static int32_t henge_wrap_vkQueueSubmit2KHR(void *queue, uint32_t submitCount, const void *pSubmits, HengeVkFence fence) {
    HengeVkQueueSubmit2Fn fn = atomic_load_explicit(&g_mvk_queue_submit2_khr, memory_order_acquire);
    if (fn == NULL) {
        fn = atomic_load_explicit(&g_mvk_queue_submit2, memory_order_acquire);
    }
    return henge_wrap_vkQueueSubmit2_impl(fn, queue, submitCount, pSubmits, fence);
}

static int32_t henge_wrap_vkQueuePresentKHR(void *queue, const void *pPresentInfo) {
    HengeVkQueuePresentKhrFn fn = atomic_load_explicit(&g_mvk_queue_present, memory_order_acquire);
    if (fn == NULL) return -4 /* VK_ERROR_DEVICE_LOST */;
    henge_venus_gate_begin_submit();
    int32_t res = fn(queue, pPresentInfo);
    henge_venus_gate_end_submit();
    return res;
}

static void henge_wrap_vkGetPhysicalDeviceMemoryProperties2_impl(HengeVkGetPhysDevMemProps2Fn fn,
                                                                 void *physDev,
                                                                 void *pMemoryProperties) {
    if (fn == NULL) return;
    fn(physDev, pMemoryProperties);
    if (pMemoryProperties == NULL) return;
    uint64_t vram_cap = henge_venus_get_vram_cap_bytes();
    uint64_t avail = henge_available_memory_bytes();
    HengeVkBaseOutStruct *cur = (HengeVkBaseOutStruct *)pMemoryProperties;
    while (cur != NULL) {
        if (cur->sType == 1000237000U) {
            HengeVkMemoryBudgetPropsExt *bp = (HengeVkMemoryBudgetPropsExt *)cur;
            for (uint32_t i = 0U; i < HENGE_VK_MAX_MEMORY_HEAPS; i++) {
                /* Skip unused heap slots (indices >= memoryHeapCount are 0) and zero-budget heaps. */
                if (bp->heapBudget[i] > 0ULL) {
                    bp->heapBudget[i] = henge_gpu_clamp_memory_budget(bp->heapBudget[i], vram_cap, avail);
                }
            }
        }
        cur = cur->pNext;
    }
}

static void henge_wrap_vkGetPhysicalDeviceMemoryProperties2(void *physDev, void *pMemoryProperties) {
    henge_wrap_vkGetPhysicalDeviceMemoryProperties2_impl(
        atomic_load_explicit(&g_mvk_get_mem_props2, memory_order_acquire),
        physDev, pMemoryProperties);
}

static void henge_wrap_vkGetPhysicalDeviceMemoryProperties2KHR(void *physDev, void *pMemoryProperties) {
    HengeVkGetPhysDevMemProps2Fn fn = atomic_load_explicit(&g_mvk_get_mem_props2_khr, memory_order_acquire);
    if (fn == NULL) {
        fn = atomic_load_explicit(&g_mvk_get_mem_props2, memory_order_acquire);
    }
    henge_wrap_vkGetPhysicalDeviceMemoryProperties2_impl(fn, physDev, pMemoryProperties);
}

static void henge_wrap_vkGetPhysicalDeviceExternalBufferProperties_impl(
    HengeVkGetPhysDevExtBufPropsFn fn,
    void *physDev,
    const void *pExternalBufferInfo,
    void *pExternalBufferProperties) {
    if (fn != NULL) {
        fn(physDev, pExternalBufferInfo, pExternalBufferProperties);
    }
    if (!henge_venus_is_synthetic_ext_mem_fd() ||
        pExternalBufferInfo == NULL || pExternalBufferProperties == NULL) {
        return;
    }
    const HengeVkPhysDevExternalBufferInfo *info =
        (const HengeVkPhysDevExternalBufferInfo *)pExternalBufferInfo;
    HengeVkExternalBufferProperties *props =
        (HengeVkExternalBufferProperties *)pExternalBufferProperties;
    if (info->handleType == HENGE_VK_EXT_MEM_HANDLE_OPAQUE_FD_BIT &&
        props->externalMemoryProperties.externalMemoryFeatures == 0U) {
        props->externalMemoryProperties.externalMemoryFeatures =
            HENGE_VK_EXT_MEM_FEATURE_EXPORTABLE_BIT | HENGE_VK_EXT_MEM_FEATURE_IMPORTABLE_BIT;
        props->externalMemoryProperties.exportFromImportedHandleTypes =
            HENGE_VK_EXT_MEM_HANDLE_OPAQUE_FD_BIT;
        props->externalMemoryProperties.compatibleHandleTypes =
            HENGE_VK_EXT_MEM_HANDLE_OPAQUE_FD_BIT;
    }
}

static void henge_wrap_vkGetPhysicalDeviceExternalBufferProperties(
    void *physDev,
    const void *pExternalBufferInfo,
    void *pExternalBufferProperties) {
    henge_wrap_vkGetPhysicalDeviceExternalBufferProperties_impl(
        atomic_load_explicit(&g_mvk_get_ext_buf_props, memory_order_acquire),
        physDev, pExternalBufferInfo, pExternalBufferProperties);
}

static void henge_wrap_vkGetPhysicalDeviceExternalBufferPropertiesKHR(
    void *physDev,
    const void *pExternalBufferInfo,
    void *pExternalBufferProperties) {
    HengeVkGetPhysDevExtBufPropsFn fn = atomic_load_explicit(&g_mvk_get_ext_buf_props_khr, memory_order_acquire);
    if (fn == NULL) {
        fn = atomic_load_explicit(&g_mvk_get_ext_buf_props, memory_order_acquire);
    }
    henge_wrap_vkGetPhysicalDeviceExternalBufferProperties_impl(
        fn, physDev, pExternalBufferInfo, pExternalBufferProperties);
}

typedef struct {
    HengeVkBaseOutStruct       *patched_prev;
    HengeVkBaseOutStruct       *orig_prev_next;
    HengeVkExternalHandleInfo  *patched_node;
    uint32_t                    orig_handle_types;
    HengeVkExternalHandleInfo   head_copy;
} HengeVkPNextFdPatch;

/* Strip Linux FD handle bits from a target external-memory pNext struct before calling
 * MoltenVK/KosmicKrisp; avoids mutating caller memory when the target node is head->pNext
 * and restores any deeper link mutation immediately after the host call returns. */
static const void *henge_vk_pnext_strip_fd_begin(const void *head_pnext,
                                                 uint32_t target_stype,
                                                 HengeVkPNextFdPatch *patch) {
    memset(patch, 0, sizeof(*patch));
    if (!henge_venus_is_synthetic_ext_mem_fd() || head_pnext == NULL) {
        return head_pnext;
    }
    HengeVkBaseOutStruct *prev = NULL;
    HengeVkBaseOutStruct *cur = (HengeVkBaseOutStruct *)(uintptr_t)head_pnext;
    while (cur != NULL) {
        if (cur->sType == target_stype) {
            HengeVkExternalHandleInfo *ext = (HengeVkExternalHandleInfo *)cur;
            if ((ext->handleTypes & HENGE_VK_EXT_MEM_LINUX_FD_BITS) != 0U) {
                uint32_t remaining = ext->handleTypes & ~HENGE_VK_EXT_MEM_LINUX_FD_BITS;
                if (prev == NULL) {
                    if (remaining == 0U) {
                        return ext->pNext;
                    }
                    patch->head_copy = *ext;
                    patch->head_copy.handleTypes = remaining;
                    return &patch->head_copy;
                }
                if (remaining == 0U) {
                    patch->patched_prev = prev;
                    patch->orig_prev_next = prev->pNext;
                    prev->pNext = (HengeVkBaseOutStruct *)(uintptr_t)ext->pNext;
                } else {
                    patch->patched_node = ext;
                    patch->orig_handle_types = ext->handleTypes;
                    ext->handleTypes = remaining;
                }
                break;
            }
        }
        prev = cur;
        cur = cur->pNext;
    }
    return head_pnext;
}

static void henge_vk_pnext_strip_fd_end(HengeVkPNextFdPatch *patch) {
    if (patch->patched_prev != NULL) {
        patch->patched_prev->pNext = patch->orig_prev_next;
    }
    if (patch->patched_node != NULL) {
        patch->patched_node->handleTypes = patch->orig_handle_types;
    }
}

static int32_t henge_wrap_vkAllocateMemory(void *device,
                                           const void *pAllocateInfo,
                                           const void *pAlloc,
                                           void **pMemory) {
    HengeVkAllocateMemoryFn fn = atomic_load_explicit(&g_mvk_alloc_mem, memory_order_acquire);
    if (fn == NULL) return -13 /* VK_ERROR_UNKNOWN */;
    if (pAllocateInfo == NULL || !henge_venus_is_synthetic_ext_mem_fd()) {
        return fn(device, pAllocateInfo, pAlloc, pMemory);
    }
    HengeVkMemoryAllocateInfo local_ai = *(const HengeVkMemoryAllocateInfo *)pAllocateInfo;
    HengeVkPNextFdPatch patch;
    local_ai.pNext = henge_vk_pnext_strip_fd_begin(
        local_ai.pNext, HENGE_VK_STYPE_EXPORT_MEMORY_ALLOCATE_INFO, &patch);
    int32_t res = fn(device, &local_ai, pAlloc, pMemory);
    henge_vk_pnext_strip_fd_end(&patch);
    return res;
}

static int32_t henge_wrap_vkCreateBuffer(void *device,
                                         const void *pCreateInfo,
                                         const void *pAlloc,
                                         void **pBuffer) {
    HengeVkCreateBufferFn fn = atomic_load_explicit(&g_mvk_create_buf, memory_order_acquire);
    if (fn == NULL) return -13 /* VK_ERROR_UNKNOWN */;
    if (pCreateInfo == NULL || !henge_venus_is_synthetic_ext_mem_fd()) {
        return fn(device, pCreateInfo, pAlloc, pBuffer);
    }
    HengeVkBufferCreateInfo local_ci = *(const HengeVkBufferCreateInfo *)pCreateInfo;
    HengeVkPNextFdPatch patch;
    local_ci.pNext = henge_vk_pnext_strip_fd_begin(
        local_ci.pNext, HENGE_VK_STYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO, &patch);
    int32_t res = fn(device, &local_ci, pAlloc, pBuffer);
    henge_vk_pnext_strip_fd_end(&patch);
    return res;
}

static int32_t henge_wrap_vkCreateImage(void *device,
                                        const void *pCreateInfo,
                                        const void *pAlloc,
                                        void **pImage) {
    HengeVkCreateImageFn fn = atomic_load_explicit(&g_mvk_create_img, memory_order_acquire);
    if (fn == NULL) return -13 /* VK_ERROR_UNKNOWN */;
    if (pCreateInfo == NULL || !henge_venus_is_synthetic_ext_mem_fd()) {
        return fn(device, pCreateInfo, pAlloc, pImage);
    }
    HengeVkImageCreateInfo local_ci = *(const HengeVkImageCreateInfo *)pCreateInfo;
    HengeVkPNextFdPatch patch;
    local_ci.pNext = henge_vk_pnext_strip_fd_begin(
        local_ci.pNext, HENGE_VK_STYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, &patch);
    int32_t res = fn(device, &local_ci, pAlloc, pImage);
    henge_vk_pnext_strip_fd_end(&patch);
    return res;
}

static HengeVkVoidFn henge_venus_get_device_proc_addr(void *device, const char *pName) {
    henge_vk_ensure_bound();
    if (pName == NULL) {
        return NULL;
    }
    HengeVkGetDeviceProcAddrFn gdpa = atomic_load_explicit(&g_mvk_gdpa, memory_order_acquire);
    HengeVkVoidFn real_fn = (gdpa != NULL) ? gdpa(device, pName) : NULL;
    if (strcmp(pName, "vkGetDeviceProcAddr") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_gdpa, (HengeVkGetDeviceProcAddrFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || gdpa != NULL) ? (HengeVkVoidFn)henge_venus_get_device_proc_addr : NULL;
    }
    if (strcmp(pName, "vkDestroyDevice") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_destroy_dev, (HengeVkDestroyDeviceFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkDestroyDevice;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_destroy_dev, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkDestroyDevice;
        }
        return NULL;
    }
    if (strcmp(pName, "vkQueueSubmit") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit, (HengeVkQueueSubmitFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_queue_submit, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit;
        }
        return NULL;
    }
    if (strcmp(pName, "vkQueueSubmit2") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit2, (HengeVkQueueSubmit2Fn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit2;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_queue_submit2, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit2;
        }
        return NULL;
    }
    if (strcmp(pName, "vkQueueSubmit2KHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit2_khr, (HengeVkQueueSubmit2Fn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit2KHR;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_queue_submit2_khr, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkQueueSubmit2KHR;
        }
        return NULL;
    }
    if (strcmp(pName, "vkQueuePresentKHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_present, (HengeVkQueuePresentKhrFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkQueuePresentKHR;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_queue_present, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkQueuePresentKHR;
        }
        return NULL;
    }
    if (strcmp(pName, "vkAllocateMemory") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_alloc_mem, (HengeVkAllocateMemoryFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkAllocateMemory;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_alloc_mem, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkAllocateMemory;
        }
        return NULL;
    }
    if (strcmp(pName, "vkCreateBuffer") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_buf, (HengeVkCreateBufferFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkCreateBuffer;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_create_buf, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkCreateBuffer;
        }
        return NULL;
    }
    if (strcmp(pName, "vkCreateImage") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_img, (HengeVkCreateImageFn)real_fn, memory_order_release);
            return (HengeVkVoidFn)henge_wrap_vkCreateImage;
        }
        if (device == NULL && atomic_load_explicit(&g_mvk_create_img, memory_order_acquire) != NULL) {
            return (HengeVkVoidFn)henge_wrap_vkCreateImage;
        }
        return NULL;
    }
    return real_fn;
}

__attribute__((visibility("default")))
void (*henge_venus_get_instance_proc_addr(void *instance, const char *pName))(void) {
    henge_vk_ensure_bound();
    if (pName == NULL) {
        return NULL;
    }
    HengeVkGetInstanceProcAddrFn gipa = atomic_load_explicit(&g_mvk_gipa, memory_order_acquire);
    HengeVkVoidFn real_fn = (gipa != NULL) ? gipa(instance, pName) : NULL;
    if (strcmp(pName, "vkGetInstanceProcAddr") == 0) {
        return (real_fn != NULL || gipa != NULL) ? (HengeVkVoidFn)henge_venus_get_instance_proc_addr : NULL;
    }
    if (strcmp(pName, "vkCreateInstance") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_inst, (HengeVkCreateInstanceFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_create_inst, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkCreateInstance
            : NULL;
    }
    if (strcmp(pName, "vkDestroyInstance") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_destroy_inst, (HengeVkDestroyInstanceFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_destroy_inst, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkDestroyInstance
            : NULL;
    }
    /* Return wrappers whenever MoltenVK exports the entry point (via GIPA or direct dlsym),
     * even if vkGetInstanceProcAddr(NULL, pName) returns NULL for non-global commands. */
    if (strcmp(pName, "vkGetDeviceProcAddr") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_gdpa, (HengeVkGetDeviceProcAddrFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_gdpa, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_venus_get_device_proc_addr
            : NULL;
    }
    if (strcmp(pName, "vkCreateDevice") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_dev, (HengeVkCreateDeviceFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_create_dev, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkCreateDevice
            : NULL;
    }
    if (strcmp(pName, "vkDestroyDevice") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_destroy_dev, (HengeVkDestroyDeviceFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_destroy_dev, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkDestroyDevice
            : NULL;
    }
    if (strcmp(pName, "vkQueueSubmit") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit, (HengeVkQueueSubmitFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_queue_submit, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkQueueSubmit
            : NULL;
    }
    if (strcmp(pName, "vkQueueSubmit2") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit2, (HengeVkQueueSubmit2Fn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_queue_submit2, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkQueueSubmit2
            : NULL;
    }
    if (strcmp(pName, "vkQueueSubmit2KHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_submit2_khr, (HengeVkQueueSubmit2Fn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_queue_submit2_khr, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkQueueSubmit2KHR
            : NULL;
    }
    if (strcmp(pName, "vkQueuePresentKHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_queue_present, (HengeVkQueuePresentKhrFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_queue_present, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkQueuePresentKHR
            : NULL;
    }
    if (strcmp(pName, "vkGetPhysicalDeviceMemoryProperties2") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_get_mem_props2, (HengeVkGetPhysDevMemProps2Fn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_get_mem_props2, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkGetPhysicalDeviceMemoryProperties2
            : NULL;
    }
    if (strcmp(pName, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_get_mem_props2_khr, (HengeVkGetPhysDevMemProps2Fn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_get_mem_props2_khr, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkGetPhysicalDeviceMemoryProperties2KHR
            : NULL;
    }
    if (strcmp(pName, "vkGetPhysicalDeviceExternalBufferProperties") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_get_ext_buf_props, (HengeVkGetPhysDevExtBufPropsFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_get_ext_buf_props, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkGetPhysicalDeviceExternalBufferProperties
            : NULL;
    }
    if (strcmp(pName, "vkGetPhysicalDeviceExternalBufferPropertiesKHR") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_get_ext_buf_props_khr, (HengeVkGetPhysDevExtBufPropsFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_get_ext_buf_props_khr, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkGetPhysicalDeviceExternalBufferPropertiesKHR
            : NULL;
    }
    if (strcmp(pName, "vkAllocateMemory") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_alloc_mem, (HengeVkAllocateMemoryFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_alloc_mem, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkAllocateMemory
            : NULL;
    }
    if (strcmp(pName, "vkCreateBuffer") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_buf, (HengeVkCreateBufferFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_create_buf, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkCreateBuffer
            : NULL;
    }
    if (strcmp(pName, "vkCreateImage") == 0) {
        if (real_fn != NULL) {
            atomic_store_explicit(&g_mvk_create_img, (HengeVkCreateImageFn)real_fn, memory_order_release);
        }
        return (real_fn != NULL || atomic_load_explicit(&g_mvk_create_img, memory_order_acquire) != NULL)
            ? (HengeVkVoidFn)henge_wrap_vkCreateImage
            : NULL;
    }
    return real_fn;
}

bool henge_venus_has_moltenvk_runtime(void) {
    pthread_mutex_lock(&g_vk_loader_mu);
    henge_vk_probe_moltenvk_locked();
    bool ok = (g_vk_mvk_gipa != NULL);
    pthread_mutex_unlock(&g_vk_loader_mu);
    return ok;
}

bool henge_venus_has_kosmickrisp_runtime(void) {
    pthread_mutex_lock(&g_vk_loader_mu);
    henge_vk_probe_kosmickrisp_locked();
    bool ok = (g_vk_kk_gipa != NULL);
    pthread_mutex_unlock(&g_vk_loader_mu);
    return ok;
}

bool henge_venus_has_vulkan_runtime(void) {
    return henge_venus_prepare_active_icd() != HENGE_VK_ICD_ACTIVE_NONE;
}
#else
HengeVulkanActiveIcd henge_venus_prepare_active_icd(void) {
    atomic_store_explicit(&g_venus_active_icd, (int)HENGE_VK_ICD_ACTIVE_NONE, memory_order_release);
    return HENGE_VK_ICD_ACTIVE_NONE;
}

bool henge_venus_has_moltenvk_runtime(void) {
    return false;
}

bool henge_venus_has_kosmickrisp_runtime(void) {
    return false;
}

void (*henge_venus_get_instance_proc_addr(void *instance, const char *pName))(void) {
    (void)instance;
    (void)pName;
    return NULL;
}

bool henge_venus_has_vulkan_runtime(void) {
    return false;
}
#endif
