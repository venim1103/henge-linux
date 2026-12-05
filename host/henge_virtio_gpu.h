/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef HENGE_VIRTIO_GPU_H
#define HENGE_VIRTIO_GPU_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* VirtIO-GPU PCI device identifiers (QEMU / mainline Linux virtio_gpu). */
#define HENGE_VIRTIO_PCI_VENDOR_ID 0x1AF4U
#define HENGE_VIRTIO_GPU_DEVICE_ID 0x1050U

/* VirGL / Venus capset identifiers negotiated with Mesa. */
#define HENGE_VIRTIO_GPU_CAPSET_VIRGL  1U
#define HENGE_VIRTIO_GPU_CAPSET_VIRGL2 2U
#define HENGE_VIRTIO_GPU_CAPSET_VENUS  4U

/* VirtIO-GPU 1.0 / 1.2 device feature bits (virtio_gpu.h). */
#define HENGE_VIRTIO_GPU_F_VIRGL         (1ULL << 0)
#define HENGE_VIRTIO_GPU_F_EDID          (1ULL << 1)
#define HENGE_VIRTIO_GPU_F_RESOURCE_UUID (1ULL << 2)
#define HENGE_VIRTIO_GPU_F_RESOURCE_BLOB (1ULL << 3)
#define HENGE_VIRTIO_GPU_F_CONTEXT_INIT  (1ULL << 4)

/* VirtIO-GPU 1.2 shared memory region ID & blob storage/cache constants. */
#define HENGE_VIRTIO_GPU_SHM_ID_HOST_VISIBLE     1U
#define HENGE_VIRTIO_GPU_BLOB_MEM_GUEST          0x0001U
#define HENGE_VIRTIO_GPU_BLOB_MEM_HOST3D         0x0002U
#define HENGE_VIRTIO_GPU_BLOB_MEM_HOST3D_GUEST   0x0003U
#define HENGE_VIRTIO_GPU_BLOB_FLAG_USE_MAPPABLE  (1U << 0)
#define HENGE_VIRTIO_GPU_BLOB_FLAG_USE_SHAREABLE (1U << 1)
#define HENGE_VIRTIO_GPU_BLOB_FLAG_USE_CROSS_DEV (1U << 2)
#define HENGE_VIRTIO_GPU_MAP_CACHE_NONE          0x00U
#define HENGE_VIRTIO_GPU_MAP_CACHE_CACHED        0x01U
#define HENGE_VIRTIO_GPU_MAP_CACHE_UNCACHED      0x02U
#define HENGE_VIRTIO_GPU_MAP_CACHE_WC            0x03U

#define HENGE_VIRTIO_GPU_MAX_SCANOUTS  2U
#define HENGE_VIRTIO_GPU_MAX_CONTEXTS  32U
#define HENGE_VIRTIO_GPU_MAX_RESOURCES 4096U
#define HENGE_HOSTMEM_MAX_SLOTS        4096U
#define HENGE_HOSTMEM_F_READONLY       (1U << 0)

/* VirtIO-GPU 2D pixel formats (virtio_gpu_formats). */
#define HENGE_VIRTIO_GPU_FORMAT_B8G8R8A8_UNORM 1U
#define HENGE_VIRTIO_GPU_FORMAT_B8G8R8X8_UNORM 2U
#define HENGE_VIRTIO_GPU_FORMAT_A8R8G8B8_UNORM 3U
#define HENGE_VIRTIO_GPU_FORMAT_X8R8G8B8_UNORM 4U
#define HENGE_VIRTIO_GPU_FORMAT_R8G8B8A8_UNORM 67U
#define HENGE_VIRTIO_GPU_FORMAT_X8B8G8R8_UNORM 68U
#define HENGE_VIRTIO_GPU_FORMAT_A8B8G8R8_UNORM 121U
#define HENGE_VIRTIO_GPU_FORMAT_R8G8B8X8_UNORM 134U

