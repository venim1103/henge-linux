#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Apply idempotent iOS/Arch Linux adaptation patches to synced upstream
ammaarreshi/WindowsiOS sources inside .upstream/WindowsiOS:
  1. host/share.c: format AF_UNIX sun_path via henge_format_unix_socket_path()
     so deep iOS app-container paths never truncate at Darwin's 104-byte limit.
  2. devices/fb_metal.m: serialize CAMetalLayer drawable acquisition/commit
     under hengelinux_render_lock() + hengelinux_is_render_paused() so
     UIApplication.willResignActiveNotification prevents GPU kill aborts.
  3. host/audio_mac.c: silence/re-prime CoreAudio callbacks when render-paused.
  4. host/jit_region.c: validate RX JIT mapping ranges against TXM's safe
     low-VA window [4 GiB, 64 GiB) via henge_txm_is_valid_jit_range().
  5. core/sysreg.c & core/translate.c: apply background-suspend CNTVCT_EL0 /
     CNTPCT_EL0 offset compensation via hengelinux_compensated_counter() so
     Linux softlockup watchdogs do not fire after iOS background suspension.
"""

from pathlib import Path
import sys


def patch_file(path: Path, marker: str, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        print(f"[patch] {path}: already applied")
        return
    if old not in text:
        raise RuntimeError(f"[patch] anchor not found in {path}")
    updated = text.replace(old, new, 1)
    path.write_text(updated, encoding="utf-8")
    print(f"[patch] {path}: applied")


def main() -> int:
    upstream = Path(sys.argv[1] if len(sys.argv) > 1 else ".upstream/WindowsiOS")
    if not upstream.is_dir():
        print(f"[patch] upstream directory not found: {upstream}", file=sys.stderr)
        return 1

    # 1. host/share.h & host/share.c: enforce <104-byte iOS sandbox AF_UNIX socket path
    #    and serve offline guest additions at http://10.0.2.4/.henge/guest-tools/
    share_h = upstream / "host/share.h"
    patch_file(
        share_h,
        "HENGE_SHARE_HAS_GUEST_TOOLS",
        "int hv_share_take_oauth_done(void);\n",
        """int hv_share_take_oauth_done(void);

#define HENGE_SHARE_HAS_GUEST_TOOLS 1
void hv_share_set_guest_tools_dir(const char *dir);
""",
    )

    share_c = upstream / "host/share.c"
    patch_file(
        share_c,
        "henge_format_unix_socket_path",
        '#include "share.h"\n',
        '#include "share.h"\n#include "henge_platform.h"\n',
    )
    patch_file(
        share_c,
        "guest_tools_dir",
        "static char agent_path[PATH_MAX];\n",
        """static char agent_path[PATH_MAX];
static char guest_tools_dir[PATH_MAX];

void hv_share_set_guest_tools_dir(const char *dir) {
    if (dir && dir[0]) {
        snprintf(guest_tools_dir, sizeof guest_tools_dir, "%s", dir);
    } else {
        guest_tools_dir[0] = 0;
    }
}
""",
    )
    patch_file(
        share_c,
        "serve_guest_tools",
        """static int serve_henge(Conn *c, Request *r) {
    const char *what = r->path + strlen("/.henge/");""",
        """static int serve_guest_tools(Conn *c, Request *r, const char *name) {
    if (body_discard(c, r) != 0) return -1;
    if (!name || !name[0]) {
        static const char listing[] =
            "install.sh\\n"
            "henge_guest_agent.c\\n"
            "henge-xdg-open\\n"
            "henge-guest-agent\\n";
        return respond(c, r, 200, "OK", "Content-Type: text/plain; charset=utf-8\\r\\n", listing, sizeof listing - 1);
    }
    int allowed = !strcmp(name, "install.sh") ||
                  !strcmp(name, "henge_guest_agent.c") ||
                  !strcmp(name, "henge-xdg-open") ||
                  !strcmp(name, "henge-guest-agent");
    if (!allowed || !guest_tools_dir[0]) {
        return respond_empty(c, r, 404, "Not Found");
    }
    char full_path[PATH_MAX];
    int n = snprintf(full_path, sizeof full_path, "%s/%s", guest_tools_dir, name);
    if (n <= 0 || (size_t)n >= sizeof full_path) {
        return respond_empty(c, r, 404, "Not Found");
    }
    int fd = open(full_path, O_RDONLY);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 0 || st.st_size > SMALL_BODY_MAX) {
        if (fd >= 0) close(fd);
        return respond_empty(c, r, 404, "Not Found");
    }
    char *data = st.st_size > 0 ? malloc((size_t)st.st_size) : NULL;
    ssize_t got = st.st_size > 0 ? (data ? pread(fd, data, (size_t)st.st_size, 0) : -1) : 0;
    close(fd);
    if (got != st.st_size) {
        free(data);
        return respond_empty(c, r, 500, "Internal Server Error");
    }
    const char *ctype = !strcmp(name, "henge-guest-agent")
        ? "Content-Type: application/octet-stream\\r\\n"
        : "Content-Type: text/plain; charset=utf-8\\r\\n";
    int rc = respond(c, r, 200, "OK", ctype, data, (size_t)got);
    free(data);
    return rc;
}

static int serve_henge(Conn *c, Request *r) {
    const char *what = r->path + strlen("/.henge/");
    if (!strncmp(what, "guest-tools/", 12) && !strcmp(r->method, "GET")) {
        return serve_guest_tools(c, r, what + 12);
    }
    if (!strcmp(what, "guest-tools") && !strcmp(r->method, "GET")) {
        return serve_guest_tools(c, r, "");
    }""",
    )
    patch_file(
        share_c,
        "bind_socket_path",
        """    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (strlen(socket_path) >= sizeof addr.sun_path) {
        fprintf(stderr, "hengevm: share: socket path too long: %s\\n", socket_path);
        return -1;
    }
    strcpy(addr.sun_path, socket_path);
    unlink(socket_path);
    int server = socket(AF_UNIX, SOCK_STREAM, 0);
    if (server < 0 || bind(server, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(server, 16) != 0) {
        fprintf(stderr, "hengevm: share: %s: %s\\n", socket_path, strerror(errno));
        if (server >= 0) close(server);
        return -1;
    }
    chmod(socket_path, 0600);""",
        """    char formatted_sock[HENGE_DARWIN_SUN_PATH_MAX];
    const char *bind_socket_path = socket_path;
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (strlen(socket_path) >= sizeof addr.sun_path) {
        if (henge_format_unix_socket_path(root, "share.sock", formatted_sock, sizeof formatted_sock) != 0) {
            fprintf(stderr, "hengevm: share: socket path too long: %s\\n", socket_path);
            return -1;
        }
        bind_socket_path = formatted_sock;
    }
    strcpy(addr.sun_path, bind_socket_path);
    unlink(bind_socket_path);
    int server = socket(AF_UNIX, SOCK_STREAM, 0);
    if (server < 0 || bind(server, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(server, 16) != 0) {
        fprintf(stderr, "hengevm: share: %s: %s\\n", bind_socket_path, strerror(errno));
        if (server >= 0) close(server);
        return -1;
    }
    chmod(bind_socket_path, 0600);""",
    )

    # 2. devices/fb_metal.m: serialize Metal drawable acquisition/commit on willResignActive
    fb_metal_m = upstream / "devices/fb_metal.m"
    fb_text = fb_metal_m.read_text(encoding="utf-8")
    if '#include "henge_gpu_surface.h"' not in fb_text:
        if '#import "fb_metal.h"\n' in fb_text:
            patch_file(
                fb_metal_m,
                '#include "henge_gpu_surface.h"',
                '#import "fb_metal.h"\n',
                '#import "fb_metal.h"\n#include <IOSurface/IOSurfaceRef.h>\n#include <time.h>\n#include "henge_platform.h"\n#include "henge_gpu_surface.h"\n',
            )
        elif '#include "fb_metal.h"\n' in fb_text:
            patch_file(
                fb_metal_m,
                '#include "henge_gpu_surface.h"',
                '#include "fb_metal.h"\n',
                '#include "fb_metal.h"\n#include <IOSurface/IOSurfaceRef.h>\n#include <time.h>\n#include "henge_platform.h"\n#include "henge_gpu_surface.h"\n',
            )
        else:
            fb_metal_m.write_text('#include <IOSurface/IOSurfaceRef.h>\n#include <time.h>\n#include "henge_platform.h"\n#include "henge_gpu_surface.h"\n' + fb_text, encoding="utf-8")
            print(f"[patch] {fb_metal_m}: prepended henge_platform.h + henge_gpu_surface.h")
    else:
        print(f"[patch] {fb_metal_m}: header already applied")
    patch_file(
        fb_metal_m,
        "srgbPipeline;",
        """    _Atomic(uint64_t) framesPresented;
    uint64_t lastHash;
    CGSize lastDrawableSize;
}""",
        """    _Atomic(uint64_t) framesPresented;
    uint64_t lastHashEven;
    uint64_t lastHashOdd;
    uint32_t hashParity;
    uint64_t lastVgpuEpoch;
    uint64_t lastPresentNs;
    BOOL vgpuForceFullUpload;
    id<MTLTexture> backTexture;
    uint32_t backTexW;
    uint32_t backTexH;
    uint32_t texSlotIndex;
    BOOL slotDirtyFull[2];
    BOOL slotDirtyValid[2];
    uint32_t slotDirtyX0[2];
    uint32_t slotDirtyY0[2];
    uint32_t slotDirtyX1[2];
    uint32_t slotDirtyY1[2];
    id<MTLRenderPipelineState> srgbPipeline;
    BOOL srgbPipelineFailed;
    id<MTLTexture> ioSurfaceTexture;
    uint32_t lastIoSurfaceID;
    uint32_t ioTexW;
    uint32_t ioTexH;
    id<MTLRenderPipelineState> cursorPipeline;
    BOOL cursorPipelineFailed;
    id<MTLTexture> cursorTexture;
    uint32_t cursorTexW;
    uint32_t cursorTexH;
    uint64_t lastCursorTexGen;
    id<MTLTexture> cursorTextureBack;
    uint32_t cursorTexWBack;
    uint32_t cursorTexHBack;
    uint64_t lastCursorTexGenBack;
    uint32_t activeCursorSlot;
    dispatch_queue_t presentQueue;
    _Atomic(int) tickInProgress;
    _Atomic(int) presentScheduled;
    _Atomic(int) presentPending;
    _Atomic(int) waitingForSem;
    _Atomic(int) pacingScheduled;
    dispatch_semaphore_t inFlightSem;
    CGSize lastDrawableSize;
}""",
    )
    patch_file(
        fb_metal_m,
        "presentQueue = dispatch_queue_create(",
        """        fb = display;
        lock = OS_UNFAIR_LOCK_INIT;
        device = MTLCreateSystemDefaultDevice();""",
        """        fb = display;
        lock = OS_UNFAIR_LOCK_INIT;
        inFlightSem = dispatch_semaphore_create(2);
        vgpuForceFullUpload = YES;
        slotDirtyFull[0] = YES;
        slotDirtyFull[1] = YES;
        presentQueue = dispatch_queue_create("io.hengelinux.fb.present", DISPATCH_QUEUE_SERIAL);
        device = MTLCreateSystemDefaultDevice();""",
    )
    patch_file(
        fb_metal_m,
        "vgpuForceFullUpload = YES;\n    lastCursorTexGen = 0;",
        """    layer = newLayer;
    lastHash = 0;
    lastDrawableSize = CGSizeZero;""",
        """    layer = newLayer;
    lastHashEven = 0;
    lastHashOdd = 0;
    hashParity = 0;
    lastVgpuEpoch = 0;
    vgpuForceFullUpload = YES;
    backTexture = nil;
    backTexW = 0u;
    backTexH = 0u;
    texSlotIndex = 0u;
    slotDirtyFull[0] = YES;
    slotDirtyFull[1] = YES;
    slotDirtyValid[0] = NO;
    slotDirtyValid[1] = NO;
    ioSurfaceTexture = nil;
    lastIoSurfaceID = 0u;
    ioTexW = 0u;
    ioTexH = 0u;
    lastCursorTexGen = 0;
    cursorTextureBack = nil;
    cursorTexWBack = 0u;
    cursorTexHBack = 0u;
    lastCursorTexGenBack = 0;
    activeCursorSlot = 0u;
    lastDrawableSize = CGSizeZero;""",
    )
    patch_file(
        fb_metal_m,
        "quick_frame_hash_parity(",
        """static uint64_t quick_frame_hash(const uint8_t *px, uint32_t w, uint32_t h, uint32_t stride) {
    uint64_t hash = ((uint64_t)w << 32) ^ h ^ stride;
    uint32_t step_y = h > 128 ? h / 128 : 1;
    for (uint32_t y = 0; y < h; y += step_y) {
        const uint64_t *row = (const uint64_t *)(px + (size_t)y * stride);
        uint32_t qwords = (w * 4) / 8;
        uint32_t step_x = qwords > 64 ? qwords / 64 : 1;
        for (uint32_t x = 0; x < qwords; x += step_x) {
            hash = (hash ^ row[x]) * 0x9e3779b97f4a7c15ull;
        }
    }
    return hash ? hash : 1;
}""",
        """/* 4-way unrolled alternating-parity hash: covers every row within 2 ticks (33 ms)
 * while eliminating serial multiply latency and halving per-tick RAM bandwidth. */
static uint64_t quick_frame_hash_parity(const uint8_t *px, uint32_t w, uint32_t h, uint32_t stride, uint32_t parity) {
    uint64_t h0 = ((uint64_t)w << 32) ^ h ^ stride ^ ((uint64_t)parity << 63);
    uint64_t h1 = 0x517cc1b727220a95ull ^ stride;
    uint64_t h2 = 0x9e3779b97f4a7c15ull ^ w;
    uint64_t h3 = 0xbf58476d1ce4e5b9ull ^ h;
    uint32_t row_bytes = w * 4u;
    uint32_t step_y = (h > 64u) ? 2u : 1u;
    uint32_t start_y = (step_y == 2u) ? (parity & 1u) : 0u;
    if ((((uintptr_t)px & 7u) == 0u) && ((stride & 7u) == 0u)) {
        uint32_t qwords = row_bytes >> 3;
        uint32_t q4 = qwords & ~3u;
        BOOL has_tail32 = (row_bytes & 4u) != 0u;
        for (uint32_t y = start_y; y < h; y += step_y) {
            const uint64_t *row = (const uint64_t *)(const void *)(px + (size_t)y * stride);
            uint32_t x = 0;
            for (; x < q4; x += 4u) {
                h0 = (h0 ^ row[x + 0u]) * 0x9e3779b97f4a7c15ull;
                h1 = (h1 ^ row[x + 1u]) * 0xbf58476d1ce4e5b9ull;
                h2 = (h2 ^ row[x + 2u]) * 0x94d049bb133111ebull;
                h3 = (h3 ^ row[x + 3u]) * 0x517cc1b727220a95ull;
            }
            for (; x < qwords; x++) {
                h0 = (h0 ^ row[x]) * 0x9e3779b97f4a7c15ull;
            }
            if (has_tail32) {
                const uint32_t *tail = (const uint32_t *)(const void *)(row + qwords);
                h1 = (h1 ^ (uint64_t)(*tail)) * 0xbf58476d1ce4e5b9ull;
            }
        }
    } else {
        for (uint32_t y = start_y; y < h; y += step_y) {
            const uint8_t *row = px + (size_t)y * stride;
            for (uint32_t x = 0; x < row_bytes; x++) {
                h0 = (h0 ^ (uint64_t)row[x]) * 0x9e3779b97f4a7c15ull;
            }
        }
    }
    uint64_t hash = h0 ^ (h1 >> 1) ^ (h2 << 1) ^ (h3 >> 3);
    return hash ? hash : 1;
}""",
    )
    patch_file(
        fb_metal_m,
        "ensureSrgbPipelineLocked",
        """- (void)tick {
    @autoreleasepool {""",
        """- (BOOL)ensureSrgbPipelineLocked {
    if (srgbPipeline) return YES;
    if (srgbPipelineFailed || !device) return NO;
    static NSString *const kHengeSrgbShaderSource =
        @"#include <metal_stdlib>\\n"
        @"using namespace metal;\\n"
        @"struct HengeSrgbOut {\\n"
        @"    float4 pos [[position]];\\n"
        @"    float2 uv;\\n"
        @"};\\n"
        @"vertex HengeSrgbOut henge_srgb_vs(uint vid [[vertex_id]],\\n"
        @"                                  constant float2 &scale [[buffer(0)]]) {\\n"
        @"    float2 pos[4] = { float2(-1, 1), float2(1, 1), float2(-1, -1), float2(1, -1) };\\n"
        @"    float2 uv[4]  = { float2(0, 0),  float2(1, 0), float2(0, 1),   float2(1, 1) };\\n"
        @"    HengeSrgbOut o;\\n"
        @"    o.pos = float4(pos[vid] * scale, 0.0f, 1.0f);\\n"
        @"    o.uv = uv[vid];\\n"
        @"    return o;\\n"
        @"}\\n"
        @"fragment float4 henge_srgb_fs(HengeSrgbOut in [[stage_in]],\\n"
        @"                              texture2d<float> tex [[texture(0)]]) {\\n"
        @"    constexpr sampler s(mag_filter::linear, min_filter::linear, address::clamp_to_edge);\\n"
        @"    float4 c = tex.sample(s, in.uv);\\n"
        @"    float3 lin = clamp(c.rgb, 0.0f, 1.0f);\\n"
        @"    float3 lo = lin * 12.92f;\\n"
        @"    float3 hi = 1.055f * pow(lin, float3(1.0f / 2.4f)) - 0.055f;\\n"
        @"    float3 enc = select(hi, lo, lin <= float3(0.0031308f));\\n"
        @"    return float4(enc, 1.0f);\\n"
        @"}\\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:kHengeSrgbShaderSource options:nil error:&err];
    id<MTLFunction> vf = lib ? [lib newFunctionWithName:@"henge_srgb_vs"] : nil;
    id<MTLFunction> ff = lib ? [lib newFunctionWithName:@"henge_srgb_fs"] : nil;
    if (!vf || !ff) {
        srgbPipelineFailed = YES;
        return NO;
    }
    MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
    desc.vertexFunction = vf;
    desc.fragmentFunction = ff;
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    srgbPipeline = [device newRenderPipelineStateWithDescriptor:desc error:&err];
    if (!srgbPipeline) {
        srgbPipelineFailed = YES;
        return NO;
    }
    return YES;
}

- (BOOL)ensureCursorPipelineLocked {
    if (cursorPipeline) return YES;
    if (cursorPipelineFailed || !device) return NO;
    static NSString *const kHengeCursorShaderSource =
        @"#include <metal_stdlib>\\n"
        @"using namespace metal;\\n"
        @"struct HengeCursorOut {\\n"
        @"    float4 pos [[position]];\\n"
        @"    float2 uv;\\n"
        @"};\\n"
        @"vertex HengeCursorOut henge_cursor_vs(uint vid [[vertex_id]],\\n"
        @"                                      constant float4 *params [[buffer(0)]]) {\\n"
        @"    float4 rect = params[0];\\n"
        @"    float4 uvr = params[1];\\n"
        @"    float2 pos[4] = {\\n"
        @"        float2(rect.x, rect.y),\\n"
        @"        float2(rect.z, rect.y),\\n"
        @"        float2(rect.x, rect.w),\\n"
        @"        float2(rect.z, rect.w)\\n"
        @"    };\\n"
        @"    float2 uv[4] = {\\n"
        @"        float2(uvr.x, uvr.y),\\n"
        @"        float2(uvr.z, uvr.y),\\n"
        @"        float2(uvr.x, uvr.w),\\n"
        @"        float2(uvr.z, uvr.w)\\n"
        @"    };\\n"
        @"    HengeCursorOut o;\\n"
        @"    o.pos = float4(pos[vid], 0.0f, 1.0f);\\n"
        @"    o.uv = uv[vid];\\n"
        @"    return o;\\n"
        @"}\\n"
        @"fragment float4 henge_cursor_fs(HengeCursorOut in [[stage_in]],\\n"
        @"                                texture2d<float> tex [[texture(0)]]) {\\n"
        @"    constexpr sampler s(mag_filter::linear, min_filter::linear, address::clamp_to_edge);\\n"
        @"    float4 c = tex.sample(s, in.uv);\\n"
        @"    float maxRGB = max(c.r, max(c.g, c.b));\\n"
        @"    if (maxRGB > c.a + 0.004f) {\\n"
        @"        c.rgb *= c.a;\\n"
        @"    }\\n"
        @"    return c;\\n"
        @"}\\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:kHengeCursorShaderSource options:nil error:&err];
    id<MTLFunction> vf = lib ? [lib newFunctionWithName:@"henge_cursor_vs"] : nil;
    id<MTLFunction> ff = lib ? [lib newFunctionWithName:@"henge_cursor_fs"] : nil;
    if (!vf || !ff) {
        cursorPipelineFailed = YES;
        return NO;
    }
    MTLRenderPipelineDescriptor *desc = [[MTLRenderPipelineDescriptor alloc] init];
    desc.vertexFunction = vf;
    desc.fragmentFunction = ff;
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    desc.colorAttachments[0].blendingEnabled = YES;
    desc.colorAttachments[0].rgbBlendOperation = MTLBlendOperationAdd;
    desc.colorAttachments[0].alphaBlendOperation = MTLBlendOperationAdd;
    desc.colorAttachments[0].sourceRGBBlendFactor = MTLBlendFactorOne;
    desc.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
    desc.colorAttachments[0].sourceAlphaBlendFactor = MTLBlendFactorOne;
    desc.colorAttachments[0].destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
    cursorPipeline = [device newRenderPipelineStateWithDescriptor:desc error:&err];
    if (!cursorPipeline) {
        cursorPipelineFailed = YES;
        return NO;
    }
    return YES;
}

- (void)schedulePresent {
    if (hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused()) return;
    if (atomic_exchange_explicit(&presentScheduled, 1, memory_order_acq_rel) != 0) return;
    dispatch_queue_t q = presentQueue;
    if (!q) {
        atomic_store_explicit(&presentScheduled, 0, memory_order_release);
        return;
    }
    __weak HvFbMetalPresenter *weakSelf = self;
    dispatch_async(q, ^{
        HvFbMetalPresenter *strongSelf = weakSelf;
        if (!strongSelf) return;
        atomic_store_explicit(&strongSelf->presentScheduled, 0, memory_order_release);
        [strongSelf tick];
    });
}

- (void)schedulePresentAfterNs:(uint64_t)delayNs {
    if (hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused()) return;
    if (delayNs < 1000000ull) delayNs = 1000000ull; /* >= 1 ms floor to prevent spin */
    if (delayNs > 100000000ull) delayNs = 100000000ull;
    if (atomic_exchange_explicit(&pacingScheduled, 1, memory_order_acq_rel) != 0) return;
    dispatch_queue_t q = presentQueue;
    if (!q) {
        atomic_store_explicit(&pacingScheduled, 0, memory_order_release);
        return;
    }
    __weak HvFbMetalPresenter *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)delayNs), q, ^{
        HvFbMetalPresenter *strongSelf = weakSelf;
        if (!strongSelf) return;
        atomic_store_explicit(&strongSelf->pacingScheduled, 0, memory_order_release);
        [strongSelf tick];
    });
}

- (void)tick {
    if (hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused()) return;
    if (atomic_exchange_explicit(&tickInProgress, 1, memory_order_acq_rel) != 0) {
        atomic_store_explicit(&presentPending, 1, memory_order_release);
        return;
    }
    @try {
        [self _hengeUnlockedTick];
    } @catch (NSException *ex) {
        (void)ex;
    } @finally {
        atomic_store_explicit(&tickInProgress, 0, memory_order_release);
        if (atomic_exchange_explicit(&presentPending, 0, memory_order_acq_rel) != 0 &&
            !hengelinux_is_render_paused() &&
            !hengelinux_is_display_presentation_paused()) {
            [self schedulePresent];
        }
    }
}

