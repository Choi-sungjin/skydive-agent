// One native application window, never a display. No disk, network or audio output.
import Foundation

private let highDefinition = ProcessInfo.processInfo.environment["SKYDIVE_LIVE_HD"] == "1"
private let sequence = ProcessInfo.processInfo.environment["SKYDIVE_LIVE_SEQUENCE"] == "1"
private let realtime = ProcessInfo.processInfo.environment["SKYDIVE_LIVE_REALTIME"] == "1"
private let realtimeFPS = 6
private let width = sequence ? 768 : highDefinition ? 1024 : 384
private let height = sequence ? 480 : highDefinition ? 640 : 256
private let fps = realtime ? realtimeFPS : sequence ? 2 : highDefinition ? 6 : 4
private let probe = Array(CommandLine.arguments.dropFirst()) == ["--status"]

private func report(_ error: String? = nil) -> Never {
    var value: [String: Any] = ["ok": error == nil]
    if let error { value["error"] = error }
    if probe {
        value["permission"] = error == nil
        value["width"] = width
        value["height"] = height
        value["fps"] = fps
        value["format"] = "BGRA"
        value["realtime_fps"] = realtimeFPS
        value["realtime_protocol"] = "SDV1"
    }
    var data = try! JSONSerialization.data(withJSONObject: value)
    data.append(10)
    (probe ? FileHandle.standardOutput : FileHandle.standardError).write(data)
    exit(probe || error == nil ? 0 : 1)
}

#if os(macOS)
import AppKit
import ApplicationServices
import Carbon
import ScreenCaptureKit

// SCStreamConfiguration borrows this color for the lifetime of the stream.
private let background = CGColor(gray: 0, alpha: 1)

private let apps = [
    "calculator": ("/System/Applications/Calculator.app", "com.apple.calculator"),
    "editor": ("/System/Applications/TextEdit.app", "com.apple.TextEdit"),
    "finder": ("/System/Library/CoreServices/Finder.app", "com.apple.finder"),
    "safari": ("/Applications/Safari.app", "com.apple.Safari"),
    "chrome": ("/Applications/Google Chrome.app", "com.google.Chrome"),
    "vscode": ("/Applications/Visual Studio Code.app", "com.microsoft.VSCode"),
    "freecad": ("/Applications/FreeCAD.app", "org.freecad.FreeCAD"),
    "bambu": ("/Applications/BambuStudio.app", "com.bambulab.bambu-studio"),
    "preview": ("/System/Applications/Preview.app", "com.apple.Preview"),
    "notes": ("/System/Applications/Notes.app", "com.apple.Notes"),
    "pages": ("/Applications/Pages.app", "com.apple.iWork.Pages"),
    "keynote": ("/Applications/Keynote.app", "com.apple.iWork.Keynote"),
    "numbers": ("/Applications/Numbers.app", "com.apple.iWork.Numbers")
]

private struct Block: Error {
    let name: String
    init(_ name: String) { self.name = name }
}

// The browser PID must come from the caller's own Playwright driver. A PID
// alone, a matching name, or a user's default Chrome installation is insufficient.
private func processParent(_ pid: pid_t) -> pid_t? {
    var info = proc_bsdinfo()
    let size = Int32(MemoryLayout<proc_bsdinfo>.size)
    guard pid > 1, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size,
          info.pbi_uid == getuid(), info.pbi_ppid > 1 else { return nil }
    return pid_t(exactly: info.pbi_ppid)
}

// Some genuine simulation viewers run as Qt executables or mjpython,
// without an installed application bundle. Never relax LivePolicy for them.
// Accept a single window only in the launcher's own child process tree.
private struct ChildTarget {
    let root: pid_t
    let owner: pid_t
    let number: CGWindowID

    init?(_ args: [String]) {
        guard args.count == 4, args[0] == "--watch-child",
              let root = pid_t(args[1]), root > 1,
              let owner = pid_t(args[2]), owner > 1,
              let number = CGWindowID(args[3]), number > 0 else { return nil }
        self.root = root
        self.owner = owner
        self.number = number
    }

