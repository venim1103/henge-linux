#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# HengeLinux Portable POSIX Guest Additions Installer
#
# Works on any ARM64 Linux distribution (Arch, Debian, Ubuntu, Fedora, Alpine,
# openSUSE, Void, NixOS, etc.) without bash or python3 dependencies.
#
# Offline installation inside any HengeLinux VM:
#   curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh | sudo sh

set -eu

GATEWAY="${HENGE_GATEWAY:-10.0.2.4}"
PREFIX="${HENGE_PREFIX:-/usr/local}"
DRY_RUN=0
SKIP_NETWORK=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run|--check)
            DRY_RUN=1
            ;;
        --no-network)
            SKIP_NETWORK=1
            ;;
        --gateway)
            shift
            GATEWAY="${1:-10.0.2.4}"
            ;;
        --prefix)
            shift
            PREFIX="${1:-/usr/local}"
            ;;
        -h|--help)
            printf 'Usage: %s [--dry-run] [--no-network] [--gateway IP] [--prefix DIR]\n' "$0"
            exit 0
            ;;
        *)
            printf '[henge-install] Unknown option: %s\n' "$1" >&2
            exit 2
            ;;
    esac
    shift
done

detect_init_system() {
    if [ -d /run/systemd/system ] || [ -d /usr/lib/systemd/system ] || [ -d /lib/systemd/system ]; then
        printf 'systemd'
    elif [ -x /sbin/openrc ] || [ -d /etc/runlevels ]; then
        printf 'openrc'
    elif [ -d /etc/sv ] || [ -d /etc/runit ]; then
        printf 'runit'
    else
        printf 'unknown'
    fi
}

has_existing_network_manager() {
    if command -v NetworkManager >/dev/null 2>&1 || [ -d /etc/NetworkManager/system-connections ]; then
        return 0
    fi
    if [ -d /etc/netplan ] && ls /etc/netplan/*.yaml >/dev/null 2>&1; then
        return 0
    fi
    if [ -f /etc/network/interfaces ] && awk '/^[[:space:]]*iface[[:space:]]+/ && $2 != "lo" { found=1; exit } END { exit (found ? 0 : 1) }' /etc/network/interfaces 2>/dev/null; then
        return 0
    fi
    if [ -d /etc/systemd/network ] && ls /etc/systemd/network/*.network >/dev/null 2>&1; then
        return 0
    fi
    if command -v dhcpcd >/dev/null 2>&1 || command -v connmand >/dev/null 2>&1; then
        return 0
    fi
    return 1
}

fetch_file() {
    url="$1"
    dest="$2"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --connect-timeout 5 "$url" -o "$dest"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -T 5 -O "$dest" "$url"
    else
        return 1
    fi
}

detect_distro() {
    if [ -r /etc/os-release ]; then
        awk -F= '/^ID=/{gsub(/"/, "", $2); print tolower($2); exit}' /etc/os-release 2>/dev/null || printf 'unknown'
    else
        printf 'unknown'
    fi
}

detect_elev_cmd() {
    if command -v sudo >/dev/null 2>&1; then
        printf 'sudo'
    elif command -v doas >/dev/null 2>&1 || [ "${1:-}" = "alpine" ]; then
        printf 'doas'
    else
        printf 'sudo'
    fi
}

INIT_SYS="$(detect_init_system)"
DISTRO_ID="$(detect_distro)"
ELEV_CMD="$(detect_elev_cmd "$DISTRO_ID")"
HAS_DRM=0
if [ -e /dev/dri/card0 ]; then
    HAS_DRM=1
fi

if [ "$DRY_RUN" -eq 1 ]; then
    printf '[henge-install] Dry-run summary:\n'
    printf '  GATEWAY      = %s\n' "$GATEWAY"
    printf '  PREFIX       = %s\n' "$PREFIX"
    printf '  DISTRO       = %s\n' "$DISTRO_ID"
    printf '  INIT_SYSTEM  = %s\n' "$INIT_SYS"
    printf '  ELEV_CMD     = %s\n' "$ELEV_CMD"
    printf '  DRM_CARD0    = %s\n' "$HAS_DRM"
    exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
    printf '[henge-install] Please run as root (e.g. %s sh).\n' "$ELEV_CMD" >&2
    exit 1
fi

SCRIPT_DIR=""
if [ -f "$0" ]; then
    SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
fi

BIN_DIR="$PREFIX/bin"
mkdir -p "$BIN_DIR" /etc/profile.d "$PREFIX/share/applications" /mnt/ios-share

AGENT_DST="$BIN_DIR/henge-guest-agent"
INSTALLED_AGENT=0
TMP_DIR="$(mktemp -d /tmp/henge-install.XXXXXX)"
trap 'rm -rf "$TMP_DIR"' EXIT INT TERM

# 1. Install henge-guest-agent (prefer local/prebuilt binary, then compile C source, then script fallback)
if [ -n "$SCRIPT_DIR" ] && [ -x "$SCRIPT_DIR/henge-guest-agent" ]; then
    cp "$SCRIPT_DIR/henge-guest-agent" "$AGENT_DST"
    chmod 0755 "$AGENT_DST"
    INSTALLED_AGENT=1
elif fetch_file "http://${GATEWAY}/.henge/guest-tools/henge-guest-agent" "$TMP_DIR/henge-guest-agent" 2>/dev/null && [ -s "$TMP_DIR/henge-guest-agent" ]; then
    cp "$TMP_DIR/henge-guest-agent" "$AGENT_DST"
    chmod 0755 "$AGENT_DST"
    INSTALLED_AGENT=1
else
    SRC_C=""
    if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/henge_guest_agent.c" ]; then
        SRC_C="$SCRIPT_DIR/henge_guest_agent.c"
    elif fetch_file "http://${GATEWAY}/.henge/guest-tools/henge_guest_agent.c" "$TMP_DIR/henge_guest_agent.c" 2>/dev/null && [ -s "$TMP_DIR/henge_guest_agent.c" ]; then
        SRC_C="$TMP_DIR/henge_guest_agent.c"
    fi

    if [ -n "$SRC_C" ]; then
        CC_BIN=""
        if command -v cc >/dev/null 2>&1; then
            CC_BIN="cc"
        elif command -v gcc >/dev/null 2>&1; then
            CC_BIN="gcc"
        elif command -v clang >/dev/null 2>&1; then
            CC_BIN="clang"
        fi
        if [ -n "$CC_BIN" ] && "$CC_BIN" -O2 -Wall "$SRC_C" -o "$TMP_DIR/henge-guest-agent" 2>/dev/null; then
            cp "$TMP_DIR/henge-guest-agent" "$AGENT_DST"
            chmod 0755 "$AGENT_DST"
            INSTALLED_AGENT=1
        fi
    fi
fi

if [ "$INSTALLED_AGENT" -eq 1 ]; then
    ln -sf "$AGENT_DST" "$BIN_DIR/henge-xdg-open"
    ln -sf "$AGENT_DST" "$BIN_DIR/henge-dual-console"
    ln -sf "$AGENT_DST" "$BIN_DIR/henge-clipboard"
    printf '[henge-install] Installed unified henge-guest-agent at %s\n' "$AGENT_DST"
else
    # Fallback: install Python henge-xdg-open script if available
    if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/henge-xdg-open" ]; then
        cp "$SCRIPT_DIR/henge-xdg-open" "$BIN_DIR/henge-xdg-open"
        chmod 0755 "$BIN_DIR/henge-xdg-open"
    elif fetch_file "http://${GATEWAY}/.henge/guest-tools/henge-xdg-open" "$TMP_DIR/henge-xdg-open" 2>/dev/null; then
        cp "$TMP_DIR/henge-xdg-open" "$BIN_DIR/henge-xdg-open"
        chmod 0755 "$BIN_DIR/henge-xdg-open"
    else
        printf '[henge-install] Warning: could not install henge-guest-agent or henge-xdg-open.\n' >&2
    fi
fi

# 2. Provide xdg-open symlink ONLY when /usr/bin/xdg-open is absent (never shadow it)
if [ -L "$BIN_DIR/xdg-open" ] && [ -e /usr/bin/xdg-open ]; then
    rm -f "$BIN_DIR/xdg-open"
fi
if [ ! -e /usr/bin/xdg-open ] && [ ! -e "$BIN_DIR/xdg-open" ] && [ -x "$BIN_DIR/henge-xdg-open" ]; then
    ln -sf "$BIN_DIR/henge-xdg-open" "$BIN_DIR/xdg-open"
fi

# 3. Export $BROWSER and register XDG desktop entry for SafariSheet OAuth/Passkeys
cat <<EOF > /etc/profile.d/henge-safari-bridge.sh
# Route CLI OAuth helpers (gh, gcloud, git web--browse) to iOS SafariSheetView.
if [ -z "\${BROWSER:-}" ]; then
    export BROWSER="${BIN_DIR}/henge-xdg-open"
fi
EOF
chmod 0644 /etc/profile.d/henge-safari-bridge.sh

cat <<EOF > "$PREFIX/share/applications/henge-safari-bridge.desktop"
[Desktop Entry]
Type=Application
Name=iOS Safari Bridge
Exec=${BIN_DIR}/henge-xdg-open %u
Terminal=false
NoDisplay=true
MimeType=x-scheme-handler/http;x-scheme-handler/https;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$PREFIX/share/applications" >/dev/null 2>&1 || true
fi

# 4. Preserve existing network managers; only add fallback DHCP config when none exists
if [ "$SKIP_NETWORK" -eq 0 ]; then
    if has_existing_network_manager; then
        printf '[henge-install] Existing network manager detected; preserving distro network config.\n'
    elif [ "$INIT_SYS" = "systemd" ]; then
        mkdir -p /etc/systemd/network
        cat <<'EOF' > /etc/systemd/network/20-henge-virtio.network
[Match]
Driver=virtio_net

[Network]
DHCP=yes
DNS=10.0.2.3
EOF
        systemctl enable systemd-networkd systemd-resolved >/dev/null 2>&1 || true
        printf '[henge-install] Configured fallback systemd-networkd DHCP on virtio_net.\n'
    elif [ "$INIT_SYS" = "openrc" ] && [ -d /etc/network ]; then
        cat <<'EOF' > /etc/network/interfaces
auto lo
iface lo inet loopback

auto eth0
iface eth0 inet dhcp
EOF
        rc-update add networking boot >/dev/null 2>&1 || true
        ifup eth0 >/dev/null 2>&1 || true
        printf '[henge-install] Configured fallback OpenRC DHCP on eth0.\n'
    elif [ "$INIT_SYS" = "runit" ] && [ -d /etc/sv/dhcpcd ]; then
        ln -sf /etc/sv/dhcpcd /var/service/dhcpcd 2>/dev/null || true
        printf '[henge-install] Enabled runit dhcpcd service.\n'
    fi
fi

# 5. Load uinput module on boot (for OSC 9999 fallback when virtio-input is disabled)
if [ -d /etc/modules-load.d ] || [ "$INIT_SYS" = "systemd" ]; then
    mkdir -p /etc/modules-load.d
    printf 'uinput\n' > /etc/modules-load.d/henge-uinput.conf
elif [ "$INIT_SYS" = "openrc" ] && [ -f /etc/modules ]; then
    grep -qx 'uinput' /etc/modules 2>/dev/null || printf 'uinput\n' >> /etc/modules
fi

# 6. Install idempotent henge-grow-root helper for automatic root partition/FS expansion
SBIN_DIR="$PREFIX/sbin"
mkdir -p "$SBIN_DIR"
cat <<'EOF' > "$SBIN_DIR/henge-grow-root"
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Automatically grow the root GPT partition and filesystem when the host
# expands the virtual NVMe/VirtIO disk image (idempotent; no-op if already grown).
set -eu

ROOT_DEV=""
if command -v findmnt >/dev/null 2>&1; then
    ROOT_DEV="$(findmnt -n -o SOURCE / 2>/dev/null || true)"
fi
if [ -z "$ROOT_DEV" ]; then
    ROOT_DEV="$(awk '$2 == "/" && $1 ~ /^\/dev\// { print $1; exit }' /proc/mounts 2>/dev/null || true)"
fi
case "$ROOT_DEV" in
    /dev/*) ;;
    *) exit 0 ;;
esac

ROOT_REAL="$(readlink -f "$ROOT_DEV" 2>/dev/null || printf '%s' "$ROOT_DEV")"
PART_NAME="${ROOT_REAL#/dev/}"
DISK_NAME=""
PART_NUM=""
case "$PART_NAME" in
    nvme*p[0-9]*|mmcblk*p[0-9]*|loop*p[0-9]*)
        DISK_NAME="${PART_NAME%p*}"
        PART_NUM="${PART_NAME##*p}"
        ;;
    [a-z]*[0-9]*)
        DISK_NAME="$(printf '%s' "$PART_NAME" | sed 's/[0-9]*$//')"
        PART_NUM="$(printf '%s' "$PART_NAME" | sed 's/^[^0-9]*//')"
        ;;
    *)
        exit 0
        ;;
