# HengeLinux (`v0.4.4`) Setup & Sideloading Guide

This guide walks through installing **`HengeLinux` `v0.4.4`** on a non-jailbroken iPhone or iPad (**iOS 18.0 – iOS 27+**), unlocking extra RAM (`increased-memory-limit`), downloading or importing ARM64 Linux distributions, enabling JIT with **StikDebug** + **LocalDevVPN**, configuring **Hybrid 3D (VirGL ES 3.0 + Venus Vulkan 1.4 via Metal 4 KosmicKrisp / MoltenVK)**, **Venus Vulkan 1.4 (Compute)**, **VirGL 3D Metal (ANGLE)**, or **2D VirtIO-GPU KMS** with custom VRAM ceilings up to `8 GiB`, installing an **LXQt Wayland or X11** graphical desktop with Vulkan ICD and Mesa Zink tooling, and using **USB-C / HDMI External Displays**, hardware keyboards/mice, and the **Safari OAuth / WebDAV** guest bridge.

---

## Video Walkthrough

https://github.com/user-attachments/assets/f43fef95-46a3-4820-9e91-297a34cd32b6

---

## Overview: What You Need

| File | Required | Where to Download | Purpose |
| :--- | :--- | :--- | :--- |
| **`HengeLinux-unsigned.ipa`** | **Yes** | [Releases (`v0.4.4`)](https://github.com/venim1103/henge-linux/releases) *(or [Nightly (`latest-ipa`)](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/HengeLinux-unsigned.ipa))* | iOS `18.0+` app (`HengeLinux.app`) + embedded JIT helper extension (`HengeLinuxJITExtension.appex`) + static `ANGLE` / `libepoxy` / `libvirglrenderer` (in-process Venus) + dynamic `MoltenVK.framework v1.4.2` & `KosmicKrisp.framework` (Mesa `26.3.1` Metal 4) |
| **`code.fd` & `vars.fd`** | **Yes** *(One-Time)* | In-app (**Machines → Download Distros & Firmware**) or [Releases](https://github.com/venim1103/henge-linux/releases) | 64 MiB TianoCore EDK2 AArch64 UEFI firmware + NVRAM template (automatically shared in `Documents/Firmware/` across all VMs) |
| **Linux Disk / Cloud / ISO Image** | **Yes** | In-app **Distro & Firmware Gallery**, [`archlinux.hvsparse`](https://github.com/venim1103/henge-linux/releases/download/latest-ipa/archlinux.hvsparse), or any official ARM64 `.qcow2` / `.img` / `.iso` | Pre-built Arch Linux image (~294 MiB) or any unmodified official ARM64 Linux cloud image or Live/Netinstall ISO |
| **`henge-jit.js`** | **Optional** *(iOS 26+ TXM)* | [`ios/Resources/henge-jit.js`](https://raw.githubusercontent.com/venim1103/henge-linux/main/ios/Resources/henge-jit.js) | Optional custom GDB RSP script for iOS 26/27+ TXM (stock StikDebug `universal.js` works out of the box; iOS 18 needs no script) |
| **`pairing.plist`** | **Optional** | Exported via `idevicepair` / `idevice_pair` | Lockdown pairing record for embedded `HengeLinuxJITExtension` XPC self-debugging |

---

## Step 1: Install `HengeLinux` via SideStore or AltStore

1. On your iPhone or iPad, download `HengeLinux-unsigned.ipa` from [Releases](https://github.com/venim1103/henge-linux/releases) (recommended) or the rolling [Nightly (`latest-ipa`)](https://github.com/venim1103/henge-linux/releases/tag/latest-ipa) build.
2. Open **SideStore** (or **AltStore**), tap **`+`**, and select `HengeLinux-unsigned.ipa`.
3. Sign and install the app with your Apple ID.
   - *Free Apple ID note:* Stock SideStore/AltStore strips `com.apple.developer.kernel.increased-memory-limit` (~3.35 GiB Jetsam cap on 8 GB iPhones) and rewrites App Group prefixes on free Apple IDs. HengeLinux handles this automatically and displays live Jetsam headroom in the **Hardware** tab — see [Unlocking Extra RAM (`increased-memory-limit`)](#unlocking-extra-ram-increased-memory-limit--5-gib-on-8-gb-iphones) below to unlock **~5+ GiB** on a free Apple ID.
4. Launch **HengeLinux** once so it initializes `Documents/Machines/`, `Documents/Firmware/`, and `Documents/Shared/`.
   - *Tip:* Open the **Information** tab anytime to verify your installed version, release/nightly channel, short Git commit hash, build date, linked engine status, and **Boot & Serial Logs**.

---

## Unlocking Extra RAM (`increased-memory-limit` — ~5+ GiB on 8 GB iPhones)

Standard free Apple ID installs cap process memory at **~3.35 GiB**. Enabling the `com.apple.developer.kernel.increased-memory-limit` entitlement raises live Jetsam headroom to **~5.2+ GiB on 8 GB iPhones** (and **~7.5–12+ GiB** on 12–16 GB iPads/Pro models), letting you run larger Linux desktops or high-VRAM Vulkan compute / `llama.cpp` splits (for example, `1,024 MiB` Guest RAM + `3–4 GiB` custom VRAM ceiling).

> **Important:** Back up your VM disks (`On My iPhone ▸ HengeLinux ▸ Machines` and `Firmware`) and your `.mobiledevicepairing` file in the iOS **Files** app before uninstalling any sideloaded app.

### Option A: On-Device via SideInstaller + LiveContainer (No Computer Required)

Using **LiveContainer + SideStore** alongside **[`FrizzleM/SideInstaller`](https://github.com/FrizzleM/SideInstaller/releases)** (v2.7.2+) bypasses both Apple's 3-active-app limit and free-account entitlement stripping completely on-device:

1. **Install SideInstaller & LiveContainer:** Install the latest `SideInstaller.ipa` (from official GitHub Releases only) and `LiveContainer+SideStore.ipa` (Nightly recommended, choosing **Keep All Extensions — Use Main Profile**). Keep both apps signed with the **same signing certificate** (export your `.p12` from SideStore → Settings → **Export Signing Certificate...** and import it into both SideInstaller and **LiveContainer → Settings → Import Certificate** so refreshing one app never revokes the other).
2. **Enable `Increased Memory Limit` on LiveContainer's App ID:** Connect **LocalDevVPN**, open **SideInstaller**, sign in with your Apple ID, open **Tools → Entitlements**, refresh your App IDs, select LiveContainer's main App ID (`com.kdt.livecontainer...`), and enable **Increased Memory Limit**.
3. **Reinstall LiveContainer over itself (do not just Refresh):** In SideInstaller's **Install** tab, reinstall `LiveContainer+SideStore` directly over your existing copy (do not delete LiveContainer first) so SideInstaller fetches the updated provisioning profile and re-signs the binary.
   - *If `increased-memory-limit` still does not appear in LiveContainer's Entitlement File:* Create a small `ram.entitlements` plist file in Files containing `<key>com.apple.developer.kernel.increased-memory-limit</key><true/>`, then in **SideInstaller → Install → Advanced → Customize → Modify → Entitlements**, attach `ram.entitlements` and reinstall LiveContainer over itself. SideInstaller remembers this override on future 7-day refreshes.
4. **Verify LiveContainer's Entitlement File:** Open **LiveContainer → Settings → JIT-Less Mode Diagnose → Entitlement File** and confirm `com.apple.developer.kernel.increased-memory-limit` is `true`, and run **Test JIT-Less Mode**.
5. **Import & Run HengeLinux inside LiveContainer:** Tap **`+`** in LiveContainer to import `HengeLinux-unsigned.ipa`. Long-press **HengeLinux → Settings** inside LiveContainer and enable **Use LiveContainer's Bundle ID** (for iOS 26+ JIT) and **Fix File Picker**. Enable JIT for LiveContainer via **SideInstaller → Tools → JIT** (or **StikDebug**).

### Option B: One-Time USB Install via `iloader` v2.4.8+ (PC or Mac)

1. Download **`nab138/iloader` v2.4.8+** from GitHub Releases on Windows, macOS, or Linux.
2. Connect your iPhone/iPad over USB, sign in with the **exact same Apple ID** used in SideStore, and install `HengeLinux-unsigned.ipa` directly over your existing HengeLinux app (`iloader` automatically enables `increased-memory-limit` on the App ID while preserving your VM files).
3. Subsequent 7-day refreshes in **SideStore** preserve the enabled entitlement.

### Option C: Paid Apple Developer Account ($99/yr)

Signing `HengeLinux-unsigned.ipa` with a paid Apple Developer certificate preserves `ios/HengeLinux.entitlements` (`increased-memory-limit` + `extended-virtual-addressing`) automatically without extra tools.

### Verifying & Configuring Custom VRAM

Open **HengeLinux → Hardware**:
- The memory bar should switch from **Standard SideStore Ledger** to green **Entitled Jetsam Tier** (`Avail ~5,200+ MiB` on 8 GB iPhones).
- Under **GPU Budget & Refresh Rate**, toggle off **Auto VRAM Ceiling** to set a custom VRAM ceiling up to **`8,192 MiB`** (slider, stepper, numeric MiB box, or `512M`–`4G` quick chips). GPU memory grows on demand, PCIe BAR 2/3 scales automatically (`2–16 GiB`, zero host VA cost), and live allocations auto-clamp at the `320 MiB` Jetsam floor to prevent OOM kills.

---

## Step 2: Create a VM & Download or Import Linux Images

HengeLinux organizes the launcher into four dedicated tabs: **Machines**, **Hardware**, **Images & Disks**, and **Information**.

### Option A: In-App Distro & Firmware Gallery (Fastest)
1. Open the **Machines** tab and tap **Download Distros & Firmware**.
2. Tap **Download UEFI Firmware (~128 MiB)** once — `EDK2 Firmware` turns green (`Installed (Ready · Shared)`) and is shared across every VM.
3. Choose any supported ARM64 image (**Arch Linux**, **Debian 13**, **Ubuntu 24.04 / 26.04 LTS**, **Alpine 3.23**, **Fedora 43**, **openSUSE Tumbleweed**) or enter a custom `.qcow2` / `.hvsparse` / `.img` / `.iso` URL. Cloud images are automatically provisioned with an offline `CIDATA` seed.

### Option B: Import Local Disks, Cloud QCOW2s, or Live ISOs
1. In the **Machines** tab, select an existing VM or tap **New ARM64 Linux VM**.
2. Switch to the **Images & Disks** tab and tap **Import Disk, ISO, or Firmware**:
   - **Pre-Built Arch Linux (`.hvsparse`):** Imports and unpacks automatically into an APFS sparse disk on first boot.
   - **Official Cloud Images (`.qcow2` / `.img`):** Auto-detected by magic bytes (supporting both `zlib` and `zstd`-compressed QCOW2 v2/v3 clusters) and unpacked in the background. Tap **Generate Cloud-Init CIDATA Seed** to configure your hostname, username, and password.
   - **Standard ARM64 Live / Netinstall ISOs (`.iso`):** Create a **Blank Disk + ARM64 Live ISO** VM, import the `.iso` (attached as secondary read-only `virtio-blk` media with automatic `2048B` El Torito or `512B` isohybrid sector sizing), install Linux onto `/dev/nvme0n1`, and tap **Eject** on Secondary Media afterward.
3. **Storage & VM Management:**
   - **Expand Virtual Disk** (**Images & Disks** tab): Grows APFS sparse disks up to `128 GiB` instantly (`henge-grow-root` or `cloud-init` expands the partition & filesystem on next boot).
   - **Compact Sparse Disk** (**Images & Disks** tab): Reclaims zeroed blocks via APFS `F_PUNCHHOLE`.
   - **Duplicate / Delete VM** (**Machines** tab): **Press and hold** any machine to **Duplicate Machine (Clone)** via zero-copy APFS Copy-on-Write, or **swipe left** on custom machines to delete.
   - **Raw File Access:** Browse `Documents/Machines/`, `Documents/Firmware/`, and `Documents/Shared/` directly in the iOS **Files** app under **On My iPhone ▸ HengeLinux**.

---

## Step 3: Enable JIT (iOS 18.0 – iOS 27+) with StikDebug & LocalDevVPN

HengeLinux automatically detects your iOS version and picks the right JIT backend (overrideable under **Hardware → Virtual Devices & Engine → JIT Strategy**):

1. Turn on **LocalDevVPN** in iOS Settings or the LocalDevVPN app.
2. Open the **Machines** tab and tap **Enable JIT via StikDebug** (`stikdebug://enable-jit`).
   - **iOS 18:** Activates `Classic Dual-Map` JIT (`CS_DEBUGGED` + `vm_remap` + `vm_protect(RX)`) with no custom script required; survives VM stop/reboot without re-attaching.
   - **iOS 26/27+ (TXM):** Works out of the box with stock StikDebug `universal.js`. Optionally save [`ios/Resources/henge-jit.js`](https://raw.githubusercontent.com/venim1103/henge-linux/main/ios/Resources/henge-jit.js) into **Files ▸ On My iPhone ▸ StikDebug** and **long-press `HengeLinux` → Assign Script → `henge-jit.js`**.
   - **LiveContainer:** Detected automatically via `LC_HOME_PATH` and routed straight to StikDebug.
3. Once active, **JIT Status** turns green (`Blessed (384 MiB)`).
4. *(Optional)* Tap **Import Pairing File (.plist / .mobiledevicepairing)** in the **Machines** tab to store your lockdown pairing record (`Valid` status turns green) for `HengeLinuxJITExtension`:
   - **macOS:** `brew install libimobiledevice && idevicepair pair && cp "/var/db/lockdown/$(idevice_id -l | head -n1).plist" ~/Desktop/pairing.plist`
   - **Linux:** `sudo apt install libimobiledevice-utils && idevicepair pair && sudo cp "/var/lib/lockdown/$(idevice_id -l | head -n1).plist" ~/pairing.plist && sudo chown $USER ~/pairing.plist`
   - **Windows / GUI:** [`idevice_pair`](https://github.com/jkcoxson/idevice_pair).

---

## Step 4: Configure Hardware, Vulkan 1.4 / VirGL 3D & Boot Linux

Open the **Hardware** tab to tune the selected VM:

1. **Memory & CPU:**
   - Pick a device preset (**iPhone (4–6 GB)**: `1.0 GiB / 2 vCPU`, **iPhone Pro (8 GB)**: `1.5 GiB / 4 vCPU`, **iPhone 12 GB Pro / Duo (Entitled)**: `3.0 GiB / 4 vCPU`, **M-Series iPad Pro (Entitled)**: `4.0 GiB / 6 vCPU`) or adjust **Virtual CPUs** (`1`–`8`) and **Guest RAM** (`512`–`10,240 MiB` via slider, stepper, or `1G` / `1.5G` / `2G` / `3G` / `4G` pills — automatically selecting the **Custom** profile when customized).
   - Check the stacked **Jetsam Memory Breakdown Bar** (Guest RAM + JIT Pool + GPU Reserve + Free Margin against live `os_proc_available_memory()`).
2. **Display Adapter:**
   - **Hybrid 3D (VirGL ES 3.0 + Venus Vulkan)** *(Recommended)*: Dual-context VirtIO-GPU 1.2+ combining ANGLE Metal VirGL ES 3.0 for desktop compositors/DRI3 with in-process **VirtIO-GPU Venus Vulkan 1.4 (`KosmicKrisp` Metal 4 on iOS 26+ Apple7+ / `MoltenVK v1.4.2` on iOS 18–25)** over a zero-copy `2 GiB` PCIe BAR 2 SHM window for native Vulkan graphics (`vkcube`), Mesa Zink (`henge-gl-zink`), and GPU compute (`llama-bench` / `ggml-vulkan`).
   - **Venus Vulkan 1.4 (Compute / No VirGL):** Dedicated single-backend Venus Vulkan 1.4 mode that skips ANGLE/VirGL initialization to save host RAM on headless/compute VMs (no Xorg/Wayland VirGL/DRI3).
   - **3D VirtIO-GPU VirGL (ANGLE Metal):** Hardware-accelerated OpenGL ES 3.0 / VirGL 3D on Apple Silicon Metal via zero-copy `IOSurfaceRef` + `MTLSharedEvent` swapchains, persistent `128 MiB` Metal shader cache, and automatic 5-frame crash recovery fallback.
   - **2D VirtIO-GPU KMS (EDID + Metal):** Native `/dev/dri/card0` KMS with double-buffered Metal uploads, alpha-blended Metal hardware cursor, and dynamic EDID 1.4 resolutions (`1024×768` portrait / widescreen landscape / up to `4K UHD` external) with minimal RAM overhead. Default for Debian, Ubuntu, Alpine, Fedora, and openSUSE (automatically falls back to UEFI GOP `ramfb` until `virtio_gpu.ko` loads).
   - **2D UEFI GOP (Metal):** Universal `simpledrm`/`efifb` framebuffer (`800×600` fixed) for minimal recovery or custom kernels without `virtio-gpu`.
3. **Vulkan Driver, GPU Budget, Refresh Rate & External Display:**
   - **Vulkan Driver (Venus)** *(shown in Hybrid 3D / Venus modes)*: Pick **`Auto (Recommended)`** (selects **KosmicKrisp Metal 4** on iOS 26+ Apple7+ GPUs — HUD displays **`Hybrid KK` / `Venus KK`** — or **MoltenVK Metal 3** on iOS 18–25), **`MoltenVK (Metal 3)`**, or **`KosmicKrisp (Metal 4 · iOS 26+)`**.
   - Set **VRAM Ceiling** (`Auto`, `256`, `512`, or `1,024 MiB` — set **`512 MiB`** when running Vulkan LLM/compute workloads such as `llama-bench`), **Target Refresh Rate** (`30 Hz`, `60 Hz`, or `120 Hz` ProMotion with automatic thermal step-down), **External Resolution** (`Auto`, `720p`, `900p`, `1080p`, `1440p`, `4K UHD`), **Dual Scanout (Extended Mode)**, **OLED Screen Saver Auto-Dim**, and **Clear Metal Shader Cache** (clears both ANGLE and KosmicKrisp Mesa disk caches).
4. **Virtual Devices:**
   - Defaults to **VirtIO Input = On** (native `/dev/input/event*` keyboard with `EV_REP` autorepeat + absolute tablet), **USB 3.0 xHCI = Off** (avoids legacy xHCI initrd stalls), and **ACPI SPCR Serial Console = On**.
5. Return to **Machines** and tap **Boot**:
   - Switch anytime between **Metal Display** and the native VT100/xterm-256color **`ttyAMA0` Serial Terminal** using the top-left segmented toggle.
   - Tap the **Gauge** icon in the top bar for the **Live Performance HUD Pill** (live FPS, active backend, GPU VRAM, and thermal/Hz state).
   - Tap the **Moon** icon for the pure `#000000` drifting **OLED Screen Saver** (pauses local Metal presentation when no external monitor is connected while keeping the VM and physical keyboard/mouse active).
   - Plug in a **USB-C / HDMI / AirPlay monitor** to render Linux directly on the external display while your iPhone serves as a trackpad/keyboard Control Deck.

---

## Step 5: Installing a Graphical Desktop (Wayland GLES2 or X11 LXQt)

1. **On Any Distro (Arch, Debian, Ubuntu, Fedora, openSUSE, Alpine):**
   ```sh
   (curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh || wget -qO- http://10.0.2.4/.henge/guest-tools/install.sh) | sudo sh
   sudo henge-install-desktop --wayland   # labwc + LXQt Wayland (GLES2 for VirGL 3D)
   # or:
   sudo henge-install-desktop --x11       # Openbox / Xorg + LXQt + SDDM
   sudo reboot
   ```
   - Tip: In the **`ttyAMA0`** terminal tab, tap **`Setup`** right after **`Fit`** to run the guest-tools installer in one tap (automatically using `doas` on Alpine, root/`sudo` on Arch, and `sudo` elsewhere). Tap the top-right **`↑ NL`** scrollback pill to jump to the top, or the bottom-right **`↓`** pill to return to the bottom.
   - Automatically installs desktop packages and Mesa Venus Vulkan ICDs (`vulkan-virtio` / `mesa-vulkan-drivers` + `vulkan-tools`) via the distro's native package manager (`pacman`, `apt-get`, `dnf`, `zypper`, `apk`, `xbps`), installs & live-loads `linux-modules-extra` (`virtio_gpu`) on Ubuntu for VirtIO-GPU KMS/3D, grants non-root `/dev/dri/renderD*` `uaccess`, disables post-provisioning `cloud-init` delays, and enables `henge-xorg-autodetect` so switching between 2D GOP, 2D KMS, VirGL 3D, and Hybrid 3D works cleanly across reboots.
2. **Verifying Vulkan 1.4, GPU Compute & Mesa Zink (`Hybrid 3D`):**
   ```sh
   vulkaninfo --summary                         # Should list: Virtio-GPU Venus (Apple ... GPU)
   vkcube                                       # Hardware-accelerated Vulkan 1.4 rendering
   henge-gl-zink glxinfo -B | grep -iE 'vendor|renderer|version'  # Mesa Zink over KosmicKrisp (iOS 26+)
   henge-gl-zink glxgears                       # Vulkan-backed OpenGL via Zink
   ```
   - **For `llama.cpp` / `ggml-vulkan` compute:** Set **VRAM Ceiling** to `512 MiB` (or higher on 12–16 GB devices) and pass **`-ngl 99 -fa 0 -t 2`**. On iOS 26+ Apple7+ with **KosmicKrisp**, `int dot: 1` is enabled automatically (`~3,215 tok/s` `pp128` / `~185 tok/s` `tg64` out of the box on A18 Pro); add **`--no-host 1`** for peak generation throughput (`~3,716 tok/s` `pp128` / `~299 tok/s` `tg64`).
   - **Note on Mesa Zink (`henge-gl-zink`):** Requires **Hybrid 3D** (for Xorg/Wayland DRI3) and **KosmicKrisp (iOS 26+)** (`MoltenVK v1.4.2` lacks `robustness2.nullDescriptor`). Current Mesa `26.3.1` KosmicKrisp exposes Zink up to OpenGL `2.1` / ES `2.0` (awaiting upstream `VK_EXT_custom_border_color`); default VirGL (ANGLE Metal) remains the full OpenGL ES 3.0 desktop path.
3. **Input in Desktop Mode:**
   - **Touch:** Tap to click, 1-finger press-and-hold/drag to select or move windows, 2-finger tap to right-click, 2-finger scroll, or open the 6×3 **Split Deck** trackpad (docks side-by-side in landscape).
   - **Hardware Keyboard & Mouse:** USB-C and Bluetooth keyboards/mice work immediately via `GCKeyboard`/`GCMouse` (even while the OLED Screen Saver is active).
   - **VT Switching:** Press **`Ctrl` + `Alt` + `F1`** (or `chvt 1`) for the `tty1` console and **`Ctrl` + `Alt` + `F2`** for the graphical session.

---

## Step 6: Networking, Offline Guest Agent & WebDAV Sharing

- **Networking (`libslirp` VirtIO-Net):** Guest IP `10.0.2.15` · Gateway `10.0.2.4` · DNS `10.0.2.3`.
- **Portable Offline Guest Agent:** Installed via `curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh | sudo sh` (bundles a static `aarch64-linux-musl` `henge-guest-agent` binary directly inside the `.ipa` so minimal guests without `gcc` install immediately).
- **Host ↔ Guest Shared Folder (`Documents/Shared/`):** Place files in **Files ▸ On My iPhone ▸ HengeLinux ▸ Shared/** and mount inside Linux at `http://10.0.2.4/`:
  ```sh
  rclone mount :webdav: /mnt/ios-share --webdav-url http://10.0.2.4/ --webdav-vendor other --daemon
  ```
- **Safari OAuth & Passkey Bridge (`henge-xdg-open`):** CLI OAuth flows (`gh auth login`, `gcloud auth login`, etc.) forward `127.0.0.1` / `[::1]` callbacks through `10.0.2.4/.henge/expose-port`, open an in-app `SFSafariViewController` sheet for Face ID / Passkeys, and auto-dismiss on completion.

---

## Step 7: Building Custom Disk Images (Optional)

### Automated Builder (Linux ARM64)
```bash
make prebuilt-guest-image
# Outputs: build/prebuilt/code.fd, build/prebuilt/vars.fd, build/prebuilt/archlinux.hvsparse
```

### Interactive Archboot QEMU Installer (macOS or Linux)
```bash
# macOS: brew install qemu
# Arch:  sudo pacman -S qemu-system-aarch64 edk2-aarch64
# Debian/Ubuntu: sudo apt install qemu-system-arm qemu-efi-aarch64
make hvsparse
./scripts/provision_archlinux_arm64.sh
```

---

## Troubleshooting

- **3D VirGL Auto-Recovery Banner appears after a crash:**
  - HengeLinux's 5-frame crash sentinel automatically falls the VM back to **2D VirtIO-GPU KMS** if a 3D boot terminates unexpectedly (usually from Jetsam RAM pressure on a free-account standard ledger). Open **Information → View Boot & Serial Logs → Saved Log** to inspect the exact crash tail, lower **Guest RAM** slightly (e.g., `1,664`–`1,792 MiB` on 8 GB iPhones with VirGL 3D), or tap **Clear Metal Shader Cache** in **Hardware**, then tap **Retry VirGL 3D**.
- **Fixed `800×600` resolution or missing `/dev/dri/card0` on Ubuntu Cloud:**
  - Ensure **Hardware → Display Adapter** is set to **2D VirtIO-GPU KMS** (or **Hybrid 3D**) rather than **2D UEFI GOP**, and run the Guest Tools **`Setup`** button + `sudo henge-install-desktop` (which installs and loads `linux-modules-extra` `virtio_gpu` and updates initramfs).
- **JIT stuck on `Standby` or fails after 15 seconds:**
  - Ensure **LocalDevVPN** is connected, then tap **Enable JIT via StikDebug** in the **Machines** tab. On iOS 26+ TXM, confirm `universal.js` (or `henge-jit.js`) is assigned to `HengeLinux` in StikDebug.
- **Inspecting Engine, VirGL, or Serial Logs:**
  - Tap the **Log** icon during a running session or open **Information → View Boot & Serial Logs** before/after a session. Switch between **All**, **Engine** (ANGLE / VirGL / HengeVM lines), **Guest Serial**, and **Saved Log** (persistent on-disk boot log tail).
