# HengeLinux `v0.4.0`–`v0.5.0` GPU Architecture: Hardware-Accelerated Vulkan 1.3/1.4, Compute & Higher OpenGL on Non-Jailbroken iOS

**Status:** Technical Feasibility Study & Architectural Blueprint (`v0.4.0`–`v0.5.0` Target)  
**Baseline Verified:** `v0.3.1` (`7460a82`) on Apple Silicon iOS (`iPhone 16 Pro` / `A18 Pro`)  
**Target Platforms:** Non-jailbroken **iOS 18.0–27+** (`arm64`, single-screen iPhones/iPads and foldable iPhone Duo)  
**License Compatibility:** `GPL-3.0-or-later` (`MoltenVK` / `SPIRV-Cross` Apache-2.0, `libvirglrenderer` MIT, `Mesa KosmicKrisp` MIT + Khronos/SGI-B-2.0)

---

## Executive Summary

Hardware-accelerated **Vulkan 1.3 / 1.4** and **Vulkan Compute** are technically feasible and architecturally sound for **HengeLinux** (`venim1103/henge-linux`) on non-jailbroken **iOS 18.0–27+** by extending the existing VirtIO-GPU PCIe device (`0x1af4:0x1050`) with **VirtIO-GPU Venus** running **in-process** inside `libvirglrenderer`, backed by a tiered Metal translation layer:

1. **MoltenVK `1.4.2+` (Metal 3)** as the universal shipping baseline across **iOS 18.0–27+** (`v0.4.0` / Phase 4B).
2. **Mesa KosmicKrisp (Metal 4)** as an optional, Khronos-conformant Vulkan 1.4 fast path on **iOS 26.0+** devices with **Apple7 (A14/M1)** or newer GPUs (`v0.4.5`–`v0.5.0` / Phase 4C).

By contrast, pushing the `v0.3.1` **VirGL over ANGLE Metal** backend beyond OpenGL ES 3.0 faces hard structural ceilings in both ANGLE's Metal implementation and VirGL's single-threaded Gallium command model. Reaching **OpenGL ES 3.1+ (compute/SSBOs)** and **Desktop OpenGL 3.3–4.x** requires routing guest OpenGL calls through **guest-side Mesa Zink over Venus**, while retaining **VirGL over ANGLE Metal** as a coexisting fallback context via `VIRTIO_GPU_F_CONTEXT_INIT` for desktop compositors and older Linux distributions.

Two iOS platform constraints — and one decisive architectural advantage unique to HengeLinux — govern this design:

- **iOS Sandbox, Lifecycle & Memory Guardrails:** Non-jailbroken iOS prohibits `fork()`/`execve()` for an out-of-process `virgl_render_server`, Darwin lacks `AF_UNIX` `SOCK_SEQPACKET` sockets and Linux `dma-buf`/`memfd` descriptors, iOS terminates background Metal submissions with permanent `VkDevice` loss (`MTLCommandBufferErrorNotPermitted`), and unentitled SideStore installs operate under an empirical `~3.35 GiB` Jetsam physical footprint ceiling and `~7.38 GiB` usable virtual address space.
- **Apple Silicon Hardware Feature Ceilings:** Apple GPUs lack native hardware `FP64` execution, native geometry shaders, and exposed Vulkan cooperative matrices (`coopmat2`), imposing concrete requirements on OpenGL 4.0+ and ML compute unless targeted lowering strategies (e.g., KosmicKrisp `soft_fp64`, CPU triangle-fan lowering, and disabling `ggml-vulkan` Flash Attention fallback) are applied.
- **Software MMU Zero-Copy Advantage:** Unlike `Hypervisor.framework` VMMs (`libkrun`, UTM/HVF), HengeLinux's user-space **Stage-1 Software MMU (`core/mmu.c`)** can map host `MTLBuffer.contents` pointers directly into a 64-bit PCIe BAR through a **Zero-VA-Reservation Sparse Blob Table**, delivering zero-copy Unified Memory Architecture (UMA) bandwidth while avoiding both SideStore virtual address exhaustion and Apple Silicon's 16 KiB `hv_vm_map` alignment failures for `HOST3D` blobs.

---

## 1. Baseline Diagnosis: Why `v0.3.1` VirGL Over ANGLE Metal Hits an ES 3.0 Ceiling

HengeLinux `v0.3.1` ships a verified hardware-accelerated 3D desktop stack (`libvirglrenderer 1.2.0` → `libepoxy 1.5.10` → Metal-only `ANGLE chromium/7578`) on an `8 MiB`-stack async `virgl_thread` (`host/henge_virgl_worker.c`) presenting through double-buffered `IOSurfaceRef` + `MTLSharedEvent` swapchains (`host/henge_gpu_surface.c`, `devices/fb_metal.m`).

Empirical startup probing (`fecd18f`) on **Apple A18 Pro** (`ANGLE 2.1.1`) recorded:

```text
srgb_ctrl=0  cond_rend=0  tbo=0  rgtc=1  draw_idx=1  dual_src=1  msaa_tex=1  cb_float=1
max_uniform_blocks=12 (lifted to 13 in henge_virgl_sanitize_caps() to restore native ES 3.0)
```

Four architectural barriers block scaling VirGL + ANGLE Metal to Vulkan, GPU compute, or OpenGL 3.1–4.x:

