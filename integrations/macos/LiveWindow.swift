// One user-selected, running app window. Accessibility actions only. Coordinates
// choose an inspected control; they are never posted as global mouse input.
import AppKit
import ApplicationServices
import CryptoKit

private struct Element: Encodable {
    let index: Int
    let role: String
    let label: String
    let x: Int
    let y: Int
    let actions: [String]
}

private struct Report: Encodable {
    var ok = false
    var action = ""
    var accessibility = AXIsProcessTrusted()
    var windows: [LiveChoice]?
    var elements: [Element] = []
    var snapshot = ""
    var pointer: Pointer?
    var error: String?
}

private struct Request: Decodable {
    let action: String
    let index: Int?
    let x: Int?
    let y: Int?
    let direction: String?
    let text: String?
    let snapshot: String?

    static func read() throws -> (Request, LiveWindowID?) {
        var data = Data()
        let limit = 65536
        while data.count <= limit,
              let bytes = try FileHandle.standardInput.read(upToCount: limit + 1 - data.count),
              !bytes.isEmpty { data.append(bytes) }
        guard data.count <= limit, CommandLine.arguments.count == 1,
              let fields = try JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { throw LiveFailure("invalid_input") }
        let decoder = JSONDecoder()
        let request = try decoder.decode(Request.self, from: data)
        if request.action == "list" && fields.count == 1 { return (request, nil) }
        let id = try decoder.decode(LiveWindowID.self, from: data)
        var required: Set<String> = ["action", "pid", "bundle", "window"]
        switch request.action {
        case "focus", "inspect", "status": break
        case "scroll":
            guard ["up", "down"].contains(request.direction ?? "") else { throw LiveFailure("invalid_input") }
            required.insert("direction")
        case "click", "type":
            guard request.snapshot?.range(of: #"^[a-f0-9]{64}\z"#, options: .regularExpression) != nil
            else { throw LiveFailure("invalid_input") }
            required.insert("snapshot")
            if let index = request.index, (1...80).contains(index) {
                required.insert("index")
            } else if let x = request.x, let y = request.y, (0...1000).contains(x), (0...1000).contains(y) {
                required.formUnion(["x", "y"])
            } else {
                throw LiveFailure("invalid_input")
            }
            if request.action == "type" {
                guard let text = request.text, !text.isEmpty, text.utf8.count <= 32768,
                      !text.utf8.contains(0) else { throw LiveFailure("invalid_input") }
                required.insert("text")
            }
        default: throw LiveFailure("unsupported_action")
        }
        guard Set(fields.keys) == required, id.pid > 1, id.window > 0,
              id.bundle.range(of: #"^[A-Za-z0-9_.-]{2,200}\z"#, options: .regularExpression) != nil
        else { throw LiveFailure("invalid_input") }
        return (request, id)
    }
}

// Same isolated, click-through agent badge as the fixed application helper.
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

    init?(target: CGPoint, maxDuration: TimeInterval = 0.60) {
        guard target.x.isFinite, target.y.isFinite else { return nil }
        NSApplication.shared.setActivationPolicy(.accessory)
        guard let top = NSScreen.screens.first?.frame.maxY else { return nil }
        let end = CGPoint(x: target.x, y: top - target.y)
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(end) }) else { return nil }
        let env = ProcessInfo.processInfo.environment
        let handle = LivePolicy.clean(String((env["SKYDIVE_AGENT_NAME"] ?? "").prefix(8)))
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
            let duration = min(maxDuration, 0.29 + hypot(end.x - start.x, end.y - start.y) / 1250)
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

private func focus(_ bound: BoundWindow) throws -> BoundWindow {
    if !bound.active() {
        let root = AXUIElementCreateApplication(bound.id.pid)
        AXUIElementSetMessagingTimeout(root, 0.35)
        AXUIElementSetAttributeValue(bound.node, kAXMainAttribute as CFString, kCFBooleanTrue)
        AXUIElementSetAttributeValue(root, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
        AXUIElementPerformAction(bound.node, kAXRaiseAction as CFString)
        let until = ProcessInfo.processInfo.systemUptime + 1.2
        repeat {
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.04))
            if bound.active() { break }
        } while ProcessInfo.processInfo.systemUptime < until
    }
    let current = try LivePolicy.bind(bound.id)
    guard current.active(), current.app.isEqual(bound.app), CFEqual(current.node, bound.node)
    else { throw LiveFailure("focus_failed") }
    return current
}

private func actions(_ node: AXUIElement) -> [String] {
    var list: CFArray?
    guard AXUIElementCopyActionNames(node, &list) == .success else { return [] }
    return list as? [String] ?? []
}

