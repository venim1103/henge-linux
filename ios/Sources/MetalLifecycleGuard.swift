// SPDX-License-Identifier: GPL-3.0-or-later
import Foundation
import Metal
import QuartzCore
import UIKit

/// Coordinates CAMetalLayer drawable presentation and audio queue state across
/// iOS app-switcher transitions (`willResignActive` / `didBecomeActive`),
/// preventing `gpus_ReturnNotPermittedKillClient` aborts when iOS reclaims drawables.
@MainActor
final class MetalLifecycleGuard: ObservableObject {
    @Published private(set) var isPaused: Bool = false
    nonisolated(unsafe) private var resignObserver: NSObjectProtocol?
    nonisolated(unsafe) private var activeObserver: NSObjectProtocol?

    init() {
        resignObserver = NotificationCenter.default.addObserver(
            forName: UIApplication.willResignActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.pauseRendering()
            }
        }

        activeObserver = NotificationCenter.default.addObserver(
            forName: UIApplication.didBecomeActiveNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.resumeRendering()
            }
        }
    }

    deinit {
        if let resignObserver {
            NotificationCenter.default.removeObserver(resignObserver)
        }
        if let activeObserver {
            NotificationCenter.default.removeObserver(activeObserver)
        }
    }

    func pauseRendering() {
        guard !isPaused else { return }
        isPaused = true
        hengelinux_set_render_paused(true)
        // Share a single 250 ms main-thread budget across both the Venus Vulkan
        // submission gate/drain and the VirGL/ANGLE worker drain before UIKit
        // revokes GPU privileges on willResignActive.
        let totalBudgetMs: UInt64 = 250
        let startNs = DispatchTime.now().uptimeNanoseconds
        henge_venus_gate_pause(UInt32(totalBudgetMs))
        let elapsedMs = (DispatchTime.now().uptimeNanoseconds &- startNs) / 1_000_000
        // Note: 0 means unbounded wait in henge_virgl_worker_drain(), so clamp to >= 1 ms.
        let remainingMs: UInt32 = elapsedMs < totalBudgetMs ? UInt32(totalBudgetMs - elapsedMs) : 1
        henge_virgl_drain_active_worker(remainingMs)
    }

    func resumeRendering() {
        guard isPaused else { return }
        isPaused = false
        hengelinux_set_render_paused(false)
        henge_venus_gate_resume()
    }

    /// Serializes Metal drawable acquisition/commit against `willResignActive`
    /// so no in-flight GPU command buffer straddles UIKit suspension.
    nonisolated func withRenderLock(_ body: () -> Void) {
        hengelinux_render_lock()
        defer { hengelinux_render_unlock() }
        guard !hengelinux_is_render_paused() else { return }
        body()
    }

    /// Safe wrapper around `CAMetalLayer.nextDrawable()` that refuses drawable
    /// acquisition while the scene is resigning active or backgrounded.
    func acquireDrawable(from layer: CAMetalLayer) -> CAMetalDrawable? {
        guard !isPaused, !hengelinux_is_render_paused() else {
            return nil
        }
        return layer.nextDrawable()
    }
}