1. **ANGLE Metal ES 3.0 Ceiling:** ANGLE's Metal backend (`DisplayMtl.mm`) tops out at **OpenGL ES 3.0** on iOS GPU Family 4+ (ANGLE's ES 3.1 compute/SSBO/imageLoadStore conformance targets its Vulkan backend, not Metal). Missing `GL_EXT_texture_buffer`, `GL_EXT_sRGB_write_control`, and `GL_NV_conditional_render` prevent guest Mesa `virgl` from exposing clean Desktop OpenGL 3.2/3.3.
2. **Broken ES 3.0 Hardware MSAA Resolve:** Even with `vrend_renderer.c` patched to advertise `MAX_SAMPLES >= 4`, `virglrenderer` allocates guest multisample resources as `GL_TEXTURE_2D_MULTISAMPLE` (which requires host ES 3.1 or Desktop GL 3.2). Independent UTM diagnostics (`utmapp/UTM#8118`) confirm that resolving multisample renderbuffers on ES 3.0 ANGLE Metal produces silent transparent black `(0,0,0,0)` output.
3. **Accumulated ES 3.0 Sanitization Debt:** `v0.3.1` already requires five host-side workarounds (`henge_virgl_sanitize_cmd_stream` sampler wrap rewriting, `henge_virgl_sanitize_caps`/`henge_virgl_sanitize_blend_stream` dual-source blend disabling, `max_uniform_blocks` `12 → 13` lifting, `use_integer()` + integer vertex attribute bitmask patching in `scripts/patch_gpu_deps.py`, and `VIRGL_FORMAT_A8_UNORM` swizzling).
4. **Protocol & Translation Overhead:** VirGL compiles shaders twice (`GLSL → TGSI → GLSL → MSL`) and serializes all guest contexts onto a single host command thread (`virgl_thread`). Layering VirGL over ANGLE-Vulkan + MoltenVK would worsen this into triple shader translation (`GLSL → TGSI → GLSL → SPIR-V → MSL`), retain single-thread serialization, and still fail Chromium's ES 3.0 check due to missing `VK_EXT_provoking_vertex` on stock MoltenVK. Meanwhile, upstream `Leviidev/Henge`'s `pvg_lite.c` (`ParavirtualizedGraphics.framework`) has no mainline Linux kernel driver.

---

## 2. Target Architecture: Dual-Context VirtIO-GPU With In-Process Venus

HengeLinux `v0.4.0` upgrades the VirtIO-GPU PCIe device (`0x1af4:0x1050`) to **VirtIO-GPU 1.2+** (`VIRTIO_GPU_F_CONTEXT_INIT`, `VIRTIO_GPU_F_RESOURCE_BLOB`, `VIRTIO_GPU_F_RESOURCE_UUID`), enabling **concurrent multi-capset contexts**:

```text
┌────────────────────────────────────────────────────────────────────────────────┐
│                        ARM64 Linux Guest (EL1 / EL0)                           │
│                                                                                │
│  ┌──────────────────────┐  ┌─────────────────────┐  ┌───────────────────────┐  │
│  │ Wayland / X11 Apps   │  │ OpenGL 3.3–4.x /    │  │ Native Vulkan 1.3/1.4 │  │
│  │ (labwc, LXQt, ES3.0) │  │ ES 3.1+ Apps        │  │ & Compute (llama.cpp, │  │
│  └──────────┬───────────┘  └──────────┬──────────┘  │ wgpu, Blender, ncnn)  │  │
│             │                         ▼             └───────────┬───────────┘  │
│             │               Mesa Gallium Zink                   │              │
│             │               (GLSL → NIR → SPIR-V)               │              │
│             ▼                         └────────────┬────────────┘              │
│   Mesa gallium-virgl                               ▼                           │
│   (CAPSET VIRGL/VIRGL2)              Mesa Vulkan Venus ICD                     │
│             │                        (libvulkan_virtio.so, CAPSET VENUS = 4)   │
│             └──────────────────────────┬───────────┘                           │
│                                        ▼                                       │
│                   Mainline Linux virtio_gpu.ko (DRM/KMS + Blobs)               │
└───────────────┬──────────────────────────────────────────┬─────────────────────┘
                │ Virtqueues (ctrlq/cursorq, ring_idx)     │ Zero-Copy Load/Store
                │                                          │ (64-bit PCIe BAR 4)
┌───────────────▼──────────────────────────────────────────▼─────────────────────┐
│                     HengeLinux Host Process (Non-Jailbroken iOS)               │
│                                                                                │
│  devices/winvirt.c + host/henge_virtio_gpu.c      core/mmu.c (Stage-1 SW MMU)  │
│  (F_VIRGL | F_EDID | F_RESOURCE_BLOB |            Sparse Blob Table (4096)     │
│   F_CONTEXT_INIT | F_RESOURCE_UUID)               blob_seq seqlock + 3-step    │
│                │                                  vCPU TLB unmap shootdown     │
│                ▼                                               │               │
│  host/henge_virgl_worker.c (In-Process libvirglrenderer 1.2.x+)│               │
│  -Dvenus=true -Drender-server=false -Dvulkan-dload=true        │               │
│     ┌──────────────────────────┐    ┌──────────────────────────▼────────────┐  │
│     │ VirGL Path (virgl_thread)│    │ Venus Path (vkr_renderer, 8 MiB stack)│  │
│     │ libepoxy → ANGLE Metal   │    │ + vkQueueSubmit willResignActive Gate │  │
│     │ (ES 3.0 Fallback)        │    │   ├── MoltenVK.framework (iOS 18–27+) │  │
│     └────────────┬─────────────┘    │   └── KosmicKrisp.framework (iOS 26+) │  │
│                  │                  └──────────────────────────┬────────────┘  │
│                  │ IOSurfaceRef + MTLSharedEvent               │ id<MTLTexture>│
│                  └──────────────────────┬──────────────────────┘ (Zero-Copy)   │
│                                         ▼                                      │
│            host/henge_gpu_surface.c → devices/fb_metal.m → CAMetalLayer        │
│            (Jetsam VRAM Governance, 128 MiB Disk Cache, Thermal Pacing)        │
└────────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 Why In-Process Venus Is Mandatory on iOS

Desktop QEMU and macOS `homebrew-virglrenderer` run Venus in proxy mode (`VIRGL_RENDERER_RENDER_SERVER`), spawning an isolated `virgl_render_server` subprocess over an `AF_UNIX` `SOCK_SEQPACKET` socket. Three Darwin/iOS kernel invariants rule out proxy mode on non-jailbroken devices:

1. **iOS App Sandbox Process Restrictions:** `fork()`, `posix_spawn()`, and `execve()` of helper binaries are prohibited inside non-jailbroken iOS app containers.
2. **No Darwin `SOCK_SEQPACKET`:** `socketpair(AF_UNIX, SOCK_SEQPACKET, ...)` returns `EPROTONOSUPPORT` on Darwin/XNU.
3. **No Linux FD-Passing Primitives:** Darwin lacks `memfd_create()`, `dma-buf` FDs, and `sync_file` FDs (`VK_KHR_external_memory_fd` / `VK_KHR_external_fence_fd`).

Compiling `libvirglrenderer` with **`-Dvenus=true -Drender-server=false -Ddrm=disabled -Dminigbm_allocation=false -Dvulkan-dload=true`** (the model proven on Apple Silicon macOS by `libkrun` and on physical iOS by `oneamendez/crate-ios`) executes `vkr_renderer` directly inside the HengeLinux process with per-context ring worker threads. While in-process execution sacrifices subprocess crash isolation (matching HengeLinux's existing in-process ANGLE Metal runtime), it satisfies every iOS sandbox rule.

### 2.2 Avoiding the `VK_MESA_venus_protocol` Version Trap

Mesa's guest Venus ICD (`libvulkan_virtio.so`) negotiates a compile-time wire protocol (`VK_MESA_venus_protocol`) regenerated from `vulkan.xml` that is **not ABI-stable across Mesa generations**. The older `slp/virglrenderer 0.10.4e` fork (based on March 2023 upstream `0.10.4`) fails protocol negotiation on every guest distro past Mesa ~23.x, aborting `vkCreateInstance` with `VK_ERROR_OUT_OF_HOST_MEMORY` (`libkrun/krunkit#102`).

