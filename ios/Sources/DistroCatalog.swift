// SPDX-License-Identifier: GPL-3.0-or-later
import Foundation
import UIKit

struct DistroCatalogItem: Identifiable, Hashable, Sendable {
    let id: String
    let name: String
    let subtitle: String
    let distroTag: String
    let downloadURL: URL
    let fileName: String
    let approxSizeLabel: String
    let recommendedDiskGiB: Int
    let recommendedGpuBackend: Int
    let needsCidata: Bool

    static let firmwareCodeURL = URL(
        string: "https://github.com/venim1103/henge-linux/releases/download/latest-ipa/code.fd"
    )!
    static let firmwareVarsURL = URL(
        string: "https://github.com/venim1103/henge-linux/releases/download/latest-ipa/vars.fd"
    )!

    static let supportedDistros: [DistroCatalogItem] = [
        DistroCatalogItem(
            id: "arch-prebuilt",
            name: "Arch Linux ARM (Prebuilt)",
            subtitle: "Preconfigured HengeLinux image · root autologin · LXQt helper included",
            distroTag: "arch",
            downloadURL: URL(string: "https://github.com/venim1103/henge-linux/releases/download/latest-ipa/archlinux.hvsparse")!,
            fileName: "archlinux.hvsparse",
            approxSizeLabel: "~310 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 0,
            needsCidata: false
        ),
        DistroCatalogItem(
            id: "debian-13-generic",
            name: "Debian 13 (Trixie) ARM64",
            subtitle: "Official generic QCOW2 · VirtIO-GPU KMS · bash + cloud-init ready",
            distroTag: "debian",
            downloadURL: URL(string: "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-arm64.qcow2")!,
            fileName: "debian-13-generic-arm64.qcow2",
            approxSizeLabel: "~390 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 2,
            needsCidata: true
        ),
        DistroCatalogItem(
            id: "ubuntu-2404-lts",
            name: "Ubuntu 24.04 LTS (Noble) ARM64",
            subtitle: "Official Cloud QCOW2 · VirtIO-GPU KMS (UEFI GOP fallback until setup) · bash",
            distroTag: "ubuntu",
            downloadURL: URL(string: "https://cloud-images.ubuntu.com/releases/24.04/release/ubuntu-24.04-server-cloudimg-arm64.img")!,
            fileName: "ubuntu-24.04-server-cloudimg-arm64.img",
            approxSizeLabel: "~620 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 2,
            needsCidata: true
        ),
        DistroCatalogItem(
            id: "ubuntu-2604-lts",
            name: "Ubuntu 26.04 LTS (Resolute) ARM64",
            subtitle: "Official Cloud QCOW2 · Newer kernel · VirtIO-GPU KMS + bash",
            distroTag: "ubuntu",
            downloadURL: URL(string: "https://cloud-images.ubuntu.com/releases/26.04/release/ubuntu-26.04-server-cloudimg-arm64.img")!,
            fileName: "ubuntu-26.04-server-cloudimg-arm64.img",
            approxSizeLabel: "~900 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 2,
            needsCidata: true
        ),
        DistroCatalogItem(
            id: "alpine-324-cloud",
            name: "Alpine Linux 3.24 ARM64",
            subtitle: "Ultra-lightweight musl + OpenRC UEFI QCOW2 · VirtIO-GPU KMS & Venus Vulkan · fast boot",
            distroTag: "alpine",
            downloadURL: URL(string: "https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/cloud/alpine-3.24.4-aarch64-cloudinit-r0.qcow2")!,
            fileName: "alpine-3.24.4-aarch64-cloudinit-r0.qcow2",
            approxSizeLabel: "~183 MiB",
            recommendedDiskGiB: 8,
            recommendedGpuBackend: 2,
            needsCidata: true
        ),
        DistroCatalogItem(
            id: "fedora-43-cloud",
            name: "Fedora 43 Cloud Base ARM64",
            subtitle: "Official Btrfs + SELinux QCOW2 · VirtIO-GPU KMS + bash",
            distroTag: "fedora",
            downloadURL: URL(string: "https://download.fedoraproject.org/pub/fedora/linux/releases/43/Cloud/aarch64/images/Fedora-Cloud-Base-Generic-43-1.6.aarch64.qcow2")!,
            fileName: "Fedora-Cloud-Base-Generic-43-1.6.aarch64.qcow2",
            approxSizeLabel: "~520 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 2,
            needsCidata: true
        ),
        DistroCatalogItem(
            id: "opensuse-tumbleweed",
            name: "openSUSE Tumbleweed Cloud ARM64",
            subtitle: "Rolling Minimal-VM QCOW2 · VirtIO-GPU KMS + bash",
            distroTag: "opensuse",
            downloadURL: URL(string: "https://download.opensuse.org/ports/aarch64/tumbleweed/appliances/openSUSE-Tumbleweed-Minimal-VM.aarch64-Cloud.qcow2")!,
            fileName: "openSUSE-Tumbleweed-Minimal-VM.aarch64-Cloud.qcow2",
            approxSizeLabel: "~340 MiB",
            recommendedDiskGiB: 16,
            recommendedGpuBackend: 2,
            needsCidata: true
        )
    ]
}