private func emptyWritable(_ node: AXUIElement) -> Bool {
    var role: CFTypeRef?
    let status = AXUIElementCopyAttributeValue(node, kAXSubroleAttribute as CFString, &role)
    guard status == .attributeUnsupported || status == .noValue ||
            (status == .success && [kAXUnknownSubrole, kAXSearchFieldSubrole].contains(role as? String ?? ""))
    else { return false }
    var writable = DarwinBoolean(false)
    return AXUIElementIsAttributeSettable(node, kAXValueAttribute as CFString, &writable) == .success
        && writable.boolValue && LivePolicy.value(node, kAXNumberOfCharactersAttribute) as? Int == 0
}

private let riskyAction = try! NSRegularExpression(pattern:
    #"(?i)delet|eras(e|ing)|remov|discard|trash|shred|reset|clear.?all|destroy|format.?disk|uninstall|empty.?bin|quit|shut.?down|restart|logout|log.?out|sign.?out|wipe|replace|overwrite|revert|cancel|buy|subscribe|order|pay|shop|cart|purchase|donate|send|publish|post|share|upload|submit|transfer|withdraw|install|grant|authorize|approve|allow|confirm|unlock|run.?command|execute|deploy|terminal|save|export|print|password|token|billing|card.?number|verify|^ok$|^yes$|accept|agree|삭제|지우|제거|초기화|휴지통|비우기|재시동|덮어|닫기|포맷|종료|취소|구매|주문|결제|장바구니|구독|송금|출금|이체|기부|보내|발송|전송|제출|게시|공유|업로드|설치|허용|승인|동의|확인|저장|내보내|인쇄|실행|배포|권한|잠금|인증|로그아웃"#)

private func unsafe(_ input: String) -> Bool {
    let text = LivePolicy.clean(input)
    return LivePolicy.sensitive(text)
        || riskyAction.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) != nil
}

private let buttonRoles: Set<String> = [kAXButtonRole, kAXRadioButtonRole, kAXCheckBoxRole, "AXLink",
                                        kAXDisclosureTriangleRole, kAXPopUpButtonRole, kAXMenuButtonRole]
private let excludedRoles = [kAXCloseButtonSubrole, kAXZoomButtonSubrole, kAXMinimizeButtonSubrole,
                             kAXFullScreenButtonSubrole]
private struct Control {
    let row: Element
    let node: AXUIElement
    let rect: CGRect
    var center: CGPoint { CGPoint(x: rect.midX, y: rect.midY) }
}

private final class Inspection {
    let bound: BoundWindow
    var controls: [Control] = []
    var scrollAreas: [(AXUIElement, CGRect)] = []
    var identity: [[String]]
    var remaining = 600
    let deadline = ProcessInfo.processInfo.systemUptime + 3

    init(_ bound: BoundWindow) throws {
        self.bound = bound
        identity = [[bound.id.bundle, String(bound.id.pid), String(bound.id.window), String(CFHash(bound.node)),
                     String(bound.app.launchDate?.timeIntervalSince1970 ?? 0), NSStringFromRect(bound.bounds)]]
        try visit(bound.node, depth: 0)
    }