    func valid() -> Bool {
        var candidate = owner
        for _ in 0..<12 {
            guard let parent = processParent(candidate) else { return false }
            if candidate == root { return parent == getppid() && parent > 1 }
            if parent == getppid() { return false }
            candidate = parent
        }
        return false
    }

    func active() -> Bool {
        // These viewers can run without a registered application bundle.
        // The owner separately checks that exactly its own viewer is visible.
        let root = AXUIElementCreateApplication(owner)
        AXUIElementSetMessagingTimeout(root, 0.25)
        return LivePolicy.value(root, kAXFrontmostAttribute) as? Bool == true
    }

    func select() async throws -> SCWindow {
        guard valid() else { throw Block("simulator_not_owned") }
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        let matches = content.windows.filter {
            $0.windowID == number && $0.owningApplication?.processID == owner
                && $0.isOnScreen && $0.windowLayer == 0 && $0.frame.width >= 240 && $0.frame.height >= 140
        }
        guard matches.count == 1, valid() else { throw Block("window_unavailable") }
        return matches[0]
    }
}

private func browser(_ pid: pid_t) throws -> NSRunningApplication {
    var path = [CChar](repeating: 0, count: 4096)
    guard let driver = processParent(pid), processParent(driver) == getppid(),
          proc_pidpath(driver, &path, UInt32(path.count)) > 0,
          String(cString: path).hasSuffix("/playwright/driver/node"),
          let app = NSRunningApplication(processIdentifier: pid), !app.isTerminated,
          let url = app.bundleURL, let id = app.bundleIdentifier,
          Bundle(url: url)?.bundleIdentifier == id, let executable = app.executableURL,
          executable.path == url.appendingPathComponent("Contents/MacOS/" +
              url.deletingPathExtension().lastPathComponent).path
    else { throw Block("browser_not_owned") }
    let installed = (url.path == "/Applications/Google Chrome.app" && id == "com.google.Chrome") ||
        (url.path == "/Applications/Chromium.app" && id == "org.chromium.Chromium")
    let cache = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Caches/ms-playwright").path + "/chromium-"
    let bundled = url.resolvingSymlinksInPath().path.hasPrefix(cache) &&
        ((url.lastPathComponent == "Chromium.app" && id == "org.chromium.Chromium") ||
         (url.lastPathComponent == "Google Chrome for Testing.app" && id == "com.google.Chrome.forTesting"))
    guard installed || bundled else { throw Block("browser_binary_invalid") }
    return app
}

private func mainBounds(_ pid: pid_t, document: String? = nil) -> CGRect? {
    guard AXIsProcessTrusted() else { return nil }
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.3)
    var raw: CFTypeRef?
    guard AXUIElementCopyAttributeValue(app, kAXMainWindowAttribute as CFString, &raw) == .success,
          let raw, CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
    let window = raw as! AXUIElement
    AXUIElementSetMessagingTimeout(window, 0.3)
    if let document {
        var data: CFTypeRef?
        let missions = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/share/skydive-agent/missions")
        guard AXUIElementCopyAttributeValue(window, kAXDocumentAttribute as CFString, &data) == .success,
              let name = data as? String, let url = URL(string: name), url.isFileURL,
              url.path == url.resolvingSymlinksInPath().path,
              url.lastPathComponent == document,
              url.deletingLastPathComponent().lastPathComponent
                .range(of: #"^[a-f0-9]{16}\z"#, options: .regularExpression) != nil,
              url.deletingLastPathComponent().deletingLastPathComponent().path == missions.path
        else { return nil }
    }
    var position: CFTypeRef?, size: CFTypeRef?
    var origin = CGPoint.zero, dimensions = CGSize.zero
    guard AXUIElementCopyAttributeValue(window, kAXPositionAttribute as CFString, &position) == .success,
          let position, CFGetTypeID(position) == AXValueGetTypeID(),
          AXValueGetValue(position as! AXValue, .cgPoint, &origin),
          AXUIElementCopyAttributeValue(window, kAXSizeAttribute as CFString, &size) == .success,
          let size, CFGetTypeID(size) == AXValueGetTypeID(),
          AXValueGetValue(size as! AXValue, .cgSize, &dimensions) else { return nil }
    return CGRect(origin: origin, size: dimensions)
}

