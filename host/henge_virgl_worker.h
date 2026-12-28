/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef HENGE_VIRGL_WORKER_H
#define HENGE_VIRGL_WORKER_H

#include "henge_virtio_gpu.h"
#include "henge_gpu_surface.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* VirtIO-GPU header flags (VIRTIO_GPU_FLAG_FENCE / INFO_RING_IDX). */
#define HENGE_VIRTIO_GPU_FLAG_FENCE         (1U << 0)
#define HENGE_VIRTIO_GPU_FLAG_INFO_RING_IDX (1U << 1)

/*
 * Completion callback invoked on virgl_thread (NEVER while holding worker->mu)
 * once a command finishes or its GPU fence retires.
 */
typedef void (*HengeVirglCompleteFn)(void *opaque,
                                     void *cmd_tag,
                                     uint64_t generation,
                                     const uint8_t *resp_bytes,
                                     size_t resp_len);

/*
 * Display/cursor notification callback invoked on virgl_thread after
 * SET_SCANOUT, SET_SCANOUT_BLOB, RESOURCE_FLUSH, or cursorq updates complete.
 */
typedef void (*HengeVirglDisplayEventFn)(void *opaque,
                                         uint32_t scanout_id,
                                         bool is_cursor,
                                         bool force_full);

/*
 * Host-visible blob SHM mapping callbacks invoked on virgl_thread:
 *   on_hostmem_map   -> inserts (res_id, shm_offset, size, host_ptr) into HvMachine Sparse Blob Table.
 *   on_hostmem_unmap -> removes slot AND executes 3-step cross-vCPU TLB shootdown BEFORE returning.
 */
typedef int (*HengeVirglHostMemMapFn)(void *opaque,
                                      uint32_t resource_id,
                                      uint64_t shm_offset,
                                      uint64_t size,
                                      void *host_ptr,
                                      uint32_t flags,
                                      uint64_t generation);
typedef int (*HengeVirglHostMemUnmapFn)(void *opaque, uint32_t resource_id);

typedef struct {
    HengeVirtioGpuDevice    *gpu;
    bool                     enable_virgl;
    bool                     enable_venus;
    bool                     defer_fences_for_test; /* Unit test hook: hold fences until signal_fence() */
    uint32_t                 vram_mib;
    void                    *callback_opaque;
    HengeVirglCompleteFn     on_complete;
    HengeVirglDisplayEventFn on_display_event;
    HengeVirglHostMemMapFn   on_hostmem_map;
    HengeVirglHostMemUnmapFn on_hostmem_unmap;
} HengeVirglWorkerConfig;

typedef struct {
    uint32_t                    queue_index;  /* 0 = ctrlq, 1 = cursorq */
    uint32_t                    cmd_type;
    uint32_t                    flags;
    uint64_t                    fence_id;
    uint32_t                    ctx_id;
    uint8_t                     ring_idx;
    uint64_t                    generation;
    void                       *cmd_tag;      /* Opaque caller handle (e.g. HvVirtqElem*) */
    const uint8_t              *payload;      /* Request bytes AFTER 24-byte virtio_gpu_ctrl_hdr */
    size_t                      payload_len;
    const HengeGpuBackingEntry *backing;      /* Optional resolved scatter-gather entries */
    uint32_t                    backing_count;
} HengeVirglCommand;

typedef struct {
    uint64_t cmds_enqueued;
    uint64_t cmds_completed;
    uint64_t fences_retired;
    uint64_t resets_processed;
    uint64_t flushes_3d;
    uint32_t pending_queue_depth;
    uint32_t pending_fence_count;
    bool     virgl_initialized;
} HengeVirglWorkerStats;

typedef struct HengeVirglWorker HengeVirglWorker;

/*
 * Spawn the dedicated virgl_thread decoupled from guest vCPU MMIO traps.
 * Initializes virglrenderer (when compiled in and cfg->enable_virgl is true)
 * strictly on virgl_thread before returning.
 */
HengeVirglWorker *henge_virgl_worker_create(const HengeVirglWorkerConfig *cfg);

/* Stop virgl_thread, release pending commands, tear down virglrenderer, and free worker. */
void henge_virgl_worker_destroy(HengeVirglWorker *worker);