/* Scatter-gather guest backing segment for 2D/3D VirtIO-GPU resources. */
typedef struct {
    const uint8_t *host_ptr;
    uint64_t       guest_addr;
    uint32_t       length;
    uint32_t       reserved;
} HengeGpuBackingEntry;

/* VirtIO-GPU control queue command types. */
typedef enum {
    HENGE_VIRTIO_GPU_CMD_GET_DISPLAY_INFO        = 0x0100U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_2D      = 0x0101U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_UNREF          = 0x0102U,
    HENGE_VIRTIO_GPU_CMD_SET_SCANOUT             = 0x0103U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_FLUSH          = 0x0104U,
    HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_2D     = 0x0105U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_ATTACH_BACKING = 0x0106U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_DETACH_BACKING = 0x0107U,
    HENGE_VIRTIO_GPU_CMD_GET_CAPSET_INFO         = 0x0108U,
    HENGE_VIRTIO_GPU_CMD_GET_CAPSET              = 0x0109U,
    HENGE_VIRTIO_GPU_CMD_GET_EDID                = 0x010AU,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_ASSIGN_UUID    = 0x010BU,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_BLOB    = 0x010CU,
    HENGE_VIRTIO_GPU_CMD_SET_SCANOUT_BLOB        = 0x010DU,
    HENGE_VIRTIO_GPU_CMD_CTX_CREATE              = 0x0200U,
    HENGE_VIRTIO_GPU_CMD_CTX_DESTROY             = 0x0201U,
    HENGE_VIRTIO_GPU_CMD_CTX_ATTACH_RESOURCE     = 0x0202U,
    HENGE_VIRTIO_GPU_CMD_CTX_DETACH_RESOURCE     = 0x0203U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_CREATE_3D      = 0x0204U,
    HENGE_VIRTIO_GPU_CMD_TRANSFER_TO_HOST_3D     = 0x0205U,
    HENGE_VIRTIO_GPU_CMD_TRANSFER_FROM_HOST_3D   = 0x0206U,
    HENGE_VIRTIO_GPU_CMD_SUBMIT_3D               = 0x0207U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_MAP_BLOB       = 0x0208U,
    HENGE_VIRTIO_GPU_CMD_RESOURCE_UNMAP_BLOB     = 0x0209U,
    HENGE_VIRTIO_GPU_CMD_UPDATE_CURSOR           = 0x0300U,
    HENGE_VIRTIO_GPU_CMD_MOVE_CURSOR             = 0x0301U
} HengeVirtioGpuCmdType;

/* VirtIO-GPU control queue response status codes. */
typedef enum {
    HENGE_VIRTIO_GPU_RESP_OK_NODATA            = 0x1100U,
    HENGE_VIRTIO_GPU_RESP_OK_DISPLAY_INFO      = 0x1101U,
    HENGE_VIRTIO_GPU_RESP_OK_CAPSET_INFO       = 0x1102U,
    HENGE_VIRTIO_GPU_RESP_OK_CAPSET            = 0x1103U,
    HENGE_VIRTIO_GPU_RESP_OK_EDID              = 0x1104U,
    HENGE_VIRTIO_GPU_RESP_OK_RESOURCE_UUID     = 0x1105U,
    HENGE_VIRTIO_GPU_RESP_OK_MAP_INFO          = 0x1106U,
    HENGE_VIRTIO_GPU_RESP_ERR_UNSPEC           = 0x1200U,
    HENGE_VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY    = 0x1201U,
    HENGE_VIRTIO_GPU_RESP_ERR_INVALID_SCANOUT  = 0x1202U,
    HENGE_VIRTIO_GPU_RESP_ERR_INVALID_RESOURCE = 0x1203U,
    HENGE_VIRTIO_GPU_RESP_ERR_INVALID_CONTEXT  = 0x1204U,
    HENGE_VIRTIO_GPU_RESP_ERR_INVALID_PARAM    = 0x1205U
} HengeVirtioGpuRespType;

