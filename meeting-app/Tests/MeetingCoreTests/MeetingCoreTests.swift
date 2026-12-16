import Foundation
import XCTest
@testable import MeetingCore

final class MeetingCoreTests: XCTestCase {
    func testOriginGuardAllowsConfiguredAndLoopbackRefusesExternal() throws {
        let allowed = URL(string: "http://100.91.1.5:8790")!
        let policy = try OriginGuard(allowedURLs: [allowed])

        XCTAssertNoThrow(try policy.check(URL(string: "http://100.91.1.5:8790/audio?source=me")!))
        XCTAssertNoThrow(try policy.check(URL(string: "http://127.0.0.1:18790/health")!))
        XCTAssertNoThrow(try policy.check(URL(string: "http://[::1]:8790/health")!))

        XCTAssertThrowsError(try policy.check(URL(string: "https://api.openai.com/v1/chat/completions")!)) { err in
            XCTAssertTrue(err is OriginGuardError)
        }
        XCTAssertThrowsError(try policy.check(URL(string: "http://100.91.1.5:9999/health")!))
        XCTAssertThrowsError(try policy.check(URL(string: "http://localhost:8790/health")!))
    }

    func testPCMResamplerAndRMS() {
        // 48 kHz -> 16 kHz (3:1 downsample) of 4800 frames (0.1 s) -> 1600 frames (3200 bytes)
        let srcFrames = 4800
        let quiet = [Float](repeating: 0.0, count: srcFrames)
        let quietPCM = quiet.withUnsafeBufferPointer {
            PCMResampler.float32ToPCM16Mono16k(samples: $0, channels: 1, sourceRate: 48_000)
        }
        XCTAssertEqual(quietPCM.count, 3200)
        XCTAssertEqual(PCMResampler.rms(pcm16: quietPCM), 0.0, accuracy: 0.001)

        var tone = [Float](repeating: 0.0, count: srcFrames)
        for i in 0..<srcFrames {
            tone[i] = (i % 2 == 0) ? 0.25 : -0.25
        }
        let tonePCM = tone.withUnsafeBufferPointer {
            PCMResampler.float32ToPCM16Mono16k(samples: $0, channels: 1, sourceRate: 48_000)
        }
        XCTAssertEqual(tonePCM.count, 3200)
        XCTAssertGreaterThan(PCMResampler.rms(pcm16: tonePCM), 100.0)
        XCTAssertGreaterThan(PCMResampler.normalizedLevel(pcm16: tonePCM), 0.0)
    }

    func testChunkAccumulatorSlicesAndTagsPTT() {
        let acc = ChunkAccumulator(source: "me", chunkSeconds: 1.0)
        let halfSec = Data(repeating: 1, count: 16_000)  // 0.5 s of 16 kHz PCM16
        XCTAssertTrue(acc.append(pcm16: halfSec, ptt: false).isEmpty)
        let chunks = acc.append(pcm16: halfSec, ptt: true)
        XCTAssertEqual(chunks.count, 1)
        XCTAssertEqual(chunks[0].source, "me")
        XCTAssertEqual(chunks[0].pcm16.count, 32_000)
        XCTAssertTrue(chunks[0].ptt)

        // Room accumulator never marks ptt=true.
        let roomAcc = ChunkAccumulator(source: "room", chunkSeconds: 1.0)
        let roomChunks = roomAcc.append(pcm16: Data(repeating: 2, count: 32_000), ptt: true)
        XCTAssertEqual(roomChunks.count, 1)
        XCTAssertFalse(roomChunks[0].ptt)
    }

    func testSSHTunnelArgumentsAndPortAllocation() throws {
        let port = try SSHTunnelManager.allocateFreeLoopbackPort()
        XCTAssertGreaterThan(port, 0)
        let args = SSHTunnelManager.buildArguments(sshHost: "mskepner@100.91.1.5", localPort: port, remotePort: 8790)
        XCTAssertTrue(args.contains("-N"))
        XCTAssertTrue(args.contains("127.0.0.1:\(port):127.0.0.1:8790"))
        XCTAssertEqual(args.last, "mskepner@100.91.1.5")
    }

