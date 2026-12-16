import Foundation
import Security

public enum ConnectionMode: String, CaseIterable, Codable, Sendable {
    case sshTunnel = "ssh"
    case direct = "direct"

    public var label: String {
        switch self {
        case .sshTunnel: return "SSH Tunnel (Recommended)"
        case .direct: return "Direct Tailscale URL"
        }
    }
}

public enum AudioCaptureMode: String, CaseIterable, Codable, Sendable {
    case systemAndMic = "mac"
    case blackHoleAndMic = "blackhole"
    case micOnly = "mic"

    public var label: String {
        switch self {
        case .systemAndMic: return "System Audio + Mic (ScreenCaptureKit)"
        case .blackHoleAndMic: return "BlackHole + Mic"
        case .micOnly: return "Microphone Only"
        }
    }
}

public struct MeetingSettings: Equatable, Sendable {
    public var connectionMode: ConnectionMode
    public var sshHost: String
    public var remotePort: Int
    public var directServerURL: String
    public var audioMode: AudioCaptureMode
    public var chunkSeconds: Double
    public var silenceRMS: Double
    public var showFloatingPill: Bool
    public var detectMeetingApps: Bool

    public init(
        connectionMode: ConnectionMode = .sshTunnel,
        sshHost: String = "mskepner@100.91.1.5",
        remotePort: Int = 8790,
        directServerURL: String = "http://100.91.1.5:8790",
        audioMode: AudioCaptureMode = .systemAndMic,
        chunkSeconds: Double = 8.0,
        silenceRMS: Double = 50.0,
        showFloatingPill: Bool = true,
        detectMeetingApps: Bool = true
    ) {
        self.connectionMode = connectionMode
        self.sshHost = sshHost
        self.remotePort = remotePort
        self.directServerURL = directServerURL
        self.audioMode = audioMode
        self.chunkSeconds = chunkSeconds
        self.silenceRMS = silenceRMS
        self.showFloatingPill = showFloatingPill
        self.detectMeetingApps = detectMeetingApps
    }

    private enum Keys {
        static let connectionMode = "meeting.connectionMode"
        static let sshHost = "meeting.sshHost"
        static let remotePort = "meeting.remotePort"
        static let directServerURL = "meeting.directServerURL"
        static let audioMode = "meeting.audioMode"
        static let chunkSeconds = "meeting.chunkSeconds"
        static let silenceRMS = "meeting.silenceRMS"
        static let showFloatingPill = "meeting.showFloatingPill"
        static let detectMeetingApps = "meeting.detectMeetingApps"
    }

    public static func load(from defaults: UserDefaults = .standard) -> MeetingSettings {
        var s = MeetingSettings()
        if let raw = defaults.string(forKey: Keys.connectionMode), let m = ConnectionMode(rawValue: raw) {
            s.connectionMode = m
        }
        if let host = defaults.string(forKey: Keys.sshHost), !host.isEmpty {
            s.sshHost = host
        }
        let port = defaults.integer(forKey: Keys.remotePort)
        if port > 0 && port <= 65535 {
            s.remotePort = port
        }
        if let direct = defaults.string(forKey: Keys.directServerURL), !direct.isEmpty {
            s.directServerURL = direct
        }
        if let raw = defaults.string(forKey: Keys.audioMode), let m = AudioCaptureMode(rawValue: raw) {
            s.audioMode = m
        }
        let chunk = defaults.double(forKey: Keys.chunkSeconds)
        if chunk >= 2.0 && chunk <= 30.0 {
            s.chunkSeconds = chunk
        }
        if defaults.object(forKey: Keys.silenceRMS) != nil {
            s.silenceRMS = max(0.0, defaults.double(forKey: Keys.silenceRMS))
        }
        if defaults.object(forKey: Keys.showFloatingPill) != nil {
            s.showFloatingPill = defaults.bool(forKey: Keys.showFloatingPill)
        }
        if defaults.object(forKey: Keys.detectMeetingApps) != nil {
            s.detectMeetingApps = defaults.bool(forKey: Keys.detectMeetingApps)
        }
        return s
    }

    public func save(to defaults: UserDefaults = .standard) {
        defaults.set(connectionMode.rawValue, forKey: Keys.connectionMode)
        defaults.set(sshHost, forKey: Keys.sshHost)
        defaults.set(remotePort, forKey: Keys.remotePort)
        defaults.set(directServerURL, forKey: Keys.directServerURL)
        defaults.set(audioMode.rawValue, forKey: Keys.audioMode)
        defaults.set(chunkSeconds, forKey: Keys.chunkSeconds)
        defaults.set(silenceRMS, forKey: Keys.silenceRMS)
        defaults.set(showFloatingPill, forKey: Keys.showFloatingPill)
        defaults.set(detectMeetingApps, forKey: Keys.detectMeetingApps)
    }
}

public enum KeychainTokenStore {
    public static let service = "com.freefall.meeting"
    public static let account = "shared-bearer-token"

    public static func readToken() -> String? {
        if let env = ProcessInfo.processInfo.environment["FREEFALL_MEETING_TOKEN"], env.count >= 32 {
            return env
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess, let data = result as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    @discardableResult
    public static func saveToken(_ token: String) -> Bool {
        guard let data = token.data(using: .utf8) else { return false }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
        var attrs = query
        attrs[kSecValueData as String] = data
        attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(attrs as CFDictionary, nil) == errSecSuccess
    }

    public static func generateToken() -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        _ = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        return Data(bytes)
            .base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}
