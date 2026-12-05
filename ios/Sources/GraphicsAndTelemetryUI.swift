// SPDX-License-Identifier: GPL-3.0-or-later
import SwiftUI
import UIKit

/// Unified semantic status tone used across all launcher readouts, pills, and indicators.
enum HengeStatusTone {
    case ready
    case active
    case warning
    case neutral

    var color: Color {
        switch self {
        case .ready: return .green
        case .active: return .blue
        case .warning: return .orange
        case .neutral: return .secondary
        }
    }
}

/// Visual stacked memory bar breaking down Guest RAM + JIT Pool + GPU VRAM Reserve + Free Margin
/// against the live iOS Jetsam ceiling (`os_proc_available_memory()`).
struct ActionIconBadge: View {
    let systemName: String
    let color: Color

    var body: some View {
        Image(systemName: systemName)
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(.white)
            .frame(width: 28, height: 28)
            .background(color.gradient, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
    }
}

/// Strictly non-interactive read-only metric row, visually distinct from interactive controls.
struct InfoMetricRow: View {
    let title: String
    let value: String
    var systemImage: String? = nil
    var monospaced: Bool = false
    var statusTone: HengeStatusTone = .neutral

    var body: some View {
        HStack(spacing: 10) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.system(size: 13))
                    .foregroundStyle(statusTone == .neutral ? AnyShapeStyle(.tertiary) : AnyShapeStyle(statusTone.color))
                    .frame(width: 20)
            }
            Text(title)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Spacer(minLength: 8)
            Text(value)
                .font(monospaced ? .caption.monospaced() : .subheadline)
                .foregroundStyle(statusTone.color)
                .multilineTextAlignment(.trailing)
                .lineLimit(2)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Muted non-interactive metadata pill for hero cards and headers.
struct InfoBadgePill: View {
    let text: String
    var systemImage: String? = nil
    var statusTone: HengeStatusTone = .neutral

    var body: some View {
        HStack(spacing: 4) {
            if let systemImage {
                Image(systemName: systemImage)
                    .font(.system(size: 10, weight: .semibold))
            }
            Text(text)
                .font(.caption2.weight(.medium))
                .lineLimit(1)
        }
        .foregroundStyle(statusTone.color)
        .padding(.horizontal, 7)
        .padding(.vertical, 4)
        .background(statusTone.color.opacity(0.13), in: Capsule())
    }
}

struct JetsamMemoryBreakdownBar: View {
    let guestRamMiB: Int
    let jitPoolMiB: Int
    let gpuBackendMode: Int
    let refreshToken: Int

    private var liveAvailMiB: Int {
        _ = refreshToken
        let bytes = henge_available_memory_bytes()
        if bytes > 0 {
            return Int(bytes / (1024 * 1024))
        }
        return 3350
    }

    private var isEntitled: Bool {
        _ = refreshToken
        return henge_is_entitled_high_memory()
    }

    private var isJitAlreadyAllocated: Bool {
        _ = refreshToken
        return henge_jit_current_pool(nil)
    }

    private var pendingJitMiB: Int {
        isJitAlreadyAllocated ? 0 : jitPoolMiB
    }

    private var gpuReserveMiB: Int {
        Int(henge_gpu_ram_reserve_mib(Int32(gpuBackendMode), henge_available_memory_bytes()))
    }

    private var ceilingMiB: Int {
        max(liveAvailMiB, guestRamMiB + pendingJitMiB + gpuReserveMiB)
    }

    private var freeMarginMiB: Int {
        max(0, liveAvailMiB - guestRamMiB - pendingJitMiB - gpuReserveMiB)
    }

    private var isOverBudget: Bool {
        (guestRamMiB + pendingJitMiB + gpuReserveMiB + 256) > liveAvailMiB
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label(
                    isEntitled ? "Entitled Jetsam Tier" : "Standard SideStore Ledger",
                    systemImage: isEntitled ? "memorychip.fill" : "memorychip"
                )
                .font(.caption.weight(.semibold))
                .foregroundStyle(isEntitled ? .green : .secondary)
                Spacer()
                Text("Avail ~\(liveAvailMiB) MiB")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
            }