/// Streams public ARM64 cloud images and shared EDK2 UEFI firmware directly to
/// disk via `URLSessionDownloadTask` with zero RAM buffering and cancellation.
@MainActor
final class DistroDownloadManager: NSObject, ObservableObject, URLSessionDownloadDelegate {
    @Published private(set) var isDownloading: Bool = false
    @Published private(set) var activeTitle: String = ""
    @Published private(set) var progressFraction: Double = 0.0
    @Published private(set) var bytesDownloaded: Int64 = 0
    @Published private(set) var bytesExpected: Int64 = 0
    @Published private(set) var lastError: String?
    @Published private(set) var statusMessage: String?

    private var urlSession: URLSession?
    private var activeTask: URLSessionDownloadTask?
    private var activeTaskID: Int?
    private var activeURL: URL?
    private var activeContinuation: CheckedContinuation<URL, Error>?
    private var pendingResumeData: Data?
    private var didStartFromResumeData: Bool = false
    private var waitingForForegroundResume: Bool = false
    private var isPausingForBackground: Bool = false
    private var retryTask: Task<Void, Never>?
    private var transientRetryCount: Int = 0
    private let maxTransientRetries: Int = 5
    private var backgroundTaskID: UIBackgroundTaskIdentifier = .invalid
    private var activeWorkflowDepth: Int = 0

    var progressLabel: String {
        let dlMiB = Double(bytesDownloaded) / (1024.0 * 1024.0)
        let base: String
        if bytesExpected > 0 {
            let totalMiB = Double(bytesExpected) / (1024.0 * 1024.0)
            let pct = Int((progressFraction * 100.0).rounded())
            base = String(format: "%.1f / %.1f MiB (%d%%)", dlMiB, totalMiB, pct)
        } else {
            base = String(format: "%.1f MiB downloaded...", dlMiB)
        }
        if let statusMessage, !statusMessage.isEmpty {
            return "\(statusMessage) · \(base)"
        }
        return base
    }

    func reportError(_ message: String) {
        lastError = message
    }

    func clearError() {
        lastError = nil
    }

    func handleAppDidEnterBackground() {
        guard isDownloading || activeWorkflowDepth > 0 else { return }
        beginBackgroundTaskIfNeeded()
    }

    func handleAppDidBecomeActive() {
        guard isDownloading else {
            endBackgroundTaskIfNeeded()
            return
        }
        endBackgroundTaskIfNeeded()
        if waitingForForegroundResume {
            waitingForForegroundResume = false
            transientRetryCount = 0
            if !isPausingForBackground {
                statusMessage = "Resuming download..."
                startOrResumeTask()
            }
        } else if activeTask == nil && retryTask == nil && !isPausingForBackground && activeContinuation != nil {
            statusMessage = "Resuming download..."
            startOrResumeTask()
        }
    }

    func cancelDownload() {
        let taskToCancel = activeTask
        let cont = activeContinuation
        activeContinuation = nil
        cleanupAfterDownload()
        progressFraction = 0.0
        bytesDownloaded = 0
        bytesExpected = 0
        taskToCancel?.cancel()
        cont?.resume(throwing: CancellationError())
    }

