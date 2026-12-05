#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Two-stage cross-compiler for dynamic arm64-apple-ios26.0 Mesa KosmicKrisp.framework:
#   Stage 1 (macOS host): build native mesa_clc, vtn_bindgen2, and kk_clc using Homebrew
#                         llvm, libclc, spirv-llvm-translator, and spirv-tools (build-time only).
#   Stage 2 (iPhoneOS):   cross-compile libvulkan_kosmickrisp.dylib targeting arm64-apple-ios26.0
#                         (Metal 4) with -Dllvm=disabled, package as KosmicKrisp.framework
#                         (install_name @rpath/KosmicKrisp.framework/KosmicKrisp), and verify
#                         Mach-O platform, exports, and zero Homebrew dylib leaks.

set -euo pipefail

if [ "$(uname -s)" != "Darwin" ]; then
    echo "[kosmickrisp] Skipping iOS KosmicKrisp cross-compile: Darwin/Xcode required."
    exit 0
fi

if [ -d "/opt/homebrew" ]; then
    BREW_PREFIX="/opt/homebrew"
elif [ -d "/usr/local/Homebrew" ] || [ -d "/usr/local/Cellar" ]; then
    BREW_PREFIX="/usr/local"
else
    echo "[kosmickrisp] Homebrew not found in /opt/homebrew or /usr/local" >&2
    exit 1
fi

export PATH="$BREW_PREFIX/bin:$PATH"
IOS_KK_MIN_VERSION="${IOS_KK_MIN_VERSION:-26.0}"

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
ROOT_DIR="$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd)"
KK_DEPS="$ROOT_DIR/.upstream/WindowsiOS/ios/kosmickrisp-deps"
KK_FW_DIR="$KK_DEPS/frameworks/KosmicKrisp.framework"
WORK_DIR="$ROOT_DIR/.upstream/WindowsiOS/work/ios_kosmickrisp_build"

MESA_VER="26.3.1"
MESA_URL="https://archive.mesa3d.org/mesa-${MESA_VER}.tar.xz"
MESA_SHA256="4e4e438eac7b840a9383988cbb7c08dad8041da544b9319fc26d319fa7348961"

PATCH_HASH="$(shasum -a 256 "$SCRIPT_DIR/patch_kosmickrisp.py" | awk '{print $1}' | cut -c1-12)"
SCRIPT_HASH="$(shasum -a 256 "$SCRIPT_DIR/build_ios_kosmickrisp.sh" | awk '{print $1}' | cut -c1-12)"
KK_STAMP_PREFIX="kosmickrisp-${MESA_VER}-ios${IOS_KK_MIN_VERSION}-v1-${PATCH_HASH}-${SCRIPT_HASH}"
KK_STAMP_FILE="$KK_DEPS/.kosmickrisp-build-stamp"

if [ -s "$KK_FW_DIR/KosmicKrisp" ] && [ -s "$KK_STAMP_FILE" ] && [ "${FORCE_REBUILD_KOSMICKRISP:-0}" != "1" ]; then
    CUR_BIN_HASH="$(shasum -a 256 "$KK_FW_DIR/KosmicKrisp" | awk '{print $1}')"
    if [ "$(cat "$KK_STAMP_FILE")" = "${KK_STAMP_PREFIX}:${CUR_BIN_HASH}" ]; then
        echo "[kosmickrisp] Using cached KosmicKrisp.framework in $KK_FW_DIR"
        ls -lh "$KK_FW_DIR/KosmicKrisp"
        exit 0
    fi
fi

# Verify Xcode iPhoneOS SDK supports Metal 4 headers (Xcode 26+ / iOS 26 SDK)
SDKROOT="$(xcrun --sdk iphoneos --show-sdk-path)"
SDK_VER="$(xcrun --sdk iphoneos --show-sdk-version)"
if [ ! -f "$SDKROOT/System/Library/Frameworks/Metal.framework/Headers/MTL4CommandBuffer.h" ]; then
    echo "[kosmickrisp] ERROR: iPhoneOS SDK ($SDK_VER at $SDKROOT) lacks Metal 4 headers (MTL4CommandBuffer.h); Xcode 26+ required." >&2
    exit 1
fi

for tool in meson ninja pkg-config python3 cmake curl tar; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "[kosmickrisp] Missing required host tool: $tool" >&2
        exit 1
    fi
done