HengeLinux must therefore build from **upstream `virglrenderer 1.2.x` / `main`** (supporting Mesa `24.2`–`26.x+` and Vulkan 1.4 protocol headers) overlaid with targeted Darwin/Metal interop patches drawn from `utmapp/virglrenderer` (`macos` branch), Joelle van Dyne's QEMU macOS Venus RFC (Dec 2025), and `oneamendez/crate-ios`:

- Add **`Mako`** alongside `PyYAML` in `scripts/build_ios_gpu_deps.sh`'s build venv for Venus protocol code generation.
- Enable `-Dunstable-apis=true` where required by the pinned revision for `write_context_fence` and `VIRGL_RENDERER_NO_VIRGL`.
- Patch `vkr_ring` thread creation in `scripts/patch_gpu_deps.py` to set an explicit **`8 MiB` pthread stack** (`pthread_attr_setstacksize(&attr, 8U << 20)`), preventing iOS's `512 KiB` default secondary-thread stack from overflowing inside `SPIRV-Cross` or Mesa `NIR → MSL` compilation (mirroring commit `08fafcc` for `virgl_thread`).

### 2.3 Tiered Host Vulkan Backend: MoltenVK vs. Mesa KosmicKrisp

After LunarG's Mesa **KosmicKrisp** driver passed Vulkan 1.3 CTS (Oct 2025) and **Vulkan 1.4 CTS conformance** on macOS 26+ (Sep 2026), Khronos deprecated MoltenVK (Oct/Nov 2026) and scheduled removal of `VK_KHR_portability_subset` from the mid-December 2026 Vulkan SDK. However, both Khronos and LunarG still recommend **MoltenVK as the shipping iOS driver** while upstream Mesa lacks iOS CI for KosmicKrisp, and KosmicKrisp requires **Metal 4 (iOS 26.0+)** on **Apple7+ (A14/M1+)** hardware.

Because HengeLinux supports **iOS 18.0–27+**, a tiered dual-backend design loaded dynamically via `-Dvulkan-dload=true` is required:

| Dimension | MoltenVK `1.4.2` / `1.4.3` | Mesa KosmicKrisp (Mesa `26.0+`) | HengeLinux Impact |
| :--- | :--- | :--- | :--- |
| **License** | Apache-2.0 (`SPIRV-Cross` Apache-2.0) | MIT (Mesa + Khronos/SGI-B-2.0 notices) | Compatible with `GPL-3.0-or-later`. |
| **OS & Metal Floor** | **iOS 15.0+** (Metal 3) | **iOS 26.0+** (requires **Metal 4**) | MoltenVK mandatory for iOS 18–25; KosmicKrisp optional on iOS 26–27+. |
| **GPU Floor** | All iOS 18+ Apple GPUs (`BDA` Apple6 / A13+) | Apple7+ (**A14 Bionic / M1+**) | Covers every iPhone 12+ and M-series iPad running HengeLinux. |
| **Conformance** | Non-conformant Vulkan 1.4 portability layer (`VK_KHR_portability_enumeration`) | **Khronos Vulkan 1.4 CTS conformant** on macOS 26+; internal iOS builds pass most 1.4 CTS | KosmicKrisp eliminates portability-subset quirks and improves spec compliance. |
| **Shader Compiler** | `SPIRV-Cross` (`SPIR-V → MSL text`) | Mesa NIR (`SPIR-V → NIR → MSL`) | NIR enables driver-side lowering (`soft_fp64`, custom border colors); ~3x perf jump reported from VK 1.3 to 1.4. |
| **iOS Build Path** | Xcode iPhoneOS SDK + `SPIRV-Cross` (~15 min) | Two-stage: host `mesa_clc` (Homebrew `llvm 20.1.8+`, `libclc`, `spirv-llvm-translator`, `spirv-tools`) + iOS arm64 Meson cross-build | LLVM/`libclc` are strictly build-time tools, never bundled in `.ipa`. |
| **Binary Footprint** | ~18 MiB compressed `.framework` (`RetroArch#16645`) | `[Estimated]` ~15–20 MiB compressed `.framework` (exact size to be measured in Phase 4C) | Dynamic `.framework` loading keeps unused backend unmapped from RAM. |
| **Key Stock Gaps** | Lacks `geometryShader`, `VK_EXT_transform_feedback`, `VK_EXT_custom_border_color`, `VK_EXT_conditional_rendering`, `shaderFloat64`; `provoking_vertex`/`logicOp` require unsafe `MVK_USE_METAL_PRIVATE_API=1` | Stock 26.1.4 lacks `geometryShader`, `tessellationShader` (Metal 4 dropped D3D11 tessellation; mesh-shader emulation on roadmap), `VK_EXT_transform_feedback`, `VK_EXT_graphics_pipeline_library`, native `FP64` (offers `MESA_KK_EXPERIMENTAL=soft_fp64`) | Neither stock driver delivers full OpenGL 4.6 without targeted lowering/patches. |