private func native(_ alias: String) throws -> NSRunningApplication {
    guard let (path, id) = apps[alias] else { throw Block("unsupported_app") }
    let matches = NSRunningApplication.runningApplications(withBundleIdentifier: id)
        .filter { !$0.isTerminated }
    guard let app = matches.first else { throw Block("not_running") }
    guard matches.count == 1, app.processIdentifier > 0, app.bundleURL?.path == path,
          Bundle(path: path)?.bundleIdentifier == id else { throw Block("process_invalid") }
    return app
}

private func target(_ arguments: [String]) async throws -> (SCWindow, String?, BoundWindow?) {
    let app: NSRunningApplication
    var document: String?
    var live: BoundWindow?
    let mode = arguments.first
    if mode == "--watch", arguments.count == 2 {
        app = try native(arguments[1])
    } else if mode == "--watch-window", arguments.count == 4,
              let pid = pid_t(arguments[1]), pid > 1, let number = CGWindowID(arguments[3]), number > 0 {
        let bound = try LivePolicy.bind(LiveWindowID(pid: pid, bundle: arguments[2], window: number))
        live = bound
        app = bound.app
    } else if mode == "--watch-browser", arguments.count == 2, let pid = pid_t(arguments[1]) {
        app = try browser(pid)
    } else if mode == "--watch-document", arguments.count == 3,
              let ext = ["preview": "pdf", "editor": "txt"][arguments[1]],
              arguments[2].range(of: #"^Skydive-[A-Za-z0-9]{8}\."# + ext + #"\z"#,
                                 options: .regularExpression) != nil {
        app = try native(arguments[1])
        document = arguments[2]
    } else {
        throw Block("invalid_input")
    }
    let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
    let windows = content.windows.filter {
        $0.owningApplication?.processID == app.processIdentifier &&
        $0.owningApplication?.bundleIdentifier == app.bundleIdentifier && $0.isOnScreen &&
        $0.windowLayer == 0 && !$0.frame.isEmpty
    }
    guard !app.isHidden, !app.isTerminated, !windows.isEmpty else { throw Block("window_unavailable") }
    // With multiple visible windows, require an unambiguous AX main window.
    let selected: [SCWindow]
    if let live {
        selected = windows.filter { $0.windowID == live.id.window && $0.frame.integral == live.bounds }
    } else if mode == "--watch-browser" {
        selected = windows.filter {
            guard $0.frame.width >= 240 && $0.frame.height >= 140 else { return false }
            if #available(macOS 13.1, *) { return $0.isActive }
            return true
        }
    } else if let document {
        guard let bounds = mainBounds(app.processIdentifier, document: document)
        else { throw Block("document_not_matched") }
        selected = windows.filter { $0.frame.integral == bounds.integral }
    } else if windows.count > 1, let bounds = mainBounds(app.processIdentifier) {
        selected = windows.filter { $0.frame.integral == bounds.integral }
    } else {
        selected = windows
    }
    guard selected.count == 1 else { throw Block("ambiguous_window") }
    return (selected[0], document, live)
}

private func stillVisible(_ window: SCWindow, document: String?) -> Bool {
    guard let info = CGWindowListCopyWindowInfo(.optionIncludingWindow, window.windowID)
            as? [[String: Any]], let current = info.first,
          let pid = window.owningApplication?.processID else { return false }
    // Fail closed if tabs switch in a previously selected document window.
    if let document {
        guard let bounds = mainBounds(pid, document: document),
              bounds.integral == window.frame.integral else { return false }
    }
    return current[kCGWindowOwnerPID as String] as? pid_t == pid &&
        current[kCGWindowIsOnscreen as String] as? Bool == true
}