typedef enum {
    HENGE_GPU_BACKEND_GOP_2D    = 0, /* 2D UEFI GOP BGRA8 framebuffer -> CAMetalLayer */
    HENGE_GPU_BACKEND_VIRGL_3D  = 1, /* 3D virtio-gpu-gl-pci -> virglrenderer -> ANGLE -> Metal */
    HENGE_GPU_BACKEND_VENUS_VK  = 2, /* 3D virtio-gpu Venus -> MoltenVK/KosmicKrisp -> Metal */
    HENGE_GPU_BACKEND_HYBRID_3D = 3  /* Dual-context VirGL + Venus (F_CONTEXT_INIT) */
} HengeGpuBackendMode;

typedef struct {
    HengeGpuBackendMode mode;
    uint16_t pci_vendor_id;
    uint16_t pci_device_id;
    uint32_t max_scanouts;
    uint32_t num_capsets;
    uint32_t capset_mask;
    uint32_t vram_mib;
    bool     angle_metal_enabled;
} HengeVirtioGpuConfig;

typedef struct HengeVirtioGpuDevice HengeVirtioGpuDevice;

/* Initialize and validate a VirtIO-GPU backend configuration for Arch Linux. */
int henge_virtio_gpu_init_config(HengeGpuBackendMode mode,
                                 uint32_t vram_mib,
                                 HengeVirtioGpuConfig *out_cfg);

/* Return true if the configured GPU exposes VirGL 3D capsets for Wayland compositors. */
bool henge_virtio_gpu_supports_virgl(const HengeVirtioGpuConfig *cfg);

/* Return true if native libvirglrenderer headers/runtime are linked into this build. */
bool henge_virtio_gpu_has_virglrenderer(void);

/* Allocate, reset, and tear down a VirtIO-GPU 1.0 control-queue device instance. */
HengeVirtioGpuDevice *henge_virtio_gpu_create(const HengeVirtioGpuConfig *cfg);
void henge_virtio_gpu_reset(HengeVirtioGpuDevice *dev);
void henge_virtio_gpu_destroy(HengeVirtioGpuDevice *dev);

/* Query negotiated VirtIO-GPU feature bits and live state counters. */
int henge_virtio_gpu_get_config(const HengeVirtioGpuDevice *dev, HengeVirtioGpuConfig *out_cfg);
uint64_t henge_virtio_gpu_feature_bits(const HengeVirtioGpuDevice *dev);
uint32_t henge_virtio_gpu_scanout_resource(const HengeVirtioGpuDevice *dev, uint32_t scanout_id);
uint64_t henge_virtio_gpu_flush_count(const HengeVirtioGpuDevice *dev);
uint32_t henge_virtio_gpu_active_contexts(const HengeVirtioGpuDevice *dev);
uint32_t henge_virtio_gpu_active_resources(const HengeVirtioGpuDevice *dev);
uint32_t henge_virtio_gpu_context_attached_resources(const HengeVirtioGpuDevice *dev, uint32_t ctx_id);
uint64_t henge_virtio_gpu_vram_used_bytes(const HengeVirtioGpuDevice *dev);

/* Update preferred EDID refresh rate (30, 60, or 120 Hz) for a scanout. */
int henge_virtio_gpu_set_refresh_hz(HengeVirtioGpuDevice *dev,
                                    uint32_t scanout_id,
                                    uint32_t refresh_hz);

/* Accumulated dirty rectangle for event-driven Metal partial texture uploads. */
typedef struct {
    bool     valid;
    bool     full;
    uint32_t x;
    uint32_t y;
    uint32_t width;
    uint32_t height;
} HengeGpuDirtyRect;

/* Hardware cursor overlay state exported directly to the Metal presenter (zero CPU compositing). */
typedef struct {
    bool           visible;
    uint32_t       resource_id;
    const uint8_t *pixels;
    uint32_t       width;
    uint32_t       height;
    uint32_t       stride;
    int32_t        x;
    int32_t        y;
    int32_t        hot_x;
    int32_t        hot_y;
    uint64_t       texture_gen;
    uint64_t       position_gen;
} HengeGpuCursorState;

