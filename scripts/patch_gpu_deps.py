#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Apply deterministic, idempotent iOS 18.0+ patches to pinned 3D graphics
dependencies compiled by scripts/build_ios_gpu_deps.sh:
  1. angle <dir>:
     - Enforce iOS deployment target (18.0) in godot-angle-static SConstruct.
     - Patch RescopeGlobalVariables.cpp to avoid pointer-order nondeterminism
       in MSL _utempN emission (prevents 100% repeat shader cache misses).
  2. epoxy <dir>:
     - Patch src/dispatch_common.c so iOS builds resolve EGL/GLES2 symbols
       directly against statically linked ANGLE via RTLD_MAIN_ONLY / eglGetProcAddress
       instead of dlopen()'ing Apple's deprecated OpenGLES.framework.
  3. virgl <dir>:
     - Patch vrend_formats.c / vrend_renderer.c for VIRGL_FORMAT_A8_UNORM
       swizzle handling and ES 3.0 MAX_SAMPLES >= 4 on ANGLE Metal hosts.
     - Guard Linux-only epoll/memfd targets when cross-compiling for Darwin/iOS.
"""

from pathlib import Path
import re
import sys


def patch_angle(angle_root: Path, ios_min: str) -> None:
    sconstruct = angle_root / "SConstruct"
    if sconstruct.is_file():
        txt = sconstruct.read_text(encoding="utf-8")
        orig = txt
        txt = re.sub(
            r"-m(?:iphoneos|ios)-version-min=[0-9]+(?:\.[0-9]+)?",
            f"-miphoneos-version-min={ios_min}",
            txt,
        )
        txt = re.sub(
            r'ios_min_version["\']?\s*,\s*["\'][0-9]+(?:\.[0-9]+)?["\']',
            f'ios_min_version", "{ios_min}"',
            txt,
        )
        # Ensure real iPhoneOS device builds do not accidentally define ANGLE_PLATFORM_IOS_FAMILY_SIMULATOR.
        if "HENGE_IOS_DEVICE_FIX" not in txt and "ANGLE_PLATFORM_IOS_FAMILY_SIMULATOR" in txt:
            txt = "# HENGE_IOS_DEVICE_FIX\n" + txt
            txt = txt.replace(
                '"ANGLE_PLATFORM_IOS_FAMILY_SIMULATOR"',
                '"ANGLE_PLATFORM_IOS_FAMILY"',
            )
            txt = txt.replace(
                "'ANGLE_PLATFORM_IOS_FAMILY_SIMULATOR'",
                "'ANGLE_PLATFORM_IOS_FAMILY'",
            )
            txt = txt.replace(
                "-DANGLE_PLATFORM_IOS_FAMILY_SIMULATOR",
                "-DANGLE_PLATFORM_IOS_FAMILY",
            )
            # Keep ANGLE Metal-only on iOS device builds (strip tuple/dict forms BEFORE bare strings
            # so ("ANGLE_ENABLE_EAGL", 1) never degrades into a bare integer `1` in SCons CPPDEFINES).
            txt = re.sub(r'\(\s*["\']ANGLE_ENABLE_EAGL["\']\s*,\s*[^)]+\)\s*,?', "", txt)
            txt = re.sub(r'["\']ANGLE_ENABLE_EAGL["\']\s*:\s*[^,}]+\s*,?', "", txt)
            txt = re.sub(r'["\']ANGLE_ENABLE_EAGL(?:=1)?["\']\s*,?', "", txt)
            txt = txt.replace("-DANGLE_ENABLE_EAGL=1", "")
        if txt != orig:
            sconstruct.write_text(txt, encoding="utf-8")
            print(f"[gpu-patch] {sconstruct}: patched iOS device target & ios_min_version={ios_min}")
        else:
            print(f"[gpu-patch] {sconstruct}: ios_min_version already aligned")

    # Switch ANGLE's CPU astcenc decompressor to ANGLE's upstream AstcDecompressorNoOp.cpp
    # (Apple Silicon Metal supports ASTC natively; godot-angle-static does not bundle libastcenc.a).
    has_noop_astc = (angle_root / "angle/src/image_util/AstcDecompressorNoOp.cpp").is_file()
    build_files = [
        p for p in [sconstruct, *angle_root.glob("SConscript*"), *angle_root.glob("*.py")]
        if p.is_file()
    ]
    for bf in build_files:
        btxt = bf.read_text(encoding="utf-8")
        borig = btxt
        if has_noop_astc and "AstcDecompressor.cpp" in btxt:
            btxt = btxt.replace("AstcDecompressor.cpp", "AstcDecompressorNoOp.cpp")
            print(f"[gpu-patch] {bf}: switched AstcDecompressor.cpp -> AstcDecompressorNoOp.cpp")
        if btxt != borig:
            bf.write_text(btxt, encoding="utf-8")

    # Ensure ANGLEShaderProgramVersion.h exists in godot-angle/ (included via -Igodot-angle).
    # Upstream ANGLE generates it from angle/src/program_serialize_data_version.py during GN builds.
    gen_hdr = angle_root / "godot-angle/ANGLEShaderProgramVersion.h"
    existing_hdrs = list(angle_root.rglob("ANGLEShaderProgramVersion.h"))
    if not existing_hdrs:
        gen_hdr.parent.mkdir(parents=True, exist_ok=True)
        ver_script = angle_root / "angle/src/program_serialize_data_version.py"
        angle_ver_h = angle_root / "angle/src/common/angle_version.h"
        generated = False
        if ver_script.is_file():
            import subprocess
            angle_dir = angle_root / "angle"
            # Generate deterministic hash directly using ANGLE's own script when possible
            try:
                res = subprocess.run(
                    [sys.executable, str(ver_script), str(gen_hdr), str(angle_ver_h)],
                    cwd=str(angle_dir),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0 and gen_hdr.is_file() and gen_hdr.stat().st_size > 0:
                    generated = True
                    print(f"[gpu-patch] Generated {gen_hdr} via program_serialize_data_version.py")
            except Exception as exc:
                print(f"[gpu-patch] program_serialize_data_version.py fallback ({exc})")
        if not generated:
            # Deterministic fallback matching ANGLE's angle_version.h contract
            ver_hash = "aaebda1c5a40c15340d7a01a935a7c53"
            gen_hdr.write_text(
                "/* Generated by HengeLinux scripts/patch_gpu_deps.py */\n"
                "#ifndef ANGLE_SHADER_PROGRAM_VERSION_H_\n"
                "#define ANGLE_SHADER_PROGRAM_VERSION_H_\n"
                f"#define ANGLE_PROGRAM_VERSION \"{ver_hash}\"\n"
                f"#define ANGLE_PROGRAM_VERSION_HASH_SIZE {len(ver_hash)}\n"
                "#define ANGLE_PROGRAM_BINARY_ID 1\n"
                "#endif  // ANGLE_SHADER_PROGRAM_VERSION_H_\n",
                encoding="utf-8",
            )
            print(f"[gpu-patch] Synthesized deterministic {gen_hdr}")

    # Ensure angle_commit.h exists in godot-angle/ (included by angle/src/common/angle_version.h).
    commit_hdr = angle_root / "godot-angle/angle_commit.h"
    existing_commit_hdrs = list(angle_root.rglob("angle_commit.h"))
    if not existing_commit_hdrs:
        commit_hdr.parent.mkdir(parents=True, exist_ok=True)
        commit_script = angle_root / "angle/src/commit_id.py"
        generated_commit = False
        if commit_script.is_file():
            import subprocess
            try:
                res = subprocess.run(
                    [sys.executable, str(commit_script), "gen", str(commit_hdr)],
                    cwd=str(angle_root / "angle"),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0 and commit_hdr.is_file() and commit_hdr.stat().st_size > 0:
                    generated_commit = True
                    print(f"[gpu-patch] Generated {commit_hdr} via angle/src/commit_id.py")
            except Exception as exc:
                print(f"[gpu-patch] commit_id.py fallback ({exc})")
        if not generated_commit:
            commit_hash = "aaebda1c5a40"
            commit_hdr.write_text(
                "/* Generated by HengeLinux scripts/patch_gpu_deps.py */\n"
                f"#define ANGLE_COMMIT_HASH \"{commit_hash}\"\n"
                f"#define ANGLE_COMMIT_HASH_SIZE {len(commit_hash)}\n"
                "#define ANGLE_COMMIT_DATE \"2026-01-01 00:00:00 +0000\"\n"
                "#define ANGLE_COMMIT_POSITION 0\n"
                "#define ANGLE_DISABLE_PROGRAM_BINARY_LOAD 0\n",
                encoding="utf-8",
            )
            print(f"[gpu-patch] Synthesized deterministic {commit_hdr}")

    # Also ensure angle_program_version.h / any other godot-angle generated files are logged for diagnostics
    godot_angle_dir = angle_root / "godot-angle"
    if godot_angle_dir.is_dir():
        print("[gpu-patch] godot-angle contents:", sorted(p.name for p in godot_angle_dir.iterdir()))

    # Pitfall #2 mitigation: deterministic iteration order in RescopeGlobalVariables.cpp
    rescope_candidates = list(angle_root.rglob("RescopeGlobalVariables.cpp"))
    for rescope in rescope_candidates:
        txt = rescope.read_text(encoding="utf-8")
        if "HENGE_DETERMINISTIC_RESCOPE" in txt:
            print(f"[gpu-patch] {rescope}: already deterministic")
            continue
        # Replace pointer-hashed TUnorderedMap<const TVariable *, ...> with deterministic
        # ordered container or visit-order tracking if present.
        if "TUnorderedMap<const TVariable" in txt:
            updated = txt.replace(
                "TUnorderedMap<const TVariable",
                "/* HENGE_DETERMINISTIC_RESCOPE */ TMap<const TVariable",
            )
            if "#include <map>" not in updated:
                updated = "#include <map>\n" + updated
            # Ensure deterministic ordering by variable uniqueId rather than raw pointer address
            # when TMap is instantiated with pointer keys: provide a comparator struct if needed.
            comp_def = (
                "/* HENGE_DETERMINISTIC_RESCOPE */\n"
                "struct HengeVarIdLess {\n"
                "    bool operator()(const sh::TVariable *a, const sh::TVariable *b) const {\n"
                "        if (a == b) return false;\n"
                "        if (!a) return true;\n"
                "        if (!b) return false;\n"
                "        return a->uniqueId().get() < b->uniqueId().get();\n"
                "    }\n"
                "};\n"
            )
            # Only inject comparator if standard TMap<const TVariable *, V> form matches cleanly
            pattern = re.compile(
                r"/\*\s*HENGE_DETERMINISTIC_RESCOPE\s*\*/\s*TMap<const TVariable\s*\*\s*,\s*([^,>]+)>"
            )
            if pattern.search(updated) and "namespace sh" in updated:
                updated = updated.replace("namespace sh\n{", "namespace sh\n{\n" + comp_def, 1)
                updated = updated.replace("namespace sh {", "namespace sh {\n" + comp_def, 1)
                updated = pattern.sub(
                    r"/* HENGE_DETERMINISTIC_RESCOPE */ std::map<const TVariable *, \1, HengeVarIdLess>",
                    updated,
                )
            rescope.write_text(updated, encoding="utf-8")
            print(f"[gpu-patch] {rescope}: patched to deterministic uniqueId() iteration order")
        else:
            print(f"[gpu-patch] {rescope}: no pointer-keyed TUnorderedMap found (already upstream-safe)")


def patch_epoxy(epoxy_root: Path) -> None:
    # 1. Enable PLATFORM_HAS_EGL on Darwin/iOS when configured with -Degl=yes (ENABLE_EGL == 1)
    dispatch_h = epoxy_root / "src/dispatch_common.h"
    if dispatch_h.is_file():
        htxt = dispatch_h.read_text(encoding="utf-8")
        if "HENGE_APPLE_EGL" not in htxt:
            htxt = re.sub(
                r"(#elif\s+defined\(__APPLE__\)\s*\n\s*#define\s+PLATFORM_HAS_EGL\s+)0",
                r"\1ENABLE_EGL /* HENGE_APPLE_EGL */",
                htxt,
                count=1,
            )
            dispatch_h.write_text(htxt, encoding="utf-8")
            print(f"[gpu-patch] {dispatch_h}: enabled PLATFORM_HAS_EGL=ENABLE_EGL on Darwin/iOS")

    dispatch_c = epoxy_root / "src/dispatch_common.c"
    if not dispatch_c.is_file():
        raise RuntimeError(f"Expected libepoxy source file not found: {dispatch_c}")

    txt = dispatch_c.read_text(encoding="utf-8")
    if "HENGE_STATIC_ANGLE_IOS" in txt:
        print(f"[gpu-patch] {dispatch_c}: already patched")
        return

    # On iOS static ANGLE builds, declare the raw ANGLE eglGetProcAddress helper BEFORE
    # including dispatch_common.h (which includes epoxy/egl.h and redefines eglGetProcAddress
    # as a macro to epoxy_eglGetProcAddress). Never dlopen Apple's deprecated OpenGLES.framework.
    ios_preamble = """/* HENGE_STATIC_ANGLE_IOS: resolve statically linked ANGLE symbols directly on iOS */
