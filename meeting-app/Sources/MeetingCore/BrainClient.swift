import Foundation

public struct MeetingAction: Codable, Identifiable, Equatable, Sendable {
    public let id: Int
    public let kind: String
    public let title: String
    public let details: String
    public let state: String
    public let owner: String?
    public let to: [String]?
    public let fromCommand: Bool?
    public let draftPath: String?
    public let logPath: String?
    public let error: String?
    public let safetyVerdict: String?
    public let safetyReason: String?

    enum CodingKeys: String, CodingKey {
        case id, kind, title, details, state, owner, to, error
        case fromCommand = "from_command"
        case draftPath = "draft_path"
        case logPath = "log_path"
        case safetyVerdict = "safety_verdict"
        case safetyReason = "safety_reason"
    }

    public var isWaitingApproval: Bool {
        state == "proposed" || state == "draft_ready"
    }
}

public struct BrainHealth: Codable, Equatable, Sendable {
    public let ok: Bool
    public let idle: Bool
    public let pendingAudio: Int
    public let activeWorkers: Int

    enum CodingKeys: String, CodingKey {
        case ok, idle
        case pendingAudio = "pending_audio"
        case activeWorkers = "active_workers"
    }
}

public struct CalendarAttendee: Codable, Equatable, Sendable {
    public let name: String
    public let email: String?
    public let organizer: Bool?
}

public struct CalendarEvent: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let title: String
    public let start: String
    public let end: String
    public let attendees: [CalendarAttendee]
    public let attendeeCount: Int
    public let conferenceURL: String
    public let location: String
    public let isNow: Bool
    public let minutesUntil: Int

    enum CodingKeys: String, CodingKey {
        case id, title, start, end, attendees, location
        case attendeeCount = "attendee_count"
        case conferenceURL = "conference_url"
        case isNow = "is_now"
        case minutesUntil = "minutes_until"
    }
}

public struct CalendarUpcoming: Codable, Equatable, Sendable {
    public let enabled: Bool
    public let events: [CalendarEvent]
    public let active: CalendarEvent?
    public let error: String?
}

public struct FactCheckItem: Codable, Identifiable, Equatable, Sendable {
    public let id: Int
    public let speaker: String
    public let verdict: String
    public let claim: String
    public let check: String
    public let whisper: String?
}

public struct CoachCueEvent: Codable, Identifiable, Equatable, Sendable {
    public let id: Int
    public let mode: String
    public let kind: String
    public let text: String
}

public struct SSEMessage: Sendable {
    public let id: Int?
    public let event: String
    public let data: Data
}

private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        // Refuse all redirects so traffic can never bounce to another host.
        completionHandler(nil)
    }
}

public enum BrainClientError: Error, LocalizedError {
    case invalidToken
    case badStatus(Int, String)
    case invalidURL

    public var errorDescription: String? {
        switch self {
        case .invalidToken: return "Shared meeting token must be at least 32 characters."
        case .badStatus(let code, let msg): return "Brain returned HTTP \(code): \(msg)"
        case .invalidURL: return "Invalid brain URL."
        }
    }
}

/// Pure-Swift HTTP client for the meeting-mode brain server, protected by `OriginGuard`.
public final class BrainClient: @unchecked Sendable {
    public let baseURL: URL
    public let token: String
    public let guardPolicy: OriginGuard
    private let session: URLSession
    private let delegate = NoRedirectDelegate()
    private let openedLock = NSLock()
    private var openedEmailIDs = Set<Int>()
    public var silenceRMS: Double