/* Update host display geometry for primary (0) or USB-C external (1) scanout. */
int henge_virtio_gpu_set_display_mode(HengeVirtioGpuDevice *dev,
                                      uint32_t scanout_id,
                                      uint32_t width,
                                      uint32_t height,
                                      bool enabled);

/* Query current display geometry for a scanout. */
int henge_virtio_gpu_get_display_info(const HengeVirtioGpuDevice *dev,
                                      uint32_t scanout_id,
                                      uint32_t *out_width,
                                      uint32_t *out_height,
                                      bool *out_enabled);

/* Synthesize a valid 128-byte VESA EDID 1.4 block for a scanout. */
int henge_virtio_gpu_get_edid(const HengeVirtioGpuDevice *dev,
                              uint32_t scanout_id,
                              uint8_t out_edid[128]);

/* Attach a guest scatter-gather backing table to a 2D/3D resource. */
int henge_virtio_gpu_attach_backing(HengeVirtioGpuDevice *dev,
                                    uint32_t resource_id,
                                    const HengeGpuBackingEntry *entries,
                                    uint32_t entry_count);

/* Blit a dirty rectangle from guest backing pages into the host BGRA8/BGRX8 resource buffer. */
int henge_virtio_gpu_transfer_to_host_2d(HengeVirtioGpuDevice *dev,
                                         uint32_t resource_id,
                                         uint32_t x,
                                         uint32_t y,
                                         uint32_t width,
                                         uint32_t height,
                                         uint64_t offset);

/* Update or move the 2D hardware cursor overlay for a scanout (cursorq). */
int henge_virtio_gpu_update_cursor(HengeVirtioGpuDevice *dev,
                                   uint32_t scanout_id,
                                   uint32_t resource_id,
                                   uint32_t x,
                                   uint32_t y,
                                   uint32_t hot_x,
                                   uint32_t hot_y,
                                   bool move_only);

/* Configure a scanout's active resource and source sub-rectangle (x, y, width, height). */
HengeVirtioGpuRespType henge_virtio_gpu_set_scanout_rect(HengeVirtioGpuDevice *dev,
                                                         uint32_t scanout_id,
                                                         uint32_t resource_id,
                                                         uint32_t x,
                                                         uint32_t y,
                                                         uint32_t width,
                                                         uint32_t height);

/* Query the active scanout's clamped source sub-rectangle within its bound resource. */
int henge_virtio_gpu_get_scanout_rect(const HengeVirtioGpuDevice *dev,
                                      uint32_t scanout_id,
                                      uint32_t *out_x,
                                      uint32_t *out_y,
                                      uint32_t *out_width,
                                      uint32_t *out_height);

/* Snapshot the active scanout's raw host BGRA8 pixel buffer pointer and geometry. */
int henge_virtio_gpu_get_scanout_frame(const HengeVirtioGpuDevice *dev,
                                       uint32_t scanout_id,
                                       const uint8_t **out_pixels,
                                       uint32_t *out_width,
                                       uint32_t *out_height,
                                       uint32_t *out_stride);

/* Atomically consume and clear accumulated dirty bounds for a scanout's active resource. */
int henge_virtio_gpu_consume_scanout_dirty(HengeVirtioGpuDevice *dev,
                                           uint32_t scanout_id,
                                           HengeGpuDirtyRect *out_dirty);

/* Snapshot hardware cursor overlay state for native Metal quad compositing. */
int henge_virtio_gpu_get_cursor_state(const HengeVirtioGpuDevice *dev,
                                      uint32_t scanout_id,
                                      HengeGpuCursorState *out_cursor);

