import Carbon
import Foundation

/// Global Carbon hotkeys that work across all apps with ZERO Accessibility or Input Monitoring permissions.
/// - Option+Shift+M: Start / Stop meeting recording
/// - Option+Shift+Space: Toggle silent push-to-talk (owner command mode)
final class GlobalHotKeyManager {
    private var hotKeyRefs: [EventHotKeyRef?] = []
    private var eventHandler: EventHandlerRef?
    private let onToggleRecording: () -> Void
    private let onTogglePTT: () -> Void

    private static let signature: OSType = 0x46464D54  // 'FFMT'
    private static let idRecord: UInt32 = 1
    private static let idPTT: UInt32 = 2

    init(onToggleRecording: @escaping () -> Void, onTogglePTT: @escaping () -> Void) {
        self.onToggleRecording = onToggleRecording
        self.onTogglePTT = onTogglePTT
        install()
    }

    private func install() {
        var eventSpec = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        let userData = Unmanaged.passUnretained(self).toOpaque()
        let callback: EventHandlerUPP = { _, event, userData in
            guard let userData, let event else { return noErr }
            let mgr = Unmanaged<GlobalHotKeyManager>.fromOpaque(userData).takeUnretainedValue()
            var hotKeyID = EventHotKeyID()
            let status = GetEventParameter(
                event,
                EventParamName(kEventParamDirectObject),
                EventParamType(typeEventHotKeyID),
                nil,
                MemoryLayout<EventHotKeyID>.size,
                nil,
                &hotKeyID
            )
            if status == noErr {
                DispatchQueue.main.async {
                    if hotKeyID.id == GlobalHotKeyManager.idRecord {
                        mgr.onToggleRecording()
                    } else if hotKeyID.id == GlobalHotKeyManager.idPTT {
                        mgr.onTogglePTT()
                    }
                }
            }
            return noErr
        }

        InstallEventHandler(
            GetApplicationEventTarget(),
            callback,
            1,
            &eventSpec,
            userData,
            &eventHandler
        )

        let modifiers = UInt32(optionKey | shiftKey)
        var recRef: EventHotKeyRef?
        RegisterEventHotKey(
            UInt32(kVK_ANSI_M),
            modifiers,
            EventHotKeyID(signature: Self.signature, id: Self.idRecord),
            GetApplicationEventTarget(),
            0,
            &recRef
        )
        hotKeyRefs.append(recRef)

        var pttRef: EventHotKeyRef?
        RegisterEventHotKey(
            UInt32(kVK_Space),
            modifiers,
            EventHotKeyID(signature: Self.signature, id: Self.idPTT),
            GetApplicationEventTarget(),
            0,
            &pttRef
        )
        hotKeyRefs.append(pttRef)
    }

    deinit {
        for ref in hotKeyRefs {
            if let ref { UnregisterEventHotKey(ref) }
        }
        if let handler = eventHandler {
            RemoveEventHandler(handler)
        }
    }
}