LLVM_PREFIX="$BREW_PREFIX/opt/llvm"
if [ ! -x "$LLVM_PREFIX/bin/llvm-config" ]; then
    echo "[kosmickrisp] ERROR: Homebrew llvm not found at $LLVM_PREFIX (install via: brew install llvm libclc spirv-llvm-translator spirv-tools)" >&2
    exit 1
fi
export PATH="$LLVM_PREFIX/bin:$PATH"
echo "[kosmickrisp] Using host LLVM $(llvm-config --version) and iPhoneOS SDK $SDK_VER"

NCPU="$(sysctl -n hw.ncpu)"
mkdir -p "$KK_DEPS/frameworks" "$WORK_DIR"

# Dedicated Python venv with mako, packaging, and pyyaml for Mesa codegen
VENV_DIR="$WORK_DIR/venv"
if [ ! -x "$VENV_DIR/bin/python3" ]; then
    python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python3" -c "import mako, packaging, yaml" 2>/dev/null || \
    "$VENV_DIR/bin/pip" install --quiet --upgrade mako packaging pyyaml
export PATH="$VENV_DIR/bin:$PATH"

# Download & verify Mesa tarball
MESA_TAR="$WORK_DIR/mesa-${MESA_VER}.tar.xz"
if [ ! -s "$MESA_TAR" ]; then
    echo "[kosmickrisp] Fetching Mesa ${MESA_VER} source tarball"
    curl -fL --retry 3 -o "${MESA_TAR}.part" "$MESA_URL"
    mv "${MESA_TAR}.part" "$MESA_TAR"
fi
GOT_SHA="$(shasum -a 256 "$MESA_TAR" | awk '{print $1}')"
if [ "$GOT_SHA" != "$MESA_SHA256" ]; then
    echo "[kosmickrisp] ERROR: Mesa SHA256 mismatch (got $GOT_SHA, expected $MESA_SHA256)" >&2
    rm -f "$MESA_TAR"
    exit 1
fi

MESA_SRC="$WORK_DIR/mesa-${MESA_VER}"
rm -rf "$MESA_SRC"
tar -xf "$MESA_TAR" -C "$WORK_DIR"
python3 "$SCRIPT_DIR/patch_kosmickrisp.py" "$MESA_SRC"

# ---------------------------------------------------------------------------
# Stage 1: Native macOS build of mesa_clc, vtn_bindgen2, and kk_clc
# ---------------------------------------------------------------------------
HOST_PREFIX="$WORK_DIR/host-tools"
HOST_BUILD="$WORK_DIR/build-host-tools"
rm -rf "$HOST_PREFIX" "$HOST_BUILD"

HOST_PKG_PATHS=(
    "$LLVM_PREFIX/lib/pkgconfig"
    "$BREW_PREFIX/opt/libclc/share/pkgconfig"
    "$BREW_PREFIX/opt/libclc/lib/pkgconfig"
    "$BREW_PREFIX/opt/spirv-llvm-translator/lib/pkgconfig"
    "$BREW_PREFIX/opt/spirv-tools/lib/pkgconfig"
    "$BREW_PREFIX/lib/pkgconfig"
    "$BREW_PREFIX/share/pkgconfig"
)
HOST_PKG_CONFIG_PATH="$(IFS=:; echo "${HOST_PKG_PATHS[*]}")"
HOST_CMAKE_PREFIX_PATH="$LLVM_PREFIX;$BREW_PREFIX/opt/libclc;$BREW_PREFIX/opt/spirv-llvm-translator;$BREW_PREFIX/opt/spirv-tools;$BREW_PREFIX"