/* Dispatch a VirtIO-GPU 2D/3D control queue command and return its response code. */
HengeVirtioGpuRespType henge_virtio_gpu_process_ctrl(HengeVirtioGpuDevice *dev,
                                                     uint32_t cmd_type,
                                                     uint32_t ctx_id,
                                                     uint32_t resource_id,
                                                     uint32_t scanout_id,
                                                     uint32_t width,
                                                     uint32_t height,
                                                     uint32_t format,
                                                     const void *payload,
                                                     size_t payload_len);

/*
 * Background VM state serialization (tctiSH-inspired Jetsam-safe snapshot):
 * atomically writes and verifies a checksummed state header + payload so iOS
 * background transitions can persist VM configuration and display/timer metadata.
 */
typedef struct {
    uint32_t version;
    uint32_t ram_mib;
    uint32_t cpu_count;
    uint32_t gpu_mode;
    uint32_t scanout0_res_id;
    uint32_t reserved;
    uint64_t suspend_counter_offset;
    uint64_t gpu_flush_count;
    uint64_t payload_bytes;
    uint64_t payload_fnv1a64;
} HengeVmSnapshotInfo;

int henge_vm_snapshot_write(const char *path,
                            const HengeVmSnapshotInfo *info,
                            const void *payload,
                            size_t payload_len);

int henge_vm_snapshot_read(const char *path,
                           HengeVmSnapshotInfo *out_info,
                           void *payload_buf,
                           size_t payload_cap);

/* VirtIO-GPU 1.2+ multi-context, UUID, and host-visible blob resource APIs. */
HengeVirtioGpuRespType henge_virtio_gpu_ctx_create(HengeVirtioGpuDevice *dev,
                                                   uint32_t ctx_id,
                                                   uint32_t context_init);
uint32_t henge_virtio_gpu_context_capset(const HengeVirtioGpuDevice *dev, uint32_t ctx_id);
HengeVirtioGpuRespType henge_virtio_gpu_create_blob(HengeVirtioGpuDevice *dev,
                                                    uint32_t ctx_id,
                                                    uint32_t resource_id,
                                                    uint32_t blob_mem,
                                                    uint32_t blob_flags,
                                                    uint64_t blob_id,
                                                    uint64_t size);
HengeVirtioGpuRespType henge_virtio_gpu_assign_uuid(HengeVirtioGpuDevice *dev,
                                                    uint32_t resource_id,
                                                    uint8_t out_uuid[16]);
HengeVirtioGpuRespType henge_virtio_gpu_map_blob(HengeVirtioGpuDevice *dev,
                                                 uint32_t resource_id,
                                                 uint64_t offset,
                                                 uint32_t *out_map_info);
HengeVirtioGpuRespType henge_virtio_gpu_unmap_blob(HengeVirtioGpuDevice *dev,
                                                   uint32_t resource_id);
int henge_virtio_gpu_set_blob_host_ptr(HengeVirtioGpuDevice *dev,
                                       uint32_t resource_id,
                                       void *host_ptr,
                                       uint64_t size);
bool henge_virtio_gpu_resource_is_blob(const HengeVirtioGpuDevice *dev,
                                       uint32_t resource_id);
bool henge_virtio_gpu_resource_is_mapped(const HengeVirtioGpuDevice *dev,
                                         uint32_t resource_id,
                                         uint64_t *out_offset,
                                         uint64_t *out_size);
HengeVirtioGpuRespType henge_virtio_gpu_set_scanout_blob(HengeVirtioGpuDevice *dev,
                                                         uint32_t scanout_id,
                                                         uint32_t resource_id,
                                                         uint32_t x,
                                                         uint32_t y,
                                                         uint32_t rect_width,
                                                         uint32_t rect_height,
                                                         uint32_t blob_width,
                                                         uint32_t blob_height,
                                                         uint32_t format,
                                                         uint32_t stride0,
                                                         uint32_t offset0);