/* Returns true if libvirglrenderer initialized successfully on virgl_thread. */
bool henge_virgl_worker_is_virgl_active(const HengeVirglWorker *worker);

/* Returns true if in-process Venus Vulkan capset is initialized and active. */
bool henge_virgl_worker_is_venus_active(const HengeVirglWorker *worker);

/* Returns true if the linked virglrenderer runtime supports VirtIO-GPU 1.2 blobs & context_init. */
bool henge_virgl_worker_supports_blobs(const HengeVirglWorker *worker);

/* Returns advertised capset count (3 for VirGL+Venus, 2 for VirGL, 1 for Venus-only, 0 otherwise). */
uint32_t henge_virgl_worker_num_capsets(const HengeVirglWorker *worker);

/* Retire pending fences matching either the global timeline or a specific (ctx_id, ring_idx) ring. */
void henge_virgl_worker_signal_fence(HengeVirglWorker *worker,
                                     bool per_context,
                                     uint32_t ctx_id,
                                     uint8_t ring_idx,
                                     uint64_t fence_id);

/*
 * Non-blocking enqueue from guest vCPU trap (vgpu_notify). Copies payload and
 * backing arrays so the vCPU can return immediately without stalling on GPU/shader work.
 * Returns 0 on success, -1 on error (caller retains ownership of cmd->cmd_tag on error).
 */
int henge_virgl_worker_enqueue(HengeVirglWorker *worker, const HengeVirglCommand *cmd);

/*
 * Non-blocking generation advance called from vgpu_reset() BEFORE resetting core GPU state.
 * Immediately invalidates any queued older-generation commands without yet triggering
 * virgl_renderer_reset() so the caller can detach display pointers first.
 */
void henge_virgl_worker_advance_generation(HengeVirglWorker *worker, uint64_t new_generation);

/*
 * Non-blocking reset barrier enqueued from vgpu_reset() under hv_dev_lock().
 * Drops stale pending fences older than new_generation and resets virglrenderer state.
 */
int henge_virgl_worker_enqueue_reset(HengeVirglWorker *worker, uint64_t new_generation);

/*
 * Synchronously drain all queued commands and in-flight GPU work (up to timeout_ms).
 * Must NOT be called while holding hv_dev_lock() or hengelinux_render_lock().
 */
int henge_virgl_worker_drain(HengeVirglWorker *worker, uint32_t timeout_ms);

/* Query lock-protected worker telemetry counters. */
void henge_virgl_worker_get_stats(const HengeVirglWorker *worker,
                                  HengeVirglWorkerStats *out_stats);

/* Query the latest published zero-copy IOSurface swapchain slot for a scanout. */
int henge_virgl_worker_get_front_surface(const HengeVirglWorker *worker,
                                         uint32_t scanout_id,
                                         HengeGpuSwapchainSlot *out_slot);

/* Purge idle GPU shader/texture pools on iOS didReceiveMemoryWarning or critical thermal state. */
int henge_virgl_worker_notify_memory_pressure(HengeVirglWorker *worker);

/*
 * Sanitize a VirGL 3D command stream in-place for GLES 3.0 hosts that lack
 * EXT_texture_border_clamp or EXT_texture_mirror_clamp_to_edge, remapping
 * unsupported PIPE_TEX_WRAP_* modes in VIRGL_OBJECT_SAMPLER_STATE to
 * PIPE_TEX_WRAP_CLAMP_TO_EDGE before virgl_renderer_submit_cmd().
 * Returns the number of sampler state packets rewritten.
 */
uint32_t henge_virgl_sanitize_cmd_stream(uint32_t *cmds,
                                         size_t ndw,
                                         bool allow_border_clamp,
                                         bool allow_mirror_clamp);

/*
 * Sanitize VirGL v1/v2 capability blobs for ANGLE Metal ES 3.0 hosts by zeroing
 * virgl_caps_v1.max_dual_source_render_targets (dword 69, byte offset 276) so
 * Mesa virgl does not emit GL_EXT_blend_func_extended dual-source draws that
 * ANGLE ES 3.0 rejects with GL_INVALID_OPERATION (1282).
 * Returns true if the capset blob was modified.
 */
bool henge_virgl_sanitize_caps(void *caps_buf, size_t caps_len);