    public init(baseURL: URL, token: String, silenceRMS: Double = 50.0) throws {
        guard token.count >= 32 else { throw BrainClientError.invalidToken }
        self.baseURL = baseURL
        self.token = token
        self.silenceRMS = silenceRMS
        self.guardPolicy = try OriginGuard(allowedURLs: [baseURL])

        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]  // Never leak audio through system proxies.
        cfg.timeoutIntervalForRequest = 30
        cfg.timeoutIntervalForResource = 60
        self.session = URLSession(configuration: cfg, delegate: delegate, delegateQueue: nil)
    }

    public func panelBootstrapURL(view: String? = nil) -> URL {
        var comps = URLComponents(url: baseURL.appendingPathComponent("panel"), resolvingAgainstBaseURL: false)!
        var items = [URLQueryItem(name: "token", value: token)]
        if let view, !view.isEmpty {
            items.append(URLQueryItem(name: "view", value: view))
        }
        comps.queryItems = items
        return comps.url!
    }

    private func makeRequest(path: String, method: String = "GET", query: [URLQueryItem] = []) throws -> URLRequest {
        let base = baseURL.appendingPathComponent(path.trimmingCharacters(in: CharacterSet(charactersIn: "/")))
        var comps = URLComponents(url: base, resolvingAgainstBaseURL: false)
        if !query.isEmpty { comps?.queryItems = query }
        guard let url = comps?.url else { throw BrainClientError.invalidURL }
        try guardPolicy.check(url)
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        return req
    }

    public func checkHealth() async throws -> BrainHealth {
        let req = try makeRequest(path: "health")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(BrainHealth.self, from: data)
    }

    /// Upload one 16 kHz mono PCM16 chunk. Returns `false` if dropped (stale or below silence threshold).
    @discardableResult
    public func uploadChunk(_ chunk: AudioChunk) async throws -> Bool {
        if Date().timeIntervalSince(chunk.capturedAt) > 120.0 {
            return false
        }
        if silenceRMS > 0 && !chunk.ptt && !chunk.isPartial && PCMResampler.rms(pcm16: chunk.pcm16) < silenceRMS {
            return false
        }
        var req = try makeRequest(
            path: "audio",
            method: "POST",
            query: [
                URLQueryItem(name: "source", value: chunk.source),
                URLQueryItem(name: "t", value: String(format: "%.3f", chunk.tStart)),
                URLQueryItem(name: "ptt", value: chunk.ptt ? "1" : "0"),
                URLQueryItem(name: "partial", value: chunk.isPartial ? "1" : "0"),
            ]
        )
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        req.httpBody = chunk.pcm16

        if chunk.isPartial {
            // Partials are best-effort live previews: never retry or stall finalized audio.
            let (_, resp) = try await session.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        }

        let backoffs: [UInt64] = [200_000_000, 500_000_000, 1_000_000_000]
        for attempt in 0...backoffs.count {
            if Date().timeIntervalSince(chunk.capturedAt) > 120.0 {
                return false
            }
            do {
                let (data, resp) = try await session.data(for: req)
                if let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) {
                    return true
                }
                if let http = resp as? HTTPURLResponse, http.statusCode < 500 {
                    throw BrainClientError.badStatus(http.statusCode, String(data: data, encoding: .utf8) ?? "")
                }
            } catch let err as OriginGuardError {
                throw err
            } catch {
                if attempt == backoffs.count { throw error }
            }
            if attempt < backoffs.count {
                try await Task.sleep(nanoseconds: backoffs[attempt])
            }
        }
        return false
    }

    public func fetchActions() async throws -> [MeetingAction] {
        struct Wrapper: Decodable { let actions: [MeetingAction] }
        let req = try makeRequest(path: "actions")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).actions
    }

    public func fetchNotes() async throws -> [String] {
        struct Wrapper: Decodable { let lines: [String] }
        let req = try makeRequest(path: "notes")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).lines
    }

    public func approveAction(id: Int) async throws -> MeetingAction {
        try await mutateAction(id: id, op: "approve")
    }

    public func rejectAction(id: Int) async throws -> MeetingAction {
        try await mutateAction(id: id, op: "reject")
    }

    public func markDone(id: Int) async throws -> MeetingAction {
        try await mutateAction(id: id, op: "done")
    }

    private func mutateAction(id: Int, op: String) async throws -> MeetingAction {
        struct Wrapper: Decodable { let action: MeetingAction }
        let req = try makeRequest(path: "actions/\(id)/\(op)", method: "POST")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).action
    }

    public func flush() async throws {
        let req = try makeRequest(path: "flush", method: "POST")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
    }

    @discardableResult
    public func startNewSession() async throws -> String {
        struct Wrapper: Decodable { let session: String }
        let req = try makeRequest(path: "session/new", method: "POST")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).session
    }

    @discardableResult
    public func endSession() async throws -> String {
        struct Wrapper: Decodable { let summary: String }
        let req = try makeRequest(path: "session/end", method: "POST")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).summary
    }

    public func generateSummary() async throws -> String {
        struct Wrapper: Decodable { let summary: String }
        let req = try makeRequest(path: "summary", method: "POST")
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).summary
    }

    public func fetchUpcomingCalendar(refresh: Bool = false) async throws -> CalendarUpcoming {
        let req = try makeRequest(
            path: "calendar/upcoming",
            query: refresh ? [URLQueryItem(name: "refresh", value: "1")] : []
        )
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(CalendarUpcoming.self, from: data)
    }

    @discardableResult
    public func setCoachMode(_ mode: String) async throws -> String {
        struct Wrapper: Decodable { let mode: String }
        var req = try makeRequest(path: "coach/mode", method: "POST")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["mode": mode])
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).mode
    }

    public func nudgeCoach(mode: String? = nil) async throws -> CoachCueEvent? {
        struct Wrapper: Decodable { let cue: CoachCueEvent? }
        var req = try makeRequest(path: "coach/nudge", method: "POST")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: Any] = mode.map { ["mode": $0] } ?? [:]
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, resp) = try await session.data(for: req)
        try ensureOK(resp, data)
        return try JSONDecoder().decode(Wrapper.self, from: data).cue
    }

    /// Download any approved email drafts to a mode-0600 `.eml` file, open locally via `openDraft`, and mark `done`.
    @discardableResult
    public func processApprovedEmailDrafts(
        draftDir: URL,
        openDraft: (URL) throws -> Void
    ) async throws -> [Int] {
        let actions = try await fetchActions()
        var completed: [Int] = []
        for action in actions where action.kind == "email" && action.state == "approved" {
            let already: Bool = openedLock.withLock {
                if openedEmailIDs.contains(action.id) { return true }
                openedEmailIDs.insert(action.id)
                return false
            }
            if already { continue }

            do {
                let req = try makeRequest(path: "actions/\(action.id)/draft")
                let (data, resp) = try await session.data(for: req)
                try ensureOK(resp, data)

                try FileManager.default.createDirectory(
                    at: draftDir,
                    withIntermediateDirectories: true,
                    attributes: [.posixPermissions: 0o700]
                )
                let fileURL = draftDir.appendingPathComponent("email-\(action.id).eml")
                try data.write(to: fileURL, options: .atomic)
                try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: fileURL.path)

                try openDraft(fileURL)
                _ = try await markDone(id: action.id)
                completed.append(action.id)
            } catch {
                openedLock.withLock { _ = openedEmailIDs.remove(action.id) }
                throw error
            }
        }
        return completed
    }

    private func ensureOK(_ resp: URLResponse, _ data: Data) throws {
        guard let http = resp as? HTTPURLResponse else {
            throw BrainClientError.badStatus(0, "non-HTTP response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let text = String(data: data, encoding: .utf8) ?? ""
            throw BrainClientError.badStatus(http.statusCode, text)
        }
    }

    public func invalidate() {
        session.invalidateAndCancel()
    }
}