            GeometryReader { geo in
                let w = max(geo.size.width, 1)
                let denom = Double(max(ceilingMiB, 1))
                let guestW = w * min(1.0, Double(guestRamMiB) / denom)
                let jitW = w * min(1.0, Double(pendingJitMiB) / denom)
                let gpuW = w * min(1.0, Double(gpuReserveMiB) / denom)

                HStack(spacing: 1) {
                    Rectangle()
                        .fill(isOverBudget ? Color.orange : Color.blue)
                        .frame(width: max(2, guestW))
                    if pendingJitMiB > 0 {
                        Rectangle()
                            .fill(Color.purple)
                            .frame(width: max(2, jitW))
                    }
                    if gpuReserveMiB > 0 {
                        Rectangle()
                            .fill(Color.teal)
                            .frame(width: max(2, gpuW))
                    }
                    Rectangle()
                        .fill(Color.green.opacity(0.28))
                }
                .clipShape(RoundedRectangle(cornerRadius: 5))
            }
            .frame(height: 12)

            HStack(spacing: 10) {
                legendDot(color: isOverBudget ? .orange : .blue, text: "Guest \(guestRamMiB)M")
                legendDot(color: .purple, text: isJitAlreadyAllocated ? "JIT Live" : "JIT \(jitPoolMiB)M")
                if gpuReserveMiB > 0 {
                    legendDot(color: .teal, text: "GPU \(gpuReserveMiB)M")
                }
                Spacer()
                Text("Free \(freeMarginMiB)M")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(isOverBudget ? .orange : .green)
            }

            if !isEntitled {
                Text("Tip: Free SideStore installs cap RAM at ~3.35 GiB. Enabling increased-memory-limit (GetMoreRam / paid Dev ID) unlocks ~5+ GiB for 3D VirGL desktops.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 4)
    }

    private func legendDot(color: Color, text: String) -> some View {
        HStack(spacing: 4) {
            Circle().fill(color).frame(width: 7, height: 7)
            Text(text)
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
        }
    }
}

/// Reusable inline Graphics & Display configuration sections (embedded in the Hardware tab
/// or wrapped inside a modal sheet).
struct GraphicsDisplayConfigSections: View {
    let vmName: String
    let distroTag: String
    @Binding var gpuBackend: GpuDisplayBackend
    @Binding var vulkanIcdPref: Int
    @Binding var vramCapMiB: Int
    @Binding var refreshRateHz: Int
    @Binding var dualScanoutEnabled: Bool
    @ObservedObject var externalDisplay: ExternalDisplayManager
    @Binding var oledAutoDimSeconds: Int

    @State private var shaderCacheBytes: UInt64 = HengeVMBridge.shared.shaderCacheSizeBytes()
    @State private var cacheClearedNotice: Bool = false

    private let vramOptions: [(mib: Int, label: String)] = [
        (0, "Auto (Jetsam-Aware)"),
        (256, "256 MiB (Standard Ledger)"),
        (512, "512 MiB (Entitled 8 GB)"),
        (1024, "1,024 MiB (12–16 GB)")
    ]

    private let refreshOptions: [(hz: Int, label: String)] = [
        (30, "30 Hz (Battery / Thermal Saver)"),
        (60, "60 Hz (Recommended)"),
        (120, "120 Hz (ProMotion Opt-In)")
    ]

