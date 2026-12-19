// App-specific Accessibility operations. No global input, clipboard or shell.
import AppKit
import ApplicationServices
import CryptoKit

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

private struct Element: Encodable {
    let index: Int
    let role: String
    let label: String
    let actions: [String]
}

private struct Report: Encodable {
    var ok = false
    var app = ""
    var action = ""
    var running = false
    var accessibility = AXIsProcessTrusted()
    var elements: [Element] = []
    var snapshot = ""
    var pointer: Pointer?
    var error: String?
}

private struct Pointer: Encodable {
    let agent: String
    let x: Int
    let y: Int
}

private final class CursorPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

// The panel is a visual marker only. Its tip is in AppKit coordinates,
// whereas Accessibility reports global coordinates from the top left.
private final class CursorView: NSView {
    let label: NSAttributedString
    let tip: CGPoint
    let sx: CGFloat
    let sy: CGFloat
    private let accent = NSColor(srgbRed: 0.29, green: 0.90, blue: 0.79, alpha: 1)
    private let ink: NSColor = {
        let value = ProcessInfo.processInfo.environment["SKYDIVE_AGENT_COLOR"] ?? "#195a62"
        let rgb = UInt32(value.dropFirst(), radix: 16) ?? 0x195a62
        return NSColor(srgbRed: CGFloat((rgb >> 16) & 255) / 255, green: CGFloat((rgb >> 8) & 255) / 255,
                       blue: CGFloat(rgb & 255) / 255, alpha: 1)
    }()

    init(agent: String, target: CGPoint, screen: CGRect) {
        label = NSAttributedString(string: agent, attributes: [
            .font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: NSColor.white
        ])
        let size = CGSize(width: ceil(label.size().width) + 68, height: 78)
        sx = screen.maxX - target.x < size.width ? -1 : 1
        sy = target.y - screen.minY < size.height ? 1 : -1
        tip = CGPoint(x: sx > 0 ? 10 : size.width - 10, y: sy > 0 ? 10 : size.height - 10)
        super.init(frame: CGRect(origin: .zero, size: size))
    }

    required init?(coder: NSCoder) { return nil }

    override func draw(_ dirtyRect: NSRect) {
        func point(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
            CGPoint(x: tip.x + sx * x, y: tip.y + sy * y)
        }
        let arrow = NSBezierPath()
        arrow.move(to: tip)
        for v in [point(5, 26), point(11, 19), point(17, 29), point(22, 26),
                  point(16, 16), point(26, 15)] { arrow.line(to: v) }
        arrow.close()
        arrow.lineJoinStyle = .round
        ink.setStroke()
        arrow.lineWidth = 4
        arrow.stroke()
        accent.setFill()
        arrow.fill()
        let pill = CGRect(x: sx > 0 ? 32 : 10, y: sy > 0 ? 38 : 10,
                          width: bounds.width - 42, height: 30)
        let bubble = NSBezierPath(roundedRect: pill, xRadius: 15, yRadius: 15)
        ink.setFill()
        bubble.fill()
        accent.setStroke()
        bubble.lineWidth = 1.6
        bubble.stroke()
        label.draw(at: CGPoint(x: pill.midX - label.size().width / 2, y: pill.midY - label.size().height / 2))
    }
}

private final class AgentCursor {
    private let panel: CursorPanel
    let pointer: Pointer?