echo "[kosmickrisp] Stage 1: Building native host mesa_clc, vtn_bindgen2 & kk_clc"
(
    MACOS_SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
    export SDKROOT="$MACOS_SDKROOT"
    export PKG_CONFIG_PATH="$HOST_PKG_CONFIG_PATH"
    export CMAKE_PREFIX_PATH="$HOST_CMAKE_PREFIX_PATH"
    export CC="$(xcrun --sdk macosx --find clang)"
    export CXX="$(xcrun --sdk macosx --find clang++)"
    export OBJC="$CC"
    export OBJCXX="$CXX"
    meson setup "$HOST_BUILD" "$MESA_SRC" \
        --prefix="$HOST_PREFIX" \
        --buildtype=release \
        -Dplatforms= \
        -Dvulkan-drivers=kosmickrisp \
        -Dgallium-drivers= \
        -Dopengl=false \
        -Dglx=disabled \
        -Degl=disabled \
        -Dzstd=disabled \
        -Dxmlconfig=disabled \
        -Dmesa-clc=enabled \
        -Dinstall-mesa-clc=true \
        -Dprecomp-compiler=enabled \
        -Dinstall-precomp-compiler=true
    ninja -C "$HOST_BUILD" -j"$NCPU" \
        src/compiler/clc/mesa_clc \
        src/compiler/spirv/vtn_bindgen2 \
        src/kosmickrisp/clc/kk_clc
    mkdir -p "$HOST_PREFIX/bin"
    cp "$HOST_BUILD/src/compiler/clc/mesa_clc" "$HOST_PREFIX/bin/mesa_clc"
    cp "$HOST_BUILD/src/compiler/spirv/vtn_bindgen2" "$HOST_PREFIX/bin/vtn_bindgen2"
    cp "$HOST_BUILD/src/kosmickrisp/clc/kk_clc" "$HOST_PREFIX/bin/kk_clc"
    chmod +x "$HOST_PREFIX/bin/mesa_clc" "$HOST_PREFIX/bin/vtn_bindgen2" "$HOST_PREFIX/bin/kk_clc"
)

# ---------------------------------------------------------------------------
# Stage 2: Cross-compile libvulkan_kosmickrisp.dylib for arm64-apple-ios26.0
# ---------------------------------------------------------------------------
CC_BIN="$(xcrun --sdk iphoneos --find clang)"
CXX_BIN="$(xcrun --sdk iphoneos --find clang++)"
AR_BIN="$(xcrun --sdk iphoneos --find ar)"
STRIP_BIN="$(xcrun --sdk iphoneos --find strip)"

CROSS_FILE="$WORK_DIR/ios26-arm64-cross.ini"
cat <<EOF > "$CROSS_FILE"
[binaries]
c = '$CC_BIN'
cpp = '$CXX_BIN'
objc = '$CC_BIN'
objcpp = '$CXX_BIN'
ar = '$AR_BIN'
strip = '$STRIP_BIN'
pkg-config = '$(command -v pkg-config)'

[built-in options]
c_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-O2']
cpp_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-O2']
objc_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-O2']
objcpp_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-O2']
c_link_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-lc++', '-lz']
cpp_link_args = ['-arch', 'arm64', '-target', 'arm64-apple-ios${IOS_KK_MIN_VERSION}', '-miphoneos-version-min=${IOS_KK_MIN_VERSION}', '-isysroot', '$SDKROOT', '-lc++', '-lz']

[properties]
pkg_config_libdir = '$WORK_DIR/empty-pkgconfig'

[host_machine]
system = 'darwin'
subsystem = 'ios'
cpu_family = 'aarch64'
cpu = 'arm64'
endian = 'little'
EOF

mkdir -p "$WORK_DIR/empty-pkgconfig"
IOS_BUILD="$WORK_DIR/build-ios-arm64"
rm -rf "$IOS_BUILD"

echo "[kosmickrisp] Stage 2: Cross-compiling libvulkan_kosmickrisp.dylib for arm64-apple-ios${IOS_KK_MIN_VERSION}"
(
    export PATH="$HOST_PREFIX/bin:$PATH"
    unset PKG_CONFIG_PATH CMAKE_PREFIX_PATH CC CXX OBJC OBJCXX SDKROOT
    meson setup "$IOS_BUILD" "$MESA_SRC" \
        --cross-file="$CROSS_FILE" \
        --buildtype=release \
        -Dplatforms= \
        -Dvulkan-drivers=kosmickrisp \
        -Dgallium-drivers= \
        -Dopengl=false \
        -Dglx=disabled \
        -Degl=disabled \
        -Dllvm=disabled \
        -Dzstd=disabled \
        -Dxmlconfig=disabled \
        -Dshader-cache=enabled \
        -Dmesa-clc=system \
        -Dprecomp-compiler=system
    ninja -C "$IOS_BUILD" -j"$NCPU" src/kosmickrisp/vulkan/libvulkan_kosmickrisp.dylib
)

KK_DYLIB="$IOS_BUILD/src/kosmickrisp/vulkan/libvulkan_kosmickrisp.dylib"
if [ ! -s "$KK_DYLIB" ]; then
    echo "[kosmickrisp] ERROR: missing compiled $KK_DYLIB" >&2
    exit 1
fi

