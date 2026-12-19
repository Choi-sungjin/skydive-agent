// Optional parent-owned stop shortcut. Subscribe only to this registration's
// Carbon hot-key event. No raw keyboard events or accessibility permissions.
import AppKit
import Carbon

private let shortcut = EventHotKeyID(signature: 0x534B5944, id: 1) // SKYD

private func emit(_ line: String) {
    print(line)
    fflush(stdout)
}

private func unavailable() -> Never {
    emit("unavailable")
    exit(1)
}

private func pressed(_ next: EventHandlerCallRef?, _ event: EventRef?,
                     _ context: UnsafeMutableRawPointer?) -> OSStatus {
    var received = EventHotKeyID()
    guard let event,
          GetEventParameter(event, EventParamName(kEventParamDirectObject),
                            EventParamType(typeEventHotKeyID), nil, MemoryLayout<EventHotKeyID>.size,
                            nil, &received) == noErr,
          received.signature == shortcut.signature, received.id == shortcut.id
    else { return OSStatus(eventNotHandledErr) }
    emit("stop")
    return noErr
}

// Only the GUI's pipe is a liveness signal. Never consume terminal input.
private var input = stat()
guard CommandLine.arguments.count == 1, fstat(STDIN_FILENO, &input) == 0,
      input.st_mode & S_IFMT == S_IFIFO else { unavailable() }

NSApplication.shared.setActivationPolicy(.prohibited)
private var kind = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                 eventKind: UInt32(kEventHotKeyPressed))
private var handler: EventHandlerRef?
private var registration: EventHotKeyRef?
guard let target = GetApplicationEventTarget(),
      InstallEventHandler(target, pressed, 1, &kind, nil, &handler) == noErr,
      let handler,
      RegisterEventHotKey(UInt32(kVK_F12), UInt32(controlKey | shiftKey), shortcut,
                          target, OptionBits(kEventHotKeyExclusive), &registration) == noErr,
      let registration else { unavailable() }

FileHandle.standardInput.readabilityHandler = { pipe in
    if pipe.availableData.isEmpty {
        pipe.readabilityHandler = nil
        DispatchQueue.main.async {
            UnregisterEventHotKey(registration)
            RemoveEventHandler(handler)
            exit(0)
        }
    }
}
emit("ready")
NSApplication.shared.run()
