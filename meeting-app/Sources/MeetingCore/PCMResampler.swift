import Foundation

public enum PCMResampler {
    public static let targetRate: Int = 16_000

    /// Convert interleaved or mono Float32 samples (-1..1) at `sourceRate` into 16 kHz mono PCM16LE Data.
    public static func float32ToPCM16Mono16k(
        samples: UnsafeBufferPointer<Float>,
        channels: Int,
        sourceRate: Double
    ) -> Data {
        guard !samples.isEmpty, channels > 0, sourceRate > 0 else { return Data() }
        let frameCount = samples.count / channels
        guard frameCount > 0 else { return Data() }

        var mono = [Float](repeating: 0, count: frameCount)
        if channels == 1 {
            for i in 0..<frameCount {
                mono[i] = samples[i]
            }
        } else {
            let scale = 1.0 / Float(channels)
            for i in 0..<frameCount {
                var sum: Float = 0
                let base = i * channels
                for c in 0..<channels {
                    sum += samples[base + c]
                }
                mono[i] = sum * scale
            }
        }

        let dstCount = max(1, Int(Double(frameCount) * Double(targetRate) / sourceRate))
        var out = [Int16](repeating: 0, count: dstCount)
        if abs(sourceRate - Double(targetRate)) < 0.5 {
            for i in 0..<min(frameCount, dstCount) {
                out[i] = clampInt16(mono[i])
            }
        } else {
            let ratio = sourceRate / Double(targetRate)
            for i in 0..<dstCount {
                let pos = Double(i) * ratio
                let idx = Int(pos)
                let frac = Float(pos - Double(idx))
                let a = idx < frameCount ? mono[idx] : 0
                let b = (idx + 1) < frameCount ? mono[idx + 1] : a
                out[i] = clampInt16(a + (b - a) * frac)
            }
        }
        return out.withUnsafeBufferPointer { buf in
            Data(bytes: buf.baseAddress!, count: buf.count * MemoryLayout<Int16>.size)
        }
    }

    public static func clampInt16(_ value: Float) -> Int16 {
        let scaled = value * 32767.0
        if scaled >= 32767.0 { return 32767 }
        if scaled <= -32768.0 { return -32768 }
        return Int16(scaled)
    }

    /// Compute RMS amplitude (0..32768) of mono PCM16LE bytes.
    public static func rms(pcm16: Data) -> Double {
        let count = pcm16.count / 2
        guard count > 0 else { return 0.0 }
        var sumSq: Double = 0
        pcm16.withUnsafeBytes { raw in
            let ptr = raw.bindMemory(to: Int16.self)
            for i in 0..<count {
                let v = Double(Int16(littleEndian: ptr[i]))
                sumSq += v * v
            }
        }
        return sqrt(sumSq / Double(count))
    }

    /// Normalized 0..1 visual meter level from PCM16LE bytes.
    public static func normalizedLevel(pcm16: Data) -> Double {
        let r = rms(pcm16: pcm16)
        guard r > 15.0 else { return 0.0 }
        // Log-like perceptual scaling for human speech (RMS ~100..6000).
        let scaled = (log10(r) - 1.2) / 2.6
        return min(1.0, max(0.0, scaled))
    }
}

public struct AudioChunk: Sendable {
    public let source: String  // "me" or "room"
    public let tStart: Double
    public let pcm16: Data
    public let ptt: Bool
    public let isPartial: Bool
    public let capturedAt: Date

    public init(
        source: String,
        tStart: Double,
        pcm16: Data,
        ptt: Bool,
        isPartial: Bool = false,
        capturedAt: Date = Date()
    ) {
        self.source = source
        self.tStart = tStart
        self.pcm16 = pcm16
        self.ptt = ptt
        self.isPartial = isPartial
        self.capturedAt = capturedAt
    }
}