esac

[ -n "$DISK_NAME" ] && [ -n "$PART_NUM" ] || exit 0
DISK_DEV="/dev/$DISK_NAME"
SYS_DISK="/sys/class/block/$DISK_NAME"
SYS_PART="/sys/class/block/$PART_NAME"
[ -r "$SYS_DISK/size" ] && [ -r "$SYS_PART/start" ] && [ -r "$SYS_PART/size" ] || exit 0

DISK_SECTORS="$(cat "$SYS_DISK/size")"
PART_START="$(cat "$SYS_PART/start")"
PART_SIZE="$(cat "$SYS_PART/size")"
PART_END=$((PART_START + PART_SIZE))

if [ $((DISK_SECTORS - PART_END)) -le 32768 ]; then
    exit 0
fi

if command -v growpart >/dev/null 2>&1; then
    growpart "$DISK_DEV" "$PART_NUM" || true
elif command -v sfdisk >/dev/null 2>&1; then
    printf ', +\n' | sfdisk --no-reread -N "$PART_NUM" --force "$DISK_DEV" >/dev/null 2>&1 || true
    if command -v partx >/dev/null 2>&1; then
        partx -u "$DISK_DEV" 2>/dev/null || true
    elif command -v partprobe >/dev/null 2>&1; then
        partprobe "$DISK_DEV" 2>/dev/null || true
    fi
fi

FS_TYPE=""
if command -v blkid >/dev/null 2>&1; then
    FS_TYPE="$(blkid -o value -s TYPE "$ROOT_REAL" 2>/dev/null || true)"
fi
if [ -z "$FS_TYPE" ]; then
    FS_TYPE="$(awk '$2 == "/" { print $3; exit }' /proc/mounts 2>/dev/null || true)"
fi

case "$FS_TYPE" in
    ext2|ext3|ext4)
        command -v resize2fs >/dev/null 2>&1 && resize2fs "$ROOT_REAL"
        ;;
    xfs)
        command -v xfs_growfs >/dev/null 2>&1 && xfs_growfs /
        ;;
    btrfs)
        command -v btrfs >/dev/null 2>&1 && btrfs filesystem resize max /
        ;;
esac
EOF
chmod 0755 "$SBIN_DIR/henge-grow-root"
if [ "$INIT_SYS" = "systemd" ]; then
    mkdir -p /etc/systemd/system/multi-user.target.wants
    cat <<EOF > /etc/systemd/system/henge-grow-root.service
[Unit]
Description=HengeLinux Automatic Root Partition & Filesystem Expansion
After=local-fs.target
Before=multi-user.target

[Service]
Type=oneshot
ExecStart=${SBIN_DIR}/henge-grow-root
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
    ln -sf /etc/systemd/system/henge-grow-root.service /etc/systemd/system/multi-user.target.wants/henge-grow-root.service
    printf '[henge-install] Installed systemd henge-grow-root.service.\n'
elif [ "$INIT_SYS" = "openrc" ] && [ -d /etc/local.d ]; then
    cat <<EOF > /etc/local.d/henge-grow-root.start
#!/bin/sh
exec ${SBIN_DIR}/henge-grow-root
EOF
    chmod 0755 /etc/local.d/henge-grow-root.start
    rc-update add local default >/dev/null 2>&1 || true
    printf '[henge-install] Installed OpenRC henge-grow-root.start.\n'
fi