    func downloadFile(from url: URL, title: String) async throws -> URL {
        guard !isDownloading else {
            throw NSError(
                domain: "io.hengelinux.download",
                code: 4001,
                userInfo: [NSLocalizedDescriptionKey: "Another download is already in progress."]
            )
        }
        guard let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http" else {
            throw NSError(
                domain: "io.hengelinux.download",
                code: 4002,
                userInfo: [NSLocalizedDescriptionKey: "Only http:// and https:// download URLs are supported."]
            )
        }

        if urlSession == nil {
            let config = URLSessionConfiguration.default
            config.waitsForConnectivity = true
            config.allowsExpensiveNetworkAccess = true
            config.allowsConstrainedNetworkAccess = true
            config.timeoutIntervalForRequest = 60
            config.timeoutIntervalForResource = 3600
            urlSession = URLSession(configuration: config, delegate: self, delegateQueue: nil)
        }

        isDownloading = true
        activeTitle = title
        activeURL = url
        progressFraction = 0.0
        bytesDownloaded = 0
        bytesExpected = 0
        lastError = nil
        statusMessage = nil
        pendingResumeData = nil
        didStartFromResumeData = false
        waitingForForegroundResume = false
        isPausingForBackground = false
        transientRetryCount = 0
        if UIApplication.shared.applicationState != .active {
            beginBackgroundTaskIfNeeded()
        }

        defer {
            cleanupAfterDownload()
        }

