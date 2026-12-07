// SPDX-License-Identifier: GPL-3.0-or-later
import Darwin
import Foundation

enum JitActivationState: Equatable {
    case idle
    case requestingExtension
    case blessed(poolMiB: Int, ledgerExempt: Bool)
    case fallbackUntethered(reason: String)
}

enum GpuDisplayBackend: String, CaseIterable, Identifiable {
    case gop2D = "2D UEFI GOP (Metal)"
    case virtioGpu2D = "2D VirtIO-GPU KMS (EDID + Metal)"
    case virgl3D = "3D VirtIO-GPU VirGL (ANGLE Metal)"
    case hybrid3D = "Hybrid 3D (VirGL ES 3.0 + Venus Vulkan)"
    case venusVulkan = "Venus Vulkan 1.4 (Compute / No VirGL)"

    var id: String { rawValue }

    var modeCode: Int32 {
        switch self {
        case .gop2D: return 0
        case .virgl3D: return 1
        case .virtioGpu2D: return 2
        case .hybrid3D: return 3
        case .venusVulkan: return 4
        }
    }

    static func from(modeCode: Int) -> GpuDisplayBackend {
        switch modeCode {
        case 1: return .virgl3D
        case 2: return .virtioGpu2D
        case 3: return .hybrid3D
        case 4: return .venusVulkan
        default: return .gop2D
        }
    }
}

enum VulkanIcdPreference: Int, CaseIterable, Identifiable {
    case auto = 0
    case moltenVK = 1
    case kosmicKrisp = 2

    var id: Int { rawValue }

    var label: String {
        switch self {
        case .auto: return "Auto (Recommended)"
        case .moltenVK: return "MoltenVK (Metal 3)"
        case .kosmicKrisp: return "KosmicKrisp (Metal 4 · iOS 26+)"
        }
    }
}

enum JitStrategyOverride: Int, CaseIterable, Identifiable {
    case auto = 0
    case classic = 1
    case txmBroker = 2

    var id: Int { rawValue }

    var label: String {
        switch self {
        case .auto: return "Auto (Recommended)"
        case .classic: return "Classic Dual-Map (iOS 18)"
        case .txmBroker: return "TXM Broker (iOS 26+)"
        }
    }

    var cPolicy: HengeJitPolicy {
        switch self {
        case .auto: return HENGE_JIT_POLICY_AUTO
        case .classic: return HENGE_JIT_POLICY_FORCE_CLASSIC
        case .txmBroker: return HENGE_JIT_POLICY_FORCE_TXM
        }
    }
}

private struct PoolAcquireProbeResult: Sendable {
    let acquired: Bool
    let poolMiB: Int
    let ledgerExempt: Bool
    let status: String
}

private struct ExtensionInvocationResult: @unchecked Sendable {
    let response: [String: Any]?
    let errorMessage: String?
}

private struct SendablePayload: @unchecked Sendable {
    let dict: [String: Any]
}

private enum SessionRaceOutcome: @unchecked Sendable {
    case acquire(PoolAcquireProbeResult)
    case ext(ExtensionInvocationResult)
}

struct ContainerFileEntry: Identifiable, Hashable, Sendable {
    let id: String
    let relativePath: String
    let fileName: String
    let sizeText: String
    let isDeletable: Bool
}

/// Manages in-app TXM JIT activation (`brk #0xf00d` + `0x69` page blessing),
/// App Group pairing record synchronization (`group.io.hengelinux.shared`),
/// and `HengeLinuxJITExtension` XPC handshake.
@MainActor
final class SelfDebugJITClient: ObservableObject {
    @Published private(set) var state: JitActivationState = .idle
    @Published var gpuBackend: GpuDisplayBackend = .gop2D
    @Published var jitStrategy: JitStrategyOverride = .auto {
        didSet {
            UserDefaults.standard.set(jitStrategy.rawValue, forKey: Self.jitStrategyDefaultsKey)
            henge_jit_set_policy(jitStrategy.cPolicy)
        }
    }
    @Published private(set) var extensionDiagnostic: String?
    @Published private(set) var hasPairingFile: Bool = false
    @Published private(set) var isPairingFileValid: Bool = false
    @Published private(set) var pairingStatusText: String = "Missing (Optional)"
    @Published private(set) var diskStatusText: String = "Missing (Import archlinux.hvsparse)"
    @Published private(set) var uefiStatusText: String = "Missing (Import code.fd & vars.fd)"
    @Published private(set) var containerFiles: [ContainerFileEntry] = []