/*
 * Zero-VA-Reservation Sparse Hostmem Blob Table for core/mmu.c & core/machine.c:
 * Maps active VirtIO-GPU HOST3D blob slices inside the PCIe SHM BAR directly to
 * host MTLBuffer.contents pointers without reserving contiguous host virtual space.
 * Lookup is wait-free via an atomic seqlock (blob_seq) and -mgeneral-regs-only safe.
 */
typedef struct {
    uint64_t gpa_start;
    uint64_t gpa_end;
    uint8_t *host_ptr;
    uint32_t res_id;
    uint32_t flags;
} HengeHostMemSlot;

typedef struct {
    uint64_t          shm_base;
    uint64_t          shm_size;
    uint64_t          blob_seq;
    uint32_t          count;
    uint32_t          capacity;
    HengeHostMemSlot *slots;
    void             *lock_opaque;
} HengeHostMemTable;

int henge_hostmem_init(HengeHostMemTable *table);
void henge_hostmem_destroy(HengeHostMemTable *table);
void henge_hostmem_set_window(HengeHostMemTable *table, uint64_t shm_base, uint64_t shm_size);
int henge_hostmem_map(HengeHostMemTable *table,
                      uint32_t res_id,
                      uint64_t shm_offset,
                      uint64_t size,
                      uint8_t *host_ptr,
                      uint32_t flags);
int henge_hostmem_unmap(HengeHostMemTable *table, uint32_t res_id);
void henge_hostmem_clear(HengeHostMemTable *table);
uint32_t henge_hostmem_slot_count(const HengeHostMemTable *table);

/* Wait-free, -mgeneral-regs-only safe lookup used by core/mmu.c tlb_fill() & hv_phys_ptr(). */
static inline int henge_hostmem_lookup_inline(const HengeHostMemTable *table,
                                              uint64_t pa,
                                              uint64_t len,
                                              uint8_t **out_host_ptr,
                                              uint32_t *out_flags) {
    if (table == NULL || len == 0ULL) {
        return 0;
    }
    uint64_t base = __atomic_load_n(&table->shm_base, __ATOMIC_ACQUIRE);
    uint64_t win_size = __atomic_load_n(&table->shm_size, __ATOMIC_RELAXED);
    if (win_size == 0ULL || pa < base || pa - base >= win_size || len > win_size - (pa - base)) {
        return 0;
    }
    for (;;) {
        uint64_t s1 = __atomic_load_n(&table->blob_seq, __ATOMIC_ACQUIRE);
        if ((s1 & 1ULL) != 0ULL) {
            continue;
        }
        const HengeHostMemSlot *slots = __atomic_load_n(&table->slots, __ATOMIC_RELAXED);
        uint32_t n = __atomic_load_n(&table->count, __ATOMIC_RELAXED);
        uint8_t *found_ptr = NULL;
        uint32_t found_flags = 0U;
        int hit = 0;
        if (slots != NULL && n > 0U) {
            uint32_t lo = 0U;
            uint32_t hi = n;
            while (lo < hi) {
                uint32_t mid = lo + ((hi - lo) >> 1);
                if (slots[mid].gpa_end <= pa) {
                    lo = mid + 1U;
                } else {
                    hi = mid;
                }
            }
            if (lo < n && pa >= slots[lo].gpa_start && len <= slots[lo].gpa_end - pa) {
                found_ptr = slots[lo].host_ptr + (pa - slots[lo].gpa_start);
                found_flags = slots[lo].flags;
                hit = 1;
            }
        }
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint64_t s2 = __atomic_load_n(&table->blob_seq, __ATOMIC_RELAXED);
        if (s1 == s2) {
            if (hit) {
                if (out_host_ptr != NULL) {
                    *out_host_ptr = found_ptr;
                }
                if (out_flags != NULL) {
                    *out_flags = found_flags;
                }
                return 1;
            }
            return 0;
        }
    }
}

bool henge_virtio_gpu_is_virgl_ready(const HengeVirtioGpuDevice *dev);

#ifdef __cplusplus
}
#endif

#endif /* HENGE_VIRTIO_GPU_H */
