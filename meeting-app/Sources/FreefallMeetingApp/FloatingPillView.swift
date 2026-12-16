import AppKit
import SwiftUI

/// Wispr Flow-style non-activating bottom floating pill shown while recording.
struct FloatingPillView: View {
    @ObservedObject var controller: MeetingController

    var body: some View {
        HStack(spacing: 12) {
            // Live recording dot + 5-bar mic waveform
            HStack(spacing: 3) {
                Circle()
                    .fill(controller.isPTTActive ? Color.orange : Color.red)
                    .frame(width: 8, height: 8)
                WaveformBars(level: controller.micLevel, active: controller.isRecording, accent: controller.isPTTActive ? .orange : .green)
            }

            VStack(alignment: .leading, spacing: 1) {
                Text(controller.elapsedFormatted)
                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                    .foregroundStyle(.white)
                Text(controller.isPTTActive ? "Command Mode" : controller.activityText)
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.white.opacity(0.7))
                    .lineLimit(1)
            }
            .frame(minWidth: 74, alignment: .leading)

            Button {
                controller.togglePTT()
            } label: {
                Text(controller.isPTTActive ? "PTT On" : "Command")
                    .font(.system(size: 11, weight: .semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(controller.isPTTActive ? Color.orange.opacity(0.28) : Color.white.opacity(0.1))
                    .foregroundStyle(controller.isPTTActive ? Color.orange : Color.white)
                    .clipShape(Capsule())
                    .overlay(Capsule().stroke(controller.isPTTActive ? Color.orange.opacity(0.6) : Color.white.opacity(0.18), lineWidth: 1))
            }
            .buttonStyle(.plain)
            .help("Toggle silent owner command mode (Option+Shift+Space)")

            Button {
                controller.openLivePanel()
            } label: {
                HStack(spacing: 4) {
                    Text("Panel")
                    if !controller.waitingActions.isEmpty {
                        Text("\(controller.waitingActions.count)")
                            .font(.system(size: 10, weight: .bold))
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Color.blue)
                            .foregroundStyle(.white)
                            .clipShape(Capsule())
                    }
                }
                .font(.system(size: 11, weight: .semibold))
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(Color.white.opacity(0.1))
                .foregroundStyle(.white)
                .clipShape(Capsule())
                .overlay(Capsule().stroke(Color.white.opacity(0.18), lineWidth: 1))
            }
            .buttonStyle(.plain)

            Button {
                Task { await controller.stopMeeting() }
            } label: {
                Image(systemName: "stop.fill")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 24, height: 24)
                    .background(Color.red.opacity(0.85))
                    .clipShape(Circle())
            }
            .buttonStyle(.plain)
            .help("Stop meeting recording (Option+Shift+M)")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(
            Capsule()
                .fill(Color(nsColor: NSColor(calibratedRed: 0.09, green: 0.11, blue: 0.14, alpha: 0.94)))
        )
        .overlay(
            Capsule()
                .stroke(Color.white.opacity(0.16), lineWidth: 1)
        )
        .shadow(color: .black.opacity(0.45), radius: 14, y: 6)
    }
}

private struct WaveformBars: View {
    let level: Double
    let active: Bool
    let accent: Color
    private let weights: [Double] = [0.45, 0.85, 1.0, 0.75, 0.4]

    var body: some View {
        HStack(spacing: 2) {
            ForEach(0..<weights.count, id: \.self) { idx in
                let h = active ? max(4.0, min(18.0, 4.0 + level * 16.0 * weights[idx])) : 4.0
                Capsule()
                    .fill(accent.opacity(0.9))
                    .frame(width: 2.5, height: h)
                    .animation(.easeOut(duration: 0.12), value: level)
            }
        }
        .frame(height: 18)
    }
}

@MainActor
final class FloatingPillController {
    private var panel: NSPanel?
    private let controller: MeetingController

    init(controller: MeetingController) {
        self.controller = controller
    }

    func updateVisibility() {
        if controller.isRecording && controller.settings.showFloatingPill {
            show()
        } else {
            hide()
        }
    }

    func show() {
        if panel == nil {
            let hosting = NSHostingView(rootView: FloatingPillView(controller: controller))
            let size = hosting.fittingSize
            let p = NSPanel(
                contentRect: NSRect(origin: .zero, size: NSSize(width: max(360, size.width), height: 50)),
                styleMask: [.borderless, .nonactivatingPanel],
                backing: .buffered,
                defer: false
            )
            p.isOpaque = false
            p.backgroundColor = .clear
            p.level = .floating
            p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
            p.isMovableByWindowBackground = true
            p.hasShadow = false
            p.contentView = hosting
            positionAtBottomCenter(p)
            self.panel = p
        }
        panel?.orderFrontRegardless()
    }

    func hide() {
        panel?.orderOut(nil)
    }

    private func positionAtBottomCenter(_ panel: NSPanel) {
        guard let screen = NSScreen.main ?? NSScreen.screens.first else { return }
        let vf = screen.visibleFrame
        let x = vf.midX - panel.frame.width / 2
        let y = vf.minY + 28
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }
}