**Build Header Note:** `scripts/build_ios_gpu_deps.sh` must pin Vulkan headers prior to the mid-December 2026 `VK_KHR_portability_subset` removal (or guard portability-subset references behind compile-time macros) so the MoltenVK build target remains reproducible.

---

## 3. API Feasibility Matrix: Vulkan 1.3/1.4 & Higher OpenGL / OpenGL ES

| Target Stack | iOS Support | Vulkan Ceiling | OpenGL ES Ceiling | Desktop OpenGL Ceiling | Key Enablers & Blockers |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`v0.3.1` VirGL + ANGLE Metal** *(shipped)* | iOS 18.0–27+ | None | **ES 3.0** | **GL 2.1 / 3.0** (partial) | No ES 3.1 compute/SSBOs, no `tbo`/`srgb_ctrl`/`cond_rend`, broken MSAA resolve. |
| **`v0.4.0` Venus + MoltenVK `1.4.x`** *(Phase 4B)* | **iOS 18.0–27+** | **Vulkan 1.3 / 1.4** + Compute | **ES 3.0** (VirGL) / **ES 3.1** (Zink w/ XFB relaxation/fork) | **GL 3.2–3.3** (Zink w/ patched MoltenVK) | Needs BDA lifetime fix (`MoltenVK#2876`); stock MoltenVK lacks `VK_EXT_provoking_vertex`, `VK_EXT_custom_border_color`, `geometryShader`, `VK_EXT_transform_feedback`. |
| **`v0.4.5+` Venus + KosmicKrisp (Metal 4)** *(Phase 4C)* | **iOS 26.0+** (Apple7+) | **Vulkan 1.4 Conformant** + Compute | **ES 3.1** (Zink w/ XFB) | **GL 3.3 Core** → **GL 4.3–4.6** (as XFB + mesh-shader GS/TS + `soft_fp64` land) | Native `VK_EXT_provoking_vertex` (SDK `1.4.363.0`), `VK_EXT_custom_border_color`, `MESA_KK_EXPERIMENTAL=soft_fp64`, CPU triangle-fan lowering (`9.6x` GPU frame-time win demonstrated by Playport). |

### Critical Vulkan & Zink Implementation Notes

1. **MoltenVK BDA Use-After-Free (`KhronosGroup/MoltenVK#2876`):** `MVKDevice::encodeGPUAddressableBuffers()` passes every live `VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT` buffer into an unretained Metal resource list whenever a shader uses `OpCapability PhysicalStorageBufferAddresses`. Destroying an unused BDA buffer while another dispatch is in flight triggers `kIOGPUCommandBufferCallbackErrorInvalidResource` (`VK_ERROR_DEVICE_LOST`). `scripts/patch_gpu_deps.py` must patch MoltenVK to defer releasing destroyed BDA `MTLBuffer`s until active queue submissions retire (or until upstream Metal residency-set handling lands).
2. **Chromium `--use-angle=vulkan` Verification:** Stock MoltenVK fails Chromium's ES 3.0 check due to missing `VK_EXT_provoking_vertex`. While KosmicKrisp added `VK_EXT_provoking_vertex` on public Metal 4 APIs in Vulkan SDK `1.4.363.0`, older UTM KosmicKrisp builds (`UTM#8118`) still hit `createDeviceAndQueue` extension mismatches; Chromium WebGL2 over KosmicKrisp must be empirically validated against Mesa `26.3+` during Phase 4C.
3. **Zink Triangle-Fan & Pipeline-Cache Strategy:** Configure guest Zink on KosmicKrisp to lower triangle fans/quads on the CPU (avoiding compute-pass render-pass splits — Playport measured `15.28 ms → 1.59 ms` in *Half-Life* `c1a0`). Because KosmicKrisp omits `VK_EXT_graphics_pipeline_library`, persistent host Metal binary archive caching + Zink `optimal_keys` are critical to avoid frame hitches.
4. **Guest Distro Guard (Debian 13):** `oneamendez/crate-ios` documented Venus WSI issues on Debian 13's older Mesa; `guest/install.sh` should keep VirGL as the default compositor path and guard automatic Vulkan WSI enablement on Debian 13 until Mesa `26.2+` is present.

---

## 4. Core Engine Blueprint: Software MMU Hostmem BAR, VirtIO-GPU 1.2+ & Zero-Copy Scanout

### 4.1 64-Bit PCIe BAR 2 Shared Memory Aperture (`VIRTIO_PCI_CAP_SHARED_MEMORY_CFG`)

