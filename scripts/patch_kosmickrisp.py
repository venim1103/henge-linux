#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic iOS 26.0 (Metal 4) adaptation patches for Mesa KosmicKrisp 26.3.1."""

from __future__ import annotations

import sys
from pathlib import Path


def patch_kosmickrisp(mesa_root: Path) -> None:
    # 1. src/kosmickrisp/vulkan/kk_bo.c:
    #    iPhoneOS SDK omits <mach/mach_vm.h>; use 64-bit <mach/vm_map.h> equivalents on TARGET_OS_IPHONE.
    kk_bo = mesa_root / "src/kosmickrisp/vulkan/kk_bo.c"
    if not kk_bo.is_file():
        raise RuntimeError(f"Missing expected file: {kk_bo}")
    txt = kk_bo.read_text(encoding="utf-8")
    if "HENGE_IOS_MACH_VM" not in txt:
        old_inc = (
            "#if DETECT_OS_APPLE\n"
            "#include <mach/mach_init.h>\n"
            "#include <mach/mach_vm.h>\n"
            "#endif /* DETECT_OS_APPLE */"
        )
        new_inc = (
            "#if DETECT_OS_APPLE\n"
            "#include <TargetConditionals.h>\n"
            "#include <mach/mach_init.h>\n"
            "#if defined(TARGET_OS_IPHONE) && TARGET_OS_IPHONE\n"
            "/* HENGE_IOS_MACH_VM: map mach_vm_* onto 64-bit iOS vm_* APIs */\n"
            "#include <mach/vm_map.h>\n"
            "#define mach_vm_address_t vm_address_t\n"
            "#define mach_vm_remap vm_remap\n"
            "#define mach_vm_map vm_map\n"
            "#define mach_vm_deallocate vm_deallocate\n"
            "#else\n"
            "#include <mach/mach_vm.h>\n"
            "#endif\n"
            "#endif /* DETECT_OS_APPLE */"
        )
        if old_inc not in txt:
            raise RuntimeError(f"Expected mach_vm include block not found in {kk_bo}")
        kk_bo.write_text(txt.replace(old_inc, new_inc, 1), encoding="utf-8")
        print(f"[kk-patch] {kk_bo}: mapped mach_vm_* to iOS vm_map.h APIs")

    # 2. src/kosmickrisp/bridge/mtl_device.m:
    #    MTLDevice.recommendedMaxWorkingSetSize is unavailable on iOS; query os_proc_available_memory().
    mtl_dev = mesa_root / "src/kosmickrisp/bridge/mtl_device.m"
    if not mtl_dev.is_file():
        raise RuntimeError(f"Missing expected file: {mtl_dev}")
    mtxt = mtl_dev.read_text(encoding="utf-8")
    if "HENGE_IOS_WORKING_SET" not in mtxt:
        old_hdr = "#include <Metal/MTLDevice.h>"
        new_hdr = (
            "#include <Metal/MTLDevice.h>\n"
            "#include <TargetConditionals.h>\n"
            "#if defined(TARGET_OS_IPHONE) && TARGET_OS_IPHONE\n"
            "#include <Foundation/Foundation.h>\n"
            "#include <os/proc.h>\n"
            "#endif"
        )
        if old_hdr not in mtxt:
            raise RuntimeError(f"Expected MTLDevice.h include not found in {mtl_dev}")
        mtxt = mtxt.replace(old_hdr, new_hdr, 1)

        old_ws = (
            "uint64_t\n"
            "mtl_device_recommended_max_working_set_size(mtl_device *dev)\n"
            "{\n"
            "   @autoreleasepool {\n"
            "      id<MTLDevice> device = (id<MTLDevice>)dev;\n"
            "      return device.recommendedMaxWorkingSetSize;\n"
            "   }\n"
            "}"
        )
        new_ws = (
            "uint64_t\n"
            "mtl_device_recommended_max_working_set_size(mtl_device *dev)\n"
            "{\n"
            "   @autoreleasepool {\n"
            "#if defined(TARGET_OS_IPHONE) && TARGET_OS_IPHONE\n"
            "      /* HENGE_IOS_WORKING_SET: recommendedMaxWorkingSetSize is macOS-only */\n"
            "      (void)dev;\n"
            "      size_t avail = os_proc_available_memory();\n"
            "      if (avail > 0)\n"
            "         return (uint64_t)avail;\n"
            "      return (uint64_t)[NSProcessInfo processInfo].physicalMemory / 2ULL;\n"
            "#else\n"
            "      id<MTLDevice> device = (id<MTLDevice>)dev;\n"
            "      return device.recommendedMaxWorkingSetSize;\n"
            "#endif\n"
            "   }\n"
            "}"
        )
        if old_ws not in mtxt:
            raise RuntimeError(f"Expected recommendedMaxWorkingSetSize block not found in {mtl_dev}")
        mtl_dev.write_text(mtxt.replace(old_ws, new_ws, 1), encoding="utf-8")
        print(f"[kk-patch] {mtl_dev}: guarded recommendedMaxWorkingSetSize for iOS")

    # 3. src/vulkan/wsi/wsi_common_metal_layer.m:
    #    Guard macOS-only CAMetalLayer.displaySyncEnabled and preferredDevice on iOS.
    wsi_m = mesa_root / "src/vulkan/wsi/wsi_common_metal_layer.m"
    if wsi_m.is_file():
        wtxt = wsi_m.read_text(encoding="utf-8")
        if "HENGE_IOS_WSI_METAL" not in wtxt:
            wtxt = (
                "/* HENGE_IOS_WSI_METAL */\n"
                "#include <TargetConditionals.h>\n"
                "#import <Metal/Metal.h>\n"
            ) + wtxt
            wtxt = wtxt.replace(
                "   metal_layer.displaySyncEnabled = !enable_immediate;",
                "#if !TARGET_OS_IPHONE\n   metal_layer.displaySyncEnabled = !enable_immediate;\n#else\n   (void)metal_layer;\n   (void)enable_immediate;\n#endif",
            )
            wtxt = wtxt.replace(
                "      metal_layer.displaySyncEnabled = !enable_immediate;",
                "#if !TARGET_OS_IPHONE\n      metal_layer.displaySyncEnabled = !enable_immediate;\n#else\n      (void)enable_immediate;\n#endif",
            )
            wtxt = wtxt.replace(
                "      if (metal_layer.device == nil)\n         metal_layer.device = metal_layer.preferredDevice;",
                "      if (metal_layer.device == nil) {\n#if !TARGET_OS_IPHONE\n         metal_layer.device = metal_layer.preferredDevice;\n#else\n         metal_layer.device = MTLCreateSystemDefaultDevice();\n#endif\n      }",
            )
            wsi_m.write_text(wtxt, encoding="utf-8")
            print(f"[kk-patch] {wsi_m}: guarded macOS-only CAMetalLayer properties for iOS")

    # 4. src/kosmickrisp/meson.build:
    #    Skip building the host-only kosmicomp CLI executable when cross-compiling for iOS.
    kk_meson = mesa_root / "src/kosmickrisp/meson.build"
    if not kk_meson.is_file():
        raise RuntimeError(f"Missing expected file: {kk_meson}")
    km = kk_meson.read_text(encoding="utf-8")
    if "HENGE_IOS_SKIP_KOSMICOMP" not in km:
        old_exec = (
            "executable(\n"
            "    'kosmicomp',\n"
            "    files('kosmicomp.c'),\n"
            "    dependencies : [idep_nir, idep_vtn, idep_vulkan_runtime_headers, idep_vulkan_util_headers],\n"
            "    link_with: [libkk],\n"
            "    link_args: ['-Wl,-undefined,dynamic_lookup'],\n"
            ")"
        )
        new_exec = (
            "# HENGE_IOS_SKIP_KOSMICOMP: skip desktop CLI compiler on iOS cross-builds\n"
            "if host_machine.subsystem() != 'ios'\n"
            + old_exec
            + "\nendif"
        )
        if old_exec not in km:
            raise RuntimeError(f"Expected kosmicomp executable block not found in {kk_meson}")
        kk_meson.write_text(km.replace(old_exec, new_exec, 1), encoding="utf-8")
        print(f"[kk-patch] {kk_meson}: skipped kosmicomp executable on iOS")

    # 5. src/kosmickrisp/vulkan/meson.build:
    #    On iOS, explicitly link all Apple frameworks so real Metal/Foundation/CoreGraphics/
    #    IOSurface/QuartzCore symbols bind two-level cleanly, while retaining -Wl,-undefined,dynamic_lookup
    #    for Mesa's intentionally unimplemented __attribute__((weak)) Vulkan dispatch entrypoints
    #    (_kk_*, _wsi_*, _vk_common_*). scripts/build_ios_kosmickrisp.sh then enforces zero non-weak
    #    dynamically looked-up symbols via `nm -mu`.
    kk_vk_meson = mesa_root / "src/kosmickrisp/vulkan/meson.build"
    if not kk_vk_meson.is_file():
        raise RuntimeError(f"Missing expected file: {kk_vk_meson}")
    kvm = kk_vk_meson.read_text(encoding="utf-8")
    if "HENGE_IOS_FRAMEWORK_LINK" not in kvm:
        old_sh = (
            "libvulkan_kosmickrisp = shared_library(\n"
            "  'vulkan_kosmickrisp',\n"
            "  link_whole: [libkk],\n"
            "  link_args: [ld_args_build_id, '-Wl,-undefined,dynamic_lookup'],\n"
            "  gnu_symbol_visibility : 'hidden',\n"
            "  install : true,\n"
            ")"
        )
        new_sh = (
            "# HENGE_IOS_FRAMEWORK_LINK: explicit two-level iOS framework linkage + weak entrypoint lookup\n"
            "kk_link_args = [ld_args_build_id, '-Wl,-undefined,dynamic_lookup']\n"
            "if host_machine.subsystem() == 'ios'\n"
            "  kk_link_args += ['-framework', 'Metal', '-framework', 'Foundation', '-framework', 'CoreFoundation', '-framework', 'CoreGraphics', '-framework', 'IOSurface', '-framework', 'QuartzCore']\n"
            "endif\n"
            "libvulkan_kosmickrisp = shared_library(\n"
            "  'vulkan_kosmickrisp',\n"
            "  link_whole: [libkk],\n"
            "  link_args: kk_link_args,\n"
            "  gnu_symbol_visibility : 'hidden',\n"
            "  install : true,\n"
            ")"
        )
        if old_sh not in kvm:
            raise RuntimeError(f"Expected libvulkan_kosmickrisp shared_library block not found in {kk_vk_meson}")
        kk_vk_meson.write_text(kvm.replace(old_sh, new_sh, 1), encoding="utf-8")
        print(f"[kk-patch] {kk_vk_meson}: enabled explicit iOS framework linkage")

    # 6. src/kosmickrisp/vulkan/kk_physical_device.c:
    #    Clamp minMemoryMapAlignment to 4096 on iOS so 4 KiB-page Linux guests (HV_TLB_PAGE_BITS=12)
    #    mapping large VirtIO-GPU Venus blobs on 4 KiB boundaries satisfy llama.cpp / ggml_tallocr
    #    pinned-host alignment without requiring --no-host 1. Keep minPlacedMemoryMapAlignment at
    #    os_page_size (16384) for host vm_remap.
    kk_pdev = mesa_root / "src/kosmickrisp/vulkan/kk_physical_device.c"
    if not kk_pdev.is_file():
        raise RuntimeError(f"Missing expected file: {kk_pdev}")
    ptxt = kk_pdev.read_text(encoding="utf-8")
    if "HENGE_IOS_4K_MAP_ALIGN" not in ptxt:
        ptxt = (
            "#ifdef __APPLE__\n"
            "#include <TargetConditionals.h>\n"
            "#endif\n"
        ) + ptxt
        old_align = (
            "      .maxViewportDimensions = {32768, 32768},\n"
            "      .viewportBoundsRange = {-65536, 65536},\n"
            "      .viewportSubPixelBits = 8,\n"
            "      .minMemoryMapAlignment = os_page_size,\n"
            "      .minTexelBufferOffsetAlignment = KK_MIN_TEXEL_BUFFER_ALIGNMENT,"
        )
        new_align = (
            "      .maxViewportDimensions = {32768, 32768},\n"
            "      .viewportBoundsRange = {-65536, 65536},\n"
            "      .viewportSubPixelBits = 8,\n"
            "#if defined(TARGET_OS_IPHONE) && TARGET_OS_IPHONE\n"
            "      /* HENGE_IOS_4K_MAP_ALIGN: match 4 KiB Linux guest Venus blob mapping granularity */\n"
            "      .minMemoryMapAlignment = 4096,\n"
            "#else\n"
            "      .minMemoryMapAlignment = os_page_size,\n"
            "#endif\n"
            "      .minTexelBufferOffsetAlignment = KK_MIN_TEXEL_BUFFER_ALIGNMENT,"
        )
        if old_align not in ptxt:
            raise RuntimeError(f"Expected minMemoryMapAlignment block not found in {kk_pdev}")
        kk_pdev.write_text(ptxt.replace(old_align, new_align, 1), encoding="utf-8")
        print(f"[kk-patch] {kk_pdev}: clamped minMemoryMapAlignment to 4096 on iOS")


def main() -> int:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <mesa_src_dir>", file=sys.stderr)
        return 2
    src_dir = Path(sys.argv[1])
    if not src_dir.is_dir():
        print(f"[kk-patch] directory not found: {src_dir}", file=sys.stderr)
        return 1
    patch_kosmickrisp(src_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