#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif
#if defined(__APPLE__) && TARGET_OS_IPHONE
extern void (*eglGetProcAddress(const char *procname))(void);
static void *henge_angle_get_proc_address(const char *name) {
    return (void *)eglGetProcAddress(name);
}
#endif
"""
    txt = ios_preamble + txt

    # Replace Apple OpenGLES.framework / libEGL.dylib names so dlopen doesn't load Apple GLES
    # and guarantee EGL_LIB / GLES2_LIB / GLES1_LIB are defined on __APPLE__ + iOS.
    txt = txt.replace(
        '#define GLES2_LIB "libGLESv2.dylib"',
        '#if defined(__APPLE__) && TARGET_OS_IPHONE\n#define GLES2_LIB NULL\n#else\n#define GLES2_LIB "libGLESv2.dylib"\n#endif',
    )
    txt = txt.replace(
        '#define GLES1_LIB "libGLESv1_CM.dylib"',
        '#if defined(__APPLE__) && TARGET_OS_IPHONE\n#define GLES1_LIB NULL\n#else\n#define GLES1_LIB "libGLESv1_CM.dylib"\n#endif',
    )
    txt = txt.replace(
        '#define EGL_LIB "libEGL.dylib"',
        '#if defined(__APPLE__) && TARGET_OS_IPHONE\n#define EGL_LIB NULL\n#else\n#define EGL_LIB "libEGL.dylib"\n#endif',
    )

    egl_lib_fallback = """#if defined(__APPLE__) && TARGET_OS_IPHONE
#ifndef EGL_LIB
#define EGL_LIB NULL
#endif
#ifndef GLES2_LIB
#define GLES2_LIB NULL
#endif
#ifndef GLES1_LIB
#define GLES1_LIB NULL
#endif
#endif

"""

    # Patch get_dlopen_handle() to return RTLD_MAIN_ONLY on iOS when lib_name is NULL or ANGLE
    old_dlopen = """static bool