Upstream `ammaarreshi/WindowsiOS` (`devices/pcie.c`) already reserves a **512 GiB 64-bit High MMIO BAR Window** starting at GPA `0x80_0000_0000` and provides `hv_pci_add_bar_flags(d, bar, size, is64, prefetch)`. Because upstream `devices/virtio.c` allocates BAR 4/5 (`16 KiB`) for modern VirtIO MMIO capabilities (`0x40..0x83`), extending `devices/virtio.{h,c}` and `devices/winvirt.c` via `scripts/apply_upstream_patches.py` attaches the SHM aperture on free **BAR 2/3**:

1. Add `hv_virtio_add_shm_region(HvVirtio *v, uint8_t shmid, int bar, uint64_t size)` calling `hv_pci_add_bar_flags(&v->pci, 2, size, /*is64=*/1, /*prefetch=*/1)`.
   - Size the guest physical aperture to **`2 GiB`** on standard 8 GB devices or **`4–8 GiB`** on entitled 12–16 GB devices (zero host RAM cost for unmapped GPAs).
2. Chain a 24-byte `struct virtio_pci_cap64` at config offset `0x84` into PCIe capability space (`0x34`) with `cap_vndr = 0x09`, `cap_len = 24`, `cfg_type = 8` (`VIRTIO_PCI_CAP_SHARED_MEMORY_CFG`), `bar = 2`, `id = 1` (`VIRTIO_GPU_SHM_ID_HOST_VISIBLE`), `offset = 0`, `length = bar_size`.
3. Hook `v->pci.on_config_write` to capture EDK2/Linux's assigned 64-bit `hv_pci_bar_addr(&v->pci, 2)` once `PCI_COMMAND_MEMORY` is set and publish `[vgpu_shm_base, vgpu_shm_end)` to `HvMachine`.

### 4.2 Zero-VA-Reservation Sparse Blob Table in `core/mmu.c`

Reserving a contiguous 4 GiB host VA window via `vm_allocate()` (the desktop QEMU pattern) risks `KERN_NO_SPACE` exhaustion on unentitled SideStore Free installs, where XNU limits usable process VA to **`~7.38 GiB`** (total `17.375 GiB` minus `4 GiB` `PAGE_ZERO` and `6 GiB` dyld shared cache, with `~3.25 GiB` already consumed by the 768 MiB dual-mapped JIT pair, guest DRAM, and runtime heaps).

Instead, HengeLinux embeds a **Zero-VA-Reservation Sparse Blob Mapping Table** directly in `HvMachine` (`core/machine.h`, `core/mmu.c`):

- **Table Structure:** Up to `4,096` `HvHostMemSlot` entries (`gpa_start`, `gpa_end`, `host_ptr`, `res_id`, `flags`) sorted by `gpa_start`, protected by a writer mutex + atomic seqlock (`_Atomic uint64_t blob_seq`) for wait-free vCPU reads. `host_ptr` points directly to the `MTLBuffer.contents` pointer returned by `virgl_renderer_resource_map()`.
- **Inline Software TLB Fast Path (`tlb_fill()` in `core/mmu.c`):** When a GPA misses `m->ram[0..nram-1]`, check `[m->vgpu_shm_base, m->vgpu_shm_end)` and binary-search `HvHostMemSlot` under `blob_seq`. On hit:
  - Compute `e->addend = (int64_t)((uint64_t)(uintptr_t)(slot->host_ptr + (page_pa - slot->gpa_start)) - page_va)`.
  - Populate `e->read_tag` / `e->write_tag` per Stage-1 PTE permissions; force `e->exec_tag = HV_TLB_INVALID` (non-executable).
  - Allocate no `code_pages` or `page_gen` arrays for the BAR aperture; page-table walks (`read_desc()`) targeting GPU blobs raise synchronous external aborts.
- **Zero-Copy Result:** Every subsequent guest `LDAR`/`STLR` ring poll, NEON vertex upload, or tensor write executes inline at native Apple Silicon UMA bandwidth (`HVA = guest_va + addend`) with zero MMIO exits and hardware ARM64 LSE coherency between vCPUs and host Venus threads.

### 4.3 Three-Step Cross-vCPU TLB Shootdown on `RESOURCE_UNMAP_BLOB`

Because vCPU software TLBs cache raw `MTLBuffer.contents` pointers, freeing a `MTLBuffer` while any vCPU holds a stale TLB entry would cause a host `SIGSEGV`. `RESOURCE_UNMAP_BLOB` (`0x0209`) and `RESOURCE_UNREF` of a mapped blob execute a strict 3-step quiescence barrier:

1. **Unpublish Slot & Bump Seqlock:** Acquire the blob writer lock, remove the slot, and release-increment `m->blob_seq` so no future `tlb_fill()` can observe `host_ptr`.
2. **Quiesce All vCPUs & Shoot Down TLBs:** Set a per-vCPU flush request flag across `0..ncpus-1`, invoke `hv_machine_kick_all(m)`, and wait until every vCPU completes `hv_tlb_flush(cpu)` (or targeted blob-entry eviction) at its dispatch safe-point or confirms it is parked outside JIT execution with even `walk_seq` parity (proving no in-flight page walk straddles removal).
3. **Unmap Metal Resource & Complete Virtqueue:** Only after all vCPUs acknowledge quiescence, call `virgl_renderer_resource_unmap(res_id)` and complete `VIRTIO_GPU_RESP_OK_NODATA`.

### 4.4 4 KiB Guest vs. 16 KiB Host Page Alignment Asymmetry

