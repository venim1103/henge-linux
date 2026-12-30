<div align="center">

<img src="docs/icon.svg" width="128" height="128" alt="HengeLinux — ARM64 Linux Virtual Machine for iOS">

# HengeLinux

**Run full-system ARM64 (`aarch64`) Linux virtual machines natively on non-jailbroken iPhone & iPad (iOS 18 – iOS 27+)**
*Direct ARM64-to-ARM64 JIT · Hardware-Accelerated Vulkan 1.4 (Metal 4 KosmicKrisp / MoltenVK) & VirGL 3D Metal · Zero QEMU TCG · No Jailbreak Required*

[![CI](https://github.com/venim1103/henge-linux/actions/workflows/ci.yml/badge.svg)](https://github.com/venim1103/henge-linux/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/venim1103/henge-linux?include_prereleases&label=Release&color=2563EB)](https://github.com/venim1103/henge-linux/releases)
[![Nightly](https://img.shields.io/badge/Nightly-latest--ipa-3B82F6)](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa)
[![iOS](https://img.shields.io/badge/iOS-18.0%20--%2027%2B%20(arm64)-222327)](docs/SETUP.md)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/License-GPLv3-10B981.svg)](LICENSE)

[**Download v0.4.4 Release**](https://github.com/venim1103/henge-linux/releases) · [**Nightly IPA (`latest-ipa`)**](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa) · [**Setup Guide (`docs/SETUP.md`)**](docs/SETUP.md) · [**Architecture (`PLAN.md`)**](PLAN.md) · [**Vulkan Blueprint (`docs/VULKAN_GPU_ARCHITECTURE.md`)**](docs/VULKAN_GPU_ARCHITECTURE.md)

</div>

---

**HengeLinux** (`henge-linux`) is an open-source **iOS Linux virtual machine app** that boots unmodified **ARM64 Linux kernels (`EL1`)** on stock, non-jailbroken iPhones and iPads without `Hypervisor.framework` or QEMU TCG. Powered by the direct ARM64-to-ARM64 dynamic binary translation (DBT) engine and Stage-1 software MMU of [`ammaarreshi/WindowsiOS`](https://github.com/ammaarreshi/WindowsiOS) and [`Leviidev/Henge`](https://github.com/Leviidev/Henge) (`HengeVM`), HengeLinux runs **Arch Linux, Debian 13, Ubuntu 24.04/26.04 LTS, Fedora, Alpine Linux, openSUSE, Void Linux, and standard ARM64 UEFI Live/Netinstall ISOs** with **hardware-accelerated Vulkan 1.4 & Compute (VirtIO-GPU Venus + Metal 4 KosmicKrisp / MoltenVK)**, **VirGL 3D Metal graphics**, **USB-C / HDMI external display output**, **native hardware keyboard/mouse**, and **in-app distro downloads** — sideloadable with **SideStore** or **AltStore** and **StikDebug** JIT.

---

## Getting Started Demo

Watch the full setup walkthrough on iPhone (sideloading via SideStore, enabling JIT with StikDebug, downloading EDK2 firmware + Ubuntu 24.04 LTS, running one-tap `Setup` + `henge-install-desktop`, and booting into LXQt):

https://github.com/user-attachments/assets/f43fef95-46a3-4820-9e91-297a34cd32b6

---

## What's New in `v0.4.4`

- **Custom VRAM Ceilings up to `8 GiB` & Dynamic PCIe BAR 2/3 Aperture:** Replaced the fixed VRAM dropdown with an **Auto VRAM Ceiling** toggle, custom MiB numeric input (with deferred commit + keyboard **Done**), stepper, slider (`256–8,192 MiB`), and `Auto` / `512M`–`4G` quick-pick chips. Raised engine validation to `8,192 MiB`, dynamically sized the 64-bit prefetchable `HOST_VISIBLE` PCIe BAR 2/3 aperture (`2–16 GiB`, zero host VA cost), and synced the **Jetsam Memory Bar** so high-VRAM Vulkan compute / LLM splits (e.g., `896–1,280 MiB` Guest RAM + `3.9–4 GiB` VRAM) run cleanly on entitled iPhones and iPads.
- **Complete In-Process Venus Context & Metal Teardown Reclamation:** Enabled `on_worker_thread` in-process Venus context teardown in `virglrenderer 1.2.0`, reclaimed orphaned `VkDevice` / `VkInstance` handles on VM stop, and fixed a `MetalDisplaySurfaceView` retain cycle in `SessionView.swift` so GPU memory drops back to baseline across repeated VM runs.
- **On-Device Extra RAM (`increased-memory-limit`) Unlock Guide:** Documented how to unlock **~5.2+ GiB** live Jetsam headroom on 8 GB iPhones (and **7.5–12+ GiB** on 12–16 GB devices) via on-device **SideInstaller + LiveContainer**, USB **`iloader` v2.4.8+**, or paid Apple Developer accounts in [`docs/SETUP.md`](docs/SETUP.md#unlocking-extra-ram-increased-memory-limit--5-gib-on-8-gb-iphones).
- **Includes All `v0.4.1`–`v0.4.3` Capabilities:** Full 6-distro Venus Vulkan 1.4 support (Arch, Debian 13 `trixie-backports`, Ubuntu 24.04 Mesa `25.2` host shim, Fedora 43, Alpine 3.24.4 + `labwc` `pixman`, openSUSE Tumbleweed), Metal 4 `KosmicKrisp.framework` (Mesa `26.3.1`) + `MoltenVK.framework v1.4.2` Dual-ICD Vulkan 1.4, background-safe auto-resume downloads, deterministic `virtio-blk`/`cpu0` teardown, double-buffered 2D Metal KMS, and one-tap `ttyAMA0` `Setup` + scroll pills.

---

## Highlights & Capabilities

| Category | Capabilities |
| :--- | :--- |
| **CPU & Memory Engine** | Direct **ARM64-to-ARM64 DBT JIT** (hot/cold block splitting, inline ARMv8.1 LSE atomics, PAC stripping) and dual-mode **4 KiB / 16 KiB Stage-1 software MMU** (`HV_TLB_PAGE_BITS=12\|14`). |
| **iOS 18 – 27+ JIT & Jetsam** | Automatic **Classic Dual-Map JIT** (iOS 18) and **TXM Broker JIT** (iOS 26/27+, compatible with stock StikDebug `universal.js` & `henge-jit.js`), one-tap `stikdebug://enable-jit`, LiveContainer detection, live `os_proc_available_memory()` Jetsam budgeting, and [free-account `increased-memory-limit` (~5+ GiB) setup instructions](docs/SETUP.md#unlocking-extra-ram-increased-memory-limit--5-gib-on-8-gb-iphones). |
| **Multi-Tier Metal GPU** | Choose per VM between **Hybrid 3D (VirGL ES 3.0 + Venus Vulkan 1.4 & Zink)**, **Venus Vulkan 1.4 (Compute / No VirGL)**, **3D VirtIO-GPU VirGL (ANGLE Metal)**, **2D VirtIO-GPU KMS (EDID + Metal)**, or **2D UEFI GOP**, with per-VM **Vulkan Driver** selection (**KosmicKrisp Metal 4** on iOS 26+ Apple7+ or **MoltenVK Metal 3** on iOS 18–27+), custom VRAM ceilings (`Auto` or `256–8,192 MiB` with dynamic `2–16 GiB` BAR 2/3 aperture), `30 / 60 / 120 Hz` refresh, and `128 MiB` Metal/Mesa shader cache management. |
| **Multi-VM & Storage** | Isolated `Documents/Machines/<ID>/vm.json` VMs, shared `Documents/Firmware/`, in-app ARM64 Distro & Firmware Downloader, on-device **QCOW2 v2/v3** (`zlib` + `libzstd`) unpacking, offline FAT16 **Cloud-Init (`CIDATA`)** seeder, APFS sparse expansion up to `128 GiB` (`henge-grow-root`), APFS Copy-on-Write cloning, and `F_PUNCHHOLE` compaction. |
| **Virtual Hardware** | Standard **EDK2 UEFI + ACPI 6.3 + PCIe GPEX**: NVMe 1.4, `virtio-gpu` (`0x1af4:0x1050`), `virtio-input` (keyboard + absolute tablet), read-only `virtio-blk` (`512B` `CIDATA` & `2048B` El Torito ISOs), `virtio-net` (`libslirp` NAT), toggleable USB 3.0 `xhci`, and Intel ICH6 HD Audio (`CoreAudio` + `AVAudioSession`). |
| **Display, Terminal & Input** | Native **USB-C / HDMI / AirPlay External Display** scene (up to `4K UHD` + dual-scanout), drifting `#000000` **OLED Burn-In Screen Saver**, native CoreGraphics **VT100 / xterm-256color `ttyAMA0` terminal**, `GCKeyboard` + `GCMouse` hardware HID, 6×3 Split Deck trackpad, and offline **Safari OAuth / WebDAV** guest agent (`10.0.2.4/.henge/`). |

---

## Supported ARM64 Linux Distributions

| Track | Distributions | How to Get Started |
| :--- | :--- | :--- |
| **In-App Distro Gallery (Fastest)** | **Arch Linux**, **Debian 13**, **Ubuntu 24.04 / 26.04 LTS**, **Fedora 43**, **Alpine 3.24**, **openSUSE** | Open **Machines → Download Distros & Firmware** to stream EDK2 UEFI + your distro directly on-device with automatic `CIDATA` provisioning. |
| **Official Cloud Images (`.qcow2` / `.img`)** | Debian, Ubuntu, Fedora, Alpine, openSUSE, or custom URLs | Create a VM in **Machines → New ARM64 Linux VM**, import via **Images & Disks → Import Disk, ISO, or Firmware**, and tap **Generate Cloud-Init CIDATA Seed**. |
| **ARM64 Live / Netinstall ISOs** | **NixOS**, **Gentoo**, **Kali**, **Rocky / AlmaLinux**, **Void**, **Archboot** | Create a **Blank Disk + ARM64 Live ISO** VM, import any ARM64 `.iso`, install onto `/dev/nvme0n1`, and tap **Eject** on Secondary Media. |

---

## Quick Start (4 Steps — No Mac Required)

See [`docs/SETUP.md`](docs/SETUP.md) for the complete guide, desktop instructions, and troubleshooting.

1. **Sideload `HengeLinux-unsigned.ipa`:**
   - Download `HengeLinux-unsigned.ipa` from [Releases](https://github.com/venim1103/henge-linux/releases) (recommended) or [Nightly (`latest-ipa`)](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa), then sign and install via **SideStore** or **AltStore** on iOS `18.0` – `27+`.
2. **Download UEFI Firmware & a Linux Distro:**
   - Open the **Machines** tab → tap **Download Distros & Firmware** → download **UEFI Firmware** once (`code.fd` + `vars.fd`), then download **Arch Linux** or any supported ARM64 cloud distro (or import local `.hvsparse` / `.qcow2` / `.img` / `.iso` files in **Images & Disks**).
3. **Enable JIT with StikDebug + LocalDevVPN:**
   - Turn on **LocalDevVPN** and tap **Enable JIT via StikDebug** in the **Machines** tab.
   - **iOS 18:** Activates `Classic Dual-Map` JIT directly (no script needed).
   - **iOS 26/27+ (TXM):** Works out of the box with stock `universal.js`, or assign [`ios/Resources/henge-jit.js`](https://raw.githubusercontent.com/venim1103/henge-linux/main/ios/Resources/henge-jit.js) via **Long-Press `HengeLinux` → Assign Script**.
4. **Configure Hardware & Boot:**
   - Open the **Hardware** tab to set **RAM / vCPUs** (with live Jetsam breakdown) and pick **Hybrid 3D (VirGL ES 3.0 + Venus Vulkan)** (recommended; use `512 MiB` VRAM ceiling for LLM/compute), **3D VirtIO-GPU VirGL**, **2D VirtIO-GPU KMS**, or **2D UEFI GOP**.
   - Return to **Machines** and tap **Boot**. Install optional offline guest tools and a graphical desktop anytime inside Linux:
     ```sh
     curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh | sudo sh
     sudo henge-install-desktop --wayland   # or --x11 for Xorg + LXQt
     ```

---

## Target Devices & Recommended Memory

| Device Class | Example Hardware | Default Preset | Notes |
| :--- | :--- | :--- | :--- |
| **iPhone (4–6 GB RAM)** | iPhone 13 / 14 / 15 (`iOS 18+`) | **1,024 MiB (`1.0 GiB`) · 2 vCPU** *(192–256 MiB JIT)* | Best with **2D VirtIO-GPU KMS** or **2D GOP** + `ttyAMA0` terminal |
| **iPhone Pro (8 GB RAM)** | iPhone 15 Pro / 16 Pro (`A18 Pro`) | **1,536 MiB (`1.5 GiB`) · 4 vCPU** *(≤ 1,792 MiB standard)* | Safe headroom for **VirGL 3D Metal** LXQt/Wayland desktop on standard SideStore ledger |
| **12 GB+ Pro / Foldable iPhone** | iPhone 17 Pro / iPhone Duo (`UIHingeInteraction`) | **3,072 MiB (`3.0 GiB`) · 4 vCPU** *(entitled)* / **1,536 MiB** *(standard)* | Heavy multi-process desktops, clamshell deck, and dual-scanout |
| **M-Series iPad Pro (8–16 GB)** | iPad Pro M1–M4 (`iPadOS 18–27+`) | **4,096 MiB (`4.0 GiB`) · 6 vCPU** *(entitled)* | USB-C `4K UHD` external display, VirGL 3D, hardware keyboard & mouse |

---

## Architecture & Why HengeLinux Is Fast

Stock iOS `16.4+` restricts `com.apple.developer.kernel.hypervisor` on non-jailbroken devices, forcing App Store emulators onto QEMU's threaded interpreter (`TCI`) while iOS `26+` Trusted Execution Monitor (`TXM`) blocks arbitrary `PROT_EXEC` pages.

HengeLinux eliminates cross-architecture IR overhead completely:

- **Direct ARM64-to-ARM64 Block Translation (`core/translate.c`):** Translates unprivileged guest `aarch64` code straight to host Apple Silicon instructions with inline LSE atomics and scratch register allocation.
- **Dual-Mode Stage-1 Software MMU (`core/mmu.c`):** Emulates VMSAv8-64 `EL1&0` translation across `4 KiB`, `16 KiB`, and `64 KiB` guest granules (`HV_TLB_PAGE_BITS=12|14`).
- **Dual-Context Metal GPU Pipeline (`host/henge_virgl_worker.c`, `host/henge_gpu_surface.c`):** Runs VirtIO-GPU 1.2+ with zero-copy PCIe BAR 2 (`2 GiB`) sparse hostmem blobs in `core/mmu.c`, offloads VirGL ES 3.0 onto an `8 MiB`-stack `virgl_thread` (`libvirglrenderer` → `libepoxy` → Metal-only `ANGLE`) presenting `IOSurfaceRef` + `MTLSharedEvent` swapchains, and executes **in-process Venus Vulkan 1.4** (`vkr_renderer` → dual-ICD `KosmicKrisp.framework` Mesa `26.3.1` Metal 4 on iOS 26+ Apple7+ or `MoltenVK.framework v1.4.2` on iOS 18–27+) under a multi-threaded `willResignActive` pause gate.
- **Zero-Driver-Injection Virtual Motherboard (`devices/` & `host/`):** Boots stock Linux kernels using mainline inbox drivers (EDK2 UEFI, ACPI 6.3, PCIe GPEX, NVMe, VirtIO-GPU/Input/Blk/Net, ICH6 HDA).

---

## Build Environments & Documentation

| Task | Apple Silicon Mac | Intel (`x86_64`) Mac | Linux PC |
| :--- | :--- | :--- | :--- |
| **Build iOS App (`.ipa`)** | **Yes** (`Xcode 26 / 27`) | **Yes** (up to Xcode 26) | **Via GitHub Actions** (`macos-latest` CI) |
| **Run Core Unit Tests (`make test-core`)** | **Yes** | **Yes** | **Yes** (4 KiB & 16 KiB TLB + QCOW2/VirGL) |
| **Build `hvsparse` & Guest Images** | **Yes** (`provision_archlinux_arm64.sh`) | **Yes** | **Yes** (`make prebuilt-guest-image`) |

### Documentation Index
- **[`docs/SETUP.md`](docs/SETUP.md)** — Full iOS 18–27+ sideloading, StikDebug JIT, VirGL 3D, desktop setup, and troubleshooting guide.
- **[`PLAN.md`](PLAN.md)** — Engineering architecture, module map, platform invariants, and Phase 1–8 milestones.
- **[`HANDOVER.md`](HANDOVER.md)** — Detailed commit history, file inventory, and CI build/debugging reference.
- **[`docs/RESEARCH.md`](docs/RESEARCH.md)** — Technical comparison of `WindowsiOS`/`HengeVM` and Linux-on-iOS virtualization approaches.
- **[`docs/HengeLinux v3.0 GPU Architecture.pdf`](docs/HengeLinux%20v3.0%20GPU%20Architecture.pdf)** — Deep-dive blueprint for the `v0.3.0` Two-Tier Metal GPU & VirGL stack.
- **[`docs/VULKAN_GPU_ARCHITECTURE.md`](docs/VULKAN_GPU_ARCHITECTURE.md)** — Technical feasibility study & `v0.4.0`–`v0.5.0` architectural blueprint for VirtIO-GPU Venus (**Vulkan 1.3/1.4**, **Vulkan Compute**, **MoltenVK `1.4.x` / Metal 4 KosmicKrisp**, and **Mesa Zink** higher OpenGL).
- **[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)** — GPLv3 §5a / §6(d) attribution and pinned source provenance.

---

## Roadmap

1. **Phase 1–4 — Architecture, Core Engine, Arch Bridge & TXM JIT Substrate:** Technical specification, `HengeVM`/`WindowsiOS` host substrate, `"HVSPARSE"` disk tools, dual-stack Safari OAuth/WebDAV bridge, embedded `HengeLinuxJITExtension`, and VirtIO-GPU state machine.
2. **Phase 5 (`v0.1.0`) — Live Arch Linux & LXQt Desktop on iOS:** Upstream patcher (`scripts/apply_upstream_patches.py`), cached iOS static deps, editable Guest RAM, native `/dev/uinput` HID bridge, and automated Arch Linux ARM64 guest image CI.
3. **Phase 6 (`v0.2.0` – `v0.2.5`) — Multi-Distro ARM64 Linux & iOS 18–27+ Generalization:** iOS `18.0` floor (`CLASSIC`/`TXM_BROKER` JIT), Multi-VM `VMStore`, in-app Distro & Firmware Gallery, streaming QCOW2 (`zlib`+`zstd`), `CIDATA` seeder, APFS sparse disk expansion, `virtio-input`/`virtio-blk`/`virtio-gpu` 2D KMS, native VT100 `ttyAMA0` terminal, USB-C/HDMI External Display + OLED Screen Saver, `GCKeyboard`/`GCMouse`, `AVAudioSession`, and static `musl` guest agent.
4. **Phase 7 (`v0.3.0` – `v0.3.1`) — Two-Tier Metal GPU Acceleration, Native OpenGL ES 3.0 & Stability Hardening:** Enhanced 2D KMS (native Metal hardware cursor + dirty-rect uploads), async zero-copy **VirGL 3D via ANGLE Metal** (`libvirglrenderer 1.2.0` + `libepoxy 1.5.10` + `ANGLE chromium/7578`, native guest **OpenGL ES 3.0** UBO + integer vertex attribute support for `wgpu`, isolated shared `egl_blit_ctx` + `alloc_generation`/`IOSurfaceGetID()` swapchains, `64 MiB` shader cache, ES 3.0 sampler-wrap & dual-source blend sanitization, tiered Jetsam VRAM floor, `16,384`-entry `ATTACH_BACKING`, opt-in dual-scanout, thermal/ProMotion pacing), non-blocking `stderr` watchdog safety, clean multi-boot restarts, Ubuntu rotation/`simpledrm` isolation & full LXQt desktop installer, **4-tab SwiftUI launcher**, safe Jetsam device presets, grouped session top-bar inputs, Live Performance HUD, and dark-grey native app icon.
5. **Phase 8 (`v0.4.0`–`v0.4.4` Shipped / `v0.5.0` Planned) — VirtIO-GPU Venus Vulkan 1.4, Metal 4 KosmicKrisp, Compute & Multi-Distro Polish (`docs/VULKAN_GPU_ARCHITECTURE.md`):**
   - **Shipped (`v0.4.0`, Milestones 8.1–8.2):** Dual-context VirtIO-GPU 1.2+ (`F_RESOURCE_BLOB`, `F_CONTEXT_INIT`, `F_RESOURCE_UUID`, `CAPSET_VENUS = 4`, per-`(ctx_id, ring_idx)` timeline fences), 64-bit PCIe BAR 2 (`2 GiB`) + Zero-VA-Reservation Sparse Hostmem Table with 3-step cross-vCPU TLB shootdown, direct in-process `virglrenderer 1.2.0` `vkr_renderer` dispatch with `vkMapMemory()` UMA blob export, bundled **`MoltenVK.framework v1.4.2`** (iOS 18.0–27+), `willResignActive` multi-threaded `vkQueueSubmit*` pause gate, `VK_EXT_memory_budget` Jetsam clamping, and guest `vulkan-virtio` + `renderD` `uaccess`.
   - **Shipped (`v0.4.1`, Milestone 8.3):** Two-stage **`KosmicKrisp.framework` (Mesa `26.3.1`, Metal 4, iOS 26+ Apple7+)** with per-VM Dual-ICD selector, `128 MiB` persistent `MESA_SHADER_CACHE_DIR`, 4 KiB guest `minMemoryMapAlignment` fix, Venus-only `NO_VIRGL` 2D guard, and **`henge-gl-zink`** — verified on Apple A18 Pro (`llama-bench` `int dot: 1` up to `3,716 tok/s` pp128 / `299 tok/s` tg64, `henge-gl-zink glxgears` 51–60 FPS, `vkcube` app-switcher stress).
   - **Shipped (`v0.4.2`):** Deterministic `virtio-blk` worker & `cpu0` teardown, non-blocking async VM stop & off-main-thread GPU resize, double-buffered 2D Metal scanout/cursor textures, EDID 1.4 standard modes + 4K@120 step-down, Alpine/Ubuntu VirtIO-GPU 2D KMS defaults, one-tap `ttyAMA0` `Setup` + scroll pills, and out-of-the-box Arch/Debian/Ubuntu/Fedora/Alpine/openSUSE desktop installers.
   - **Shipped (`v0.4.3`):** Full 6-distro Venus Vulkan 1.4 verification (Arch, Debian 13 `trixie-backports`, Ubuntu 24.04 Mesa `25.2` `VK_KHR_external_memory_fd` shim, Fedora 43, Alpine 3.24.4 + SDDM/`labwc` `pixman` defaults, openSUSE Tumbleweed), Venus-only `CTX_CREATE` + `has-virgl` autodetect, background-safe auto-resume downloads, and Metal/Venus/ANGLE VRAM teardown leak fixes.
   - **Shipped (`v0.4.4`):** Custom VRAM ceilings up to `8,192 MiB` with dynamic power-of-two `2–16 GiB` PCIe BAR 2/3 scaling and live Jetsam bar sync, complete in-process Venus context teardown (`on_worker_thread`) + orphaned `VkDevice`/`VkInstance` reclamation & `MetalDisplaySurfaceView` retain-cycle fix, and on-device `increased-memory-limit` RAM unlock docs (verified running 4B Q4_K_M Vulkan LLMs at `~3+ GiB` VRAM on entitled 8 GB iPhone).
   - **Next (`v0.5.0`):** Zero-copy tiled `VK_EXT_external_memory_metal` scanout, **Mesa Zink OpenGL 3.3+ / ES 3.1+** as upstream KosmicKrisp adds `VK_EXT_custom_border_color` & XFB/mesh-shader extensions, and opt-in `soft_fp64`.

---

## License

Licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** — see [`LICENSE`](LICENSE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

- Upstream `WindowsiOS` and `HengeVM` components (`GPL-2.0-or-later`) upgrade cleanly into `GPL-3.0-or-later`.
- `StikJIT` (`MPL-2.0`), `idevice` (`MIT`), `ANGLE` (`BSD-3-Clause`), `libepoxy` (`MIT`), `libvirglrenderer` (`MIT`), `MoltenVK` / `SPIRV-Cross` (`Apache-2.0`), `Mesa KosmicKrisp` (`MIT`), and `zstd` (`BSD-3-Clause / GPL-2.0`) are license-compatible under `GPL-3.0-or-later`.