get_dlopen_handle(void **handle, const char *lib_name, bool exit_on_fail, bool load)
{"""
    new_dlopen = egl_lib_fallback + """static bool
get_dlopen_handle(void **handle, const char *lib_name, bool exit_on_fail, bool load)
{
#if defined(__APPLE__) && TARGET_OS_IPHONE
    (void)lib_name;
    (void)exit_on_fail;
    (void)load;
    if (*handle == NULL) {
        *handle = RTLD_MAIN_ONLY;
    }
    return true;
#endif"""
    if old_dlopen in txt:
        txt = txt.replace(old_dlopen, new_dlopen, 1)

    # Patch do_dlsym() so stripped iOS Release binaries resolve all ANGLE EGL/GLES symbols
    # via ANGLE's built-in eglGetProcAddress table before falling back to dlsym(RTLD_MAIN_ONLY).
    txt, dlsym_count = re.subn(
        r"(static\s+void\s*\*\s*\n?do_dlsym\s*\([^)]*\)\s*\n?\{)",
        r"""\1
#if defined(__APPLE__) && TARGET_OS_IPHONE
    void *angle_sym = henge_angle_get_proc_address(name);
    if (angle_sym != NULL) {
        return angle_sym;
    }
#endif""",
        txt,
        count=1,
    )
    if dlsym_count:
        print(f"[gpu-patch] {dispatch_c}: patched do_dlsym() for static ANGLE lookup")

    # Patch epoxy_get_proc_address to prefer statically linked ANGLE eglGetProcAddress on iOS
    old_dlsym = """void *
epoxy_get_proc_address(const char *name)
{"""
    new_dlsym = """void *
epoxy_get_proc_address(const char *name)
{
#if defined(__APPLE__) && TARGET_OS_IPHONE
    void *sym = henge_angle_get_proc_address(name);
    if (sym != NULL) {
        return sym;
    }
    return dlsym(RTLD_MAIN_ONLY, name);
#endif"""
    if old_dlsym in txt:
        txt = txt.replace(old_dlsym, new_dlsym, 1)

    dispatch_c.write_text(txt, encoding="utf-8")
    print(f"[gpu-patch] {dispatch_c}: patched static ANGLE iOS dispatch")

    # Also allow Meson static build on Darwin/iOS with EGL enabled
    meson_build = epoxy_root / "meson.build"
    if meson_build.is_file():
        mtxt = meson_build.read_text(encoding="utf-8")
        if "HENGE_IOS_EGL" not in mtxt:
            # Ensure host_system == 'darwin' does not force build_egl = false when -Degl=yes
            mtxt = mtxt.replace(
                "elif host_system == 'darwin'\n  build_egl = false",
                "# HENGE_IOS_EGL: respect explicit -Degl=yes on Darwin/iOS\nelif host_system == 'darwin'\n  build_egl = (enable_egl == 'yes')",
            )
            meson_build.write_text(mtxt, encoding="utf-8")
            print(f"[gpu-patch] {meson_build}: enabled explicit -Degl=yes on Darwin/iOS")


def _replace_call_balanced(text: str, call_prefix_regex: str, replacement: str) -> str:
    """Replace function calls matching call_prefix_regex (ending right after '(')
    through their balanced closing ')' so nested calls like get_option(...) never leave
    dangling parentheses."""
    out = []
    pos = 0
    for m in re.finditer(call_prefix_regex, text):
        if m.start() < pos:
            continue
        out.append(text[pos:m.start()])
        depth = 1
        i = m.end()
        in_str = None
        while i < len(text) and depth > 0:
            ch = text[i]
            if in_str:
                if ch == "\\" and i + 1 < len(text):
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ("'", '"'):
                    in_str = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            i += 1
        if depth == 0:
            out.append(replacement)
            pos = i
        else:
            out.append(text[m.start():m.end()])
            pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def patch_virgl(virgl_root: Path) -> None:
    # 1. Meson build: keep iOS cross-compile free of Linux-only DRM/GBM/vtest requirements
    meson_build = virgl_root / "meson.build"
    if meson_build.is_file():
        mtxt = meson_build.read_text(encoding="utf-8")
        if "HENGE_IOS_VIRGL" not in mtxt:
            mtxt = "# HENGE_IOS_VIRGL\n" + mtxt
            mtxt = _replace_call_balanced(
                mtxt,
                r"dependency\s*\(\s*['\"]libdrm['\"]",
                "dependency('libdrm', version : '>=2.4.50', required: false)",
            )
            # Skip standalone vtest & virgl_render_server binaries when building static library for iOS
            mtxt = mtxt.replace("subdir('vtest')", "# HENGE_IOS_VIRGL: skip standalone vtest server")
            mtxt = re.sub(
                r"subdir\s*\(\s*['\"]server['\"]\s*\)",
                "# HENGE_IOS_VIRGL: skip standalone virgl_render_server executable (iOS runs Venus in-process)",
                mtxt,
            )
            meson_build.write_text(mtxt, encoding="utf-8")
            print(f"[gpu-patch] {meson_build}: disabled vtest/server & made libdrm optional for iOS static build")

    # 2. Pitfall #4: ensure VIRGL_FORMAT_A8_UNORM is not dropped as unsupported on GLES/ANGLE
    for fmt_file in virgl_root.rglob("vrend_formats.c"):
        ftxt = fmt_file.read_text(encoding="utf-8")
        if "HENGE_A8_UNORM_FIX" in ftxt:
            continue
        old_a8 = "{ VIRGL_FORMAT_A8_UNORM, GL_R8, GL_RED, GL_UNSIGNED_BYTE, NO_SWIZZLE }"
        new_a8 = "/* HENGE_A8_UNORM_FIX */ { VIRGL_FORMAT_A8_UNORM, GL_R8, GL_RED, GL_UNSIGNED_BYTE, SWIZZLE_ZERO_ZERO_ZERO_R }"
        if old_a8 in ftxt and "SWIZZLE_ZERO_ZERO_ZERO_R" in ftxt:
            ftxt = ftxt.replace(old_a8, new_a8, 1)
            fmt_file.write_text(ftxt, encoding="utf-8")
            print(f"[gpu-patch] {fmt_file}: applied VIRGL_FORMAT_A8_UNORM swizzle fix")

    # 3. Pitfall #3: ensure ES 3.0 MAX_SAMPLES >= 4 on ANGLE Metal hosts (no hard clamp to 1)
    # 4. ANGLE Metal ES 3.0 integer vertex attributes: force use_integer() == true and
    #    populate v->signed_int_bitmask / v->unsigned_int_bitmask outside the GLES 3.1
    #    feat_gles31_vertex_attrib_binding branch so Metal never sees MTLAttributeFormatUInt -> float4.
    for rend_file in virgl_root.rglob("vrend_renderer.c"):
        rtxt = rend_file.read_text(encoding="utf-8")
        modified = False
        if "HENGE_ANGLE_MSAA_FIX" not in rtxt and "caps->v1.max_samples = 1;" in rtxt:
            rtxt = rtxt.replace(
                "caps->v1.max_samples = 1;",
                "/* HENGE_ANGLE_MSAA_FIX: keep ES 3.0 minimum MAX_SAMPLES=4 for Chromium/WebGL2 */\n   if (caps->v1.max_samples < 4) caps->v1.max_samples = 4;",
            )
            modified = True
            print(f"[gpu-patch] {rend_file}: lifted ANGLE max_samples floor to 4")

        if "HENGE_ANGLE_INTEGER_FIX" not in rtxt:
            m_int = re.search(r"static\s+bool\s+use_integer\s*\([^)]*\)\s*\{", rtxt)
            if not m_int:
                raise RuntimeError(f"Expected static bool use_integer(...) not found in {rend_file}")
            brace_idx = m_int.end() - 1
            depth = 0
            end_idx = brace_idx
            while end_idx < len(rtxt):
                ch = rtxt[end_idx]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx += 1
                        break
                end_idx += 1
            if depth != 0:
                raise RuntimeError(f"Unbalanced braces while patching use_integer() in {rend_file}")
            replacement_use_int = (
                "static bool use_integer(void)\n"
                "{\n"
                "   /* HENGE_ANGLE_INTEGER_FIX: ANGLE Metal rejects MTLAttributeFormatUInt -> float4 */\n"
                "   return true;\n"
                "}"
            )
            rtxt = rtxt[: m_int.start()] + replacement_use_int + rtxt[end_idx:]

            if "signed_int_bitmask" not in rtxt or "unsigned_int_bitmask" not in rtxt:
                raise RuntimeError(f"Expected signed/unsigned_int_bitmask fields not found in {rend_file}")
            m_ve = re.search(
                r"([ \t]*ret_handle\s*=\s*vrend_renderer_object_insert\s*\([^;]*VIRGL_OBJECT_VERTEX_ELEMENTS\s*\)\s*;)",
                rtxt,
            )
            if not m_ve:
                raise RuntimeError(
                    f"Expected VIRGL_OBJECT_VERTEX_ELEMENTS insert site not found in {rend_file}"
                )
            ve_inject = (
                "   /* HENGE_ANGLE_INTEGER_FIX: populate integer vertex bitmasks on GLES 3.0 (!feat_gles31_vertex_attrib_binding) */\n"
                "   if (vrend_state.use_integer) {\n"
                "      for (uint32_t hi = 0; hi < num_elements && hi < 32; hi++) {\n"
                "         if (util_format_is_pure_integer(elements[hi].src_format)) {\n"
                "            if (util_format_is_pure_uint(elements[hi].src_format))\n"
                "               v->unsigned_int_bitmask |= (1u << hi);\n"
                "            else\n"
                "               v->signed_int_bitmask |= (1u << hi);\n"
                "         }\n"
                "      }\n"
                "   }\n"
            )
            rtxt = rtxt[: m_ve.start()] + ve_inject + rtxt[m_ve.start() :]
            modified = True
            print(
                f"[gpu-patch] {rend_file}: patched use_integer() and ES 3.0 integer vertex attribute bitmasks"
            )

        if modified:
            rend_file.write_text(rtxt, encoding="utf-8")

    # 5. iOS 8 MiB stack size for virglrenderer/Venus C11 thrd_create threads:
    #    iOS secondary pthreads default to 512 KiB, which overflows inside SPIRV-Cross /
    #    Venus protocol decoders. Use a strict ISO C11 static inline helper (virglrenderer
    #    compiles with -Werror=pedantic, so GNU statement expressions are forbidden).
    for thrd_hdr in virgl_root.rglob("threads_posix.h"):
        ttxt = thrd_hdr.read_text(encoding="utf-8")
        if "HENGE_IOS_THRD_STACK_8M" in ttxt:
            continue
        old_pc = "pthread_create(thr, NULL, impl_thrd_routine, pack)"
        m_tc = re.search(r"(?:static\s+inline|inline)\s+int\s+thrd_create\s*\(", ttxt)
        if old_pc in ttxt and m_tc:
            helper_fn = (
                "/* HENGE_IOS_THRD_STACK_8M: 8 MiB stack for iOS secondary Venus/virgl threads */\n"
                "static inline int henge_pthread_create_8m(pthread_t *thr,\n"
                "                                          void *(*routine)(void *),\n"
                "                                          void *arg)\n"
                "{\n"
                "    pthread_attr_t attr;\n"
                "    int rc;\n"
                "    pthread_attr_init(&attr);\n"
                "    (void)pthread_attr_setstacksize(&attr, 8u << 20);\n"
                "    rc = pthread_create(thr, &attr, routine, arg);\n"
                "    pthread_attr_destroy(&attr);\n"
                "    return rc;\n"
                "}\n\n"
            )
            ttxt = ttxt[: m_tc.start()] + helper_fn + ttxt[m_tc.start() :]
            ttxt = ttxt.replace(old_pc, "henge_pthread_create_8m(thr, impl_thrd_routine, pack)", 1)
            thrd_hdr.write_text(ttxt, encoding="utf-8")
            print(f"[gpu-patch] {thrd_hdr}: set 8 MiB iOS thread stack in thrd_create() (ISO C11)")

    # 6. iOS Vulkan loader bridge for Venus (when -Dvulkan-dload=true):
    #    Redirect Linux libvulkan.so.1 -> @rpath/MoltenVK.framework/MoltenVK and route
    #    vkGetInstanceProcAddr resolution through HengeLinux's henge_venus_get_instance_proc_addr()
    #    so MoltenVK.framework runs under the willResignActive pause gate & memory_budget clamp.
    for vkr_file in virgl_root.rglob("vkr_*.c"):
        vtxt = vkr_file.read_text(encoding="utf-8")
        if "HENGE_IOS_VK_LOADER" not in vtxt and ("libvulkan.so.1" in vtxt or "libvulkan.1.dylib" in vtxt):
            vorig = vtxt
            vtxt = (
                "/* HENGE_IOS_VK_LOADER */\n"
                "#if defined(__APPLE__)\n"
                "#include <TargetConditionals.h>\n"
                "#if TARGET_OS_IPHONE\n"
                "extern void (*henge_venus_get_instance_proc_addr(void *instance, const char *pName))(void);\n"
                "#endif\n"
                "#endif\n"
            ) + vtxt
            # vkr_library.c tries "libvulkan.so.1" first (redirected to @rpath) and only falls
            # back to "libvulkan.so" if the first dlopen() fails (matching host/henge_virgl_worker.c).
            vtxt = vtxt.replace('"libvulkan.so.1"', '"@rpath/MoltenVK.framework/MoltenVK"')
            vtxt = vtxt.replace('"libvulkan.so"', '"Frameworks/MoltenVK.framework/MoltenVK"')
            vtxt = vtxt.replace('"libvulkan.1.dylib"', '"@rpath/MoltenVK.framework/MoltenVK"')
            vtxt = re.sub(
                r'dlsym\s*\([^,]+,\s*"vkGetInstanceProcAddr"\s*\)',
                "(PFN_vkGetInstanceProcAddr)henge_venus_get_instance_proc_addr",
                vtxt,
            )
            if vtxt != vorig:
                vkr_file.write_text(vtxt, encoding="utf-8")
                print(f"[gpu-patch] {vkr_file}: wired iOS MoltenVK loader & henge_venus_get_instance_proc_addr")

    # 7. Darwin/iOS POSIX shim for clock_nanosleep() used by src/venus/vkr_ring.c:
    #    Apple SDKs omit clock_nanosleep(); emulate relative/absolute sleeps via nanosleep().
    for vkr_file in virgl_root.rglob("vkr_*.c"):
        vtxt = vkr_file.read_text(encoding="utf-8")
        if "HENGE_DARWIN_CLOCK_NANOSLEEP" not in vtxt and "clock_nanosleep(" in vtxt:
            shim = (
                "/* HENGE_DARWIN_CLOCK_NANOSLEEP */\n"
                "#if defined(__APPLE__)\n"
                "#include <time.h>\n"
                "static inline int henge_darwin_clock_nanosleep(clockid_t clock_id,\n"
                "                                               int flags,\n"
                "                                               const struct timespec *req,\n"
                "                                               struct timespec *rem)\n"
                "{\n"
                "    if (flags == 0) {\n"
                "        return nanosleep(req, rem);\n"
                "    }\n"
                "    struct timespec now, diff;\n"
                "    if (clock_gettime(clock_id, &now) != 0) {\n"
                "        return nanosleep(req, rem);\n"
                "    }\n"
                "    if (req->tv_sec < now.tv_sec ||\n"
                "        (req->tv_sec == now.tv_sec && req->tv_nsec <= now.tv_nsec)) {\n"
                "        return 0;\n"
                "    }\n"
                "    diff.tv_sec = req->tv_sec - now.tv_sec;\n"
                "    diff.tv_nsec = req->tv_nsec - now.tv_nsec;\n"
                "    if (diff.tv_nsec < 0) {\n"
                "        diff.tv_sec -= 1;\n"
                "        diff.tv_nsec += 1000000000L;\n"
                "    }\n"
                "    return nanosleep(&diff, rem);\n"
                "}\n"
                "#define clock_nanosleep henge_darwin_clock_nanosleep\n"
                "#endif\n\n"
            )
            insert_pos = vtxt.rfind("#include ")
            if insert_pos != -1:
                line_end = vtxt.find("\n", insert_pos)
                if line_end != -1:
                    vtxt = vtxt[: line_end + 1] + "\n" + shim + vtxt[line_end + 1 :]
            else:
                vtxt = shim + vtxt
            vkr_file.write_text(vtxt, encoding="utf-8")
            print(f"[gpu-patch] {vkr_file}: added Darwin clock_nanosleep() shim")

    # 8. Darwin/iOS MSG_CMSG_CLOEXEC emulation for src/proxy/proxy_socket.c:
    #    virglrenderer 1.2.0 compiles src/proxy/ into libvirgl.a when Venus is enabled.
    #    Darwin lacks Linux MSG_CMSG_CLOEXEC; intercept recvmsg() and apply FD_CLOEXEC
    #    via fcntl() on all received SCM_RIGHTS file descriptors instead of silently
    #    disabling close-on-exec semantics.
    for proxy_file in virgl_root.rglob("proxy_socket.c"):
        ptxt = proxy_file.read_text(encoding="utf-8")
        if "HENGE_DARWIN_MSG_CMSG_CLOEXEC" in ptxt:
            continue
        shim = (
            "/* HENGE_DARWIN_MSG_CMSG_CLOEXEC: emulate Linux MSG_CMSG_CLOEXEC via FD_CLOEXEC */\n"
            "#if defined(__APPLE__)\n"
            "#include <fcntl.h>\n"
            "#include <string.h>\n"
            "#ifndef MSG_CMSG_CLOEXEC\n"
            "#define HENGE_DARWIN_MSG_CMSG_CLOEXEC 0x40000000\n"
            "#define MSG_CMSG_CLOEXEC HENGE_DARWIN_MSG_CMSG_CLOEXEC\n"
            "static inline ssize_t henge_darwin_recvmsg_cloexec(int fd,\n"
            "                                                   struct msghdr *msg,\n"
            "                                                   int flags)\n"
            "{\n"
            "    const int want_cloexec = (flags & HENGE_DARWIN_MSG_CMSG_CLOEXEC) != 0;\n"
            "    const ssize_t s = recvmsg(fd, msg, flags & ~HENGE_DARWIN_MSG_CMSG_CLOEXEC);\n"
            "    if (s >= 0 && want_cloexec && msg != NULL && msg->msg_controllen > 0) {\n"
            "        for (struct cmsghdr *cmsg = CMSG_FIRSTHDR(msg);\n"
            "             cmsg != NULL;\n"
            "             cmsg = CMSG_NXTHDR(msg, cmsg)) {\n"
            "            if (cmsg->cmsg_level == SOL_SOCKET && cmsg->cmsg_type == SCM_RIGHTS &&\n"
            "                cmsg->cmsg_len >= (socklen_t)CMSG_LEN(0)) {\n"
            "                const size_t n_fds = (size_t)(cmsg->cmsg_len - CMSG_LEN(0)) / sizeof(int);\n"
            "                const unsigned char *data = (const unsigned char *)CMSG_DATA(cmsg);\n"
            "                for (size_t i = 0; i < n_fds; i++) {\n"
            "                    int rfd = -1;\n"
            "                    memcpy(&rfd, data + i * sizeof(int), sizeof(int));\n"
            "                    if (rfd >= 0) {\n"
            "                        (void)fcntl(rfd, F_SETFD, FD_CLOEXEC);\n"
            "                    }\n"
            "                }\n"
            "            }\n"
            "        }\n"
            "    }\n"
            "    return s;\n"
            "}\n"
            "#define recvmsg(fd, msg, flags) henge_darwin_recvmsg_cloexec((fd), (msg), (flags))\n"
            "#endif\n"
            "#endif\n\n"
        )
        insert_pos = ptxt.rfind("#include ")
        if insert_pos != -1:
            line_end = ptxt.find("\n", insert_pos)
            if line_end != -1:
                ptxt = ptxt[: line_end + 1] + "\n" + shim + ptxt[line_end + 1 :]
        else:
            ptxt = shim + ptxt
        proxy_file.write_text(ptxt, encoding="utf-8")
        print(f"[gpu-patch] {proxy_file}: added Darwin MSG_CMSG_CLOEXEC -> FD_CLOEXEC recvmsg shim")

    # 9. iOS sandbox anonymous shared-memory file fallback (src/mesa/util/anon_file.c):
    #    /tmp is unwritable in the iOS app sandbox; fall back to TMPDIR when XDG_RUNTIME_DIR
    #    is unset so Venus blob_id=0 ring buffers (vkr-shmem) create & mmap cleanly.
    for anon_file in virgl_root.rglob("anon_file.c"):
        atxt = anon_file.read_text(encoding="utf-8")
        if "HENGE_IOS_ANON_TMPDIR" in atxt:
            continue
        old_tmp = '   path = getenv("XDG_RUNTIME_DIR");\n   if (!path)\n      path = "/tmp";'
        new_tmp = (
            '   /* HENGE_IOS_ANON_TMPDIR: use writable iOS container TMPDIR when XDG_RUNTIME_DIR is unset */\n'
            '   path = getenv("XDG_RUNTIME_DIR");\n'
            '   if (!path || !path[0])\n'
            '      path = getenv("TMPDIR");\n'
            '   if (!path || !path[0])\n'
            '      path = "/tmp";'
        )
        if old_tmp not in atxt:
            raise RuntimeError(f"Expected XDG_RUNTIME_DIR fallback not found in {anon_file}")
        anon_file.write_text(atxt.replace(old_tmp, new_tmp, 1), encoding="utf-8")
        print(f"[gpu-patch] {anon_file}: added iOS TMPDIR fallback for os_create_anonymous_file()")

    # 10. Direct in-process host-memory blob plumbing (src/virgl_context.h, src/virgl_resource.{h,c}):
    #     Allows in-process Venus over MoltenVK (which lacks Linux dma-buf / opaque FD export)
    #     to hand back a vkMapMemory() host pointer directly without changing enum virgl_resource_fd_type.
    ctx_h = virgl_root / "src/virgl_context.h"
    if ctx_h.is_file():
        ctxt = ctx_h.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in ctxt:
            old_cb = "   struct virgl_resource_vulkan_info vulkan_info;\n};"
            new_cb = (
                "   struct virgl_resource_vulkan_info vulkan_info;\n"
                "   /* HENGE_HOST_MEM_BLOB: direct host pointer for in-process MoltenVK blobs */\n"
                "   void *host_mem_ptr;\n"
                "};"
            )
            if old_cb not in ctxt:
                raise RuntimeError(f"Expected struct virgl_context_blob tail not found in {ctx_h}")
            ctx_h.write_text(ctxt.replace(old_cb, new_cb, 1), encoding="utf-8")
            print(f"[gpu-patch] {ctx_h}: added host_mem_ptr to struct virgl_context_blob")

    res_h = virgl_root / "src/virgl_resource.h"
    if res_h.is_file():
        rhtxt = res_h.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in rhtxt:
            old_rm = "   uint64_t map_size;\n   void *mapped;"
            new_rm = (
                "   uint64_t map_size;\n"
                "   void *mapped;\n"
                "   /* HENGE_HOST_MEM_BLOB: direct host pointer owned by VkDeviceMemory */\n"
                "   void *host_mem_ptr;"
            )
            if old_rm not in rhtxt:
                raise RuntimeError(f"Expected map_size/mapped fields not found in {res_h}")
            rhtxt = rhtxt.replace(old_rm, new_rm, 1)
            old_proto = "virgl_resource_create_from_pipe(uint32_t res_id,\n                                struct pipe_resource *pres,\n                                const struct iovec *iov,\n                                int iov_count);"
            new_proto = old_proto + (
                "\n\nstruct virgl_resource *\n"
                "virgl_resource_create_from_host_mem(uint32_t res_id,\n"
                "                                    void *host_mem_ptr,\n"
                "                                    const struct iovec *iov,\n"
                "                                    int iov_count);"
            )
            if old_proto not in rhtxt:
                raise RuntimeError(f"Expected virgl_resource_create_from_pipe prototype not found in {res_h}")
            rhtxt = rhtxt.replace(old_proto, new_proto, 1)
            res_h.write_text(rhtxt, encoding="utf-8")
            print(f"[gpu-patch] {res_h}: added host_mem_ptr & virgl_resource_create_from_host_mem()")

    res_c = virgl_root / "src/virgl_resource.c"
    if res_c.is_file():
        rctxt = res_c.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in rctxt:
            old_iov_fn = "struct virgl_resource *\nvirgl_resource_create_from_iov("
            new_hm_fn = (
                "/* HENGE_HOST_MEM_BLOB */\n"
                "struct virgl_resource *\n"
                "virgl_resource_create_from_host_mem(uint32_t res_id,\n"
                "                                    void *host_mem_ptr,\n"
                "                                    const struct iovec *iov,\n"
                "                                    int iov_count)\n"
                "{\n"
                "   struct virgl_resource *res;\n"
                "   if (!host_mem_ptr)\n"
                "      return NULL;\n"
                "   res = virgl_resource_create(res_id);\n"
                "   if (!res)\n"
                "      return NULL;\n"
                "   res->host_mem_ptr = host_mem_ptr;\n"
                "   res->iov = iov;\n"
                "   res->iov_count = iov_count;\n"
                "   return res;\n"
                "}\n\n"
            ) + old_iov_fn
            if old_iov_fn not in rctxt:
                raise RuntimeError(f"Expected virgl_resource_create_from_iov not found in {res_c}")
            res_c.write_text(rctxt.replace(old_iov_fn, new_hm_fn, 1), encoding="utf-8")
            print(f"[gpu-patch] {res_c}: added virgl_resource_create_from_host_mem()")

    # 11. MoltenVK in-process vkMapMemory blob export & page-aligned HOST_VISIBLE allocation:
    vkr_dm_h = virgl_root / "src/venus/vkr_device_memory.h"
    if vkr_dm_h.is_file():
        dmh = vkr_dm_h.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in dmh:
            old_exp = "   bool exported;\n};"
            new_exp = (
                "   bool exported;\n"
                "   /* HENGE_HOST_MEM_BLOB: persistent vkMapMemory pointer on MoltenVK */\n"
                "   void *mapped_ptr;\n"
                "};"
            )
            if old_exp not in dmh:
                raise RuntimeError(f"Expected bool exported not found in {vkr_dm_h}")
            vkr_dm_h.write_text(dmh.replace(old_exp, new_exp, 1), encoding="utf-8")
            print(f"[gpu-patch] {vkr_dm_h}: added mapped_ptr to struct vkr_device_memory")

    vkr_dm_c = virgl_root / "src/venus/vkr_device_memory.c"
    if vkr_dm_c.is_file():
        dmc = vkr_dm_c.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in dmc:
            old_align = (
                "         alloc_info->pNext = &local_import_info;\n"
                "         valid_fd_types = 1 << VIRGL_RESOURCE_FD_DMABUF;\n"
                "      }\n"
                "   }"
            )
            new_align = (
                "         alloc_info->pNext = &local_import_info;\n"
                "         valid_fd_types = 1 << VIRGL_RESOURCE_FD_DMABUF;\n"
                "      } else if (!vkr_find_struct(alloc_info->pNext,\n"
                "                                  VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO)) {\n"
                "         /* HENGE_HOST_MEM_BLOB: page-align non-dedicated host-visible MoltenVK allocs */\n"
                "         alloc_info->allocationSize = align(alloc_info->allocationSize, getpagesize());\n"
                "      }\n"
                "   }"
            )
            if old_align not in dmc:
                raise RuntimeError(f"Expected host-visible allocation branch not found in {vkr_dm_c}")
            dmc = dmc.replace(old_align, new_align, 1)

            old_rel = (
                "void\n"
                "vkr_device_memory_release(struct vkr_device_memory *mem)\n"
                "{\n"
                "   if (mem->gbm_bo)\n"
                "      vkr_gbm_bo_destroy(mem->gbm_bo);\n"
                "   if (mem->udmabuf_fd >= 0)\n"
                "      close(mem->udmabuf_fd);\n"
                "}"
            )
            new_rel = (
                "void\n"
                "vkr_device_memory_release(struct vkr_device_memory *mem)\n"
                "{\n"
                "   if (mem->mapped_ptr && mem->device && mem->device->physical_device) {\n"
                "      PFN_vkUnmapMemory fn_unmap = (PFN_vkUnmapMemory)\n"
                "         mem->device->physical_device->proc_table.GetDeviceProcAddr(\n"
                "            mem->device->base.handle.device, \"vkUnmapMemory\");\n"
                "      if (fn_unmap)\n"
                "         fn_unmap(mem->device->base.handle.device, mem->base.handle.device_memory);\n"
                "      mem->mapped_ptr = NULL;\n"
                "   }\n"
                "   if (mem->gbm_bo) {\n"
                "      vkr_gbm_bo_destroy(mem->gbm_bo);\n"
                "      mem->gbm_bo = NULL;\n"
                "   }\n"
                "   if (mem->udmabuf_fd >= 0) {\n"
                "      close(mem->udmabuf_fd);\n"
                "      mem->udmabuf_fd = -1;\n"
                "   }\n"
                "}"
            )
            if old_rel not in dmc:
                raise RuntimeError(f"Expected vkr_device_memory_release not found in {vkr_dm_c}")
            dmc = dmc.replace(old_rel, new_rel, 1)

            old_not_exp = (
                "   } else {\n"
                "      vkr_log(\"mem is not exportable\");\n"
                "      return false;\n"
                "   }"
            )
            new_not_exp = (
                "   } else if ((mem->property_flags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT) != 0) {\n"
                "      /* HENGE_HOST_MEM_BLOB: direct vkMapMemory fallback for in-process MoltenVK */\n"
                "      PFN_vkMapMemory fn_map = (PFN_vkMapMemory)\n"
                "         mem->device->physical_device->proc_table.GetDeviceProcAddr(\n"
                "            mem->device->base.handle.device, \"vkMapMemory\");\n"
                "      void *mapped_ptr = NULL;\n"
                "      VkResult map_ret = fn_map\n"
                "         ? fn_map(mem->device->base.handle.device, mem->base.handle.device_memory,\n"
                "                  0, VK_WHOLE_SIZE, 0, &mapped_ptr)\n"
                "         : VK_ERROR_FEATURE_NOT_PRESENT;\n"
                "      if (map_ret != VK_SUCCESS || !mapped_ptr) {\n"
                "         vkr_log(\"mem direct vkMapMemory export failed (vk ret %d)\", map_ret);\n"
                "         return false;\n"
                "      }\n"
                "      mem->mapped_ptr = mapped_ptr;\n"
                "      mem->exported = true;\n"
                "      *out_blob = (struct virgl_context_blob){\n"
                "         .type = VIRGL_RESOURCE_FD_INVALID,\n"
                "         .u.fd = -1,\n"
                "         .map_info = map_info,\n"
                "         .host_mem_ptr = mapped_ptr,\n"
                "      };\n"
                "      return true;\n"
                "   } else {\n"
                "      vkr_log(\"mem is not exportable\");\n"
                "      return false;\n"
                "   }"
            )
            if old_not_exp not in dmc:
                raise RuntimeError(f"Expected non-exportable branch not found in {vkr_dm_c}")
            dmc = dmc.replace(old_not_exp, new_not_exp, 1)
            vkr_dm_c.write_text(dmc, encoding="utf-8")
            print(f"[gpu-patch] {vkr_dm_c}: added in-process MoltenVK vkMapMemory blob export")

    vkr_ctx_c = virgl_root / "src/venus/vkr_context.c"
    if vkr_ctx_c.is_file():
        vcc = vkr_ctx_c.read_text(encoding="utf-8")
        if "HENGE_HOST_MEM_BLOB" not in vcc:
            old_dm_exp = (
                "   int res_fd = -1;\n"
                "   if (mem->might_export) {\n"
                "      res_fd = os_dupfd_cloexec(blob.u.fd);\n"
                "      if (res_fd < 0) {\n"
                "         close(blob.u.fd);\n"
                "         return false;\n"
                "      }\n"
                "   }\n"
                "\n"
                "   if (!vkr_context_import_resource_internal(ctx, res_id, blob_size, blob.type, res_fd,\n"
                "                                             NULL)) {\n"
                "      if (res_fd >= 0)\n"
                "         close(res_fd);\n"
                "      close(blob.u.fd);\n"
                "      return false;\n"
                "   }"
            )
            new_dm_exp = (
                "   /* HENGE_HOST_MEM_BLOB: skip fd dup/close for direct host_mem_ptr blobs */\n"
                "   int res_fd = -1;\n"
                "   if (mem->might_export && blob.host_mem_ptr == NULL && blob.u.fd >= 0) {\n"
                "      res_fd = os_dupfd_cloexec(blob.u.fd);\n"
                "      if (res_fd < 0) {\n"
                "         close(blob.u.fd);\n"
                "         return false;\n"
                "      }\n"
                "   }\n"
                "\n"
                "   if (!vkr_context_import_resource_internal(ctx, res_id, blob_size, blob.type, res_fd,\n"
                "                                             NULL)) {\n"
                "      if (res_fd >= 0)\n"
                "         close(res_fd);\n"
                "      if (blob.host_mem_ptr == NULL && blob.u.fd >= 0)\n"
                "         close(blob.u.fd);\n"
                "      return false;\n"
                "   }"
            )
            if old_dm_exp not in vcc:
                raise RuntimeError(f"Expected device_memory export block not found in {vkr_ctx_c}")
            vcc = vcc.replace(old_dm_exp, new_dm_exp, 1)
            print(f"[gpu-patch] {vkr_ctx_c}: guarded fd dup/close for host_mem_ptr blobs")
        if "HENGE_INPROC_VENUS_TEARDOWN" not in vcc:
            old_worker_flag = (
                "#ifdef ENABLE_RENDER_SERVER_WORKER_THREAD\n"
                "   ctx->on_worker_thread = true;\n"
                "#else\n"
                "   ctx->on_worker_thread = false;\n"
                "#endif"
            )
            new_worker_flag = (
                "   /* HENGE_INPROC_VENUS_TEARDOWN: Venus runs in-process without a forked render\n"
                "    * server, so vkr_context_destroy() must run vkDeviceWaitIdle, destroy child\n"
                "    * Vulkan objects/memory, vkDestroyDevice, and vkDestroyInstance on abrupt\n"
                "    * guest process exit (Ctrl+C -> CTX_DESTROY) and VM stop. */\n"
                "   ctx->on_worker_thread = true;"
            )
            if old_worker_flag not in vcc:
                raise RuntimeError(f"Expected on_worker_thread block not found in {vkr_ctx_c}")
            vcc = vcc.replace(old_worker_flag, new_worker_flag, 1)
            print(f"[gpu-patch] {vkr_ctx_c}: enabled in-process ctx->on_worker_thread Vulkan teardown")
        vkr_ctx_c.write_text(vcc, encoding="utf-8")

    vkr_dev_c = virgl_root / "src/venus/vkr_device.c"
    if vkr_dev_c.is_file():
        vdc = vkr_dev_c.read_text(encoding="utf-8")
        if "HENGE_INPROC_VENUS_TEARDOWN" not in vdc:
            old_free_mem = (
                "      case VK_OBJECT_TYPE_DEVICE_MEMORY:\n"
                "         vk->FreeMemory(device, obj->handle.device_memory, NULL);\n"
                "         break;"
            )
            new_free_mem = (
                "      case VK_OBJECT_TYPE_DEVICE_MEMORY:\n"
                "         /* HENGE_INPROC_VENUS_TEARDOWN: unmap host blob before vkFreeMemory */\n"
                "         vkr_device_memory_release((struct vkr_device_memory *)obj);\n"
                "         vk->FreeMemory(device, obj->handle.device_memory, NULL);\n"
                "         break;"
            )
            if old_free_mem not in vdc:
                raise RuntimeError(f"Expected VK_OBJECT_TYPE_DEVICE_MEMORY FreeMemory case not found in {vkr_dev_c}")
            vkr_dev_c.write_text(vdc.replace(old_free_mem, new_free_mem, 1), encoding="utf-8")
            print(f"[gpu-patch] {vkr_dev_c}: unmap host memory blob before vkFreeMemory during context teardown")

    # 12. Direct in-process Venus dispatch in virglrenderer 1.2.0 (vkr_renderer.{h,c} + virglrenderer.c):
    #     Upstream 1.2.0 only initializes Venus via proxy_renderer_init() when VIRGL_RENDERER_RENDER_SERVER
    #     is set (spawning virgl_render_server via fork/exec, which iOS forbids). Wire VIRGL_RENDERER_VENUS
    #     directly to vkr_renderer_* in-process without fork/exec or SOCK_SEQPACKET.
    vkr_ren_h = virgl_root / "src/venus/vkr_renderer.h"
    if vkr_ren_h.is_file():
        vrh = vkr_ren_h.read_text(encoding="utf-8")
        if "HENGE_INPROC_VENUS" not in vrh:
            old_end = "#endif /* VKR_RENDERER_H */"
            new_end = (
                "/* HENGE_INPROC_VENUS */\n"
                "struct virgl_context_blob;\n"
                "bool\n"
                "vkr_renderer_create_resource_blob(uint32_t ctx_id,\n"
                "                                  uint32_t res_id,\n"
                "                                  uint64_t blob_id,\n"
                "                                  uint64_t blob_size,\n"
                "                                  uint32_t blob_flags,\n"
                "                                  struct virgl_context_blob *out_blob);\n"
                "bool\n"
                "vkr_renderer_attach_resource(uint32_t ctx_id,\n"
                "                             uint32_t res_id,\n"
                "                             enum virgl_resource_fd_type fd_type,\n"
                "                             int fd,\n"
                "                             uint64_t size);\n\n"
                "#endif /* VKR_RENDERER_H */"
            )
            if old_end not in vrh:
                raise RuntimeError(f"Expected VKR_RENDERER_H footer not found in {vkr_ren_h}")
            vkr_ren_h.write_text(vrh.replace(old_end, new_end, 1), encoding="utf-8")
            print(f"[gpu-patch] {vkr_ren_h}: declared in-process blob/attach helpers")

    vkr_ren_c = virgl_root / "src/venus/vkr_renderer.c"
    if vkr_ren_c.is_file():
        vrc = vkr_ren_c.read_text(encoding="utf-8")
        if "HENGE_INPROC_VENUS" not in vrc:
            old_log = "   vkr_debug_init();\n   virgl_log_set_handler(cbs->debug_logger, NULL, NULL);"
            new_log = (
                "   vkr_debug_init();\n"
                "   /* HENGE_INPROC_VENUS: preserve default/host stderr logger when debug_logger is NULL */\n"
                "   if (cbs && cbs->debug_logger)\n"
                "      virgl_log_set_handler(cbs->debug_logger, NULL, NULL);"
            )
            if old_log not in vrc:
                raise RuntimeError(f"Expected virgl_log_set_handler line not found in {vkr_ren_c}")
            vrc = vrc.replace(old_log, new_log, 1)

            inproc_helpers = (
                "\n/* HENGE_INPROC_VENUS */\n"
                "bool\n"
                "vkr_renderer_create_resource_blob(uint32_t ctx_id,\n"
                "                                  uint32_t res_id,\n"
                "                                  uint64_t blob_id,\n"
                "                                  uint64_t blob_size,\n"
                "                                  uint32_t blob_flags,\n"
                "                                  struct virgl_context_blob *out_blob)\n"
                "{\n"
                "   TRACE_FUNC();\n"
                "   if (!res_id || !blob_size || !out_blob)\n"
                "      return false;\n"
                "   struct vkr_context *ctx = vkr_renderer_lookup_context(ctx_id);\n"
                "   if (!ctx)\n"
                "      return false;\n"
                "   return vkr_context_create_resource(ctx, res_id, blob_id, blob_size, blob_flags, out_blob);\n"
                "}\n\n"
                "bool\n"
                "vkr_renderer_attach_resource(uint32_t ctx_id,\n"
                "                             uint32_t res_id,\n"
                "                             enum virgl_resource_fd_type fd_type,\n"
                "                             int fd,\n"
                "                             uint64_t size)\n"
                "{\n"
                "   TRACE_FUNC();\n"
                "   struct vkr_context *ctx = vkr_renderer_lookup_context(ctx_id);\n"
                "   if (!ctx)\n"
                "      return false;\n"
                "   if (vkr_context_get_resource(ctx, res_id))\n"
                "      return true;\n"
                "   if (fd < 0 || size == 0)\n"
                "      return true;\n"
                "   if (fd_type == VIRGL_RESOURCE_FD_SHM ||\n"
                "       fd_type == VIRGL_RESOURCE_FD_DMABUF ||\n"
                "       fd_type == VIRGL_RESOURCE_FD_OPAQUE) {\n"
                "      return vkr_context_import_resource(ctx, res_id, fd_type, fd, size);\n"
                "   }\n"
                "   return true;\n"
                "}\n"
            )
            vrc = vrc + inproc_helpers
            vkr_ren_c.write_text(vrc, encoding="utf-8")
            print(f"[gpu-patch] {vkr_ren_c}: preserved stderr logger & added in-process blob/attach helpers")

    virgl_c = virgl_root / "src/virglrenderer.c"
    if virgl_c.is_file():
        vc = virgl_c.read_text(encoding="utf-8")
        if "HENGE_INPROC_VENUS" not in vc:
            old_inc = '#include "proxy/proxy_renderer.h"'
            new_inc = (
                '#include "proxy/proxy_renderer.h"\n'
                '#ifdef ENABLE_VENUS\n'
                '#include "venus/vkr_renderer.h"\n'
                '#endif'
            )
            if old_inc not in vc:
                raise RuntimeError(f"Expected proxy_renderer.h include not found in {virgl_c}")
            vc = vc.replace(old_inc, new_inc, 1)

            old_gs = "   bool proxy_initialized;"
            new_gs = "   bool proxy_initialized;\n   bool vkr_initialized;"
            if old_gs not in vc:
                raise RuntimeError(f"Expected proxy_initialized in global_state not found in {virgl_c}")
            vc = vc.replace(old_gs, new_gs, 1)

            old_fill = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      if (state.proxy_initialized)\n"
                "         proxy_get_capset(set, caps);\n"
                "      break;"
            )
            new_fill = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      if (state.proxy_initialized)\n"
                "         proxy_get_capset(set, caps);\n"
                "#ifdef ENABLE_VENUS\n"
                "      else if (state.vkr_initialized)\n"
                "         vkr_get_capset(caps, (uint32_t)state.flags);\n"
                "#endif\n"
                "      break;"
            )
            if old_fill not in vc:
                raise RuntimeError(f"Expected VIRTGPU_DRM_CAPSET_VENUS fill_caps not found in {virgl_c}")
            vc = vc.replace(old_fill, new_fill, 1)

            inproc_ctx_impl = (
                "/* HENGE_INPROC_VENUS: direct in-process virgl_context wrapper around vkr_renderer */\n"
                "#ifdef ENABLE_VENUS\n"
                "static void henge_vkr_retire_fence(uint32_t ctx_id, uint32_t ring_idx, uint64_t fence_id)\n"
                "{\n"
                "   if (state.cbs && state.cbs->version >= 3 && state.cbs->write_context_fence)\n"
                "      state.cbs->write_context_fence(state.cookie, ctx_id, ring_idx, fence_id);\n"
                "}\n\n"
                "static const struct vkr_renderer_callbacks henge_vkr_cbs = {\n"
                "   .debug_logger = NULL,\n"
                "   .retire_fence = henge_vkr_retire_fence,\n"
                "};\n\n"
                "static void henge_vkr_ctx_destroy(struct virgl_context *ctx)\n"
                "{\n"
                "   vkr_renderer_destroy_context(ctx->ctx_id);\n"
                "   free(ctx);\n"
                "}\n\n"
                "static void henge_vkr_ctx_attach_resource(struct virgl_context *ctx,\n"
                "                                          struct virgl_resource *res)\n"
                "{\n"
                "   if (!res)\n"
                "      return;\n"
                "   (void)vkr_renderer_attach_resource(ctx->ctx_id, res->res_id,\n"
                "                                      res->fd_type, res->fd, res->map_size);\n"
                "}\n\n"
                "static void henge_vkr_ctx_detach_resource(struct virgl_context *ctx,\n"
                "                                          struct virgl_resource *res)\n"
                "{\n"
                "   if (!res)\n"
                "      return;\n"
                "   vkr_renderer_destroy_resource(ctx->ctx_id, res->res_id);\n"
                "}\n\n"
                "static int henge_vkr_ctx_transfer_3d(UNUSED struct virgl_context *ctx,\n"
                "                                     UNUSED struct virgl_resource *res,\n"
                "                                     UNUSED const struct vrend_transfer_info *info,\n"
                "                                     UNUSED int transfer_mode)\n"
                "{\n"
                "   return EINVAL;\n"
                "}\n\n"
                "static int henge_vkr_ctx_get_blob(struct virgl_context *ctx,\n"
                "                                  uint32_t res_id,\n"
                "                                  uint64_t blob_id,\n"
                "                                  uint64_t blob_size,\n"
                "                                  uint32_t blob_flags,\n"
                "                                  struct virgl_context_blob *blob)\n"
                "{\n"
                "   memset(blob, 0, sizeof(*blob));\n"
                "   blob->type = VIRGL_RESOURCE_FD_INVALID;\n"
                "   blob->u.fd = -1;\n"
                "   return vkr_renderer_create_resource_blob(ctx->ctx_id, res_id, blob_id,\n"
                "                                            blob_size, blob_flags, blob)\n"
                "          ? 0 : -EINVAL;\n"
                "}\n\n"
                "static int henge_vkr_ctx_submit_cmd(struct virgl_context *ctx,\n"
                "                                    const void *buffer,\n"
                "                                    size_t size)\n"
                "{\n"
                "   return vkr_renderer_submit_cmd(ctx->ctx_id, (void *)buffer, (uint32_t)size) ? 0 : EINVAL;\n"
                "}\n\n"
                "static int henge_vkr_ctx_get_fencing_fd(UNUSED struct virgl_context *ctx)\n"
                "{\n"
                "   return -1;\n"
                "}\n\n"
                "static void henge_vkr_ctx_retire_fences(UNUSED struct virgl_context *ctx)\n"
                "{\n"
                "   /* Fences retire asynchronously on vkr_ring threads via henge_vkr_retire_fence. */\n"
                "}\n\n"
                "static int henge_vkr_ctx_submit_fence(struct virgl_context *ctx,\n"
                "                                      uint32_t flags,\n"
                "                                      uint32_t ring_idx,\n"
                "                                      uint64_t fence_id)\n"
                "{\n"
                "   return vkr_renderer_submit_fence(ctx->ctx_id, flags, ring_idx, fence_id) ? 0 : EINVAL;\n"
                "}\n\n"
                "static struct virgl_context *henge_vkr_context_create(uint32_t ctx_id,\n"
                "                                                      uint32_t ctx_flags,\n"
                "                                                      uint32_t nlen,\n"
                "                                                      const char *name)\n"
                "{\n"
                "   if (!vkr_renderer_create_context(ctx_id, ctx_flags, nlen, name))\n"
                "      return NULL;\n"
                "   struct virgl_context *ctx = calloc(1, sizeof(*ctx));\n"
                "   if (!ctx) {\n"
                "      vkr_renderer_destroy_context(ctx_id);\n"
                "      return NULL;\n"
                "   }\n"
                "   ctx->ctx_id = ctx_id;\n"
                "   ctx->destroy = henge_vkr_ctx_destroy;\n"
                "   ctx->attach_resource = henge_vkr_ctx_attach_resource;\n"
                "   ctx->detach_resource = henge_vkr_ctx_detach_resource;\n"
                "   ctx->transfer_3d = henge_vkr_ctx_transfer_3d;\n"
                "   ctx->get_blob = henge_vkr_ctx_get_blob;\n"
                "   ctx->submit_cmd = henge_vkr_ctx_submit_cmd;\n"
                "   ctx->get_fencing_fd = henge_vkr_ctx_get_fencing_fd;\n"
                "   ctx->retire_fences = henge_vkr_ctx_retire_fences;\n"
                "   ctx->submit_fence = henge_vkr_ctx_submit_fence;\n"
                "   return ctx;\n"
                "}\n"
                "#endif\n\n"
            )
            old_ccf_sig = "int virgl_renderer_context_create_with_flags("
            if old_ccf_sig not in vc:
                raise RuntimeError(f"Expected virgl_renderer_context_create_with_flags not found in {virgl_c}")
            vc = vc.replace(old_ccf_sig, inproc_ctx_impl + old_ccf_sig, 1)

            old_ctx_venus = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      if (!state.proxy_initialized)\n"
                "         return EINVAL;\n"
                "      ctx = proxy_context_create(ctx_id, ctx_flags, nlen, name);\n"
                "      break;"
            )
            new_ctx_venus = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      if (state.proxy_initialized) {\n"
                "         ctx = proxy_context_create(ctx_id, ctx_flags, nlen, name);\n"
                "#ifdef ENABLE_VENUS\n"
                "      } else if (state.vkr_initialized) {\n"
                "         ctx = henge_vkr_context_create(ctx_id, ctx_flags, nlen, name);\n"
                "#endif\n"
                "      } else {\n"
                "         return EINVAL;\n"
                "      }\n"
                "      break;"
            )
            if old_ctx_venus not in vc:
                raise RuntimeError(f"Expected VIRTGPU_DRM_CAPSET_VENUS context_create not found in {virgl_c}")
            vc = vc.replace(old_ctx_venus, new_ctx_venus, 1)

            old_get_cap = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      *max_ver = 0;\n"
                "      *max_size = proxy_get_capset(cap_set, NULL);\n"
                "      break;"
            )
            new_get_cap = (
                "   case VIRTGPU_DRM_CAPSET_VENUS:\n"
                "      *max_ver = 0;\n"
                "#ifdef ENABLE_VENUS\n"
                "      *max_size = (uint32_t)vkr_get_capset(NULL, (uint32_t)state.flags);\n"
                "#else\n"
                "      *max_size = proxy_get_capset(cap_set, NULL);\n"
                "#endif\n"
                "      break;"
            )
            if old_get_cap not in vc:
                raise RuntimeError(f"Expected VIRTGPU_DRM_CAPSET_VENUS get_cap_set not found in {virgl_c}")
            vc = vc.replace(old_get_cap, new_get_cap, 1)

            old_cleanup = (
                "   if (state.proxy_initialized)\n"
                "      proxy_renderer_fini();"
            )
            new_cleanup = (
                "   if (state.proxy_initialized)\n"
                "      proxy_renderer_fini();\n"
                "#ifdef ENABLE_VENUS\n"
                "   if (state.vkr_initialized) {\n"
                "      vkr_renderer_fini();\n"
                "      state.vkr_initialized = false;\n"
                "   }\n"
                "#endif"
            )
            if old_cleanup not in vc:
                raise RuntimeError(f"Expected proxy_renderer_fini not found in {virgl_c}")
            vc = vc.replace(old_cleanup, new_cleanup, 1)

            old_init = (
                "   if (!state.proxy_initialized && (flags & VIRGL_RENDERER_RENDER_SERVER)) {\n"
                "      ret = proxy_renderer_init(&proxy_cbs, flags | VIRGL_RENDERER_NO_VIRGL);\n"
                "      if (ret) {\n"
                "         virgl_error(\"failed to initialize venus renderer\");\n"
                "         goto fail;\n"
                "      }\n"
                "      state.proxy_initialized = true;\n"
                "   }"
            )
            new_init = (
                old_init + "\n"
                "#ifdef ENABLE_VENUS\n"
                "   if (!state.proxy_initialized && !state.vkr_initialized &&\n"
                "       (flags & VIRGL_RENDERER_VENUS)) {\n"
                "      if (!vkr_renderer_init(VKR_RENDERER_THREAD_SYNC | VKR_RENDERER_ASYNC_FENCE_CB,\n"
                "                             &henge_vkr_cbs)) {\n"
                "         virgl_error(\"failed to initialize in-process venus renderer\");\n"
                "         ret = -1;\n"
                "         goto fail;\n"
                "      }\n"
                "      state.vkr_initialized = true;\n"
                "   }\n"
                "#endif"
            )
            if old_init not in vc:
                raise RuntimeError(f"Expected proxy_renderer_init not found in {virgl_c}")
            vc = vc.replace(old_init, new_init, 1)

            old_blob_branch = "   if (blob.type == VIRGL_RESOURCE_OPAQUE_HANDLE) {"
            new_blob_branch = (
                "   if (blob.host_mem_ptr != NULL) {\n"
                "      res = virgl_resource_create_from_host_mem(args->res_handle,\n"
                "                                                blob.host_mem_ptr,\n"
                "                                                args->iovecs,\n"
                "                                                args->num_iovs);\n"
                "      if (!res)\n"
                "         return -ENOMEM;\n"
                "   } else if (blob.type == VIRGL_RESOURCE_OPAQUE_HANDLE) {"
            )
            if old_blob_branch not in vc:
                raise RuntimeError(f"Expected blob.type == VIRGL_RESOURCE_OPAQUE_HANDLE not found in {virgl_c}")
            vc = vc.replace(old_blob_branch, new_blob_branch, 1)

            old_map_branch = (
                "   if (res->pipe_resource) {\n"
                "      ret = vrend_renderer_resource_map(res->pipe_resource, &map, &map_size);"
            )
            new_map_branch = (
                "   if (res->host_mem_ptr) {\n"
                "      map = res->host_mem_ptr;\n"
                "      map_size = res->map_size;\n"
                "   } else if (res->pipe_resource) {\n"
                "      ret = vrend_renderer_resource_map(res->pipe_resource, &map, &map_size);"
            )
            if old_map_branch not in vc:
                raise RuntimeError(f"Expected resource_map pipe_resource branch not found in {virgl_c}")
            vc = vc.replace(old_map_branch, new_map_branch, 1)

            old_unmap_branch = (
                "   if (res->pipe_resource) {\n"
                "      ret = vrend_renderer_resource_unmap(res->pipe_resource);"
            )
            new_unmap_branch = (
                "   if (res->host_mem_ptr) {\n"
                "      ret = 0;\n"
                "   } else if (res->pipe_resource) {\n"
                "      ret = vrend_renderer_resource_unmap(res->pipe_resource);"
            )
            if old_unmap_branch not in vc:
                raise RuntimeError(f"Expected resource_unmap pipe_resource branch not found in {virgl_c}")
            vc = vc.replace(old_unmap_branch, new_unmap_branch, 1)

            virgl_c.write_text(vc, encoding="utf-8")
            print(f"[gpu-patch] {virgl_c}: wired direct in-process Venus (vkr_renderer) & host_mem_ptr blob map")

    # 13. Mesa 25.2 compatibility shim (src/venus/vkr_physical_device.c):
    #     Mesa 25.2.x (e.g. Ubuntu 24.04) filters out Venus physical devices that do not
    #     advertise VK_KHR_external_memory_fd, whereas Apple MoltenVK/KosmicKrisp share
    #     host-visible blobs in-process via HENGE_HOST_MEM_BLOB without Linux FDs.
    #     Advertise VK_KHR_external_memory_fd to the guest while keeping
    #     physical_dev->KHR_external_memory_fd == false internally so virglrenderer keeps
    #     using HENGE_HOST_MEM_BLOB; host/henge_virgl_worker.c strips the synthetic extension
    #     and FD handle bits before forwarding to MoltenVK/KosmicKrisp.
    vkr_pd_c = virgl_root / "src/venus/vkr_physical_device.c"
    if vkr_pd_c.is_file():
        pdc = vkr_pd_c.read_text(encoding="utf-8")
        if "HENGE_MESA25_EXT_MEM_FD" not in pdc:
            pd_hdr = (
                "/* HENGE_MESA25_EXT_MEM_FD */\n"
                "#if defined(__APPLE__)\n"
                "#include <TargetConditionals.h>\n"
                "#if TARGET_OS_IPHONE\n"
                "#include <stdbool.h>\n"
                "extern void henge_venus_set_synthetic_ext_mem_fd(bool enabled);\n"
                "#endif\n"
                "#endif\n"
            )
            old_pd_tail = (
                "   physical_dev->extensions = realloc(exts, sizeof(*exts) * advertised_count);\n"
                "   physical_dev->extension_count = advertised_count;"
            )
            new_pd_tail = (
                "#if defined(__APPLE__) && TARGET_OS_IPHONE\n"
                "   /* HENGE_MESA25_EXT_MEM_FD: satisfy Mesa 25.2 guest physical-device check */\n"
                "   if (!physical_dev->KHR_external_memory_fd) {\n"
                "      VkExtensionProperties *grown =\n"
                "         realloc(exts, sizeof(*exts) * (advertised_count + 1));\n"
                "      if (grown) {\n"
                "         exts = grown;\n"
                "         memset(&exts[advertised_count], 0, sizeof(exts[advertised_count]));\n"
                "         strncpy(exts[advertised_count].extensionName,\n"
                "                 VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,\n"
                "                 sizeof(exts[advertised_count].extensionName) - 1);\n"
                "         exts[advertised_count].specVersion = 1;\n"
                "         advertised_count++;\n"
                "         henge_venus_set_synthetic_ext_mem_fd(true);\n"
                "      }\n"
                "   } else {\n"
                "      henge_venus_set_synthetic_ext_mem_fd(false);\n"
                "   }\n"
                "#endif\n"
                "   physical_dev->extensions = realloc(exts, sizeof(*exts) * advertised_count);\n"
                "   physical_dev->extension_count = advertised_count;"
            )
            if old_pd_tail not in pdc:
                raise RuntimeError(f"Expected extensions realloc tail not found in {vkr_pd_c}")
            pdc = pd_hdr + pdc.replace(old_pd_tail, new_pd_tail, 1)
            vkr_pd_c.write_text(pdc, encoding="utf-8")
            print(f"[gpu-patch] {vkr_pd_c}: enabled Mesa 25.2 VK_KHR_external_memory_fd guest shim")


def main() -> int:
    if len(sys.argv) < 3:
        print(f"Usage: {sys.argv[0]} <angle|epoxy|virgl> <src_dir> [ios_min_version]", file=sys.stderr)
        return 2
    target = sys.argv[1]
    src_dir = Path(sys.argv[2])
    ios_min = sys.argv[3] if len(sys.argv) > 3 else "18.0"
    if not src_dir.is_dir():
        print(f"[gpu-patch] directory not found: {src_dir}", file=sys.stderr)
        return 1

    if target == "angle":
        patch_angle(src_dir, ios_min)
    elif target == "epoxy":
        patch_epoxy(src_dir)
    elif target == "virgl":
        patch_virgl(src_dir)
    else:
        print(f"[gpu-patch] unknown target: {target}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