    init?(target: CGPoint) {
        guard target.x.isFinite, target.y.isFinite else { return nil }
        NSApplication.shared.setActivationPolicy(.accessory)
        guard let top = NSScreen.screens.first?.frame.maxY else { return nil }
        let end = CGPoint(x: target.x, y: top - target.y)
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(end) }) else { return nil }
        let env = ProcessInfo.processInfo.environment
        let handle = clean(String((env["SKYDIVE_AGENT_NAME"] ?? "").prefix(8)))
        let agent = handle.isEmpty || handle.utf8.count > 240 ? "Skydive" : handle
        let view = CursorView(agent: agent, target: end, screen: screen.frame)
        let window = CursorPanel(contentRect: view.bounds, styleMask: [.borderless, .nonactivatingPanel],
                                 backing: .buffered, defer: false)
        panel = window
        window.contentView = view
        window.backgroundColor = .clear
        window.isOpaque = false
        window.hasShadow = false
        window.ignoresMouseEvents = true
        window.hidesOnDeactivate = false
        window.isExcludedFromWindowsMenu = true
        window.level = .statusBar
        window.animationBehavior = .none
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]

        var start = CGPoint(x: end.x + view.sx * 140, y: end.y + view.sy * 90)
        if let x = Int(env["SKYDIVE_POINTER_X"] ?? ""), let y = Int(env["SKYDIVE_POINTER_Y"] ?? "") {
            let previous = CGPoint(x: CGFloat(x), y: top - CGFloat(y))
            if screen.frame.contains(previous) { start = previous }
        }
        func move(_ t: CGFloat) {
            let eased = t * t * (3 - 2 * t)
            window.setFrameOrigin(CGPoint(x: start.x + (end.x - start.x) * eased - view.tip.x,
                                          y: start.y + (end.y - start.y) * eased - view.tip.y))
        }
        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        move(reduceMotion ? 1 : 0)
        window.orderFrontRegardless()
        window.display()
        let begin = ProcessInfo.processInfo.systemUptime
        if !reduceMotion {
            let duration = min(0.60, 0.29 + hypot(end.x - start.x, end.y - start.y) / 1250)
            while ProcessInfo.processInfo.systemUptime - begin < duration {
                move(min(1, (ProcessInfo.processInfo.systemUptime - begin) / duration))
                RunLoop.current.run(until: Date(timeIntervalSinceNow: 1.0 / 60))
            }
            move(1)
        }
        let actual = window.frame.origin
        pointer = window.isVisible ? Pointer(agent: agent, x: Int((actual.x + view.tip.x).rounded()),
                                             y: Int((top - actual.y - view.tip.y).rounded())) : nil
    }

    deinit { panel.orderOut(nil) }
}

private func showHeader(_ bounds: CGRect) -> Pointer? {
    let target = CGPoint(x: bounds.midX, y: bounds.minY + min(bounds.height / 2, 32))
    guard let cursor = AgentCursor(target: target) else { return nil }
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.45))
    return cursor.pointer
}

private struct Block: Error {
    let name: String
    init(_ name: String) { self.name = name }
}

private struct Request: Decodable {
    let app: String
    let action: String
    let text: String?
    let index: Int?
    let snapshot: String?

    static func read() throws -> Request {
        guard CommandLine.arguments.count == 1 else { throw Block("invalid_input") }
        let limit = 65536
        var data = Data()
        while data.count <= limit,
              let part = try FileHandle.standardInput.read(upToCount: limit + 1 - data.count),
              !part.isEmpty { data.append(part) }
        guard data.count <= limit,
              let object = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { throw Block("invalid_input") }
        let request = try JSONDecoder().decode(Request.self, from: data)
        var keys: Set<String> = ["app", "action"]
        switch request.action {
        case "open", "focus", "hide", "status", "inspect": break
        case "press", "type":
            keys.formUnion(["snapshot", "index"])
            guard let n = request.index, (1...80).contains(n),
                  request.snapshot?.range(of: "^[a-f0-9]{64}\\z", options: .regularExpression) != nil
            else { throw Block("invalid_input") }
            if request.action == "type" {
                keys.insert("text")
                guard let text = request.text, !text.isEmpty, text.utf8.count <= 32768,
                      !text.utf8.contains(0) else { throw Block("invalid_input") }
            }
        default: throw Block("unsupported_action")
        }
        guard Set(object.keys) == keys, apps[request.app] != nil else { throw Block("invalid_input") }
        return request
    }
}