        return try await withCheckedThrowingContinuation { continuation in
            self.activeContinuation = continuation
            self.startOrResumeTask()
        }
    }

    private func withDownloadWorkflow<T>(_ body: () async throws -> T) async rethrows -> T {
        activeWorkflowDepth += 1
        if UIApplication.shared.applicationState != .active {
            beginBackgroundTaskIfNeeded()
        }
        defer {
            activeWorkflowDepth = max(0, activeWorkflowDepth - 1)
            if activeWorkflowDepth == 0 && !isDownloading {
                endBackgroundTaskIfNeeded()
            }
        }
        return try await body()
    }

    func downloadSharedFirmware(into vmStore: VMStore) async throws {
        try await withDownloadWorkflow {
            let codeTmp = try await downloadFile(
                from: DistroCatalogItem.firmwareCodeURL,
                title: "UEFI Firmware (code.fd)"
            )
            defer { try? FileManager.default.removeItem(at: codeTmp) }

            let varsTmp = try await downloadFile(
                from: DistroCatalogItem.firmwareVarsURL,
                title: "UEFI NVRAM Template (vars.fd)"
            )
            defer { try? FileManager.default.removeItem(at: varsTmp) }

            try vmStore.installSharedFirmware(codeTempURL: codeTmp, varsTempURL: varsTmp)
        }
    }

    func downloadAndProvision(
        item: DistroCatalogItem,
        into vmStore: VMStore,
        ramMiB: Int,
        cpuCount: Int,
        diskGiB: Int,
        username: String,
        password: String
    ) async throws -> VMConfig {
        try await withDownloadWorkflow {
            if !vmStore.hasSharedFirmware {
                try await downloadSharedFirmware(into: vmStore)
            }

            let stagedURL = try await downloadFile(from: item.downloadURL, title: item.name)
            defer { try? FileManager.default.removeItem(at: stagedURL) }

            let targetGiB = max(diskGiB, item.recommendedDiskGiB)
            let vm = try vmStore.createMachine(
                name: item.name,
                distroTag: item.distroTag,
                ramMiB: ramMiB,
                cpuCount: cpuCount,
                gpuBackend: item.recommendedGpuBackend,
                targetDiskSizeGiB: targetGiB
            )

            do {
                _ = try vmStore.importStagedGuestFile(
                    from: stagedURL,
                    originalFileName: item.fileName,
                    into: vm
                )
                if item.needsCidata {
                    let latestVM = vmStore.machines.first(where: { $0.id == vm.id }) ?? vm
                    let hostSlug = item.distroTag == "linux" ? "hengelinux" : "\(item.distroTag)-ios"
                    _ = try vmStore.generateCidataSeed(
                        for: latestVM,
                        hostname: hostSlug,
                        username: username,
                        password: password
                    )
                }
                return vmStore.machines.first(where: { $0.id == vm.id }) ?? vm
            } catch {
                try? vmStore.deleteMachine(id: vm.id)
                throw error
            }
        }
    }

    func downloadCustomURL(
        _ url: URL,
        vmName: String,
        distroTag: String,
        into vmStore: VMStore,
        ramMiB: Int,
        cpuCount: Int,
        diskGiB: Int,
        generateCidata: Bool,
        username: String,
        password: String
    ) async throws -> VMConfig {
        try await withDownloadWorkflow {
            if !vmStore.hasSharedFirmware {
                try await downloadSharedFirmware(into: vmStore)
            }

            let rawFileName = url.lastPathComponent.isEmpty ? "disk0.qcow2" : url.lastPathComponent
            let displayTitle = vmName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? rawFileName : vmName
            let stagedURL = try await downloadFile(from: url, title: displayTitle)
            defer { try? FileManager.default.removeItem(at: stagedURL) }

            let vm = try vmStore.createMachine(
                name: displayTitle,
                distroTag: distroTag,
                ramMiB: ramMiB,
                cpuCount: cpuCount,
                gpuBackend: ["debian", "ubuntu", "alpine", "fedora", "opensuse"].contains(distroTag) ? 2 : 0,
                targetDiskSizeGiB: max(diskGiB, 8)
            )

            do {
                if rawFileName.lowercased().hasSuffix(".iso") {
                    try vmStore.createBlankDisk(for: vm, sizeGiB: max(diskGiB, 16))
                }
                let currentVM = vmStore.machines.first(where: { $0.id == vm.id }) ?? vm
                _ = try vmStore.importStagedGuestFile(
                    from: stagedURL,
                    originalFileName: rawFileName,
                    into: currentVM
                )
                if generateCidata && !rawFileName.lowercased().hasSuffix(".iso") {
                    let latestVM = vmStore.machines.first(where: { $0.id == vm.id }) ?? currentVM
                    _ = try vmStore.generateCidataSeed(
                        for: latestVM,
                        hostname: "\(distroTag)-ios",
                        username: username,
                        password: password
                    )
                }
                return vmStore.machines.first(where: { $0.id == vm.id }) ?? vm
            } catch {
                try? vmStore.deleteMachine(id: vm.id)
                throw error
            }
        }
    }

    private func cleanupAfterDownload() {
        retryTask?.cancel()
        retryTask = nil
        activeTask = nil
        activeTaskID = nil
        activeURL = nil
        pendingResumeData = nil
        didStartFromResumeData = false
        waitingForForegroundResume = false
        isPausingForBackground = false
        transientRetryCount = 0
        statusMessage = nil
        isDownloading = false
        activeTitle = ""
        if activeWorkflowDepth == 0 {
            endBackgroundTaskIfNeeded()
        }
    }

    private func beginBackgroundTaskIfNeeded() {
        guard backgroundTaskID == .invalid else { return }
        backgroundTaskID = UIApplication.shared.beginBackgroundTask(withName: "HengeDistroDownload") { [weak self] in
            Task { @MainActor [weak self] in
                self?.handleBackgroundTaskExpiration()
            }
        }
    }

    private func endBackgroundTaskIfNeeded() {
        guard backgroundTaskID != .invalid else { return }
        let id = backgroundTaskID
        backgroundTaskID = .invalid
        UIApplication.shared.endBackgroundTask(id)
    }

    private func handleBackgroundTaskExpiration() {
        guard isDownloading else {
            endBackgroundTaskIfNeeded()
            return
        }
        retryTask?.cancel()
        retryTask = nil
        waitingForForegroundResume = true
        statusMessage = "Paused in background — will resume on return"
        guard let task = activeTask else {
            endBackgroundTaskIfNeeded()
            return
        }
        activeTask = nil
        activeTaskID = nil
        isPausingForBackground = true
        task.cancel { [weak self] resumeData in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.isPausingForBackground = false
                if let resumeData, !resumeData.isEmpty, self.isDownloading {
                    self.pendingResumeData = resumeData
                }
                self.endBackgroundTaskIfNeeded()
                if self.isDownloading && !self.waitingForForegroundResume &&
                   self.activeTask == nil && self.activeContinuation != nil {
                    self.statusMessage = "Resuming download..."
                    self.startOrResumeTask()
                }
            }
        }
    }

    private func startOrResumeTask() {
        guard isDownloading, activeContinuation != nil, let url = activeURL, let session = urlSession else {
            return
        }
        retryTask?.cancel()
        retryTask = nil
        if UIApplication.shared.applicationState != .active {
            beginBackgroundTaskIfNeeded()
            if UIApplication.shared.applicationState == .background && backgroundTaskID == .invalid {
                waitingForForegroundResume = true
                statusMessage = "Paused in background — will resume on return"
                return
            }
        }
        let task: URLSessionDownloadTask
        if let resumeData = pendingResumeData, !resumeData.isEmpty {
            pendingResumeData = nil
            didStartFromResumeData = true
            task = session.downloadTask(withResumeData: resumeData)
        } else {
            didStartFromResumeData = false
            var req = URLRequest(url: url)
            req.setValue("HengeLinux/0.4 (iOS ARM64)", forHTTPHeaderField: "User-Agent")
            task = session.downloadTask(with: req)
        }
        activeTask = task
        activeTaskID = task.taskIdentifier
        task.resume()
    }

    private func isTransientNetworkError(_ error: Error) -> Bool {
        let nsErr = error as NSError
        if nsErr.domain == NSURLErrorDomain {
            switch nsErr.code {
            case NSURLErrorNetworkConnectionLost,
                 NSURLErrorNotConnectedToInternet,
                 NSURLErrorTimedOut,
                 NSURLErrorCannotConnectToHost,
                 NSURLErrorCannotFindHost,
                 NSURLErrorDNSLookupFailed,
                 NSURLErrorDataNotAllowed,
                 NSURLErrorInternationalRoamingOff,
                 NSURLErrorCallIsActive:
                return true
            default:
                return false
            }
        }
        if nsErr.domain == NSPOSIXErrorDomain {
            switch Int32(nsErr.code) {
            case ECONNRESET, EPIPE, ENETDOWN, ENETUNREACH, ECONNABORTED, ETIMEDOUT:
                return true
            default:
                return false
            }
        }
        return false
    }

    private func handleTaskFinished(taskID: Int, result: Result<URL, Error>, statusCode: Int?) {
        guard taskID == activeTaskID else {
            if case .success(let staleURL) = result {
                try? FileManager.default.removeItem(at: staleURL)
            }
            return
        }
        if statusCode == 416 && didStartFromResumeData {
            activeTask = nil
            activeTaskID = nil
            pendingResumeData = nil
            didStartFromResumeData = false
            bytesDownloaded = 0
            bytesExpected = 0
            progressFraction = 0.0
            statusMessage = "Restarting download from start..."
            startOrResumeTask()
            return
        }
        finishActiveDownload(result)
    }

    private func handleTaskFailure(taskID: Int, error: Error, resumeData: Data?) {
        guard isDownloading, taskID == activeTaskID else {
            return
        }
        let startedFromResume = didStartFromResumeData
        activeTask = nil
        activeTaskID = nil
        if let resumeData, !resumeData.isEmpty {
            pendingResumeData = resumeData
        }
        let appNotActive = (UIApplication.shared.applicationState != .active)
        let hasResume = (pendingResumeData != nil)
        let isTransient = isTransientNetworkError(error)
        let nsErr = error as NSError

        if startedFromResume && !hasResume && !isTransient {
            pendingResumeData = nil
            didStartFromResumeData = false
            bytesDownloaded = 0
            bytesExpected = 0
            progressFraction = 0.0
            if appNotActive {
                waitingForForegroundResume = true
                statusMessage = "Paused in background — will resume on return"
                endBackgroundTaskIfNeeded()
            } else {
                statusMessage = "Restarting download from start..."
                startOrResumeTask()
            }
            return
        }

        if appNotActive && (isTransient || hasResume || (nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled)) {
            waitingForForegroundResume = true
            statusMessage = "Paused in background — will resume on return"
            endBackgroundTaskIfNeeded()
            return
        }

        if (isTransient || hasResume) && transientRetryCount < maxTransientRetries {
            transientRetryCount += 1
            let attempt = transientRetryCount
            let delaySeconds = min(Double(attempt) * 1.5, 5.0)
            statusMessage = "Connection interrupted — resuming (\(attempt)/\(maxTransientRetries))"
            retryTask?.cancel()
            retryTask = Task { @MainActor [weak self] in
                try? await Task.sleep(for: .seconds(delaySeconds))
                guard let self, !Task.isCancelled, self.isDownloading else { return }
                if UIApplication.shared.applicationState != .active {
                    self.waitingForForegroundResume = true
                    self.statusMessage = "Paused in background — will resume on return"
                    return
                }
                self.startOrResumeTask()
            }
            return
        }

        finishActiveDownload(.failure(error))
    }

    private func finishActiveDownload(_ result: Result<URL, Error>) {
        guard let cont = activeContinuation else {
            if case .success(let orphanURL) = result {
                try? FileManager.default.removeItem(at: orphanURL)
            }
            return
        }
        activeContinuation = nil
        activeTask = nil
        activeTaskID = nil
        switch result {
        case .success(let url):
            progressFraction = 1.0
            statusMessage = nil
            cont.resume(returning: url)
        case .failure(let error):
            if !(error is CancellationError) {
                lastError = error.localizedDescription
            }
            cont.resume(throwing: error)
        }
    }

    // MARK: - URLSessionDownloadDelegate

    nonisolated func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        let taskID = downloadTask.taskIdentifier
        Task { @MainActor [weak self] in
            guard let self, taskID == self.activeTaskID else { return }
            self.bytesDownloaded = totalBytesWritten
            self.bytesExpected = totalBytesExpectedToWrite
            if totalBytesExpectedToWrite > 0 {
                self.progressFraction = min(max(Double(totalBytesWritten) / Double(totalBytesExpectedToWrite), 0.0), 1.0)
            }
            if bytesWritten > 0 {
                self.transientRetryCount = 0
                if self.statusMessage != nil {
                    self.statusMessage = nil
                }
            }
        }
    }

    nonisolated func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didFinishDownloadingTo location: URL
    ) {
        let taskID = downloadTask.taskIdentifier
        if let http = downloadTask.response as? HTTPURLResponse,
           !(200...299).contains(http.statusCode) {
            let code = http.statusCode
            let err = NSError(
                domain: "io.hengelinux.download",
                code: code,
                userInfo: [NSLocalizedDescriptionKey: "Server returned HTTP \(code) for \(downloadTask.originalRequest?.url?.lastPathComponent ?? "file")."]
            )
            Task { @MainActor [weak self] in
                self?.handleTaskFinished(taskID: taskID, result: .failure(err), statusCode: code)
            }
            return
        }

        let suggested = downloadTask.response?.suggestedFilename
            ?? downloadTask.originalRequest?.url?.lastPathComponent
            ?? "image.bin"
        let cleanName = suggested.replacingOccurrences(of: "/", with: "_")
        let stagedURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("henge-dl-\(UUID().uuidString)-\(cleanName)")

        do {
            if FileManager.default.fileExists(atPath: stagedURL.path) {
                try FileManager.default.removeItem(at: stagedURL)
            }
            try FileManager.default.moveItem(at: location, to: stagedURL)
            Task { @MainActor [weak self] in
                if let self {
                    self.handleTaskFinished(taskID: taskID, result: .success(stagedURL), statusCode: nil)
                } else {
                    try? FileManager.default.removeItem(at: stagedURL)
                }
            }
        } catch {
            Task { @MainActor [weak self] in
                self?.handleTaskFinished(taskID: taskID, result: .failure(error), statusCode: nil)
            }
        }
    }

    nonisolated func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didCompleteWithError error: Error?
    ) {
        guard let error else { return }
        let taskID = task.taskIdentifier
        let resumeData = (error as NSError).userInfo[NSURLSessionDownloadTaskResumeData] as? Data
        Task { @MainActor [weak self] in
            self?.handleTaskFailure(taskID: taskID, error: error, resumeData: resumeData)
        }
    }
}