# 7. Upgrade invoking user's shell from dash/sh to /bin/bash when available (fixes arrow keys & history)
INVOKING_USER="${SUDO_USER:-${DOAS_USER:-}}"
if [ -n "$INVOKING_USER" ] && [ "$INVOKING_USER" != "root" ] && [ -x /bin/bash ]; then
    CURR_SHELL="$(awk -F: -v u="$INVOKING_USER" '$1 == u { print $7; exit }' /etc/passwd 2>/dev/null || true)"
    case "$CURR_SHELL" in
        /bin/sh|/bin/dash|/usr/bin/dash|"")
            if command -v chsh >/dev/null 2>&1; then
                chsh -s /bin/bash "$INVOKING_USER" >/dev/null 2>&1 || true
            elif command -v usermod >/dev/null 2>&1; then
                usermod -s /bin/bash "$INVOKING_USER" >/dev/null 2>&1 || true
            fi
            printf '[henge-install] Switched login shell for %s to /bin/bash.\n' "$INVOKING_USER"
            ;;
    esac
fi

# 8. Trim heavy Ubuntu cloud background daemons, disable post-provisioning cloud-init delays, ensure Arch sudo/desktop user, and install virtio-gpu kernel module if absent
case "$DISTRO_ID" in
    arch|archarm)
        if [ "$SKIP_NETWORK" -eq 0 ] && command -v pacman >/dev/null 2>&1 && ! command -v sudo >/dev/null 2>&1; then
            pacman -Syu --noconfirm --needed sudo >/dev/null 2>&1 || true
        fi
        mkdir -p /etc/sudoers.d
        printf '%%wheel ALL=(ALL:ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/10-henge-wheel
        chmod 0440 /etc/sudoers.d/10-henge-wheel
        if ! id -u linux >/dev/null 2>&1 && ! id -u arch >/dev/null 2>&1; then
            if command -v useradd >/dev/null 2>&1; then
                useradd -m -G wheel,video,input,audio -s /bin/bash linux >/dev/null 2>&1 || true
                printf 'linux:linux\n' | chpasswd >/dev/null 2>&1 || true
                printf '[henge-install] Created Arch desktop/sudo user "linux" (password: "linux").\n'
            fi
        else
            for u in linux arch; do
                if id -u "$u" >/dev/null 2>&1 && command -v usermod >/dev/null 2>&1; then
                    usermod -aG wheel,video,input,audio "$u" >/dev/null 2>&1 || true
                fi
            done
        fi
        ;;
esac
if [ -d /etc/cloud ] && [ ! -e /etc/cloud/cloud-init.disabled ]; then
    : > /etc/cloud/cloud-init.disabled
    printf '[henge-install] Created /etc/cloud/cloud-init.disabled (prevents post-setup cloud-init stalls on reboot).\n'
fi
if [ "$INIT_SYS" = "systemd" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl mask systemd-networkd-wait-online.service >/dev/null 2>&1 || true
fi
if [ "$DISTRO_ID" = "ubuntu" ] && [ "$INIT_SYS" = "systemd" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl disable --now \
        snapd.service snapd.socket snapd.seeded.service \
        unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer \
        multipathd.service multipathd.socket ModemManager.service >/dev/null 2>&1 || true
    printf '[henge-install] Disabled heavy Ubuntu cloud background daemons.\n'
fi
if [ "$DISTRO_ID" = "ubuntu" ] && [ "$SKIP_NETWORK" -eq 0 ] && command -v apt-get >/dev/null 2>&1; then
    if ! modinfo virtio_gpu >/dev/null 2>&1; then
        printf '[henge-install] Installing Ubuntu linux-modules-extra-%s for VirtIO-GPU KMS...\n' "$(uname -r)"
        DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1 || true
        if DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "linux-modules-extra-$(uname -r)" >/dev/null 2>&1; then
            mkdir -p /etc/modules-load.d
            printf 'virtio_gpu\n' > /etc/modules-load.d/henge-virtio-gpu.conf
            modprobe virtio_gpu >/dev/null 2>&1 || true
            update-initramfs -u >/dev/null 2>&1 || true
            printf '[henge-install] Installed linux-modules-extra-%s (VirtIO-GPU KMS active).\n' "$(uname -r)"
        fi
    fi
fi

# 9. Install distro-aware henge-install-desktop helper (Wayland GLES2/pixman labwc + LXQt or X11)
cat <<'EOF' > "$BIN_DIR/henge-install-desktop"
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Install lightweight LXQt + labwc (Wayland) and Openbox/Xorg + SDDM
# across all supported ARM64 Linux distros with distro-appropriate defaults.
# Usage: henge-install-desktop [--wayland|--x11]
set -eu

DISTRO="unknown"
VERSION_CODENAME=""
if [ -r /etc/os-release ]; then
    DISTRO="$(awk -F= '/^ID=/{gsub(/"/, "", $2); print tolower($2); exit}' /etc/os-release 2>/dev/null || printf 'unknown')"
    VERSION_CODENAME="$(awk -F= '/^VERSION_CODENAME=/{gsub(/"/, "", $2); print tolower($2); exit}' /etc/os-release 2>/dev/null || true)"
fi

ELEV_CMD="sudo"
if ! command -v sudo >/dev/null 2>&1 && { command -v doas >/dev/null 2>&1 || [ "$DISTRO" = "alpine" ]; }; then
    ELEV_CMD="doas"
fi

if [ "$(id -u)" -ne 0 ]; then
    printf 'Run as root: %s henge-install-desktop [--wayland|--x11]\n' "$ELEV_CMD" >&2
    exit 1
fi

SESSION_PREF="auto"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --wayland) SESSION_PREF="wayland" ;;
        --x11)     SESSION_PREF="x11" ;;
        -h|--help)
            printf 'Usage: %s henge-install-desktop [--wayland|--x11]\n' "$ELEV_CMD"
            exit 0
            ;;
        *)
            printf '[henge-desktop] Unknown option: %s\n' "$1" >&2
            exit 2
            ;;
    esac
    shift
done

APT_UPDATED=0
if [ "$SESSION_PREF" = "auto" ]; then
    if [ ! -e /dev/dri/card0 ]; then
        # 2D UEFI GOP (/dev/fb0 only): wlroots/labwc requires DRM KMS, so default to X11
        SESSION_PREF="x11"
    else
        case "$DISTRO" in
            alpine|arch|archarm|fedora|opensuse*|void)
                SESSION_PREF="wayland"
                ;;
            debian|ubuntu)
                # Default Debian & Ubuntu (24.04/26.04) to X11 so lxqt-panel & Openbox work out of the box
                SESSION_PREF="x11"
                ;;
            *)
                if [ -e /dev/dri/renderD128 ]; then
                    SESSION_PREF="wayland"
                else
                    SESSION_PREF="x11"
                fi
                ;;
        esac
    fi
fi

printf '[henge-desktop] Detected distro: %s (session=%s)\n' "$DISTRO" "$SESSION_PREF"

if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    if [ "$APT_UPDATED" -eq 0 ]; then
        apt-get update
    fi
    apt-get install -y --no-install-recommends \
        lxqt-core lxqt-panel lxqt-session lxqt-globalkeys openbox sddm \
        xorg xserver-xorg-video-fbdev qterminal pcmanfm-qt \
        lxqt-themes breeze-icon-theme hicolor-icon-theme fonts-dejavu-core \
        desktop-file-utils shared-mime-info dbus-x11 scrot \
        libgl1-mesa-dri libegl-mesa0 libgles2 mesa-utils
    for opt_pkg in lxqt-menu-data lxmenu-data lxqt-config lxqt-runner lxqt-notificationd lxqt-policykit lxqt-qtplugin featherpad; do
        apt-get install -y --no-install-recommends "$opt_pkg" 2>/dev/null || true
    done
    if [ "$SESSION_PREF" = "wayland" ]; then
        if ! apt-get install -y --no-install-recommends lxqt-wayland-session labwc xwayland wayland-protocols 2>/dev/null; then
            printf '[henge-desktop] lxqt-wayland-session unavailable on %s; keeping X11 LXQt session.\n' "$DISTRO"
            SESSION_PREF="x11"
        else
            for wl_pkg in qt6-wayland liblayershellqtinterface6 layer-shell-qt; do
                apt-get install -y --no-install-recommends "$wl_pkg" 2>/dev/null || true
            done
        fi
    fi
    if [ "$DISTRO" = "ubuntu" ]; then
        if apt-get install -y --no-install-recommends "linux-modules-extra-$(uname -r)" 2>/dev/null; then
            mkdir -p /etc/modules-load.d
            printf 'virtio_gpu\n' > /etc/modules-load.d/henge-virtio-gpu.conf
            modprobe virtio_gpu >/dev/null 2>&1 || true
            update-initramfs -u >/dev/null 2>&1 || true
        fi
    fi
    if [ "$DISTRO" = "debian" ] && [ "$VERSION_CODENAME" = "trixie" ]; then
        ADDED_TBP=0
        if ! apt-cache policy 2>/dev/null | grep -Eq '(^|[,[:space:]])(a|n)=trixie-backports([,[:space:]]|$)'; then
            if [ -r /usr/share/keyrings/debian-archive-keyring.gpg ]; then
                mkdir -p /etc/apt/sources.list.d
                cat <<'BPEOF' > /etc/apt/sources.list.d/henge-trixie-backports.sources
