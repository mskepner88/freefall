import AVFoundation
import CoreAudio
import CoreMedia
import Foundation
import MeetingCore
import ScreenCaptureKit

public enum AudioCaptureError: Error, LocalizedError {
    case micPermissionDenied
    case noDisplays
    case blackHoleNotFound
    case captureStartFailed(String)

    public var errorDescription: String? {
        switch self {
        case .micPermissionDenied:
            return "Microphone permission denied. Enable Freefall Meeting in System Settings > Privacy & Security > Microphone."
        case .noDisplays:
            return "ScreenCaptureKit reported no displays."
        case .blackHoleNotFound:
            return "No BlackHole input device found. Select ScreenCaptureKit or Microphone Only in Settings."
        case .captureStartFailed(let detail):
            return "Could not start audio capture: \(detail)"
        }
    }
}

/// Captures mic (`me`) via AVAudioEngine and optionally system audio (`room`) via ScreenCaptureKit or BlackHole.
/// Never stores or transmits video frames.
final class AudioCaptureEngine: NSObject, SCStreamOutput, @unchecked Sendable {
    private let mode: AudioCaptureMode
    private let chunkSeconds: Double
    private let isPTTActive: () -> Bool
    private let onChunk: (AudioChunk) -> Void
    private let onMicLevel: (Double) -> Void

    private let sessionStart = Date()
    private let meAcc: SpeechEndpointBuffer
    private let roomAcc: SpeechEndpointBuffer

    private var micEngine: AVAudioEngine?
    private var blackHoleEngine: AVAudioEngine?
    private var scStream: SCStream?
    private let scQueue = DispatchQueue(label: "com.freefall.meeting.sck-audio")

    init(
        mode: AudioCaptureMode,
        chunkSeconds: Double,
        silenceRMS: Double = 50.0,
        isPTTActive: @escaping () -> Bool,
        onChunk: @escaping (AudioChunk) -> Void,
        onMicLevel: @escaping (Double) -> Void
    ) {
        self.mode = mode
        self.chunkSeconds = chunkSeconds
        self.isPTTActive = isPTTActive
        self.onChunk = onChunk
        self.onMicLevel = onMicLevel
        let micThreshold = max(silenceRMS, 120.0)
        let roomThreshold = max(silenceRMS, 75.0)
        let maxUtterance = max(10.0, min(max(chunkSeconds, 12.0), 16.0))
        self.meAcc = SpeechEndpointBuffer(
            source: "me",
            speechThreshold: micThreshold,
            pauseSeconds: 0.65,
            maxUtteranceSeconds: maxUtterance,
            partialIntervalSeconds: 1.2,
            sessionStart: sessionStart
        )
        self.roomAcc = SpeechEndpointBuffer(
            source: "room",
            speechThreshold: roomThreshold,
            pauseSeconds: 0.70,
            maxUtteranceSeconds: maxUtterance,
            partialIntervalSeconds: 1.3,
            sessionStart: sessionStart
        )
        super.init()
    }

    func start() async throws -> String? {
        let granted = await requestMicPermission()
        guard granted else { throw AudioCaptureError.micPermissionDenied }

        try startMicEngine()
        switch mode {
        case .systemAndMic:
            do {
                try await startScreenCaptureKitAudio()
                return nil
            } catch {
                // Screen Recording TCC declined or revoked after rebuild: keep mic recording alive!
                if (try? startBlackHoleEngine()) != nil {
                    return "Screen Recording permission needed for native system audio; using BlackHole + Mic instead."
                }
                return "Screen Recording permission needed for Room audio — recording Microphone only. Grant access in System Settings > Screen & System Audio Recording."
            }
        case .blackHoleAndMic:
            try startBlackHoleEngine()
            return nil
        case .micOnly:
            return nil
        }
    }

    func stop() async {
        if let eng = micEngine {
            eng.inputNode.removeTap(onBus: 0)
            eng.stop()
            micEngine = nil
        }
        if let eng = blackHoleEngine {
            eng.inputNode.removeTap(onBus: 0)
            eng.stop()
            blackHoleEngine = nil
        }
        if let stream = scStream {
            scStream = nil
            try? await stream.stopCapture()
        }
        if let rem = meAcc.flush() { onChunk(rem) }
        if let rem = roomAcc.flush() { onChunk(rem) }
        onMicLevel(0.0)
    }