private func running(_ path: String, _ id: String) throws -> NSRunningApplication? {
    let matches = NSRunningApplication.runningApplications(withBundleIdentifier: id)
        .filter { !$0.isTerminated }
    guard matches.count <= 1 else { throw Block("ambiguous_process") }
    guard let app = matches.first else { return nil }
    guard app.processIdentifier > 0, app.bundleURL?.path == path
    else { throw Block("process_invalid") }
    return app
}

private final class Launch: @unchecked Sendable {
    let done = DispatchSemaphore(value: 0)
    var result: NSRunningApplication?
}

private func activate(_ path: String, _ id: String) throws {
    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    config.promptsUserIfNeeded = false
    config.addsToRecentItems = false
    config.allowsRunningApplicationSubstitution = false
    let launch = Launch()
    NSWorkspace.shared.openApplication(at: URL(fileURLWithPath: path), configuration: config) { app, error in
        if error == nil { launch.result = app }
        launch.done.signal()
    }
    guard launch.done.wait(timeout: .now() + 7) == .success, let app = launch.result
    else { throw Block("launch_failed") }
    let deadline = ProcessInfo.processInfo.systemUptime + 1.5
    repeat {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
        if app.isActive && app.isFinishedLaunching { break }
    } while ProcessInfo.processInfo.systemUptime < deadline
    guard let verified = try running(path, id), app.isEqual(verified), verified.isActive
    else { throw Block("focus_failed") }
}

private func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success else { return nil }
    return value
}

private func owned(_ element: AXUIElement, by app: NSRunningApplication) -> Bool {
    var pid: pid_t = 0
    return AXUIElementGetPid(element, &pid) == .success && pid == app.processIdentifier
}

private func frontWindow(_ app: NSRunningApplication) throws -> AXUIElement {
    let root = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.4)
    guard !app.isHidden, !app.isTerminated,
          let raw = attribute(root, kAXFocusedWindowAttribute) ?? attribute(root, kAXMainWindowAttribute),
          CFGetTypeID(raw) == AXUIElementGetTypeID() else { throw Block("window_unavailable") }
    let window = raw as! AXUIElement
    guard owned(window, by: app), attribute(window, kAXMinimizedAttribute) as? Bool != true
    else { throw Block("window_unavailable") }
    return window
}

private func frame(_ element: AXUIElement) -> CGRect? {
    var point = CGPoint.zero
    var size = CGSize.zero
    guard let position = attribute(element, kAXPositionAttribute),
          CFGetTypeID(position) == AXValueGetTypeID(),
          AXValueGetValue(position as! AXValue, .cgPoint, &point),
          let dimensions = attribute(element, kAXSizeAttribute),
          CFGetTypeID(dimensions) == AXValueGetTypeID(),
          AXValueGetValue(dimensions as! AXValue, .cgSize, &size),
          size.width > 0, size.height > 0 else { return nil }
    return CGRect(origin: point, size: size)
}

private let pressRoles: Set<String> = [kAXButtonRole, kAXCheckBoxRole, kAXRadioButtonRole,
                                       kAXPopUpButtonRole, kAXMenuButtonRole, kAXDisclosureTriangleRole]
private let protectedField = #"(?i)password|passcode|secure|credential|token|secret|api.?key|one.?time|otp|credit.?card|비밀번호|암호|인증.?번호|보안.?코드"#
private let privateLabel = protectedField + #"|@|/|\\|\d{6}|[a-z0-9_-]{28}"#

private func clean(_ raw: String) -> String {
    raw.components(separatedBy: CharacterSet.controlCharacters.union(.illegalCharacters))
        .joined().trimmingCharacters(in: .whitespacesAndNewlines)
}

private func labelFor(_ node: AXUIElement, text: Bool) -> String? {
    let keys = text ? [kAXPlaceholderValueAttribute] : [kAXTitleAttribute, kAXDescriptionAttribute]
    for key in keys {
        guard let raw = attribute(node, key) as? String else { continue }
        let label = clean(raw)
        if label.isEmpty { continue }
        guard label.count <= 80, label.utf8.count <= 320,
              label.range(of: privateLabel, options: .regularExpression) == nil
        else { return nil }
        return label
    }
    return text ? "Empty text field" : nil
}