Types: deb
URIs: http://deb.debian.org/debian
Suites: trixie-backports
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
BPEOF
                ADDED_TBP=1
                if ! apt-get update 2>/dev/null; then
                    rm -f /etc/apt/sources.list.d/henge-trixie-backports.sources
                    ADDED_TBP=0
                fi
            fi
        fi
        if apt-get install -y --no-install-recommends -t trixie-backports \
            mesa-vulkan-drivers libgl1-mesa-dri libegl-mesa0 libglx-mesa0 vulkan-tools 2>/dev/null; then
            printf '[henge-desktop] Installed Mesa Vulkan (Venus WSI) from trixie-backports.\n'
        else
            if [ "$ADDED_TBP" -eq 1 ]; then
                rm -f /etc/apt/sources.list.d/henge-trixie-backports.sources
            fi
            apt-get install -y --no-install-recommends mesa-vulkan-drivers vulkan-tools 2>/dev/null || true
        fi
    else
        apt-get install -y --no-install-recommends mesa-vulkan-drivers vulkan-tools 2>/dev/null || true
    fi
    systemctl set-default graphical.target >/dev/null 2>&1 || true
    systemctl enable --force sddm >/dev/null 2>&1 || true
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y --setopt=install_weak_deps=False \
        lxqt-session lxqt-panel lxqt-runner lxqt-config lxqt-themes openbox \
        sddm qterminal pcmanfm-qt xorg-x11-server-Xorg dbus-x11 \
        mesa-dri-drivers mesa-libEGL mesa-libGLES
    FEDORA_OPT_PKGS="xorg-x11-drv-fbdev xorg-x11-drv-libinput xkeyboard-config xkbcomp dejavu-sans-fonts breeze-icon-theme hicolor-icon-theme lxqt-qtplugin lxqt-policykit lxqt-notificationd mesa-vulkan-drivers vulkan-tools glx-utils"
    if ! dnf install -y --setopt=install_weak_deps=False --skip-unavailable $FEDORA_OPT_PKGS 2>/dev/null; then
        for opt_pkg in $FEDORA_OPT_PKGS; do
            dnf install -y --setopt=install_weak_deps=False "$opt_pkg" 2>/dev/null || true
        done
    fi
    if [ "$SESSION_PREF" = "wayland" ]; then
        dnf install -y --setopt=install_weak_deps=False --skip-unavailable labwc lxqt-wayland-session xorg-x11-server-Xwayland 2>/dev/null || \
        dnf install -y --setopt=install_weak_deps=False labwc lxqt-wayland-session xorg-x11-server-Xwayland 2>/dev/null || true
    fi
    systemctl set-default graphical.target >/dev/null 2>&1 || true
    systemctl enable --force sddm >/dev/null 2>&1 || true
elif command -v zypper >/dev/null 2>&1; then
    zypper --non-interactive install --no-recommends \
        lxqt-session lxqt-panel lxqt-runner lxqt-config lxqt-themes lxqt-qtplugin \
        lxqt-policykit lxqt-notificationd openbox sddm qterminal pcmanfm-qt \
        xorg-x11-server xf86-input-libinput xkeyboard-config xkbcomp \
        dejavu-fonts hicolor-icon-theme dbus-1-tools polkit \
        Mesa-dri Mesa-libEGL1
    for opt_pkg in xf86-video-fbdev libinput-udev kf6-breeze-icons breeze5-icons wallpaper-branding-openSUSE libvulkan_virtio vulkan-tools Mesa-demo-x; do
        zypper --non-interactive --no-refresh install --no-recommends "$opt_pkg" 2>/dev/null || true
    done
    if [ "$SESSION_PREF" = "wayland" ]; then
        zypper --non-interactive --no-refresh install --no-recommends labwc lxqt-wayland-session xwayland 2>/dev/null || true
    fi
    systemctl set-default graphical.target >/dev/null 2>&1 || true
    systemctl enable --force sddm >/dev/null 2>&1 || true
    systemctl enable polkit >/dev/null 2>&1 || true
elif command -v apk >/dev/null 2>&1; then
    if [ -f /etc/apk/repositories ] && ! grep -Eq '^[[:space:]]*[^#].*/community([[:space:]]|$)' /etc/apk/repositories 2>/dev/null; then
        sed -i -E 's|^[[:space:]]*#[[:space:]]*(https?://.*/community)|\1|' /etc/apk/repositories 2>/dev/null || true
    fi
    apk update
    apk add xorg-server xf86-video-fbdev xf86-input-libinput eudev \
        mesa-dri-gallium mesa-egl mesa-gles \
        lxqt-desktop openbox qterminal pcmanfm-qt sddm dbus dbus-x11 \
        elogind polkit-elogind lxqt-policykit font-dejavu
    apk add breeze-icons 2>/dev/null || true
    apk add mesa-vulkan-virtio vulkan-tools 2>/dev/null || true
    if [ "$SESSION_PREF" = "wayland" ]; then
        apk add labwc xwayland 2>/dev/null || true
        apk add lxqt-wayland-session 2>/dev/null || true
    fi
    setup-devd udev >/dev/null 2>&1 || true
    mkdir -p /etc/sddm.conf.d
    cat <<'SDEOF' > /etc/sddm.conf.d/10-henge-software.conf
[General]
GreeterEnvironment=QT_QUICK_BACKEND=software,QML_DISABLE_DISK_CACHE=1
SDEOF
    rc-update add dbus default >/dev/null 2>&1 || true
    rc-update add elogind default >/dev/null 2>&1 || true
    rc-update add polkit default >/dev/null 2>&1 || true
    rc-update add sddm default >/dev/null 2>&1 || true
elif command -v pacman >/dev/null 2>&1; then
    pacman -Syu --noconfirm --needed \
        sudo xorg-server xf86-video-fbdev xf86-input-libinput mesa mesa-utils \
        lxqt openbox sddm qterminal pcmanfm-qt breeze-icons ttf-dejavu \
        polkit lxqt-policykit
    pacman -S --noconfirm --needed vulkan-virtio vulkan-tools 2>/dev/null || true
    if [ "$SESSION_PREF" = "wayland" ]; then
        pacman -S --noconfirm --needed labwc lxqt-wayland-session xorg-xwayland 2>/dev/null || true
    fi
    mkdir -p /etc/sudoers.d
    printf '%%wheel ALL=(ALL:ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/10-henge-wheel
    chmod 0440 /etc/sudoers.d/10-henge-wheel
    ARCH_DESKTOP_USER=""
    if id -u linux >/dev/null 2>&1; then
        ARCH_DESKTOP_USER="linux"
    elif id -u arch >/dev/null 2>&1; then
        ARCH_DESKTOP_USER="arch"
    else
        ARCH_DESKTOP_USER="linux"
        useradd -m -G wheel,video,input,audio -s /bin/bash "$ARCH_DESKTOP_USER" 2>/dev/null || true
        printf '%s:%s\n' "$ARCH_DESKTOP_USER" "$ARCH_DESKTOP_USER" | chpasswd 2>/dev/null || true
        printf '[henge-desktop] Created Arch desktop/sudo user "%s" (password: "%s").\n' "$ARCH_DESKTOP_USER" "$ARCH_DESKTOP_USER"
    fi
    usermod -aG wheel,video,input,audio "$ARCH_DESKTOP_USER" >/dev/null 2>&1 || true
    systemctl set-default graphical.target >/dev/null 2>&1 || true
    systemctl enable --force sddm >/dev/null 2>&1 || true
    systemctl enable polkit >/dev/null 2>&1 || true
elif command -v xbps-install >/dev/null 2>&1; then
    xbps-install -Sy xorg-minimal xf86-video-fbdev xf86-input-libinput mesa-dri \
        lxqt openbox sddm qterminal pcmanfm-qt dbus polkit lxqt-policykit dejavu-fonts-ttf
    xbps-install -y mesa-vulkan-virtio vulkan-tools 2>/dev/null || true
    if [ "$SESSION_PREF" = "wayland" ]; then
        xbps-install -y labwc xorg-server-xwayland 2>/dev/null || true
        xbps-install -y lxqt-wayland-session 2>/dev/null || true
    fi
    ln -sf /etc/sv/dbus /var/service/dbus 2>/dev/null || true
    ln -sf /etc/sv/polkitd /var/service/polkitd 2>/dev/null || true
    ln -sf /etc/sv/sddm /var/service/sddm 2>/dev/null || true
