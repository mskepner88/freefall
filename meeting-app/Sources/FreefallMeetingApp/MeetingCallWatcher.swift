import AppKit
import CoreAudio
import Foundation
import UserNotifications

/// Watches for active meeting apps (Zoom, Teams, FaceTime, Webex) while the mic is in use
/// and posts a gentle macOS notification offering a one-click Start.
final class MeetingCallWatcher: NSObject, UNUserNotificationCenterDelegate {
    private static let meetingBundleIDs: Set<String> = [
        "us.zoom.xos",
        "com.microsoft.teams2",
        "com.microsoft.teams",
        "com.apple.FaceTime",
        "com.cisco.webexmeetingsapp",
    ]
    private static let categoryID = "FREEFALL_MEETING_DETECTED"
    private static let startActionID = "START_RECORDING"

    private var timer: Timer?
    private var lastPromptAt: Date = .distantPast
    private let isEnabled: () -> Bool
    private let isRecording: () -> Bool
    private let onStartRequested: () -> Void

    init(
        isEnabled: @escaping () -> Bool,
        isRecording: @escaping () -> Bool,
        onStartRequested: @escaping () -> Void
    ) {
        self.isEnabled = isEnabled
        self.isRecording = isRecording
        self.onStartRequested = onStartRequested
        super.init()
        configureNotifications()
        startPolling()
    }

    private func configureNotifications() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        let startAction = UNNotificationAction(
            identifier: Self.startActionID,
            title: "Start Recording",
            options: [.foreground]
        )
        let category = UNNotificationCategory(
            identifier: Self.categoryID,
            actions: [startAction],
            intentIdentifiers: [],
            options: []
        )
        center.setNotificationCategories([category])
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    private func startPolling() {
        timer = Timer.scheduledTimer(withTimeInterval: 8.0, repeats: true) { [weak self] _ in
            self?.checkForMeetingCall()
        }
    }

    private func checkForMeetingCall() {
        guard isEnabled(), !isRecording() else { return }
        guard Date().timeIntervalSince(lastPromptAt) > 300 else { return }  // at most once per 5 min
        guard Self.isAnyMicActive() else { return }
        guard let appName = Self.runningMeetingAppName() else { return }

        lastPromptAt = Date()
        guard Bundle.main.bundleIdentifier != nil else { return }
        let content = UNMutableNotificationContent()
        content.title = "\(appName) call detected"
        content.body = "Start Freefall Meeting to capture notes and action items locally?"
        content.categoryIdentifier = Self.categoryID
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        if response.actionIdentifier == Self.startActionID || response.actionIdentifier == UNNotificationDefaultActionIdentifier {
            DispatchQueue.main.async { [weak self] in
                self?.onStartRequested()
            }
        }
        completionHandler()
    }

    private static func runningMeetingAppName() -> String? {
        for app in NSWorkspace.shared.runningApplications {
            if let bid = app.bundleIdentifier, meetingBundleIDs.contains(bid) {
                return app.localizedName ?? "Meeting"
            }
        }
        return nil
    }

    private static func isAnyMicActive() -> Bool {
        var prop = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var devID = AudioDeviceID(0)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &prop, 0, nil, &size, &devID) == noErr,
              devID != 0 else {
            return false
        }
        var runProp = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyDeviceIsRunningSomewhere,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var running: UInt32 = 0
        var runSize = UInt32(MemoryLayout<UInt32>.size)
        guard AudioObjectGetPropertyData(devID, &runProp, 0, nil, &runSize, &running) == noErr else {
            return false
        }
        return running != 0
    }

    deinit {
        timer?.invalidate()
    }
}