    private func requestMicPermission() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { cont in
                AVCaptureDevice.requestAccess(for: .audio) { ok in
                    cont.resume(returning: ok)
                }
            }
        default:
            return false
        }
    }

    private func startMicEngine() throws {
        let engine = AVAudioEngine()
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 && format.channelCount > 0 else {
            throw AudioCaptureError.captureStartFailed("No active microphone input format")
        }

        input.installTap(onBus: 0, bufferSize: 4096, format: format) { [weak self] buffer, _ in
            guard let self, let channelData = buffer.floatChannelData else { return }
            let frames = Int(buffer.frameLength)
            guard frames > 0 else { return }
            let channels = Int(format.channelCount)
            var interleaved = [Float](repeating: 0, count: frames * channels)
            if channels == 1 {
                let src = UnsafeBufferPointer(start: channelData[0], count: frames)
                for i in 0..<frames { interleaved[i] = src[i] }
            } else {
                for f in 0..<frames {
                    for c in 0..<channels {
                        interleaved[f * channels + c] = channelData[c][f]
                    }
                }
            }
            let pcm16 = interleaved.withUnsafeBufferPointer { buf in
                PCMResampler.float32ToPCM16Mono16k(samples: buf, channels: channels, sourceRate: format.sampleRate)
            }
            let level = PCMResampler.normalizedLevel(pcm16: pcm16)
            self.onMicLevel(level)
            let ptt = self.isPTTActive()
            for chunk in self.meAcc.append(pcm16: pcm16, ptt: ptt) {
                self.onChunk(chunk)
            }
        }
        engine.prepare()
        try engine.start()
        self.micEngine = engine
    }

    private func startScreenCaptureKitAudio() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: false)
        guard let display = content.displays.first else {
            throw AudioCaptureError.noDisplays
        }
        let filter = SCContentFilter(display: display, excludingWindows: [])
        let cfg = SCStreamConfiguration()
        cfg.capturesAudio = true
        cfg.excludesCurrentProcessAudio = true
        cfg.sampleRate = PCMResampler.targetRate
        cfg.channelCount = 1
        // ScreenCaptureKit requires a display filter; keep video minimal and discard frames immediately.
        cfg.width = 2
        cfg.height = 2
        cfg.minimumFrameInterval = CMTime(value: 1, timescale: 1)

        let stream = SCStream(filter: filter, configuration: cfg, delegate: nil)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: scQueue)
        try await stream.startCapture()
        self.scStream = stream
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio else { return }
        guard let blockBuffer = CMSampleBufferGetDataBuffer(sampleBuffer) else { return }
        let length = CMBlockBufferGetDataLength(blockBuffer)
        guard length >= 4 else { return }

        var raw = Data(count: length)
        let status = raw.withUnsafeMutableBytes { ptr -> OSStatus in
            guard let base = ptr.baseAddress else { return -1 }
            return CMBlockBufferCopyDataBytes(blockBuffer, atOffset: 0, dataLength: length, destination: base)
        }
        guard status == noErr else { return }

        let sampleRate = CMSampleBufferGetFormatDescription(sampleBuffer)
            .flatMap { CMAudioFormatDescriptionGetStreamBasicDescription($0)?.pointee.mSampleRate }
            ?? Double(PCMResampler.targetRate)
        let channels = CMSampleBufferGetFormatDescription(sampleBuffer)
            .flatMap { Int(CMAudioFormatDescriptionGetStreamBasicDescription($0)?.pointee.mChannelsPerFrame ?? 1) }
            ?? 1

        let pcm16: Data = raw.withUnsafeBytes { bytes in
            let floats = bytes.bindMemory(to: Float.self)
            return PCMResampler.float32ToPCM16Mono16k(samples: floats, channels: max(1, channels), sourceRate: sampleRate)
        }
        for chunk in roomAcc.append(pcm16: pcm16, ptt: false) {
            onChunk(chunk)
        }
    }

    private func startBlackHoleEngine() throws {
        guard let deviceID = Self.findBlackHoleDeviceID() else {
            throw AudioCaptureError.blackHoleNotFound
        }
        let engine = AVAudioEngine()
        let input = engine.inputNode
        guard let audioUnit = input.audioUnit else {
            throw AudioCaptureError.captureStartFailed("No AudioUnit on BlackHole engine")
        }
        var dev = deviceID
        let status = AudioUnitSetProperty(
            audioUnit,
            kAudioOutputUnitProperty_CurrentDevice,
            kAudioUnitScope_Global,
            0,
            &dev,
            UInt32(MemoryLayout<AudioDeviceID>.size)
        )
        guard status == noErr else {
            throw AudioCaptureError.captureStartFailed("Could not select BlackHole input device (\(status))")
        }

        let format = input.outputFormat(forBus: 0)
        input.installTap(onBus: 0, bufferSize: 4096, format: format) { [weak self] buffer, _ in
            guard let self, let channelData = buffer.floatChannelData else { return }
            let frames = Int(buffer.frameLength)
            guard frames > 0 else { return }
            let channels = Int(format.channelCount)
            var interleaved = [Float](repeating: 0, count: frames * channels)
            for f in 0..<frames {
                for c in 0..<channels {
                    interleaved[f * channels + c] = channelData[c][f]
                }
            }
            let pcm16 = interleaved.withUnsafeBufferPointer { buf in
                PCMResampler.float32ToPCM16Mono16k(samples: buf, channels: channels, sourceRate: format.sampleRate)
            }
            for chunk in self.roomAcc.append(pcm16: pcm16, ptt: false) {
                self.onChunk(chunk)
            }
        }
        engine.prepare()
        try engine.start()
        self.blackHoleEngine = engine
    }

    private static func findBlackHoleDeviceID() -> AudioDeviceID? {
        var prop = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &prop, 0, nil, &size) == noErr else {
            return nil
        }
        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var devices = [AudioDeviceID](repeating: 0, count: count)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &prop, 0, nil, &size, &devices) == noErr else {
            return nil
        }
        for dev in devices {
            var nameProp = AudioObjectPropertyAddress(
                mSelector: kAudioObjectPropertyName,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            var cfName: Unmanaged<CFString>?
            var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
            let status = withUnsafeMutablePointer(to: &cfName) { ptr in
                AudioObjectGetPropertyData(dev, &nameProp, 0, nil, &nameSize, ptr)
            }
            guard status == noErr, let name = cfName?.takeRetainedValue() as String? else { continue }
            if name.lowercased().contains("blackhole") {
                // Ensure it has input streams.
                var inProp = AudioObjectPropertyAddress(
                    mSelector: kAudioDevicePropertyStreams,
                    mScope: kAudioDevicePropertyScopeInput,
                    mElement: kAudioObjectPropertyElementMain
                )
                var inSize: UInt32 = 0
                if AudioObjectGetPropertyDataSize(dev, &inProp, 0, nil, &inSize) == noErr && inSize > 0 {
                    return dev
                }
            }
        }
        return nil
    }
}