    private var activeProbeTask: Task<Void, Never>?
    private var activePrepareTask: Task<Void, Never>?

    static let jitStrategyDefaultsKey: String = "jitStrategyOverride"
    nonisolated static let jitSelftestInProgressKey: String = "jitSelftestInProgress"
    static let defaultJitPoolMiB: Int = 384
    static let defaultAppGroupIdentifier: String = "group.io.hengelinux.shared"
    static let defaultExtensionIdentifier: String = "io.hengelinux.app.jit-extension"

    static var isRunningInLiveContainer: Bool {
        getenv("LC_HOME_PATH") != nil
    }

    static var recommendedJitPoolMiB: Int {
        max(192, Int(henge_recommended_jit_pool_bytes() / (1024 * 1024)))
    }

    static var activeJitModeLabel: String {
        let major = henge_ios_major_version()
        let mode = henge_jit_detect_mode()
        if mode == HENGE_JIT_MODE_TXM_BROKER {
            return "TXM Broker (iOS \(major))"
        }
        return "Classic Dual-Map (iOS \(major))"
    }

    static var stikDebugEnableURL: URL? {
        guard let bundleID = Bundle.main.bundleIdentifier, !bundleID.isEmpty else {
            return nil
        }
        var components = URLComponents()
        components.scheme = "stikdebug"
        components.host = "enable-jit"
        var items = [
            URLQueryItem(name: "bundle-id", value: bundleID),
            URLQueryItem(name: "pid", value: "\(getpid())")
        ]
        if henge_jit_detect_mode() == HENGE_JIT_MODE_TXM_BROKER {
            items.append(URLQueryItem(name: "script-name", value: "universal.js"))
        }
        components.queryItems = items
        return components.url
    }

    /// Resolves the embedded `.appex` bundle identifier dynamically so SideStore / AltStore
    /// free-account bundle ID rewrites (e.g. `io.hengelinux.app.<TEAMID>.jit-extension`) work.
    static var resolvedExtensionIdentifier: String {
        if let plugInsURL = Bundle.main.builtInPlugInsURL {
            let appexURL = plugInsURL.appendingPathComponent("HengeLinuxJITExtension.appex")
            if let appexID = Bundle(url: appexURL)?.bundleIdentifier, !appexID.isEmpty {
                return appexID
            }
        }
        if let hostID = Bundle.main.bundleIdentifier, !hostID.isEmpty {
            return "\(hostID).jit-extension"
        }
        return defaultExtensionIdentifier
    }

    static var resolvedAppGroupIdentifier: String {
        let fm = FileManager.default
        if fm.containerURL(forSecurityApplicationGroupIdentifier: defaultAppGroupIdentifier) != nil {
            return defaultAppGroupIdentifier
        }
        if let hostID = Bundle.main.bundleIdentifier, !hostID.isEmpty {
            let rewrittenGroup = "group.\(hostID)"
            if fm.containerURL(forSecurityApplicationGroupIdentifier: rewrittenGroup) != nil {
                return rewrittenGroup
            }
        }
        return defaultAppGroupIdentifier
    }

