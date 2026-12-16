import AppKit
import Foundation
import MeetingCore
import SwiftUI

@MainActor
final class MeetingController: ObservableObject {
    @Published var settings: MeetingSettings
    @Published var isRecording = false
    @Published var isConnecting = false
    @Published var isPTTActive = false
    @Published var micLevel: Double = 0.0
    @Published var elapsedSeconds: Int = 0
    @Published var activityText: String = "Idle"
    @Published var sseConnected = false
    @Published var actions: [MeetingAction] = []
    @Published var lastError: String?
    @Published var statusMessage: String?
    @Published var needsScreenRecordingPermission = false

    private var tunnel: SSHTunnelManager?
    private var brainClient: BrainClient?
    private var idleTunnel: SSHTunnelManager?
    private var idleClient: BrainClient?
    private var sseClient: SSEStreamClient?
    private var audioEngine: AudioCaptureEngine?
    private var elapsedTimer: Timer?
    private var emailPollTimer: Timer?
    private var sessionStart: Date?

    private let pttLock = NSLock()
    private var pttFlag = false

    var onStatusChanged: (() -> Void)?
    var onOpenPanelRequested: ((URL) -> Void)?

    init() {
        self.settings = MeetingSettings.load()
    }

    var waitingActions: [MeetingAction] {
        actions.filter(\.isWaitingApproval)
    }

    var elapsedFormatted: String {
        let m = elapsedSeconds / 60
        let s = elapsedSeconds % 60
        return String(format: "%02d:%02d", m, s)
    }

    func saveSettings(_ updated: MeetingSettings) {
        self.settings = updated
        updated.save()
    }

    func toggleRecording() {
        if isRecording || isConnecting {
            Task { await stopMeeting() }
        } else {
            Task { await startMeeting() }
        }
    }

    private func setPTTFlag(_ value: Bool) {
        pttLock.lock()
        pttFlag = value
        pttLock.unlock()
    }

    func togglePTT() {
        let next = !isPTTActive
        isPTTActive = next
        setPTTFlag(next)
        onStatusChanged?()
    }

    private func readPTTThreadSafe() -> Bool {
        pttLock.lock()
        defer { pttLock.unlock() }
        return pttFlag
    }

    func startMeeting() async {
        guard !isRecording && !isConnecting else { return }
        closeIdleConnection()
        lastError = nil
        statusMessage = nil

        guard let token = KeychainTokenStore.readToken(), token.count >= 32 else {
            lastError = "Set your 32+ character meeting token in Settings first."
            onStatusChanged?()
            return
        }

        isConnecting = true
        activityText = "Connecting to Mac Studio..."
        onStatusChanged?()

        do {
            let baseURL: URL
            switch settings.connectionMode {
            case .sshTunnel:
                let mgr = SSHTunnelManager(sshHost: settings.sshHost, remotePort: settings.remotePort)
                let url = try await Task.detached(priority: .userInitiated) {
                    try mgr.start(timeoutSeconds: 8.0)
                }.value
                self.tunnel = mgr
                baseURL = url
            case .direct:
                guard let url = URL(string: settings.directServerURL.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                    throw BrainClientError.invalidURL
                }
                baseURL = url
            }

            let client = try BrainClient(baseURL: baseURL, token: token, silenceRMS: settings.silenceRMS)
            _ = try await client.checkHealth()
            _ = try? await client.startNewSession()
            self.brainClient = client

            let initialActions = (try? await client.fetchActions()) ?? []
            self.actions = initialActions

            let sse = try SSEStreamClient(
                baseURL: baseURL,
                token: token,
                onMessage: { [weak self] msg in
                    Task { @MainActor in self?.handleSSE(msg) }
                },
                onStateChange: { [weak self] live in
                    Task { @MainActor in
                        self?.sseConnected = live
                        self?.onStatusChanged?()
                    }
                }
            )
            self.sseClient = sse
            sse.start()

            let engine = AudioCaptureEngine(
                mode: settings.audioMode,
                chunkSeconds: settings.chunkSeconds,
                silenceRMS: settings.silenceRMS,
                isPTTActive: { [weak self] in self?.readPTTThreadSafe() ?? false },
                onChunk: { [weak self] chunk in
                    Task { await self?.sendChunk(chunk) }
                },
                onMicLevel: { [weak self] lvl in
                    Task { @MainActor in self?.micLevel = lvl }
                }
            )
            let warning = try await engine.start()
            self.audioEngine = engine
            if let warning {
                self.statusMessage = warning
                self.needsScreenRecordingPermission = warning.contains("Screen Recording")
            } else {
                self.needsScreenRecordingPermission = false
            }

            self.sessionStart = Date()
            self.elapsedSeconds = 0
            self.isConnecting = false
            self.isRecording = true
            self.activityText = "Listening"
            startTimers()
            onStatusChanged?()
        } catch {
            await cleanupSession()
            self.lastError = error.localizedDescription
            self.activityText = "Idle"
            onStatusChanged?()
        }
    }

