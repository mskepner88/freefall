import AppKit
import MeetingCore
import SwiftUI

struct MenuBarPopoverView: View {
    @ObservedObject var controller: MeetingController
    let onOpenSettings: () -> Void
    let onQuit: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Header
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Freefall Meeting")
                        .font(.system(size: 14, weight: .semibold))
                    Text(subtitleText)
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                StatusBadge(
                    label: controller.isRecording ? controller.elapsedFormatted : (controller.isConnecting ? "Connecting" : "Ready"),
                    color: controller.isRecording ? .green : (controller.isConnecting ? .orange : .secondary)
                )
            }

            // Up Next Outlook meeting card
            if let nextEvent = controller.upcomingMeetings.first {
                HStack(alignment: .center, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 5) {
                            Text(nextEvent.isNow ? "NOW" : (nextEvent.minutesUntil <= 15 && nextEvent.minutesUntil >= 0 ? "IN \(nextEvent.minutesUntil)M" : "UP NEXT"))
                                .font(.system(size: 9, weight: .bold))
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1.5)
                                .background(nextEvent.isNow ? Color.green.opacity(0.18) : Color.accentColor.opacity(0.16))
                                .foregroundStyle(nextEvent.isNow ? .green : .accentColor)
                                .clipShape(Capsule())
                            if nextEvent.attendeeCount > 0 {
                                Text("\(nextEvent.attendeeCount) people")
                                    .font(.system(size: 10))
                                    .foregroundStyle(.secondary)
                            }
                        }
                        Text(nextEvent.title)
                            .font(.system(size: 12, weight: .semibold))
                            .lineLimit(1)
                    }
                    Spacer()
                    if let url = URL(string: nextEvent.conferenceURL), !nextEvent.conferenceURL.isEmpty {
                        Button("Join") {
                            NSWorkspace.shared.open(url)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                }
                .padding(8)
                .background(Color.primary.opacity(0.04))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.primary.opacity(0.1), lineWidth: 1))
            }

            // Primary Start / Stop CTA
            Button {
                controller.toggleRecording()
            } label: {
                HStack {
                    Image(systemName: controller.isRecording ? "stop.circle.fill" : "record.circle")
                        .font(.system(size: 15, weight: .semibold))
                    Text(controller.isRecording ? "Stop Meeting" : (controller.isConnecting ? "Connecting..." : "Start Meeting"))
                        .font(.system(size: 13, weight: .semibold))
                    Spacer()
                    Text("⌥⇧M")
                        .font(.system(size: 11, design: .monospaced))
                        .opacity(0.75)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .frame(maxWidth: .infinity)
                .background(controller.isRecording ? Color.red.opacity(0.85) : Color.accentColor)
                .foregroundStyle(.white)
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }
            .buttonStyle(.plain)
            .disabled(controller.isConnecting)

            if controller.isRecording {
                // Earbuds Coach quick switcher
                HStack(spacing: 6) {
                    Image(systemName: controller.coachMode == "off" ? "ear.badge.waveform" : "ear")
                        .font(.system(size: 11))
                        .foregroundStyle(controller.coachMode == "off" ? Color.secondary : Color.accentColor)
                    Picker("Coach", selection: Binding(
                        get: { controller.coachMode },
                        set: { controller.setCoachMode($0) }
                    )) {
                        Text("Earbuds Off").tag("off")
                        Text("Fact Checks").tag("fact")
                        Text("Sharp Ask").tag("ask")
                        Text("Producer").tag("serious")
                        Text("Dry Wit").tag("funny")
                        Text("Story").tag("story")
                    }
                    .labelsHidden()
                    .controlSize(.small)
                    Spacer()
                    Button("Whisper") {
                        controller.nudgeCoach()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }

                if let fc = controller.latestFactCheck {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text("Fact Check")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Text(fc.verdict.uppercased())
                                .font(.system(size: 9, weight: .bold))
                                .foregroundStyle(fc.verdict == "verified" ? .green : (fc.verdict == "correction" ? .red : .orange))
                        }
                        Text(fc.check)
                            .font(.system(size: 11))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.primary.opacity(0.04))
                    .clipShape(RoundedRectangle(cornerRadius: 7))
                    .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.primary.opacity(0.1), lineWidth: 1))
                }

                // Silent Command (PTT) toggle
                Button {
                    controller.togglePTT()
                } label: {
                    HStack {
                        Image(systemName: controller.isPTTActive ? "mic.badge.plus" : "mic")
                        Text(controller.isPTTActive ? "Silent Command Mode ON" : "Silent Command Mode (PTT)")
                            .font(.system(size: 12, weight: .medium))
                        Spacer()
                        Text("⌥⇧Space")
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(controller.isPTTActive ? Color.orange.opacity(0.18) : Color.primary.opacity(0.06))
                    .clipShape(RoundedRectangle(cornerRadius: 7))
                    .overlay(
                        RoundedRectangle(cornerRadius: 7)
                            .stroke(controller.isPTTActive ? Color.orange.opacity(0.5) : Color.primary.opacity(0.12), lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
            }

            if let err = controller.lastError {
                Text(err)
                    .font(.system(size: 11))
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.red.opacity(0.08))
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.red.opacity(0.25), lineWidth: 1))
            } else if let msg = controller.statusMessage {
                VStack(alignment: .leading, spacing: 6) {
                    Text(msg)
                        .font(.system(size: 11))
                        .foregroundStyle(controller.needsScreenRecordingPermission ? .orange : .secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    if controller.needsScreenRecordingPermission {
                        Button("Open Screen Recording Settings") {
                            controller.openScreenRecordingSettings()
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.primary.opacity(0.05))
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.primary.opacity(0.12), lineWidth: 1))
            }

            // Waiting approvals inline
            if !controller.waitingActions.isEmpty {
                Divider()
                Text("Waiting Approval (\(controller.waitingActions.count))")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)

                ScrollView {
                    VStack(spacing: 6) {
                        ForEach(controller.waitingActions.prefix(4)) { action in
                            VStack(alignment: .leading, spacing: 5) {
                                HStack {
                                    Text("#\(action.id) \(action.title)")
                                        .font(.system(size: 12, weight: .semibold))
                                        .lineLimit(1)
                                    Spacer()
                                    Text(action.kind.uppercased())
                                        .font(.system(size: 9, weight: .bold))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 2)
                                        .background(Color.primary.opacity(0.08))
                                        .clipShape(Capsule())
                                }
                                HStack(spacing: 6) {
                                    Button("Approve") {
                                        controller.approveAction(id: action.id)
                                    }
                                    .buttonStyle(.borderedProminent)
                                    .controlSize(.small)

                                    Button("Reject") {
                                        controller.rejectAction(id: action.id)
                                    }
                                    .buttonStyle(.bordered)
                                    .controlSize(.small)
                                }
                            }
                            .padding(8)
                            .background(Color.primary.opacity(0.04))
                            .clipShape(RoundedRectangle(cornerRadius: 7))
                            .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.primary.opacity(0.1), lineWidth: 1))
                        }
                    }
                }
                .frame(maxHeight: 170)
            }

            Divider()

            HStack(spacing: 8) {
                Button("Live Panel") {
                    controller.openLivePanel()
                }
                .disabled(!controller.isRecording)

                Button("Past Meetings") {
                    controller.openPastMeetings()
                }

                if controller.isRecording {
                    Button("Recap") {
                        controller.copyRecapToClipboard()
                    }
                }

                Spacer()

                Button("Settings") {
                    onOpenSettings()
                }

                Button("Quit") {
                    onQuit()
                }
            }
            .buttonStyle(.link)
            .font(.system(size: 12))
        }
        .padding(14)
        .frame(width: 350)
    }

    private var subtitleText: String {
        if controller.isRecording {
            let live = controller.sseConnected ? "Live on Mac Studio" : "Reconnecting..."
            return "\(live) • Never acts"
        }
        return "Brain: \(controller.settings.connectionMode == .sshTunnel ? controller.settings.sshHost : controller.settings.directServerURL)"
    }
}

private struct StatusBadge: View {
    let label: String
    let color: Color

    var body: some View {
        Text(label)
            .font(.system(size: 10, weight: .semibold, design: .monospaced))
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(color.opacity(0.14))
            .foregroundStyle(color)
            .clipShape(Capsule())
            .overlay(Capsule().stroke(color.opacity(0.35), lineWidth: 1))
    }
}
