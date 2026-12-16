import AppKit
import MeetingCore
import SwiftUI

struct SettingsView: View {
    @ObservedObject var controller: MeetingController

    @State private var draft: MeetingSettings
    @State private var token: String
    @State private var testStatus: String = ""
    @State private var isTesting = false
    @State private var savedNote = false

    init(controller: MeetingController) {
        self.controller = controller
        _draft = State(initialValue: controller.settings)
        _token = State(initialValue: KeychainTokenStore.readToken() ?? "")
    }

    var body: some View {
        Form {
            Section("Mac Studio Brain Connection") {
                Picker("Mode", selection: $draft.connectionMode) {
                    ForEach(ConnectionMode.allCases, id: \.self) { mode in
                        Text(mode.label).tag(mode)
                    }
                }
                if draft.connectionMode == .sshTunnel {
                    TextField("SSH Host", text: $draft.sshHost, prompt: Text("mskepner@100.91.1.5"))
                    TextField("Remote Port", value: $draft.remotePort, format: .number)
                } else {
                    TextField("Brain URL", text: $draft.directServerURL, prompt: Text("http://100.91.1.5:8790"))
                }
            }

            Section("Shared Bearer Token (~/.config/freefall/meeting.token)") {
                HStack {
                    SecureField("32+ character token", text: $token)
                    Button("Generate") {
                        token = KeychainTokenStore.generateToken()
                    }
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(token, forType: .string)
                    }
                    .disabled(token.isEmpty)
                }
                Text("Stored owner-only (chmod 600) in ~/.config/freefall/meeting.token (never in config.toml).")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Section("Audio & UX") {
                Picker("Audio Source", selection: $draft.audioMode) {
                    ForEach(AudioCaptureMode.allCases, id: \.self) { mode in
                        Text(mode.label).tag(mode)
                    }
                }
                HStack {
                    Text("Chunk Interval: \(Int(draft.chunkSeconds))s")
                    Slider(value: $draft.chunkSeconds, in: 4...15, step: 1)
                }
                HStack {
                    Text("Silence Gate RMS: \(Int(draft.silenceRMS))")
                    Slider(value: $draft.silenceRMS, in: 0...250, step: 10)
                }
                Toggle("Show floating pill while recording", isOn: $draft.showFloatingPill)
                Toggle("Prompt when Zoom / Teams call starts", isOn: $draft.detectMeetingApps)
            }

            HStack {
                Button(isTesting ? "Testing..." : "Test Connection") {
                    isTesting = true
                    testStatus = ""
                    let s = draft
                    let t = token
                    Task {
                        testStatus = await controller.testConnection(settings: s, token: t)
                        isTesting = false
                    }
                }
                .disabled(isTesting)

                Spacer()

                if savedNote {
                    Text("Saved")
                        .font(.caption)
                        .foregroundStyle(.green)
                }

                Button("Save") {
                    controller.saveSettings(draft)
                    if !token.isEmpty {
                        KeychainTokenStore.saveToken(token)
                    }
                    savedNote = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) { savedNote = false }
                }
                .buttonStyle(.borderedProminent)
            }

            if !testStatus.isEmpty {
                Text(testStatus)
                    .font(.caption)
                    .foregroundStyle(testStatus.contains("Connected") ? .green : .red)
            }
        }
        .formStyle(.grouped)
        .padding(8)
        .frame(width: 480, height: 470)
    }
}