- **`HOST3D` Blobs (`VIRTIO_GPU_BLOB_MEM_HOST3D`):** Unlike `Hypervisor.framework` (`hv_vm_map`, which fails on 4 KiB-aligned guest allocations without a custom Mesa patch until Linux `7.2` / Mesa `26.3`), HengeLinux's default `HV_TLB_PAGE_BITS = 12` software MMU maps 16 KiB-backed Metal `host_ptr` slices at 4 KiB software-TLB granularity natively — **standard unmodified 4 KiB ARM64 Linux distros work out of the box**.
- **`GUEST` Blobs (`VIRTIO_GPU_BLOB_MEM_GUEST`):** `MTLDevice.newBufferWithBytesNoCopy` and MoltenVK `VK_EXT_external_memory_host` require `16 KiB` alignment (`0x4000`). Host `vkr_ring` threads read guest scatter-gather `iovec` pages directly on the CPU without Metal wrapping; any `GUEST` blob requiring GPU buffer import that is unaligned or non-contiguous falls back cleanly to a host staging copy.
- **Forward Compatibility:** Advertise `VIRTIO_GPU_F_BLOB_ALIGNMENT` (`16384`) for Linux `7.2+` / Mesa `26.3+` guests while keeping `HV_TLB_PAGE_BITS = 12` as the default build (preserving compatibility with stock 4 KiB distros, `jemalloc` `lg-page=12` binaries, and `FEX-Emu`) and `HV_TLB_PAGE_BITS = 14` as an opt-in fast path for dedicated 16 KiB kernels.

### 4.5 VirtIO-GPU 1.2+ Protocol & Per-Context Timeline Fences

| Protocol Element | Constant / Opcode | Host Implementation Contract |
| :--- | :--- | :--- |
| **Feature Bits** | `F_RESOURCE_UUID (1<<2)`, `F_RESOURCE_BLOB (1<<3)`, `F_CONTEXT_INIT (1<<4)` | Advertise alongside `F_VIRGL | F_EDID` when Venus initializes; set `num_capsets = 3`. |
| **Venus Capset** | `VIRTIO_GPU_CAPSET_VENUS = 4` | Map `capset_index = 2 → id = 4` in `GET_CAPSET_INFO` / `GET_CAPSET`; call `virgl_renderer_fill_caps(4, ver, buf)` and skip `henge_virgl_sanitize_caps()`. |
| **Context Init** | `CTX_CREATE (0x0200)`, `context_init & 0xFF` | Parse `context_init` at `payload + 4`, invoke `virgl_renderer_context_create_with_flags()`, store `capset_id` per `HengeGpuContextSlot`. |
| **Resource UUID** | `CMD_RESOURCE_ASSIGN_UUID (0x010B)` → `RESP_OK_RESOURCE_UUID (0x1105)` | Assign and return a persistent 16-byte UUID per resource for cross-context Wayland/Vulkan sharing. |
| **Blob Lifecycle** | `CREATE_BLOB (0x010C)`, `MAP_BLOB (0x0208)` → `RESP_OK_MAP_INFO (0x1106)`, `UNMAP_BLOB (0x0209)` | Enforce `henge_gpu_check_vram_budget()` on `HOST3D` blobs; return `VIRTIO_GPU_MAP_CACHE_CACHED (0x01)` for Apple UMA; execute 3-step TLB shootdown before unmap. |
| **Blob Scanout** | `CMD_SET_SCANOUT_BLOB (0x010D)` | Extract backing `id<MTLTexture>` (or `IOSurfaceRef`) via `VK_EXT_external_memory_metal` (`VK_EXTERNAL_MEMORY_HANDLE_TYPE_MTLTEXTURE_BIT_EXT`) and present directly to `fb_metal.m` without ANGLE blits. |
| **Timeline Fences** | `VIRTIO_GPU_FLAG_INFO_RING_IDX (1<<1)` | Upgrade `w->virgl_cbs.version` to `3+`, implement thread-safe `write_context_fence`, replace single `fence_head` with per-`(ctx_id, ring_idx)` queues, and call `virgl_renderer_context_create_fence()`. |

---

## 5. Vulkan Compute Feasibility & Benchmarks

### 5.1 Apple Silicon GPU Compute Feature Profile

| Capability | Apple7 (A14/M1) | Apple8 (A15–A16/M2) | Apple9–Apple11 (A17 Pro–A20 Pro / M3–M5) | Compute Impact |
| :--- | :--- | :--- | :--- | :--- |
| **`maxComputeWorkGroupInvocations`** | `1024` | `1024` | `1024` | Meets ES 3.1 / GL 4.3 & `llama.cpp`/`ncnn` limits. |
| **`maxComputeSharedMemorySize`** | `32 KiB` | `32 KiB` | `32 KiB` | Kernels assuming 48–64 KiB LDS must use 32 KiB paths. |
| **Subgroup (`warp`) Size & Ops** | `32` (basic/vote/ballot/shuffle/reduction/matrix) | `32` (+ SIMD shift/fill) | `32` (full SIMD) | Native fit for 32-lane `ggml-vulkan` / `ncnn` kernels. |
| **FP16 & Int8 Storage/Math** | Native | Native | Native | Full Q4/Q8 & FP16 inference acceleration. |
| **Float32 Atomics** | Supported | Supported | Supported | `VK_EXT_shader_atomic_float`. |
| **64-Bit Integer Atomics** | Unsupported | macOS `ulong` min/max only | **Full 64-bit** (`VK_KHR_shader_atomic_int64`) | iPhone 15 Pro / 16 Pro+ gain full 64-bit atomics. |
| **BF16 / CoopMat / FP64** | Not exposed | Not exposed | Not exposed (KosmicKrisp `soft_fp64` emulation) | No `coopmat2` Flash Attention; no native FP64 HPC. |

### 5.2 Empirical Apple Silicon Venus Compute Reference (`llama.cpp` `7B Q4_0`, M2 Max)