else
    printf '[henge-desktop] Unsupported package manager on %s.\n' "$DISTRO" >&2
    exit 1
fi

# On distros where labwc is installed without upstream lxqt-wayland-session (e.g. Alpine 3.23),
# install a clean LXQt+labwc Wayland session entry using labwc -S so logout/poweroff exits cleanly.
if [ "$SESSION_PREF" = "wayland" ] && command -v labwc >/dev/null 2>&1; then
    HAS_LXQT_WL=0
    for s in /usr/share/wayland-sessions/*lxqt*.desktop; do
        if [ -f "$s" ]; then
            HAS_LXQT_WL=1
            break
        fi
    done
    if [ "$HAS_LXQT_WL" -eq 0 ]; then
        cat <<'LWEOF' > /usr/local/bin/henge-startlxqt-wayland
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Start LXQt inside labwc on distros without the lxqt-wayland-session package.
if [ -r /etc/profile.d/henge-gpu.sh ]; then
    . /etc/profile.d/henge-gpu.sh
fi
export XDG_CURRENT_DESKTOP="LXQt:labwc:wlroots"
export XDG_SESSION_TYPE="wayland"
export QT_QPA_PLATFORM="wayland;xcb"
exec labwc -S "lxqt-session"
LWEOF
        chmod 0755 /usr/local/bin/henge-startlxqt-wayland
        mkdir -p /usr/share/wayland-sessions
        cat <<'DWEOF' > /usr/share/wayland-sessions/lxqt-wayland.desktop
[Desktop Entry]
Type=Application
Name=LXQt (Wayland)
Comment=LXQt Desktop on labwc Wayland Compositor
Exec=/usr/local/bin/henge-startlxqt-wayland
TryExec=labwc
DesktopNames=LXQt;labwc;wlroots
DWEOF
        printf '[henge-desktop] Installed fallback /usr/share/wayland-sessions/lxqt-wayland.desktop (labwc).\n'
    fi
fi

cat <<'ZEOF' > /usr/local/bin/henge-gl-zink
#!/bin/sh
# Run OpenGL apps over Mesa Zink (Vulkan 1.4 via VirtIO-GPU Venus).
# Use Hybrid 3D mode (for Xorg/Wayland DRI3) with KosmicKrisp (Metal 4, iOS 26+)
# for full robustness2.nullDescriptor / OpenGL 3.3+ / ES 3.1+ support.
set -eu
export MESA_LOADER_DRIVER_OVERRIDE=zink
exec "$@"
ZEOF
chmod 0755 /usr/local/bin/henge-gl-zink

# Pre-seed LXQt window manager (X11: openbox) and Wayland compositor (labwc) so first login
# opens the full desktop directly instead of blocking on the LXQt Session Settings dialog.
seed_lxqt_session_conf() {
    conf_path="$1"
    is_user_file="$2"
    conf_dir="$(dirname "$conf_path")"
    mkdir -p "$conf_dir"
    if [ ! -s "$conf_path" ]; then
        if [ "$is_user_file" = "1" ]; then
            cat <<'SXEOF' > "$conf_path"
[General]
__userfile__=true
window_manager=openbox
compositor=labwc
SXEOF
        else
            cat <<'SXEOF' > "$conf_path"
[General]
window_manager=openbox
compositor=labwc
SXEOF
        fi
        return 0
    fi
    tmp_conf="${conf_path}.henge.$$"
    awk '
        BEGIN { in_gen = 0; seen_gen = 0; has_wm = 0; has_comp = 0 }
        /^\[General\][[:space:]]*$/ {
            in_gen = 1; seen_gen = 1; print; next
        }
        /^\[.*\]/ {
            if (in_gen) {
                if (!has_wm) print "window_manager=openbox"
                if (!has_comp) print "compositor=labwc"
                in_gen = 0
            }
            print; next
        }
        in_gen && /^window_manager=/ {
            if ($0 ~ /^window_manager=[[:space:]]*$/) {
                print "window_manager=openbox"
            } else {
                print
            }
            has_wm = 1; next
        }
        in_gen && /^compositor=/ {
            if ($0 ~ /^compositor=[[:space:]]*$/) {
                print "compositor=labwc"
            } else {
                print
            }
            has_comp = 1; next
        }
        { print }
        END {
            if (!seen_gen) {
                print "[General]"
                print "window_manager=openbox"
                print "compositor=labwc"
            } else if (in_gen) {
                if (!has_wm) print "window_manager=openbox"
                if (!has_comp) print "compositor=labwc"
            }
        }
    ' "$conf_path" > "$tmp_conf" 2>/dev/null || true
    if [ -s "$tmp_conf" ]; then
        mv -f "$tmp_conf" "$conf_path"
    else
        rm -f "$tmp_conf"
    fi
}

seed_lxqt_session_conf /etc/xdg/lxqt/session.conf 0
seed_lxqt_session_conf /etc/skel/.config/lxqt/session.conf 1
if [ -r /etc/passwd ]; then
    awk -F: '$3 >= 1000 && $3 < 65000 && $6 ~ /^\/home\// { print $1 ":" $3 ":" $4 ":" $6 }' /etc/passwd | \
    while IFS=: read -r uname uid gid uhome; do
        [ -d "$uhome" ] || continue
        seed_lxqt_session_conf "$uhome/.config/lxqt/session.conf" 1
        chown -R "${uid}:${gid}" "$uhome/.config/lxqt" 2>/dev/null || true
    done
fi

# Allow active local desktop sessions (and wheel/sudo users) to power off, reboot, or suspend
# even when a serial console session (e.g. ttyAMA0 root on Arch) is concurrently logged in.
mkdir -p /etc/polkit-1/rules.d
cat <<'PKEOF' > /etc/polkit-1/rules.d/49-henge-power.rules
// Allow local desktop sessions and admin groups to power off/reboot/suspend this VM
// even when another session (such as ttyAMA0 serial console) is concurrently active.
polkit.addRule(function(action, subject) {
    if ((action.id == "org.freedesktop.login1.power-off" ||
         action.id == "org.freedesktop.login1.power-off-multiple-sessions" ||
         action.id == "org.freedesktop.login1.power-off-ignore-inhibit" ||
         action.id == "org.freedesktop.login1.reboot" ||
         action.id == "org.freedesktop.login1.reboot-multiple-sessions" ||
         action.id == "org.freedesktop.login1.reboot-ignore-inhibit" ||
         action.id == "org.freedesktop.login1.suspend" ||
         action.id == "org.freedesktop.login1.suspend-multiple-sessions" ||
         action.id == "org.freedesktop.login1.hibernate" ||
         action.id == "org.freedesktop.login1.hibernate-multiple-sessions") &&
        ((subject.local && subject.active) ||
         subject.isInGroup("wheel") ||
         subject.isInGroup("sudo"))) {
        return polkit.Result.YES;
    }
});
PKEOF
chmod 0644 /etc/polkit-1/rules.d/49-henge-power.rules

# Configure qterminal as the default terminal emulator so "Open in Terminal" never fails looking for xterm
if command -v qterminal >/dev/null 2>&1; then
    if command -v update-alternatives >/dev/null 2>&1 && [ -x /usr/bin/qterminal ]; then
        update-alternatives --set x-terminal-emulator /usr/bin/qterminal >/dev/null 2>&1 || true
    fi
    if ! command -v xterm >/dev/null 2>&1; then
        cat <<'XTEOF' > /usr/local/bin/xterm
#!/bin/sh
# Fallback xterm shim routing desktop "Open in Terminal" calls to qterminal.
exec qterminal "$@"
XTEOF
        chmod 0755 /usr/local/bin/xterm
    fi
    mkdir -p /etc/xdg/libfm-qt
    if [ ! -s /etc/xdg/libfm-qt/settings.conf ]; then
        cat <<'LFEOF' > /etc/xdg/libfm-qt/settings.conf
[System]
Terminal=qterminal
LFEOF
    fi
fi

# Provide a default desktop wallpaper/background and Terminal=qterminal when minimal images ship none
if [ ! -s /etc/xdg/pcmanfm-qt/lxqt/settings.conf ]; then
    WALLPAPER=""
    for wp in \
        /usr/share/wallpapers/openSUSEdefault/contents/images/*.jpg \
        /usr/share/wallpapers/openSUSEdefault/contents/images/*.png \
        /usr/share/lxqt/wallpapers/* \
        /usr/share/lxqt/themes/*/wallpaper.* \
        /usr/share/lxqt/themes/*/*.png \
        /usr/share/lxqt/themes/*/*.jpg; do
        if [ -f "$wp" ]; then
            WALLPAPER="$wp"
            break
        fi
    done
    mkdir -p /etc/xdg/pcmanfm-qt/lxqt
    if [ -n "$WALLPAPER" ]; then
        cat <<WEOF > /etc/xdg/pcmanfm-qt/lxqt/settings.conf
