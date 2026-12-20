// Only our two Carbon registrations. No raw keyboard events or accessibility permissions.
import AppKit
import Carbon

private let stopKey = EventHotKeyID(signature: 0x534B5944, id: 1) // SKYD
private let summonKey = EventHotKeyID(signature: stopKey.signature, id: 2)
private let parentPID = getppid()
private let nativeInput = ProcessInfo.processInfo.environment["SKYDIVE_NATIVE_INPUT"] == "1"

private func emit(_ line: String) {
    print(line)
    fflush(stdout)
}

private func unavailable() -> Never {
    emit("unavailable")
    emit("summon_unavailable")
    exit(1)
}

// No automatic fallback to an unannounced chord, even if another app has
// already reserved one of the two requested keys.
private let preset = ProcessInfo.processInfo.environment["SKYDIVE_HOTKEYS"] ?? "default"
private let modifiers = UInt32(controlKey | shiftKey | (preset == "alternate" ? optionKey : 0))

private func register(_ code: Int, _ key: EventHotKeyID, on target: EventTargetRef) -> EventHotKeyRef? {
    var registration: EventHotKeyRef?
    guard RegisterEventHotKey(UInt32(code), modifiers, key,
                              target, OptionBits(kEventHotKeyExclusive), &registration) == noErr
    else { return nil }
    return registration
}

private func pressed(_ next: EventHandlerCallRef?, _ event: EventRef?,
                     _ context: UnsafeMutableRawPointer?) -> OSStatus {
    var received = EventHotKeyID()
    guard let event,
          GetEventParameter(event, EventParamName(kEventParamDirectObject),
                            EventParamType(typeEventHotKeyID), nil, MemoryLayout<EventHotKeyID>.size,
                            nil, &received) == noErr,
          received.signature == stopKey.signature
    else { return OSStatus(eventNotHandledErr) }
    switch received.id {
    case stopKey.id:
        emit("stop")
    case summonKey.id:
        // The native composer is nonactivating. Keep the user's target app in front.
        if !nativeInput, parentPID > 1, getppid() == parentPID,
           let parent = NSRunningApplication(processIdentifier: parentPID), !parent.isTerminated {
            if parent.isHidden { _ = parent.unhide() }
            _ = parent.activate(options: [])
        }
        emit("summon")
    default:
        return OSStatus(eventNotHandledErr)
    }
    return noErr
}

// Only the GUI's pipe is a liveness signal. Never consume terminal input.
private var input = stat()
guard ["default", "alternate"].contains(preset),
      CommandLine.arguments.count == 1, fstat(STDIN_FILENO, &input) == 0,
      input.st_mode & S_IFMT == S_IFIFO else { unavailable() }

NSApplication.shared.setActivationPolicy(.prohibited)
private var kind = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                 eventKind: UInt32(kEventHotKeyPressed))
private var handler: EventHandlerRef?
guard let target = GetApplicationEventTarget(),
      InstallEventHandler(target, pressed, 1, &kind, nil, &handler) == noErr,
      let handler else { unavailable() }

private let stop = register(kVK_F12, stopKey, on: target)
private let summon = register(kVK_Space, summonKey, on: target)
emit(stop == nil ? "unavailable" : "ready")
emit(summon == nil ? "summon_unavailable" : "summon_ready")
guard stop != nil || summon != nil else {
    RemoveEventHandler(handler)
    exit(1)
}

FileHandle.standardInput.readabilityHandler = { pipe in
    if pipe.availableData.isEmpty {
        pipe.readabilityHandler = nil
        DispatchQueue.main.async {
            if let stop { UnregisterEventHotKey(stop) }
            if let summon { UnregisterEventHotKey(summon) }
            RemoveEventHandler(handler)
            exit(0)
        }
    }
}
NSApplication.shared.run()