*(Primary empirical reference: `llama.cpp` Discussion #12985, Podman/`libkrun` VirtIO-GPU Venus + MoltenVK on Apple M2 Max; mobile iPhone throughput scales proportionally with memory bandwidth and passive thermal envelope, while relative scaling transfers directly.)*

| Configuration | Prompt (`pp512`, t/s) | Generation (`tg128`, t/s) | vs. Native Metal | Key Engineering Takeaway |
| :--- | ---: | ---: | :--- | :--- |
| **Host Native Metal** | `746.06` | `71.36` | `100%` | Theoretical ceiling on host silicon. |
| **Linux VM — Venus Vulkan (`-ngl 99`)** | `428.47` | `35.88` | `57.4% pp` / `50.3% tg` | **3.17x** faster prompt & **1.26x** faster generation than VM CPU; batched compute amortizes Venus overhead cleanly. |
| **Linux VM — CPU Only** | `135.06` | `28.59` | `18.1% pp` / `40.1% tg` | Ties/beats Venus only on tiny (~0.5B) latency-bound models. |
| **Linux VM — Venus + `-fa 1` (Misconfigured)** | — | `14.10` | `19.8% tg` | **-60.7% regression**: missing `coopmat2` triggers silent CPU fallback inside Flash Attention. Document `--threads 2` and no `-fa 1` for `ggml-vulkan` users. |

*(Note: Once `F_CONTEXT_INIT` + `F_RESOURCE_BLOB` land in `v0.4.0`, the same transport enables an optional future `GGML_VIRTGPU` API-remoting backend, which Red Hat demonstrated at ~95% of native Metal throughput for dedicated LLM inference.)*

---

## 6. iOS Platform Governance: Jetsam, Background Lifecycle, Watchdogs & Caching

### 6.1 Jetsam `phys_footprint` Partitioning Model

Every `MTLBuffer`/`MTLTexture` backing a Venus `HOST3D` blob counts directly toward the app's Jetsam `phys_footprint`, and detached iOS 26+ sessions (`P_TRACED == 0`) fall back to the standard Jetsam ledger (`HANDOVER.md` §5.1).

*(Note: Host graphics runtime RSS values below are `[Modeled/Estimated]` pending physical-device calibration via `MTLDevice.currentAllocatedSize` in Phase 4B/4C.)*

| Device & Entitlement Tier | Empirical Ceiling | JIT Pool | Modeled GPU Runtime + VRAM Reserve | Recommended Safe Guest RAM | Recommended GPU Profile |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **8 GB iPhone (SideStore Free)** | `~3,430 MiB` | `384 MiB` | `512 MiB` (Venus-only) / `640 MiB` (Hybrid) | **`1,792 MiB`** (Hybrid) / **`1,920 MiB`** (Venus-only) | Lazy Vulkan init or dedicated Venus-only profile (`VIRGL_RENDERER_NO_VIRGL`) to avoid holding ANGLE + Vulkan simultaneously. |
| **8 GB iPhone (Entitled `increased-memory-limit`)** | `~5,120+ MiB` | `384 MiB` | `896 MiB` (Venus) / `1,024 MiB` (Hybrid) | **`2,560–3,072 MiB`** | Hybrid VirGL + Venus comfortable with `512 MiB` VRAM cap. |
| **12 GB Pro / Foldable (Entitled)** | `~7,680+ MiB` | `384 MiB` | `1,024–1,536 MiB` | **`4,096–4,608 MiB`** | Full Hybrid + KosmicKrisp + `1,024 MiB` VRAM cap. |
| **16 GB M-Series iPad Pro (Entitled)** | `~12,288+ MiB` | `384 MiB` | `1,536–2,048 MiB` | **`6,144–8,192 MiB`** | Full Hybrid + `4K UHD` external display + compute workloads. |

**Mandatory Memory Controls:**
1. Gate every `HOST3D` `RESOURCE_CREATE_BLOB` with `henge_gpu_check_vram_budget()` (`320 MiB` floor for allocations `> 16 MiB`; `64 MiB` critical floor for `<= 16 MiB`), returning `VIRTIO_GPU_RESP_ERR_OUT_OF_MEMORY` (`VK_ERROR_OUT_OF_DEVICE_MEMORY`) instead of tripping Jetsam.
2. Clamp host `VK_EXT_memory_budget` heap budgets dynamically to `min(vram_cap_bytes, max(0, os_proc_available_memory() - 320 MiB))`.
3. Initialize `VkInstance`/`VkDevice` lazily on first `CAPSET_VENUS` context creation, and offer a `Venus + Zink` single-backend profile (`VIRGL_RENDERER_NO_VIRGL`) that skips ANGLE initialization.

### 6.2 Multi-Threaded Venus `willResignActive` Submission Gate

Because in-process Venus spawns per-context ring threads that call `vkQueueSubmit*()` independently of `virgl_thread`, draining `virgl_thread` alone is insufficient: any background Metal compute commit raises `MTLCommandBufferErrorNotPermitted` (code `7`) and permanently loses the `VkDevice`.

- Intercept `vkQueueSubmit`, `vkQueueSubmit2`, and `vkQueuePresentKHR` inside HengeLinux's `-Dvulkan-dload=true` loader wrapper.
- Worker threads acquire a shared reader lock on `pthread_rwlock_t g_venus_gpu_gate` and wait on a condition variable whenever `_Atomic bool g_venus_paused == true` (safely delaying guest fences without touching Metal).
- On `UIApplication.willResignActiveNotification`, `MetalLifecycleGuard.pauseRendering()` sets `g_venus_paused = true`, acquires the exclusive write lock on `g_venus_gpu_gate`, calls `vkDeviceWaitIdle()` across active host `VkDevice`s within a bounded `250 ms` timeout, and drains `virgl_thread`.
- On `didBecomeActiveNotification`, it clears `g_venus_paused` and broadcasts the wakeup condition variable.

### 6.3 Metal ~2 s GPU Watchdog & Persistent Pipeline Caching

- **Watchdog Avoidance:** Non-preemptive iOS GPU sharing kills command buffers exceeding `~2 s` with `MTLCommandBufferErrorTimeout` (repeated hangs escalate to `MTLCommandBufferErrorAccessRevoked`). Disable cross-submission batching on compute queues (`MVK_CONFIG_PREFILL_METAL_COMMAND_BUFFERS = 0`) and surface thermal throttling states in the HUD.
- **Persistent Disk Shader/Pipeline Cache:** Because `MTLBinaryArchive` / `MTL4Archive` serialize via file URLs rather than byte buffers, expand `host/henge_gpu_surface.c`'s verified writable `Library/Caches/HengeShaders/` LRU cache from **`64 MiB` to `128 MiB`**, partitioned and namespaced by `(app_version, ios_version, gpu_family, driver_id)` for ANGLE, MoltenVK, and KosmicKrisp caches.

---

## 7. Packaging, CI Pipeline & Risk Register

- **Framework Packaging:** Apple disallows loose `.dylib` files in iOS app bundles. Embed **`MoltenVK.framework`** (Phase 4B) and optionally **`KosmicKrisp.framework`** (Phase 4C, weak-linked against Metal 4 for iOS 18–25 launch safety) in `HengeLinux.app/Frameworks/` via `ios/project.yml`, loaded via `libvirglrenderer.a`'s `-Dvulkan-dload=true` dispatcher.
- **Estimated IPA Footprint:** From `v0.3.0`'s `3.8 MiB` unsigned `.ipa`, adding `MoltenVK.framework` (~18 MiB compressed) yields an `[Estimated]` **`22–28 MiB`** `.ipa`; adding `KosmicKrisp.framework` yields an `[Estimated]` **`35–45 MiB`** dual-backend `.ipa`.
- **CI Caching:** Extend `.github/workflows/ci.yml`'s `ios-arm64-gpu-deps` cache key to hash Vulkan/MoltenVK/KosmicKrisp build versions and patch scripts so incremental builds stay under 10 minutes.

| Risk | Severity | Built-In Mitigation |
| :--- | :--- | :--- |
| Stale Software TLB pointer after `UNMAP_BLOB` (`SIGSEGV`) | **Fatal** | 3-step `blob_seq` + `hv_machine_kick_all()` + `walk_seq` even-parity quiescence barrier before `virgl_renderer_resource_unmap()`. |
| `VK_MESA_venus_protocol` guest/host mismatch | **High** | Pin upstream `virglrenderer 1.2.x` / `main` (never `0.10.4e`); verify against Arch & Ubuntu 24.04/26.04; guard Debian 13 WSI. |
| Background compute `VK_ERROR_DEVICE_LOST` | **Fatal** | `-Dvulkan-dload=true` `vkQueueSubmit*` rwlock gate drained synchronously in `MetalLifecycleGuard.pauseRendering()` on `willResignActive`. |
| SideStore Free 8 GB Jetsam kills in Hybrid mode | **High** | Lazy Vulkan init, dedicated Venus-only profile, `RESOURCE_CREATE_BLOB` Jetsam floors (`320 MiB`/`64 MiB`), clamped `VK_EXT_memory_budget`. |
| iOS ~2 s Metal watchdog on heavy compute | **High** | Commit per `vkQueueSubmit` boundary (`MVK_CONFIG_PREFILL_METAL_COMMAND_BUFFERS=0`), thermal HUD alerts, `ggml-vulkan` user guidance. |
| MoltenVK BDA unretained buffer crash (`#2876`) | **High** | Defer BDA `MTLBuffer` release across active submissions via `scripts/patch_gpu_deps.py`. |
| Khronos mid-Dec 2026 `VK_KHR_portability_subset` SDK removal | **Medium** | Pin Vulkan headers for the MoltenVK build target and conditionally guard portability-subset symbols on KosmicKrisp builds. |

---

## 8. Key Technical References

- Khronos Group (Nov 2026): *From Portability to Conformance: A New Chapter for Layered Vulkan on Apple* (`khronos.org/blog/from-portability-to-conformance-a-new-chapter-for-layered-vulkan-on-apple`)
- LunarG (Oct 2026): *The State of Vulkan on Apple* (`lunarg.com/the-state-of-vulkan-on-apple-oct-2026/`) & Mesa KosmicKrisp Docs (`docs.mesa3d.org/drivers/kosmickrisp.html`)
- Mesa Zink Requirements (`docs.mesa3d.org/drivers/zink.html`) & Venus Documentation (`docs.mesa3d.org/drivers/venus.html`)
- Collabora (Jan 2025): *The State of GFX Virtualization Using virglrenderer* & QEMU VirtIO-GPU Blob/Venus Patch Series (`osipenko`, `van Dyne` Dec 2025 macOS Metal Scanout RFC)
- Peer iOS / Apple Silicon Implementations: `oneamendez/crate-ios` (in-process Venus + MoltenVK/KosmicKrisp on iOS), `playportdev/playport` (`Decisions 0087/0093`, Zink + KosmicKrisp OpenGL 3.3 on iOS), `utmapp/UTM` (`#7575`, `#8118`) & `utmapp/virglrenderer` (`macos` branch), `libkrun` / `krunkit` (`#102`, `PR #886`, `docs.runner.codes/en/advanced/gpu/`)
- Compute Benchmarks & Errata: `ggml-org/llama.cpp` Discussion `#12985`, `KhronosGroup/MoltenVK#2876` (BDA lifetime), `Apple Metal Feature Set Tables`
