# `henge-linux` Engineering Implementation Plan

**Repository:** `venim1103/henge-linux`
**License:** GNU General Public License v3.0 or later (`GPL-3.0-or-later`)
**Target Platforms:** Non-jailbroken iOS 18.0 – iOS 27+ (`arm64`, single-screen iPhones/iPads and foldable iPhone Duo) without `Hypervisor.framework` *(iOS 18.0–27+ dual-mode JIT shipped in `v0.2.0`; Two-Tier Metal 2D KMS + Async VirGL 3D ANGLE Metal shipped in `v0.3.0`)*
**Target Guest:** Any mainline `aarch64` Linux distribution — Arch Linux, Debian 13, Ubuntu 24.04/26.04 LTS, Fedora, Alpine, openSUSE, Void, and standard ARM64 Live/Netinstall ISOs

---

## 1. Project Goals & Non-Goals

### Primary Goals
1. **Full-System ARM64 (`aarch64`) Kernel (`EL1`) Virtualization on Stock iOS:** Adapt the direct ARM64-to-ARM64 dynamic binary translation engine and Stage-1 software MMU of [`ammaarreshi/WindowsiOS`](https://github.com/ammaarreshi/WindowsiOS) and [`Leviidev/Henge`](https://github.com/Leviidev/Henge) (`HengeVM`) to boot mainline `aarch64` Arch Linux on non-jailbroken iOS 26/27 devices.
2. **16 KiB & 4 KiB Page-Granule Alignment:** Support standard 4 KiB Arch Linux kernels (`HV_TLB_PAGE_BITS=12`) out of the box while offering a compile-time `HV_TLB_PAGE_BITS=14` fast path for dedicated 16 KiB kernels (`CONFIG_ARM64_16K_PAGES=y`) that align 1:1 with Darwin's 16 KiB host page size.
3. **Zero-Driver-Injection Virtual Motherboard:** Boot Arch Linux on UEFI (EDK2 `ArmVirtQemu`) + ACPI 6.3 + PCIe GPEX using inbox Linux drivers for NVMe 1.4 (`hvsparse`), UEFI GOP (`simpledrm`/`efifb` -> Metal), VirtIO-Net (`libslirp`), USB 3.0 xHCI keyboard/touch, and Intel ICH6 duplex HD Audio (`CoreAudio`).
4. **TXM JIT & Jetsam Bypass Without Jailbreak:** Allocate a 384 MiB dual-mapped RX/RW JIT code cache below `0x7000000000` using the `brk #0xf00d` + byte-0 `0x69` page-blessing handshake, and map guest RAM with `LEDGER_NO_FOOTPRINT` scaled to device physical RAM (`2.5 GiB` on 8 GB iPhone 16 Pro; `4.5 GiB` on 12 GB+ iPhone Duo / Pro; `6.0 GiB` on 16 GB iPad Pro).
5. **Zero-Ceremony In-App Self-Debugging & Native iOS Bridge:** Eliminate tethered Mac/LLDB launch requirements via an embedded helper `NSExtension` (`com.apple.ar.viewer` pattern from `Playport`) and bridge guest `xdg-open` / dual-stack loopback OAuth callbacks (`127.0.0.1` / `[::1]`) and WebDAV file sharing through `http://10.0.2.4/.henge/`.
6. **Hardware-Accelerated 3D Wayland Desktop:** Upgrade the 2D UEFI GOP presenter to `virtio-gpu-gl-pci` backed by `virglrenderer` -> `ANGLE` -> `Metal` for hardware-accelerated `Hyprland`, `Wayfire`, and `Sway` compositing.

### Non-Goals
- Running `x86_64` guest kernels directly via full-system emulation (userspace `x86_64` binaries inside `aarch64` Arch Linux can optionally use `FEX-Emu` or `blink` later).
- Depending on macOS-only `ParavirtualizedGraphics.framework` (`Henge`'s `pvg_lite.c`), which has no mainline Linux kernel driver.
- Incorporating `Apache-2.0` code from UTM's UI/CocoaSpice layer into any `GPL-2.0-only` target (the repo uses `GPL-3.0-or-later` to preserve broad compatibility).

---

## 2. System Architecture & Module Map

```text
henge-linux/
├── LICENSE                         # GNU General Public License v3.0 (GPL-3.0-or-later)
├── THIRD_PARTY_NOTICES.md          # GPLv3 §5a / §6(d) attribution & pinned source provenance
├── host/                           # C11 & ARM64 assembly host substrate (compiled into libhengelinux.a & iOS app)
│   ├── henge_platform.{h,c}        # Darwin <104B sun_path formatter (iOS sandbox /tmp), TCR_EL1 decoder, RAM aligner, render & CNTVCT_EL0 guards
│   ├── henge_txm_jit.{h,c}         # Dual-mode CLASSIC/TXM JIT, [4GiB, 64GiB) VA validator, 0x69 blessing, os_proc_available_memory(), LEDGER_NO_FOOTPRINT RAM
│   ├── henge_brk.S                 # ARM64 brk #0x69 & brk #0xf00d traps with .cfi unwind & BTI landing pads
│   ├── henge_gpu_surface.{h,c}     # 2-slot RAII IOSurfaceRef swapchains, 128 MiB LRU shader cache, Jetsam VRAM budgets & lock-free telemetry atomics
│   ├── henge_virtio_gpu.{h,c}      # VirtIO-GPU 1.0 PCI (0x1af4:0x1050) 2D KMS + dirty rects + cursorq + EDID 1.4, 3D VirGL (4096 res, 1D PIPE_BUFFER) & atomic FNV-1a snapshots
│   ├── henge_virgl_worker.{h,c}    # Dedicated 8 MiB-stack virgl_thread (libvirglrenderer 1.2.0 + ANGLE Metal EGL, ES 3.0 wrap sanitizer, IOSurface/MTLSharedEvent blits)
│   ├── henge_qcow2.{h,c}           # Streaming QCOW2 v2/v3 unpacker (zlib/zstd, Extended L2), magic-byte detector, El Torito 2048B ISO check, APFS clone/compact
│   └── henge_cidata.{h,c}          # In-app 2 MiB FAT16 CIDATA NoCloud cloud-init seed generator (POSIX /bin/sh compatible)
├── tools/
│   └── hvsparse.c                  # Upstream-compatible "HVSPARSE" streaming [offset, len] extent packer/unpacker
├── ios/                            # XcodeGen iOS 18.0–27+ SwiftUI app + embedded JIT helper extension (links libhengelinux.a + ANGLE/epoxy/virglrenderer + MoltenVK/KosmicKrisp)
│   ├── project.yml                 # Generates HengeLinux.xcodeproj (v0.4.1, iOS 18.0+, multi-scene External Display, indirect input, 3D GPU static libs + MoltenVK & KosmicKrisp)
│   ├── HengeLinux.entitlements     # increased-memory-limit, extended-virtual-addressing & group.io.hengelinux.shared
│   ├── Resources/
│   │   └── henge-jit.js            # StikDebug / LLDB GDB RSP brk #0x69 / #0xf00d TXM page-blessing script (CI also stages static aarch64 henge-guest-agent)
│   ├── Sources/
│   │   ├── DistroCatalog.swift     # In-app streaming ARM64 distro & EDK2 UEFI firmware downloader
│   │   ├── VMStore.swift           # Multi-VM vm.json store, shared Documents/Firmware/, legacy ArchLinux migration, magic-byte importer & APFS clone/expand/compact
│   │   ├── GraphicsAndTelemetryUI.swift # Unified HengeStatusTone, Jetsam Memory Bar, inline Graphics & Display settings, Live Performance HUD Pill, 3D Crash-Sentinel Banner
│   │   ├── ExternalDisplayManager.swift # Dedicated external USB-C/HDMI/AirPlay CAMetalLayer scene, 720p–4K presets, dual-scanout & OLED Screen Saver
│   │   ├── HardwareInputManager.swift   # GCKeyboard + GCMouse hardware HID bridge
│   │   ├── AudioSessionManager.swift    # AVAudioSession speaker/Bluetooth/AirPlay routing
│   │   ├── SerialTerminalEmulator.swift # Native CoreGraphics VT100/xterm-256color ttyAMA0 terminal emulator
│   │   ├── HengeJITExtensionBridge.{h,mm} # ObjC++ NSExtension (com.apple.ar.viewer) XPC bridge with timeout/cancellation guards
│   │   ├── HengeVMBridge.{h,mm}    # ObjC++/C++20 per-VM bridge: HvWinVmConfig, async hvsparse/QCOW2 unpack, live KMS resize, 2048B ISO, VirtIO/xHCI/PL011, Saved Log tail
│   │   ├── HengeLinuxApp.swift     # 4-tab SwiftUI launcher (Machines, Hardware, Images & Disks, Information), DebugConsoleSheetView & SafariSheetView
│   │   ├── SessionView.swift       # Overflow-safe session top bar, Metal display canvas, interactive ttyAMA0 tab, 6x3 Split Deck, OLED Screen Saver & unified special-keys bar
│   │   ├── HingeSensorView.swift   # Runtime UIHingeInteraction detector + live angle observer + compact Split Deck toggle
│   │   ├── MetalLifecycleGuard.swift # Synchronous NotificationCenter observer + C pthread_mutex render fence + synchronous VirGL drain
│   │   ├── SelfDebugJITClient.swift  # Dual-mode CLASSIC/TXM JIT + selftest crash sentinel, LiveContainer detection, SideStore bundle ID & pairing sync
│   │   └── HengeLinux-Bridging-Header.h
│   └── JITExtension/
│       ├── Info.plist              # Nested NSExtension dictionary (com.apple.ar.viewer)
│       ├── HengeLinuxJITExtension.entitlements # Shared App Group entitlement
│       └── JITExtensionHandler.swift # NSExtension request handler + iOS 18 attach-detach & iOS 26+ pipelined GDB RSP TXM blesser
├── guest/                          # Native binaries & portable scripts deployed inside ARM64 Linux guests
│   ├── henge_guest_agent.c         # Unified static aarch64-linux-musl multi-call agent (dual-console, xdg-open, clipboard)
│   ├── install.sh                  # Strict-POSIX #!/bin/sh guest additions installer (systemd/OpenRC/runit) served at 10.0.2.4/.henge/guest-tools/
│   ├── henge_dual_console.c        # Legacy Arch static C PL011->tty1 mirror, OSC 9999 parser & /dev/uinput HID bridge
│   ├── henge-xdg-open              # Python fallback non-blocking dual-stack OAuth relay + SafariSheet bridge
│   └── setup-arch-bridge.sh        # Legacy Arch setup script for prebuilt images
├── scripts/
│   ├── sync_upstream.sh            # Initializes/fetches ammaarreshi/WindowsiOS and runs apply_upstream_patches.py
│   ├── apply_upstream_patches.py   # Idempotently patches share.c, fb_metal.m, fb_display.c, audio_mac.c, jit_region.c, sysreg.c, translate.c (commpage check), dispatch.c, virtio_input/blk/gpu, xhci.c, acpi.c, winvirt.c, winvm.c
│   ├── build_ios_deps.sh           # Cross-compiles iOS 18.0+ arm64 static deps (libffi, glib, libslirp, libintl, libpcre2-8, libzstd)
│   ├── build_ios_gpu_deps.sh       # Cross-compiles & smoke-tests iOS 18.0+ arm64 static 3D GPU stack (ANGLE Metal, libepoxy 1.5.10, libvirglrenderer 1.2.0) + MoltenVK v1.4.2
│   ├── patch_gpu_deps.py           # Deterministic iOS 18.0 patches for ANGLE, libepoxy, and libvirglrenderer
│   ├── build_ios_kosmickrisp.sh    # Two-stage host mesa_clc/vtn_bindgen2/kk_clc + arm64-apple-ios26.0 KosmicKrisp.framework (Mesa 26.3.1) cross-builder & nm -mu auditor
│   ├── patch_kosmickrisp.py        # Deterministic iOS 26.0 Metal 4 patches for Mesa KosmicKrisp (vm_map, os_proc_available_memory, 4 KiB minMemoryMapAlignment)
│   ├── make_icon.swift             # CoreGraphics procedural iOS dark-grey app icon generator
│   ├── build_guest_image.sh        # Parameterized multi-distro image builder (arch, debian, alpine, void)
│   ├── build_prebuilt_archlinux_arm64.sh # Headless GPT+FAT32 ESP+ext4 Arch Linux ARM64 rootfs & hvsparse image builder (< 2 GiB)
│   └── provision_archlinux_arm64.sh # Interactive QEMU virt + EDK2 + NVMe Archboot AArch64 installer and hvsparse packer
├── tests/
│   └── test_core.c                 # Unit tests for sun_path, MMU granules, RAM, render lock, JIT, VirtIO-GPU 2D/3D/VirGL sanitizer/EDID, QCOW2, ISO 2048B, CIDATA & console
├── docs/
│   ├── icon.svg                    # Vector HengeLinux dark-grey app icon
│   ├── HengeLinux v3.0 GPU Architecture.pdf # Phase 7 / v0.3.0 GPU architecture blueprint
│   ├── VULKAN_GPU_ARCHITECTURE.md  # Phase 8 / v0.4.0–v0.5.0 Vulkan 1.3/1.4, Compute & Higher OpenGL (Venus + MoltenVK/KosmicKrisp + Zink) blueprint
│   ├── RESEARCH.md                 # Deep technical review of WindowsiOS and 6 Linux-on-iOS architectures
│   └── SETUP.md                    # Step-by-step v0.4.1 SideStore/AltStore, StikDebug, Hybrid 3D / KosmicKrisp Metal 4 / Zink, multi-distro & troubleshooting guide
└── .github/workflows/
    ├── ci.yml                      # Linux unit tests (zstd+musl), static aarch64 guest agent build, macOS iOS 18.0 .ipa build & Nightly release
    ├── prebuilt-guest-image.yml    # Parameterized ubuntu-24.04-arm guest builder (arch/debian/alpine/void) publishing to Nightly (latest-ipa)
    └── release.yml                 # Tag-triggered versioned GitHub Pre-Release pipeline (v0.x.y)
```

---

## 3. Technical Invariants & Hard Platform Constraints

Every code change in `henge-linux` must preserve these verified platform invariants:

1. **TXM Low Virtual Address Ceiling (`< 0x7000000000`):**
   - iOS 26/27 Trusted Execution Monitor hangs or rejects JIT pools mapped above `0x7000000000`, and StikJIT's 9-digit hex page addressing truncates at `64 GiB` (`0x1000000000`).
   - All RX/RW dual-mapped JIT pools must land inside `[0x0100000000, 0x1000000000)` (`[4 GiB, 64 GiB)`) and pass `henge_txm_is_valid_jit_range()`.
2. **TXM Byte-0 `0x69` Blessing Marker:**
   - Every 16 KiB (`16,384`-byte) page in the RX JIT region must carry `0x69` at byte offset `0` during the `x16=1; brk #0xf00d` (`0xa0013ed4`) debugger handshake before `mach_vm_remap` creates the RW alias and `x16=0; brk #0xf00d` detaches.
3. **iOS App-Switcher Metal Drawable Guard & Render Fence (`willResignActive`):**
   - iOS reclaims `CAMetalLayer` drawables immediately upon `UIApplication.willResignActiveNotification` *before* `didEnterBackground`. Submitting even a single Metal frame after `willResignActive` causes a fatal `gpus_ReturnNotPermittedKillClient` termination on resume.
   - `MetalLifecycleGuard` registers synchronous `NotificationCenter.default.addObserver(..., queue: .main)` observers in `init()` and serializes drawable acquisition/commit under `hengelinux_render_lock()` / `hengelinux_render_unlock()` so in-flight GPU work finishes before `willResignActive` returns.
4. **Darwin `AF_UNIX` `sun_path` 104-Byte Limit & iOS Seatbelt Sandbox:**
   - Deep iOS sandbox paths (`/private/var/mobile/Containers/Data/Application/<UUID>/Documents/...`) exceed Darwin's 104-byte `sockaddr_un.sun_path` limit, and iOS Seatbelt blocks `bind()` in global `/tmp`. `henge_format_unix_socket_path()` normalizes iOS container paths to `/var/mobile/Containers/Data/Application/<UUID>/tmp/<name>` (91 bytes `< 104`) and reserves `/tmp/hl-<64bit-hex>-<name>` for macOS/Linux hosts.
5. **iPhoneOS SDK Header Restrictions & `CS_DEBUGGED` Persistence:**
   - Apple's public `iPhoneOS.sdk` rejects `#include <mach/mach_vm.h>` with `#error mach_vm.h unsupported.` Use `<mach/mach.h>` instead.
   - `P_TRACED` clears immediately upon `henge_jit26_detach()`, while `CS_DEBUGGED` (`0x10000000` via `csops`) persists for the process lifetime. `henge_alloc_ledger_exempt_ram()` checks `henge_txm_is_cs_debugged()` and allocates via `mach_make_memory_entry_64(MAP_MEM_NAMED_CREATE)` + `mach_memory_entry_ownership(..., VM_LEDGER_TAG_DEFAULT, VM_LEDGER_FLAG_NO_FOOTPRINT)` + `vm_map()`.
6. **Guest RAM Budgeting by Device Class:**
   - `LEDGER_NO_FOOTPRINT` bypasses the ~3 GB per-process Mach ledger kill, but physical RAM exhaustion still triggers system-wide Jetsam kills. Presets enforce `2,560 MiB` on 8 GB devices (iPhone 16 Pro), `4,608 MiB` on 12 GB devices (iPhone Duo / Pro), and `6,144 MiB` on 16 GB iPad Pros, dynamically capped to ~60% of `ProcessInfo.processInfo.physicalMemory`.

---

## 4. Phased Implementation Roadmap

### Phase 1: Architecture Research & Licensing Baseline — **COMPLETED**
- [x] Deep technical review of `ammaarreshi/WindowsiOS`, `Leviidev/Henge`, `Leviidev/Husk`, `mxhm11cr/LinuxRunner`, `tctiSH`, `Playport`, `Madeira`, and Wasm/Waypipe approaches (`docs/RESEARCH.md`).
- [x] Selected `GPL-3.0-or-later` (`LICENSE`) to allow clean upstream `GPL-2.0-or-later` upgrades plus `MPL-2.0` (`StikJIT`), `MIT` (`idevice`), and `GPL-3.0` (`LinuxRunner`) integration.

### Phase 2: Cross-Platform Build System, Platform Guards & Adaptive iOS Shell — **COMPLETED**
- [x] Host-portable `Makefile` auto-detecting `/opt/homebrew` (Apple Silicon) and `/usr/local` (Intel `x86_64` MacBook), supporting `HV_TLB_PAGE_BITS=12` and `HV_TLB_PAGE_BITS=14`.
- [x] `host/henge_platform.{h,c}` + `tests/test_core.c` covering Darwin `<104`-byte `sun_path` formatting, `TCR_EL1` `TG0`/`TG1` decoding, 16 KiB RAM alignment, and thread-safe render pause state.
- [x] Adaptive iOS `26.0+` SwiftUI app (`HengeLinuxApp.swift`, `SessionView.swift`, `HingeSensorView.swift`, `MetalLifecycleGuard.swift`) supporting both foldable `UIHingeInteraction` devices and single-screen iPhones (iPhone 16 Pro) with a split-deck preview toggle and compact modifier bar.

### Phase 3: `hvsparse` Storage Container, Archboot Provisioning & Guest Bridge — **COMPLETED**
- [x] Zero-skipping 64 KiB block `tools/hvsparse.c` (`pack` and `unpack`) verified by byte-exact round-trip tests in CI.
- [x] `scripts/provision_archlinux_arm64.sh` automating EDK2 firmware setup, Archboot AArch64 ISO resolution, QEMU `virt` + NVMe installation, and `.hvsparse` packing.
- [x] `guest/henge-xdg-open` and `guest/setup-arch-bridge.sh` bridging IPv4/IPv6 loopback OAuth listeners (`127.0.0.1` / `[::1]` <-> `10.0.2.15`) to `http://10.0.2.4/.henge/expose-port`, `/open-url` (`SFSafariViewController`), and `/oauth-done`.

### Phase 4: TXM Self-Debug `NSExtension`, VirtIO-GPU Config & Pre-Phase-5 Hardening — **COMPLETED**
- [x] `host/henge_txm_jit.{h,c}` and `host/henge_brk.S` implementing low-VA bounds checking, `0x69` page-blessing marker helpers, `.cfi`/BTI `brk #0xf00d` assembly traps, `P_TRACED` vs `CS_DEBUGGED` detection, and `MAP_MEM_NAMED_CREATE` + `LEDGER_NO_FOOTPRINT` RAM allocation.
- [x] `ios/JITExtension/JITExtensionHandler.swift` + nested `ios/JITExtension/Info.plist` (`com.apple.ar.viewer` extension target in `ios/project.yml`), Files app sharing keys (`UIFileSharingEnabled` / `LSSupportsOpeningDocumentsInPlace`), single-source-of-truth `libhengelinux.a` linking, and synchronous `MetalLifecycleGuard` render fence.
- [x] `host/henge_virtio_gpu.{h,c}` defining `2D UEFI GOP` and `3D VirtIO-GPU VirGL (ANGLE Metal)` configuration descriptors, plus non-blocking double-fork `guest/henge-xdg-open` and 64 KiB aligned `tools/hvsparse.c`.

### Phase 5: Upstream Engine Integration, Live VM Runtime & 3D VirGL Bring-Up — **MILESTONES 5.1–5.8 LANDED (Ready for On-Device SideStore Boot & PCIe VirGL Bus Wiring)**
- [x] **Milestone 5.1 — Upstream `HengeVM` / `WindowsiOS` Engine Linkage & Patcher:**
  - Implemented `scripts/apply_upstream_patches.py` (invoked by `scripts/sync_upstream.sh`) to patch `host/share.c` (`henge_format_unix_socket_path()`), `devices/fb_metal.m` (`hengelinux_render_lock()` + `hengelinux_is_render_paused()`), `host/audio_mac.c`, and `host/jit_region.c` (`henge_txm_is_valid_jit_range()`).
  - Updated `Makefile` (`ios-lib`) to compile upstream `core/*.c` (`-mgeneral-regs-only` on `mmu.c`), `host/*.c`/`enter.S`, and `devices/*.{c,m}` into `build/ios/libhengelinux.a` whenever `.upstream/WindowsiOS` + `ios/deps` (`libffi`, `glib`, `libslirp`) are present.
- [x] **Milestone 5.2 — Live VM Runner Bridge (`HengeVMBridge.{h,mm}`):**
  - Implemented `HengeVMBridge.{h,mm}` and wired `SessionView.swift` (`CAMetalLayer`, HID modifier & function keys, trackpad gestures) and `HengeLinuxApp.swift` (`SafariSheetView` polling on `10.0.2.4/.henge/open-url` + `/.henge/oauth-done`, `henge_alloc_ledger_exempt_ram()`).
- [x] **Milestone 5.3 — Cached iOS Static Deps (`libffi`, `glib`, `libslirp`), Live Engine Packaging & `CNTVCT_EL0` Suspend Offset:**
  - Wired cached iOS `arm64` static deps (`libffi`, `glib`, `libslirp`, `libintl`, `libpcre2-8`) in `scripts/build_ios_deps.sh`, `ios/project.yml`, and `.github/workflows/ci.yml` (`REQUIRE_UPSTREAM=1`) so `latest-ipa` embeds the full live `HengeVM` engine (`HENGE_HAS_UPSTREAM_ENGINE == 1`).
  - Implemented initial `CNTVCT_EL0` / `CNTPCT_EL0` offset compensation in `host/henge_platform.{h,c}` + `scripts/apply_upstream_patches.py`, and fixed Darwin Clang `.S` symbol labels in `host/henge_brk.S` (`8a63cdd`).
- [x] **Pre-Boot P0/P1 Hardening Pass (`ca83def`, `9e52c66`):**
  - **P0 Boot-Blockers & Runtime Traps:** Aligned `tools/hvsparse.c`, `.github/workflows/ci.yml`, and `HengeVMBridge.mm` with upstream `WindowsiOS`'s `"HVSPARSE"` streaming extent archive + first-boot sparse raw image unpack (`hv_sparse_unpack`); decoupled `CNTVCT_EL0` suspend compensation in `host/henge_platform.c` from `willResignActive` `g_render_paused`; added ARM64 `BRK` mask verification `((instrU32 & 0xFFE0001F) >>> 0) === 0xD4200000`, `try/finally` `Detach`, and `p<reg>` fallback in `ios/Resources/henge-jit.js`; hardened `host/henge_txm_jit.c` (`volatile sig_atomic_t` + signal fence, `henge_txm_is_ptraced()` probe gate, low-VA hold restoration on all error paths, custom `__DATA,__jit_hold` Mach-O section, `vm_allocate` Apple fallback).
  - **P1/P2 Linker, Lifecycle, Input & OAuth Reliability:** Linked `-framework AudioToolbox` after `-lhengelinux` in `ios/project.yml` `OTHER_LDFLAGS`; offloaded `SelfDebugJITClient.prepareSession()` `henge_jit_acquire_pool()` from `@MainActor` via `Task.detached` and eliminated redundant double probes; persisted `HvWinVmConfig` C-strings in `HengeVMBridge.mm` `std::string` ivars, guarded redundant `attachDisplayLayer:`, and lowered untethered RAM cap to `1,536 MiB`; replaced active TCP probes in `guest/henge-xdg-open` with passive `/proc/net/tcp{,6}` `TCP_LISTEN` inspection and fixed `127.0.0.0/8` / `302` / favicon redirect races; added `.asciiCapable`, sticky modifier auto-release, and real 2-finger tap/scroll in `SessionView.swift`, `NSNumber` XPC unboxing in `JITExtensionHandler.swift`, and `-MMD -MP` header dependency generation in `Makefile`.
- [x] **Milestone 5.4 (Track 1) — Embedded `HengeLinuxJITExtension` XPC Handshake & TXM GDB RSP Blesser:**
  - Wired `HengeJITExtensionBridge.{h,mm}` (`NSExtension` `com.apple.ar.viewer` lifecycle + one-shot timeout/cancellation guards) and `SelfDebugJITClient.swift` (App Group `group.io.hengelinux.shared` `pairing.plist` sync + concurrent XPC & `Task.detached` `henge_jit_acquire_pool` loop).
  - Implemented `pairing.plist` lockdown validation, `#if canImport(StikJIT)` / `#if canImport(Idevice)` hooks, and a pure-Swift `10.7.0.1` GDB RSP `vAttach` / `brk #0x69` / `brk #0xf00d` (`_M...,rx` + byte-0 `0x69` 16 KiB page blessing) engine in `ios/JITExtension/JITExtensionHandler.swift` (drop `StikJIT.xcframework` + `idevice.xcframework` into `ios/Frameworks/` for automatic RSD `debugproxy` tunnel creation).
- [x] **Milestone 5.4 (Track 2) — 3D VirtIO-GPU VirGL (`ANGLE Metal`) & Background Suspend:**
  - Implemented VirtIO-GPU 1.0 (`0x1af4:0x1050`) 2D/3D VirGL control-queue command processing (`CTX_CREATE`, `RESOURCE_CREATE_3D`, `CTX_ATTACH_RESOURCE`, `SUBMIT_3D`, `SET_SCANOUT`, `RESOURCE_FLUSH`, `num_capsets` vs `capset_mask`, `virglrenderer` + `ANGLE Metal` probe) in `host/henge_virtio_gpu.{h,c}` and wired `HengeVirtioGpuDevice` lifecycle into `HengeVMBridge.{h,mm}`.
  - Implemented atomic FNV-1a checksummed background VM snapshot serialization (`henge_vm_snapshot_write`/`read` -> `Documents/Machines/ArchLinux/suspend.state`) triggered on `UIApplication.didEnterBackgroundNotification` in `HengeLinuxApp.swift` and verified via `tests/test_core.c`.
- [x] **Milestone 5.5 — Post-5.4 39-File Audit Remediation (`P0`–`P3`) & Physical SideStore Boot Prep:**
  - **P0 Physical-Device Blockers:** Derive `SelfDebugJITClient.extensionIdentifier` dynamically from `Bundle.main.bundleIdentifier` for SideStore/AltStore bundle-ID rewrites; enable `TCP_NODELAY` and batch-pipeline `M<addr>,1:69` writes in `JITExtensionHandler.swift` (`24,576` pages `< 1 s`); preserve byte-0 `0x69` markers in `verify_rx_rw_selftest()` (`off + 4U`) and validate `rw != rx` on `VM_FLAGS_ANYWHERE` in `host/henge_txm_jit.c`; serialize `insertText` HID keystrokes with dwell spacing in `SessionView.swift`; fix the `/usr/local/bin/xdg-open` <-> `/usr/bin/xdg-open` recursion loop and configure `$BROWSER` + network-first ordering in `guest/setup-arch-bridge.sh` + `guest/henge-xdg-open`.
  - **P1 Concurrency, Watchdog & State-Machine Fixes:** Eliminate the multi-vCPU `CNTVCT_EL0` `> 500 ms` jump torn read in `host/henge_platform.c`; replace scalar `owner_ctx_id` with a 32-bit `attached_ctx_mask` bitmask in `host/henge_virtio_gpu.c`; offload first-boot `hv_sparse_unpack()` off `@MainActor` in `HengeVMBridge.mm`; wrap `didEnterBackground` snapshot flush in `UIApplication.beginBackgroundTask`; surface honest staged VirGL UI status until PCIe `0x1af4:0x1050` MMIO/virtqueue routing + `libvirglrenderer.a`/`ANGLE` are linked; dispatch `focusKeyboard` binding updates asynchronously and guard `dismantleUIView` layer detach in `SessionView.swift`; forward non-`SIGTRAP` signals (`C<sigHex>`) in `JITExtensionHandler.swift` + `henge-jit.js`; silence CoreAudio input capture on render pause in `scripts/apply_upstream_patches.py`; and add a `HV_TLB_PAGE_BITS` stamp prerequisite in `Makefile`.
  - **P2/P3 Durability, Performance & Tooling Polish:** Harden `guest/henge-xdg-open` (`127.0.0.0/8` + IPv4-mapped `ipaddress` check, double-unquote + portless `localhost` redirect parsing, `8192`-byte header inspection, `EADDRINUSE` `saw_listener` guard) and `arch-chroot` `/etc/resolv.conf` fallback; verify trap PCs in `henge_jit_trap_handler()` and add `.subsections_via_symbols` in `host/henge_brk.S`; validate 36-char UUIDs in `format_ios_sandbox_tmp_socket()`; call `fsync()`/`F_FULLFSYNC` before `rename()` in `henge_vm_snapshot_write()`; expand GDB RSP `*` RLE in `JITExtensionHandler.swift`; make `didBecomeActive` `UIPasteboard` sync opt-in; restore inline `CNTVCT_EL0` JIT emission in `scripts/apply_upstream_patches.py`; fail closed on truncated `.hvsparse` archives in `tools/hvsparse.c`; use `AAVMF_VARS.fd` templates in `scripts/provision_archlinux_arm64.sh`; hash `.xcode-version` and serialize `release-ipa` in `.github/workflows/ci.yml`; and expand `tests/test_core.c` coverage.
  - **UI File Importer Feature:** Added native `fileImporter` sheet in `HengeLinuxApp.swift` allowing users to import `pairing.plist`, `code.fd`, `vars.fd`, or `archlinux.hvsparse` directly via the iOS document browser into app documents and machine directories, ensuring immediate Files app visibility and zero setup friction.
- [x] **Milestone 5.6 — Automated Pre-Built Arch Linux AArch64 Guest Image & EDK2 Firmware CI (`ubuntu-24.04-arm`) & iOS Container UI:**
  - Added headless non-interactive rootfs builder script (`scripts/build_prebuilt_archlinux_arm64.sh`) that provisions a compact 8 GiB GPT + 256 MiB FAT32 EFI System Partition + ext4 rootfs image, bootstraps Arch Linux ARM (`aarch64`) userland + kernel (`console=tty0 console=ttyAMA0,115200`), prunes unused firmware/docs/locales (`LANG=C.UTF-8` + `fstrim`), installs `guest/setup-arch-bridge.sh`, and packs `archlinux.hvsparse` (~294 MiB, well under GitHub Releases' 2 GiB cap) + 64 MiB `code.fd` + 64 MiB `vars.fd`.
  - Added `.github/workflows/prebuilt-guest-image.yml` on `ubuntu-24.04-arm` (verified green in Run `#44062300353`) publishing `code.fd`, `vars.fd`, `archlinux.hvsparse`, and `SHA256SUMS.txt` directly to the rolling `latest-ipa` Pre-Release.
  - Registered `CFBundleDocumentTypes` + `UTImportedTypeDeclarations` in `ios/project.yml`, seeded `Documents/` folders on launch, added Share Sheet `.onOpenURL` import, and added an interactive **App Container Files (`Documents/`)** list with swipe-to-delete in `SelfDebugJITClient.swift` & `HengeLinuxApp.swift`.
- [x] **Milestone 5.7 — Post-5.6 42-File Audit Remediation (`P1`–`P3`) & Native `systemd-bootaa64.efi` ACPI Boot:**
  - All 28 `P1`–`P3` items documented in [`HANDOVER.md` §5](HANDOVER.md#5-full-repository-42-file-deep-audit--physical-device-boot-log-findings-post-milestone-56--commit-7628e20) landed (`904f7cc` + `0b9287e`, verified via QEMU ACPI boot smoke test in `CI Run #44138237110`): native `systemd-bootaa64.efi` + `startup.nsh` fallback, `-machine virt,gic-version=3,acpi=on` CI check, stale `archlinux.img` deletion on `.hvsparse` re-import, safe trap PC & `SA_RESETHAND` signal chaining, `handleEngineExitReason:` guard, `latest-ipa` release retries, `henge-jit.js` 64 GiB VA bound check, GDB RSP error logging & preamble discard, `atomic_int` console pipe FD, `henge_virtio_gpu_is_virgl_ready()`, FNV-1a corruption & empty-`hvsparse` round-trip tests, cached console regexes, and `UIHingeInteraction` live posture observer.
- [x] **Milestone 5.8 — ARM Generic Timer Clock-Domain Alignment, PL011 UART Input Forwarding & PCIe-Aligned NVRAM (`3d6a8fe`, `40f19cb`, `cf6f1f0`):**
  - Fixed the `CNTVCT_EL0` / `CNTPCT_EL0` clock-domain deadlock in `scripts/apply_upstream_patches.py` by preserving Darwin's `COMMPAGE_TIMEBASE_OFFSET` (`0xfffffc088ull`) alongside `*hengelinux_negative_counter_offset_ptr()` in `core/translate.c` (`translate_counter()`) and aligning `core/dispatch.c` timer deadlines (`timer_due`, `next_due`, `wait_for_interrupt`) to `hv_counter()` (`CI Run #44243183836` green), ensuring EDK2's 10 ms `ArmTimerDxe` interrupt fires immediately on iPhones with non-zero sleep offsets.
  - Wired `henge_forward_hid_to_pl011()` in `ios/Sources/HengeVMBridge.mm` so on-screen and hardware HID key presses are forwarded as ASCII / VT100 escape sequences into `hv_pl011_receive(hv_winvm_board()->uart, ...)` alongside `hv_winvm_key_hid()`.
  - Updated `scripts/build_prebuilt_archlinux_arm64.sh` to configure `systemd-bootaa64.efi` with `timeout 0` and `console-mode keep`, match `HengeVM`'s GPEX PCIe slot layout (`00:01.0` `virtio-net-pci`, `00:02.0` `nvme` `WIN11IOS01`) in `VERIFY_BOOT=1`, and persist QEMU-initialized `verify_vars.fd` into `vars.fd`.
- [x] **Milestone 5.9–5.10 — Interactive Console Polish, Full-Frame Metal Hash & Pre-Configured LXQt Desktop (`5ce42f2`–`dd45fa9`):**
  - Kept `MetalDisplaySurfaceView` permanently first responder with `inputView` suppression for immediate Bluetooth keyboard input, added `usbcore.nousb` + `rcupdate.rcu_cpu_stall_timeout=300` to eliminate initrd xHCI stalls, patched `quick_frame_hash()` in `devices/fb_metal.m` to hash every scanline/qword for instant single-glyph rendering, added `henge-pacman-keyring.service` + `pacman.conf` `NoExtract`, and pre-configured `/etc/X11/xorg.conf.d/10-fbdev.conf`, `/etc/sddm.conf.d/hengelinux.conf` (`vt2` autologin), and `/usr/local/bin/henge-install-desktop`.
- [x] **Milestone 5.11 — Native Static C `/dev/uinput` HID Bridge, Editable Guest RAM & Full Special-Key Strip (`4809648`–`7319ac4`):**
  - Added user-editable **Guest RAM (MiB)** controls (`512`–`10,240 MiB` numeric field, stepper, slider, quick-pick chips) in `HengeLinuxApp.swift` and removed hardcoded silent `1,664 MiB` clamping in `HengeVMBridge.mm`.
  - Replaced Python guest scripts with a zero-dependency static ARM64 C binary (`guest/henge_dual_console.c`) that launches a direct interactive root login shell (`/bin/bash`), runs a stateful OSC `9999` parser, announces `HENGE_HID_READY` (gated in `host/henge_platform.{h,c}` + `HengeVMBridge.mm` so UEFI and older images never receive OSC bytes), and creates separate `/dev/uinput` `HengeLinux Virtual Keyboard` and `HengeLinux Virtual Tablet` devices for full X11/LXQt mouse, touch, scroll, and keyboard input even with `usbcore.nousb`.
  - Expanded `SessionView.swift`'s modifier strip to include all special keys (`Esc`, `Tab`, `Bck`, `Del`, `Shift`, `Ctrl`, `Alt`, `Super`, `Caps`, arrows, `Home`, `End`, `PgUp`, `PgDn`, `Ins`, `Prnt`, `ScrLk`, `Pause`, `Menu`, `F1`–`F12`, `Paste`, `CAD`) plus full `F1`–`F12` / `Insert` PL011 escape sequences in `HengeVMBridge.mm`.

### Phase 6: Multi-Distro ARM64 Linux & iOS 18.0–27+ Generalization (`v0.2.0` Target) — **COMPLETED (Milestones 6.1–6.5 Landed)**
*(Full architectural specification, coupling audit, and cross-matrix verification criteria in Section 7 below.)*
- [x] **Milestone 6.1 (Phase A) — iOS 18.0 Deployment Floor & Unified Dual-Mode JIT:** Lowered `ios/project.yml`, `Makefile`, and `scripts/build_ios_deps.sh` to `IOS_MIN_VERSION ?= 18.0` (`otool -l` `LC_BUILD_VERSION` `minos 18.0` verified in CI); added `com.apple.developer.kernel.extended-virtual-addressing` + CI ad-hoc entitlement signing; implemented `HENGE_JIT_MODE_CLASSIC` (`CS_DEBUGGED` + `vm_remap` + `vm_protect(RX)` + mandatory `verify_rx_rw_selftest()`) alongside `HENGE_JIT_MODE_TXM_BROKER` (making `brk #0x69` optional for stock StikDebug `universal.js`) and relaxed `hv_jit_region_attach()` TXM VA enforcement in `scripts/apply_upstream_patches.py`; added `stikdebug://enable-jit` deep-linking, `LC_HOME_PATH` LiveContainer detection, `os_proc_available_memory()` live Jetsam sizing, adaptive `192`/`256`/`384 MiB` JIT pools, JIT Strategy Override picker, and iOS 18 attach-detach XPC mode in `JITExtensionHandler.swift`.
- [x] **Milestone 6.2 (Phase B) — Multi-VM Architecture, Dormant VirtIO Wiring & Interactive Serial Terminal:** Added `ios/Sources/VMStore.swift` (`Documents/Firmware/`, `Documents/Machines/<ID>/vm.json`, automatic legacy `ArchLinux` migration, multi-VM create/select/delete UI, `.raw`/`.qcow2`/`.iso` UTIs); parameterized `HengeVMBridge.{h,mm}` with per-VM paths and device flags; patched `devices/virtio_input.{h,c}` (`HV_VINPUT_TABLET` `EV_ABS` + `CFG_ABS_INFO`), `devices/winvirt.{h,c}` (attached `vinput_kbd`, `vinput_tab`, optional `vblk1`, toggleable `xhci`), `devices/acpi.{h,c}` (toggleable `SPCR` while keeping `DBG2`), and `host/winvm.{h,c}` (unified HID/tablet routing to `virtio-input` + `xhci`); added interactive `ttyAMA0` terminal tab (`InteractiveSerialTerminalView`) in `SessionView.swift`.
- [x] **Milestone 6.3 (Phase C) — Streaming QCOW2 Unpacker, `CIDATA` NoCloud Seeder & APFS Storage Tools:** Added in-process streaming C QCOW2 v2/v3 unpacker (`host/henge_qcow2.{h,c}`: zlib compressed/uncompressed/zero clusters, Extended L2 subclusters, fail-closed encrypted/backing rejection -> APFS sparse raw), magic-byte image classifier (`"HVSPARSE"`, `"QFI\xfb"`, `"CD001"`, raw), APFS `clonefile(2)` VM cloning, and `F_PUNCHHOLE` disk compaction; added 2 MiB FAT16 `CIDATA` NoCloud seed generator (`host/henge_cidata.{h,c}`); wired magic-byte importer, background QCOW2 unpacking (`HengeVMBridge.mm`), Quick Create distro hints, blank sparse disk creation, `CIDATA` sheet, and Clone/Compact actions into `VMStore.swift` and `HengeLinuxApp.swift` with full unit test coverage in `tests/test_core.c`.
- [x] **Milestone 6.4 (Phase D) — Portable `musl` Guest Additions & Parameterized CI Distro Profiles:** Consolidated `dual-console`, `xdg-open`, and `clipboard` into single-binary multi-call C `guest/henge_guest_agent.c` paired with strict-POSIX `#!/bin/sh` `guest/install.sh` (`systemd`/`OpenRC`/`runit`, preserving existing network managers, conditional `10-fbdev.conf`); patched `host/share.{h,c}` + `ios/project.yml` + `HengeVMBridge.mm` to serve guest tools offline at `http://10.0.2.4/.henge/guest-tools/`; added parameterized multi-distro `scripts/build_guest_image.sh` (`arch`, `debian`, `alpine`, `void`) and wired `workflow_dispatch` profile selection into `.github/workflows/prebuilt-guest-image.yml` and CI validation into `.github/workflows/ci.yml`.
- [x] **Milestone 6.5 (Phase E) — 2D-First `virtio-gpu` KMS Display & Linux `xhci.c` Hardening:** Extended `host/henge_virtio_gpu.{h,c}` with 2D BGRA8/BGRX8 pixel buffers, scatter-gather backing tables, `TRANSFER_TO_HOST_2D` RGBA/RGBX->BGRA/BGRX dirty-rect blitting, VESA EDID 1.4 synthesis, and scanout frame accessors (covered in `tests/test_core.c`); patched `devices/fb_display.{h,c}` (`hv_fb_display_set_host_buffer()`), `devices/winvirt.{h,c}` + `host/winvm.{h,c}` (PCIe `0x1af4:0x1050` 2D KMS + EDID wiring), and `devices/xhci.c` (Linux `xhci_hcd` CRCR CS/CA `CC_CMD_RING_STOPPED` + deferred MSI-X delivery); added `2D VirtIO-GPU KMS (EDID + Metal)` display backend selection in `SelfDebugJITClient.swift`, `HengeVMBridge.mm`, and `HengeLinuxApp.swift`.

---

## 5. Build & Verification Matrix

| Environment | Commands | Output Artifacts |
| :--- | :--- | :--- |
| **Linux PC (Ubuntu / Arch)** | `make HV_TLB_PAGE_BITS=12 test-core hvsparse`<br>`make HV_TLB_PAGE_BITS=14 test-core hvsparse`<br>`make prebuilt-guest-image` *(or `bash scripts/provision_archlinux_arm64.sh`)* | `build/test_core`, `build/hvsparse`, `build/prebuilt/archlinux.hvsparse` (or `work/archlinux.hvsparse`) |
| **Intel (`x86_64`) MacBook** *(macOS 26 / Xcode 26)* | `make test-core hvsparse ios-lib`<br>`xcodegen generate --spec ios/project.yml`<br>`xcodebuild -project ios/HengeLinux.xcodeproj -scheme HengeLinux -configuration Release -sdk iphoneos CODE_SIGNING_ALLOWED=NO build` | `build/ios/libhengelinux.a`, `HengeLinux.app` (sideload via SideStore / AltStore) |
| **Apple Silicon Mac** *(M1–M5, Xcode 26/27)* | Same as Intel MacBook + `xcrun devicectl device install app --device <UDID> ...` | Signed `HengeLinux.app` installed directly over USB/Wi-Fi |
| **GitHub Actions CI & Releases** *(No local Mac needed)* | `.github/workflows/ci.yml` + `.github/workflows/prebuilt-guest-image.yml` + `.github/workflows/release.yml` | Versioned [Releases](https://github.com/venim1103/henge-linux/releases) or rolling **Nightly (`latest-ipa`)** ([`HengeLinux-unsigned.ipa`](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/HengeLinux-unsigned.ipa), [`archlinux.hvsparse`](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/archlinux.hvsparse), [`code.fd`](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/code.fd), [`vars.fd`](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/vars.fd)) |

---

## 6. Guest Artifact, StikDebug JIT & `pairing.plist` Provisioning Guide

*(See [`docs/SETUP.md`](docs/SETUP.md) for the complete end-user walkthrough.)*

Four files are used to boot Arch Linux in `HengeLinux` on iOS: `code.fd`, `vars.fd`, `archlinux.hvsparse`, and `henge-jit.js` (for StikDebug TXM JIT), plus optional `pairing.plist`.

### 6.1 Where Each File Comes From

| File | Required | Where to Get It |
| :--- | :--- | :--- |
| `code.fd` & `vars.fd` | **Yes** | Download directly from [Releases](https://github.com/venim1103/henge-linux/releases) or the rolling [Nightly (`latest-ipa`)](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa) pre-release, or generate locally via `make prebuilt-guest-image` / `scripts/provision_archlinux_arm64.sh`. |
| `archlinux.hvsparse` | **Yes** | Download directly from [Releases](https://github.com/venim1103/henge-linux/releases) or [Nightly (`latest-ipa`)](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa) (~294 MiB pre-configured Arch Linux ARM64 image), or build locally via `make prebuilt-guest-image` / `scripts/provision_archlinux_arm64.sh`. |
| `henge-jit.js` | **Yes** *(StikDebug)* | Download [`ios/Resources/henge-jit.js`](https://raw.githubusercontent.com/venim1103/henge-linux/main/ios/Resources/henge-jit.js) into **Files ▸ On My iPhone ▸ StikDebug**, then **long-press `HengeLinux` -> Assign Script -> `henge-jit.js`** in StikDebug. |
| `pairing.plist` | **Optional** *(In-App JIT)* | Exported from your iPhone over USB using `libimobiledevice` (`idevicepair pair` / `idevicepair validate`) or [`idevice_pair`](https://github.com/jkcoxson/idevice_pair), or reused from your existing SideStore / StikDebug pairing file. |

### 6.2 Step-by-Step: Local Build of `code.fd`, `vars.fd`, and `archlinux.hvsparse`

1. **Install prerequisites & build the `hvsparse` packer:**
   - **macOS:**
     ```bash
     brew install qemu
     make hvsparse
     ```
   - **Arch Linux / Debian / Ubuntu:**
     ```bash
     # Arch: sudo pacman -S qemu-system-aarch64 edk2-aarch64
     # Debian/Ubuntu: sudo apt install qemu-system-arm qemu-efi-aarch64
     make hvsparse
     ```
2. **Run the Arch Linux provisioner:**
   ```bash
   ./scripts/provision_archlinux_arm64.sh
   ```
   - Automatically downloads `archboot-...-aarch64-ARCH-latest-aarch64.iso`, verifies its SHA-256 checksum, creates 64 MiB `work/code.fd` and `work/vars.fd`, and boots the Archboot installer over your terminal console.
3. **Complete the Archboot installation inside QEMU:**
   - Run `setup` at the Archboot prompt and install Arch Linux onto `/dev/nvme0n1` with a GPT EFI System Partition (`/boot` or `/boot/efi`).
   - Include `console=tty0 console=ttyAMA0,115200` on the bootloader kernel command line so output renders on both the iOS Metal display (`tty0`) and serial debug logs (`ttyAMA0`).
   - Copy `guest/setup-arch-bridge.sh` and `guest/henge-xdg-open` into the guest and run `sudo ./setup-arch-bridge.sh` to configure VirtIO-Net DHCP (`10.0.2.15`), `$BROWSER`, and Safari OAuth/Passkey redirects.
   - Run `poweroff` inside the guest; `provision_archlinux_arm64.sh` then runs `./build/hvsparse pack work/archlinux.img work/archlinux.hvsparse`.
4. **Import onto iPhone / iPad:**
   - Transfer `work/code.fd`, `work/vars.fd`, and `work/archlinux.hvsparse` to your iOS device (via AirDrop, iCloud Drive, or USB Finder) and tap **Import Guest Files (hvsparse / code.fd / vars.fd)...** inside `HengeLinux`.

### 6.3 Exporting `pairing.plist` for In-App TXM JIT

- **macOS:** `brew install libimobiledevice && idevicepair pair && cp "/var/db/lockdown/$(idevice_id -l | head -n1).plist" ~/Desktop/pairing.plist`
- **Linux:** `sudo apt install libimobiledevice-utils && idevicepair pair && sudo cp "/var/lib/lockdown/$(idevice_id -l | head -n1).plist" ~/pairing.plist && sudo chown $USER ~/pairing.plist`
- **Windows / Cross-Platform GUI:** Use [`idevice_pair`](https://github.com/jkcoxson/idevice_pair) (the official SideStore / StikDebug pairing generator) to export `pairing.plist` or `.mobiledevicepairing`, then import it in `HengeLinux` via **Import pairing.plist / .mobiledevicepairing...**.

### 6.4 Automated Pre-Built Guest Image via GitHub Actions (Milestone 5.6–5.11 Architecture)

To eliminate manual QEMU provisioning on a desktop computer, Milestones 5.6–5.11 provide an automated `ubuntu-24.04-arm` GitHub Actions pipeline:
1. **Firmware Packaging & NVRAM Initialization:** Extracts `/usr/share/AAVMF/AAVMF_CODE.fd` -> `code.fd` (64 MiB) and `/usr/share/AAVMF/AAVMF_VARS.fd` -> `vars.fd` (64 MiB), then persists the QEMU-initialized `Boot0000` NVRAM written during the `VERIFY_BOOT=1` smoke test back into `vars.fd`.
2. **Non-Interactive Rootfs & ESP Provisioning (`scripts/build_prebuilt_archlinux_arm64.sh`):**
   - Allocates a sparse raw disk image (`archlinux.img`), partitions GPT (`256 MiB` `EFI System` FAT32 + `ext4` rootfs), formats filesystems, and extracts the official Arch Linux ARM (`ArchLinuxARM-aarch64-latest.tar.gz`) rootfs.
   - Installs Arch Linux ARM's native `systemd-bootaa64.efi` as `EFI/BOOT/BOOTAA64.EFI`, compiles the zero-dependency static ARM64 `guest/henge_dual_console.c` binary into `/usr/local/bin/henge-dual-console`, configures `/etc/fstab`, `/boot/loader/loader.conf` (`timeout 0`, `console-mode keep`), `/boot/loader/entries/arch.conf`, `/boot/startup.nsh`, `/etc/modules-load.d/uinput.conf`, `/etc/X11/xorg.conf.d/10-fbdev.conf`, `/etc/sddm.conf.d/hengelinux.conf`, `/usr/local/bin/henge-install-desktop`, and executes `guest/setup-arch-bridge.sh` inside the rootfs.
   - Runs a headless QEMU AArch64 ACPI 6.3 boot smoke test (`-machine virt,gic-version=3,acpi=on` with `00:01.0` `virtio-net-pci` and `00:02.0` `nvme` `WIN11IOS01` matching `HengeVM`) to verify UEFI -> `BOOTAA64.EFI` -> Linux kernel serial entry before packing `archlinux.img` into `archlinux.hvsparse`.
3. **Release Publishing:** Uploads `code.fd`, `vars.fd`, and `archlinux.hvsparse` (plus `SHA256SUMS.txt`) to the rolling `latest-ipa` GitHub Pre-Release alongside `HengeLinux-unsigned.ipa`.

---

## 7. Phase 6 Technical Design: Multi-Distro ARM64 Linux & iOS 18.0–27+ (`v0.2.0`)

An architectural audit of `main` (`v0.1.0`) established two key enablers: (1) the core ARM64-to-ARM64 DBT and Stage-1 software MMU (`core/translate.c`, `core/mmu.c`, `core/sysreg.c`) are already distribution-agnostic, and none of the six Swift UI files call compile-time iOS 26-only APIs (`UIHingeInteraction` is already dynamically guarded via `NSClassFromString`); (2) `Makefile` already compiles upstream `devices/virtio_input.c` and `devices/virtio_blk.c` into `libhengelinux.a`, awaiting PCIe bus attachment.

### 7.1 Decoupling Inventory (Arch Linux & iOS 26+ Lock-Ins)

| Layer / File | Current `v0.1.0` Coupling | Phase 6 Target Architecture |
| :--- | :--- | :--- |
| `ios/project.yml`, `Makefile`, `scripts/build_ios_deps.sh` | Hardcoded `deploymentTarget: "26.0"`, `-mios-version-min=26.0`, and iOS 26 static dep archives; UTIs limited to `.hvsparse`/`.fd`/`.img`. | Parameterize `IOS_MIN_VERSION ?= 18.0` across XcodeGen, `Makefile`, and `build_ios_deps.sh` (asserting `otool -l` `LC_BUILD_VERSION` `minos 18.0` in CI); add `.raw`, `.qcow2`, `.iso` UTIs and `LSApplicationQueriesSchemes: [stikdebug]`. |
| `host/henge_txm_jit.{h,c}`, `scripts/apply_upstream_patches.py`, `JITExtensionHandler.swift` | Requires `P_TRACED` + `brk #0x69` (`0xE0000069`) + `brk #0xf00d` and unconditionally enforces `[4 GiB, 64 GiB)` in `hv_jit_region_attach()`. | Runtime dual-mode JIT (`CLASSIC` vs. `TXM_BROKER`) + user override (`Auto / Classic / TXM`), optional `brk #0x69` for stock StikDebug `universal.js`, and iOS 18 attach-detach XPC mode. |
| `ios/Sources/HengeVMBridge.{h,mm}`, `SelfDebugJITClient.swift`, `HengeLinuxApp.swift` | Hardcoded `Documents/Machines/ArchLinux/`, single `cfg.disk0`, Arch-specific labels, and `physicalMemory`-based RAM cap. | `VMStore` managing `Documents/Machines/<UUID>/vm.json`, shared `Documents/Firmware/`, secondary `disk1` (ISO/seed), `os_proc_available_memory()` live Jetsam sizing, and automatic legacy `ArchLinux` migration. |
| `devices/winvirt.c`, `devices/acpi.c` (via `apply_upstream_patches.py`) | Only `virtio_net`, `nvme`, `xhci` (causes 90 s Linux stall), `hda`, and `ramfb` attached; ACPI `SPCR` redirects `/dev/console` to `ttyAMA0`. | Attach dormant `virtio_input.c` (`00:05.0`/`00:06.0`), secondary `virtio_blk.c` (`00:07.0`), and 2D-first `henge_virtio_gpu.c` (`00:08.0`); make `xhci` (`00:03.0`) and ACPI `SPCR` toggleable per VM. |
| `guest/henge_dual_console.c`, `guest/henge-xdg-open`, `guest/setup-arch-bridge.sh` | Hardcoded Arch banner, `systemd`-only service units, and `python3`-dependent `henge-xdg-open`. | Optional static `aarch64-linux-musl` multi-call `henge-guest-agent` + POSIX `#!/bin/sh` `install.sh` (`systemd`/`OpenRC`/`runit`), served offline from `http://10.0.2.4/.henge/guest-tools/`. |

### 7.2 Unified iOS 18.0 & iOS 26+ Dual-Mode JIT Architecture

Because `pthread_jit_write_protect_np()` is unavailable on iOS and single-mapping `RWX` fails with `KERN_PROTECTION_FAILURE`, **both iOS 18 and iOS 26+ use split W^X dual-mapping via Mach `vm_remap`** (`rx_base` + `rw_base`, already expected by upstream `hv_jit_region_attach()`). What changes across OS generations is how `VM_PROT_EXECUTE` is authorized:

1. **`HENGE_JIT_MODE_CLASSIC` (`os_major < 26`, all Apple Silicon chips including A15+/M2+ on iOS 18):**
   - Immediately `vm_deallocate` the `__DATA,__jit_hold` reservation at startup (reclaiming 384 MiB of virtual address space).
   - Once any JIT enabler (`StikDebug`, `SideJITServer`, `JITStreamer 2.0`, `AltJIT`, or `HengeLinuxJITExtension` in attach-detach mode) sets persistent `CS_DEBUGGED`, allocate an anonymous RW buffer (`vm_allocate` / `mmap`), mirror it via `vm_remap(..., copy = FALSE, VM_INHERIT_NONE)`, flip the RX alias with `vm_protect(..., VM_PROT_READ | VM_PROT_EXECUTE)`, and validate via `verify_rx_rw_selftest()` (guarded by a `UserDefaults` crash sentinel).
   - Relax `hv_jit_region_attach()` in `scripts/apply_upstream_patches.py` so `[4 GiB, 64 GiB)` low-VA enforcement applies **only** in TXM broker mode, keeping `rw != NULL && rw != rx` universal.
2. **`HENGE_JIT_MODE_TXM_BROKER` (`os_major >= 26` with TXM, or fallback on pre-TXM iOS 26+ firmware anomalies):**
   - Detect TXM via `os_major >= 26` + `getenv("HAS_TXM")` / `/System/Volumes/Preboot/**/usr/standalone/firmware/FUD/Ap,TrustedExecutionMonitor.img4`.
   - **Pre-TXM iOS 26+ Guard:** Never trust `CS_DEBUGGED` or `mprotect == 0` alone (pre-TXM M1 iPads on iPadOS 26.5.2 have been observed returning `0` from `mprotect` while faulting on JIT writes). Always run `verify_rx_rw_selftest()`, escalate to `TXM_BROKER` on failure, and expose a **JIT Strategy Override** (`Auto / Classic / TXM Broker`) in launcher settings.
   - **Native StikDebug `universal.js` Compatibility:** Drop the hard requirement that `brk #0x69` (`henge_jit26_probe`) return `0xE0000069`; when `P_TRACED` is verified, invoke `brk #0xf00d` (`x16 = 1` prepare, `x16 = 0` detach) directly so stock `universal.js` works out of the box alongside `henge-jit.js`.
3. **One-Tap StikDebug Deep-Linking & LiveContainer Awareness:**
   - Launch `stikdebug://enable-jit?bundle-id=<BundleID>&pid=<pid>` on iOS 18 (omitting `script-name`) and append `&script-name=universal.js` on iOS 26+ TXM.
   - Detect `getenv("LC_HOME_PATH") != nil` to disable the embedded `.appex` inside LiveContainer and route directly to StikDebug.

### 7.3 iOS 18.0 Memory Budgets, Entitlements & Jetsam Sizing

- **Entitlements & Sideloading:** Add `com.apple.developer.kernel.extended-virtual-addressing` alongside `com.apple.developer.kernel.increased-memory-limit` in `ios/HengeLinux.entitlements`, embed a placeholder ad-hoc signature (`codesign --force --sign - --entitlements ...`) in CI so AltStore Classic 2.2+, Impactor, and Xcode Personal Team preserve entitlements, and document the one-time **GetMoreRam** App ID step for free-account SideStore users.
- **Live Jetsam Budgeting (`os_proc_available_memory()`):** Replace static `ProcessInfo.processInfo.physicalMemory` caps with live `<os/proc.h>` `os_proc_available_memory()` queries, computing safe default guest RAM as `max(512 MiB, floor((avail − jitPoolBytes − 576 MiB) / 128 MiB) × 128 MiB)`.
- **Adaptive JIT Pool Sizing:** Scale the JIT code cache by device memory tier rather than a fixed `384 MiB`: **`192 MiB`** on ≤4 GB devices (~2.1 GiB ceiling -> ~1,280–1,408 MiB safe guest RAM), **`256 MiB`** on 6 GB devices, and **`384 MiB`** on ≥8 GB devices.
- **Commpage Timebase Sanity Check:** Verify once at boot that the Darwin commpage (`_COMM_PAGE64_BASE_ADDRESS + 0x088` / `+0x090`) matches `mach_absolute_time()`, falling back cleanly to `hv_counter()` if a future XNU release shifts offsets.

### 7.4 Virtual Motherboard Expansion for Unmodified Distributions

| PCIe Slot / Device | Phase 6 Wiring & Role |
| :--- | :--- |
| `00:01.0` `virtio-net` (`1af4:1041`) | Existing `libslirp` NAT (`10.0.2.15`, gateway `10.0.2.4`, DNS `10.0.2.3`). |
| `00:02.0` `nvme` (`1b36:0010`) | Existing primary NVMe 1.4 root disk (`disk0.img`). |
| `00:03.0` `xhci` (`1b36:000d`) | **Toggleable per VM (`enable_xhci: false` default for Linux):** Eliminates the 90 s `xhci_hcd` initrd stall on unmodified ISOs/cloud images without `usbcore.nousb`; Phase E patches `devices/xhci.c` for Linux `xhci_hcd` ring compliance. |
| `00:04.0` `hda` (`8086:2668`) | Existing Intel ICH6 duplex HD Audio (`CoreAudio`). |
| `00:05.0` & `00:06.0` `virtio-input` (`1af4:1052`) | **Attach dormant `devices/virtio_input.c`:** Separate Virtual Keyboard + Absolute Tablet PCIe devices providing native `/dev/input/event*` to X11, Wayland, and VTs on Debian, Ubuntu, Fedora, Arch, openSUSE, and Void. |
| `00:07.0` `virtio-blk` (`1af4:1042`) / `virtio-scsi` | **Attach dormant `devices/virtio_blk.c`:** Optional read-only `disk1` for `CIDATA` NoCloud seeds and isohybrid ARM64 Live/Netinstall ISOs (with 2048-byte logical sectors or minimal read-only `virtio-scsi` CD-ROM for pure El Torito optical ISOs). |
| `00:08.0` `virtio-gpu` (`1af4:1050`) | **Phase E 2D-First KMS:** Wire `host/henge_virtio_gpu.c` (`RESOURCE_CREATE_2D`, `SET_SCANOUT`, `RESOURCE_FLUSH`, `EDID`) into `fb_metal.m` for native `/dev/dri/card0` `modesetting`, dynamic iPhone/iPad resolutions, and software Wayland (`WLR_RENDERER=pixman`) ahead of VirGL 3D. |
| PL011 UART (`0x0900_0000`) + ACPI `SPCR` | Upgrade `DebugConsoleSheetView` into an **interactive VT100 `ttyAMA0` terminal tab** in `SessionView`, and make ACPI `SPCR` toggleable per VM (`enable_acpi_spcr`) so desktop ISOs default `/dev/console` to `tty0` while `DBG2` stays active. |

### 7.5 Multi-VM Sandbox Layout, Streaming QCOW2 & Three-Track Distro Onboarding

- **Per-VM Sandbox Hierarchy:**
  - `Documents/Firmware/{edk2-aarch64-code.fd, edk2-aarch64-vars-template.fd}` — Shared read-only UEFI code and clean NVRAM template.
  - `Documents/Machines/<VM-UUID>/vm.json` — `Codable` manifest (`id`, `name`, `distroTag`, `ramMiB`, `cpuCount`, `jitPoolMiB`, `gpuBackend`, `enableVirtioInput`, `enableXhci`, `enableAcpiSpcr`, `primaryDisk`, `secondaryMedia`, `sharedDir`, `cloudInit`).
  - `Documents/Machines/<VM-UUID>/{vars.fd, disk0.img, seed.img, suspend.state, boot.log}` — Isolated per-VM NVRAM (APFS-cloned), sparse raw disk, optional seed/ISO, snapshot metadata, and serial log. Legacy `Documents/Machines/ArchLinux/` directories auto-migrate to `vm.json` on first launch with zero data loss.
- **Native Streaming QCOW2 Unpacker (`host/henge_qcow2.{h,c}`):** Parses Big-Endian QCOW2 v2/v3 headers (`"QFI\xfb"`), Extended L2 subclusters, and zlib (`-lz`) / optional zstd compressed clusters directly into an `ftruncate`-sized APFS sparse `disk0.img` off `@MainActor` with constant scratch memory and strict bounds checks; fails closed on encrypted/backing-file images. Importer classifies files by **magic bytes** (`"HVSPARSE"`, `"QFI\xfb"`, `"CD001"` at `0x8001`, raw), handling Ubuntu's QCOW2-formatted `.img` files seamlessly. Enables instant APFS `clonefile(2)` VM cloning and `F_PUNCHHOLE` compaction.
- **Three-Track Onboarding & Distro Defaults:**
  1. **Official Cloud Images + On-Device `CIDATA` Seeder:** Synthesize a 2 MiB read-only FAT16 volume labeled `CIDATA` (`/meta-data`, `/user-data`, `/network-config`) attached as `disk1` to provision unmodified official ARM64 cloud images offline:
     - **Debian 13 (Trixie):** Default to `debian-13-generic-arm64.qcow2` (avoiding stripped `genericcloud` and `cloud-init`-free `nocloud`).
     - **Ubuntu 24.04 / 26.04 LTS:** Official `server-cloudimg-arm64.img` (magic-byte detected as QCOW2).
     - **Fedora Cloud Base:** Enforce `>= 8 GiB` sparse virtual disk (5 GiB base image); preserves Btrfs + SELinux enforcing.
     - **Alpine Linux:** Official `nocloud_alpine-*-aarch64-uefi-cloudinit-r0.qcow2` (`tiny-cloud`, user `alpine`; recommend `linux-lts` over `linux-virt` for desktop workloads).
     - **openSUSE:** Tumbleweed Minimal-VM Cloud and Leap 16.1 UEFI ARM64 (both 4 KiB and 64 KiB kernels boot under `HV_TLB_PAGE_BITS=12`).
  2. **Standard ARM64 Live / Netinstall ISOs:** Create blank APFS sparse `disk0.img`, attach any `.iso` on `disk1`, install onto `/dev/nvme0n1` via Metal or interactive `ttyAMA0` tab, and eject `disk1` (covers NixOS, Gentoo, Kali, Rocky/AlmaLinux, Void Live, Archboot).
  3. **Parameterized CI Prebuilt Profiles (`scripts/build_guest_image.sh --profile <name>`):** Curated `.hvsparse` images for rootfs-only distros (**Arch Linux ARM** and **Void Linux** `glibc`/`musl`).

### 7.6 Portable `musl` Guest Additions (`henge-guest-agent`)

Unmodified distributions require zero guest software once `virtio-input` and interactive `ttyAMA0` are active. Optional host integrations (Safari OAuth/Passkeys, clipboard sync, WebDAV helper, and serial-to-`uinput` fallback) consolidate into a single static `aarch64-linux-musl` multi-call C binary (`henge-guest-agent` with `xdg-open`, `dual-console`, and `clipboard` subcommands) plus a POSIX `#!/bin/sh` `install.sh` that auto-detects `systemd`, `OpenRC`, or `runit`, preserves existing network managers (`NetworkManager`, `netplan`, `ifupdown`), writes `10-fbdev.conf` only when `/dev/dri/card0` is absent, and installs offline via `curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh | sudo sh`.

### 7.7 Phase 6 Cross-Matrix Verification Criteria

| Test Axis | Acceptance Criteria |
| :--- | :--- |
| **Linux & macOS CI** | `test_core` covers QCOW2 v2/v3 (zlib, zero, unaligned) round-trips, FAT16 `CIDATA` structure, `vm.json` legacy migration, and `aarch64-linux-musl` static build of `henge-guest-agent`. macOS CI verifies `otool -l` `LC_BUILD_VERSION` `minos 18.0` across `libhengelinux.a`, all `ios/deps/*.a`, and `HengeLinux.app`. |
| **iOS 18 Hardware** | 4/6 GB and 8 GB iOS 18 devices activate `CLASSIC` dual-map JIT via `stikdebug://enable-jit` (no `script-name`), pass `verify_rx_rw_selftest()`, bound RAM via `os_proc_available_memory()`, and survive VM stop/reboot without re-attaching. |
| **iOS 26+ & LiveContainer** | TXM hardware (iOS 26/27) passes with stock StikDebug `universal.js`; pre-TXM iOS 26+ hardware escalates cleanly if `mprotect` selftest fails; LiveContainer (`LC_HOME_PATH`) skips `.appex` and routes via `stikdebug://`. |
| **Multi-Distro QEMU ACPI 6.3 & iPhone** | Unmodified Debian 13, Ubuntu 24.04/26.04, Fedora Cloud, Alpine `nocloud`, openSUSE, Arch, Void, and a stock ARM64 Live/Netinstall ISO boot with `-machine virt,gic-version=3,acpi=on`, obtain `10.0.2.15` DHCP, receive `virtio-input` + interactive `ttyAMA0` input, and isolate per-VM `vars.fd` NVRAM. |

---

## 8. Phase 7 (`v0.3.0` Shipped): Two-Tier Metal GPU Acceleration & 4-Tab iOS UI Overhaul

Phase 7 (`v0.3.0`) implements the full blueprint in [`docs/HengeLinux v3.0 GPU Architecture.pdf`](docs/HengeLinux%20v3.0%20GPU%20Architecture.pdf) and has been verified end-to-end on physical Apple Silicon iPhone hardware (iPhone 16 Pro / A18 Pro):

- **Phase 0.3.0-A (Enhanced 2D VirtIO-GPU KMS):** Unified `HengeVirtioGpuDevice` ownership, native alpha-blended Metal hardware cursor quad, `TRANSFER_TO_HOST_2D` dirty-rect partial uploads, 60 Hz frame-hash bypass, and OLED Screen Saver local Metal presentation pause.
- **Phase 0.3.0-B1 & B2 (Async VirGL 3D Metal Stack):** Dedicated `8 MiB`-stack `virgl_thread` (`host/henge_virgl_worker.{h,c}`), heap-owned `virgl_renderer_callbacks`, cross-compiled static `arm64-apple-ios18.0` **ANGLE** (`chromium/7578`), **libepoxy** `1.5.10`, and **libvirglrenderer** `1.2.0` (`scripts/build_ios_gpu_deps.sh`, `scripts/patch_gpu_deps.py`), `SUBMIT_3D` 32B virtqueue payload alignment, `4096` resources + 1D `PIPE_BUFFER` support, and empirical ES 3.0 `GL_CLAMP_TO_BORDER` / `GL_MIRROR_CLAMP_TO_EDGE` probe + in-place `henge_virgl_sanitize_cmd_stream()` wrap-mode sanitizer.
- **Phase 0.3.0-C (Zero-Copy Surfaces, Shader Cache & Governance):** 2-slot RAII `IOSurfaceRef` + `MTLSharedEvent` swapchains (`host/henge_gpu_surface.{h,c}`), explicit sRGB encoding, bounded `64 MiB` LRU disk shader cache, Jetsam VRAM budgets (`256 / 512 / 1,024 MiB` + `320 MiB` floor), thermal step-down pacing (`.serious` → `40 Hz`, `.critical` → `30 Hz`), `120 Hz` ProMotion EDID, `4K UHD` external preset, and `num_scanouts = 2`.
- **Phase 0.3.0-D (4-Tab iOS UI Overhaul & Wayland Desktop):** Four-tab SwiftUI launcher (**Machines**, **Hardware**, **Images & Disks**, **Information**), unified `HengeStatusTone` semantic colors, overflow-safe `SessionView` top bar, Live Performance HUD Pill, 5-frame 3D Crash-Sentinel Recovery Banner, Saved Log tail viewer, dark-grey native app icon (`scripts/make_icon.swift`), and `henge-install-desktop [--wayland|--x11]` (`labwc` + LXQt Wayland GLES2 or Openbox/Xorg + SDDM).
- **`v0.3.1` Native OpenGL ES 3.0, `wgpu` GPU & Stability Hardening:** Unlocked native guest **OpenGL ES 3.0** + `GL_ARB_uniform_buffer_object` (`max_uniform_blocks` `12 → 13`), patched `virglrenderer` `use_integer()` + GLES 3.0 `signed/unsigned_int_bitmask` for ANGLE Metal integer vertex attributes (`wgpu`/WordCraft), added `GL_KHR_debug` error logging, isolated shared `egl_blit_ctx` with `alloc_generation` + pre-resize teardown + `IOSurfaceGetID()` caching, disabled ANGLE ES 3.0 dual-source blending (`max_dual_source_render_targets = 0` + `VIRGL_OBJECT_BLEND` sanitizer), added tiered Jetsam VRAM floor (`320 MiB` large / `64 MiB` critical), `16,384`-entry `ATTACH_BACKING` + 1D staging buffer VRAM exemption, non-blocking `poll(POLLOUT)` console `stderr` capture (`0x8BADF00D` fix), async `SerialTerminalCanvasView` responder coalescing, Ubuntu rotation scanout/`simpledrm` isolation & `ttyAMA0` repeat-key fixes, opt-in `num_scanouts = 2`, `stop_requested = 0` multi-boot reset, full Ubuntu/Debian LXQt menu packages, non-deprecated `CIDATA` user passwords, hardware-aware safe RAM/CPU presets, and grouped session top-bar input icons.

---

## 9. Phase 8 (`v0.4.0` – `v0.5.0` Planned): Hardware-Accelerated Vulkan 1.3/1.4, Compute & Higher OpenGL via VirtIO-GPU Venus

*(Full feasibility study, empirical benchmarks, Jetsam models, and risk register in [`docs/VULKAN_GPU_ARCHITECTURE.md`](docs/VULKAN_GPU_ARCHITECTURE.md).)*

Empirical probing on Apple A18 Pro (`fecd18f`) confirmed ANGLE Metal (`ANGLE 2.1.1`) hits a structural **OpenGL ES 3.0** ceiling (`srgb_ctrl=0`, `cond_rend=0`, `tbo=0`, no ES 3.1 compute/SSBOs). Phase 8 expands HengeLinux's VirtIO-GPU PCIe device (`0x1af4:0x1050`) to **VirtIO-GPU 1.2+ with in-process Venus**, targeting **Vulkan 1.3 / 1.4**, **Vulkan Compute**, and **OpenGL ES 3.1+ / Desktop OpenGL 3.3–4.x** (via guest Mesa Zink) across **iOS 18.0–27+**.

### 9.1 Implementation Milestones & Work Breakdown

#### Milestone 8.1 (Phase 4A) — VirtIO-GPU 1.2+ Protocol & Software MMU Zero-Copy Hostmem BAR
*Target: Core bus, MMU, and protocol foundation with zero regression to `v0.3.1` VirGL 3D.*

- [x] **PCIe BAR 2 Shared Memory Aperture (`scripts/apply_upstream_patches.py` → `devices/virtio.{h,c}`, `devices/winvirt.c`):**
  - Add `hv_virtio_add_shm_region(HvVirtio *v, uint8_t shmid, int bar, uint64_t size)` attaching a 64-bit prefetchable BAR 2/3 (`2 GiB` aperture; BAR 4/5 is reserved by upstream `HvVirtio` MMIO caps) in GPEX's 512 GiB High MMIO window (`0x80_0000_0000+`).
  - Chain a 24-byte `VIRTIO_PCI_CAP_SHARED_MEMORY_CFG` (`cfg_type = 8`, `bar = 2`, `id = 1` `VIRTIO_GPU_SHM_ID_HOST_VISIBLE`) at config offset `0x84` and publish the programmed BAR GPA range to `HvMachine` via `on_config_write`.
- [x] **Zero-VA-Reservation Sparse Blob Table (`scripts/apply_upstream_patches.py` → `core/machine.{h,c}`, `core/mmu.c`, `core/memop.c`):**
  - Add up to `4,096` sorted `HengeHostMemSlot` entries (`gpa_start`, `gpa_end`, `host_ptr`, `res_id`, `flags`) guarded by a writer lock + atomic seqlock (`blob_seq`) — avoiding contiguous 4 GiB host VA reservations that would exhaust SideStore Free's `~7.38 GiB` VA ceiling.
  - Extend `tlb_fill()` in `core/mmu.c` to resolve `[shm_base, shm_base + shm_size)` hits into zero-exit software-TLB addends (`e->exec_tag = HV_TLB_INVALID`, no `code_pages`/`page_gen` overhead) for direct Apple Silicon UMA access.
  - Implement the **3-step cross-vCPU TLB shootdown** (`hv_machine_hostmem_shootdown()`) on `RESOURCE_UNMAP_BLOB` / `RESOURCE_UNREF`: unpublish slot + bump `blob_seq` → `hv_cpu_post(HV_REQ_TLB_ALL)` + `hv_machine_kick_all()` + `hv_cpu_sync()` + verify even `walk_seq` parity → only then call `virgl_renderer_resource_unmap()`.
- [x] **VirtIO-GPU 1.2+ State Machine & Per-Context Timeline Fences (`host/henge_virtio_gpu.{h,c}`, `host/henge_virgl_worker.{h,c}`):**
  - Add `HENGE_VIRTIO_GPU_CAPSET_VENUS = 4`, opcodes `0x010B` (`ASSIGN_UUID`), `0x010C` (`CREATE_BLOB`), `0x010D` (`SET_SCANOUT_BLOB`), `0x0208` (`MAP_BLOB`), `0x0209` (`UNMAP_BLOB`), and responses `0x1105` (`RESP_OK_RESOURCE_UUID`), `0x1106` (`RESP_OK_MAP_INFO`).
  - Wire `CTX_CREATE` `context_init` (`virgl_renderer_context_create_with_flags`) and per-context `capset_id` tracking.
  - Upgrade `w->virgl_cbs.version` to `3+` (`write_context_fence` when unstable APIs enabled) and replace the single global `fence_head` with per-`(ctx_id, ring_idx)` timeline fence queues.
- [x] **Unit Tests (`tests/test_core.c`):**
  - Cover Sparse Blob Table lookup/binary-search/overlap/unmap invariants, `CTX_CREATE` `context_init` parsing, per-`(ctx_id, ring_idx)` fence ordering, `HOST3D` blob VRAM OOM rejection, `ASSIGN_UUID`, and `SET_SCANOUT_BLOB` bounds checks under both `HV_TLB_PAGE_BITS=12` and `14`.
- **Phase 4A Exit Gate:** Linux CI (`test_core` 4 KiB + 16 KiB) green; guest kernel `dmesg` confirms `+virgl +edid +resource_blob +context_init` and PCIe BAR 2 mapped at `0x80_0000_0000+` with existing VirGL 3D desktops unaffected.

#### Milestone 8.2 (Phase 4B — `v0.4.0` Release Target) — In-Process Venus + MoltenVK `1.4.x` (iOS 18.0–27+)
*Target: Shipping hardware-accelerated Vulkan 1.3/1.4 & Vulkan Compute across all iOS 18.0–27+ devices.*

- [x] **In-Process `virglrenderer` Venus Pipeline (`scripts/build_ios_gpu_deps.sh`, `scripts/patch_gpu_deps.py`, `ios/project.yml`, `.github/workflows/ci.yml`, `THIRD_PARTY_NOTICES.md`):**
  - Compiled `virglrenderer 1.2.0` for `arm64-apple-ios18.0` with `-Dvenus=true -Dvulkan-dload=true -Drender-server=false -Dunstable-apis=true` + `Mako` in build venv, direct in-process `vkr_renderer` dispatch on `VIRGL_RENDERER_VENUS` (bypassing `fork()`/`exec()` proxy server), iOS-sandbox `TMPDIR` fallback in `os_create_anonymous_file()`, direct `vkMapMemory()` `host_mem_ptr` UMA blob export for MoltenVK, ISO C11 `8 MiB` `thrd_create` stacks, Darwin `clock_nanosleep` & `MSG_CMSG_CLOEXEC` shims, `@rpath/MoltenVK.framework/MoltenVK` loader redirection, partial GPU cache `restore-keys` + `.virgl-build-stamp`, and `MoltenVK.framework` embedding in `HengeLinux.app/Frameworks/`.
- [x] **Bundled `MoltenVK.framework` (`v1.4.2`) & Live Venus Blob Scanout (`scripts/build_ios_gpu_deps.sh`, `.github/workflows/ci.yml`, `host/henge_virtio_gpu.{h,c}`, `host/henge_virgl_worker.c`, `host/henge_gpu_surface.{h,c}`):**
  - Auto-fetch Khronos `MoltenVK v1.4.2` (`MoltenVK-ios.tar`), validate the dynamic `ios-arm64` `MH_DYLIB` slice, embed & ad-hoc codesign `HengeLinux.app/Frameworks/MoltenVK.framework`, and verify presence in CI (`CI Run #47408281231` green, `9.0 MiB` `.ipa`).
  - Track `blob_host_ptr` / `scanout_offset0` across `MAP_BLOB`, `SET_SCANOUT_BLOB`, `RESOURCE_FLUSH`, and `UNMAP_BLOB`/`UNREF` for live linear Venus blob scanout with safe pointer invalidation, plus `henge_gpu_swapchain_clear_front()` and unit tests (`tests/test_core.c`).
- [ ] **Optional Zero-Copy `VK_EXT_external_memory_metal` Export (`host/henge_virgl_worker.c`):**
  - Deferred to Milestone 8.3: hook `VK_EXT_external_memory_metal` (`MTLTexture` + `MTLSharedEvent`) extraction in `SET_SCANOUT_BLOB` for tiled non-linear Venus swapchain images into `henge_gpu_swapchain_publish_metal_texture()`.
- [x] **Zero-Copy Metal Scanout Plumbing & `willResignActive` Venus Gate (`host/henge_gpu_surface.{h,c}`, `host/henge_virgl_worker.{h,c}`, `scripts/apply_upstream_patches.py`, `ios/Sources/MetalLifecycleGuard.swift`):**
  - Added direct `id<MTLTexture>` + `MTLSharedEvent` swapchain and presenter paths (`henge_gpu_swapchain_publish_metal_texture`, `hv_fb_display_set_metal_texture`, `devices/fb_metal.m`).
  - Wrapped `vkQueueSubmit`, `vkQueueSubmit2`, and `vkQueuePresentKHR` via `henge_venus_get_instance_proc_addr` with `g_venus_pause_mu`/`g_venus_pause_cv`, `g_venus_paused`, and `g_venus_active_submits` (`MVK_CONFIG_PREFILL_METAL_COMMAND_BUFFERS=0`), draining tracked devices on a detached `vkDeviceWaitIdle()` thread (with deferred drain/destroy handoff if an active submit or wait outlives the deadline) inside `MetalLifecycleGuard.pauseRendering()` under a shared 250 ms budget with the VirGL worker.
- [x] **Jetsam Governance, UI & Guest Vulkan Tools (`host/henge_txm_jit.c`, `ios/Sources/SelfDebugJITClient.swift`, `HengeVMBridge.{h,mm}`, `GraphicsAndTelemetryUI.swift`, `HengeLinuxApp.swift`, `guest/install.sh`, `tests/test_core.c`):**
  - Added `henge_gpu_clamp_memory_budget()` clamping `VK_EXT_memory_budget` to `min(vram_cap, avail - 320 MiB)`, `Hybrid 3D` and `Venus Vulkan 1.4 (MoltenVK / Compute)` display modes + RAM reserve tiers (`640/1024 MiB` and `512/896 MiB`), `128 MiB` shader cache ceiling, `isVenusVulkanActive`, guest `vulkan-virtio`/`vulkan-tools` + `/dev/dri/renderD*` `TAG+="uaccess"` + `henge-gl-zink` (with Debian 13 WSI guard), and unit tests (`CI Run #47408281231` green).
- [x] **Phase 4B (`v0.4.0`) Exit Gate — Verified on Physical iPhone 16 Pro (Apple A18 Pro, 2026-12-04/05):**
  - `vulkaninfo --summary` enumerates `Virtio-GPU Venus (Apple A18 Pro GPU)` reporting Vulkan `1.4.307` (`Mesa 26.2.4`) as non-root user `linux`.
  - `vkcube` renders smoothly at **54–56 FPS** in **Hybrid 3D** mode; Stop → Boot and `sudo reboot` tear down cleanly with zero crashes.
  - `llama-bench` (`ggml-vulkan`, `SmolLM2-135M Q4_K_M`, `-ngl 99 -fa 0 -t 2`, `512 MiB` VRAM) executes full GPU compute at **`3,490.85 ± 123.49 tok/s`** (`pp128`) and **`111.82 ± 7.06 tok/s`** (`tg64`) with zero Metal watchdog timeouts.
  - 15+ consecutive rapid App Switcher `willResignActive` / `didBecomeActive` cycles under live `vkcube` load complete with zero `VK_ERROR_DEVICE_LOST` or Jetsam kills; intentional over-budget `99 MiB` allocation under `256 MiB` VRAM ceiling returned OOM cleanly without Jetsam termination. *(Confirmed stock MoltenVK `1.4.2` lacks `robustness2.nullDescriptor` required by Mesa 26 Zink; Zink remains targeted for Milestone 8.3 KosmicKrisp.)*

#### Milestone 8.3 (Phase 4C — `v0.4.1` Shipped) — Metal 4 KosmicKrisp Fast Path & Guest Mesa Zink (iOS 26.0+)
*Target: Khronos-conformant Vulkan 1.4, accelerated integer dot-product compute, and Mesa Zink over Metal 4 on iOS 26+ Apple7+ devices.*

- [x] **Two-Stage `KosmicKrisp.framework` Build (`scripts/build_ios_kosmickrisp.sh`, `scripts/patch_kosmickrisp.py`, `ios/project.yml`, `.github/workflows/{ci,release}.yml`, `THIRD_PARTY_NOTICES.md`):**
  - Stage 1: build host-native `mesa_clc`, `vtn_bindgen2`, and `kk_clc` from pinned `mesa-26.3.1.tar.xz` using Homebrew `llvm`, `libclc`, `spirv-llvm-translator`, and `spirv-tools` (strictly build-time — never bundled).
  - Stage 2: cross-compile `KosmicKrisp.framework` (`arm64-apple-ios26.0`, `dlopen`-only so `HengeLinux` retains `LC_BUILD_VERSION minos 18.0`), audit zero non-weak dynamically looked-up symbols via `nm -mu`, clamp `minMemoryMapAlignment = 4096` for 4 KiB Linux guests (keeping `minPlacedMemoryMapAlignment = 16384`), and embed alongside `MoltenVK.framework` with an isolated `ios-arm64-kosmickrisp-ios26` CI cache.
- [x] **Dynamic Dual-ICD Dispatch & Mesa Disk Pipeline Cache (`host/henge_virgl_worker.{h,c}`, `host/henge_virtio_gpu.{h,c}`, `ios/Sources/HengeVMBridge.{h,mm}`, `GraphicsAndTelemetryUI.swift`, `SelfDebugJITClient.swift`, `VMStore.swift`, `tests/test_core.c`):**
  - Runtime per-VM picker (`Auto` / `MoltenVK (Metal 3)` / `KosmicKrisp (Metal 4 · iOS 26+)`) auto-selecting `@rpath/KosmicKrisp.framework/KosmicKrisp` (`vk_icdGetInstanceProcAddr`) when `@available(iOS 26.0, *)` and `device.supportsFamily(.apple7)` hold, with clean fallback to MoltenVK on iOS 18–25 and live `Hybrid KK` / `Venus KK` HUD labels.
  - Configured persistent Mesa disk shader cache (`MESA_SHADER_CACHE_DIR` under `Library/Caches/HengeShaders/kosmickrisp`, `128M` cap) included in cache size reporting and Clear Cache.
  - Added `henge_virtio_gpu_resource_is_blob()` to skip VirGL 2D calls under `NO_VIRGL` Venus-only mode, eliminating `attach_iov (rc=22)` log noise.
- [x] **Guest Mesa Zink Integration (`guest/install.sh`) & Phase 4C (`v0.4.1`) Hardware Verification (Physical iPhone 16 Pro / Apple A18 Pro, iOS 26+, 2026-12-05):**
  - Installed `/usr/local/bin/henge-gl-zink` directly from `guest/install.sh` (not only via `henge-install-desktop`).
  - `vulkaninfo --summary` enumerates `Virtio-GPU Venus (Apple A18 Pro GPU)` (`1.4.307`, `minMemoryMapAlignment = 4096`, `nullDescriptor = true`).
  - `llama-bench` (`SmolLM2-135M Q4_K_M`, `-ngl 99 -fa 0 -t 2`, `512 MiB` VRAM, `int dot: 1`) runs cleanly without `--no-host 1` at **`3,215 tok/s`** (`pp128`) / **`185 tok/s`** (`tg64`) across both Hybrid KK and Venus KK, and reaches **`3,716 tok/s`** (`pp128`) / **`299 tok/s`** (`tg64`) with `--no-host 1` (**2.67× faster generation** than MoltenVK).
  - `henge-gl-zink glxinfo -B` / `glxgears` runs hardware-accelerated Mesa Zink over Metal 4 in **Hybrid 3D** (`51–60 FPS`, zero `robustness2.nullDescriptor` failure); `vkcube` survives repeated App Switcher transitions with zero `VK_ERROR_DEVICE_LOST`.
- [ ] **Future Phase 4C+ Follow-Ups (`v0.4.2+` / `v0.5.0`):**
  - Enable `VK_EXT_custom_border_color` (upstream KosmicKrisp) to lift Mesa Zink from OpenGL 2.1 / ES 2.0 to **OpenGL 3.3+ / ES 3.1+** and validate Blender Vulkan viewport / Chromium `--use-angle=vulkan`.
  - Wire optional zero-copy tiled `VK_EXT_external_memory_metal` export in `SET_SCANOUT_BLOB` into `henge_gpu_swapchain_publish_metal_texture()`.
  - Audit `CNTVCT_EL0` suspend-offset handling for occasional guest `swapper` RCU stall messages after long app switches.