/// Thread-safe PCM16 accumulator that slices incoming audio into fixed-duration chunks.
public final class ChunkAccumulator: @unchecked Sendable {
    private let lock = NSLock()
    private let source: String
    private let chunkBytes: Int
    private var buffer = Data()
    private var chunkStartOffset: Double = 0
    private var pttActiveInChunk = false
    private let sessionStart: Date

    public init(source: String, chunkSeconds: Double, sessionStart: Date = Date()) {
        self.source = source
        self.chunkBytes = max(3200, Int(chunkSeconds * Double(PCMResampler.targetRate)) * 2)
        self.sessionStart = sessionStart
    }

    public func append(pcm16: Data, ptt: Bool, now: Date = Date()) -> [AudioChunk] {
        guard !pcm16.isEmpty else { return [] }
        lock.lock()
        defer { lock.unlock() }

        if buffer.isEmpty {
            chunkStartOffset = max(0, now.timeIntervalSince(sessionStart))
            pttActiveInChunk = false
        }
        if ptt {
            pttActiveInChunk = true
        }
        buffer.append(pcm16)

        var ready: [AudioChunk] = []
        while buffer.count >= chunkBytes {
            let slice = buffer.prefix(chunkBytes)
            ready.append(AudioChunk(
                source: source,
                tStart: chunkStartOffset,
                pcm16: Data(slice),
                ptt: source == "me" ? pttActiveInChunk : false,
                capturedAt: now
            ))
            buffer.removeFirst(chunkBytes)
            chunkStartOffset = max(0, now.timeIntervalSince(sessionStart))
            pttActiveInChunk = ptt
        }
        return ready
    }

    public func flush(now: Date = Date()) -> AudioChunk? {
        lock.lock()
        defer { lock.unlock() }
        guard !buffer.isEmpty else { return nil }
        let out = AudioChunk(
            source: source,
            tStart: chunkStartOffset,
            pcm16: buffer,
            ptt: source == "me" ? pttActiveInChunk : false,
            isPartial: false,
            capturedAt: now
        )
        buffer = Data()
        pttActiveInChunk = false
        return out
    }
}