// Only the latest packed frame is retained. The producer replaces it without
// queuing data for a slow consumer. A static window emits idle samples.
private final class Frames: NSObject, SCStreamOutput, SCStreamDelegate {
    private let lock = NSLock()
    private var latest: Data?
    private var observed: UInt64 = 0
    private var stopped = false
    private let foreground: Bool

    init(foreground: Bool) { self.foreground = foreground }

    private func stop() {
        lock.lock()
        stopped = true
        latest = nil
        lock.unlock()
    }

    func read() throws -> (Data, UInt64)? {
        lock.lock()
        defer { lock.unlock() }
        if stopped { throw Block("stream_stopped") }
        guard let latest else { return nil }
        return (latest, observed)
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) { stop() }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sample.isValid,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let raw = info.first?[.status] as? Int, let status = SCFrameStatus(rawValue: raw) else { return }
        let now = DispatchTime.now().uptimeNanoseconds
        switch status {
        case .idle:
            // A new SCK observation of unchanged content. Distinguish this
            // from an old image waiting for a blocked pipe to become writable.
            lock.lock()
            if latest != nil { observed = now }
            lock.unlock()
            return
        case .blank, .suspended:
            // The content has become unavailable. Do not replay old pixels
            // while waiting for a fresh sample from the original window.
            lock.lock()
            if foreground && latest != nil { stopped = true }
            latest = nil
            lock.unlock()
            return
        case .started, .complete: break
        default: stop(); return
        }
        guard let buffer = sample.imageBuffer,
              CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_32BGRA,
              CVPixelBufferGetWidth(buffer) == width, CVPixelBufferGetHeight(buffer) == height,
              CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        let stride = CVPixelBufferGetBytesPerRow(buffer)
        let row = width * 4
        guard let base = CVPixelBufferGetBaseAddress(buffer), stride >= row else { return }
        var bytes = Data(count: row * height)
        bytes.withUnsafeMutableBytes { output in
            for y in 0..<height {
                output.baseAddress!.advanced(by: y * row)
                    .copyMemory(from: base.advanced(by: y * stride), byteCount: row)
            }
        }
        lock.lock()
        if !stopped {
            latest = bytes
            observed = now
        }
        lock.unlock()
    }
}

// A busy Electron renderer may briefly miss an AX query under GPU pressure.
// During that gap no packet is written. Never search for a replacement node,
// or retry a protection failure, a lost window or a stopped capture.
private func confirmWindow(_ live: BoundWindow, selected: SCWindow, foreground: Bool) async throws {
    for attempt in 0...5 {
        do {
            let current = try LivePolicy.bind(live.id)
            guard current.app.isEqual(live.app), CFEqual(current.node, live.node)
            else { throw Block("window_unavailable") }
            return
        } catch let error as LiveFailure {
            // A newly looked-up application object can briefly lack bundle
            // metadata when the window server is under memory pressure. Only
            // re-query our still-visible direct child. Nothing is emitted until
            // the full policy and the exact same AX node have passed again.
            let checkChildAgain = error.name == "app_not_allowed" && !foreground &&
                processParent(live.id.pid) == getppid() && !live.app.isTerminated &&
                !live.app.isHidden && live.app.bundleIdentifier == live.id.bundle &&
                live.app.activationPolicy == .regular
            guard realtime, live.id.bundle == "dev.foxglove.studio", attempt < 5,
                  error.name == "ambiguous_window" || checkChildAgain,
                  stillVisible(selected, document: nil), !IsSecureEventInputEnabled()
            else { throw error }
            try await Task.sleep(nanoseconds: 90_000_000)
        }
    }
    throw Block("window_unavailable")
}