    var body: some View {
        Group {
            Section {
                ForEach(GpuDisplayBackend.allCases) { backend in
                    let isSelected = (gpuBackend == backend)
                    Button {
                        gpuBackend = backend
                    } label: {
                        HStack(spacing: 12) {
                            ActionIconBadge(
                                systemName: icon(for: backend),
                                color: isSelected ? .blue : .gray
                            )
                            VStack(alignment: .leading, spacing: 2) {
                                Text(backend.rawValue)
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(.primary)
                                Text(subtitle(for: backend))
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                                .font(.title3)
                                .foregroundStyle(isSelected ? Color.blue : Color.secondary.opacity(0.35))
                        }
                        .padding(.vertical, 2)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                if distroTag == "ubuntu" && gpuBackend != .gop2D {
                    Label(
                        "Ubuntu Cloud omits virtio-gpu.ko by default. Run Guest Tools install.sh inside Ubuntu before using VirtIO-GPU KMS/3D.",
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .font(.caption2)
                    .foregroundStyle(.orange)
                }
            } header: {
                Text("Display Adapter")
            } footer: {
                Text("Applies to \(vmName). Choose Hybrid 3D for desktops, Vulkan 1.4, and Mesa Zink (DRI3); Venus-only skips ANGLE/VirGL for headless compute.")
            }

            Section("GPU Budget & Refresh Rate") {
                if gpuBackend == .hybrid3D || gpuBackend == .venusVulkan {
                    Picker("Vulkan Driver (Venus)", selection: $vulkanIcdPref) {
                        ForEach(VulkanIcdPreference.allCases) { opt in
                            Text(opt.label).tag(opt.rawValue)
                        }
                    }
                    Text(vulkanIcdStatusCaption)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Picker("VRAM Ceiling", selection: $vramCapMiB) {
                    ForEach(vramOptions, id: \.mib) { opt in
                        Text(opt.label).tag(opt.mib)
                    }
                }
                Picker("Target Refresh Rate", selection: $refreshRateHz) {
                    ForEach(refreshOptions, id: \.hz) { opt in
                        Text(opt.label).tag(opt.hz)
                    }
                }
                if refreshRateHz >= 120 {
                    Text("ProMotion 120 Hz writes 120 Hz into the guest EDID; thermal throttling automatically steps down to 40/30 Hz under sustained load.")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }

            Section("External Display & OLED Protection") {
                InfoMetricRow(
                    title: "Monitor Status",
                    value: externalDisplay.statusLabel,
                    systemImage: "display",
                    statusTone: externalDisplay.isExternalDisplayConnected ? .ready : .neutral
                )
                Picker("External Resolution", selection: $externalDisplay.resolutionPreset) {
                    ForEach(ExternalDisplayResolutionPreset.allCases) { preset in
                        Text(preset.label).tag(preset)
                    }
                }
                Toggle("Advertise Dual Scanout (Extended Mode)", isOn: $dualScanoutEnabled)
                Picker("OLED Screen Saver Auto-Dim", selection: $oledAutoDimSeconds) {
                    ForEach(OLEDAutoDimOption.allCases) { opt in
                        Text(opt.label).tag(opt.rawValue)
                    }
                }
            }

            Section("Metal Shader Cache") {
                InfoMetricRow(
                    title: "Cached Shaders",
                    value: formattedBytes(shaderCacheBytes),
                    systemImage: "sparkles",
                    monospaced: true
                )
                Button(role: .destructive) {
                    _ = HengeVMBridge.shared.clearShaderCache()
                    shaderCacheBytes = HengeVMBridge.shared.shaderCacheSizeBytes()
                    cacheClearedNotice = true
                } label: {
                    HStack(spacing: 12) {
                        ActionIconBadge(
                            systemName: cacheClearedNotice ? "checkmark" : "trash.fill",
                            color: cacheClearedNotice ? .green : .red
                        )
                        Text(cacheClearedNotice ? "Shader Cache Cleared" : "Clear Metal Shader Cache")
                            .font(.subheadline.weight(.medium))
                    }
                }
            }
        }
        .onAppear {
            shaderCacheBytes = HengeVMBridge.shared.shaderCacheSizeBytes()
            cacheClearedNotice = false
        }
    }

    private func icon(for backend: GpuDisplayBackend) -> String {
        switch backend {
        case .gop2D: return "rectangle.on.rectangle"
        case .virtioGpu2D: return "display"
        case .virgl3D: return "cube.transparent.fill"
        case .hybrid3D: return "square.stack.3d.up.fill"
        case .venusVulkan: return "flame.fill"
        }
    }

    private func subtitle(for backend: GpuDisplayBackend) -> String {
        switch backend {
        case .gop2D:
            return "Universal UEFI simpledrm/efifb · Lowest RAM overhead"
        case .virtioGpu2D:
            return "Dirty-rect Metal uploads + hardware cursor · Dynamic EDID"
        case .virgl3D:
            return henge_virtio_gpu_has_virglrenderer()
                ? "Async VirGL 3D (ANGLE Metal + IOSurface) · GLES 3.0 Wayland"
                : "VirGL 3D staged · Falls back seamlessly to Enhanced 2D KMS"
        case .hybrid3D:
            return henge_venus_has_vulkan_runtime()
                ? "Recommended · VirGL Desktop + Venus Vulkan 1.4 & Zink (\(HengeVMBridge.shared.activeVulkanIcdName))"
                : "Dual-context VirGL + Venus 1.2 staged · Bundle MoltenVK.framework"
        case .venusVulkan:
            return henge_venus_has_vulkan_runtime()
                ? "Venus-only Vulkan 1.4 & Compute (\(HengeVMBridge.shared.activeVulkanIcdName)) · No VirGL/DRI3"
                : "Venus Vulkan staged · Skips ANGLE on memory-tight VMs"
        }
    }

    private var vulkanIcdStatusCaption: String {
        let bridge = HengeVMBridge.shared
        let active = bridge.activeVulkanIcdName
        if !bridge.isHostKosmicKrispCapable {
            return "Active ICD: \(active) · KosmicKrisp requires iOS 26+ (Apple7+ Metal 4)"
        }
        if !bridge.isKosmicKrispStaged {
            return "Active ICD: \(active) · iOS 26+ Metal 4 ready (KosmicKrisp.framework not bundled in this build)"
        }
        return "Active ICD: \(active) · MoltenVK (Metal 3) & KosmicKrisp (Metal 4) both available"
    }

    private func formattedBytes(_ bytes: UInt64) -> String {
        if bytes < 1024 { return "\(bytes) B" }
        if bytes < 1024 * 1024 { return String(format: "%.1f KiB", Double(bytes) / 1024.0) }
        return String(format: "%.2f MiB", Double(bytes) / (1024.0 * 1024.0))
    }
}

/// Dedicated per-VM Graphics & Display sheet for HengeLinux v0.4.1.
struct GraphicsDisplayConfigSheet: View {
    let vmName: String
    let distroTag: String
    @Binding var gpuBackend: GpuDisplayBackend
    @Binding var vulkanIcdPref: Int
    @Binding var vramCapMiB: Int
    @Binding var refreshRateHz: Int
    @Binding var dualScanoutEnabled: Bool
    @ObservedObject var externalDisplay: ExternalDisplayManager
    @Binding var oledAutoDimSeconds: Int
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                GraphicsDisplayConfigSections(
                    vmName: vmName,
                    distroTag: distroTag,
                    gpuBackend: $gpuBackend,
                    vulkanIcdPref: $vulkanIcdPref,
                    vramCapMiB: $vramCapMiB,
                    refreshRateHz: $refreshRateHz,
                    dualScanoutEnabled: $dualScanoutEnabled,
                    externalDisplay: externalDisplay,
                    oledAutoDimSeconds: $oledAutoDimSeconds
                )
            }
            .navigationTitle("Graphics & Display")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }
}

/// Auto-recovery banner surfaced when the 3D crash sentinel detects a prior startup crash
/// and automatically falls back the VM to Enhanced 2D VirtIO-GPU KMS.
struct GpuRecoveryDiagnosticBanner: View {
    let vmName: String
    let onRetry3D: () -> Void
    let onViewLogs: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(.orange)
                Text("3D Graphics Auto-Recovery")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                Button {
                    onDismiss()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }
            Text("\(vmName) terminated unexpectedly during 3D VirGL initialization and was safely switched to Enhanced 2D VirtIO-GPU KMS.")
                .font(.caption)
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("View Boot Logs") {
                    onViewLogs()
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                Button("Retry VirGL 3D") {
                    onRetry3D()
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.mini)
            }
        }
        .padding(.vertical, 4)
    }
}

/// Compact opt-in Live Performance HUD Pill overlaid on the active VM session canvas.
/// Reads lock-free C atomics (`henge_gpu_telemetry_get_snapshot`) with zero vCPU lock contention.
struct LivePerformanceHUDPill: View {
    let onRequestScreenSaver: () -> Void

    @State private var snap = HengeGpuTelemetrySnapshot()
    @State private var lastObservedFrames: UInt64 = 0
    @State private var idleTickCount: Int = 0
    private let timer = Timer.publish(every: 0.5, on: .main, in: .common).autoconnect()

    private var fpsText: String {
        let effectiveTenths: UInt32 = (idleTickCount >= 2) ? 0 : snap.fps_tenths
        return String(format: "%.0f FPS", Double(effectiveTenths) / 10.0)
    }

    private var backendLabel: String {
        switch snap.active_backend {
        case 1:
            return HengeVMBridge.shared.isVirgl3DActive ? "VirGL 3D" : "2D KMS"
        case 2:
            return "2D KMS"
        case 3:
            if HengeVMBridge.shared.isVenusVulkanActive {
                return (HengeVMBridge.shared.activeVulkanIcdName == "KosmicKrisp") ? "Hybrid KK" : "Hybrid VK"
            }
            return HengeVMBridge.shared.isVirgl3DActive ? "VirGL 3D" : "2D KMS"
        case 4:
            if HengeVMBridge.shared.isVenusVulkanActive {
                return (HengeVMBridge.shared.activeVulkanIcdName == "KosmicKrisp") ? "Venus KK" : "Venus VK"
            }
            return "2D KMS"
        default:
            return "2D GOP"
        }
    }

    private var vramMiBText: String {
        let bytes = max(snap.metal_allocated_bytes, snap.vram_tracked_bytes)
        let mib = Double(bytes) / (1024.0 * 1024.0)
        return String(format: "%.0fM", mib)
    }

    private var thermalColor: Color {
        switch snap.thermal_state {
        case UInt32(HENGE_THERMAL_SERIOUS.rawValue): return .orange
        case UInt32(HENGE_THERMAL_CRITICAL.rawValue): return .red
        default: return .green
        }
    }

    private var thermalLabel: String {
        switch snap.thermal_state {
        case UInt32(HENGE_THERMAL_SERIOUS.rawValue): return "Warm (\(snap.effective_refresh_hz)Hz)"
        case UInt32(HENGE_THERMAL_CRITICAL.rawValue): return "Hot (\(snap.effective_refresh_hz)Hz)"
        default: return "\(snap.effective_refresh_hz)Hz"
        }
    }

    var body: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(thermalColor)
                .frame(width: 7, height: 7)
            Text(backendLabel)
                .font(.caption2.weight(.semibold))
            Text(fpsText)
                .font(.caption2.monospacedDigit())
            Text("GPU \(vramMiBText)")
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
            Text(thermalLabel)
                .font(.caption2.monospacedDigit())
                .foregroundStyle(thermalColor)

            if snap.thermal_state >= UInt32(HENGE_THERMAL_CRITICAL.rawValue) {
                Button {
                    onRequestScreenSaver()
                } label: {
                    Image(systemName: "moon.stars.fill")
                        .font(.caption2)
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .tint(.red)
                .accessibilityLabel("Enable OLED Screen Saver to cool device")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(.ultraThinMaterial, in: Capsule())
        .overlay(
            Capsule()
                .strokeBorder(thermalColor.opacity(0.45), lineWidth: 0.75)
        )
        .onAppear {
            henge_gpu_telemetry_get_snapshot(&snap)
            lastObservedFrames = snap.total_frames_presented
            idleTickCount = 0
        }
        .onReceive(timer) { _ in
            henge_gpu_telemetry_get_snapshot(&snap)
            if snap.total_frames_presented == lastObservedFrames {
                idleTickCount = min(idleTickCount + 1, 10)
            } else {
                lastObservedFrames = snap.total_frames_presented
                idleTickCount = 0
            }
        }
    }
}