# Package dynamic KosmicKrisp.framework
rm -rf "$KK_FW_DIR"
mkdir -p "$KK_FW_DIR"
cp "$KK_DYLIB" "$KK_FW_DIR/KosmicKrisp"
install_name_tool -id "@rpath/KosmicKrisp.framework/KosmicKrisp" "$KK_FW_DIR/KosmicKrisp"
"$STRIP_BIN" -x "$KK_FW_DIR/KosmicKrisp"

cat <<EOF > "$KK_FW_DIR/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleExecutable</key>
    <string>KosmicKrisp</string>
    <key>CFBundleIdentifier</key>
    <string>io.hengelinux.KosmicKrisp</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>KosmicKrisp</string>
    <key>CFBundlePackageType</key>
    <string>FMWK</string>
    <key>CFBundleShortVersionString</key>
    <string>${MESA_VER}</string>
    <key>CFBundleVersion</key>
    <string>${MESA_VER}</string>
    <key>MinimumOSVersion</key>
    <string>${IOS_KK_MIN_VERSION}</string>
    <key>CFBundleSupportedPlatforms</key>
    <array>
        <string>iPhoneOS</string>
    </array>
</dict>
</plist>
EOF

# Validate Mach-O type, iPhoneOS platform, exported vk_icdGetInstanceProcAddr, and zero Homebrew links
otool -arch arm64 -hv "$KK_FW_DIR/KosmicKrisp" | grep -q "DYLIB" || {
    echo "[kosmickrisp] ERROR: KosmicKrisp binary is not MH_DYLIB" >&2
    exit 1
}
otool -arch arm64 -l "$KK_FW_DIR/KosmicKrisp" | grep -A 3 "LC_BUILD_VERSION" | grep -Eq "platform (2|IOS)" || {
    echo "[kosmickrisp] ERROR: KosmicKrisp binary does not target iPhoneOS" >&2
    otool -arch arm64 -l "$KK_FW_DIR/KosmicKrisp" | grep -A 4 "LC_BUILD_VERSION" >&2
    exit 1
}
nm -gU "$KK_FW_DIR/KosmicKrisp" | grep -q "vk_icdGetInstanceProcAddr" || {
    echo "[kosmickrisp] ERROR: KosmicKrisp missing exported vk_icdGetInstanceProcAddr" >&2
    exit 1
}
if otool -L "$KK_FW_DIR/KosmicKrisp" | grep -Eq "/opt/homebrew|/usr/local"; then
    echo "[kosmickrisp] ERROR: KosmicKrisp linked against host Homebrew/local dylibs:" >&2
    otool -L "$KK_FW_DIR/KosmicKrisp" >&2
    exit 1
fi

# Audit all undefined imports via nm -mu: Mesa's unimplemented weak Vulkan dispatch stubs
# (_kk_*, _wsi_*, _vk_common_*) resolve to NULL as weak external (dynamically looked up),
# whereas ANY non-weak dynamically looked-up symbol would crash dlopen() on iOS.
python3 - "$KK_FW_DIR/KosmicKrisp" <<'PY'
import subprocess, sys
out = subprocess.check_output(["nm", "-mu", sys.argv[1]], text=True)
weak_dyn = []
bad_dyn = []
for line in out.splitlines():
    if "(dynamically looked up)" in line:
        if "weak" in line:
            weak_dyn.append(line.strip())
        else:
            bad_dyn.append(line.strip())
print(f"[kosmickrisp] Symbol audit: {len(weak_dyn)} weak dynamic_lookup Mesa dispatch stubs, {len(bad_dyn)} non-weak unresolved symbols")
if bad_dyn:
    print("[kosmickrisp] ERROR: Non-weak dynamically looked-up symbols would fail dlopen() on iOS:", file=sys.stderr)
    for b in bad_dyn[:40]:
        print("  ", b, file=sys.stderr)
    sys.exit(1)
PY

KK_BIN_HASH="$(shasum -a 256 "$KK_FW_DIR/KosmicKrisp" | awk '{print $1}')"
printf '%s:%s\n' "$KK_STAMP_PREFIX" "$KK_BIN_HASH" > "$KK_STAMP_FILE"
echo "[kosmickrisp] Staged dynamic ios-arm64 KosmicKrisp.framework v${MESA_VER} (sha256=${KK_BIN_HASH:0:12}):"
otool -L "$KK_FW_DIR/KosmicKrisp"
ls -lh "$KK_FW_DIR/KosmicKrisp"