private func watch(_ options: [String]) async throws {
    // Explicit selectors keep older helpers from silently accepting a request
    // that requires the stricter foreground-only guard.
    var arguments = options
    if arguments.first == "--watch-front-window" { arguments[0] = "--watch-window" }
    if arguments.first == "--watch-front-child" { arguments[0] = "--watch-child" }
    let foreground = arguments != options
    if foreground && !realtime { throw Block("invalid_input") }
    // Refuse accidental terminal display, files or network sockets.
    var info = stat()
    guard fstat(STDOUT_FILENO, &info) == 0, info.st_mode & S_IFMT == S_IFIFO
    else { throw Block("pipe_required") }
    let child = ChildTarget(arguments)
    let selected: SCWindow
    let document: String?
    let live: BoundWindow?
    if let child {
        selected = try await child.select()
        document = nil
        live = nil
    } else {
        (selected, document, live) = try await target(arguments)
    }
    let filter = SCContentFilter(desktopIndependentWindow: selected)
    let config = SCStreamConfiguration()
    config.width = width
    config.height = height
    config.pixelFormat = kCVPixelFormatType_32BGRA
    config.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps))
    config.queueDepth = 3
    config.scalesToFit = true
    config.showsCursor = false
    config.backgroundColor = background
    if #available(macOS 13, *) { config.capturesAudio = false }
    if #available(macOS 14, *) {
        config.preservesAspectRatio = live == nil
        config.ignoreShadowsSingleWindow = true
        config.shouldBeOpaque = true
    }
    if #available(macOS 14.2, *) { config.includeChildWindows = false }
    if #available(macOS 15, *) { config.captureMicrophone = false }

    let frames = Frames(foreground: foreground)
    let stream = SCStream(filter: filter, configuration: config, delegate: frames)
    try stream.addStreamOutput(frames, type: .screen, sampleHandlerQueue: DispatchQueue(label: "skydive.window"))
    try await stream.startCapture()
    do {
        var tick = DispatchTime.now().uptimeNanoseconds
        var deadline = tick + 4_000_000_000
        let step = UInt64(1_000_000_000 / fps)
        var number: UInt64 = 1
        var started = false
        while true {
            if let child, !child.valid() { throw Block("simulator_not_owned") }
            guard stillVisible(selected, document: document) else { throw Block("window_unavailable") }
            if let live {
                try await confirmWindow(live, selected: selected, foreground: foreground)
            }
            if foreground {
                guard !IsSecureEventInputEnabled() else { throw Block("protected_window") }
                guard live?.active() == true || child?.active() == true
                else { throw Block("selected_window_changed") }
            }
            if let (frame, observed) = try frames.read() {
                // Hold the latest complete frame at the selected rate when idle.
                if realtime {
                    // Network byte order. Both timestamps use the same Mach
                    // monotonic clock as Python on macOS. The slot counter
                    // includes missed ticks when a slow pipe stalls delivery.
                    var header = Data("SDV1".utf8)
                    for field in [number, DispatchTime.now().uptimeNanoseconds, observed] {
                        withUnsafeBytes(of: field.bigEndian) { header.append(contentsOf: $0) }
                    }
                    try FileHandle.standardOutput.write(contentsOf: header)
                    started = true
                }
                try FileHandle.standardOutput.write(contentsOf: frame)
                deadline = DispatchTime.now().uptimeNanoseconds + 4_000_000_000
            } else if tick >= deadline {
                throw Block("no_video")
            }
            let now = DispatchTime.now().uptimeNanoseconds
            repeat {
                tick += step
                if started { number += 1 }
            } while tick <= now
            try await Task.sleep(nanoseconds: tick - now)
        }
    } catch {
        try? await stream.stopCapture()
        throw error
    }
}

@main private enum StreamMain {
    static func main() async {
        if probe { report(CGPreflightScreenCaptureAccess() ? nil : "screen_recording_permission_required") }
        guard CGPreflightScreenCaptureAccess() else { report("screen_recording_permission_required") }
        // Establish the window-server connection before SCStream uses background queues.
        NSApplication.shared.setActivationPolicy(.prohibited)
        signal(SIGPIPE, SIG_IGN)
        do {
            try await watch(Array(CommandLine.arguments.dropFirst()))
        } catch let blocked as Block {
            report(blocked.name)
        } catch let blocked as LiveFailure {
            report(blocked.name)
        } catch {
            report("capture_failed")
        }
    }
}
#else
@main private enum StreamMain {
    static func main() { report("macos_required") }
}
#endif