// Only a numeric Calculator display may be read. Other static text, documents,
// links, window titles, and the current contents of editable fields stay private.
private func displayValue(_ node: AXUIElement) -> String? {
    guard let raw = attribute(node, kAXValueAttribute) as? String else { return nil }
    let value = clean(raw)
    guard (1...80).contains(value.count),
          value.range(of: #"^[0-9.,+−×÷=()eE% -]+$"#, options: .regularExpression) != nil
    else { return nil }
    return value
}

private func emptyWritable(_ node: AXUIElement) -> Bool {
    var subrole: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(node, kAXSubroleAttribute as CFString, &subrole)
    guard status == .attributeUnsupported || status == .noValue ||
            (status == .success && [kAXUnknownSubrole, kAXSearchFieldSubrole].contains(subrole as? String ?? ""))
    else { return false }
    var writable = DarwinBoolean(false)
    return AXUIElementIsAttributeSettable(node, kAXValueAttribute as CFString, &writable) == .success
        && writable.boolValue && attribute(node, kAXNumberOfCharactersAttribute) as? Int == 0
}

private final class Snapshot {
    let app: NSRunningApplication
    let window: AXUIElement
    let bounds: CGRect
    var rows: [Element] = []
    var nodes: [AXUIElement] = []
    var frames: [CGRect] = []
    var identity: [[String]]
    var remaining = 500
    let deadline = ProcessInfo.processInfo.systemUptime + 3.5

    init(_ app: NSRunningApplication) throws {
        self.app = app
        window = try frontWindow(app)
        guard let rect = frame(window) else { throw Block("window_unavailable") }
        bounds = rect
        identity = [[app.bundleIdentifier ?? "", String(app.processIdentifier), String(CFHash(window)),
                     String(app.launchDate?.timeIntervalSince1970 ?? 0), NSStringFromRect(rect),
                     attribute(window, kAXIdentifierAttribute) as? String ?? ""]]
        try visit(window, depth: 0, path: "", display: false)
    }

    var digest: String {
        let bytes = try! JSONEncoder().encode(identity)
        return SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    }

    private func visit(_ node: AXUIElement, depth: Int, path: String, display: Bool) throws {
        guard remaining > 0, depth < 20, rows.count < 80 else { return }
        remaining -= 1
        guard ProcessInfo.processInfo.systemUptime < deadline else { throw Block("inspection_timeout") }
        guard owned(node, by: app) else { return }
        AXUIElementSetMessagingTimeout(node, 0.2)
        guard let role = attribute(node, kAXRoleAttribute) as? String else { return }
        let subrole = attribute(node, kAXSubroleAttribute) as? String ?? ""
        let id = attribute(node, kAXIdentifierAttribute) as? String ?? ""
        guard subrole != kAXSecureTextFieldSubrole,
              id.range(of: protectedField, options: .regularExpression) == nil,
              ![kAXCloseButtonSubrole, kAXZoomButtonSubrole, kAXMinimizeButtonSubrole].contains(subrole)
        else { return }
        let text = role == kAXTextAreaRole || role == kAXTextFieldRole
        let read = display && role == kAXStaticTextRole
        if read || text || pressRoles.contains(role) {
            guard let rect = frame(node), bounds.intersects(rect),
                  let label = read ? displayValue(node) : labelFor(node, text: text)
            else { return }
            var actions: CFArray?
            if !read {
                guard attribute(node, kAXEnabledAttribute) as? Bool == true else { return }
                if text {
                    guard emptyWritable(node) else { return }
                } else {
                    guard AXUIElementCopyActionNames(node, &actions) == .success,
                          (actions as? [String])?.contains(kAXPressAction) == true else { return }
                }
            }
            let action = read ? "" : text ? "type" : "press"
            rows.append(Element(index: rows.count + 1, role: role, label: label,
                                actions: read ? [] : [action]))
            nodes.append(node)
            frames.append(rect)
            identity.append([path, String(CFHash(node)), role, subrole, id, label, NSStringFromRect(rect), action])
            return
        }
        var children: CFArray?
        guard AXUIElementCopyAttributeValues(node, kAXChildrenAttribute as CFString, 0, 128, &children)
                == .success, let items = children as? [AXUIElement] else { return }
        let isDisplay = app.bundleIdentifier == "com.apple.calculator" && id == "StandardInputView"
        for (index, child) in items.enumerated() {
            if remaining == 0 || rows.count == 80 { break }
            try visit(child, depth: depth + 1, path: path + ".\(index)", display: isDisplay)
        }
    }

    func target(_ request: Request) throws -> CGPoint {
        guard request.snapshot == digest, let index = request.index, index > 0, index <= rows.count,
              rows[index - 1].actions.contains(request.action), CFEqual(window, try frontWindow(app))
        else { throw Block("stale_snapshot") }
        let rect = frames[index - 1]
        return CGPoint(x: rect.midX, y: rect.midY)
    }

    func apply(_ request: Request) throws {
        _ = try target(request)
        guard let index = request.index else { throw Block("invalid_input") }
        let node = nodes[index - 1]
        guard owned(node, by: app), attribute(node, kAXEnabledAttribute) as? Bool == true,
              frame(node) == frames[index - 1],
              attribute(node, kAXRoleAttribute) as? String == rows[index - 1].role,
              labelFor(node, text: request.action == "type") == rows[index - 1].label
        else { throw Block("stale_snapshot") }
        if request.action == "press" {
            guard AXUIElementPerformAction(node, kAXPressAction as CFString) == .success
            else { throw Block("press_failed") }
        } else {
            guard let text = request.text, emptyWritable(node)
            else { throw Block("field_not_empty") }
            guard AXUIElementSetAttributeValue(node, kAXValueAttribute as CFString, text as CFString) == .success
            else { throw Block("write_failed") }
            guard attribute(node, kAXNumberOfCharactersAttribute) as? Int == text.utf16.count,
                  let result = attribute(node, kAXValueAttribute) as? String,
                  result.utf8.elementsEqual(text.utf8) else { throw Block("verification_failed") }
        }
    }
}

private func perform(_ report: inout Report) throws {
    let request = try Request.read()
    report.app = request.app
    report.action = request.action
    guard let (path, id) = apps[request.app], Bundle(path: path)?.bundleIdentifier == id
    else { throw Block("not_installed") }
    let instance = try running(path, id)
    report.running = instance != nil
    if request.action == "status" { return }
    if request.action == "open" || request.action == "focus" {
        guard instance != nil || request.action == "open" else { throw Block("not_running") }
        try activate(path, id)
        report.running = true
        if report.accessibility, let app = try running(path, id),
           let window = try? frontWindow(app), let bounds = frame(window) {
            report.pointer = showHeader(bounds)
        }
        return
    }
    guard let app = instance else { throw Block("not_running") }
    if request.action == "hide" {
        guard app.isHidden || app.hide() else { throw Block("hide_failed") }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.25))
        guard app.isHidden else { throw Block("hide_failed") }
        return
    }
    guard report.accessibility else { throw Block("accessibility_required") }
    var view = try Snapshot(app)
    if request.action == "inspect" {
        report.pointer = showHeader(view.bounds)
    } else {
        let cursor = AgentCursor(target: try view.target(request))
        report.pointer = cursor?.pointer
        // Recheck the entire layout after the animation, before taking action.
        try Snapshot(app).apply(request)
        withExtendedLifetime(cursor) {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.25))
        }
        // A successful press may dismiss a window. Never replay a completed action.
        report.running = !app.isTerminated
        guard let updated = try? Snapshot(app) else { return }
        view = updated
    }
    report.elements = view.rows
    report.snapshot = view.digest
}

private var report = Report()
do {
    try perform(&report)
    report.ok = true
} catch let failure as Block {
    report.error = failure.name
} catch {
    report.error = "invalid_input"
}
let output = try JSONEncoder().encode(report)
print(String(decoding: output, as: UTF8.self))