/*
 * Defense-in-depth: rewrite any dual-source PIPE_BLENDFACTOR_*SRC1_* factors in
 * VIRGL_OBJECT_BLEND packets to their single-source equivalents before submit.
 * Returns the number of blend state packets rewritten.
 */
uint32_t henge_virgl_sanitize_blend_stream(uint32_t *cmds, size_t ndw);

/*
 * Process-wide active worker registration so MetalLifecycleGuard's willResignActive
 * observer can synchronously drain ANGLE/VirGL queues before iOS revokes GPU access.
 */
void henge_virgl_register_active_worker(HengeVirglWorker *worker);
void henge_virgl_unregister_active_worker(HengeVirglWorker *worker);
void henge_virgl_drain_active_worker(uint32_t timeout_ms);
void henge_virgl_notify_active_memory_pressure(void);
bool henge_virgl_active_worker_is_venus_active(void);

typedef enum {
    HENGE_VK_ICD_AUTO        = 0, /* Prefer KosmicKrisp on iOS 26+ Apple7+, else MoltenVK */
    HENGE_VK_ICD_MOLTENVK    = 1, /* Force MoltenVK.framework (Metal 3) */
    HENGE_VK_ICD_KOSMICKRISP = 2  /* Prefer KosmicKrisp.framework (Metal 4, iOS 26+ Apple7+) */
} HengeVulkanIcdPref;

typedef enum {
    HENGE_VK_ICD_ACTIVE_NONE        = 0,
    HENGE_VK_ICD_ACTIVE_MOLTENVK    = 1,
    HENGE_VK_ICD_ACTIVE_KOSMICKRISP = 2
} HengeVulkanActiveIcd;

/*
 * Multi-threaded Venus Vulkan lifecycle submission gate, VRAM budget control & dual-ICD dispatch:
 *   - On UIApplication.willResignActiveNotification, henge_venus_gate_pause() blocks
 *     all new vkQueueSubmit / vkQueueSubmit2 / vkQueuePresentKHR calls across Venus
 *     ring threads and drains active host VkDevices via vkDeviceWaitIdle().
 *   - On didBecomeActiveNotification, henge_venus_gate_resume() wakes blocked threads.
 */
void henge_venus_gate_pause(uint32_t timeout_ms);
void henge_venus_gate_resume(void);
bool henge_venus_gate_is_paused(void);
void henge_venus_gate_begin_submit(void);
void henge_venus_gate_end_submit(void);
uint32_t henge_venus_tracked_device_count(void);
uint32_t henge_venus_tracked_instance_count(void);
uint32_t henge_venus_clear_orphaned_devices(void);
uint32_t henge_venus_reclaim_orphaned_handles(uint32_t *out_devices, uint32_t *out_instances);
void henge_venus_set_vram_cap_bytes(uint64_t vram_cap_bytes);
uint64_t henge_venus_get_vram_cap_bytes(void);
void henge_venus_set_host_kosmickrisp_capable(bool capable);
bool henge_venus_is_host_kosmickrisp_capable(void);
void henge_venus_set_icd_preference(HengeVulkanIcdPref pref);
HengeVulkanIcdPref henge_venus_get_icd_preference(void);
HengeVulkanActiveIcd henge_venus_select_icd(HengeVulkanIcdPref pref,
                                            bool host_supports_kosmickrisp,
                                            bool has_kosmickrisp_fw,
                                            bool has_moltenvk_fw);
HengeVulkanActiveIcd henge_venus_prepare_active_icd(void);
HengeVulkanActiveIcd henge_venus_active_icd(void);
const char *henge_venus_active_icd_name(void);
bool henge_venus_has_moltenvk_runtime(void);
bool henge_venus_has_kosmickrisp_runtime(void);
bool henge_venus_has_vulkan_runtime(void);
void henge_venus_set_synthetic_ext_mem_fd(bool enabled);
bool henge_venus_is_synthetic_ext_mem_fd(void);
uint32_t henge_venus_filter_device_extensions(const char *const *in_exts,
                                              uint32_t in_count,
                                              bool strip_ext_mem_fd,
                                              const char **out_exts,
                                              uint32_t out_cap);
void (*henge_venus_get_instance_proc_addr(void *instance, const char *pName))(void);

#ifdef __cplusplus
}
#endif

#endif /* HENGE_VIRGL_WORKER_H */