    var digest: String {
        let data = try! JSONEncoder().encode(identity)
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private func visit(_ node: AXUIElement, depth: Int) throws {
        guard depth < 20, remaining > 0, controls.count < 80 else { return }
        guard ProcessInfo.processInfo.systemUptime < deadline else { throw LiveFailure("inspection_timeout") }
        remaining -= 1
        guard LivePolicy.owned(node, by: bound.id.pid) else { return }
        AXUIElementSetMessagingTimeout(node, 0.2)
        let role = LivePolicy.string(node, kAXRoleAttribute)
        let subrole = LivePolicy.string(node, kAXSubroleAttribute)
        guard !role.isEmpty, !excludedRoles.contains(subrole) else { return }
        if subrole == kAXSecureTextFieldSubrole || role == kAXSheetRole {
            throw LiveFailure("protected_window")
        }
        let text = [kAXTextFieldRole, kAXTextAreaRole].contains(role)
        if text || buttonRoles.contains(role) {
            guard let box = LivePolicy.bounds(node),
                  LivePolicy.value(node, kAXEnabledAttribute) as? Bool == true else { return }
            let rect = box.intersection(bound.bounds)
            guard !rect.isEmpty, rect.width >= 2, rect.height >= 2 else { return }
            let identifier = LivePolicy.string(node, kAXIdentifierAttribute)
            let keys = text ? [kAXPlaceholderValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute]
                            : [kAXTitleAttribute, kAXDescriptionAttribute]
            let labels = keys.map { LivePolicy.clean(LivePolicy.string(node, $0)) }.filter { !$0.isEmpty }
            let label = labels.first ?? (text ? "Empty text field" : "")
            guard !label.isEmpty, label.count <= 80, label.utf8.count <= 300,
                  label.range(of: #"@|/|\\|\d{8}|[A-Za-z0-9_-]{32}"#, options: .regularExpression) == nil,
                  !unsafe(identifier), !labels.contains(where: unsafe),
                  text ? emptyWritable(node) : actions(node).contains(kAXPressAction) else { return }
            let operation = text ? "type" : "click"
            let x = Int(((rect.midX - bound.bounds.minX) * 1000 / bound.bounds.width).rounded())
            let y = Int(((rect.midY - bound.bounds.minY) * 1000 / bound.bounds.height).rounded())
            let row = Element(index: controls.count + 1, role: role, label: label, x: x, y: y, actions: [operation])
            controls.append(Control(row: row, node: node, rect: rect))
            identity.append([String(CFHash(node)), role, subrole, identifier, label, NSStringFromRect(rect), operation])
            return
        }
        if role == kAXScrollAreaRole, let box = LivePolicy.bounds(node) {
            let clipped = box.intersection(bound.bounds)
            if !clipped.isEmpty { scrollAreas.append((node, clipped)) }
        }
        var values: CFArray?
        guard AXUIElementCopyAttributeValues(node, kAXChildrenAttribute as CFString, 0, 128, &values) == .success,
              let children = values as? [AXUIElement] else { return }
        for child in children {
            if remaining == 0 || controls.count >= 80 { break }
            try visit(child, depth: depth + 1)
        }
    }

    func select(_ request: Request) throws -> Control {
        guard request.snapshot == digest else { throw LiveFailure("stale_snapshot") }
        let matches = controls.filter { control in
            guard control.row.actions.contains(request.action) else { return false }
            if let index = request.index { return control.row.index == index }
            guard let x = request.x, let y = request.y else { return false }
            let point = CGPoint(x: bound.bounds.minX + CGFloat(x) * bound.bounds.width / 1000,
                                y: bound.bounds.minY + CGFloat(y) * bound.bounds.height / 1000)
            return control.rect.contains(point)
        }
        guard matches.count == 1 else { throw LiveFailure("target_unavailable") }
        return matches[0]
    }

    func scroll(_ direction: String) throws -> CGPoint {
        let method = direction == "up" ? "AXScrollUpByPage" : "AXScrollDownByPage"
        guard bound.active() else { throw LiveFailure("focus_failed") }
        let largestFirst = scrollAreas.sorted { $0.1.width * $0.1.height > $1.1.width * $1.1.height }
        for (area, bounds) in largestFirst {
            let center = CGPoint(x: bounds.midX, y: bounds.midY)
            if let raw = LivePolicy.value(area, kAXVerticalScrollBarAttribute),
               CFGetTypeID(raw) == AXUIElementGetTypeID() {
                let bar = raw as! AXUIElement
                guard LivePolicy.owned(bar, by: bound.id.pid),
                      LivePolicy.string(bar, kAXRoleAttribute) == kAXScrollBarRole,
                      let before = LivePolicy.value(bar, kAXValueAttribute) as? Double,
                      (0...1).contains(before) else { continue }
                let after = max(0, min(1, before + (direction == "up" ? -0.25 : 0.25)))
                guard after != before else { throw LiveFailure("scroll_limit") }
                if AXUIElementSetAttributeValue(bar, kAXValueAttribute as CFString, after as CFNumber) == .success {
                    return center
                }
            }
            if actions(area).contains(method), AXUIElementPerformAction(area, method as CFString) == .success {
                return center
            }
        }
        // Some Chromium/Safari windows expose neither a settable AX scrollbar
        // nor scroll-by-page. Allow only a fixed vertical step on this bound
        // foreground browser. The caller cannot supply coordinates or key events.
        guard ["com.google.Chrome", "com.apple.Safari", "org.chromium.Chromium",
               "com.microsoft.edgemac", "com.brave.Browser", "org.mozilla.firefox"].contains(bound.id.bundle)
        else { throw LiveFailure("scroll_unavailable") }
        let current = try LivePolicy.bind(bound.id)
        guard CFEqual(current.node,bound.node), current.active(), current.bounds == bound.bounds,
              current.bounds.height >= 240 else { throw LiveFailure("focus_failed") }
        let point = CGPoint(x: current.bounds.midX, y: current.bounds.minY + current.bounds.height * 0.62)
        var hit: AXUIElement?
        let root = AXUIElementCreateApplication(current.id.pid)
        AXUIElementSetMessagingTimeout(root, 0.3)
        guard AXUIElementCopyElementAtPosition(root, Float(point.x), Float(point.y), &hit) == .success,
              let hit, LivePolicy.owned(hit,by:current.id.pid),
              CFEqual(hit,current.node) || LivePolicy.value(hit,kAXWindowAttribute).map({CFEqual($0,current.node)}) == true,
              LivePolicy.string(hit,kAXSubroleAttribute) != kAXSecureTextFieldSubrole,
              let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                  wheel1: direction == "up" ? 450 : -450, wheel2: 0, wheel3: 0),
              current.active(), CFEqual(try LivePolicy.bind(current.id).node,current.node)
        else { throw LiveFailure("scroll_unavailable") }
        event.location = point
        event.flags = []
        event.setIntegerValueField(.mouseEventWindowUnderMousePointer,value:Int64(current.id.window))
        event.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent,value:Int64(current.id.window))
        event.setIntegerValueField(.scrollWheelEventIsContinuous,value:1)
        event.setIntegerValueField(.scrollWheelEventPointDeltaAxis1,value:direction == "up" ? 450 : -450)
        // Check the actual topmost hit, not just the target app's own AX tree.
        // Some browsers ignore PID-posted scroll events. Use a window-pinned
        // wheel step only if the session hit agrees with the original binding.
        var visible: AXUIElement?
        guard AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y),
                                               &visible) == .success,
              let visible, CFEqual(visible,hit), current.active()
        else { throw LiveFailure("scroll_unavailable") }
        event.setIntegerValueField(.eventTargetUnixProcessID, value:Int64(current.id.pid))
        event.post(tap:.cgSessionEventTap)
        return point
    }
}