- (void)_hengeUnlockedTick {
    @autoreleasepool {""",
    )
    patch_file(
        fb_metal_m,
        "hv_fb_display_peek_vgpu(",
        """        if (hv_fb_display_get_frame(fb, &px, &w, &h, &stride) != 0) return;

        os_unfair_lock_lock(&lock);
        CAMetalLayer *curLayer = layer;
        if (!curLayer || !device || !pipeline || !queue) {
            os_unfair_lock_unlock(&lock);
            return;
        }

        CGSize dsize = curLayer.drawableSize;
        if (dsize.width < 4 || dsize.height < 4) {
            os_unfair_lock_unlock(&lock);
            return;
        }

        uint64_t hval = quick_frame_hash(px, w, h, stride);
        BOOL sizeChanged = !CGSizeEqualToSize(dsize, lastDrawableSize);
        if (hval == lastHash && !sizeChanged && texW == w && texH == h) {
            os_unfair_lock_unlock(&lock);
            return;
        }

        if (!texture || texW != w || texH != h) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                          width:w
                                                                                         height:h
                                                                                      mipmapped:NO];
            td.usage = MTLTextureUsageShaderRead;
            texture = [device newTextureWithDescriptor:td];
            texW = w;
            texH = h;
        }

        [texture replaceRegion:MTLRegionMake2D(0, 0, w, h)
                   mipmapLevel:0
                     withBytes:px
                   bytesPerRow:stride];

        id<CAMetalDrawable> drawable = [curLayer nextDrawable];
        if (!drawable) {
            os_unfair_lock_unlock(&lock);
            return;
        }

        float dstAspect = (float)(dsize.width / dsize.height);
        float srcAspect = (float)w / (float)h;
        float scale[2] = {1.0f, 1.0f};
        if (dstAspect > srcAspect) {
            scale[0] = srcAspect / dstAspect;
        } else {
            scale[1] = dstAspect / srcAspect;
        }

        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture = drawable.texture;
        rp.colorAttachments[0].loadAction = MTLLoadActionClear;
        rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
        rp.colorAttachments[0].storeAction = MTLStoreActionStore;

        id<MTLCommandBuffer> cb = [queue commandBuffer];
        id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
        [enc setRenderPipelineState:pipeline];
        [enc setVertexBytes:scale length:sizeof(scale) atIndex:0];
        [enc setFragmentTexture:texture atIndex:0];
        [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4];
        [enc endEncoding];
        [cb presentDrawable:drawable];
        [cb commit];

        lastHash = hval;
        lastDrawableSize = dsize;
        atomic_fetch_add_explicit(&framesPresented, 1, memory_order_relaxed);
        os_unfair_lock_unlock(&lock);""",
        """        BOOL renderLocked = NO;
        BOOL unfairLocked = NO;
        dispatch_semaphore_t sem = nil;
        BOOL semAcquired = NO;
        @try {
            hengelinux_render_lock();
            renderLocked = YES;
            if (hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused() || !fb) return;

            HvFbVgpuSnapshot vgpuSnap;
            memset(&vgpuSnap, 0, sizeof vgpuSnap);
            BOOL vgpuMode = (hv_fb_display_peek_vgpu(fb, &vgpuSnap) == 0 && vgpuSnap.active != 0);
            /* Under -fobjc-arc, assigning bridged pointers to __strong locals while
             * hengelinux_render_lock() is held retains them across the temporary unlock
             * around CAMetalLayer.nextDrawable(). */
            id<MTLTexture> directMetalTex = (vgpuMode && vgpuSnap.mtl_texture != NULL)
                ? (__bridge id<MTLTexture>)vgpuSnap.mtl_texture
                : nil;
            id<MTLSharedEvent> snapSharedEvent = (vgpuMode && vgpuSnap.shared_event != NULL)
                ? (__bridge id<MTLSharedEvent>)vgpuSnap.shared_event
                : nil;
            BOOL hasDirectMetalTex = (directMetalTex != nil &&
                                      vgpuSnap.iosurface_w >= 4u && vgpuSnap.iosurface_h >= 4u &&
                                      vgpuSnap.iosurface_w <= 8192u && vgpuSnap.iosurface_h <= 8192u);
            BOOL hasIoSurface = (!hasDirectMetalTex && vgpuMode && vgpuSnap.iosurface != NULL &&
                                 vgpuSnap.iosurface_w >= 4u && vgpuSnap.iosurface_h >= 4u &&
                                 vgpuSnap.iosurface_w <= 8192u && vgpuSnap.iosurface_h <= 8192u);
            if (hasDirectMetalTex || hasIoSurface) {
                px = NULL;
                w = vgpuSnap.iosurface_w;
                h = vgpuSnap.iosurface_h;
                stride = 0u;
            } else {
                if (hv_fb_display_get_frame(fb, &px, &w, &h, &stride) != 0) return;
                if (!px || w < 4 || h < 4 || w > 8192 || h > 8192 || stride < w * 4u) return;
            }

            os_unfair_lock_lock(&lock);
            unfairLocked = YES;
            CAMetalLayer *curLayer = layer;
            if (!curLayer || curLayer.hidden || !device || !pipeline || !queue) return;

            CGSize dsize = curLayer.drawableSize;
            if (dsize.width < 4 || dsize.height < 4) return;

            uint64_t nowNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            uint64_t minIntervalNs = henge_gpu_telemetry_min_frame_interval_ns();
            if (vgpuMode && lastPresentNs > 0ull && nowNs > lastPresentNs &&
                (nowNs - lastPresentNs) < minIntervalNs) {
                if (vgpuSnap.epoch != lastVgpuEpoch) {
                    uint64_t remaining = minIntervalNs - (nowNs - lastPresentNs);
                    [self schedulePresentAfterNs:remaining];
                }
                return;
            }

            BOOL sizeChanged = !CGSizeEqualToSize(dsize, lastDrawableSize);
            uint32_t parity = 0u;
            uint64_t hval = 0ull;

            uint32_t curIoSurfaceID = hasIoSurface
                ? (uint32_t)IOSurfaceGetID((IOSurfaceRef)vgpuSnap.iosurface)
                : 0u;
            if (!hasIoSurface && ioSurfaceTexture != nil) {
                ioSurfaceTexture = nil;
                lastIoSurfaceID = 0u;
                ioTexW = 0u;
                ioTexH = 0u;
            }

            if (vgpuMode) {
                uint32_t curSlot = texSlotIndex & 1u;
                id<MTLTexture> curSlotTex = (curSlot == 0u) ? texture : backTexture;
                uint32_t curSlotW = (curSlot == 0u) ? texW : backTexW;
                uint32_t curSlotH = (curSlot == 0u) ? texH : backTexH;
                BOOL surfaceDirty = hasDirectMetalTex
                    ? NO
                    : (hasIoSurface
                        ? (!ioSurfaceTexture || curIoSurfaceID == 0u || lastIoSurfaceID != curIoSurfaceID ||
                           ioTexW != w || ioTexH != h)
                        : (!curSlotTex || curSlotW != w || curSlotH != h ||
                           vgpuForceFullUpload || slotDirtyFull[curSlot] || slotDirtyValid[curSlot]));
                BOOL needsPresent = (vgpuSnap.epoch != lastVgpuEpoch) || sizeChanged || surfaceDirty;
                if (!needsPresent) return;
            } else {
                lastVgpuEpoch = 0ull;
                vgpuForceFullUpload = YES;
                slotDirtyFull[0] = YES;
                slotDirtyFull[1] = YES;
                slotDirtyValid[0] = NO;
                slotDirtyValid[1] = NO;
                parity = hashParity & 1u;
                hashParity++;
                hval = quick_frame_hash_parity(px, w, h, stride, parity);
                uint64_t prevHash = parity ? lastHashOdd : lastHashEven;
                uint32_t prevSlot = (texSlotIndex ^ 1u) & 1u;
                uint32_t prevW = (prevSlot == 0u) ? texW : backTexW;
                uint32_t prevH = (prevSlot == 0u) ? texH : backTexH;
                if (hval == prevHash && !sizeChanged && prevW == w && prevH == h) return;
            }

            /* Non-blocking GPU backpressure: cap in-flight command buffers at 2 so
             * rapid guest redraws never saturate CoreAnimation or stall the UI. */
            sem = inFlightSem;
            if (sem) {
                if (dispatch_semaphore_wait(sem, DISPATCH_TIME_NOW) != 0) {
                    if (vgpuMode) {
                        atomic_store_explicit(&waitingForSem, 1, memory_order_release);
                    }
                    return;
                }
                semAcquired = YES;
            }

            id<MTLTexture> uploadTex = nil;
            id<MTLSharedEvent> waitSharedEvent = nil;
            uint64_t waitSignalValue = 0ull;
            BOOL useSrgb = (vgpuMode && vgpuSnap.is_srgb != 0);

            if (hasDirectMetalTex) {
                uploadTex = directMetalTex;
                w = vgpuSnap.iosurface_w;
                h = vgpuSnap.iosurface_h;
                if (snapSharedEvent != nil && vgpuSnap.signal_value > 0ull) {
                    waitSharedEvent = snapSharedEvent;
                    waitSignalValue = vgpuSnap.signal_value;
                }
            } else if (vgpuMode && vgpuSnap.iosurface != NULL &&
                vgpuSnap.iosurface_w >= 4u && vgpuSnap.iosurface_h >= 4u) {
                /* Zero-copy IOSurfaceRef consumer path (Phase 0.3.0-C). */
                if (!ioSurfaceTexture || curIoSurfaceID == 0u || lastIoSurfaceID != curIoSurfaceID ||
                    ioTexW != vgpuSnap.iosurface_w || ioTexH != vgpuSnap.iosurface_h) {
                    MTLTextureDescriptor *itd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                   width:vgpuSnap.iosurface_w
                                                                                                  height:vgpuSnap.iosurface_h
                                                                                               mipmapped:NO];
                    itd.usage = MTLTextureUsageShaderRead;
                    @try {
                        ioSurfaceTexture = [device newTextureWithDescriptor:itd
                                                                  iosurface:(IOSurfaceRef)vgpuSnap.iosurface
                                                                      plane:0];
                    } @catch (NSException *ex) {
                        (void)ex;
                        ioSurfaceTexture = nil;
                    }
                    lastIoSurfaceID = ioSurfaceTexture ? curIoSurfaceID : 0u;
                    ioTexW = ioSurfaceTexture ? vgpuSnap.iosurface_w : 0u;
                    ioTexH = ioSurfaceTexture ? vgpuSnap.iosurface_h : 0u;
                }
                if (ioSurfaceTexture) {
                    uploadTex = ioSurfaceTexture;
                    w = vgpuSnap.iosurface_w;
                    h = vgpuSnap.iosurface_h;
                    if (snapSharedEvent != nil && vgpuSnap.signal_value > 0ull) {
                        waitSharedEvent = snapSharedEvent;
                        waitSignalValue = vgpuSnap.signal_value;
                    }
                }
            }

            if (!uploadTex) {
                if (!px || stride < w * 4u) return;
                if (vgpuMode) {
                    uint32_t dx = 0u, dy = 0u, dw = 0u, dh = 0u;
                    int dfull = 0;
                    int hasDirty = hv_fb_display_consume_vgpu_dirty(fb, &dx, &dy, &dw, &dh, &dfull);
                    if (vgpuForceFullUpload || (hasDirty && dfull)) {
                        slotDirtyFull[0] = YES;
                        slotDirtyFull[1] = YES;
                        slotDirtyValid[0] = NO;
                        slotDirtyValid[1] = NO;
                        vgpuForceFullUpload = NO;
                    } else if (hasDirty && dw > 0u && dh > 0u && dx < w && dy < h) {
                        if (dw > w - dx) dw = w - dx;
                        if (dh > h - dy) dh = h - dy;
                        if (dw > 0u && dh > 0u) {
                            uint32_t x1 = dx + dw;
                            uint32_t y1 = dy + dh;
                            for (int s = 0; s < 2; s++) {
                                if (slotDirtyFull[s]) continue;
                                if (!slotDirtyValid[s]) {
                                    slotDirtyValid[s] = YES;
                                    slotDirtyX0[s] = dx;
                                    slotDirtyY0[s] = dy;
                                    slotDirtyX1[s] = x1;
                                    slotDirtyY1[s] = y1;
                                } else {
                                    if (dx < slotDirtyX0[s]) slotDirtyX0[s] = dx;
                                    if (dy < slotDirtyY0[s]) slotDirtyY0[s] = dy;
                                    if (x1 > slotDirtyX1[s]) slotDirtyX1[s] = x1;
                                    if (y1 > slotDirtyY1[s]) slotDirtyY1[s] = y1;
                                }
                            }
                        }
                    }
                }

                /* Double-buffer 2D textures across the 2 in-flight command buffers so
                 * replaceRegion: never mutates a texture currently sampled by the GPU. */
                uint32_t slot = texSlotIndex & 1u;
                id<MTLTexture> targetTex = (slot == 0u) ? texture : backTexture;
                uint32_t targetW = (slot == 0u) ? texW : backTexW;
                uint32_t targetH = (slot == 0u) ? texH : backTexH;
                if (!targetTex || targetW != w || targetH != h) {
                    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                  width:w
                                                                                                 height:h
                                                                                              mipmapped:NO];
                    td.usage = MTLTextureUsageShaderRead;
                    targetTex = [device newTextureWithDescriptor:td];
                    if (slot == 0u) {
                        texture = targetTex;
                        texW = targetTex ? w : 0u;
                        texH = targetTex ? h : 0u;
                    } else {
                        backTexture = targetTex;
                        backTexW = targetTex ? w : 0u;
                        backTexH = targetTex ? h : 0u;
                    }
                    if (!targetTex) return;
                    slotDirtyFull[slot] = YES;
                    slotDirtyValid[slot] = NO;
                }

                if (!vgpuMode || slotDirtyFull[slot]) {
                    [targetTex replaceRegion:MTLRegionMake2D(0, 0, w, h)
                                 mipmapLevel:0
                                   withBytes:px
                                 bytesPerRow:stride];
                } else if (slotDirtyValid[slot]) {
                    uint32_t x0 = slotDirtyX0[slot];
                    uint32_t y0 = slotDirtyY0[slot];
                    uint32_t x1 = slotDirtyX1[slot];
                    uint32_t y1 = slotDirtyY1[slot];
                    if (x1 > w) x1 = w;
                    if (y1 > h) y1 = h;
                    if (x0 < x1 && y0 < y1) {
                        const uint8_t *src = px + (size_t)y0 * stride + (size_t)x0 * 4u;
                        [targetTex replaceRegion:MTLRegionMake2D(x0, y0, x1 - x0, y1 - y0)
                                     mipmapLevel:0
                                       withBytes:src
                                     bytesPerRow:stride];
                    }
                }
                slotDirtyFull[slot] = NO;
                slotDirtyValid[slot] = NO;
                uploadTex = targetTex;
            }
            id<MTLRenderPipelineState> activePipe = pipeline;
            if (useSrgb && [self ensureSrgbPipelineLocked] && srgbPipeline) {
                activePipe = srgbPipeline;
            }
            id<MTLTexture> uploadCursorTex = nil;
            id<MTLRenderPipelineState> curCursorPipe = nil;
            BOOL drawCursor = NO;
            uint32_t curW = 0u, curH = 0u;
            int32_t curX = 0, curY = 0, curHotX = 0, curHotY = 0;

            if (vgpuMode && vgpuSnap.cursor_visible && vgpuSnap.cursor_pixels &&
                vgpuSnap.cursor_w > 0u && vgpuSnap.cursor_h > 0u &&
                vgpuSnap.cursor_w <= 256u && vgpuSnap.cursor_h <= 256u &&
                vgpuSnap.cursor_stride >= vgpuSnap.cursor_w * 4u) {
                if ([self ensureCursorPipelineLocked]) {
                    uint32_t curSlot = activeCursorSlot & 1u;
                    id<MTLTexture> curSlotTex = (curSlot == 0u) ? cursorTexture : cursorTextureBack;
                    uint32_t curSlotW = (curSlot == 0u) ? cursorTexW : cursorTexWBack;
                    uint32_t curSlotH = (curSlot == 0u) ? cursorTexH : cursorTexHBack;
                    uint64_t curSlotGen = (curSlot == 0u) ? lastCursorTexGen : lastCursorTexGenBack;
                    id<MTLTexture> chosenCurTex = nil;
                    if (curSlotTex && curSlotW == vgpuSnap.cursor_w && curSlotH == vgpuSnap.cursor_h &&
                        curSlotGen == vgpuSnap.cursor_tex_gen) {
                        chosenCurTex = curSlotTex;
                    } else {
                        uint32_t nextSlot = (curSlot ^ 1u) & 1u;
                        id<MTLTexture> nextTex = (nextSlot == 0u) ? cursorTexture : cursorTextureBack;
                        uint32_t nextW = (nextSlot == 0u) ? cursorTexW : cursorTexWBack;
                        uint32_t nextH = (nextSlot == 0u) ? cursorTexH : cursorTexHBack;
                        if (!nextTex || nextW != vgpuSnap.cursor_w || nextH != vgpuSnap.cursor_h) {
                            MTLTextureDescriptor *ctd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                           width:vgpuSnap.cursor_w
                                                                                                          height:vgpuSnap.cursor_h
                                                                                                       mipmapped:NO];
                            ctd.usage = MTLTextureUsageShaderRead;
                            nextTex = [device newTextureWithDescriptor:ctd];
                            if (nextSlot == 0u) {
                                cursorTexture = nextTex;
                                cursorTexW = nextTex ? vgpuSnap.cursor_w : 0u;
                                cursorTexH = nextTex ? vgpuSnap.cursor_h : 0u;
                            } else {
                                cursorTextureBack = nextTex;
                                cursorTexWBack = nextTex ? vgpuSnap.cursor_w : 0u;
                                cursorTexHBack = nextTex ? vgpuSnap.cursor_h : 0u;
                            }
                        }
                        if (nextTex) {
                            [nextTex replaceRegion:MTLRegionMake2D(0, 0, vgpuSnap.cursor_w, vgpuSnap.cursor_h)
                                       mipmapLevel:0
                                         withBytes:vgpuSnap.cursor_pixels
                                       bytesPerRow:vgpuSnap.cursor_stride];
                            if (nextSlot == 0u) {
                                lastCursorTexGen = vgpuSnap.cursor_tex_gen;
                            } else {
                                lastCursorTexGenBack = vgpuSnap.cursor_tex_gen;
                            }
                            activeCursorSlot = nextSlot;
                            chosenCurTex = nextTex;
                        }
                    }
                    if (chosenCurTex) {
                        uploadCursorTex = chosenCurTex;
                        curCursorPipe = cursorPipeline;
                        curW = vgpuSnap.cursor_w;
                        curH = vgpuSnap.cursor_h;
                        curX = vgpuSnap.cursor_x;
                        curY = vgpuSnap.cursor_y;
                        curHotX = vgpuSnap.cursor_hot_x;
                        curHotY = vgpuSnap.cursor_hot_y;
                        drawCursor = YES;
                    }
                }
            }

            /* Release both locks before calling CAMetalLayer.nextDrawable() so
             * Main Thread willResignActive / HDMI hotplug / rotation never AB-BA
             * deadlocks waiting on hengelinux_render_lock() or p->lock. */
            os_unfair_lock_unlock(&lock);
            unfairLocked = NO;
            hengelinux_render_unlock();
            renderLocked = NO;

            id<CAMetalDrawable> drawable = [curLayer nextDrawable];
            if (!drawable || !drawable.texture || drawable.texture.width < 4 || drawable.texture.height < 4) {
                return;
            }

            hengelinux_render_lock();
            renderLocked = YES;
            if (hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused()) return;

            os_unfair_lock_lock(&lock);
            unfairLocked = YES;
            BOOL validTex = (uploadTex == texture || uploadTex == backTexture || uploadTex == ioSurfaceTexture ||
                             (directMetalTex != nil && uploadTex == directMetalTex));
            if (drawCursor && uploadCursorTex != cursorTexture && uploadCursorTex != cursorTextureBack) {
                drawCursor = NO;
            }
            if (!fb || layer != curLayer || curLayer.hidden || !validTex || !queue || !activePipe) {
                return;
            }

            CGSize actualSize = CGSizeMake((CGFloat)drawable.texture.width, (CGFloat)drawable.texture.height);
            float dstAspect = (float)(actualSize.width / actualSize.height);
            float srcAspect = (float)w / (float)h;
            float scale[2] = {1.0f, 1.0f};
            if (dstAspect > srcAspect) {
                scale[0] = srcAspect / dstAspect;
            } else {
                scale[1] = dstAspect / srcAspect;
            }

            MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture = drawable.texture;
            rp.colorAttachments[0].loadAction = MTLLoadActionClear;
            rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
            rp.colorAttachments[0].storeAction = MTLStoreActionStore;

            id<MTLCommandBuffer> cb = [queue commandBuffer];
            if (!cb) return;
            if (waitSharedEvent != nil && waitSignalValue > 0ull) {
                [cb encodeWaitForEvent:waitSharedEvent value:waitSignalValue];
            }
            id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
            if (!enc) return;

            [enc setRenderPipelineState:activePipe];
            [enc setVertexBytes:scale length:sizeof(scale) atIndex:0];
            [enc setFragmentTexture:uploadTex atIndex:0];
            [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4];

            if (drawCursor && uploadCursorTex && curCursorPipe && curW > 0u && curH > 0u) {
                float gx0 = (float)(curX - curHotX);
                float gy0 = (float)(curY - curHotY);
                float gx1 = gx0 + (float)curW;
                float gy1 = gy0 + (float)curH;
                float u0 = 0.0f, v0 = 0.0f, u1 = 1.0f, v1 = 1.0f;
                if (gx0 < 0.0f) { u0 = -gx0 / (float)curW; gx0 = 0.0f; }
                if (gy0 < 0.0f) { v0 = -gy0 / (float)curH; gy0 = 0.0f; }
                if (gx1 > (float)w) { u1 = 1.0f - (gx1 - (float)w) / (float)curW; gx1 = (float)w; }
                if (gy1 > (float)h) { v1 = 1.0f - (gy1 - (float)h) / (float)curH; gy1 = (float)h; }
                if (gx1 > gx0 && gy1 > gy0) {
                    float ndcLeft = ((gx0 / (float)w) * 2.0f - 1.0f) * scale[0];
                    float ndcRight = ((gx1 / (float)w) * 2.0f - 1.0f) * scale[0];
                    float ndcTop = (1.0f - (gy0 / (float)h) * 2.0f) * scale[1];
                    float ndcBottom = (1.0f - (gy1 / (float)h) * 2.0f) * scale[1];
                    float cursorParams[8] = {
                        ndcLeft, ndcTop, ndcRight, ndcBottom,
                        u0, v0, u1, v1
                    };
                    [enc setRenderPipelineState:curCursorPipe];
                    [enc setVertexBytes:cursorParams length:sizeof(cursorParams) atIndex:0];
                    [enc setFragmentTexture:uploadCursorTex atIndex:0];
                    [enc drawPrimitives:MTLPrimitiveTypeTriangleStrip vertexStart:0 vertexCount:4];
                }
            }

            [enc endEncoding];
            if (sem && semAcquired) {
                dispatch_semaphore_t cbSem = sem;
                __weak HvFbMetalPresenter *weakSelf = self;
                [cb addCompletedHandler:^(__unused id<MTLCommandBuffer> buf) {
                    dispatch_semaphore_signal(cbSem);
                    HvFbMetalPresenter *strongSelf = weakSelf;
                    if (strongSelf) {
                        int hadSemWait = atomic_exchange_explicit(&strongSelf->waitingForSem, 0, memory_order_acq_rel);
                        int hadPending = atomic_exchange_explicit(&strongSelf->presentPending, 0, memory_order_acq_rel);
                        if (hadSemWait != 0 || hadPending != 0) {
                            [strongSelf schedulePresent];
                        }
                    }
                }];
                semAcquired = NO;
            }
            [cb presentDrawable:drawable];
            [cb commit];

            if (uploadTex == texture || uploadTex == backTexture) {
                texSlotIndex = (uploadTex == texture) ? 1u : 0u;
            }
            if (vgpuMode) {
                lastVgpuEpoch = vgpuSnap.epoch;
            } else {
                if (parity) lastHashOdd = hval;
                else lastHashEven = hval;
            }
            lastPresentNs = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            lastDrawableSize = dsize;
            hengelinux_set_presented_fb_size(w, h);
            henge_gpu_telemetry_record_frame(lastPresentNs);
            henge_gpu_telemetry_set_metal_allocated_bytes((uint64_t)[device currentAllocatedSize]);
            atomic_fetch_add_explicit(&framesPresented, 1, memory_order_relaxed);
        } @finally {
            if (unfairLocked) os_unfair_lock_unlock(&lock);
            if (renderLocked) hengelinux_render_unlock();
            if (semAcquired && sem) dispatch_semaphore_signal(sem);
        }""",
    )
    patch_file(
        fb_metal_m,
        "void hv_fb_metal_notify_present(",
        """void hv_fb_metal_set_layer(HvFbDisplay *fb, void *ca_metal_layer) {
    HvFbMetalPresenter *p = ensure_presenter(fb);
    if (!p) return;
    [p setTargetLayer:(__bridge CAMetalLayer *)ca_metal_layer];
}""",
        """void hv_fb_metal_set_layer(HvFbDisplay *fb, void *ca_metal_layer) {
    if (!fb) return;
    if (!ca_metal_layer && !fb->metal) return;
    HvFbMetalPresenter *p = ensure_presenter(fb);
    if (!p) return;
    [p setTargetLayer:(__bridge CAMetalLayer *)ca_metal_layer];
}

