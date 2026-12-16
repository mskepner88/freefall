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
    public let capturedAt: Date

    public init(source: String, tStart: Double, pcm16: Data, ptt: Bool, capturedAt: Date = Date()) {
        self.source = source
        self.tStart = tStart
        self.pcm16 = pcm16
        self.ptt = ptt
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
            capturedAt: now
        )
        buffer = Data()
        pttActiveInChunk = false
        return out
    }
}