    func stopMeeting() async {
        guard isRecording || isConnecting else { return }
        activityText = "Finishing..."
        onStatusChanged?()

        if let engine = audioEngine {
            audioEngine = nil
            await engine.stop()
        }
        if let client = brainClient {
            if (try? await client.endSession()) == nil {
                try? await client.flush()
            }
            await pollEmailDrafts()
        }
        await cleanupSession()
        activityText = "Idle"
        statusMessage = "Meeting stopped. Notes & recap saved on Mac Studio."
        onStatusChanged?()
    }

    private func cleanupSession() async {
        elapsedTimer?.invalidate()
        elapsedTimer = nil
        emailPollTimer?.invalidate()
        emailPollTimer = nil

        if let engine = audioEngine {
            audioEngine = nil
            await engine.stop()
        }
        sseClient?.stop()
        sseClient = nil
        brainClient?.invalidate()
        brainClient = nil
        tunnel?.stop()
        tunnel = nil

        isRecording = false
        isConnecting = false
        sseConnected = false
        micLevel = 0.0
        isPTTActive = false
        setPTTFlag(false)
    }

    private func startTimers() {
        elapsedTimer?.invalidate()
        elapsedTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self, let start = self.sessionStart else { return }
                self.elapsedSeconds = max(0, Int(Date().timeIntervalSince(start)))
            }
        }
        emailPollTimer?.invalidate()
        emailPollTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.pollEmailDrafts()
            }
        }
    }

    private func sendChunk(_ chunk: AudioChunk) async {
        guard let client = brainClient else { return }
        do {
            _ = try await client.uploadChunk(chunk)
        } catch {
            self.lastError = error.localizedDescription
        }
    }

    private func pollEmailDrafts() async {
        guard let client = brainClient else { return }
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let draftDir = appSupport.appendingPathComponent("FreefallMeeting/Drafts", isDirectory: true)
        do {
            _ = try await client.processApprovedEmailDrafts(draftDir: draftDir) { fileURL in
                // Opens an unsent .eml draft via Launch Services (never transmits mail).
                NSWorkspace.shared.open(fileURL)
            }
        } catch {
            // Non-fatal: retried on next poll.
        }
    }

    func approveAction(id: Int) {
        guard let client = brainClient else { return }
        Task {
            do {
                let updated = try await client.approveAction(id: id)
                upsertAction(updated)
                await pollEmailDrafts()
            } catch {
                self.lastError = error.localizedDescription
            }
        }
    }

    func rejectAction(id: Int) {
        guard let client = brainClient else { return }
        Task {
            do {
                let updated = try await client.rejectAction(id: id)
                upsertAction(updated)
            } catch {
                self.lastError = error.localizedDescription
            }
        }
    }

    func shutdown() async {
        await stopMeeting()
        closeIdleConnection()
    }

    private func closeIdleConnection() {
        idleClient?.invalidate()
        idleClient = nil
        idleTunnel?.stop()
        idleTunnel = nil
    }

    func openLivePanel() {
        guard let client = brainClient else {
            lastError = "Start a meeting first to open the live panel."
            return
        }
        onOpenPanelRequested?(client.panelBootstrapURL())
    }

    func openPastMeetings() {
        if let client = brainClient {
            onOpenPanelRequested?(client.panelBootstrapURL(view: "history"))
            return
        }
        lastError = nil
        guard let token = KeychainTokenStore.readToken(), token.count >= 32 else {
            lastError = "Set your 32+ character meeting token in Settings first."
            return
        }
        statusMessage = "Connecting to Mac Studio for past meetings..."
        Task {
            if let existing = idleClient, (try? await existing.checkHealth()) != nil {
                self.statusMessage = nil
                self.onOpenPanelRequested?(existing.panelBootstrapURL(view: "history"))
                return
            }
            closeIdleConnection()
            do {
                let baseURL: URL
                switch settings.connectionMode {
                case .sshTunnel:
                    let mgr = SSHTunnelManager(sshHost: settings.sshHost, remotePort: settings.remotePort)
                    let url = try await Task.detached(priority: .userInitiated) {
                        try mgr.start(timeoutSeconds: 8.0)
                    }.value
                    self.idleTunnel = mgr
                    baseURL = url
                case .direct:
                    guard let url = URL(string: settings.directServerURL.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                        throw BrainClientError.invalidURL
                    }
                    baseURL = url
                }
                let client = try BrainClient(baseURL: baseURL, token: token, silenceRMS: settings.silenceRMS)
                _ = try await client.checkHealth()
                self.idleClient = client
                self.statusMessage = nil
                self.onOpenPanelRequested?(client.panelBootstrapURL(view: "history"))
            } catch {
                closeIdleConnection()
                self.statusMessage = nil
                self.lastError = "Could not load past meetings: \(error.localizedDescription)"
            }
        }
    }

    func openScreenRecordingSettings() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
    }

    func copyRecapToClipboard() {
        guard let client = brainClient else { return }
        statusMessage = "Generating recap..."
        Task {
            do {
                let md = try await client.generateSummary()
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(md, forType: .string)
                self.statusMessage = "Meeting recap copied to clipboard."
            } catch {
                self.lastError = error.localizedDescription
            }
        }
    }

    func testConnection(settings testSettings: MeetingSettings, token: String) async -> String {
        guard token.count >= 32 else {
            return "Token must be at least 32 characters."
        }
        var tempTunnel: SSHTunnelManager?
        defer { tempTunnel?.stop() }
        do {
            let url: URL
            switch testSettings.connectionMode {
            case .sshTunnel:
                let mgr = SSHTunnelManager(sshHost: testSettings.sshHost, remotePort: testSettings.remotePort)
                url = try await Task.detached(priority: .userInitiated) {
                    try mgr.start(timeoutSeconds: 6.0)
                }.value
                tempTunnel = mgr
            case .direct:
                guard let parsed = URL(string: testSettings.directServerURL) else {
                    return "Invalid server URL."
                }
                url = parsed
            }
            let client = try BrainClient(baseURL: url, token: token)
            defer { client.invalidate() }
            let health = try await client.checkHealth()
            return health.ok ? "Connected to Mac Studio brain (healthy)." : "Brain responded, but not healthy."
        } catch {
            return "Connection failed: \(error.localizedDescription)"
        }
    }

    private func handleSSE(_ msg: SSEMessage) {
        switch msg.event {
        case "action":
            if let action = try? JSONDecoder().decode(MeetingAction.self, from: msg.data) {
                upsertAction(action)
                if action.kind == "email" && action.state == "approved" {
                    Task { await pollEmailDrafts() }
                }
            }
        case "activity":
            if let obj = try? JSONSerialization.jsonObject(with: msg.data) as? [String: Any],
               let state = obj["state"] as? String {
                self.activityText = state == "idle" ? (isRecording ? "Listening" : "Idle") : state.capitalized
            }
        default:
            break
        }
    }

    private func upsertAction(_ item: MeetingAction) {
        if let idx = actions.firstIndex(where: { $0.id == item.id }) {
            actions[idx] = item
        } else {
            actions.insert(item, at: 0)
        }
        actions.sort { $0.id > $1.id }
        onStatusChanged?()
    }
}