private func apply(_ request: Request, _ view: Inspection, _ report: inout Report) throws {
    let control = try view.select(request)
    let cursor = AgentCursor(target: control.center)
    report.pointer = cursor?.pointer
    defer { withExtendedLifetime(cursor) { RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.2)) } }
    let bound = try LivePolicy.bind(view.bound.id)
    guard bound.active(), CFEqual(bound.node, view.bound.node) else { throw LiveFailure("focus_failed") }
    let refreshed = try Inspection(bound).select(request)
    let node = refreshed.node
    guard CFEqual(control.node, node), LivePolicy.owned(node, by: bound.id.pid),
          let window = LivePolicy.value(node, kAXWindowAttribute), CFEqual(window, bound.node),
          bound.active() else { throw LiveFailure("stale_snapshot") }
    if request.action == "click" {
        guard AXUIElementPerformAction(node, kAXPressAction as CFString) == .success
        else { throw LiveFailure("click_failed") }
    } else {
        guard let text = request.text, emptyWritable(node) else { throw LiveFailure("field_not_empty") }
        guard AXUIElementSetAttributeValue(node, kAXValueAttribute as CFString, text as CFString) == .success
        else { throw LiveFailure("write_failed") }
        guard LivePolicy.value(node, kAXNumberOfCharactersAttribute) as? Int == text.utf16.count,
              let written = LivePolicy.value(node, kAXValueAttribute) as? String,
              written.utf8.elementsEqual(text.utf8) else { throw LiveFailure("verification_failed") }
    }
}

private func perform(_ report: inout Report) throws {
    let (request, id) = try Request.read()
    report.action = request.action
    guard let id else {
        report.windows = LivePolicy.choices()
        return
    }
    var bound = try LivePolicy.bind(id)
    if request.action == "status" { return }
    if request.action != "inspect" { bound = try focus(bound) }
    if request.action == "focus" {
        let point = CGPoint(x: bound.bounds.midX, y: bound.bounds.minY + 32)
        let cursor = AgentCursor(target: point)
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.4))
        report.pointer = cursor?.pointer
        guard bound.active() else { throw LiveFailure("focus_failed") }
    }
    var view = try Inspection(bound)
    if ["click", "type", "scroll"].contains(request.action) {
        var scrollCursor: AgentCursor?
        if let direction = request.direction {
            // Show the actor after dispatch. The overlay cannot delay the wheel
            // event or participate in its foreground-window hit test.
            let point = try view.scroll(direction)
            if bound.active() {
                scrollCursor = AgentCursor(target: point, maxDuration: 0.14)
            }
        } else {
            try apply(request, view, &report)
        }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.15))
        if let cursor = scrollCursor { report.pointer = cursor.pointer }
        // The action might dismiss the target. Do not retry a completed action.
        guard let updated = try? Inspection(LivePolicy.bind(id)) else { return }
        view = updated
    }
    report.elements = view.controls.map { $0.row }
    report.snapshot = view.digest
}

@main private enum LiveWindowMain {
    static func main() {
        var report = Report()
        do {
            try perform(&report)
            report.ok = true
        } catch let failure as LiveFailure {
            report.error = failure.name
        } catch {
            report.error = "invalid_input"
        }
        print(String(decoding: try! JSONEncoder().encode(report), as: UTF8.self))
    }
}