void hv_fb_metal_notify_present(HvFbDisplay *fb) {
    if (!fb || hengelinux_is_render_paused() || hengelinux_is_display_presentation_paused()) return;
    pthread_mutex_lock(&fb->mu);
    HvFbMetalPresenter *p = (__bridge HvFbMetalPresenter *)fb->metal;
    pthread_mutex_unlock(&fb->mu);
    if (p) {
        [p schedulePresent];
    }
}

void hv_fb_metal_destroy(HvFbDisplay *fb) {
    if (!fb) return;
    hengelinux_render_lock();
    pthread_mutex_lock(&fb->mu);
    HvFbMetalPresenter *p = (__bridge_transfer HvFbMetalPresenter *)fb->metal;
    fb->metal = NULL;
    pthread_mutex_unlock(&fb->mu);
    if (p) {
        [p setTargetLayer:nil];
        os_unfair_lock_lock(&p->lock);
        p->texture = nil;
        p->texW = 0;
        p->texH = 0;
        p->backTexture = nil;
        p->backTexW = 0;
        p->backTexH = 0;
        p->texSlotIndex = 0;
        p->slotDirtyFull[0] = YES;
        p->slotDirtyFull[1] = YES;
        p->slotDirtyValid[0] = NO;
        p->slotDirtyValid[1] = NO;
        p->ioSurfaceTexture = nil;
        p->lastIoSurfaceID = 0u;
        p->ioTexW = 0;
        p->ioTexH = 0;
        p->srgbPipeline = nil;
        p->cursorTexture = nil;
        p->cursorTexW = 0;
        p->cursorTexH = 0;
        p->cursorTextureBack = nil;
        p->cursorTexWBack = 0;
        p->cursorTexHBack = 0;
        p->cursorPipeline = nil;
        p->pipeline = nil;
        p->queue = nil;
        p->device = nil;
        p->lastCursorTexGen = 0;
        p->lastCursorTexGenBack = 0;
        p->activeCursorSlot = 0;
        p->presentQueue = nil;
        p->fb = NULL;
        os_unfair_lock_unlock(&p->lock);
    }
    hengelinux_set_presented_fb_size(0u, 0u);
    hengelinux_render_unlock();
}""",
    )

    # 3. host/audio_mac.c: pause audio playback/capture callbacks when backgrounded
    audio_mac_c = upstream / "host/audio_mac.c"
    patch_file(
        audio_mac_c,
        '#include "henge_platform.h"',
        '#include "audio_mac.h"\n',
        '#include "audio_mac.h"\n#include "henge_platform.h"\n',
    )
    patch_file(
        audio_mac_c,
        "if (hengelinux_is_render_paused()) {\n        for (UInt32 i = 0;",
        """    HvHda *hda = (HvHda *)ref;
    for (UInt32 i = 0; i < io->mNumberBuffers; i++)
        hv_hda_pull_playback(hda, io->mBuffers[i].mData, io->mBuffers[i].mDataByteSize);""",
        """    if (hengelinux_is_render_paused()) {
        for (UInt32 i = 0; i < io->mNumberBuffers; i++)
            memset(io->mBuffers[i].mData, 0, io->mBuffers[i].mDataByteSize);
        return noErr;
    }
    HvHda *hda = (HvHda *)ref;
    for (UInt32 i = 0; i < io->mNumberBuffers; i++)
        hv_hda_pull_playback(hda, io->mBuffers[i].mData, io->mBuffers[i].mDataByteSize);""",
    )
    patch_file(
        audio_mac_c,
        "!hengelinux_is_render_paused() && hda",
        """    HvHda *hda = (HvHda *)opaque;
    if (hda && buf && buf->mAudioDataByteSize > 0)
        hv_hda_push_capture(hda, buf->mAudioData, buf->mAudioDataByteSize);""",
        """    HvHda *hda = (HvHda *)opaque;
    if (!hengelinux_is_render_paused() && hda && buf && buf->mAudioDataByteSize > 0)
        hv_hda_push_capture(hda, buf->mAudioData, buf->mAudioDataByteSize);""",
    )

    # 4. host/jit_region.c: enforce TXM low-VA ceiling (< 64 GiB / 0x7000000000)
    jit_region_c = upstream / "host/jit_region.c"
    patch_file(
        jit_region_c,
        '#include "henge_txm_jit.h"',
        '#include "jit_region.h"\n',
        '#include "jit_region.h"\n#include <stdio.h>\n#include "henge_txm_jit.h"\n',
    )
    patch_file(
        jit_region_c,
        "henge_jit_requires_txm_low_va",
        """int hv_jit_region_attach(HvJitRegion *region, void *rx, void *rw, size_t bytes) {""",
        """int hv_jit_region_attach(HvJitRegion *region, void *rx, void *rw, size_t bytes) {
    if (rw == NULL || rw == rx) {
        fprintf(stderr, "hengevm: jit: invalid RW alias %p for RX %p\\n", rw, rx);
        return -1;
    }
    if (henge_jit_requires_txm_low_va() && !henge_txm_is_valid_jit_range((uintptr_t)rx, bytes)) {
        fprintf(stderr, "hengevm: jit: rx range %p (+0x%zx) outside TXM low-VA bounds\\n", rx, bytes);
        return -1;
    }""",
    )

    # 5. core/sysreg.c & core/translate.c: background-suspend CNTVCT_EL0 offset compensation
    sysreg_c = upstream / "core/sysreg.c"
    patch_file(
        sysreg_c,
        '#include "henge_platform.h"',
        '#include "sysreg.h"\n',
        '#include "sysreg.h"\n#include "henge_platform.h"\n',
    )
    patch_file(
        sysreg_c,
        "hengelinux_compensated_counter",
        """static uint64_t counter(void) {
    return mach_absolute_time(); /* 24 MHz on Apple silicon */
}""",
        """static uint64_t counter(void) {
    return hengelinux_compensated_counter(mach_absolute_time()); /* 24 MHz on Apple silicon, suspend-compensated */
}""",
    )

    translate_c = upstream / "core/translate.c"
    patch_file(
        translate_c,
        "hengelinux_negative_counter_offset_ptr",
        """static int translate_counter(Emit *e, uint32_t insn, uint64_t pc, int physical) {
    static int type = -1;
    if (type < 0) type = *(volatile uint8_t *)(uintptr_t)COMMPAGE_TIMEBASE_TYPE;
    if (type == 0) return 0; /* the kernel's own path: leave it to the helper */
    int rt = insn & 0x1f;
    if (rt == 31) return 1;
    if (!(e->flags & HV_BLOCK_EL1)) {
        put(e, 0xb9400000u | (HV_CPU_EL0_CNT / 4) << 10 | 28 << 5 | 6); /* ldr w6, [x28, #el0_cnt] */
        put(e, 0x36000000u | (physical ? 0u : 1u) << 19 | 6);         /* tbz w6, #enable, helper (patched) */
        put_ool(e, (Ool){.kind = OOL_MRS, .pc = pc, .insn = insn});
    }
    uint32_t slow = e->nool - 1;
    int el0 = !(e->flags & HV_BLOCK_EL1);
    int r = is_stolen(rt) ? 15 : rt;
    if (type == 1) put(e, 0xd5033fdfu);                                  /* isb; then CNTVCT_EL0 */
    put(e, (type == 1 ? 0xd53be040u : type == 2 ? 0xd53be0c0u : 0xd53cfac0u) | (uint32_t)r);
    put_lit(e, 6, COMMPAGE_TIMEBASE_OFFSET);
    put(e, LDR_X(6, 6, 0));
    put(e, ADD_LSL(r, r, 6, 0));
    if (r != rt) put(e, STR_X(r, 28, slot_of(rt)));
    if (el0) e->ool[slow].join = e->n;
    return 1;
}""",
        """#include <mach/mach_time.h>
#include <stdio.h>
#include "henge_platform.h"

static int translate_counter(Emit *e, uint32_t insn, uint64_t pc, int physical) {
    static int type = -1;
    if (type < 0) {
        int t = *(volatile uint8_t *)(uintptr_t)COMMPAGE_TIMEBASE_TYPE;
#if defined(__aarch64__) && defined(__APPLE__)
        if (t == 1 || t == 2 || t == 3) {
            uint64_t hw = 0;
            if (t == 1) {
                __asm__ volatile("isb; mrs %0, cntvct_el0" : "=r"(hw));
            } else if (t == 2) {
                __asm__ volatile("mrs %0, S3_3_C14_C0_6" : "=r"(hw)); /* CNTVCTSS_EL0 */
            } else {
                __asm__ volatile("mrs %0, S3_4_C15_C10_6" : "=r"(hw)); /* Apple timebase (0xd53cfac0) */
            }
            uint64_t comm_off = *(volatile uint64_t *)(uintptr_t)COMMPAGE_TIMEBASE_OFFSET;
            uint64_t mat = mach_absolute_time();
            uint64_t calc = hw + comm_off;
            uint64_t diff = (calc >= mat) ? (calc - mat) : (mat - calc);
            if (diff > 24000000ULL) {
                fprintf(stderr, "hengevm: commpage timebase sanity check failed (type=%d diff=%llu), falling back to hv_counter()\\n",
                        t, (unsigned long long)diff);
                t = 0;
            }
        } else if (t != 0) {
            fprintf(stderr, "hengevm: unexpected commpage timebase type=%d, falling back to hv_counter()\\n", t);
            t = 0;
        }
#endif
        type = t;
    }
    if (type == 0) return 0; /* the kernel's own path: leave it to the helper */
    int rt = insn & 0x1f;
    if (rt == 31) return 1;
    if (!(e->flags & HV_BLOCK_EL1)) {
        put(e, 0xb9400000u | (HV_CPU_EL0_CNT / 4) << 10 | 28 << 5 | 6); /* ldr w6, [x28, #el0_cnt] */
        put(e, 0x36000000u | (physical ? 0u : 1u) << 19 | 6);         /* tbz w6, #enable, helper (patched) */
        put_ool(e, (Ool){.kind = OOL_MRS, .pc = pc, .insn = insn});
    }
    uint32_t slow = e->nool - 1;
    int el0 = !(e->flags & HV_BLOCK_EL1);
    int r = is_stolen(rt) ? 15 : rt;
    if (type == 1) put(e, 0xd5033fdfu);                                  /* isb; then CNTVCT_EL0 */
    put(e, (type == 1 ? 0xd53be040u : type == 2 ? 0xd53be0c0u : 0xd53cfac0u) | (uint32_t)r);
    put_lit(e, 6, COMMPAGE_TIMEBASE_OFFSET);
    put(e, LDR_X(6, 6, 0));
    put(e, ADD_LSL(r, r, 6, 0));
    put_lit(e, 6, (uint64_t)(uintptr_t)hengelinux_negative_counter_offset_ptr());
    put(e, LDR_X(6, 6, 0));
    put(e, ADD_LSL(r, r, 6, 0));
    if (r != rt) put(e, STR_X(r, 28, slot_of(rt)));
    if (el0) e->ool[slow].join = e->n;
    return 1;
}""",
    )

    dispatch_c = upstream / "core/dispatch.c"
    patch_file(
        dispatch_c,
        "cpu->timer_due && hv_counter() >= cpu->timer_due",
        "    if (cpu->timer_due && mach_absolute_time() >= cpu->timer_due) { if (m->stats_interval) m->stats.fr_fail[3]++; return NULL; }",
        "    if (cpu->timer_due && hv_counter() >= cpu->timer_due) { if (m->stats_interval) m->stats.fr_fail[3]++; return NULL; }",
    )
    patch_file(
        dispatch_c,
        "uint64_t now = hv_counter();",
        """    if (!m->tick) return -1; /* nothing could ever wake us */
    uint64_t now = mach_absolute_time();""",
        """    if (!m->tick) return -1; /* nothing could ever wake us */
    uint64_t now = hv_counter();""",
    )
    patch_file(
        dispatch_c,
        "next_due && hv_counter() >= next_due",
        "        if (m->tick && (kicked || (++since_tick >= 64 && (since_tick = 0, next_due && mach_absolute_time() >= next_due)))) {",
        "        if (m->tick && (kicked || (++since_tick >= 64 && (since_tick = 0, next_due && hv_counter() >= next_due)))) {",
    )

    # 6. Milestone 6.2 (Phase B3): virtio-input tablet (EV_ABS), dormant virtio-input/virtio-blk
    #    attachment on GPEX, toggleable xHCI & ACPI SPCR, and unified HID/tablet routing in winvm.
    virtio_h = upstream / "devices/virtio.h"
    patch_file(
        virtio_h,
        "void (*on_reset)(struct HvVirtio *v);",
        """    void (*notify)(struct HvVirtio *v, int q);
    void (*config_write)(struct HvVirtio *v, uint32_t off, uint64_t val, unsigned size);
    void *dev;""",
        """    void (*notify)(struct HvVirtio *v, int q);
    void (*config_write)(struct HvVirtio *v, uint32_t off, uint64_t val, unsigned size);
    void (*on_reset)(struct HvVirtio *v);
    void *dev;""",
    )
    patch_file(
        virtio_h,
        "hv_virtio_add_shm_region",
        "void hv_virtio_init(HvVirtio *v, HvMachine *m, int device_id, uint32_t class_code, int nq, uint64_t features);",
        """void hv_virtio_init(HvVirtio *v, HvMachine *m, int device_id, uint32_t class_code, int nq, uint64_t features);
int hv_virtio_add_shm_region(HvVirtio *v, uint8_t shmid, int bar, uint64_t size);""",
    )
    virtio_c = upstream / "devices/virtio.c"
    patch_file(
        virtio_c,
        "if (v->on_reset) v->on_reset(v);",
        """    for (int i = 0; i < v->nq; i++) v->q[i] = (HvVirtq){.size = HV_VIRTQ_MAX_SIZE};
    hv_pci_set_intx(&v->pci, 0);
}""",
        """    for (int i = 0; i < v->nq; i++) v->q[i] = (HvVirtq){.size = HV_VIRTQ_MAX_SIZE};
    hv_pci_set_intx(&v->pci, 0);
    if (v->on_reset) v->on_reset(v);
}""",
    )
    patch_file(
        virtio_c,
        "int hv_virtio_add_shm_region(",
        """    add_cap(v, 0x70, 0x00, 2, NOTIFY, NOTIFY_MULT * HV_VIRTQ_MAX);
    reset(v);
}""",
        """    add_cap(v, 0x70, 0x00, 2, NOTIFY, NOTIFY_MULT * HV_VIRTQ_MAX);
    reset(v);
}

/* Attach a 64-bit prefetchable VirtIO 1.2 shared-memory BAR (e.g. BAR 2/3) and
 * prepend a 24-byte VIRTIO_PCI_CAP_SHARED_MEMORY_CFG (cfg_type = 8) at 0x84. */
int hv_virtio_add_shm_region(HvVirtio *v, uint8_t shmid, int bar, uint64_t size) {
    if (!v || bar < 0 || bar > 4 || bar == BAR || size == 0 || (size & (size - 1)) != 0) {
        return -1;
    }
    hv_pci_add_bar_flags(&v->pci, bar, size, 1, 1);
    const uint8_t at = 0x84;
    uint8_t *c = v->pci.config + at;
    memset(c, 0, 24);
    c[0] = 0x09;                       /* PCI_CAP_ID_VNDR */
    c[1] = v->pci.config[0x34];        /* link ahead of existing cap chain */
    c[2] = 24;                         /* sizeof(struct virtio_pci_cap64) */
    c[3] = 8;                          /* VIRTIO_PCI_CAP_SHARED_MEMORY_CFG */
    c[4] = (uint8_t)bar;
    c[5] = shmid;
    uint32_t len_lo = (uint32_t)(size & 0xffffffffull);
    uint32_t len_hi = (uint32_t)(size >> 32);
    memcpy(c + 12, &len_lo, 4);
    memcpy(c + 20, &len_hi, 4);
    v->pci.config[0x06] |= 0x10;       /* PCI_STATUS_CAP_LIST */
    v->pci.config[0x34] = at;
    return 0;
}""",
    )

    virtio_input_h = upstream / "devices/virtio_input.h"
    patch_file(
        virtio_input_h,
        "HV_EV_REP",
        """enum { HV_VINPUT_KEYBOARD, HV_VINPUT_MOUSE };