/// Long-lived Server-Sent Events stream (`GET /events`) using `URLSessionDataDelegate`.
public final class SSEStreamClient: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    private let baseURL: URL
    private let token: String
    private let guardPolicy: OriginGuard
    private let onMessage: (SSEMessage) -> Void
    private let onStateChange: (Bool) -> Void

    private var session: URLSession?
    private var task: URLSessionDataTask?
    private var buffer = Data()
    private var lastEventID: Int?
    private var stopped = false
    private let lock = NSLock()

    public init(
        baseURL: URL,
        token: String,
        onMessage: @escaping (SSEMessage) -> Void,
        onStateChange: @escaping (Bool) -> Void
    ) throws {
        self.baseURL = baseURL
        self.token = token
        self.guardPolicy = try OriginGuard(allowedURLs: [baseURL])
        self.onMessage = onMessage
        self.onStateChange = onStateChange
        super.init()
    }

    public func start() {
        lock.lock()
        stopped = false
        lock.unlock()
        connect()
    }

    public func stop() {
        lock.lock()
        stopped = true
        let t = task
        let s = session
        task = nil
        session = nil
        lock.unlock()
        t?.cancel()
        s?.invalidateAndCancel()
        onStateChange(false)
    }

    private func connect() {
        lock.lock()
        if stopped { lock.unlock(); return }
        let lastID = lastEventID
        lock.unlock()

        let url = baseURL.appendingPathComponent("events")
        do {
            try guardPolicy.check(url)
        } catch {
            onStateChange(false)
            return
        }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.connectionProxyDictionary = [:]
        cfg.timeoutIntervalForRequest = 300
        cfg.timeoutIntervalForResource = 0
        let sess = URLSession(configuration: cfg, delegate: self, delegateQueue: nil)

        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        if let lastID {
            req.setValue(String(lastID), forHTTPHeaderField: "Last-Event-ID")
        }

        let dataTask = sess.dataTask(with: req)
        lock.lock()
        self.session?.invalidateAndCancel()
        self.session = sess
        self.task = dataTask
        self.buffer = Data()
        lock.unlock()
        dataTask.resume()
    }

    public func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        if let http = response as? HTTPURLResponse, http.statusCode == 200 {
            onStateChange(true)
            completionHandler(.allow)
        } else {
            onStateChange(false)
            completionHandler(.cancel)
        }
    }

    public func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        buffer.append(data)
        let separator = Data("\n\n".utf8)
        while let range = buffer.range(of: separator) {
            let frame = buffer.subdata(in: 0..<range.lowerBound)
            buffer.removeSubrange(0..<range.upperBound)
            parseFrame(frame)
        }
    }

    public func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        onStateChange(false)
        lock.lock()
        let isStopped = stopped
        lock.unlock()
        if !isStopped {
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 2.0) { [weak self] in
                self?.connect()
            }
        }
    }

    private func parseFrame(_ frame: Data) {
        guard let text = String(data: frame, encoding: .utf8) else { return }
        var id: Int?
        var event = "message"
        var dataLines: [String] = []
        for rawLine in text.components(separatedBy: .newlines) {
            if rawLine.isEmpty || rawLine.hasPrefix(":") { continue }
            if let colon = rawLine.firstIndex(of: ":") {
                let key = rawLine[..<colon].trimmingCharacters(in: .whitespaces)
                let val = rawLine[rawLine.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                if key == "id", let parsed = Int(val) {
                    id = parsed
                } else if key == "event" {
                    event = val
                } else if key == "data" {
                    dataLines.append(val)
                }
            }
        }
        guard !dataLines.isEmpty else { return }
        if let id {
            lock.lock()
            lastEventID = id
            lock.unlock()
        }
        let payload = Data(dataLines.joined(separator: "\n").utf8)
        onMessage(SSEMessage(id: id, event: event, data: payload))
    }
}

private extension NSLock {
    func withLock<T>(_ body: () throws -> T) rethrows -> T {
        lock()
        defer { unlock() }
        return try body()
    }
}