[System]
Terminal=qterminal

[Desktop]
BgColor=#1e293b
Wallpaper=${WALLPAPER}
WallpaperMode=zoom
WEOF
    else
        cat <<'WEOF' > /etc/xdg/pcmanfm-qt/lxqt/settings.conf
[System]
Terminal=qterminal

[Desktop]
BgColor=#1e293b
WallpaperMode=color
WEOF
    fi
fi

# Seed SDDM default session to LXQt (Wayland or X11) so bare labwc.desktop is never preselected
DEFAULT_SESSION=""
if [ "$SESSION_PREF" = "wayland" ]; then
    for s in /usr/share/wayland-sessions/lxqt-wayland.desktop /usr/share/wayland-sessions/*lxqt*.desktop; do
        if [ -f "$s" ]; then
            DEFAULT_SESSION="$s"
            break
        fi
    done
fi
if [ -z "$DEFAULT_SESSION" ]; then
    for s in /usr/share/xsessions/lxqt.desktop /usr/share/xsessions/*lxqt*.desktop; do
        if [ -f "$s" ]; then
            DEFAULT_SESSION="$s"
            break
        fi
    done
fi
if [ -n "$DEFAULT_SESSION" ]; then
    mkdir -p /var/lib/sddm
    LAST_USER=""
    if [ -r /var/lib/sddm/state.conf ]; then
        LAST_USER="$(awk -F= '/^User=/{print $2; exit}' /var/lib/sddm/state.conf 2>/dev/null || true)"
    fi
    {
        printf '[Last]\n'
        printf 'Session=%s\n' "$DEFAULT_SESSION"
        if [ -n "$LAST_USER" ]; then
            printf 'User=%s\n' "$LAST_USER"
        fi
    } > /var/lib/sddm/state.conf
    chown sddm:sddm /var/lib/sddm /var/lib/sddm/state.conf 2>/dev/null || true
    # Keep prebuilt Arch /etc/sddm.conf.d/hengelinux.conf aligned with chosen session & desktop user
    if [ -f /etc/sddm.conf.d/hengelinux.conf ]; then
        SESSION_BASENAME="$(basename "$DEFAULT_SESSION" .desktop)"
        sed -i -E "s|^Session=.*|Session=${SESSION_BASENAME}|" /etc/sddm.conf.d/hengelinux.conf 2>/dev/null || true
        if [ -n "${ARCH_DESKTOP_USER:-}" ]; then
            sed -i -E "s|^User=.*|User=${ARCH_DESKTOP_USER}|" /etc/sddm.conf.d/hengelinux.conf 2>/dev/null || true
        fi
    fi
    printf '[henge-desktop] Default SDDM session set to %s.\n' "$DEFAULT_SESSION"
fi

if [ -x /usr/local/sbin/henge-xorg-autodetect ]; then
    /usr/local/sbin/henge-xorg-autodetect || true
elif [ -e /dev/dri/card0 ]; then
    rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
    printf '[henge-desktop] /dev/dri/card0 detected; using native KMS modesetting.\n'
else
    HAS_FBDEV_DRV=0
    for drv in /usr/lib64/xorg/modules/drivers/fbdev_drv.so /usr/lib/xorg/modules/drivers/fbdev_drv.so /usr/lib/*/xorg/modules/drivers/fbdev_drv.so; do
        if [ -f "$drv" ]; then
            HAS_FBDEV_DRV=1
            break
        fi
    done
    if [ "$HAS_FBDEV_DRV" -eq 1 ]; then
        mkdir -p /etc/X11/xorg.conf.d
        cat <<'XEOF' > /etc/X11/xorg.conf.d/10-fbdev.conf
Section "Device"
    Identifier "EFIFB"
    Driver "fbdev"
    Option "fbdev" "/dev/fb0"
EndSection
XEOF
        printf '[henge-desktop] Configured /etc/X11/xorg.conf.d/10-fbdev.conf for UEFI GOP.\n'
    else
        rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
    fi
fi

if [ ! -e /dev/dri/card0 ] && [ ! -e /etc/X11/xorg.conf.d/10-fbdev.conf ]; then
    printf '[henge-desktop] Warning: no /dev/dri/card0 and no Xorg fbdev_drv.so present; switch Hardware -> Display Adapter to 2D VirtIO-GPU KMS or Hybrid 3D for graphical sessions.\n' >&2
fi

if [ -d /etc/udev/rules.d ] || command -v udevadm >/dev/null 2>&1; then
    mkdir -p /etc/udev/rules.d
    cat <<'UEOF' > /etc/udev/rules.d/72-henge-fbdev-seat.rules
# Ensure systemd-logind marks seat0 CanGraphical=yes on UEFI GOP (/dev/fb0 without /dev/dri/card0)
SUBSYSTEM=="graphics", KERNEL=="fb[0-9]*", TAG+="seat", TAG+="master-of-seat"
# Grant active seat users non-root access to /dev/dri/renderD* (VirtIO-GPU VirGL & Venus Vulkan)
SUBSYSTEM=="drm", KERNEL=="renderD[0-9]*", TAG+="uaccess"
UEOF
    if command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=graphics >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=drm >/dev/null 2>&1 || true
    fi
fi

if [ -d /etc/cloud ] && [ ! -e /etc/cloud/cloud-init.disabled ]; then
    : > /etc/cloud/cloud-init.disabled
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl mask systemd-networkd-wait-online.service >/dev/null 2>&1 || true
fi

printf '[henge-desktop] Desktop installed (%s)! Reboot now with: %s reboot\n' "$SESSION_PREF" "$ELEV_CMD"
EOF
chmod 0755 "$BIN_DIR/henge-install-desktop"

# 10. Install boot-time 3-state GPU auto-detector (VirGL/Hybrid 3D vs Venus-only/2D KMS vs 2D GOP fb0)
cat <<EOF > "$SBIN_DIR/henge-xorg-autodetect"
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
CONFIGURED_AGENT="${BIN_DIR}/henge-guest-agent"
EOF
cat <<'EOF' >> "$SBIN_DIR/henge-xorg-autodetect"
# Synchronize Xorg and wlroots (labwc/sway) renderer config with live VirtIO-GPU state:
#   1. VirtIO-GPU render node with VirGL capsets -> VirGL/Hybrid 3D (modesetting Glamor + WLR_RENDERER=gles2; pixman on Alpine)
#   2. /dev/dri/card* (2D KMS or Venus-only)     -> Software 2D KMS (modesetting AccelMethod=none + WLR_RENDERER=pixman)
#   3. /dev/fb0 only                             -> 2D UEFI GOP (10-fbdev.conf + CanGraphical=yes udev rule)
set -eu

mkdir -p /etc/profile.d
VIRTIO_CARD=""
VIRTIO_SYSDIR=""
for d in /sys/class/drm/card[0-9]*; do
    [ -d "$d" ] || continue
    case "$d" in
        *-*) continue ;;
    esac
    card_name="$(basename "$d")"
    if [ -L "$d/device/driver" ]; then
        drv="$(basename "$(readlink -f "$d/device/driver" 2>/dev/null || true)")"
        if [ "$drv" = "virtio_gpu" ] || [ "$drv" = "virtio-pci" ]; then
            VIRTIO_CARD="/dev/dri/$card_name"
            VIRTIO_SYSDIR="$d"
            break
        fi
    fi
    for vdir in "$d/device" "$d/device/.."; do
        if [ -r "$vdir/vendor" ] && [ -r "$vdir/device" ]; then
            ven="$(cat "$vdir/vendor" 2>/dev/null || true)"
            devid="$(cat "$vdir/device" 2>/dev/null || true)"
            if [ "$ven" = "0x1af4" ] && [ "$devid" = "0x1050" ]; then
                VIRTIO_CARD="/dev/dri/$card_name"
                VIRTIO_SYSDIR="$d"
                break 2
            fi
        fi
    done