#define HV_EV_SYN 0
#define HV_EV_KEY 1
#define HV_EV_REL 2""",
        """enum { HV_VINPUT_KEYBOARD, HV_VINPUT_MOUSE, HV_VINPUT_TABLET };

#define HV_EV_SYN 0
#define HV_EV_KEY 1
#define HV_EV_REL 2
#define HV_EV_ABS 3
#define HV_EV_REP 0x14
#define HV_ABS_X 0
#define HV_ABS_Y 1""",
    )

    virtio_input_c = upstream / "devices/virtio_input.c"
    patch_file(
        virtio_input_c,
        "CFG_ABS_INFO",
        """#define CFG_PROP_BITS 0x10
#define CFG_EV_BITS 0x11""",
        """#define CFG_PROP_BITS 0x10
#define CFG_EV_BITS 0x11
#define CFG_ABS_INFO 0x12""",
    )
    patch_file(
        virtio_input_c,
        "subsel == HV_EV_REP",
        """    int kbd = d->kind == HV_VINPUT_KEYBOARD;
    switch (select) {
    case CFG_ID_NAME: {
        const char *name = kbd ? "HengeVM Keyboard" : "HengeVM Mouse";
        size = (uint32_t)strlen(name);
        memcpy(data, name, size);
        break;
    }
    case CFG_ID_SERIAL:
        data[0] = '0';
        size = 1;
        break;
    case CFG_ID_DEVIDS: { /* bustype BUS_VIRTUAL, vendor, product, version */
        /* AppleVirtIOInputKeyboard always says vendor Apple (0x5ac) and takes the
           product from here; HV_KBD_PRODUCT tries others (experiment). */
        uint16_t prod = (uint16_t)(kbd ? (getenv("HV_KBD_PRODUCT") ? atoi(getenv("HV_KBD_PRODUCT")) : 1) : 2);
        uint16_t ids[4] = {0x06, 0x0627, prod, 1};
        memcpy(data, ids, sizeof ids);
        size = sizeof ids;
        break;
    }
    case CFG_PROP_BITS:
        if (!kbd) {
            data[0] = 1; /* INPUT_PROP_POINTER */
            size = 1;
        }
        break;
    case CFG_EV_BITS:
        if (kbd && subsel == HV_EV_KEY) {
            for (unsigned k = 1; k < 0x100; k++) set_bit(data, k); /* every key, no buttons */
            size = 0x100 / 8;
        } else if (!kbd && subsel == HV_EV_KEY) {
            set_bit(data, HV_BTN_LEFT);
            set_bit(data, HV_BTN_RIGHT);
            set_bit(data, HV_BTN_MIDDLE);
            size = HV_BTN_MIDDLE / 8 + 1;
        } else if (!kbd && subsel == HV_EV_REL) {
            set_bit(data, HV_REL_X);
            set_bit(data, HV_REL_Y);
            set_bit(data, HV_REL_HWHEEL);
            set_bit(data, HV_REL_WHEEL);
            size = 2;
        }
        break;""",
        """    int kbd = d->kind == HV_VINPUT_KEYBOARD;
    int tab = d->kind == HV_VINPUT_TABLET;
    switch (select) {
    case CFG_ID_NAME: {
        const char *name = kbd ? "HengeVM Keyboard" : (tab ? "HengeVM Tablet" : "HengeVM Mouse");
        size = (uint32_t)strlen(name);
        memcpy(data, name, size);
        break;
    }
    case CFG_ID_SERIAL:
        data[0] = '0';
        size = 1;
        break;
    case CFG_ID_DEVIDS: { /* bustype BUS_VIRTUAL, vendor, product, version */
        uint16_t prod = (uint16_t)(kbd ? (getenv("HV_KBD_PRODUCT") ? atoi(getenv("HV_KBD_PRODUCT")) : 1) : (tab ? 3 : 2));
        uint16_t ids[4] = {0x06, 0x0627, prod, 1};
        memcpy(data, ids, sizeof ids);
        size = sizeof ids;
        break;
    }
    case CFG_PROP_BITS:
        if (tab) {
            data[0] = 2; /* INPUT_PROP_DIRECT */
            size = 1;
        } else if (!kbd) {
            data[0] = 1; /* INPUT_PROP_POINTER */
            size = 1;
        }
        break;
    case CFG_EV_BITS:
        if (kbd && subsel == HV_EV_KEY) {
            for (unsigned k = 1; k < 0x100; k++) set_bit(data, k); /* every key, no buttons */
            size = 0x100 / 8;
        } else if (kbd && subsel == HV_EV_REP) {
            set_bit(data, 0); /* REP_DELAY */
            set_bit(data, 1); /* REP_PERIOD */
            size = 1;
        } else if (!kbd && subsel == HV_EV_KEY) {
            set_bit(data, HV_BTN_LEFT);
            set_bit(data, HV_BTN_RIGHT);
            set_bit(data, HV_BTN_MIDDLE);
            size = HV_BTN_MIDDLE / 8 + 1;
        } else if (tab && subsel == HV_EV_ABS) {
            set_bit(data, HV_ABS_X);
            set_bit(data, HV_ABS_Y);
            size = 1;
        } else if (tab && subsel == HV_EV_REL) {
            set_bit(data, HV_REL_HWHEEL);
            set_bit(data, HV_REL_WHEEL);
            size = 2;
        } else if (!kbd && !tab && subsel == HV_EV_REL) {
            set_bit(data, HV_REL_X);
            set_bit(data, HV_REL_Y);
            set_bit(data, HV_REL_HWHEEL);
            set_bit(data, HV_REL_WHEEL);
            size = 2;
        }
        break;
    case CFG_ABS_INFO:
        if (tab && (subsel == HV_ABS_X || subsel == HV_ABS_Y)) {
            uint32_t absinfo[5] = {0u, 32767u, 0u, 0u, 0u};
            memcpy(data, absinfo, sizeof absinfo);
            size = sizeof absinfo;
        }
        break;""",
    )

    acpi_h = upstream / "devices/acpi.h"
    patch_file(
        acpi_h,
        "hv_acpi_set_enable_spcr",
        "void hv_acpi_build_and_register(HvFwCfg *fw, int ncpus, uint64_t ram_size, int spi_msi_base, int spi_msi_count);",
        """void hv_acpi_set_enable_spcr(int enable);
void hv_acpi_build_and_register(HvFwCfg *fw, int ncpus, uint64_t ram_size, int spi_msi_base, int spi_msi_count);""",
    )

    acpi_c = upstream / "devices/acpi.c"
    patch_file(
        acpi_c,
        "g_acpi_enable_spcr",
        """void hv_acpi_build_and_register(HvFwCfg *fw, int ncpus, uint64_t ram_size, int spi_msi_base, int spi_msi_count) {""",
        """static int g_acpi_enable_spcr = 1;

void hv_acpi_set_enable_spcr(int enable) {
    g_acpi_enable_spcr = enable ? 1 : 0;
}

void hv_acpi_build_and_register(HvFwCfg *fw, int ncpus, uint64_t ram_size, int spi_msi_base, int spi_msi_count) {""",
    )
    patch_file(
        acpi_c,
        "int ntbls = 5;",
        """    tbl_offs[5] = build_spcr(&tabs);
    tbl_lens[5] = (uint32_t)(tabs.len - tbl_offs[5]);

    tbl_offs[6] = build_dbg2_fixed(&tabs);
    tbl_lens[6] = (uint32_t)(tabs.len - tbl_offs[6]);

    tbl_offs[7] = build_iort(&tabs);
    tbl_lens[7] = (uint32_t)(tabs.len - tbl_offs[7]);

    for (int i = 1; i < 8; i++) {
        loader_add_cksum(&ldr, "etc/acpi/tables", (uint32_t)tbl_offs[i] + 9, (uint32_t)tbl_offs[i], tbl_lens[i]);
    }

    /* 3. XSDT */
    size_t xsdt_off = tabs.len;
    acpi_hdr(&tabs, "XSDT", 0, 1, "WINVIRT ");
    for (int i = 0; i < 8; i++) {""",
        """    int ntbls = 5;
    if (g_acpi_enable_spcr) {
        tbl_offs[ntbls] = build_spcr(&tabs);
        tbl_lens[ntbls] = (uint32_t)(tabs.len - tbl_offs[ntbls]);
        ntbls++;
    }

    tbl_offs[ntbls] = build_dbg2_fixed(&tabs);
    tbl_lens[ntbls] = (uint32_t)(tabs.len - tbl_offs[ntbls]);
    ntbls++;

    tbl_offs[ntbls] = build_iort(&tabs);
    tbl_lens[ntbls] = (uint32_t)(tabs.len - tbl_offs[ntbls]);
    ntbls++;

    for (int i = 1; i < ntbls; i++) {
        loader_add_cksum(&ldr, "etc/acpi/tables", (uint32_t)tbl_offs[i] + 9, (uint32_t)tbl_offs[i], tbl_lens[i]);
    }

    /* 3. XSDT */
    size_t xsdt_off = tabs.len;
    acpi_hdr(&tabs, "XSDT", 0, 1, "WINVIRT ");
    for (int i = 0; i < ntbls; i++) {""",
    )

    virtio_blk_h = upstream / "devices/virtio_blk.h"
    patch_file(
        virtio_blk_h,
        "int stop;",
        """    pthread_mutex_t mu;
    pthread_cond_t cv;
    pthread_t worker[HV_VBLK_WORKERS];
} HvVirtioBlk;""",
        """    pthread_mutex_t mu;
    pthread_cond_t cv;
    pthread_t worker[HV_VBLK_WORKERS];
    int stop;
} HvVirtioBlk;""",
    )
    patch_file(
        virtio_blk_h,
        "hv_virtio_blk_destroy",
        "HvVirtioBlk *hv_virtio_blk_create(HvMachine *m, HvPcie *bus, HvDisk *disk, int apple_variant);",
        """HvVirtioBlk *hv_virtio_blk_create(HvMachine *m, HvPcie *bus, HvDisk *disk, int apple_variant);
void hv_virtio_blk_set_next_blk_size(uint32_t blk_size);
void hv_virtio_blk_destroy(HvVirtioBlk *b);""",
    )
    virtio_blk_c = upstream / "devices/virtio_blk.c"
    patch_file(
        virtio_blk_c,
        "__atomic_load_n(&b->stop, __ATOMIC_ACQUIRE)",
        """        pthread_mutex_lock(&b->mu);
        while (b->fence || b->claimed == __atomic_load_n(&b->submitted, __ATOMIC_ACQUIRE)) pthread_cond_wait(&b->cv, &b->mu);
        HvVblkReq *r = &b->ring[b->claimed % HV_VBLK_RING];""",
        """        pthread_mutex_lock(&b->mu);
        while (!__atomic_load_n(&b->stop, __ATOMIC_ACQUIRE) &&
               (b->fence || b->claimed == __atomic_load_n(&b->submitted, __ATOMIC_ACQUIRE)))
            pthread_cond_wait(&b->cv, &b->mu);
        if (__atomic_load_n(&b->stop, __ATOMIC_ACQUIRE)) {
            pthread_mutex_unlock(&b->mu);
            break;
        }
        HvVblkReq *r = &b->ring[b->claimed % HV_VBLK_RING];""",
    )
    patch_file(
        virtio_blk_c,
        "void hv_virtio_blk_destroy(HvVirtioBlk *b)",
        """void hv_virtio_blk_drain(HvVirtioBlk *b) {
    while (__atomic_load_n(&b->completed, __ATOMIC_ACQUIRE) != b->submitted) usleep(100);
    hv_virtio_blk_poll(b);
}""",
        """void hv_virtio_blk_drain(HvVirtioBlk *b) {
    while (__atomic_load_n(&b->completed, __ATOMIC_ACQUIRE) != b->submitted) usleep(100);
    hv_virtio_blk_poll(b);
}

void hv_virtio_blk_destroy(HvVirtioBlk *b) {
    if (!b) return;
    pthread_mutex_lock(&b->mu);
    __atomic_store_n(&b->stop, 1, __ATOMIC_RELEASE);
    pthread_cond_broadcast(&b->cv);
    pthread_cond_broadcast(&b->done_cv);
    pthread_mutex_unlock(&b->mu);
    for (int i = 0; i < HV_VBLK_WORKERS; i++) {
        if (b->worker[i]) {
            pthread_join(b->worker[i], NULL);
            b->worker[i] = 0;
        }
    }
    pthread_cond_destroy(&b->done_cv);
    pthread_cond_destroy(&b->cv);
    pthread_mutex_destroy(&b->mu);
    free(b->ring);
    b->ring = NULL;
    free(b);
}""",
    )
    patch_file(
        virtio_blk_c,
        "g_next_vblk_size",
        "HvVirtioBlk *hv_virtio_blk_create(HvMachine *m, HvPcie *bus, HvDisk *disk, int apple_variant) {",
        """static uint32_t g_next_vblk_size = 512u;

void hv_virtio_blk_set_next_blk_size(uint32_t blk_size) {
    g_next_vblk_size = (blk_size == 2048u || blk_size == 4096u) ? blk_size : 512u;
}

HvVirtioBlk *hv_virtio_blk_create(HvMachine *m, HvPcie *bus, HvDisk *disk, int apple_variant) {""",
    )
    patch_file(
        virtio_blk_c,
        "uint32_t blk_size = g_next_vblk_size;",
        "    uint32_t blk_size = 512, apple_type = (uint32_t)apple_variant;",
        """    uint32_t blk_size = g_next_vblk_size;
    g_next_vblk_size = 512u;
    uint32_t apple_type = (uint32_t)apple_variant;""",
    )

    winvirt_h = upstream / "devices/winvirt.h"
    patch_file(
        winvirt_h,
        '#include "virtio_input.h"',
        '#include "virtio_net.h"\n',
        '#include "virtio_blk.h"\n#include "virtio_input.h"\n#include "virtio_net.h"\n',
    )
    patch_file(
        winvirt_h,
        "HvVirtioInput *vinput_kbd;",
        """    HvHda *hda;
    HvVirtioSnd *snd;""",
        """    HvHda *hda;
    HvVirtioSnd *snd;
    HvVirtioInput *vinput_kbd;
    HvVirtioInput *vinput_tab;
    HvVirtioBlk *vblk1;
    struct HvVirtioGpuPci *vgpu;""",
    )
    patch_file(
        winvirt_h,
        "hv_winvirt_set_virtio_gpu_config",
        "void hv_winvirt_power_button(HvWinVirt *b);",
        """void hv_winvirt_power_button(HvWinVirt *b);
void hv_winvirt_destroy(HvWinVirt *b);
void hv_winvirt_set_device_flags(int enable_xhci, int enable_virtio_input, int enable_acpi_spcr, int disk1_as_virtio_blk);
void hv_winvirt_set_disk1_blk_size(uint32_t blk_size);
void hv_winvirt_set_virtio_gpu(int enable);
void hv_winvirt_set_virtio_gpu_config(int enable, int backend_mode, uint32_t vram_mib);
void hv_winvirt_set_virtio_gpu_num_scanouts(uint32_t num_scanouts);
void hv_winvirt_set_virtio_gpu_size(HvWinVirt *b, uint32_t width, uint32_t height);
void hv_winvirt_set_virtio_gpu_scanout(HvWinVirt *b, uint32_t scanout_id, uint32_t width, uint32_t height, int enabled, uint32_t refresh_hz);
uint64_t hv_winvirt_get_virtio_gpu_flushes(const HvWinVirt *b);
uint32_t hv_winvirt_get_virtio_gpu_scanout_res(const HvWinVirt *b, uint32_t scanout_id);
int hv_winvirt_is_virtio_gpu_virgl_ready(const HvWinVirt *b);""",
    )

    winvirt_c = upstream / "devices/winvirt.c"
    patch_file(
        winvirt_c,
        '#include "henge_virgl_worker.h"',
        '#include "winvirt.h"\n',
        '#include "winvirt.h"\n#include <stdatomic.h>\n#include "henge_platform.h"\n#include "henge_virtio_gpu.h"\n#include "henge_virgl_worker.h"\n#include "virtio.h"\n',
    )
    patch_file(
        winvirt_c,
        "g_wv_enable_virtio_gpu",
        """static uint64_t tick_locked(HvMachine *m, HvCpu *cpu) {
    HvWinVirt *b = m->tick_opaque;
    uint64_t deadline = hv_timer_update(b->gic, cpu);
    if (cpu->index != 0) return deadline;
    hv_pl031_tick(b->rtc);
    if (b->poll) b->poll();
    hv_xhci_poll(b->usb);
    if (b->hda) hv_hda_poll(b->hda);
    if (b->snd) hv_virtio_snd_poll(b->snd);
    return deadline;
}""",
        """typedef struct HvVirtioGpuPci {
    HvVirtio vio;
    HengeVirtioGpuDevice *gpu;
    HengeVirglWorker *worker;
    HvFbDisplay *fb;
    uint64_t shm_bar_size;
    _Atomic uint64_t vgpu_gen;
    _Atomic int shutting_down;
} HvVirtioGpuPci;

typedef struct HvVirtioGpuAsyncTag {
    HvVirtqElem elem;
    int queue;
} HvVirtioGpuAsyncTag;

static void vgpu_pci_config_write(HvPciDev *d) {
    HvVirtio *v = d ? (HvVirtio *)d->opaque : NULL;
    HvVirtioGpuPci *g = v ? (HvVirtioGpuPci *)v->dev : NULL;
    if (!g || !v->m || g->shm_bar_size == 0ull) return;
    if (hv_pci_mem_enabled(d)) {
        uint64_t base = hv_pci_bar_addr(d, 2);
        if (base >= WINVIRT_PCIE_HIGH_PA &&
            base + g->shm_bar_size <= WINVIRT_PCIE_HIGH_PA + WINVIRT_PCIE_HIGH_SZ) {
            henge_hostmem_set_window(&v->m->hostmem, base, g->shm_bar_size);
        }
    }
}

static int vgpu_hostmem_map(void *opaque,
                            uint32_t res_id,
                            uint64_t shm_offset,
                            uint64_t size,
                            void *host_ptr,
                            uint32_t flags,
                            uint64_t generation) {
    HvVirtioGpuPci *g = (HvVirtioGpuPci *)opaque;
    if (!g || !g->vio.m || !host_ptr) return -1;
    HvMachine *m = g->vio.m;
    /* Serialize with vgpu_reset() (which holds hv_dev_lock while bumping vgpu_gen and
     * clearing m->hostmem) so an in-flight pre-reset MAP_BLOB cannot insert a dangling slot. */
    hv_dev_lock(m);
    int rc = -1;
    if (atomic_load_explicit(&g->shutting_down, memory_order_acquire) == 0 &&
        generation == atomic_load_explicit(&g->vgpu_gen, memory_order_acquire)) {
        rc = henge_hostmem_map(&m->hostmem, res_id, shm_offset, size, (uint8_t *)host_ptr, flags);
    }
    hv_dev_unlock(m);
    return rc;
}

static int vgpu_hostmem_unmap(void *opaque, uint32_t res_id) {
    HvVirtioGpuPci *g = (HvVirtioGpuPci *)opaque;
    if (!g || !g->vio.m) return -1;
    int rc = henge_hostmem_unmap(&g->vio.m->hostmem, res_id);
    if (rc == 0) {
        hv_machine_hostmem_shootdown(g->vio.m);
    }
    return rc;
}

static int vgpu_sync_cursor0_ex(HvVirtioGpuPci *g, int notify_present) {
    if (!g || !g->fb || !g->gpu) return 0;
    HengeGpuCursorState cur;
    hengelinux_render_lock();
    if (henge_virtio_gpu_get_cursor_state(g->gpu, 0u, &cur) == 0 && cur.visible && cur.pixels != NULL) {
        hv_fb_display_set_cursor(g->fb, cur.pixels, cur.width, cur.height, cur.stride,
                                 cur.x, cur.y, cur.hot_x, cur.hot_y, 1,
                                 cur.texture_gen, cur.position_gen);
    } else {
        hv_fb_display_set_cursor(g->fb, NULL, 0u, 0u, 0u, 0, 0, 0, 0, 0,
                                 cur.texture_gen, cur.position_gen);
    }
    hengelinux_render_unlock();
    if (notify_present) {
        hv_fb_metal_notify_present(g->fb);
    }
    return 1;
}

static void vgpu_sync_cursor0(HvVirtioGpuPci *g) {
    (void)vgpu_sync_cursor0_ex(g, 1);
}

static int vgpu_sync_scanout0_ex(HvVirtioGpuPci *g, int force_full, int notify_present) {
    if (!g || !g->fb || !g->gpu) return 0;
    const uint8_t *px = NULL;
    uint32_t w = 0, h = 0, stride = 0;
    int wake = 0;
    int has_iosurface = 0;
    hengelinux_render_lock();
    if (g->worker != NULL) {
        HengeGpuSwapchainSlot sc_slot;
        bool has_front = (henge_virgl_worker_get_front_surface(g->worker, 0u, &sc_slot) == 0);
        if (has_front && sc_slot.mtl_texture != NULL && sc_slot.width > 0u && sc_slot.height > 0u) {
            hv_fb_display_set_metal_texture(g->fb, sc_slot.mtl_texture, sc_slot.width, sc_slot.height,
                                            sc_slot.shared_event, sc_slot.signal_value, sc_slot.is_srgb ? 1 : 0);
            hv_fb_display_set_iosurface(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
            has_iosurface = 1;
            wake = 1;
        } else {
            hv_fb_display_set_metal_texture(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
            if (has_front && sc_slot.iosurface != NULL && sc_slot.width > 0u && sc_slot.height > 0u) {
                hv_fb_display_set_iosurface(g->fb, sc_slot.iosurface, sc_slot.width, sc_slot.height,
                                            sc_slot.shared_event, sc_slot.signal_value, sc_slot.is_srgb ? 1 : 0);
                has_iosurface = 1;
                wake = 1;
            } else {
                hv_fb_display_set_iosurface(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
            }
        }
    } else {
        hv_fb_display_set_metal_texture(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
        hv_fb_display_set_iosurface(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
    }
    if (henge_virtio_gpu_get_scanout_frame(g->gpu, 0u, &px, &w, &h, &stride) == 0 && px != NULL) {
        hv_fb_display_set_host_buffer(g->fb, px, w, h, stride, 0x34325258u /* XR24 */);
        HengeGpuDirtyRect dirty;
        if (henge_virtio_gpu_consume_scanout_dirty(g->gpu, 0u, &dirty) == 0) {
            if (force_full || dirty.full) {
                hv_fb_display_mark_vgpu_dirty(g->fb, 0u, 0u, w, h, 1);
            } else if (dirty.valid && dirty.width > 0u && dirty.height > 0u) {
                hv_fb_display_mark_vgpu_dirty(g->fb, dirty.x, dirty.y, dirty.width, dirty.height, 0);
            } else {
                hv_fb_display_mark_vgpu_dirty(g->fb, 0u, 0u, 0u, 0u, 0);
            }
        } else if (force_full) {
            hv_fb_display_mark_vgpu_dirty(g->fb, 0u, 0u, w, h, 1);
        }
        wake = 1;
    } else {
        /* Clear stale 2D host pointer; hv_fb_display_set_host_buffer keeps vgpu_active=1 if IOSurface is live. */
        (void)has_iosurface;
        hv_fb_display_set_host_buffer(g->fb, NULL, 0u, 0u, 0u, 0u);
    }
    hengelinux_render_unlock();
    if (wake && notify_present) {
        hv_fb_metal_notify_present(g->fb);
    }
    return wake;
}

static void vgpu_sync_scanout0(HvVirtioGpuPci *g, int force_full) {
    (void)vgpu_sync_scanout0_ex(g, force_full, 1);
}

static void vgpu_worker_display_event(void *opaque, uint32_t scanout_id, bool is_cursor, bool force_full) {
    HvVirtioGpuPci *g = (HvVirtioGpuPci *)opaque;
    if (!g || atomic_load_explicit(&g->shutting_down, memory_order_acquire) != 0) return;
    if (scanout_id != 0u) return;
    if (is_cursor) {
        vgpu_sync_cursor0(g);
    } else {
        vgpu_sync_scanout0(g, force_full ? 1 : 0);
    }
}

static void vgpu_worker_complete(void *opaque,
                                 void *cmd_tag,
                                 uint64_t generation,
                                 const uint8_t *resp_bytes,
                                 size_t resp_len) {
    HvVirtioGpuPci *g = (HvVirtioGpuPci *)opaque;
    HvVirtioGpuAsyncTag *tag = (HvVirtioGpuAsyncTag *)cmd_tag;
    if (!g || !tag) {
        free(tag);
        return;
    }
    if (resp_bytes == NULL || resp_len == 0u ||
        atomic_load_explicit(&g->shutting_down, memory_order_acquire) != 0 ||
        generation != atomic_load_explicit(&g->vgpu_gen, memory_order_acquire)) {
        free(tag);
        return;
    }
    HvMachine *m = g->vio.m;
    if (!m) {
        free(tag);
        return;
    }
    hv_dev_lock(m);
    int kick = 0;
    if (atomic_load_explicit(&g->shutting_down, memory_order_acquire) == 0 &&
        generation == atomic_load_explicit(&g->vgpu_gen, memory_order_acquire)) {
        uint32_t written = hv_virtq_write(&g->vio, &tag->elem, 0, resp_bytes, (uint32_t)resp_len);
        hv_virtq_push(&g->vio, tag->queue, &tag->elem, written);
        hv_virtio_interrupt(&g->vio);
        kick = 1;
    }
    hv_dev_unlock(m);
    if (kick) {
        hv_machine_kick_all(m);
    }
    free(tag);
}

static void vgpu_reset(HvVirtio *v) {
    HvVirtioGpuPci *g = v->dev;
    if (!g || !g->gpu) return;
    uint64_t next_gen = atomic_fetch_add_explicit(&g->vgpu_gen, 1ull, memory_order_acq_rel) + 1ull;
    /* Invalidate queued older-generation commands BEFORE clearing hostmem and g->gpu,
     * while deferring renderer teardown until display pointers are detached below. */
    if (g->worker) {
        henge_virgl_worker_advance_generation(g->worker, next_gen);
    }
    if (v->m && henge_hostmem_slot_count(&v->m->hostmem) > 0u) {
        henge_hostmem_clear(&v->m->hostmem);
        hv_machine_hostmem_shootdown(v->m);
    }
    /* Synchronously detach display host/texture pointers BEFORE worker reset unmaps blobs. */
    hengelinux_render_lock();
    if (g->fb) {
        hv_fb_display_set_host_buffer(g->fb, NULL, 0u, 0u, 0u, 0u);
        hv_fb_display_set_metal_texture(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
        hv_fb_display_set_iosurface(g->fb, NULL, 0u, 0u, NULL, 0ull, 0);
        hv_fb_display_set_cursor(g->fb, NULL, 0u, 0u, 0u, 0, 0, 0, 0, 0, 0ull, 0ull);
    }
    henge_virtio_gpu_reset(g->gpu);
    hengelinux_render_unlock();
    if (g->worker) {
        (void)henge_virgl_worker_enqueue_reset(g->worker, next_gen);
    }
    uint32_t zero_ev = 0u;
    memcpy(v->config, &zero_ev, 4);
}

static void vgpu_config_write(HvVirtio *v, uint32_t off, uint64_t val, unsigned size) {
    if (off == 4u && size >= 4u) {
        uint32_t ev = 0;
        memcpy(&ev, v->config, 4);
        ev &= ~(uint32_t)val;
        memcpy(v->config, &ev, 4);
    }
}

static int vgpu_enqueue_async_cmd(HvVirtio *v, HvVirtioGpuPci *g, int q, const HvVirtqElem *e,
                                  uint32_t type, uint32_t flags, uint64_t fence_id,
                                  uint32_t ctx_id, uint8_t ring_idx) {
    HvVirtioGpuAsyncTag *tag = calloc(1u, sizeof *tag);
    if (!tag) return -1;
    tag->elem = *e;
    tag->queue = q;

    uint8_t stack_buf[96];
    uint8_t *heap_buf = NULL;
    const uint8_t *payload = NULL;
    size_t payload_len = 0u;
    HengeGpuBackingEntry *entries = NULL;
    uint32_t nr_entries = 0u;

    if (q == 1) {
        memset(stack_buf, 0, 32u);
        hv_virtq_read(v, e, 24u, stack_buf, 32u);
        payload = stack_buf;
        payload_len = 32u;
    } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_ATTACH_BACKING) {
        uint32_t args[2] = {0};
        hv_virtq_read(v, e, 24u, args, 8u);
        memcpy(stack_buf, args, 8u);
        payload = stack_buf;
        payload_len = 8u;
        nr_entries = args[1];
        if (nr_entries > 16384u) {
            free(tag);
            return -1;
        }
        if (nr_entries > 0u) {
            entries = calloc(nr_entries, sizeof(*entries));
            if (!entries) {
                free(tag);
                return -1;
            }
            for (uint32_t i = 0u; i < nr_entries; i++) {
                uint8_t mem_ent[16];
                memset(mem_ent, 0, sizeof mem_ent);
                hv_virtq_read(v, e, 32u + i * 16u, mem_ent, 16u);
                uint64_t addr = 0;
                uint32_t len = 0;
                memcpy(&addr, mem_ent + 0, 8);
                memcpy(&len, mem_ent + 8, 4);
                entries[i].guest_addr = addr;
                entries[i].length = len;
                entries[i].host_ptr = (len > 0u) ? (const uint8_t *)hv_phys_ptr(v->m, addr, len) : NULL;
            }
        }
    } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_BLOB) {
        /* struct virtio_gpu_resource_create_blob: hdr(24) + res_id(4) + blob_mem(4) + blob_flags(4) +
         * nr_entries(4) + blob_id(8) + size(8) = 56B, followed by nr_entries * 16B mem_entry records. */
        memset(stack_buf, 0, 32u);
        hv_virtq_read(v, e, 24u, stack_buf, 32u);
        payload = stack_buf;
        payload_len = 32u;
        memcpy(&nr_entries, stack_buf + 12u, 4u);
        if (nr_entries > 16384u) {
            free(tag);
            return -1;
        }
        if (nr_entries > 0u) {
            entries = calloc(nr_entries, sizeof(*entries));
            if (!entries) {
                free(tag);
                return -1;
            }
            for (uint32_t i = 0u; i < nr_entries; i++) {
                uint8_t mem_ent[16];
                memset(mem_ent, 0, sizeof mem_ent);
                hv_virtq_read(v, e, 56u + i * 16u, mem_ent, 16u);
                uint64_t addr = 0;
                uint32_t len = 0;
                memcpy(&addr, mem_ent + 0, 8);
                memcpy(&len, mem_ent + 8, 4);
                entries[i].guest_addr = addr;
                entries[i].length = len;
                entries[i].host_ptr = (len > 0u) ? (const uint8_t *)hv_phys_ptr(v->m, addr, len) : NULL;
            }
        }
    } else if (type == HENGE_VIRTIO_GPU_CMD_SUBMIT_3D) {
        /* struct virtio_gpu_cmd_submit: hdr (24B) + size (4B) + padding (4B) = 32B header. */
        uint32_t cmd_size = 0u;
        hv_virtq_read(v, e, 24u, &cmd_size, 4u);
        if (cmd_size > (16u * 1024u * 1024u) - 4u) {
            free(tag);
            return -1;
        }
        payload_len = 4u + (size_t)cmd_size;
        heap_buf = calloc(1u, payload_len);
        if (!heap_buf) {
            free(tag);
            return -1;
        }
        memcpy(heap_buf, &cmd_size, 4u);
        if (cmd_size > 0u) {
            uint32_t got = hv_virtq_read(v, e, 32u, heap_buf + 4u, cmd_size);
            if (got != cmd_size) {
                static int logged_short = 0;
                if (logged_short < 8) {
                    logged_short++;
                    fprintf(stderr, "winvm: SUBMIT_3D short virtq read: got=%u want=%u nseg=%d\\n",
                            got, cmd_size, e->nseg);
                }
            }
        }
        payload = heap_buf;
    } else {
        size_t need = 0u;
        switch ((HengeVirtioGpuCmdType)type) {
            case HENGE_VIRTIO_GPU_CMD_GET_EDID:
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF:
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_DETACH_BACKING:
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_ASSIGN_UUID:
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_UNMAP_BLOB:
                need = 4u;
                break;
            case HENGE_VIRTIO_GPU_CMD_GET_CAPSET_INFO:
            case HENGE_VIRTIO_GPU_CMD_GET_CAPSET:
            case HENGE_VIRTIO_GPU_CMD_CTX_ATTACH_RESOURCE:
            case HENGE_VIRTIO_GPU_CMD_CTX_DETACH_RESOURCE:
                need = 8u;
                break;
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_2D:
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_MAP_BLOB:
                need = 16u;
                break;
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_FLUSH:
                need = 20u;
                break;
            case HENGE_VIRTIO_GPU_CMD_SET_SCANOUT:
                need = 24u;
                break;
            case HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_2D:
                need = 32u;
                break;
            case HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_3D:
            case HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_3D:
            case HENGE_VIRTIO_GPU_CMD_TRANSFER_FROM_HOST_3D:
                need = 48u;
                break;
            case HENGE_VIRTIO_GPU_CMD_CTX_CREATE:
            case HENGE_VIRTIO_GPU_CMD_SET_SCANOUT_BLOB:
                need = 72u;
                break;
            default:
                need = 0u;
                break;
        }
        if (need > 0u) {
            memset(stack_buf, 0, need);
            hv_virtq_read(v, e, 24u, stack_buf, (uint32_t)need);
            payload = stack_buf;
            payload_len = need;
        }
    }

    HengeVirglCommand cmd;
    memset(&cmd, 0, sizeof cmd);
    cmd.queue_index = (uint32_t)q;
    cmd.cmd_type = type;
    cmd.flags = flags;
    cmd.fence_id = fence_id;
    cmd.ctx_id = ctx_id;
    cmd.ring_idx = ring_idx;
    cmd.generation = atomic_load_explicit(&g->vgpu_gen, memory_order_acquire);
    cmd.cmd_tag = tag;
    cmd.payload = payload;
    cmd.payload_len = payload_len;
    cmd.backing = entries;
    cmd.backing_count = nr_entries;

    int rc = henge_virgl_worker_enqueue(g->worker, &cmd);
    free(entries);
    free(heap_buf);
    if (rc != 0) {
        free(tag);
        return -1;
    }
    return 0;
}

static void vgpu_notify(HvVirtio *v, int q) {
    HvVirtioGpuPci *g = v->dev;
    if (!g || !g->gpu) return;
    HvVirtqElem e;
    int any = 0;
    int need_present = 0;
    while (hv_virtq_pop(v, q, &e) > 0) {
        uint8_t hdr[24];
        memset(hdr, 0, sizeof hdr);
        uint32_t type = 0, flags = 0, ctx_id = 0;
        uint64_t fence_id = 0;
        uint8_t ring_idx = 0;
        if (hv_virtq_read(v, &e, 0, hdr, 24) == 24) {
            memcpy(&type, hdr + 0, 4);
            memcpy(&flags, hdr + 4, 4);
            memcpy(&fence_id, hdr + 8, 8);
            memcpy(&ctx_id, hdr + 16, 4);
            ring_idx = hdr[20];
        }

        /* When the dedicated VirGL 3D worker thread is active, offload all ctrlq
         * commands asynchronously so guest vCPUs never stall on shader compilation. */
        if (g->worker != NULL && q == 0) {
            if (vgpu_enqueue_async_cmd(v, g, q, &e, type, flags, fence_id, ctx_id, ring_idx) == 0) {
                continue;
            }
        }

        uint32_t resp_type = HENGE_VIRTIO_GPU_RESP_OK_NODATA;
        uint32_t written = 24;

        if (q == 1) {
            uint32_t creq[8] = {0};
            hv_virtq_read(v, &e, 24, creq, sizeof creq);
            uint32_t scanout_id = creq[0];
            uint32_t cx = creq[1];
            uint32_t cy = creq[2];
            uint32_t res_id = creq[4];
            uint32_t hot_x = creq[5];
            uint32_t hot_y = creq[6];
            bool move_only = (type == HENGE_VIRTIO_GPU_CMD_MOVE_CURSOR);
            henge_virtio_gpu_update_cursor(g->gpu, scanout_id, res_id, cx, cy, hot_x, hot_y, move_only);
            if (scanout_id == 0u) {
                need_present |= vgpu_sync_cursor0_ex(g, 0);
            }
            resp_type = HENGE_VIRTIO_GPU_RESP_OK_NODATA;
        } else if (type == HENGE_VIRTIO_GPU_CMD_GET_DISPLAY_INFO) {
            uint8_t resp[24 + 16 * 24];
            memset(resp, 0, sizeof resp);
            resp_type = HENGE_VIRTIO_GPU_RESP_OK_DISPLAY_INFO;
            memcpy(resp + 0, &resp_type, 4);
            uint32_t rflags = flags & 1u;
            memcpy(resp + 4, &rflags, 4);
            memcpy(resp + 8, &fence_id, 8);
            for (uint32_t s = 0u; s < HENGE_VIRTIO_GPU_MAX_SCANOUTS; s++) {
                uint32_t w = 0u, h = 0u;
                bool en = false;
                if (henge_virtio_gpu_get_display_info(g->gpu, s, &w, &h, &en) == 0) {
                    size_t off = 24u + (size_t)s * 24u;
                    memcpy(resp + off + 8, &w, 4);
                    memcpy(resp + off + 12, &h, 4);
                    uint32_t enabled32 = en ? 1u : 0u;
                    memcpy(resp + off + 16, &enabled32, 4);
                }
            }
            written = hv_virtq_write(v, &e, 0, resp, (uint32_t)sizeof resp);
            hv_virtq_push(v, q, &e, written);
            any = 1;
            continue;
        } else if (type == HENGE_VIRTIO_GPU_CMD_GET_EDID) {
            uint32_t scanout = 0;
            hv_virtq_read(v, &e, 24, &scanout, 4);
            uint8_t resp[24 + 8 + 1024];
            memset(resp, 0, sizeof resp);
            if (henge_virtio_gpu_get_edid(g->gpu, scanout, resp + 32) == 0) {
                resp_type = HENGE_VIRTIO_GPU_RESP_OK_EDID;
                uint32_t edid_sz = 128u;
                memcpy(resp + 24, &edid_sz, 4);
            } else {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_INVALID_SCANOUT;
            }
            memcpy(resp + 0, &resp_type, 4);
            uint32_t rflags = flags & 1u;
            memcpy(resp + 4, &rflags, 4);
            memcpy(resp + 8, &fence_id, 8);
            written = hv_virtq_write(v, &e, 0, resp, (uint32_t)sizeof resp);
            hv_virtq_push(v, q, &e, written);
            any = 1;
            continue;
        } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_2D) {
            uint32_t args[4] = {0};
            hv_virtq_read(v, &e, 24, args, 16);
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                g->gpu, type, ctx_id, args[0], 0u, args[2], args[3], args[1], NULL, 0u);
        } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF) {
            uint32_t res_id = 0;
            hv_virtq_read(v, &e, 24, &res_id, 4);
            int was_scanout0 = (res_id != 0u && res_id == henge_virtio_gpu_scanout_resource(g->gpu, 0u));
            HengeGpuCursorState cur_st;
            int was_cursor0 = (res_id != 0u &&
                               henge_virtio_gpu_get_cursor_state(g->gpu, 0u, &cur_st) == 0 &&
                               cur_st.resource_id == res_id);
            if (was_scanout0 || was_cursor0) {
                hengelinux_render_lock();
                if (was_scanout0) {
                    hv_fb_display_set_host_buffer(g->fb, NULL, 0u, 0u, 0u, 0u);
                }
                if (was_cursor0) {
                    hv_fb_display_set_cursor(g->fb, NULL, 0u, 0u, 0u, 0, 0, 0, 0, 0,
                                             cur_st.texture_gen + 1ull, cur_st.position_gen + 1ull);
                }
            }
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                g->gpu, type, ctx_id, res_id, 0u, 0u, 0u, 0u, NULL, 0u);
            if (was_scanout0 || was_cursor0) {
                hengelinux_render_unlock();
            }
        } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_ATTACH_BACKING) {
            uint32_t args[2] = {0};
            hv_virtq_read(v, &e, 24, args, 8);
            uint32_t res_id = args[0];
            uint32_t nr_entries = args[1];
            if (nr_entries > 16384u) {
                resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
            } else {
                HengeGpuBackingEntry *entries = nr_entries ? calloc(nr_entries, sizeof(*entries)) : NULL;
                if (nr_entries && !entries) {
                    resp_type = HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY;
                } else {
                    for (uint32_t i = 0; i < nr_entries; i++) {
                        uint8_t mem_ent[16];
                        memset(mem_ent, 0, sizeof mem_ent);
                        hv_virtq_read(v, &e, 32u + i * 16u, mem_ent, 16u);
                        uint64_t addr = 0;
                        uint32_t len = 0;
                        memcpy(&addr, mem_ent + 0, 8);
                        memcpy(&len, mem_ent + 8, 4);
                        entries[i].guest_addr = addr;
                        entries[i].length = len;
                        entries[i].host_ptr = (len > 0u) ? (const uint8_t *)hv_phys_ptr(v->m, addr, len) : NULL;
                    }
                    resp_type = (henge_virtio_gpu_attach_backing(g->gpu, res_id, entries, nr_entries) == 0)
                        ? HENGE_VIRTIO_GPU_RESP_OK_NODATA
                        : HENGE_VIRTIO_GPU_RESP_ERR_INVALID_RESOURCE;
                    free(entries);
                }
            }
        } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_DETACH_BACKING) {
            uint32_t res_id = 0;
            hv_virtq_read(v, &e, 24, &res_id, 4);
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                g->gpu, type, ctx_id, res_id, 0u, 0u, 0u, 0u, NULL, 0u);
        } else if (type == HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_2D) {
            uint8_t req[32];
            memset(req, 0, sizeof req);
            hv_virtq_read(v, &e, 24, req, sizeof req);
            uint32_t rx = 0, ry = 0, rw = 0, rh = 0, res_id = 0;
            uint64_t off = 0;
            memcpy(&rx, req + 0, 4);
            memcpy(&ry, req + 4, 4);
            memcpy(&rw, req + 8, 4);
            memcpy(&rh, req + 12, 4);
            memcpy(&off, req + 16, 8);
            memcpy(&res_id, req + 24, 4);
            int is_live_res = (res_id != 0u && res_id == henge_virtio_gpu_scanout_resource(g->gpu, 0u));
            HengeGpuCursorState cur_st;
            int is_live_cur = (res_id != 0u &&
                               henge_virtio_gpu_get_cursor_state(g->gpu, 0u, &cur_st) == 0 &&
                               cur_st.resource_id == res_id);
            if (is_live_res || is_live_cur) {
                hengelinux_render_lock();
            }
            resp_type = (henge_virtio_gpu_transfer_to_host_2d(g->gpu, res_id, rx, ry, rw, rh, off) == 0)
                ? HENGE_VIRTIO_GPU_RESP_OK_NODATA
                : HENGE_VIRTIO_GPU_RESP_ERR_INVALID_RESOURCE;
            if (is_live_res || is_live_cur) {
                hengelinux_render_unlock();
            }
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && is_live_cur && cur_st.visible) {
                need_present |= vgpu_sync_cursor0_ex(g, 0);
            }
        } else if (type == HENGE_VIRTIO_GPU_CMD_SET_SCANOUT) {
            uint32_t req[6] = {0};
            hv_virtq_read(v, &e, 24, req, sizeof req);
            uint32_t rx = req[0], ry = req[1], rw = req[2], rh = req[3], scanout_id = req[4], res_id = req[5];
            resp_type = (uint32_t)henge_virtio_gpu_set_scanout_rect(
                g->gpu, scanout_id, res_id, rx, ry, rw, rh);
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA && scanout_id == 0u) {
                need_present |= vgpu_sync_scanout0_ex(g, 1, 0);
                static int logged_scanout = 0;
                if (res_id != 0u && logged_scanout < 4) {
                    logged_scanout++;
                    fprintf(stderr, "winvm: virtio-gpu SET_SCANOUT0 res=%u (%ux%u)\\n", res_id, rw, rh);
                }
            }
        } else if (type == HENGE_VIRTIO_GPU_CMD_RESOURCE_FLUSH) {
            uint32_t req[5] = {0};
            hv_virtq_read(v, &e, 24, req, sizeof req);
            uint32_t res_id = req[4];
            resp_type = (uint32_t)henge_virtio_gpu_process_ctrl(
                g->gpu, type, ctx_id, res_id, 0u, req[2], req[3], 0u, NULL, 0u);
            if (resp_type == HENGE_VIRTIO_GPU_RESP_OK_NODATA &&
                res_id == henge_virtio_gpu_scanout_resource(g->gpu, 0u)) {
                need_present |= vgpu_sync_scanout0_ex(g, 0, 0);
            }
        } else {
            resp_type = HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC;
        }
        if (resp_type >= 0x1200u) {
            static int logged_err = 0;
            if (logged_err < 16) {
                logged_err++;
                fprintf(stderr, "winvm: virtio-gpu cmd=0x%x -> err=0x%x\\n", type, resp_type);
            }
        }

        uint8_t resp[24];
        memset(resp, 0, sizeof resp);
        memcpy(resp + 0, &resp_type, 4);
        uint32_t rflags = flags & 1u;
        memcpy(resp + 4, &rflags, 4);
        memcpy(resp + 8, &fence_id, 8);
        written = hv_virtq_write(v, &e, 0, resp, 24);
        hv_virtq_push(v, q, &e, written);
        any = 1;
    }
    if (need_present) hv_fb_metal_notify_present(g->fb);
    if (any) hv_virtio_interrupt(v);
}

static int g_wv_gpu_backend_mode = 0;
static uint32_t g_wv_gpu_vram_mib = 128u;
static uint32_t g_wv_gpu_num_scanouts = 1u;

static HvVirtioGpuPci *henge_virtio_gpu_pci_create(HvMachine *m, HvPcie *bus, HvFbDisplay *fb) {
    HengeGpuBackendMode mode = HENGE_GPU_BACKEND_GOP_2D;
    if (g_wv_gpu_backend_mode == 1) {
        mode = HENGE_GPU_BACKEND_VIRGL_3D;
    } else if (g_wv_gpu_backend_mode == 2) {
        mode = HENGE_GPU_BACKEND_VENUS_VK;
    } else if (g_wv_gpu_backend_mode == 3) {
        mode = HENGE_GPU_BACKEND_HYBRID_3D;
    }
    uint32_t vram_mib = g_wv_gpu_vram_mib;
    if (vram_mib < HENGE_GPU_MIN_VRAM_CAP_MIB || vram_mib > HENGE_GPU_MAX_VRAM_CAP_MIB) {
        vram_mib = (mode != HENGE_GPU_BACKEND_GOP_2D) ? 512u : 128u;
    }
    HengeVirtioGpuConfig cfg;
    if (henge_virtio_gpu_init_config(mode, vram_mib, &cfg) != 0) return NULL;
    HengeVirtioGpuDevice *gpu = henge_virtio_gpu_create(&cfg);
    if (!gpu) return NULL;
    henge_virtio_gpu_set_display_mode(gpu, 0u, 1024u, 768u, true);

    HvVirtioGpuPci *g = calloc(1, sizeof *g);
    if (!g) {
        henge_virtio_gpu_destroy(gpu);
        return NULL;
    }
    g->gpu = gpu;
    g->fb = fb;
    atomic_store_explicit(&g->vgpu_gen, 1ull, memory_order_relaxed);
    atomic_store_explicit(&g->shutting_down, 0, memory_order_relaxed);

    uint64_t pci_features = HENGE_VIRTIO_GPU_F_EDID;
    uint32_t num_capsets = 0u;
    bool want_virgl = (mode == HENGE_GPU_BACKEND_VIRGL_3D || mode == HENGE_GPU_BACKEND_HYBRID_3D);
    bool want_venus = (mode == HENGE_GPU_BACKEND_VENUS_VK || mode == HENGE_GPU_BACKEND_HYBRID_3D);
    if ((want_virgl || want_venus) && henge_virtio_gpu_has_virglrenderer()) {
        HengeVirglWorkerConfig wcfg;
        memset(&wcfg, 0, sizeof wcfg);
        wcfg.gpu = gpu;
        wcfg.enable_virgl = want_virgl;
        wcfg.enable_venus = want_venus;
        wcfg.vram_mib = vram_mib;
        wcfg.callback_opaque = g;
        wcfg.on_complete = vgpu_worker_complete;
        wcfg.on_display_event = vgpu_worker_display_event;
        wcfg.on_hostmem_map = vgpu_hostmem_map;
        wcfg.on_hostmem_unmap = vgpu_hostmem_unmap;
        g->worker = henge_virgl_worker_create(&wcfg);
        if (g->worker && henge_virgl_worker_is_virgl_active(g->worker)) {
            pci_features = HENGE_VIRTIO_GPU_F_VIRGL |
                           HENGE_VIRTIO_GPU_F_EDID;
            if (henge_virgl_worker_supports_blobs(g->worker)) {
                pci_features |= HENGE_VIRTIO_GPU_F_RESOURCE_UUID |
                                HENGE_VIRTIO_GPU_F_RESOURCE_BLOB |
                                HENGE_VIRTIO_GPU_F_CONTEXT_INIT;
            }
            num_capsets = henge_virgl_worker_num_capsets(g->worker);
            henge_virgl_register_active_worker(g->worker);
        } else if (g->worker) {
            henge_virgl_worker_destroy(g->worker);
            g->worker = NULL;
        }
    }
    hv_virtio_init(&g->vio, m, 16, 0x038000, 2, pci_features);
    g->vio.dev = g;
    g->vio.notify = vgpu_notify;
    g->vio.config_write = vgpu_config_write;
    g->vio.on_reset = vgpu_reset;
    g->vio.config_len = 16;
    if (g->worker != NULL) {
        /* Dynamically sized power-of-two 64-bit prefetchable HOST_VISIBLE SHM aperture (2-16 GiB) on PCIe BAR 2/3 (zero host VA cost). */
        g->shm_bar_size = henge_gpu_shm_bar_size_bytes(vram_mib);
        if (hv_virtio_add_shm_region(&g->vio, HENGE_VIRTIO_GPU_SHM_ID_HOST_VISIBLE, 2, g->shm_bar_size) == 0) {
            g->vio.pci.on_config_write = vgpu_pci_config_write;
        } else {
            g->shm_bar_size = 0ull;
        }
    }
    uint32_t num_scanouts = (g_wv_gpu_num_scanouts >= 1u && g_wv_gpu_num_scanouts <= HENGE_VIRTIO_GPU_MAX_SCANOUTS)
        ? g_wv_gpu_num_scanouts
        : 1u;
    memcpy(g->vio.config + 8, &num_scanouts, 4);
    memcpy(g->vio.config + 12, &num_capsets, 4);
    hv_pcie_attach(bus, &g->vio.pci);
    fprintf(stderr, "winvm: virtio-gpu (0x1af4:0x1050, mode=%d, virgl=%d, blobs=%d, shm_bar=%lluM, scanouts=%u, capsets=%u, vram=%u MiB, EDID 1024x768) attached on PCIe\\n",
            (int)mode, (g->worker != NULL) ? 1 : 0,
            (g->worker && henge_virgl_worker_supports_blobs(g->worker)) ? 1 : 0,
            (unsigned long long)(g->shm_bar_size >> 20),
            num_scanouts, num_capsets, vram_mib);
    return g;
}

void hv_pl011_detach(HvPl011 *u);

void hv_winvirt_destroy(HvWinVirt *b) {
    if (!b) return;
    if (b->vgpu) {
        if (b->m) {
            hv_dev_lock(b->m);
            atomic_store_explicit(&b->vgpu->shutting_down, 1, memory_order_release);
            henge_hostmem_clear(&b->m->hostmem);
            hv_dev_unlock(b->m);
        } else {
            atomic_store_explicit(&b->vgpu->shutting_down, 1, memory_order_release);
        }
        /* Synchronously detach Metal display pointers BEFORE virgl_worker_destroy unmaps blobs. */
        hengelinux_render_lock();
        if (b->fb) {
            hv_fb_display_set_host_buffer(b->fb, NULL, 0u, 0u, 0u, 0u);
            hv_fb_display_set_metal_texture(b->fb, NULL, 0u, 0u, NULL, 0ull, 0);
            hv_fb_display_set_iosurface(b->fb, NULL, 0u, 0u, NULL, 0ull, 0);
            hv_fb_display_set_cursor(b->fb, NULL, 0u, 0u, 0u, 0, 0, 0, 0, 0, 0ull, 0ull);
        }
        hengelinux_render_unlock();
        if (b->vgpu->worker) {
            henge_virgl_worker_destroy(b->vgpu->worker);
            b->vgpu->worker = NULL;
        }
        hengelinux_render_lock();
        henge_virtio_gpu_destroy(b->vgpu->gpu);
        free(b->vgpu);
        b->vgpu = NULL;
        hengelinux_render_unlock();
    }
    if (b->vblk1) {
        hv_virtio_blk_destroy(b->vblk1);
        b->vblk1 = NULL;
    }
    if (b->fb) {
        hv_fb_metal_destroy(b->fb);
        pthread_mutex_destroy(&b->fb->mu);
        free(b->fb);
        b->fb = NULL;
    }
    if (b->uart) {
        hv_pl011_detach(b->uart);
        free(b->uart);
        b->uart = NULL;
    }
    if (b->flash0) {
        hv_pflash_close(b->flash0);
        b->flash0 = NULL;
    }
    if (b->flash1) {
        hv_pflash_close(b->flash1);
        b->flash1 = NULL;
    }
    free(b->dtb); b->dtb = NULL; b->dtb_size = 0;
    free(b->gic); b->gic = NULL;
    free(b->its); b->its = NULL;
    free(b->rtc); b->rtc = NULL;
    free(b->gpio); b->gpio = NULL;
    free(b->fw_cfg); b->fw_cfg = NULL;
    free(b->pcie); b->pcie = NULL;
    free(b->net); b->net = NULL;
    free(b->nvme0); b->nvme0 = NULL;
    free(b->nvme1); b->nvme1 = NULL;
    free(b->usb); b->usb = NULL;
    free(b->hda); b->hda = NULL;
    free(b->snd); b->snd = NULL;
    free(b->vinput_kbd); b->vinput_kbd = NULL;
    free(b->vinput_tab); b->vinput_tab = NULL;
    b->ram = NULL;
    b->ram_size = 0;
    b->m = NULL;
    b->cpu = NULL;
}

static int g_wv_enable_xhci = 1;
static int g_wv_enable_virtio_input = 1;
static int g_wv_enable_acpi_spcr = 1;
static int g_wv_disk1_virtio_blk = 0;
static uint32_t g_wv_disk1_blk_size = 512u;
static int g_wv_enable_virtio_gpu = 0;

void hv_winvirt_set_device_flags(int enable_xhci, int enable_virtio_input, int enable_acpi_spcr, int disk1_as_virtio_blk) {
    g_wv_enable_xhci = enable_xhci ? 1 : 0;
    g_wv_enable_virtio_input = enable_virtio_input ? 1 : 0;
    g_wv_enable_acpi_spcr = enable_acpi_spcr ? 1 : 0;
    g_wv_disk1_virtio_blk = disk1_as_virtio_blk ? 1 : 0;
}

void hv_winvirt_set_disk1_blk_size(uint32_t blk_size) {
    g_wv_disk1_blk_size = (blk_size == 2048u || blk_size == 4096u) ? blk_size : 512u;
}

void hv_winvirt_set_virtio_gpu(int enable) {
    g_wv_enable_virtio_gpu = enable ? 1 : 0;
}

void hv_winvirt_set_virtio_gpu_config(int enable, int backend_mode, uint32_t vram_mib) {
    g_wv_enable_virtio_gpu = enable ? 1 : 0;
    g_wv_gpu_backend_mode = (backend_mode >= 0 && backend_mode <= 3) ? backend_mode : 0;
    g_wv_gpu_vram_mib = (vram_mib >= HENGE_GPU_MIN_VRAM_CAP_MIB && vram_mib <= HENGE_GPU_MAX_VRAM_CAP_MIB)
        ? vram_mib
        : ((g_wv_gpu_backend_mode >= 1 && g_wv_gpu_backend_mode <= 3) ? 512u : 128u);
}

void hv_winvirt_set_virtio_gpu_num_scanouts(uint32_t num_scanouts) {
    if (num_scanouts < 1u) num_scanouts = 1u;
    if (num_scanouts > HENGE_VIRTIO_GPU_MAX_SCANOUTS) num_scanouts = HENGE_VIRTIO_GPU_MAX_SCANOUTS;
    g_wv_gpu_num_scanouts = num_scanouts;
}

uint64_t hv_winvirt_get_virtio_gpu_flushes(const HvWinVirt *b) {
    if (!b || !b->vgpu || !b->vgpu->gpu) return 0ull;
    return henge_virtio_gpu_flush_count(b->vgpu->gpu);
}

uint32_t hv_winvirt_get_virtio_gpu_scanout_res(const HvWinVirt *b, uint32_t scanout_id) {
    if (!b || !b->vgpu || !b->vgpu->gpu) return 0u;
    return henge_virtio_gpu_scanout_resource(b->vgpu->gpu, scanout_id);
}

int hv_winvirt_is_virtio_gpu_virgl_ready(const HvWinVirt *b) {
    if (!b || !b->vgpu || !b->vgpu->gpu) return 0;
    if (b->vgpu->worker) {
        return henge_virgl_worker_is_virgl_active(b->vgpu->worker) ? 1 : 0;
    }
    return 0;
}

void hv_winvirt_set_virtio_gpu_scanout(HvWinVirt *b, uint32_t scanout_id, uint32_t width, uint32_t height, int enabled, uint32_t refresh_hz) {
    if (!b || !b->m || !b->vgpu || !b->vgpu->gpu || scanout_id >= HENGE_VIRTIO_GPU_MAX_SCANOUTS) return;
    if (enabled) {
        if (width < 320u) width = 320u;
        if (width > 4096u) width = 4096u;
        if (height < 240u) height = 240u;
        if (height > 4096u) height = 4096u;
        width &= ~1u;
        height &= ~1u;
    }

    hv_dev_lock(b->m);
    HvVirtioGpuPci *g = b->vgpu;
    if (refresh_hz >= 30u) {
        henge_virtio_gpu_set_refresh_hz(g->gpu, scanout_id, refresh_hz);
    }
    uint32_t cur_w = 0u, cur_h = 0u;
    bool cur_en = false;
    int mode_changed = 1;
    if (henge_virtio_gpu_get_display_info(g->gpu, scanout_id, &cur_w, &cur_h, &cur_en) == 0 &&
        cur_en == (enabled != 0) && (!enabled || (cur_w == width && cur_h == height)) &&
        refresh_hz == 0u) {
        mode_changed = 0;
    }
    if (mode_changed && henge_virtio_gpu_set_display_mode(g->gpu, scanout_id, width, height, enabled != 0) == 0) {
        if ((g->vio.status & 4u) != 0u) {
            uint32_t ev = 0u;
            memcpy(&ev, g->vio.config, 4);
            ev |= 1u; /* VIRTIO_GPU_EVENT_DISPLAY */
            memcpy(g->vio.config, &ev, 4);
            g->vio.config_gen++;
            g->vio.isr |= 2u; /* VirtIO device configuration interrupt */
            hv_pci_set_intx(&g->vio.pci, 1);
        }
    }
    hv_dev_unlock(b->m);
    if (mode_changed) {
        hv_machine_kick_all(b->m);
    }
}

void hv_winvirt_set_virtio_gpu_size(HvWinVirt *b, uint32_t width, uint32_t height) {
    hv_winvirt_set_virtio_gpu_scanout(b, 0u, width, height, 1, 0u);
}

static uint64_t tick_locked(HvMachine *m, HvCpu *cpu) {
    HvWinVirt *b = m->tick_opaque;
    uint64_t deadline = hv_timer_update(b->gic, cpu);
    if (cpu->index != 0) return deadline;
    hv_pl031_tick(b->rtc);
    if (b->poll) b->poll();
    if (b->usb) hv_xhci_poll(b->usb);
    if (b->hda) hv_hda_poll(b->hda);
    if (b->snd) hv_virtio_snd_poll(b->snd);
    if (b->vinput_kbd) hv_virtio_input_poll(b->vinput_kbd);
    if (b->vinput_tab) hv_virtio_input_poll(b->vinput_tab);
    if (b->vblk1) hv_virtio_blk_poll(b->vblk1);
    return deadline;
}""",
    )
    patch_file(
        winvirt_c,
        "hv_acpi_set_enable_spcr(g_wv_enable_acpi_spcr);",
        "    hv_acpi_build_and_register(b->fw_cfg, b->ncpus, ram_size, 0, 0);",
        """    hv_acpi_set_enable_spcr(g_wv_enable_acpi_spcr);
    hv_acpi_build_and_register(b->fw_cfg, b->ncpus, ram_size, 0, 0);""",
    )
    patch_file(
        winvirt_c,
        "hv_virtio_input_create(m, b->pcie, HV_VINPUT_KEYBOARD)",
        """    b->usb = hv_xhci_create(m, b->pcie);
    b->hda = hv_hda_create(m, b->pcie);
    if (disk1) b->nvme1 = hv_nvme_create(m, b->pcie, disk1, "WIN11INST");""",
        """    if (g_wv_enable_xhci) b->usb = hv_xhci_create(m, b->pcie);
    b->hda = hv_hda_create(m, b->pcie);
    if (g_wv_enable_virtio_input) {
        b->vinput_kbd = hv_virtio_input_create(m, b->pcie, HV_VINPUT_KEYBOARD);
        b->vinput_tab = hv_virtio_input_create(m, b->pcie, HV_VINPUT_TABLET);
    }
    if (disk1) {
        if (g_wv_disk1_virtio_blk) {
            hv_virtio_blk_set_next_blk_size(g_wv_disk1_blk_size);
            b->vblk1 = hv_virtio_blk_create(m, b->pcie, disk1, HV_VBLK_PLAIN);
        } else {
            b->nvme1 = hv_nvme_create(m, b->pcie, disk1, "WIN11INST");
        }
    }
    if (g_wv_enable_virtio_gpu) {
        b->vgpu = henge_virtio_gpu_pci_create(m, b->pcie, b->fb);
    }""",
    )

    winvm_h = upstream / "host/winvm.h"
    patch_file(
        winvm_h,
        "HENGE_WINVM_HAS_V5_GPU_CONFIG",
        """    int log;
    int stats_interval;
} HvWinVmConfig;""",
        """    int log;
    int stats_interval;
    int disable_xhci;         /* 1 = omit xHCI USB 3 controller (avoids Linux 90s initrd stall) */
    int enable_virtio_input;  /* 1 = attach virtio-input keyboard + absolute tablet */
    int disable_acpi_spcr;    /* 1 = omit ACPI SPCR so Linux defaults /dev/console to tty0 */
    int disk1_virtio_blk;     /* 1 = expose disk1 as read-only virtio-blk instead of NVMe1 */
    uint32_t disk1_blk_size;  /* 512 (default/isohybrid/CIDATA) or 2048 (pure El Torito ISO) */
    int enable_virtio_gpu;    /* 1 = attach PCIe virtio-gpu (0x1af4:0x1050) */
    int gpu_backend_mode;     /* 0 = 2D KMS, 1 = VirGL 3D */
    uint32_t gpu_vram_mib;    /* VRAM budget in MiB (64..2048) */
    int enable_dual_scanout;  /* 1 = expose num_scanouts=2; 0 = single Virtual-1 connector */
} HvWinVmConfig;

#define HENGE_WINVM_HAS_V2_FLAGS 1
#define HENGE_WINVM_HAS_V3_GPU 1
#define HENGE_WINVM_HAS_V4_RESIZE 1
#define HENGE_WINVM_HAS_V5_GPU_CONFIG 1
#define HENGE_WINVM_HAS_V6_DUAL_SCANOUT 1
#define HENGE_WINVM_HAS_V7_SCANOUT_COUNT 1
void hv_winvm_set_virtio_gpu_size(uint32_t width, uint32_t height);
void hv_winvm_set_virtio_gpu_scanout(uint32_t scanout_id, uint32_t width, uint32_t height, int enabled, uint32_t refresh_hz);
uint64_t hv_winvm_virtio_gpu_flushes(void);
uint32_t hv_winvm_virtio_gpu_scanout_res(uint32_t scanout_id);
int hv_winvm_virtio_gpu_virgl_ready(void);
void hv_winvm_request_display_refresh(void);
void hv_winvm_notify_memory_warning(void);""",
    )

    winvm_c = upstream / "host/winvm.c"
    patch_file(
        winvm_c,
        '#include "henge_virgl_worker.h"',
        '#include "winvm.h"\n',
        '#include "winvm.h"\n#include "henge_virgl_worker.h"\n',
    )
    patch_file(
        winvm_c,
        "hv_winvirt_set_virtio_gpu_config(",
        """    if (hv_winvirt_create(&board, &m, cpus, ncpus, ram_bytes, c->prealloc_ram, c->code_fd, c->vars_fd,
                          d0_ptr, d1_ptr, mac, c->enable_sound) != 0) {""",
        """    hv_winvirt_set_device_flags(!c->disable_xhci, c->enable_virtio_input, !c->disable_acpi_spcr, c->disk1_virtio_blk);
    hv_winvirt_set_disk1_blk_size(c->disk1_blk_size);
    hv_winvirt_set_virtio_gpu_config(c->enable_virtio_gpu, c->gpu_backend_mode, c->gpu_vram_mib);
    hv_winvirt_set_virtio_gpu_num_scanouts(c->enable_dual_scanout ? 2u : 1u);
    if (hv_winvirt_create(&board, &m, cpus, ncpus, ram_bytes, c->prealloc_ram, c->code_fd, c->vars_fd,
                          d0_ptr, d1_ptr, mac, c->enable_sound) != 0) {""",
    )
    patch_file(
        winvm_c,
        "vm_initialized",
        """static _Atomic int stop_requested;""",
        """static _Atomic int stop_requested;
static _Atomic int cpu0_running;
static _Atomic int vm_initialized;
static pthread_mutex_t vgpu_cfg_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_t cpu0_tid;
static int cpu0_started;
static pthread_t kicker_tid;
static int kicker_started;""",
    )
    patch_file(
        winvm_c,
        "atomic_store_explicit(&vm_initialized, 1, memory_order_release);",
        """    os_unfair_lock_lock(&display_lock);
    if (display_layer_set && board.fb) hv_fb_metal_set_layer(board.fb, (void *)display_layer);
    atomic_store_explicit(&display_fb, board.fb, memory_order_release);
    os_unfair_lock_unlock(&display_lock);

    return 0;""",
        """    os_unfair_lock_lock(&display_lock);
    if (display_layer_set && board.fb) hv_fb_metal_set_layer(board.fb, (void *)display_layer);
    atomic_store_explicit(&display_fb, board.fb, memory_order_release);
    os_unfair_lock_unlock(&display_lock);

    atomic_store(&stop_requested, 0);
    atomic_store_explicit(&vm_initialized, 1, memory_order_release);
    return 0;""",
    )
    patch_file(
        winvm_c,
        "hv_winvirt_destroy(&board);",
        """static void *cpu0_thread(void *unused) {
    (void)unused;
    int r = hv_winvm_run_cpu0();
    atomic_store(&stop_requested, 1);
    join_secondaries();
    if (exit_cb) exit_cb(r);
    return NULL;
}

void hv_winvm_start(int spawn_cpu0, void (*on_exit)(int reason)) {
    exit_cb = on_exit;
    spawn_secondaries();
    pthread_t kt;
    pthread_create(&kt, NULL, kicker_thread, NULL);
    pthread_detach(kt);
    if (spawn_cpu0) {
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setstacksize(&attr, 8u << 20);
        pthread_t ct;
        pthread_create(&ct, &attr, cpu0_thread, NULL);
        pthread_detach(ct);
        pthread_attr_destroy(&attr);
    }
}

void hv_winvm_stop(void) {
    atomic_store(&stop_requested, 1);
    hv_audio_shutdown();
    for (int i = 0; i < ncpus; i++) cpus[i].halted = 3;
    hv_machine_kick_all(&m);
    for (int i = 0; i < ncpus; i++) hv_cpu_wake(&cpus[i]);
    hv_winvm_flush_disks();
}""",
        """static void *cpu0_thread(void *unused) {
    (void)unused;
    int r = hv_winvm_run_cpu0();
    int was_requested = atomic_exchange(&stop_requested, 1);
    join_secondaries();
    atomic_store_explicit(&cpu0_running, 0, memory_order_release);
    if (!was_requested && exit_cb) exit_cb(r);
    return NULL;
}

void hv_winvm_start(int spawn_cpu0, void (*on_exit)(int reason)) {
    /* Clear stop_requested before spawning secondary vCPUs & kicker_thread so
     * subsequent VM boots in the same app session do not exit kicker/secondaries. */
    atomic_store(&stop_requested, 0);
    exit_cb = on_exit;
    spawn_secondaries();
    if (pthread_create(&kicker_tid, NULL, kicker_thread, NULL) == 0) {
        kicker_started = 1;
    } else {
        kicker_started = 0;
    }
    if (spawn_cpu0) {
        atomic_store_explicit(&cpu0_running, 1, memory_order_release);
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setstacksize(&attr, 8u << 20);
        if (pthread_create(&cpu0_tid, &attr, cpu0_thread, NULL) == 0) {
            cpu0_started = 1;
        } else {
            cpu0_started = 0;
            atomic_store_explicit(&cpu0_running, 0, memory_order_release);
        }
        pthread_attr_destroy(&attr);
    }
}

void hv_winvm_stop(void) {
    atomic_store(&stop_requested, 1);
    hv_audio_shutdown();
    for (int i = 0; i < ncpus; i++) cpus[i].halted = 3;
    hv_machine_kick_all(&m);
    for (int i = 0; i < ncpus; i++) hv_cpu_wake(&cpus[i]);
    /* Re-assert halted=3 on every iteration so concurrent GIC/PSCI wakes cannot
     * keep a vCPU alive while tearing down, then deterministically join cpu0_tid
     * (which itself runs join_secondaries()) before freeing machine/board/RAM. */
    for (int i = 0; i < 1500 && atomic_load_explicit(&cpu0_running, memory_order_acquire); i++) {
        for (int c = 0; c < ncpus; c++) cpus[c].halted = 3;
        hv_machine_kick_all(&m);
        for (int c = 0; c < ncpus; c++) hv_cpu_wake(&cpus[c]);
        usleep(2000);
    }
    if (cpu0_started) {
        if (!pthread_equal(pthread_self(), cpu0_tid)) {
            pthread_join(cpu0_tid, NULL);
        }
        cpu0_started = 0;
    }
    if (kicker_started) {
        pthread_join(kicker_tid, NULL);
        kicker_started = 0;
    }
    hv_winvm_flush_disks();
    pthread_mutex_lock(&vgpu_cfg_mu);
    int was_init = atomic_exchange_explicit(&vm_initialized, 0, memory_order_acq_rel);
    pthread_mutex_unlock(&vgpu_cfg_mu);
    if (was_init) {
        os_unfair_lock_lock(&display_lock);
        atomic_store_explicit(&display_fb, NULL, memory_order_release);
        os_unfair_lock_unlock(&display_lock);
        if (net_on) {
            hv_net_detach();
            net_on = 0;
        }
        hv_winvirt_destroy(&board);
        hv_machine_free(&m);
        hv_disk_close(&disk0);
        hv_disk_close(&disk1);
        memset(&disk0, 0, sizeof disk0);
        memset(&disk1, 0, sizeof disk1);
        memset(cpus, 0, sizeof cpus);
        memset(&board, 0, sizeof board);
        exit_cb = NULL;
    }
}""",
    )
    patch_file(
        winvm_c,
        "void hv_winvm_request_display_refresh(",
        "void hv_winvm_power_button(void) {",
        """void hv_winvm_set_virtio_gpu_size(uint32_t width, uint32_t height) {
    pthread_mutex_lock(&vgpu_cfg_mu);
    if (atomic_load_explicit(&vm_initialized, memory_order_acquire)) {
        hv_winvirt_set_virtio_gpu_size(&board, width, height);
    }
    pthread_mutex_unlock(&vgpu_cfg_mu);
}

void hv_winvm_set_virtio_gpu_scanout(uint32_t scanout_id, uint32_t width, uint32_t height, int enabled, uint32_t refresh_hz) {
    pthread_mutex_lock(&vgpu_cfg_mu);
    if (atomic_load_explicit(&vm_initialized, memory_order_acquire)) {
        hv_winvirt_set_virtio_gpu_scanout(&board, scanout_id, width, height, enabled, refresh_hz);
    }
    pthread_mutex_unlock(&vgpu_cfg_mu);
}

void hv_winvm_notify_memory_warning(void) {
    henge_virgl_notify_active_memory_pressure();
}

uint64_t hv_winvm_virtio_gpu_flushes(void) {
    if (!atomic_load_explicit(&vm_initialized, memory_order_acquire)) return 0ull;
    return hv_winvirt_get_virtio_gpu_flushes(&board);
}

uint32_t hv_winvm_virtio_gpu_scanout_res(uint32_t scanout_id) {
    if (!atomic_load_explicit(&vm_initialized, memory_order_acquire)) return 0u;
    return hv_winvirt_get_virtio_gpu_scanout_res(&board, scanout_id);
}

int hv_winvm_virtio_gpu_virgl_ready(void) {
    if (!atomic_load_explicit(&vm_initialized, memory_order_acquire)) return 0;
    return hv_winvirt_is_virtio_gpu_virgl_ready(&board);
}

void hv_winvm_request_display_refresh(void) {
    HvFbDisplay *fb = atomic_load_explicit(&display_fb, memory_order_acquire);
    if (!fb) return;
    hv_fb_display_mark_vgpu_dirty(fb, 0u, 0u, 0u, 0u, 0);
    hv_fb_metal_notify_present(fb);
}

void hv_winvm_power_button(void) {""",
    )
    patch_file(
        winvm_c,
        "henge_hid_usage_to_linux_key",
        """void hv_winvm_key_hid(uint8_t usage, int down) {
    if (board.usb) hv_xhci_key(board.usb, usage, down);
}

void hv_winvm_key_linux(uint16_t code, int down) {
    if (board.usb) hv_xhci_key_linux(board.usb, code, down);
}

void hv_winvm_tablet(double x_norm, double y_norm, uint8_t buttons, int8_t wheel) {
    if (!board.usb) return;
    if (x_norm < 0.0) x_norm = 0.0;
    if (x_norm > 1.0) x_norm = 1.0;
    if (y_norm < 0.0) y_norm = 0.0;
    if (y_norm > 1.0) y_norm = 1.0;
    int ax = (int)(x_norm * 32767.0 + 0.5);
    int ay = (int)(y_norm * 32767.0 + 0.5);
    hv_xhci_tablet(board.usb, ax, ay, buttons, wheel);
}

void hv_winvm_send_ctrl_alt_del(void) {
    if (!board.usb) return;
    /* Left Ctrl (0xe0), Left Alt (0xe2), Delete (0x4c) */
    hv_xhci_key(board.usb, 0xe0, 1);
    hv_xhci_key(board.usb, 0xe2, 1);
    hv_xhci_key(board.usb, 0x4c, 1);
    hv_xhci_key(board.usb, 0x4c, 0);
    hv_xhci_key(board.usb, 0xe2, 0);
    hv_xhci_key(board.usb, 0xe0, 0);
}""",
        """static uint16_t henge_hid_usage_to_linux_key(uint8_t usage) {
    static const uint16_t kMap[256] = {
        [0x04] = 30, [0x05] = 48, [0x06] = 46, [0x07] = 32, [0x08] = 18, [0x09] = 33,
        [0x0A] = 34, [0x0B] = 35, [0x0C] = 23, [0x0D] = 36, [0x0E] = 37, [0x0F] = 38,
        [0x10] = 50, [0x11] = 49, [0x12] = 24, [0x13] = 25, [0x14] = 16, [0x15] = 19,
        [0x16] = 31, [0x17] = 20, [0x18] = 22, [0x19] = 47, [0x1A] = 17, [0x1B] = 45,
        [0x1C] = 21, [0x1D] = 44,
        [0x1E] = 2, [0x1F] = 3, [0x20] = 4, [0x21] = 5, [0x22] = 6,
        [0x23] = 7, [0x24] = 8, [0x25] = 9, [0x26] = 10, [0x27] = 11,
        [0x28] = 28, [0x29] = 1, [0x2A] = 14, [0x2B] = 15, [0x2C] = 57,
        [0x2D] = 12, [0x2E] = 13, [0x2F] = 26, [0x30] = 27, [0x31] = 43,
        [0x33] = 39, [0x34] = 40, [0x35] = 41, [0x36] = 51, [0x37] = 52,
        [0x38] = 53, [0x39] = 58,
        [0x3A] = 59, [0x3B] = 60, [0x3C] = 61, [0x3D] = 62, [0x3E] = 63, [0x3F] = 64,
        [0x40] = 65, [0x41] = 66, [0x42] = 67, [0x43] = 68, [0x44] = 87, [0x45] = 88,
        [0x46] = 99, [0x47] = 70, [0x48] = 119, [0x49] = 110, [0x4A] = 102, [0x4B] = 104,
        [0x4C] = 111, [0x4D] = 107, [0x4E] = 109, [0x4F] = 106, [0x50] = 105, [0x51] = 108,
        [0x52] = 103, [0x53] = 69, [0x54] = 98, [0x55] = 55, [0x56] = 74, [0x57] = 78,
        [0x58] = 96, [0x59] = 79, [0x5A] = 80, [0x5B] = 81, [0x5C] = 75, [0x5D] = 76,
        [0x5E] = 77, [0x5F] = 71, [0x60] = 72, [0x61] = 73, [0x62] = 82, [0x63] = 83,
        [0x65] = 127,
        [0xE0] = 29, [0xE1] = 42, [0xE2] = 56, [0xE3] = 125,
        [0xE4] = 97, [0xE5] = 54, [0xE6] = 100, [0xE7] = 126,
    };
    return kMap[usage];
}

void hv_winvm_key_hid(uint8_t usage, int down) {
    if (board.usb) hv_xhci_key(board.usb, usage, down);
    if (board.vinput_kbd) {
        uint16_t code = henge_hid_usage_to_linux_key(usage);
        if (code != 0) {
            hv_virtio_input_send(board.vinput_kbd, HV_EV_KEY, code, down ? 1 : 0);
            hv_virtio_input_send(board.vinput_kbd, HV_EV_SYN, 0, 0);
        }
    }
}

void hv_winvm_key_linux(uint16_t code, int down) {
    if (board.usb) hv_xhci_key_linux(board.usb, code, down);
    if (board.vinput_kbd && code != 0) {
        hv_virtio_input_send(board.vinput_kbd, HV_EV_KEY, code, down ? 1 : 0);
        hv_virtio_input_send(board.vinput_kbd, HV_EV_SYN, 0, 0);
    }
}

void hv_winvm_tablet(double x_norm, double y_norm, uint8_t buttons, int8_t wheel) {
    if (!board.usb && !board.vinput_tab) return;
    if (x_norm < 0.0) x_norm = 0.0;
    if (x_norm > 1.0) x_norm = 1.0;
    if (y_norm < 0.0) y_norm = 0.0;
    if (y_norm > 1.0) y_norm = 1.0;
    int ax = (int)(x_norm * 32767.0 + 0.5);
    int ay = (int)(y_norm * 32767.0 + 0.5);
    if (board.usb) hv_xhci_tablet(board.usb, ax, ay, buttons, wheel);
    if (board.vinput_tab) {
        static _Atomic uint8_t prev_buttons = 0;
        uint8_t old_b = atomic_exchange_explicit(&prev_buttons, buttons, memory_order_acq_rel);
        hv_virtio_input_send(board.vinput_tab, HV_EV_ABS, HV_ABS_X, ax);
        hv_virtio_input_send(board.vinput_tab, HV_EV_ABS, HV_ABS_Y, ay);
        if ((buttons ^ old_b) & 1u)
            hv_virtio_input_send(board.vinput_tab, HV_EV_KEY, HV_BTN_LEFT, (buttons & 1u) ? 1 : 0);
        if ((buttons ^ old_b) & 2u)
            hv_virtio_input_send(board.vinput_tab, HV_EV_KEY, HV_BTN_RIGHT, (buttons & 2u) ? 1 : 0);
        if ((buttons ^ old_b) & 4u)
            hv_virtio_input_send(board.vinput_tab, HV_EV_KEY, HV_BTN_MIDDLE, (buttons & 4u) ? 1 : 0);
        if (wheel != 0)
            hv_virtio_input_send(board.vinput_tab, HV_EV_REL, HV_REL_WHEEL, (int32_t)wheel);
        hv_virtio_input_send(board.vinput_tab, HV_EV_SYN, 0, 0);
    }
}

void hv_winvm_send_ctrl_alt_del(void) {
    /* Left Ctrl (0xe0), Left Alt (0xe2), Delete (0x4c) */
    hv_winvm_key_hid(0xe0, 1);
    hv_winvm_key_hid(0xe2, 1);
    hv_winvm_key_hid(0x4c, 1);
    hv_winvm_key_hid(0x4c, 0);
    hv_winvm_key_hid(0xe2, 0);
    hv_winvm_key_hid(0xe0, 0);
}""",
    )

    # 8. Milestone 6.5 (Phase E): HvFbDisplay host-buffer hook (preserving ramfb fallback) + Linux xhci_hcd 1.1+ hardening
    fb_display_h = upstream / "devices/fb_display.h"
    patch_file(
        fb_display_h,
        "vgpu_cursor_host;",
        """    uint32_t fourcc; /* DRM fourcc, e.g. XR24 / AR24 (32-bit BGRX) */
    int active;""",
        """    uint32_t fourcc; /* DRM fourcc, e.g. XR24 / AR24 (32-bit BGRX) */
    int active;

    /* Optional VirtIO-GPU 2D KMS host-buffer override (falls back to ramfb when inactive) */
    const uint8_t *vgpu_host;
    uint32_t vgpu_width;
    uint32_t vgpu_height;
    uint32_t vgpu_stride;
    uint32_t vgpu_fourcc;
    int vgpu_active;
    uint64_t vgpu_epoch;
    int vgpu_dirty_valid;
    int vgpu_dirty_full;
    uint32_t vgpu_dirty_x0;
    uint32_t vgpu_dirty_y0;
    uint32_t vgpu_dirty_x1;
    uint32_t vgpu_dirty_y1;
    const uint8_t *vgpu_cursor_host;
    uint32_t vgpu_cursor_width;
    uint32_t vgpu_cursor_height;
    uint32_t vgpu_cursor_stride;
    int32_t vgpu_cursor_x;
    int32_t vgpu_cursor_y;
    int32_t vgpu_cursor_hot_x;
    int32_t vgpu_cursor_hot_y;
    int vgpu_cursor_visible;
    uint64_t vgpu_cursor_tex_gen;
    uint64_t vgpu_cursor_pos_gen;
    void *vgpu_iosurface;
    uint32_t vgpu_iosurface_w;
    uint32_t vgpu_iosurface_h;
    void *vgpu_mtl_texture;
    void *vgpu_shared_event;
    uint64_t vgpu_signal_value;
    int vgpu_is_srgb;""",
    )
    patch_file(
        fb_display_h,
        "hv_fb_metal_notify_present",
        "void hv_fb_metal_set_layer(HvFbDisplay *fb, void *ca_metal_layer);",
        """void hv_fb_metal_set_layer(HvFbDisplay *fb, void *ca_metal_layer);
void hv_fb_metal_notify_present(HvFbDisplay *fb);
void hv_fb_metal_destroy(HvFbDisplay *fb);""",
    )
    patch_file(
        fb_display_h,
        "HvFbVgpuSnapshot",
        "int hv_fb_display_get_frame(HvFbDisplay *fb, const uint8_t **pixels, uint32_t *w, uint32_t *h, uint32_t *stride);",
        """typedef struct {
    int active;
    uint64_t epoch;
    int dirty_valid;
    int dirty_full;
    uint32_t dirty_x;
    uint32_t dirty_y;
    uint32_t dirty_w;
    uint32_t dirty_h;
    int cursor_visible;
    const uint8_t *cursor_pixels;
    uint32_t cursor_w;
    uint32_t cursor_h;
    uint32_t cursor_stride;
    int32_t cursor_x;
    int32_t cursor_y;
    int32_t cursor_hot_x;
    int32_t cursor_hot_y;
    uint64_t cursor_tex_gen;
    uint64_t cursor_pos_gen;
    void *iosurface;
    uint32_t iosurface_w;
    uint32_t iosurface_h;
    void *mtl_texture;
    void *shared_event;
    uint64_t signal_value;
    int is_srgb;
} HvFbVgpuSnapshot;

int hv_fb_display_get_frame(HvFbDisplay *fb, const uint8_t **pixels, uint32_t *w, uint32_t *h, uint32_t *stride);
void hv_fb_display_set_host_buffer(HvFbDisplay *fb, const uint8_t *host_ptr, uint32_t width, uint32_t height, uint32_t stride, uint32_t fourcc);
void hv_fb_display_set_iosurface(HvFbDisplay *fb, void *iosurface, uint32_t width, uint32_t height, void *shared_event, uint64_t signal_value, int is_srgb);
void hv_fb_display_set_metal_texture(HvFbDisplay *fb, void *mtl_texture, uint32_t width, uint32_t height, void *shared_event, uint64_t signal_value, int is_srgb);
void hv_fb_display_mark_vgpu_dirty(HvFbDisplay *fb, uint32_t x, uint32_t y, uint32_t w, uint32_t h, int full);
void hv_fb_display_set_cursor(HvFbDisplay *fb, const uint8_t *host_ptr, uint32_t width, uint32_t height, uint32_t stride, int32_t x, int32_t y, int32_t hot_x, int32_t hot_y, int visible, uint64_t tex_gen, uint64_t pos_gen);
int hv_fb_display_peek_vgpu(HvFbDisplay *fb, HvFbVgpuSnapshot *out);
int hv_fb_display_consume_vgpu_dirty(HvFbDisplay *fb, uint32_t *out_x, uint32_t *out_y, uint32_t *out_w, uint32_t *out_h, int *out_full);""",
    )

    fb_display_c = upstream / "devices/fb_display.c"
    patch_file(
        fb_display_c,
        "hv_fb_display_consume_vgpu_dirty",
        """int hv_fb_display_get_frame(HvFbDisplay *fb, const uint8_t **pixels, uint32_t *w, uint32_t *h, uint32_t *stride) {
    if (!fb) return -1;
    pthread_mutex_lock(&fb->mu);
    if (!fb->active || !fb->fb_host || !fb->width || !fb->height) {
        pthread_mutex_unlock(&fb->mu);
        return -1;
    }
    *pixels = fb->fb_host;
    *w = fb->width;
    *h = fb->height;
    *stride = fb->stride;
    pthread_mutex_unlock(&fb->mu);
    return 0;
}""",
        """#if defined(__APPLE__)
#include <TargetConditionals.h>
#if TARGET_OS_IPHONE
#include <CoreFoundation/CoreFoundation.h>
#endif
#endif

static void henge_fb_cf_replace(void **slot, void *next_val) {
    if (!slot || *slot == next_val) return;
#if defined(__APPLE__) && TARGET_OS_IPHONE
    if (next_val) CFRetain((CFTypeRef)next_val);
    if (*slot) CFRelease((CFTypeRef)(*slot));
#endif
    *slot = next_val;
}

int hv_fb_display_get_frame(HvFbDisplay *fb, const uint8_t **pixels, uint32_t *w, uint32_t *h, uint32_t *stride) {
    if (!fb) return -1;
    pthread_mutex_lock(&fb->mu);
    if (fb->vgpu_active && fb->vgpu_host && fb->vgpu_width && fb->vgpu_height) {
        *pixels = fb->vgpu_host;
        *w = fb->vgpu_width;
        *h = fb->vgpu_height;
        *stride = fb->vgpu_stride;
        pthread_mutex_unlock(&fb->mu);
        return 0;
    }
    if (!fb->active || !fb->fb_host || !fb->width || !fb->height) {
        pthread_mutex_unlock(&fb->mu);
        return -1;
    }
    *pixels = fb->fb_host;
    *w = fb->width;
    *h = fb->height;
    *stride = fb->stride;
    pthread_mutex_unlock(&fb->mu);
    return 0;
}

void hv_fb_display_set_host_buffer(HvFbDisplay *fb, const uint8_t *host_ptr, uint32_t width, uint32_t height, uint32_t stride, uint32_t fourcc) {
    if (!fb) return;
    pthread_mutex_lock(&fb->mu);
    if (host_ptr && width > 0 && height > 0 && stride >= width * 4u) {
        int changed = (!fb->vgpu_active || fb->vgpu_host != host_ptr ||
                       fb->vgpu_width != width || fb->vgpu_height != height ||
                       fb->vgpu_stride != stride);
        fb->vgpu_host = host_ptr;
        fb->vgpu_width = width;
        fb->vgpu_height = height;
        fb->vgpu_stride = stride;
        fb->vgpu_fourcc = fourcc;
        fb->vgpu_active = 1;
        if (changed) {
            fb->vgpu_dirty_valid = 1;
            fb->vgpu_dirty_full = 1;
            fb->vgpu_dirty_x0 = 0u;
            fb->vgpu_dirty_y0 = 0u;
            fb->vgpu_dirty_x1 = width;
            fb->vgpu_dirty_y1 = height;
            fb->vgpu_epoch++;
        }
    } else {
        fb->vgpu_host = NULL;
        fb->vgpu_width = 0;
        fb->vgpu_height = 0;
        fb->vgpu_stride = 0;
        fb->vgpu_fourcc = 0;
        fb->vgpu_active = (fb->vgpu_iosurface != NULL || fb->vgpu_mtl_texture != NULL) ? 1 : 0;
        fb->vgpu_dirty_valid = 0;
        fb->vgpu_dirty_full = 0;
        fb->vgpu_dirty_x0 = 0u;
        fb->vgpu_dirty_y0 = 0u;
        fb->vgpu_dirty_x1 = 0u;
        fb->vgpu_dirty_y1 = 0u;
        fb->vgpu_epoch++;
    }
    pthread_mutex_unlock(&fb->mu);
}

void hv_fb_display_set_iosurface(HvFbDisplay *fb, void *iosurface, uint32_t width, uint32_t height,
                                 void *shared_event, uint64_t signal_value, int is_srgb) {
    if (!fb) return;
    pthread_mutex_lock(&fb->mu);
    henge_fb_cf_replace(&fb->vgpu_iosurface, iosurface);
    if (iosurface) {
        fb->vgpu_iosurface_w = width;
        fb->vgpu_iosurface_h = height;
        henge_fb_cf_replace(&fb->vgpu_shared_event, shared_event);
        fb->vgpu_signal_value = signal_value;
        fb->vgpu_is_srgb = is_srgb ? 1 : 0;
        fb->vgpu_epoch++;
    } else if (fb->vgpu_mtl_texture == NULL) {
        fb->vgpu_iosurface_w = 0u;
        fb->vgpu_iosurface_h = 0u;
        henge_fb_cf_replace(&fb->vgpu_shared_event, NULL);
        fb->vgpu_signal_value = 0ull;
        fb->vgpu_is_srgb = 0;
    }
    fb->vgpu_active = (fb->vgpu_iosurface != NULL || fb->vgpu_mtl_texture != NULL || fb->vgpu_host != NULL) ? 1 : 0;
    pthread_mutex_unlock(&fb->mu);
}

void hv_fb_display_set_metal_texture(HvFbDisplay *fb, void *mtl_texture, uint32_t width, uint32_t height,
                                     void *shared_event, uint64_t signal_value, int is_srgb) {
    if (!fb) return;
    pthread_mutex_lock(&fb->mu);
    henge_fb_cf_replace(&fb->vgpu_mtl_texture, mtl_texture);
    if (mtl_texture) {
        fb->vgpu_iosurface_w = width;
        fb->vgpu_iosurface_h = height;
        henge_fb_cf_replace(&fb->vgpu_shared_event, shared_event);
        fb->vgpu_signal_value = signal_value;
        fb->vgpu_is_srgb = is_srgb ? 1 : 0;
        fb->vgpu_epoch++;
    } else if (fb->vgpu_iosurface == NULL) {
        fb->vgpu_iosurface_w = 0u;
        fb->vgpu_iosurface_h = 0u;
        henge_fb_cf_replace(&fb->vgpu_shared_event, NULL);
        fb->vgpu_signal_value = 0ull;
        fb->vgpu_is_srgb = 0;
    }
    fb->vgpu_active = (fb->vgpu_iosurface != NULL || fb->vgpu_mtl_texture != NULL || fb->vgpu_host != NULL) ? 1 : 0;
    pthread_mutex_unlock(&fb->mu);
}

void hv_fb_display_mark_vgpu_dirty(HvFbDisplay *fb, uint32_t x, uint32_t y, uint32_t w, uint32_t h, int full) {
    if (!fb) return;
    pthread_mutex_lock(&fb->mu);
    if (full) {
        fb->vgpu_dirty_valid = 1;
        fb->vgpu_dirty_full = 1;
        fb->vgpu_dirty_x0 = 0u;
        fb->vgpu_dirty_y0 = 0u;
        fb->vgpu_dirty_x1 = fb->vgpu_width;
        fb->vgpu_dirty_y1 = fb->vgpu_height;
    } else if (w > 0u && h > 0u && !fb->vgpu_dirty_full) {
        uint32_t x1 = x + w;
        uint32_t y1 = y + h;
        if (!fb->vgpu_dirty_valid) {
            fb->vgpu_dirty_valid = 1;
            fb->vgpu_dirty_x0 = x;
            fb->vgpu_dirty_y0 = y;
            fb->vgpu_dirty_x1 = x1;
            fb->vgpu_dirty_y1 = y1;
        } else {
            if (x < fb->vgpu_dirty_x0) fb->vgpu_dirty_x0 = x;
            if (y < fb->vgpu_dirty_y0) fb->vgpu_dirty_y0 = y;
            if (x1 > fb->vgpu_dirty_x1) fb->vgpu_dirty_x1 = x1;
            if (y1 > fb->vgpu_dirty_y1) fb->vgpu_dirty_y1 = y1;
        }
    }
    fb->vgpu_epoch++;
    pthread_mutex_unlock(&fb->mu);
}

void hv_fb_display_set_cursor(HvFbDisplay *fb, const uint8_t *host_ptr, uint32_t width, uint32_t height, uint32_t stride,
                              int32_t x, int32_t y, int32_t hot_x, int32_t hot_y, int visible,
                              uint64_t tex_gen, uint64_t pos_gen) {
    if (!fb) return;
    pthread_mutex_lock(&fb->mu);
    if (visible && host_ptr && width > 0u && height > 0u && stride >= width * 4u) {
        fb->vgpu_cursor_host = host_ptr;
        fb->vgpu_cursor_width = width;
        fb->vgpu_cursor_height = height;
        fb->vgpu_cursor_stride = stride;
        fb->vgpu_cursor_x = x;
        fb->vgpu_cursor_y = y;
        fb->vgpu_cursor_hot_x = hot_x;
        fb->vgpu_cursor_hot_y = hot_y;
        fb->vgpu_cursor_visible = 1;
    } else {
        fb->vgpu_cursor_host = NULL;
        fb->vgpu_cursor_width = 0u;
        fb->vgpu_cursor_height = 0u;
        fb->vgpu_cursor_stride = 0u;
        fb->vgpu_cursor_visible = 0;
    }
    fb->vgpu_cursor_tex_gen = tex_gen;
    fb->vgpu_cursor_pos_gen = pos_gen;
    fb->vgpu_epoch++;
    pthread_mutex_unlock(&fb->mu);
}

int hv_fb_display_peek_vgpu(HvFbDisplay *fb, HvFbVgpuSnapshot *out) {
    if (!fb || !out) return -1;
    pthread_mutex_lock(&fb->mu);
    out->active = fb->vgpu_active;
    out->epoch = fb->vgpu_epoch;
    out->dirty_valid = fb->vgpu_dirty_valid;
    out->dirty_full = fb->vgpu_dirty_full;
    if (fb->vgpu_dirty_valid && fb->vgpu_dirty_x1 > fb->vgpu_dirty_x0 && fb->vgpu_dirty_y1 > fb->vgpu_dirty_y0) {
        out->dirty_x = fb->vgpu_dirty_x0;
        out->dirty_y = fb->vgpu_dirty_y0;
        out->dirty_w = fb->vgpu_dirty_x1 - fb->vgpu_dirty_x0;
        out->dirty_h = fb->vgpu_dirty_y1 - fb->vgpu_dirty_y0;
    } else {
        out->dirty_x = 0u;
        out->dirty_y = 0u;
        out->dirty_w = 0u;
        out->dirty_h = 0u;
    }
    out->cursor_visible = fb->vgpu_cursor_visible;
    out->cursor_pixels = fb->vgpu_cursor_host;
    out->cursor_w = fb->vgpu_cursor_width;
    out->cursor_h = fb->vgpu_cursor_height;
    out->cursor_stride = fb->vgpu_cursor_stride;
    out->cursor_x = fb->vgpu_cursor_x;
    out->cursor_y = fb->vgpu_cursor_y;
    out->cursor_hot_x = fb->vgpu_cursor_hot_x;
    out->cursor_hot_y = fb->vgpu_cursor_hot_y;
    out->cursor_tex_gen = fb->vgpu_cursor_tex_gen;
    out->cursor_pos_gen = fb->vgpu_cursor_pos_gen;
    out->iosurface = fb->vgpu_iosurface;
    out->iosurface_w = fb->vgpu_iosurface_w;
    out->iosurface_h = fb->vgpu_iosurface_h;
    out->mtl_texture = fb->vgpu_mtl_texture;
    out->shared_event = fb->vgpu_shared_event;
    out->signal_value = fb->vgpu_signal_value;
    out->is_srgb = fb->vgpu_is_srgb;
    pthread_mutex_unlock(&fb->mu);
    return 0;
}

int hv_fb_display_consume_vgpu_dirty(HvFbDisplay *fb, uint32_t *out_x, uint32_t *out_y, uint32_t *out_w, uint32_t *out_h, int *out_full) {
    if (!fb) return 0;
    pthread_mutex_lock(&fb->mu);
    int had = fb->vgpu_dirty_valid;
    int full = fb->vgpu_dirty_full;
    uint32_t x = fb->vgpu_dirty_x0;
    uint32_t y = fb->vgpu_dirty_y0;
    uint32_t w = (fb->vgpu_dirty_x1 > fb->vgpu_dirty_x0) ? (fb->vgpu_dirty_x1 - fb->vgpu_dirty_x0) : 0u;
    uint32_t h = (fb->vgpu_dirty_y1 > fb->vgpu_dirty_y0) ? (fb->vgpu_dirty_y1 - fb->vgpu_dirty_y0) : 0u;
    fb->vgpu_dirty_valid = 0;
    fb->vgpu_dirty_full = 0;
    fb->vgpu_dirty_x0 = 0u;
    fb->vgpu_dirty_y0 = 0u;
    fb->vgpu_dirty_x1 = 0u;
    fb->vgpu_dirty_y1 = 0u;
    pthread_mutex_unlock(&fb->mu);
    if (out_x) *out_x = x;
    if (out_y) *out_y = y;
    if (out_w) *out_w = w;
    if (out_h) *out_h = h;
    if (out_full) *out_full = full;
    return had;
}""",
    )

    xhci_c = upstream / "devices/xhci.c"
    patch_file(
        xhci_c,
        "CC_CMD_RING_STOPPED",
        "enum { CC_SUCCESS = 1, CC_TRB_ERROR = 5, CC_STALL = 6, CC_SLOTS_FULL = 9, CC_SHORT_PACKET = 13, CC_CONTEXT_STATE = 19 };",
        "enum { CC_SUCCESS = 1, CC_TRB_ERROR = 5, CC_STALL = 6, CC_SLOTS_FULL = 9, CC_SHORT_PACKET = 13, CC_CONTEXT_STATE = 19, CC_CMD_RING_STOPPED = 24 };",
    )
    patch_file(
        xhci_c,
        "/* Deliver deferred MSI-X interrupts",
        """static void update_irq(HvXhci *x) {
    if (hv_pci_msix_enabled(&x->pci)) {
        hv_pci_set_intx(&x->pci, 0);
        return;
    }""",
        """static void update_irq(HvXhci *x) {
    if (hv_pci_msix_enabled(&x->pci)) {
        hv_pci_set_intx(&x->pci, 0);
        /* Deliver deferred MSI-X interrupts when USBCMD.INTE or IMAN.IE is enabled with IP=1. */
        if (x->usbcmd & 4) {
            for (int i = 0; i < HV_XHCI_INTRS; i++) {
                if ((x->intr[i].iman & 1) && (x->intr[i].iman & 2)) {
                    x->intr[i].iman &= ~1u;
                    hv_pci_msix_notify(&x->pci, (uint16_t)i);
                }
            }
        }
        return;
    }""",
    )
    patch_file(
        xhci_c,
        "CC_CMD_RING_STOPPED, 0);",
        """        case 0x18:
        case 0x1c: {
            if (r == 0x18 && size == 4) {
                x->cmd.dequeue = (x->cmd.dequeue & ~0xffffffffull) | ((uint32_t)v & ~0x3fu);
                x->cmd.ccs = (int)(v & 1);
            } else if (r == 0x1c) {
                x->cmd.dequeue = (x->cmd.dequeue & 0xffffffffull) | v << 32;
            } else {
                x->cmd.dequeue = v & ~0x3full;
                x->cmd.ccs = (int)(v & 1);
            }
            break;
        }""",
        """        case 0x18:
        case 0x1c: {
            if (r == 0x18 && (v & 6u)) {
                /* xHCI 5.4.5: CS (bit 1) / CA (bit 2) stops command ring without clobbering dequeue pointer. */
                x->cmd_running = 0;
                cmd_completion(x, x->cmd.dequeue, CC_CMD_RING_STOPPED, 0);
                break;
            }
            if (x->cmd_running) break;
            if (r == 0x18 && size == 4) {
                x->cmd.dequeue = (x->cmd.dequeue & ~0xffffffffull) | ((uint32_t)v & ~0x3fu);
                x->cmd.ccs = (int)(v & 1);
            } else if (r == 0x1c) {
                x->cmd.dequeue = (x->cmd.dequeue & 0xffffffffull) | v << 32;
            } else {
                x->cmd.dequeue = v & ~0x3full;
                x->cmd.ccs = (int)(v & 1);
            }
            break;
        }""",
    )

    # 9. devices/pl011.c: thread-safe 4096-byte RX ring buffer so concurrent
    #    Main-Thread HID/serial injection and vCPU MMIO reads never race or drop key-up frames.
    pl011_c = upstream / "devices/pl011.c"
    patch_file(
        pl011_c,
        "g_pl011_mu",
        """#include "pl011.h"

#include <stdio.h>
#include <stdlib.h>""",
        """#include "pl011.h"
#include "henge_platform.h"

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

#define HV_PL011_SW_RX_SIZE 4096
static pthread_mutex_t g_pl011_mu = PTHREAD_MUTEX_INITIALIZER;
static HvPl011 *g_pl011_sw_owner = NULL;
static uint8_t g_pl011_sw_rx[HV_PL011_SW_RX_SIZE];
static int g_pl011_sw_head = 0;
static int g_pl011_sw_count = 0;""",
    )
    patch_file(
        pl011_c,
        "hv_pl011_sw_pop_locked",
        """static void update(HvPl011 *u) {
    hv_gicv3_set_irq(u->gic, u->intid, (u->ris & u->imsc) != 0);
}

static void default_output(void *opaque, uint8_t c) {
    (void)opaque;
    fputc(c, stdout);
    if (c == '\\n') fflush(stdout);
}

static uint64_t pl011_read(void *opaque, uint64_t off, unsigned size) {""",
        """static void default_output(void *opaque, uint8_t c) {
    (void)opaque;
    fputc(c, stdout);
    if (c == '\\n') fflush(stdout);
}

static uint32_t hv_pl011_sw_pop_locked(HvPl011 *u) {
    uint32_t c = 0;
    if (u == g_pl011_sw_owner) {
        if (g_pl011_sw_count > 0) {
            c = g_pl011_sw_rx[g_pl011_sw_head];
            g_pl011_sw_head = (g_pl011_sw_head + 1) % HV_PL011_SW_RX_SIZE;
            g_pl011_sw_count--;
        }
        if (g_pl011_sw_count == 0) u->ris &= ~(INT_RX | INT_RT);
        return c;
    }
    if (u->rx_count) {
        c = u->rx[u->rx_head];
        u->rx_head = (u->rx_head + 1) % (int)sizeof u->rx;
        u->rx_count--;
    }
    if (!u->rx_count) u->ris &= ~(INT_RX | INT_RT);
    return c;
}

static uint64_t pl011_read(void *opaque, uint64_t off, unsigned size) {""",
    )
    patch_file(
        pl011_c,
        "g_pl011_sw_owner = u;",
        """static uint64_t pl011_read(void *opaque, uint64_t off, unsigned size) {
    (void)size;
    HvPl011 *u = opaque;
    switch (off) {
    case 0x00: { /* DR */
        uint32_t c = 0;
        if (u->rx_count) {
            c = u->rx[u->rx_head];
            u->rx_head = (u->rx_head + 1) % (int)sizeof u->rx;
            u->rx_count--;
        }
        if (!u->rx_count) u->ris &= ~(INT_RX | INT_RT);
        update(u);
        return c;
    }
    case 0x04: return 0;                                   /* RSR */
    case 0x18: return FLAG_TXFE | (u->rx_count ? 0 : FLAG_RXFE) | (u->rx_count == (int)sizeof u->rx ? FLAG_RXFF : 0);
    case 0x24: return u->ibrd;
    case 0x28: return u->fbrd;
    case 0x2c: return u->lcr;
    case 0x30: return u->cr;
    case 0x34: return u->ifls;
    case 0x38: return u->imsc;
    case 0x3c: return u->ris;
    case 0x40: return u->ris & u->imsc;
    case 0x48: return u->dmacr;
    default:
        if (off >= 0xfe0 && off < 0x1000) return pl011_id[(off - 0xfe0) >> 2];
        return 0;
    }
}

static void pl011_write(void *opaque, uint64_t off, uint64_t v, unsigned size) {
    (void)size;
    HvPl011 *u = opaque;
    switch (off) {
    case 0x00:
        u->output(u->output_opaque, (uint8_t)v);
        u->ris |= INT_TX; /* the FIFO drained at once */
        break;
    case 0x04: break;
    case 0x24: u->ibrd = (uint32_t)v & 0xffff; break;
    case 0x28: u->fbrd = (uint32_t)v & 0x3f; break;
    case 0x2c: u->lcr = (uint32_t)v & 0xff; break;
    case 0x30: u->cr = (uint32_t)v & 0xffff; break;
    case 0x34: u->ifls = (uint32_t)v & 0x3f; break;
    case 0x38: u->imsc = (uint32_t)v & 0x7ff; break;
    case 0x44: u->ris &= ~(uint32_t)v; break;              /* ICR */
    case 0x48: u->dmacr = (uint32_t)v & 7; break;
    default: break;
    }
    update(u);
}

int hv_pl011_receive(HvPl011 *u, uint8_t c) {
    if (u->rx_count == (int)sizeof u->rx) return 0;
    u->rx[(u->rx_head + u->rx_count) % (int)sizeof u->rx] = c;
    u->rx_count++;
    u->ris |= INT_RX | INT_RT;
    update(u);
    return 1;
}

HvPl011 *hv_pl011_create(HvMachine *m, HvGic *gic, uint64_t pa, int intid) {
    HvPl011 *u = calloc(1, sizeof *u);
    u->gic = gic;
    u->intid = intid;
    u->cr = 0x300;  /* TXE, RXE: QEMU's reset value */
    u->ifls = 0x12;
    u->ris = INT_TX;
    u->output = default_output;
    hv_machine_add_mmio(m, pa, 0x1000, u, pl011_read, pl011_write, "pl011");
    return u;
}""",
        """static uint64_t pl011_read(void *opaque, uint64_t off, unsigned size) {
    (void)size;
    HvPl011 *u = opaque;
    switch (off) {
    case 0x00: { /* DR */
        pthread_mutex_lock(&g_pl011_mu);
        uint32_t c = hv_pl011_sw_pop_locked(u);
        int irq = (u->ris & u->imsc) != 0;
        HvGic *gic = u->gic;
        int intid = u->intid;
        pthread_mutex_unlock(&g_pl011_mu);
        hv_gicv3_set_irq(gic, intid, irq);
        return c;
    }
    case 0x04: return 0;                                   /* RSR */
    case 0x18: {
        pthread_mutex_lock(&g_pl011_mu);
        int cnt = (u == g_pl011_sw_owner) ? g_pl011_sw_count : u->rx_count;
        int cap = (u == g_pl011_sw_owner) ? HV_PL011_SW_RX_SIZE : (int)sizeof u->rx;
        pthread_mutex_unlock(&g_pl011_mu);
        return FLAG_TXFE | (cnt ? 0 : FLAG_RXFE) | (cnt == cap ? FLAG_RXFF : 0);
    }
    case 0x24: return u->ibrd;
    case 0x28: return u->fbrd;
    case 0x2c: return u->lcr;
    case 0x30: return u->cr;
    case 0x34: return u->ifls;
    case 0x38: {
        pthread_mutex_lock(&g_pl011_mu);
        uint64_t r = u->imsc;
        pthread_mutex_unlock(&g_pl011_mu);
        return r;
    }
    case 0x3c: {
        pthread_mutex_lock(&g_pl011_mu);
        uint64_t r = u->ris;
        pthread_mutex_unlock(&g_pl011_mu);
        return r;
    }
    case 0x40: {
        pthread_mutex_lock(&g_pl011_mu);
        uint64_t r = u->ris & u->imsc;
        pthread_mutex_unlock(&g_pl011_mu);
        return r;
    }
    case 0x48: return u->dmacr;
    default:
        if (off >= 0xfe0 && off < 0x1000) return pl011_id[(off - 0xfe0) >> 2];
        return 0;
    }
}

static void pl011_write(void *opaque, uint64_t off, uint64_t v, unsigned size) {
    (void)size;
    HvPl011 *u = opaque;
    if (off == 0x00) {
        hengelinux_serial_append_byte((uint8_t)v);
        u->output(u->output_opaque, (uint8_t)v);
    }
    pthread_mutex_lock(&g_pl011_mu);
    switch (off) {
    case 0x00:
        u->ris |= INT_TX; /* the FIFO drained at once */
        break;
    case 0x04: break;
    case 0x24: u->ibrd = (uint32_t)v & 0xffff; break;
    case 0x28: u->fbrd = (uint32_t)v & 0x3f; break;
    case 0x2c: u->lcr = (uint32_t)v & 0xff; break;
    case 0x30: u->cr = (uint32_t)v & 0xffff; break;
    case 0x34: u->ifls = (uint32_t)v & 0x3f; break;
    case 0x38: u->imsc = (uint32_t)v & 0x7ff; break;
    case 0x44: u->ris &= ~(uint32_t)v; break;              /* ICR */
    case 0x48: u->dmacr = (uint32_t)v & 7; break;
    default: break;
    }
    int irq = (u->ris & u->imsc) != 0;
    HvGic *gic = u->gic;
    int intid = u->intid;
    pthread_mutex_unlock(&g_pl011_mu);
    hv_gicv3_set_irq(gic, intid, irq);
}

int hv_pl011_receive(HvPl011 *u, uint8_t c) {
    if (!u) return 0;
    pthread_mutex_lock(&g_pl011_mu);
    int ok = 0;
    if (u == g_pl011_sw_owner) {
        if (g_pl011_sw_count < HV_PL011_SW_RX_SIZE) {
            g_pl011_sw_rx[(g_pl011_sw_head + g_pl011_sw_count) % HV_PL011_SW_RX_SIZE] = c;
            g_pl011_sw_count++;
            u->ris |= INT_RX | INT_RT;
            ok = 1;
        }
    } else if (u->rx_count < (int)sizeof u->rx) {
        u->rx[(u->rx_head + u->rx_count) % (int)sizeof u->rx] = c;
        u->rx_count++;
        u->ris |= INT_RX | INT_RT;
        ok = 1;
    }
    int irq = (u->ris & u->imsc) != 0;
    HvGic *gic = u->gic;
    int intid = u->intid;
    pthread_mutex_unlock(&g_pl011_mu);
    if (ok) hv_gicv3_set_irq(gic, intid, irq);
    return ok;
}

HvPl011 *hv_pl011_create(HvMachine *m, HvGic *gic, uint64_t pa, int intid) {
    HvPl011 *u = calloc(1, sizeof *u);
    u->gic = gic;
    u->intid = intid;
    u->cr = 0x300;  /* TXE, RXE: QEMU's reset value */
    u->ifls = 0x12;
    u->ris = INT_TX;
    u->output = default_output;
    pthread_mutex_lock(&g_pl011_mu);
    g_pl011_sw_owner = u;
    g_pl011_sw_head = 0;
    g_pl011_sw_count = 0;
    pthread_mutex_unlock(&g_pl011_mu);
    hv_machine_add_mmio(m, pa, 0x1000, u, pl011_read, pl011_write, "pl011");
    return u;
}

void hv_pl011_detach(HvPl011 *u) {
    pthread_mutex_lock(&g_pl011_mu);
    if (!u || g_pl011_sw_owner == u) {
        g_pl011_sw_owner = NULL;
        g_pl011_sw_head = 0;
        g_pl011_sw_count = 0;
    }
    pthread_mutex_unlock(&g_pl011_mu);
}""",
    )

    # 10. core/machine.{h,c}, core/mmu.c, core/memop.c & host/net_slirp.{h,c}:
    #     complete memory & thread teardown on VM stop + Zero-VA-Reservation
    #     VirtIO-GPU hostmem sparse blob table & 3-step cross-vCPU TLB shootdown.
    machine_h = upstream / "core/machine.h"
    patch_file(
        machine_h,
        '#include "henge_virtio_gpu.h"',
        '#include "cpu.h"\n#include "jit_region.h"',
        '#include "cpu.h"\n#include "jit_region.h"\n#include "henge_virtio_gpu.h"',
    )
    patch_file(
        machine_h,
        "HengeHostMemTable hostmem;",
        """    HvRam ram[HV_MAX_RAM];
    int nram;
    HvRam *main_ram;     /* the largest region: guest RAM */
    HvMmio mmio[HV_MAX_MMIO];
    int nmmio;""",
        """    HvRam ram[HV_MAX_RAM];
    int nram;
    HvRam *main_ram;     /* the largest region: guest RAM */
    HengeHostMemTable hostmem; /* VirtIO-GPU 1.2 HOST_VISIBLE sparse blob table */
    HvMmio mmio[HV_MAX_MMIO];
    int nmmio;""",
    )
    patch_file(
        machine_h,
        "void hv_machine_hostmem_shootdown(HvMachine *m);",
        "void hv_machine_kick_all(HvMachine *m);",
        """void hv_machine_kick_all(HvMachine *m);
void hv_machine_hostmem_shootdown(HvMachine *m);""",
    )

    machine_c = upstream / "core/machine.c"
    patch_file(
        machine_c,
        "henge_hostmem_init(&m->hostmem)",
        """    pthread_mutex_init(&m->stw_mu, NULL);
    pthread_cond_init(&m->stw_cv, NULL);""",
        """    pthread_mutex_init(&m->stw_mu, NULL);
    pthread_cond_init(&m->stw_cv, NULL);
    if (henge_hostmem_init(&m->hostmem) != 0) return -1;""",
    )
    patch_file(
        machine_c,
        "void hv_machine_hostmem_shootdown(HvMachine *m)",
        """void hv_machine_kick_all(HvMachine *m) {
    if (m->stats_interval) m->stats.kick_src[2]++;
    for (int i = 0; i < m->ncpus; i++)
        if (m->cpus[i]) __atomic_store_n(&m->cpus[i]->exit_req, 1, __ATOMIC_SEQ_CST);
    __asm__ volatile("sev" ::: "memory");
}""",
        """void hv_machine_kick_all(HvMachine *m) {
    if (m->stats_interval) m->stats.kick_src[2]++;
    for (int i = 0; i < m->ncpus; i++)
        if (m->cpus[i]) __atomic_store_n(&m->cpus[i]->exit_req, 1, __ATOMIC_SEQ_CST);
    __asm__ volatile("sev" ::: "memory");
}

/* 3-step cross-vCPU TLB shootdown after unpublishing a hostmem blob slot:
 * post HV_REQ_TLB_ALL -> kick all vCPUs -> wait for ack/park + even walk_seq parity. */
void hv_machine_hostmem_shootdown(HvMachine *m) {
    if (!m) return;
    uint64_t seqs[HV_MAX_CPUS] = {0};
    for (int i = 0; i < m->ncpus; i++) {
        HvCpu *c = m->cpus[i];
        if (!c || !c->pc_state) continue;
        if (c == hv_self) {
            hv_tlb_flush(c);
        } else {
            seqs[i] = hv_cpu_post(c, HV_REQ_TLB_ALL);
        }
    }
    hv_machine_kick_all(m);
    for (int i = 0; i < m->ncpus; i++) {
        HvCpu *c = m->cpus[i];
        if (!c || !c->pc_state || c == hv_self) continue;
        if (seqs[i] != 0ull) {
            hv_cpu_sync(hv_self, c, seqs[i]);
        }
        while ((__atomic_load_n(&c->pc_state->walk_seq, __ATOMIC_SEQ_CST) & 1u) != 0u) {
            sched_yield();
        }
    }
}""",
    )
    patch_file(
        machine_c,
        "free(m->ram[i].whint);",
        """void hv_machine_free(HvMachine *m) {
    hv_jit_region_close(&m->jit);
    for (int i = 0; i < m->nram; i++) {
        free(m->ram[i].code_pages);
        free(m->ram[i].page_gen);
    }
    free(m->blocks);
    for (int i = 0; i < HV_MAX_CPUS; i++) {
        free(m->percpu[i].ijc);
        free(m->percpu[i].ucode);
        free(m->percpu[i].cid_chunks);
        for (int k = 0; k < HV_STASHES; k++) {
            free(m->percpu[i].stash[k].slot);
            free(m->percpu[i].stash[k].ent);
        }
    }
    free(m->slots);
    free(m->slot_site);
    free(m->slot_stub);
    free(m->slot_cond);
    free(m->slot_xa);
    free(m->slot_xpa);
    free(m->xchained);
}""",
        """void hv_machine_free(HvMachine *m) {
    if (!m) return;
    henge_hostmem_destroy(&m->hostmem);
    hv_jit_region_close(&m->jit);
    for (int i = 0; i < m->nram; i++) {
        free(m->ram[i].code_pages);
        free(m->ram[i].page_gen);
        free(m->ram[i].whint);
    }
    free(m->blocks);
    for (int i = 0; i < HV_MAX_CPUS; i++) {
        free(m->percpu[i].ijc);
        free(m->percpu[i].ucode);
        free(m->percpu[i].cid_chunks);
        for (int k = 0; k < HV_STASHES; k++) {
            free(m->percpu[i].stash[k].slot);
            free(m->percpu[i].stash[k].ent);
        }
    }
    free(m->slots);
    free(m->slot_site);
    free(m->slot_stub);
    free(m->slot_cond);
    free(m->slot_xa);
    free(m->slot_xpa);
    free(m->xchained);
    memset(m, 0, sizeof *m);
}""",
    )
    patch_file(
        machine_c,
        "henge_hostmem_lookup_inline(&m->hostmem, pa, len",
        """void *hv_phys_ptr(HvMachine *m, uint64_t pa, uint64_t len) {
    HvRam *r = hv_ram_lookup(m, pa);
    if (!r || pa + len - r->pa > r->size) return NULL;
    return r->host + (pa - r->pa);
}""",
        """void *hv_phys_ptr(HvMachine *m, uint64_t pa, uint64_t len) {
    HvRam *r = hv_ram_lookup(m, pa);
    if (r && pa + len - r->pa <= r->size) return r->host + (pa - r->pa);
    uint8_t *hp = NULL;
    if (henge_hostmem_lookup_inline(&m->hostmem, pa, len, &hp, NULL)) return hp;
    return NULL;
}""",
    )
    patch_file(
        machine_c,
        "HENGE_HOSTMEM_F_READONLY",
        """        memcpy(r->host + off, buf, len);
        return 0;
    }
    HvMmio *d = hv_mmio_lookup(m, pa);""",
        """        memcpy(r->host + off, buf, len);
        return 0;
    }
    uint8_t *hp = NULL;
    uint32_t hflags = 0u;
    if (henge_hostmem_lookup_inline(&m->hostmem, pa, len, &hp, &hflags)) {
        if (!(hflags & HENGE_HOSTMEM_F_READONLY)) memcpy(hp, buf, len);
        return 0;
    }
    HvMmio *d = hv_mmio_lookup(m, pa);""",
    )

    mmu_c = upstream / "core/mmu.c"
    patch_file(
        mmu_c,
        "henge_hostmem_lookup_inline(&cpu->m->hostmem",
        """    HvRam *ram = ram_of(cpu->m, w->pa);
    if (!ram) return;
    uint64_t page_pa = w->pa & ~PAGE_MASK;
    if (page_pa < ram->pa || page_pa + PAGE_MASK + 1 - ram->pa > ram->size) return;""",
        """    uint64_t page_pa = w->pa & ~PAGE_MASK;
    HvRam *ram = ram_of(cpu->m, w->pa);
    if (!ram) {
        uint8_t *blob_host = NULL;
        uint32_t blob_flags = 0u;
        if (!henge_hostmem_lookup_inline(&cpu->m->hostmem, page_pa, PAGE_MASK + 1ull, &blob_host, &blob_flags))
            return;
        uint64_t page_va = va & ~PAGE_MASK;
        int table = hv_tlb_table(cpu, el);
        uint32_t slot = (uint32_t)(va >> HV_TLB_PAGE_BITS) & (HV_TLB_SIZE - 1);
        HvTlbEntry *e = hv_tlb_ent(cpu, slot, table);
        if (!((page_va >> 55) & 1)) {
            if (cpu->nuser_fills < HV_USER_FILLS) cpu->user_fills[cpu->nuser_fills] = (uint16_t)hv_tlb_code(slot, table);
            if (cpu->nuser_fills <= HV_USER_FILLS) cpu->nuser_fills++;
        } else {
            if (cpu->nkernel_fills < HV_KERNEL_FILLS) cpu->kernel_fills[cpu->nkernel_fills] = (uint16_t)hv_tlb_code(slot, table);
            if (cpu->nkernel_fills <= HV_KERNEL_FILLS) cpu->nkernel_fills++;
        }
        e->addend = (int64_t)((uint64_t)(uintptr_t)blob_host - page_va);
        e->read_tag = w->r ? page_va - HV_TLB_ADJ : HV_TLB_INVALID;
        e->write_tag = (w->w && !(blob_flags & HENGE_HOSTMEM_F_READONLY)) ? page_va - HV_TLB_ADJ : HV_TLB_INVALID;
        if (cpu->m->watch_va && (cpu->m->watch_va & ~PAGE_MASK & 0x00ffffffffffffffull) == (page_va & 0x00ffffffffffffffull))
            e->write_tag = HV_TLB_INVALID;
        if (cpu->m->watch_pa && (cpu->m->watch_pa & ~PAGE_MASK) == page_pa) e->write_tag = HV_TLB_INVALID;
        /* GPU hostmem blobs are strictly non-executable (no code_pages / page_gen allocation). */
        e->exec_tag = HV_TLB_INVALID;
        if ((cpu->sctlr_el1 & 1) && w->block_size > (1ull << HV_TLB_PAGE_BITS) && cpu->pc_state) {
            if (w->block_size <= (1ull << 21)) {
                uint32_t h = hv_large_2m_bit(page_va);
                __atomic_or_fetch(&cpu->pc_state->large_2m_bloom[h >> 6], 1ull << (h & 63), __ATOMIC_RELAXED);
            } else {
                uint32_t h = hv_large_big_bit(page_va);
                __atomic_or_fetch(&cpu->pc_state->large_big_bloom[h >> 6], 1ull << (h & 63), __ATOMIC_RELAXED);
            }
        }
        return;
    }
    if (page_pa < ram->pa || page_pa + PAGE_MASK + 1 - ram->pa > ram->size) return;""",
    )
    patch_file(
        mmu_c,
        "if (!ram || !p)",
        """    const uint32_t *p = hv_phys_ptr(cpu->m, w.pa, 4);
    if (!p) {
        hv_raise_abort(cpu, 1, va, HV_FSC_EXTERNAL, 0, 0, va);
        return NULL;
    }
    HvRam *ram = hv_ram_lookup(cpu->m, w.pa);""",
        """    HvRam *ram = hv_ram_lookup(cpu->m, w.pa);
    const uint32_t *p = ram ? hv_phys_ptr(cpu->m, w.pa, 4) : NULL;
    if (!ram || !p) {
        hv_raise_abort(cpu, 1, va, HV_FSC_EXTERNAL, 0, 0, va);
        return NULL;
    }""",
    )

    memop_c = upstream / "core/memop.c"
    patch_file(
        memop_c,
        "if (*host && ram)",
        """    *host = hv_phys_ptr(cpu->m, pa, bytes);
    if (*host) {
        /* Same rule as other writes: drop translations made from this page. */
        uint64_t pg = (pa - ram->pa) >> HV_TLB_PAGE_BITS;
        if (ram->code_pages[pg]) hv_invalidate_code(cpu->m, pa);
    }""",
        """    *host = hv_phys_ptr(cpu->m, pa, bytes);
    if (*host && ram) {
        /* Same rule as other writes: drop translations made from this page. */
        uint64_t pg = (pa - ram->pa) >> HV_TLB_PAGE_BITS;
        if (ram->code_pages[pg]) hv_invalidate_code(cpu->m, pa);
    } else if (*host && !ram) {
        uint32_t hflags = 0u;
        if (henge_hostmem_lookup_inline(&cpu->m->hostmem, pa, bytes, NULL, &hflags) &&
            (hflags & HENGE_HOSTMEM_F_READONLY)) {
            *host = NULL;
        }
    }""",
    )

    net_slirp_h = upstream / "host/net_slirp.h"
    patch_file(
        net_slirp_h,
        "hv_net_detach",
        "int hv_net_attach(HvMachine *m, HvVirtioNet *n);",
        """int hv_net_attach(HvMachine *m, HvVirtioNet *n);
void hv_net_detach(void);""",
    )

    net_slirp_c = upstream / "host/net_slirp.c"
    patch_file(
        net_slirp_c,
        "net_started;",
        "static int wake_pipe[2];",
        """static int wake_pipe[2] = {-1, -1};
static int net_stop;
static pthread_t net_tid;
static int net_started;""",
    )
    patch_file(
        net_slirp_c,
        "!__atomic_load_n(&net_stop, __ATOMIC_ACQUIRE)",
        """static void *net_thread(void *unused) {
    (void)unused;
    for (;;) {""",
        """static void *net_thread(void *unused) {
    (void)unused;
    while (!__atomic_load_n(&net_stop, __ATOMIC_ACQUIRE)) {""",
    )
    patch_file(
        net_slirp_c,
        "void hv_net_detach(void)",
        """int hv_net_attach(HvMachine *m, HvVirtioNet *n) {
    machine = m;
    pthread_mutex_init(&to_guest.mu, NULL);
    pthread_mutex_init(&to_host.mu, NULL);
    if (pipe(wake_pipe) != 0) return -1;""",
        """void hv_net_detach(void) {
    if (!net_started) return;
    __atomic_store_n(&net_stop, 1, __ATOMIC_RELEASE);
    if (wake_pipe[1] >= 0) {
        char c = 0;
        (void)!write(wake_pipe[1], &c, 1);
    }
    pthread_join(net_tid, NULL);
    net_started = 0;
    if (net) {
        net->transmit = NULL;
        net = NULL;
    }
    machine = NULL;
    if (wake_pipe[0] >= 0) { close(wake_pipe[0]); wake_pipe[0] = -1; }
    if (wake_pipe[1] >= 0) { close(wake_pipe[1]); wake_pipe[1] = -1; }
    pthread_mutex_lock(&to_guest.mu);
    while (to_guest.head != to_guest.tail) {
        Frame f = to_guest.f[to_guest.head++ % QUEUE];
        free(f.data);
    }
    to_guest.head = to_guest.tail = 0;
    pthread_mutex_unlock(&to_guest.mu);
    pthread_mutex_lock(&to_host.mu);
    while (to_host.head != to_host.tail) {
        Frame f = to_host.f[to_host.head++ % QUEUE];
        free(f.data);
    }
    to_host.head = to_host.tail = 0;
    pthread_mutex_unlock(&to_host.mu);
    if (slirp) {
        slirp_cleanup(slirp);
        slirp = NULL;
    }
    memset(timers, 0, sizeof timers);
    pthread_mutex_lock(&fwd_mu);
    npending_fwds = 0;
    nactive_fwds = 0;
    pthread_mutex_unlock(&fwd_mu);
}

int hv_net_attach(HvMachine *m, HvVirtioNet *n) {
    hv_net_detach();
    __atomic_store_n(&net_stop, 0, __ATOMIC_RELEASE);
    to_guest.head = to_guest.tail = 0;
    to_host.head = to_host.tail = 0;
    memset(timers, 0, sizeof timers);
    machine = m;
    pthread_mutex_init(&to_guest.mu, NULL);
    pthread_mutex_init(&to_host.mu, NULL);
    if (pipe(wake_pipe) != 0) return -1;""",
    )
    patch_file(
        net_slirp_c,
        "net_started = 1;",
        """    pthread_t t;
    pthread_create(&t, NULL, net_thread, NULL);
    return 0;""",
        """    if (pthread_create(&net_tid, NULL, net_thread, NULL) == 0) {
        net_started = 1;
    } else {
        net_started = 0;
        return -1;
    }
    return 0;""",
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