    init() {
        let defaults = UserDefaults.standard
        let savedRaw = defaults.integer(forKey: Self.jitStrategyDefaultsKey)
        var savedStrategy = JitStrategyOverride(rawValue: savedRaw) ?? .auto
        var crashedPreviousSelftest = false
        if defaults.bool(forKey: Self.jitSelftestInProgressKey) {
            defaults.set(false, forKey: Self.jitSelftestInProgressKey)
            if savedStrategy == .auto && henge_ios_major_version() >= 26 {
                savedStrategy = .txmBroker
                defaults.set(savedStrategy.rawValue, forKey: Self.jitStrategyDefaultsKey)
                crashedPreviousSelftest = true
            }
        }
        self.jitStrategy = savedStrategy
        henge_jit_set_policy(savedStrategy.cPolicy)
        henge_jit_install_trap_guard()
        if crashedPreviousSelftest {
            extensionDiagnostic = "Previous JIT selftest terminated unexpectedly; auto-escalated to TXM Broker mode."
        }
        bootstrapSandboxFolders()
        syncPairingRecordToAppGroup()
        refreshFileStatus()
    }

    var documentsDirectoryURL: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory())
    }

    var machineDirectoryURL: URL {
        documentsDirectoryURL
            .appendingPathComponent("Machines", isDirectory: true)
            .appendingPathComponent("ArchLinux", isDirectory: true)
    }

    var sharedDirectoryURL: URL {
        documentsDirectoryURL.appendingPathComponent("Shared", isDirectory: true)
    }

    var pairingFileURL: URL {
        documentsDirectoryURL.appendingPathComponent("pairing.plist")
    }

    var appGroupPairingFileURL: URL? {
        FileManager.default
            .containerURL(forSecurityApplicationGroupIdentifier: Self.resolvedAppGroupIdentifier)?
            .appendingPathComponent("pairing.plist")
    }

    /// Creates `Documents/Machines/ArchLinux/` and `Documents/Shared/` and seeds a non-hidden
    /// guide file in `Documents/` on first launch so iOS `Files.app` immediately displays the
    /// `On My iPhone -> HengeLinux` folder before any manual import.
    func bootstrapSandboxFolders() {
        let fm = FileManager.default
        let docs = documentsDirectoryURL
        let machineDir = machineDirectoryURL
        let sharedDir = sharedDirectoryURL

        try? fm.createDirectory(at: machineDir, withIntermediateDirectories: true, attributes: nil)
        try? fm.createDirectory(at: sharedDir, withIntermediateDirectories: true, attributes: nil)

        let rootReadme = docs.appendingPathComponent("README-HengeLinux.txt")
        if !fm.fileExists(atPath: rootReadme.path) {
            let text = """
            henge-linux iOS Sandbox Container
            =================================

            1. Guest Disk & UEFI Firmware (`Machines/<VM>/` & `Firmware/`):
               - Use the "Machines" tab -> "Download Distros & Firmware" or the "Images & Disks" tab ->
                 "Import Disk, ISO, or Firmware" to add `.hvsparse`, `.qcow2`, `.img`, `.iso`, `code.fd`, and `vars.fd`.

            2. JIT Acceleration (iOS 18.0 - 27+ via StikDebug + LocalDevVPN):
               - Enable LocalDevVPN and tap "Enable JIT via StikDebug" in the "Machines" tab.
               - Optional: import `pairing.plist` (or `.mobiledevicepairing`) into `Documents/pairing.plist`.

            3. Hardware, VirGL 3D & Desktop Quick-Start:
               - Configure CPU/RAM, VirGL 3D / 2D VirtIO-GPU KMS, VRAM ceiling, and refresh rate in the "Hardware" tab.
               - Inside Linux, install optional guest tools + desktop via:
                 curl -fsSL http://10.0.2.4/.henge/guest-tools/install.sh | sudo sh
                 sudo henge-install-desktop --wayland   (or --x11)

            4. Host <-> Guest WebDAV Shared Folder (`Shared/`):
               Mount inside Linux via:
               rclone mount :webdav: /mnt/ios-share --webdav-url http://10.0.2.4/ --webdav-vendor other --daemon
            """
            try? text.write(to: rootReadme, atomically: true, encoding: .utf8)
        }

        let machineReadme = machineDir.appendingPathComponent("README-ArchLinux.txt")
        if !fm.fileExists(atPath: machineReadme.path) {
            let text = """
            Place your Arch Linux AArch64 VM files in this directory:
            - archlinux.hvsparse (packed sparse NVMe image; unpacked automatically to archlinux.img)
            - code.fd (64 MiB EDK2 UEFI firmware code)
            - vars.fd (64 MiB EDK2 UEFI NVRAM variables)

            Tip: Inside the booted Arch Linux console, run `henge-install-desktop` to set up LXQt + SDDM on VT2.
            """
            try? text.write(to: machineReadme, atomically: true, encoding: .utf8)
        }
    }

    /// Refreshes reactive `@Published` file status properties for the SwiftUI launcher.
    func refreshFileStatus() {
        let fm = FileManager.default
        let localExists = fm.fileExists(atPath: pairingFileURL.path)
        let groupExists = appGroupPairingFileURL.map { fm.fileExists(atPath: $0.path) } ?? false
        hasPairingFile = localExists || groupExists

        if hasPairingFile {
            let activeURL = localExists ? pairingFileURL : (appGroupPairingFileURL ?? pairingFileURL)
            if Self.isValidPropertyListDictionary(at: activeURL) {
                isPairingFileValid = true
                pairingStatusText = groupExists
                    ? "pairing.plist (Valid · App Group Synced)"
                    : "pairing.plist (Valid · Local Container)"
            } else {
                isPairingFileValid = false
                pairingStatusText = "pairing.plist (Present)"
            }
        } else {
            isPairingFileValid = false
            pairingStatusText = "Missing (Optional · Tap Import)"
        }

        let sparseURL = machineDirectoryURL.appendingPathComponent("archlinux.hvsparse")
        let rawURL = machineDirectoryURL.appendingPathComponent("archlinux.img")
        if fm.fileExists(atPath: sparseURL.path) {
            let sizeStr = Self.formattedFileSize(at: sparseURL)
            diskStatusText = "archlinux.hvsparse (Ready\(sizeStr))"
        } else if fm.fileExists(atPath: rawURL.path) {
            let sizeStr = Self.formattedFileSize(at: rawURL)
            diskStatusText = "archlinux.img (Ready\(sizeStr))"
        } else {
            diskStatusText = "Missing (Import archlinux.hvsparse)"
        }

        let codeExists = fm.fileExists(atPath: machineDirectoryURL.appendingPathComponent("code.fd").path)
        let varsExists = fm.fileExists(atPath: machineDirectoryURL.appendingPathComponent("vars.fd").path)
        switch (codeExists, varsExists) {
        case (true, true):
            uefiStatusText = "code.fd + vars.fd (Ready)"
        case (true, false):
            uefiStatusText = "code.fd present (Need vars.fd)"
        case (false, true):
            uefiStatusText = "vars.fd present (Need code.fd)"
        case (false, false):
            uefiStatusText = "Missing (Import code.fd & vars.fd)"
        }

        containerFiles = Self.scanContainerFiles(docsURL: documentsDirectoryURL)
    }

    func deleteContainerFile(_ entry: ContainerFileEntry) throws {
        guard entry.isDeletable, !entry.relativePath.isEmpty, !entry.relativePath.contains("..") else {
            return
        }
        let fm = FileManager.default
        let targetURL = documentsDirectoryURL.appendingPathComponent(entry.relativePath)
        if fm.fileExists(atPath: targetURL.path) {
            try fm.removeItem(at: targetURL)
        }
        if entry.relativePath == "pairing.plist",
           let sharedURL = appGroupPairingFileURL,
           fm.fileExists(atPath: sharedURL.path) {
            try? fm.removeItem(at: sharedURL)
        }
        refreshFileStatus()
    }

    private static func scanContainerFiles(docsURL: URL) -> [ContainerFileEntry] {
        let fm = FileManager.default
        let seededNames: Set<String> = ["README-HengeLinux.txt", "README-ArchLinux.txt", "vm.json"]
        var scanRoots: [(dir: URL, prefix: String)] = [
            (docsURL, ""),
            (docsURL.appendingPathComponent("Firmware", isDirectory: true), "Firmware/"),
            (docsURL.appendingPathComponent("Shared", isDirectory: true), "Shared/"),
        ]
        let machinesRoot = docsURL.appendingPathComponent("Machines", isDirectory: true)
        if let machineDirs = try? fm.contentsOfDirectory(
            at: machinesRoot,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) {
            let sortedDirs = machineDirs.sorted {
                $0.lastPathComponent.localizedCaseInsensitiveCompare($1.lastPathComponent) == .orderedAscending
            }
            for dir in sortedDirs {
                if (try? dir.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true {
                    scanRoots.append((dir, "Machines/\(dir.lastPathComponent)/"))
                }
            }
        }

        var results: [ContainerFileEntry] = []
        for (dirURL, prefix) in scanRoots {
            guard let items = try? fm.contentsOfDirectory(
                at: dirURL,
                includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
                options: [.skipsHiddenFiles]
            ) else {
                continue
            }
            let sorted = items.sorted {
                $0.lastPathComponent.localizedCaseInsensitiveCompare($1.lastPathComponent) == .orderedAscending
            }
            for itemURL in sorted {
                let values = try? itemURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
                guard values?.isRegularFile == true else {
                    continue
                }
                let name = itemURL.lastPathComponent
                let relPath = "\(prefix)\(name)"
                let byteCount = UInt64(max(0, values?.fileSize ?? 0))
                results.append(
                    ContainerFileEntry(
                        id: relPath,
                        relativePath: relPath,
                        fileName: name,
                        sizeText: formatByteCount(byteCount),
                        isDeletable: !seededNames.contains(name)
                    )
                )
            }
        }
        return results
    }

    private static func formatByteCount(_ bytes: UInt64) -> String {
        if bytes < 1024 {
            return "\(bytes) B"
        }
        let kib = Double(bytes) / 1024.0
        if kib < 1024.0 {
            return String(format: "%.1f KiB", kib)
        }
        let mib = kib / 1024.0
        if mib < 1024.0 {
            return String(format: "%.1f MiB", mib)
        }
        return String(format: "%.2f GiB", mib / 1024.0)
    }

    private static func isValidPropertyListDictionary(at url: URL) -> Bool {
        guard let data = try? Data(contentsOf: url), !data.isEmpty else {
            return false
        }
        guard let plist = try? PropertyListSerialization.propertyList(from: data, options: [], format: nil),
              let dict = plist as? [String: Any],
              !dict.isEmpty else {
            return false
        }
        return true
    }

    private static func formattedFileSize(at url: URL) -> String {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
              let bytes = (attrs[.size] as? NSNumber)?.uint64Value,
              bytes > 0 else {
            return ""
        }
        let mib = Double(bytes) / (1024.0 * 1024.0)
        if mib >= 1024.0 {
            return String(format: " · %.2f GiB", mib / 1024.0)
        }
        return String(format: " · %.0f MiB", max(mib, 1.0))
    }

    /// Imports one or more security-scoped URLs selected from the iOS File Browser or Share Sheet.
    @discardableResult
    func importFiles(from urls: [URL], forceAsPairingPlist: Bool = false) throws -> String {
        bootstrapSandboxFolders()
        let fm = FileManager.default
        var importedNames: [String] = []

        for url in urls {
            let scoped = url.startAccessingSecurityScopedResource()
            defer {
                if scoped {
                    url.stopAccessingSecurityScopedResource()
                }
            }

            let rawName = url.lastPathComponent
            let lowerName = rawName.lowercased()
            let isPairingCandidate = forceAsPairingPlist
                || lowerName.hasSuffix(".plist")
                || lowerName.hasSuffix(".mobiledevicepairing")

            if isPairingCandidate {
                let data = try Data(contentsOf: url)
                guard let plist = try? PropertyListSerialization.propertyList(from: data, options: [], format: nil),
                      let dict = plist as? [String: Any],
                      !dict.isEmpty else {
                    throw NSError(
                        domain: "io.hengelinux.import",
                        code: 3001,
                        userInfo: [NSLocalizedDescriptionKey: "'\(rawName)' is not a valid Apple lockdown property list (.plist / .mobiledevicepairing)."]
                    )
                }
                try data.write(to: pairingFileURL, options: .atomic)
                _ = syncPairingRecordToAppGroup()
                importedNames.append("pairing.plist")
                continue
            }

            let targetURL: URL
            if lowerName.hasSuffix(".hvsparse") {
                targetURL = machineDirectoryURL.appendingPathComponent("archlinux.hvsparse")
                let staleRawURL = machineDirectoryURL.appendingPathComponent("archlinux.img")
                if fm.fileExists(atPath: staleRawURL.path) {
                    try? fm.removeItem(at: staleRawURL)
                }
            } else if lowerName.hasSuffix(".img") || lowerName.hasSuffix(".raw") {
                targetURL = machineDirectoryURL.appendingPathComponent("archlinux.img")
            } else if lowerName.hasSuffix(".fd") {
                if lowerName.contains("vars") {
                    targetURL = machineDirectoryURL.appendingPathComponent("vars.fd")
                } else if lowerName.contains("code") || lowerName.contains("efi") {
                    targetURL = machineDirectoryURL.appendingPathComponent("code.fd")
                } else {
                    targetURL = machineDirectoryURL.appendingPathComponent(rawName)
                }
            } else if Self.isValidPropertyListDictionary(at: url) {
                let data = try Data(contentsOf: url)
                try data.write(to: pairingFileURL, options: .atomic)
                _ = syncPairingRecordToAppGroup()
                importedNames.append("pairing.plist")
                continue
            } else {
                targetURL = machineDirectoryURL.appendingPathComponent(rawName)
            }

            if fm.fileExists(atPath: targetURL.path) {
                try fm.removeItem(at: targetURL)
            }
            try fm.copyItem(at: url, to: targetURL)
            importedNames.append(targetURL.lastPathComponent)
        }

        refreshFileStatus()
        guard !importedNames.isEmpty else {
            return "No files were selected for import."
        }
        return "Imported \(importedNames.joined(separator: ", ")) into HengeLinux container."
    }

    /// Mirrors `Documents/pairing.plist` into the App Group container so
    /// `HengeLinuxJITExtension` can read it directly without large XPC payloads.
    @discardableResult
    func syncPairingRecordToAppGroup() -> Bool {
        let fm = FileManager.default
        defer { refreshFileStatus() }
        guard fm.fileExists(atPath: pairingFileURL.path),
              let sharedURL = appGroupPairingFileURL else {
            return false
        }
        do {
            let srcData = try Data(contentsOf: pairingFileURL)
            if let existing = try? Data(contentsOf: sharedURL), existing == srcData {
                return true
            }
            try srcData.write(to: sharedURL, options: .atomic)
            return true
        } catch {
            return false
        }
    }

    /// Eagerly blesses the process-lifetime JIT pool when StikDebug / LLDB (`P_TRACED`) or
    /// iOS 18 classic `CS_DEBUGGED` is already attached, avoiding debugger timeouts during
    /// first-boot disk unpacking. Silent no-op when no debugger is attached.
    func probeIfDebuggerAttached() async {
        if let existingProbe = activeProbeTask {
            await existingProbe.value
            return
        }
        if activePrepareTask != nil {
            return
        }
        switch state {
        case .blessed, .requestingExtension:
            return
        case .idle, .fallbackUntethered:
            break
        }
        let mode = henge_jit_detect_mode()
        let readyToAcquire = henge_txm_is_ptraced() ||
            (mode == HENGE_JIT_MODE_CLASSIC && henge_txm_is_cs_debugged())
        guard readyToAcquire else { return }

        let task = Task { @MainActor [weak self] in
            guard let self else { return }
            let previousState = self.state
            self.state = .requestingExtension
            let poolBytes = Self.recommendedJitPoolMiB * 1024 * 1024
            let fastProbe = await Self.probeAcquirePool(poolBytes: poolBytes, maxAttempts: 1, intervalNs: 0)
            if fastProbe.acquired {
                self.extensionDiagnostic = nil
                self.state = .blessed(poolMiB: fastProbe.poolMiB, ledgerExempt: fastProbe.ledgerExempt)
            } else {
                self.state = previousState
            }
            self.activeProbeTask = nil
        }
        activeProbeTask = task
        await task.value
    }

    func prepareSession() async {
        if let probe = activeProbeTask {
            await probe.value
        }
        if case .blessed = state {
            return
        }
        if let existing = activePrepareTask {
            await existing.value
            return
        }

        let task = Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.activePrepareTask = nil }
            await self.runPrepareSession()
        }
        activePrepareTask = task
        await task.value
    }

    private func runPrepareSession() async {
        if case .blessed = state {
            return
        }

        state = .requestingExtension
        extensionDiagnostic = nil
        let syncedToGroup = syncPairingRecordToAppGroup()

        let poolBytes = Self.recommendedJitPoolMiB * 1024 * 1024
        let requiresTxm = (henge_jit_detect_mode() == HENGE_JIT_MODE_TXM_BROKER)

        // Fast path: if CS_DEBUGGED (iOS 18 classic) or an external debugger (StikDebug / LLDB)
        // is already active, acquire the dual-mapped RX/RW pool immediately without spawning the extension.
        let fastProbe = await Self.probeAcquirePool(poolBytes: poolBytes, maxAttempts: 1, intervalNs: 0)
        if fastProbe.acquired {
            state = .blessed(poolMiB: fastProbe.poolMiB, ledgerExempt: fastProbe.ledgerExempt)
            return
        }

        // In-app XPC path: skip embedded .appex inside LiveContainer (LC_HOME_PATH),
        // which cannot spawn nested app extensions and routes JIT through StikDebug.
        if !Self.isRunningInLiveContainer && hasPairingFile && HengeJITExtensionBridge.isExtensionRuntimeAvailable() {
            let activeAppGroupID = Self.resolvedAppGroupIdentifier
            var requestPayload: [String: Any] = [
                "targetPID": NSNumber(value: getpid()),
                "poolBytes": NSNumber(value: UInt64(poolBytes)),
                "vpnLoopback": "10.7.0.1",
                "appGroupID": activeAppGroupID,
                "requiresTxmBlessing": NSNumber(value: requiresTxm)
            ]
            // Fallback when free Apple ID sideloading strips App Group containers.
            if !syncedToGroup, let fallbackData = try? Data(contentsOf: pairingFileURL) {
                requestPayload["pairingData"] = fallbackData
            }

            let sendablePayload = SendablePayload(dict: requestPayload)
            let (stream, continuation) = AsyncStream<SessionRaceOutcome>.makeStream()
            let acquireTask = Task {
                let res = await Self.probeAcquirePool(
                    poolBytes: poolBytes,
                    maxAttempts: 110,
                    intervalNs: 150_000_000
                )
                continuation.yield(.acquire(res))
            }
            let extTask = Task {
                let res = await Self.invokeJitExtension(
                    userInfo: sendablePayload.dict,
                    timeoutSeconds: 15.0
                )
                continuation.yield(.ext(res))
            }
            defer {
                acquireTask.cancel()
                extTask.cancel()
                continuation.finish()
            }

            var acquireResult: PoolAcquireProbeResult?
            var extResult: ExtensionInvocationResult?
            for await outcome in stream {
                switch outcome {
                case .acquire(let res):
                    acquireResult = res
                    if res.acquired {
                        extensionDiagnostic = extResult?.response?["message"] as? String
                        state = .blessed(
                            poolMiB: res.poolMiB,
                            ledgerExempt: res.ledgerExempt
                        )
                        return
                    }
                case .ext(let res):
                    extResult = res
                    let statusStr = (res.response?["status"] as? String)?.lowercased() ?? ""
                    let failed = res.errorMessage != nil || statusStr == "error" || statusStr == "failed"
                    if failed {
                        acquireTask.cancel()
                        let finalCheck = await Self.probeAcquirePool(poolBytes: poolBytes, maxAttempts: 1, intervalNs: 0)
                        if finalCheck.acquired {
                            extensionDiagnostic = res.response?["message"] as? String
                            state = .blessed(
                                poolMiB: finalCheck.poolMiB,
                                ledgerExempt: finalCheck.ledgerExempt
                            )
                            return
                        }
                        acquireResult = finalCheck
                    }
                }
                if acquireResult != nil && extResult != nil {
                    break
                }
            }

            let extMessage = (extResult?.response?["message"] as? String)
                ?? extResult?.errorMessage
                ?? (extResult?.response?["status"] as? String)
            extensionDiagnostic = extMessage
            let detail = extMessage ?? acquireResult?.status ?? Self.copyCurrentJitStatus()
            state = .fallbackUntethered(
                reason: "\(detail) · Or attach StikDebug (henge-jit.js) / LLDB for 384 MiB TXM JIT."
            )
            return
        }

        let status = fastProbe.status
        state = .fallbackUntethered(
            reason: "\(status) · Place pairing.plist in Documents/ for in-app XPC or attach StikDebug (henge-jit.js) / LLDB."
        )
    }

    private static func probeAcquirePool(
        poolBytes: Int,
        maxAttempts: Int,
        intervalNs: UInt64
    ) async -> PoolAcquireProbeResult {
        let detached = Task.detached(priority: .userInitiated) {
            var pool = HengeJitPool()
            let attempts = max(1, maxAttempts)
            for idx in 0..<attempts {
                if Task.isCancelled {
                    break
                }
                let defaults = UserDefaults.standard
                defaults.set(true, forKey: Self.jitSelftestInProgressKey)
                defaults.synchronize()
                let ok = henge_jit_acquire_pool(poolBytes, true, &pool)
                defaults.set(false, forKey: Self.jitSelftestInProgressKey)
                if ok {
                    return PoolAcquireProbeResult(
                        acquired: true,
                        poolMiB: Int(pool.size / (1024 * 1024)),
                        ledgerExempt: henge_txm_is_cs_debugged(),
                        status: "Blessed"
                    )
                }
                if idx + 1 < attempts && intervalNs > 0 {
                    do {
                        try await Task.sleep(nanoseconds: intervalNs)
                    } catch {
                        break
                    }
                }
            }
            return PoolAcquireProbeResult(
                acquired: false,
                poolMiB: 0,
                ledgerExempt: henge_txm_is_cs_debugged(),
                status: copyCurrentJitStatus()
            )
        }
        return await withTaskCancellationHandler {
            await detached.value
        } onCancel: {
            detached.cancel()
        }
    }

    private nonisolated static func copyCurrentJitStatus() -> String {
        var statusBuf = [CChar](repeating: 0, count: 256)
        henge_jit_copy_status(&statusBuf, statusBuf.count)
        let utf8Bytes = statusBuf.prefix(while: { $0 != 0 }).map { UInt8(bitPattern: $0) }
        return String(decoding: utf8Bytes, as: UTF8.self)
    }

    private static func invokeJitExtension(
        userInfo: [String: Any],
        timeoutSeconds: TimeInterval
    ) async -> ExtensionInvocationResult {
        await withCheckedContinuation { continuation in
            HengeJITExtensionBridge.invokeExtension(
                withIdentifier: Self.resolvedExtensionIdentifier,
                userInfo: userInfo,
                timeoutSeconds: timeoutSeconds
            ) { responseInfo, error in
                continuation.resume(
                    returning: ExtensionInvocationResult(
                        response: responseInfo,
                        errorMessage: error?.localizedDescription
                    )
                )
            }
        }
    }

    /// Flush translated block cache on VM stop without releasing the process-lifetime
    /// TXM dual-mapped RX/RW pool so subsequent guest reboots require zero debugger attach.
    func prepareForReboot() {
        if case .blessed = state {
            return
        }
        state = .idle
    }

    func reset() {
        extensionDiagnostic = nil
        state = .idle
    }
}
