import CoreAudio
import Foundation

/// Pause-gated, barge-in-safe earpiece whisper player for Powerbeats / open-ear earbuds.
/// Routes short coaching / fact-check lines directly to a chosen CoreAudio output device
/// (leaving system audio / Zoom speakers untouched) using macOS `/usr/bin/say -a <device>`.
final class EarCoachAudioPlayer: @unchecked Sendable {
    private let lock = NSLock()
    private var activeProcess: Process?
    private var speaking = false
    private var lastSpokeEnd: Date = .distantPast

    var isSpeakingOrCoolingDown: Bool {
        lock.lock()
        defer { lock.unlock() }
        return speaking || Date().timeIntervalSince(lastSpokeEnd) < 1.2
    }

    /// Enumerate available CoreAudio output device names (e.g., Powerbeats Pro, Shokz, MacBook Pro Speakers).
    static func listOutputDevices() -> [String] {
        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size) == noErr,
              size > 0 else { return [] }
        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var ids = [AudioDeviceID](repeating: 0, count: count)
        guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &ids) == noErr
        else { return [] }

        var names: [String] = []
        for id in ids {
            // Check output channel count > 0
            var streamAddr = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyStreamConfiguration,
                mScope: kAudioDevicePropertyScopeOutput,
                mElement: kAudioObjectPropertyElementMain
            )
            var streamSize: UInt32 = 0
            guard AudioObjectGetPropertyDataSize(id, &streamAddr, 0, nil, &streamSize) == noErr,
                  streamSize > 0 else { continue }
            let bufRaw = UnsafeMutableRawPointer.allocate(byteCount: Int(streamSize), alignment: MemoryLayout<AudioBufferList>.alignment)
            defer { bufRaw.deallocate() }
            let bufList = bufRaw.bindMemory(to: AudioBufferList.self, capacity: 1)
            guard AudioObjectGetPropertyData(id, &streamAddr, 0, nil, &streamSize, bufList) == noErr else { continue }
            let abl = UnsafeMutableAudioBufferListPointer(bufList)
            let outChannels = abl.reduce(0) { $0 + Int($1.mNumberChannels) }
            guard outChannels > 0 else { continue }

            var nameAddr = AudioObjectPropertyAddress(
                mSelector: kAudioDevicePropertyDeviceNameCFString,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            var cfName: Unmanaged<CFString>?
            var nameSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
            let status = withUnsafeMutablePointer(to: &cfName) { ptr in
                AudioObjectGetPropertyData(id, &nameAddr, 0, nil, &nameSize, ptr)
            }
            if status == noErr, let unmanaged = cfName {
                let s = (unmanaged.takeUnretainedValue() as String).trimmingCharacters(in: .whitespacesAndNewlines)
                if !s.isEmpty && !names.contains(s) {
                    names.append(s)
                }
            }
        }
        return names.sorted()
    }

    /// Wait briefly for a quiet mic pause (up to 2.2s), then whisper `text` to `outputDeviceName`.
    func whisper(
        _ text: String,
        outputDeviceName: String,
        rateWPM: Int = 195,
        isMicQuiet: @escaping @Sendable () -> Bool
    ) {
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }

        Task.detached(priority: .userInitiated) { [weak self] in
            guard let self else { return }
            // Wait for a brief pause so we never talk over the user.
            var quietStreak = 0
            for _ in 0..<22 {
                if isMicQuiet() {
                    quietStreak += 1
                    if quietStreak >= 3 { break }
                } else {
                    quietStreak = 0
                }
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            self.speakNow(cleaned, outputDeviceName: outputDeviceName, rateWPM: rateWPM)
        }
    }

    private func speakNow(_ text: String, outputDeviceName: String, rateWPM: Int) {
        stop()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/say")
        var args: [String] = []
        let dev = outputDeviceName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !dev.isEmpty {
            args += ["-a", dev]
        }
        args += ["-r", String(max(140, min(rateWPM, 260))), "--", text]
        proc.arguments = args
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice

        lock.lock()
        activeProcess = proc
        speaking = true
        lock.unlock()

        proc.terminationHandler = { [weak self] _ in
            guard let self else { return }
            self.lock.lock()
            if self.activeProcess === proc {
                self.activeProcess = nil
                self.speaking = false
                self.lastSpokeEnd = Date()
            }
            self.lock.unlock()
        }

        do {
            try proc.run()
        } catch {
            lock.lock()
            activeProcess = nil
            speaking = false
            lock.unlock()
        }
    }

    /// Immediately stop speaking (barge-in yield when the wearer starts talking).
    func stop() {
        lock.lock()
        let proc = activeProcess
        activeProcess = nil
        speaking = false
        if proc != nil { lastSpokeEnd = Date() }
        lock.unlock()
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }
}
