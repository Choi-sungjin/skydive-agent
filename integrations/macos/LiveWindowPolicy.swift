// Shared checks for the local window picker, Accessibility actions and SCStream.
// Enumeration uses only process identity and window geometry, never window titles.
#if os(macOS)
import AppKit
import ApplicationServices
import Carbon

struct LiveFailure: Error {
    let name: String
    init(_ name: String) { self.name = name }
}

struct LiveWindowID: Codable {
    let pid: pid_t
    let bundle: String
    let window: CGWindowID
}

struct LiveChoice: Encodable {
    let pid: pid_t
    let bundle: String
    let window: CGWindowID
    let name: String
}

struct BoundWindow {
    let id: LiveWindowID
    let app: NSRunningApplication
    let node: AXUIElement
    let bounds: CGRect

    func active() -> Bool {
        guard app.isActive, !app.isTerminated, NSWorkspace.shared.frontmostApplication == app,
              let raw = LivePolicy.value(AXUIElementCreateApplication(id.pid), kAXFocusedWindowAttribute)
        else { return false }
        return CFEqual(raw, node)
    }
}

enum LivePolicy {
    private static let excluded = try! NSRegularExpression(pattern:
        #"(?i)keychain|private.?key|password|1password|bitwarden|lastpass|keepass|authenticator|security|secure.?input|loginwindow|system.?preferences|system.?settings|controlcenter|terminal|iterm|warp-stable|wallet|banking|bankapp|crypto.?wallet|accountsd|touch.?id|webauth|credential|screen.?sharing|remote.?desktop|anydesk|teamviewer|mail|messages|ichat|facetime|calendar|addressbook|contacts|health|photos|imessage|chatgpt|openai|skydive|telegram|kakaotalk|whatsapp|signal-desktop|discord|slack|비밀번호|인증서|키체인|암호|은행|보안|메일|메시지|연락처"#)
    private static let protected = try! NSRegularExpression(pattern:
        #"(?i)password|passcode|passkey|one.?time|two.?factor|sign[ -]?in|log[ -]?in|verification.?code|authenticat|api.?key|secret|credit.?card|payment|checkout|billing|banking|transfer.?funds|private.?browsing|incognito|비밀번호|인증.?번호|인증서|로그인|결제|신용.?카드|보안.?코드|암호|이체|시크릿.?모드"#)

    static func clean(_ text: String) -> String {
        text.precomposedStringWithCompatibilityMapping
            .components(separatedBy: CharacterSet.controlCharacters.union(.illegalCharacters))
            .joined().trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func sensitive(_ text: String) -> Bool {
        let normalized = clean(text)
        return protected.firstMatch(in: normalized, range: NSRange(normalized.startIndex..., in: normalized)) != nil
    }

    static func allowsApplication(_ url: URL, bundle: String, name: String,
                                  includeFinder: Bool = false) -> Bool {
        guard url.isFileURL, url.pathExtension == "app", !name.isEmpty, name.count <= 80 else { return false }
        let path = url.resolvingSymlinksInPath().path
        let installed = path.hasPrefix("/Applications/") ||
            path.hasPrefix(FileManager.default.homeDirectoryForCurrentUser.path + "/Applications/")
        let builtIn = path.hasPrefix("/System/Applications/") && !path.contains("/Utilities/")
        // Modern macOS exposes the system Safari app through a Cryptex symlink.
        let safari = bundle == "com.apple.Safari" && path == URL(fileURLWithPath:
            "/System/Cryptexes/App/System/Applications/Safari.app").resolvingSymlinksInPath().path
        guard installed || builtIn || safari || (includeFinder && path == "/System/Library/CoreServices/Finder.app")
        else { return false }
        let identity = clean([bundle, name, url.lastPathComponent].joined(separator: " "))
        return excluded.firstMatch(in: identity, range: NSRange(identity.startIndex..., in: identity)) == nil
    }

    private static func eligible(_ app: NSRunningApplication) -> Bool {
        guard app.activationPolicy == .regular, !app.isHidden, !app.isTerminated,
              app.processIdentifier > 1, let bundle = app.bundleIdentifier,
              let name = app.localizedName, let url = app.bundleURL,
              let executable = app.executableURL, executable.resolvingSymlinksInPath().path
                .hasPrefix(url.resolvingSymlinksInPath().path + "/Contents/MacOS/"),
              Bundle(url: url)?.bundleIdentifier == bundle else { return false }
        return allowsApplication(url, bundle: bundle, name: name, includeFinder: true)
    }

    private struct ScreenWindow {
        let pid: pid_t
        let id: CGWindowID
        let rect: CGRect
    }

    private static func visible() -> [ScreenWindow] {
        let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        let records = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
        return records.compactMap { info in
            guard let pid = info[kCGWindowOwnerPID as String] as? pid_t,
                  let window = info[kCGWindowNumber as String] as? CGWindowID,
                  info[kCGWindowLayer as String] as? Int == 0,
                  info[kCGWindowIsOnscreen as String] as? Bool == true,
                  let box = info[kCGWindowBounds as String] as? [String: CGFloat],
                  let x = box["X"], let y = box["Y"], let w = box["Width"], let h = box["Height"],
                  w >= 120, h >= 90 else { return nil }
            return ScreenWindow(pid: pid, id: window, rect: CGRect(x: x, y: y, width: w, height: h).integral)
        }
    }

    static func choices() -> [LiveChoice] {
        let apps = NSWorkspace.shared.runningApplications.filter(eligible)
        return visible().compactMap { item in
            guard let app = apps.first(where: { $0.processIdentifier == item.pid }),
                  let bundle = app.bundleIdentifier, let name = app.localizedName else { return nil }
            return LiveChoice(pid: item.pid, bundle: bundle, window: item.id, name: clean(name))
        }
    }

    // Do not choose the first window in the app, or a window behind the active one.
    static func focused(_ app: NSRunningApplication) throws -> BoundWindow {
        guard AXIsProcessTrusted() else { throw LiveFailure("accessibility_required") }
        guard !IsSecureEventInputEnabled() else { throw LiveFailure("protected_window") }
        guard eligible(app), let bundle = app.bundleIdentifier else { throw LiveFailure("app_not_allowed") }
        guard app.isActive, NSWorkspace.shared.frontmostApplication == app
        else { throw LiveFailure("focus_failed") }
        let pid = app.processIdentifier
        let root = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(root, 0.3)
        guard let raw = value(root, kAXFocusedWindowAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID()
        else { throw LiveFailure("window_unavailable") }
        let focused = raw as! AXUIElement
        guard owned(focused, by: pid), let rect = bounds(focused)?.integral
        else { throw LiveFailure("window_unavailable") }
        let candidates = visible().filter { $0.pid == pid && $0.rect == rect }
        guard candidates.count == 1 else {
            throw LiveFailure(candidates.isEmpty ? "window_unavailable" : "ambiguous_window")
        }
        let bound = try bind(LiveWindowID(pid: pid, bundle: bundle, window: candidates[0].id))
        guard bound.app.isEqual(app), CFEqual(bound.node, focused), bound.active()
        else { throw LiveFailure("focus_failed") }
        return bound
    }

    static func value(_ node: AXUIElement, _ key: String) -> CFTypeRef? {
        var result: CFTypeRef?
        guard AXUIElementCopyAttributeValue(node, key as CFString, &result) == .success else { return nil }
        return result
    }

    static func string(_ node: AXUIElement, _ key: String) -> String {
        value(node, key) as? String ?? ""
    }

    static func owned(_ node: AXUIElement, by pid: pid_t) -> Bool {
        var owner: pid_t = 0
        return AXUIElementGetPid(node, &owner) == .success && owner == pid
    }

    static func bounds(_ node: AXUIElement) -> CGRect? {
        var point = CGPoint.zero
        var size = CGSize.zero
        guard let pos = value(node, kAXPositionAttribute), CFGetTypeID(pos) == AXValueGetTypeID(),
              AXValueGetValue(pos as! AXValue, .cgPoint, &point),
              let dim = value(node, kAXSizeAttribute), CFGetTypeID(dim) == AXValueGetTypeID(),
              AXValueGetValue(dim as! AXValue, .cgSize, &size),
              point.x.isFinite, point.y.isFinite, size.width.isFinite, size.height.isFinite,
              size.width > 0, size.height > 0 else { return nil }
        return CGRect(origin: point, size: size)
    }

    static func bind(_ id: LiveWindowID) throws -> BoundWindow {
        guard AXIsProcessTrusted() else { throw LiveFailure("accessibility_required") }
        guard !IsSecureEventInputEnabled() else { throw LiveFailure("protected_window") }
        guard let app = NSRunningApplication(processIdentifier: id.pid),
              app.bundleIdentifier == id.bundle, eligible(app) else { throw LiveFailure("app_not_allowed") }
        let windows = visible().filter { $0.pid == id.pid }
        guard let screen = windows.first(where: { $0.id == id.window }),
              windows.filter({ $0.rect == screen.rect }).count == 1 else { throw LiveFailure("window_unavailable") }
        let root = AXUIElementCreateApplication(id.pid)
        AXUIElementSetMessagingTimeout(root, 0.25)
        // Accessibility has no public window-number mapping. Reject coincident
        // windows instead of falling back to a different document or process.
        let candidates = value(root, kAXWindowsAttribute) as? [AXUIElement] ?? []
        guard candidates.count <= 80 else { throw LiveFailure("ambiguous_window") }
        let matches = candidates.filter { owned($0, by: id.pid) && bounds($0)?.integral == screen.rect }
        guard matches.count == 1 else { throw LiveFailure("ambiguous_window") }
        let node = matches[0]
        AXUIElementSetMessagingTimeout(node, 0.2)
        guard string(node, kAXRoleAttribute) == kAXWindowRole,
              string(node, kAXSubroleAttribute) == kAXStandardWindowSubrole,
              value(node, kAXMinimizedAttribute) as? Bool == false,
              value(node, kAXModalAttribute) as? Bool != true,
              !sensitive(string(node, kAXTitleAttribute)),
              (value(node, "AXSheets") as? [AXUIElement] ?? []).isEmpty
        else { throw LiveFailure("protected_window") }
        if let raw = value(root, kAXFocusedUIElementAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID() {
            let field = raw as! AXUIElement
            if string(field, kAXSubroleAttribute) == kAXSecureTextFieldSubrole {
                throw LiveFailure("protected_window")
            }
        }
        return BoundWindow(id: id, app: app, node: node, bounds: screen.rect)
    }
}
#endif
