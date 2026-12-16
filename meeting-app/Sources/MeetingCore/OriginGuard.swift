import Foundation

public enum OriginGuardError: Error, LocalizedError, Equatable {
    case invalidOrigin(String)
    case egressRefused(String)

    public var errorDescription: String? {
        switch self {
        case .invalidOrigin(let msg): return "Invalid origin: \(msg)"
        case .egressRefused(let msg): return "Egress refused: \(msg)"
        }
    }
}

public struct NormalizedOrigin: Hashable, Sendable {
    public let scheme: String
    public let host: String
    public let port: Int

    public init(url: URL) throws {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
            throw OriginGuardError.invalidOrigin("URL must use http:// or https://")
        }
        guard url.user == nil && url.password == nil else {
            throw OriginGuardError.invalidOrigin("URL must not contain credentials")
        }
        guard let rawHost = url.host, !rawHost.isEmpty else {
            throw OriginGuardError.invalidOrigin("URL must contain a host")
        }
        self.scheme = scheme
        self.host = rawHost.trimmingCharacters(in: CharacterSet(charactersIn: "[]")).lowercased()
        self.port = url.port ?? (scheme == "https" ? 443 : 80)
    }
}

/// Enforces that MeetingClient sends audio/requests ONLY to the configured brain origin or literal loopback.
public struct OriginGuard: Sendable {
    public let allowed: Set<NormalizedOrigin>

    public init(allowedURLs: [URL]) throws {
        var set = Set<NormalizedOrigin>()
        for u in allowedURLs {
            set.insert(try NormalizedOrigin(url: u))
        }
        self.allowed = set
    }

    public static func isLiteralLoopback(_ host: String) -> Bool {
        let bare = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]")).lowercased()
        if bare == "::1" || bare == "0:0:0:0:0:0:0:1" {
            return true
        }
        let parts = bare.split(separator: ".")
        if parts.count == 4, let first = Int(parts[0]), first == 127 {
            return parts.allSatisfy { Int($0).map { $0 >= 0 && $0 <= 255 } ?? false }
        }
        return false
    }

    public func check(_ url: URL) throws {
        let origin: NormalizedOrigin
        do {
            origin = try NormalizedOrigin(url: url)
        } catch {
            throw OriginGuardError.egressRefused(error.localizedDescription)
        }
        if allowed.contains(origin) || Self.isLiteralLoopback(origin.host) {
            return
        }
        throw OriginGuardError.egressRefused("\(origin.scheme)://\(origin.host):\(origin.port) is not allowed")
    }
}