done

VIRTIO_RENDER=""
if [ -n "$VIRTIO_SYSDIR" ]; then
    if [ -d "$VIRTIO_SYSDIR/device/drm" ]; then
        for rd in "$VIRTIO_SYSDIR/device/drm"/renderD[0-9]*; do
            if [ -d "$rd" ]; then
                rname="$(basename "$rd")"
                if [ -e "/dev/dri/$rname" ]; then
                    VIRTIO_RENDER="/dev/dri/$rname"
                    break
                fi
            fi
        done
    fi
elif [ -e /dev/dri/renderD128 ]; then
    VIRTIO_RENDER="/dev/dri/renderD128"
fi

write_wlr_env() {
    wlr_ren="$1"
    wlr_dev="$2"
    cat <<PEOF > /etc/profile.d/henge-gpu.sh
export WLR_RENDERER=${wlr_ren}
export WLR_NO_HARDWARE_CURSORS=0
${wlr_dev:+export WLR_DRM_DEVICES="$wlr_dev"}
PEOF
    if [ -d /etc/xdg ]; then
        mkdir -p /etc/xdg/labwc
        cat <<LEOF > /etc/xdg/labwc/environment
WLR_RENDERER=${wlr_ren}
WLR_NO_HARDWARE_CURSORS=0
${wlr_dev:+WLR_DRM_DEVICES=$wlr_dev}
LEOF
    fi
    if [ -d /etc/systemd ] || [ -d /etc/environment.d ]; then
        mkdir -p /etc/environment.d
        cat <<EEOF > /etc/environment.d/90-henge-gpu.conf
WLR_RENDERER=${wlr_ren}
WLR_NO_HARDWARE_CURSORS=0
${wlr_dev:+WLR_DRM_DEVICES=$wlr_dev}
EEOF
    fi
}

HAS_VIRGL=0
if [ -n "$VIRTIO_RENDER" ] && [ -e "$VIRTIO_RENDER" ]; then
    AGENT_BIN=""
    if [ -n "${CONFIGURED_AGENT:-}" ] && [ -x "$CONFIGURED_AGENT" ]; then
        AGENT_BIN="$CONFIGURED_AGENT"
    elif [ -x /usr/local/bin/henge-guest-agent ]; then
        AGENT_BIN="/usr/local/bin/henge-guest-agent"
    elif command -v henge-guest-agent >/dev/null 2>&1; then
        AGENT_BIN="$(command -v henge-guest-agent)"
    fi

    if [ -n "$AGENT_BIN" ]; then
        if "$AGENT_BIN" has-virgl "$VIRTIO_RENDER" >/dev/null 2>&1; then
            HAS_VIRGL=1
        fi
    else
        HAS_VIRGL=1
    fi
fi

WLR_VIRGL_RENDERER="gles2"
if [ -r /etc/os-release ]; then
    AUTO_DISTRO="$(awk -F= '/^ID=/{gsub(/"/, "", $2); print tolower($2); exit}' /etc/os-release 2>/dev/null || true)"
    if [ "$AUTO_DISTRO" = "alpine" ]; then
        WLR_VIRGL_RENDERER="pixman"
    fi
elif [ -f /etc/alpine-release ]; then
    WLR_VIRGL_RENDERER="pixman"
fi

if [ "$HAS_VIRGL" -eq 1 ]; then
    write_wlr_env "$WLR_VIRGL_RENDERER" "$VIRTIO_CARD"
    if [ -d /etc/X11 ] || command -v Xorg >/dev/null 2>&1; then
        mkdir -p /etc/X11/xorg.conf.d
        rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
        if [ -n "$VIRTIO_CARD" ]; then
            cat <<XEOF > /etc/X11/xorg.conf.d/20-henge-kms.conf
Section "ServerFlags"
    Option "AutoAddGPU" "false"
EndSection

Section "Device"
    Identifier "HengeVirGL"
    Driver "modesetting"
    Option "kmsdev" "${VIRTIO_CARD}"
    Option "AccelMethod" "glamor"
EndSection
XEOF
        else
            cat <<'XEOF' > /etc/X11/xorg.conf.d/20-henge-kms.conf
Section "Device"
    Identifier "HengeVirGL"
    Driver "modesetting"
    Option "AccelMethod" "glamor"
EndSection
XEOF
        fi
    fi
elif [ -n "$VIRTIO_CARD" ]; then
    write_wlr_env "pixman" "$VIRTIO_CARD"
    if [ -d /etc/X11 ] || command -v Xorg >/dev/null 2>&1; then
        mkdir -p /etc/X11/xorg.conf.d
        rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
        cat <<XEOF > /etc/X11/xorg.conf.d/20-henge-kms.conf
Section "ServerFlags"
    Option "AutoAddGPU" "false"
EndSection

Section "Device"
    Identifier "HengeKMS2D"
    Driver "modesetting"
    Option "kmsdev" "${VIRTIO_CARD}"
    Option "AccelMethod" "none"
EndSection
XEOF
    fi
elif [ -e /dev/dri/card0 ]; then
    write_wlr_env "pixman" ""
    if [ -d /etc/X11 ] || command -v Xorg >/dev/null 2>&1; then
        mkdir -p /etc/X11/xorg.conf.d
        rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
        cat <<'XEOF' > /etc/X11/xorg.conf.d/20-henge-kms.conf
Section "Device"
    Identifier "HengeKMS2D"
    Driver "modesetting"
    Option "AccelMethod" "none"
EndSection
XEOF
    fi