/// Real-time energy-based VAD endpointing buffer for near-real-time transcription.
///
/// - Keeps a short pre-roll (~250ms) so the start of each sentence is never clipped.
/// - While speech is active, emits throttled `isPartial = true` previews every `partialIntervalSeconds`.
/// - Flushes a finalized (`isPartial = false`) utterance as soon as silence lasts `pauseSeconds` (~0.5s),
///   or when the utterance reaches `maxUtteranceSeconds` (~5.0s).
public final class SpeechEndpointBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private let source: String
    private let speechThreshold: Double
    private let pauseBytes: Int
    private let softSplitBytes: Int
    private let softPauseBytes: Int
    private let maxBytes: Int
    private let preRollBytes: Int
    private let partialStepBytes: Int
    private let minSpeechBytes: Int
    private let sessionStart: Date

    private var preRoll = Data()
    private var utterance = Data()
    private var speaking = false
    private var noiseFloor: Double
    private var trailingSilentBytes = 0
    private var bytesSinceLastPartial = 0
    private var utteranceStartOffset: Double = 0
    private var pttInUtterance = false

    public init(
        source: String,
        speechThreshold: Double = 100.0,
        pauseSeconds: Double = 0.65,
        maxUtteranceSeconds: Double = 12.0,
        partialIntervalSeconds: Double = 1.2,
        preRollSeconds: Double = 0.30,
        sessionStart: Date = Date()
    ) {
        let bytesPerSec = Double(PCMResampler.targetRate * 2)
        self.source = source
        self.speechThreshold = max(15.0, speechThreshold)
        self.noiseFloor = max(10.0, speechThreshold * 0.4)
        self.pauseBytes = max(3200, Int(pauseSeconds * bytesPerSec))
        self.maxBytes = max(32_000, Int(maxUtteranceSeconds * bytesPerSec))
        self.softSplitBytes = Int(min(maxUtteranceSeconds * 0.55, 6.5) * bytesPerSec)
        self.softPauseBytes = max(1600, Int(min(pauseSeconds * 0.45, 0.24) * bytesPerSec))
        self.preRollBytes = max(0, Int(preRollSeconds * bytesPerSec))
        self.partialStepBytes = max(6400, Int(partialIntervalSeconds * bytesPerSec))
        self.minSpeechBytes = Int(0.25 * bytesPerSec)
        self.sessionStart = sessionStart
    }

    public func append(pcm16: Data, ptt: Bool, now: Date = Date()) -> [AudioChunk] {
        guard !pcm16.isEmpty else { return [] }
        lock.lock()
        defer { lock.unlock() }

        let rms = PCMResampler.rms(pcm16: pcm16)
        let adaptiveThreshold = max(speechThreshold, min(noiseFloor * 2.4, speechThreshold * 4.5))
        let isSpeech = rms >= adaptiveThreshold || (source == "me" && ptt)
        var emitted: [AudioChunk] = []

        if !speaking {
            if isSpeech {
                speaking = true
                trailingSilentBytes = 0
                bytesSinceLastPartial = 0
                pttInUtterance = (source == "me" && ptt)
                let preDuration = Double(preRoll.count) / Double(PCMResampler.targetRate * 2)
                utteranceStartOffset = max(0, now.timeIntervalSince(sessionStart) - preDuration)
                utterance = preRoll
                utterance.append(pcm16)
                preRoll.removeAll(keepingCapacity: true)
            } else {
                // Track ambient noise floor smoothly so HVAC/fan hum never holds VAD open.
                noiseFloor = 0.92 * noiseFloor + 0.08 * rms
                preRoll.append(pcm16)
                if preRoll.count > preRollBytes {
                    preRoll.removeFirst(preRoll.count - preRollBytes)
                }
                return []
            }
        } else {
            if source == "me" && ptt {
                pttInUtterance = true
            }
            utterance.append(pcm16)
            bytesSinceLastPartial += pcm16.count
            if isSpeech {
                trailingSilentBytes = 0
            } else {
                trailingSilentBytes += pcm16.count
            }
        }

        // Finalize on natural pause, brief breath dip after softSplitBytes, or max cap.
        let hitPause = trailingSilentBytes >= pauseBytes
        let hitSoftSplit = utterance.count >= softSplitBytes && trailingSilentBytes >= softPauseBytes
        if hitPause || hitSoftSplit || utterance.count >= maxBytes {
            if utterance.count >= minSpeechBytes {
                emitted.append(AudioChunk(
                    source: source,
                    tStart: utteranceStartOffset,
                    pcm16: utterance,
                    ptt: source == "me" ? pttInUtterance : false,
                    isPartial: false,
                    capturedAt: now
                ))
            }
            resetLocked()
            return emitted
        }

        // Emit live mid-sentence partial preview while speaker is still talking.
        if bytesSinceLastPartial >= partialStepBytes && utterance.count >= minSpeechBytes {
            bytesSinceLastPartial = 0
            emitted.append(AudioChunk(
                source: source,
                tStart: utteranceStartOffset,
                pcm16: utterance,
                ptt: false,
                isPartial: true,
                capturedAt: now
            ))
        }
        return emitted
    }

    public func flush(now: Date = Date()) -> AudioChunk? {
        lock.lock()
        defer { lock.unlock() }
        guard speaking, utterance.count >= minSpeechBytes else {
            resetLocked()
            return nil
        }
        let out = AudioChunk(
            source: source,
            tStart: utteranceStartOffset,
            pcm16: utterance,
            ptt: source == "me" ? pttInUtterance : false,
            isPartial: false,
            capturedAt: now
        )
        resetLocked()
        return out
    }

    private func resetLocked() {
        speaking = false
        trailingSilentBytes = 0
        bytesSinceLastPartial = 0
        pttInUtterance = false
        utterance.removeAll(keepingCapacity: true)
    }
}