    func testSettingsPersistenceRoundTrip() {
        let suiteName = "com.freefall.meeting.test.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let orig = MeetingSettings(
            connectionMode: .direct,
            sshHost: "alice@100.64.0.2",
            remotePort: 8795,
            directServerURL: "http://100.64.0.2:8795",
            audioMode: .blackHoleAndMic,
            chunkSeconds: 6.0,
            silenceRMS: 80.0,
            showFloatingPill: false,
            detectMeetingApps: false
        )
        orig.save(to: defaults)
        let loaded = MeetingSettings.load(from: defaults)
        XCTAssertEqual(loaded, orig)
    }

    func testTokenGeneratorProduces32PlusChars() {
        let tok = KeychainTokenStore.generateToken()
        XCTAssertGreaterThanOrEqual(tok.count, 32)
        XCTAssertFalse(tok.contains("+"))
        XCTAssertFalse(tok.contains("/"))
    }

    func testSwiftBrainClientAndSSEAgainstPythonServer() async throws {
        // Locate repo .venv/bin/python relative to meeting-app/Tests/MeetingCoreTests/
        let repoRoot = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        let py = repoRoot.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: py.path) else {
            throw XCTSkip("repo .venv/bin/python not present")
        }

        let port = try SSHTunnelManager.allocateFreeLoopbackPort()
        let token = KeychainTokenStore.generateToken()
        let notesDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("swift-meeting-e2e-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: notesDir) }

        let proc = Process()
        proc.executableURL = py
        proc.arguments = [
            "-m", "freefall.cli", "meeting", "serve",
            "--host", "127.0.0.1",
            "--port", String(port),
            "--stt", "fake:hello from swift client",
            "--notes-dir", notesDir.path,
        ]
        var env = ProcessInfo.processInfo.environment
        env["FREEFALL_MEETING_TOKEN"] = token
        proc.environment = env
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try proc.run()
        defer {
            if proc.isRunning {
                proc.terminate()
                proc.waitUntilExit()
            }
        }

        let baseURL = URL(string: "http://127.0.0.1:\(port)")!
        let client = try BrainClient(baseURL: baseURL, token: token, silenceRMS: 50.0)
        defer { client.invalidate() }

        // Wait up to 4s for Python brain to listen
        var healthy = false
        for _ in 0..<40 {
            if let h = try? await client.checkHealth(), h.ok {
                healthy = true
                break
            }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        XCTAssertTrue(healthy, "Python meeting brain did not become healthy")

        // Connect SSE stream and capture live segment event
        let gotSegment = expectation(description: "SSE segment event received")
        let sse = try SSEStreamClient(
            baseURL: baseURL,
            token: token,
            onMessage: { msg in
                if msg.event == "segment" {
                    gotSegment.fulfill()
                }
            },
            onStateChange: { _ in }
        )
        sse.start()
        defer { sse.stop() }
        try await Task.sleep(nanoseconds: 150_000_000)

        // Quiet non-PTT chunk is dropped by Swift client silence gate
        let silent = Data(repeating: 0, count: 3200)
        let sentSilent = try await client.uploadChunk(AudioChunk(source: "me", tStart: 0.0, pcm16: silent, ptt: false))
        XCTAssertFalse(sentSilent)

        // Non-silent audio chunk uploads and triggers Python transcription + SSE segment push
        var tone = [Int16](repeating: 0, count: 16_000)
        for i in 0..<tone.count { tone[i] = (i % 2 == 0) ? 1200 : -1200 }
        let pcm = tone.withUnsafeBufferPointer { Data(bytes: $0.baseAddress!, count: $0.count * 2) }
        let sentTone = try await client.uploadChunk(AudioChunk(source: "me", tStart: 1.0, pcm16: pcm, ptt: false))
        XCTAssertTrue(sentTone)

        await fulfillment(of: [gotSegment], timeout: 5.0)
        let notes = try await client.fetchNotes()
        XCTAssertTrue(notes.contains { $0.contains("Me: hello from swift") }, "notes: \(notes)")

        // Session lifecycle + history bootstrap URL
        let historyURL = client.panelBootstrapURL(view: "history")
        XCTAssertTrue(historyURL.absoluteString.contains("view=history"))
        let nextSession = try await client.startNewSession()
        XCTAssertFalse(nextSession.isEmpty)
        _ = try await client.endSession()
    }

    func testSpeechEndpointBufferEmitsPartialsAndFinalizesOnPause() {
        let vad = SpeechEndpointBuffer(
            source: "me",
            speechThreshold: 100.0,
            pauseSeconds: 0.4,
            maxUtteranceSeconds: 5.0,
            partialIntervalSeconds: 0.6,
            preRollSeconds: 0.2
        )
        let silentFrame = Data(repeating: 0, count: 6400)  // 0.2s silence
        var loudSamples = [Int16](repeating: 0, count: 3200)  // 0.2s speech
        for i in 0..<loudSamples.count { loudSamples[i] = (i % 2 == 0) ? 1500 : -1500 }
        let loudFrame = loudSamples.withUnsafeBufferPointer { Data(bytes: $0.baseAddress!, count: $0.count * 2) }

        // Pure silence emits nothing (only fills pre-roll)
        XCTAssertTrue(vad.append(pcm16: silentFrame, ptt: false).isEmpty)
        XCTAssertTrue(vad.append(pcm16: silentFrame, ptt: false).isEmpty)

        // 0.8s of speech -> should emit at least one partial preview
        var partials: [AudioChunk] = []
        for _ in 0..<4 {
            partials.append(contentsOf: vad.append(pcm16: loudFrame, ptt: false))
        }
        XCTAssertTrue(partials.contains { $0.isPartial }, "expected mid-sentence partial")

        // 0.4s of trailing silence -> finalizes immediately with isPartial=false and includes pre-roll
        var finals: [AudioChunk] = []
        finals.append(contentsOf: vad.append(pcm16: silentFrame, ptt: false))
        finals.append(contentsOf: vad.append(pcm16: silentFrame, ptt: false))
        XCTAssertEqual(finals.count, 1)
        XCTAssertFalse(finals[0].isPartial)
        XCTAssertGreaterThan(finals[0].pcm16.count, loudFrame.count * 4)  // includes pre-roll
    }
}