elif [ -e /dev/fb0 ]; then
    rm -f /etc/profile.d/henge-gpu.sh /etc/xdg/labwc/environment /etc/environment.d/90-henge-gpu.conf
    if [ -d /etc/X11 ] || command -v Xorg >/dev/null 2>&1; then
        mkdir -p /etc/X11/xorg.conf.d
        rm -f /etc/X11/xorg.conf.d/20-henge-kms.conf
        HAS_FBDEV_DRV=0
        for drv in /usr/lib64/xorg/modules/drivers/fbdev_drv.so /usr/lib/xorg/modules/drivers/fbdev_drv.so /usr/lib/*/xorg/modules/drivers/fbdev_drv.so; do
            if [ -f "$drv" ]; then
                HAS_FBDEV_DRV=1
                break
            fi
        done
        if [ "$HAS_FBDEV_DRV" -eq 1 ]; then
            cat <<'XEOF' > /etc/X11/xorg.conf.d/10-fbdev.conf
Section "Device"
    Identifier "EFIFB"
    Driver "fbdev"
    Option "fbdev" "/dev/fb0"
EndSection
XEOF
        else
            rm -f /etc/X11/xorg.conf.d/10-fbdev.conf
        fi
    fi
fi
EOF
chmod 0755 "$SBIN_DIR/henge-xorg-autodetect"
"$SBIN_DIR/henge-xorg-autodetect" || true

# Ensure systemd-logind marks seat0 CanGraphical=yes on UEFI GOP (/dev/fb0 without /dev/dri)
if [ -d /etc/udev/rules.d ] || [ "$INIT_SYS" = "systemd" ]; then
    mkdir -p /etc/udev/rules.d
    cat <<'EOF' > /etc/udev/rules.d/72-henge-fbdev-seat.rules
# Allow display managers (SDDM/LightDM) to start Xorg on fbdev-only 2D UEFI GOP boots
SUBSYSTEM=="graphics", KERNEL=="fb[0-9]*", TAG+="seat", TAG+="master-of-seat"
# Grant active seat users non-root access to /dev/dri/renderD* (VirtIO-GPU VirGL & Venus Vulkan)
SUBSYSTEM=="drm", KERNEL=="renderD[0-9]*", TAG+="uaccess"
EOF
    if command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=graphics >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=drm >/dev/null 2>&1 || true
    fi
    printf '[henge-install] Installed /etc/udev/rules.d/72-henge-fbdev-seat.rules (CanGraphical=yes + renderD uaccess).\n'
fi

if [ "$INIT_SYS" = "systemd" ]; then
    mkdir -p /etc/systemd/system/multi-user.target.wants
    cat <<EOF > /etc/systemd/system/henge-xorg-autodetect.service
[Unit]
Description=HengeLinux Xorg GPU Backend Auto-Detector
After=systemd-udev-settle.service local-fs.target
Before=display-manager.service sddm.service lightdm.service gdm.service

[Service]
Type=oneshot
ExecStart=${SBIN_DIR}/henge-xorg-autodetect
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
    ln -sf /etc/systemd/system/henge-xorg-autodetect.service /etc/systemd/system/multi-user.target.wants/henge-xorg-autodetect.service
    printf '[henge-install] Installed systemd henge-xorg-autodetect.service.\n'
elif [ "$INIT_SYS" = "openrc" ] && [ -d /etc/local.d ]; then
    cat <<EOF > /etc/local.d/henge-xorg-autodetect.start
#!/bin/sh
exec ${SBIN_DIR}/henge-xorg-autodetect
EOF
    chmod 0755 /etc/local.d/henge-xorg-autodetect.start
    rc-update add local default >/dev/null 2>&1 || true
    printf '[henge-install] Installed OpenRC henge-xorg-autodetect.start.\n'
fi

# 11. Install Mesa Zink helper (henge-gl-zink) & ttyAMA0 DSR geometry sync helper (henge-resize)
cat <<'EOF' > "$BIN_DIR/henge-gl-zink"
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Run OpenGL apps over Mesa Zink (Vulkan 1.4 via VirtIO-GPU Venus).
# Use Hybrid 3D mode (for Xorg/Wayland DRI3) with KosmicKrisp (Metal 4, iOS 26+)
# for full robustness2.nullDescriptor / OpenGL 3.3+ / ES 3.1+ support.
set -eu
export MESA_LOADER_DRIVER_OVERRIDE=zink
exec "$@"
EOF
chmod 0755 "$BIN_DIR/henge-gl-zink"

cat <<'EOF' > "$BIN_DIR/henge-resize"
#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Query the connected VT100/xterm terminal size via DSR (ESC[6n) and apply stty rows/cols.
[ -r /dev/tty ] && [ -w /dev/tty ] || exit 0
OLD_STTY="$(stty -g </dev/tty 2>/dev/null || true)"
[ -n "$OLD_STTY" ] || exit 0
trap 'stty "$OLD_STTY" </dev/tty 2>/dev/null || true' EXIT INT TERM
stty raw -echo min 0 time 5 </dev/tty 2>/dev/null || exit 0
printf '\0337\033[999;999H\033[6n\0338' >/dev/tty
RESP=""
N=0
while [ "$N" -lt 24 ]; do
    CH="$(dd bs=1 count=1 </dev/tty 2>/dev/null || true)"
    [ -n "$CH" ] || break
    RESP="${RESP}${CH}"
    [ "$CH" = "R" ] && break
    N=$((N + 1))
done
stty "$OLD_STTY" </dev/tty 2>/dev/null || true
trap - EXIT INT TERM
# Parse ESC[rows;colsR
STRIPPED="${RESP#*[}"
ROWS="${STRIPPED%%;*}"
REST="${STRIPPED#*;}"
COLS="${REST%%R*}"
case "$ROWS:$COLS" in
    *[!0-9:]*) exit 0 ;;
esac
if [ -n "$ROWS" ] && [ -n "$COLS" ] && [ "$ROWS" -ge 6 ] && [ "$COLS" -ge 20 ]; then
    stty rows "$ROWS" cols "$COLS" </dev/tty 2>/dev/null || true
fi
EOF
chmod 0755 "$BIN_DIR/henge-resize"

cat <<EOF > /etc/profile.d/henge-serial-term.sh
# Upgrade PL011 ttyAMA0 from vt220 to xterm-256color, align erase with DEL (0x7F), and sync rows/cols.
case "\$(tty 2>/dev/null || true)" in
    /dev/ttyAMA*)
        unset LINES COLUMNS
        export TERM=xterm-256color
        stty erase '^?' </dev/tty 2>/dev/null || true
        if [ -x "${BIN_DIR}/henge-resize" ]; then
            "${BIN_DIR}/henge-resize" || true
        fi
        ;;
esac
EOF
chmod 0644 /etc/profile.d/henge-serial-term.sh

if [ "$INIT_SYS" = "systemd" ]; then
    mkdir -p /etc/systemd/system/serial-getty@ttyAMA0.service.d
    cat <<'EOF' > /etc/systemd/system/serial-getty@ttyAMA0.service.d/10-henge-term.conf
[Service]
Environment=TERM=xterm-256color
EOF
    systemctl daemon-reload >/dev/null 2>&1 || true
fi

# Ensure sudo finds Henge helpers on distros whose sudo secure_path omits /usr/local/bin (e.g. openSUSE)
if [ "$PREFIX" = "/usr/local" ] && [ -d /usr/bin ] && [ -w /usr/bin ]; then
    for cmd in henge-install-desktop henge-gl-zink henge-resize; do
        if [ -x "$BIN_DIR/$cmd" ] && { [ ! -e "/usr/bin/$cmd" ] || [ -L "/usr/bin/$cmd" ]; }; then
            ln -sf "$BIN_DIR/$cmd" "/usr/bin/$cmd" 2>/dev/null || true
        fi
    done
fi

# 12. Fix openSUSE classic GRUB2 gfxterm error and ensure live kernel/systemd boot logs stream to ttyAMA0
case "$DISTRO_ID" in
    opensuse*)
        if [ -f /etc/default/grub ] && [ ! -d /boot/efi/loader/entries ]; then
            awk '
                /^GRUB_TERMINAL(_INPUT|_OUTPUT)?=/ { next }
                /^GRUB_CMDLINE_LINUX_DEFAULT="/ {
                    val = substr($0, length("GRUB_CMDLINE_LINUX_DEFAULT=\"") + 1)
                    sub(/"[[:space:]]*$/, "", val)
                    n = split(val, toks, /[[:space:]]+/)
                    out = ""
                    for (i = 1; i <= n; i++) {
                        t = toks[i]
                        if (t == "" || t == "quiet" || t == "splash" ||
                            index(t, "splash=") == 1 ||
                            index(t, "console=") == 1 ||
                            index(t, "systemd.show_status=") == 1) {
                            continue
                        }
                        out = (out == "" ? t : out " " t)
                    }
                    suffix = "console=tty0 console=ttyAMA0,115200 systemd.show_status=true"
                    out = (out == "" ? suffix : out " " suffix)
                    print "GRUB_CMDLINE_LINUX_DEFAULT=\"" out "\""
                    next
                }
                { print }
                END {
                    print "GRUB_TERMINAL_INPUT=\"console\""
                    print "GRUB_TERMINAL_OUTPUT=\"console\""
                }
            ' /etc/default/grub > "$TMP_DIR/grub.new" 2>/dev/null || true
            if [ -s "$TMP_DIR/grub.new" ] && ! cmp -s "$TMP_DIR/grub.new" /etc/default/grub 2>/dev/null; then
                cat "$TMP_DIR/grub.new" > /etc/default/grub
                GRUB_MKCFG=""
                if [ -x /usr/sbin/grub2-mkconfig ]; then
                    GRUB_MKCFG="/usr/sbin/grub2-mkconfig"
                elif command -v grub2-mkconfig >/dev/null 2>&1; then
                    GRUB_MKCFG="grub2-mkconfig"
                fi
                if [ -n "$GRUB_MKCFG" ] && [ -f /boot/grub2/grub.cfg ]; then
                    "$GRUB_MKCFG" -o /boot/grub2/grub.cfg >/dev/null 2>&1 || true
                    printf '[henge-install] Updated openSUSE GRUB2 (console terminal + ttyAMA0 boot logs).\n'
                fi
            fi
        fi
        ;;
esac

case "$(tty </dev/tty 2>/dev/null || true)" in
    /dev/ttyAMA*)
        stty erase '^?' </dev/tty 2>/dev/null || true
        "$BIN_DIR/henge-resize" || true
        printf '[henge-install] Synced ttyAMA0 size and backspace (^?) now. Tap Fit (or run: exec bash -l) to activate TERM=xterm-256color in this shell.\n'
        ;;
esac
printf '[henge-install] Installed henge-resize and /etc/profile.d/henge-serial-term.sh (ttyAMA0 xterm-256color).\n'

printf '[henge-install] Done (distro=%s, init=%s). Install LXQt anytime with: %s henge-install-desktop\n' "$DISTRO_ID" "$INIT_SYS" "$ELEV_CMD"
printf '  Mount iOS Shared folder anytime with:\n'
printf '  rclone mount :webdav: /mnt/ios-share --webdav-url http://%s/ --webdav-vendor other --daemon\n' "$GATEWAY"
