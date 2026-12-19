// One frontmost window, or one fixed installed application. No title, URL,
// inventory, document text or screen pixels are returned to the caller.
import AppKit
import ApplicationServices
import Carbon
import Security

private struct Reply: Encodable {
    let ok: Bool
    var window: LiveChoice?
    var created: Bool?
    var close_token: String?
    var closed: Bool?
    var error: String?
}

private struct SystemApp {
    let path: String
    let bundle: String
    let closable: Bool
    var url: URL { URL(fileURLWithPath: path) }
    var appleOnly: Bool { bundle.hasPrefix("com.apple.") }

    init(_ path: String, _ bundle: String, closable: Bool = false) {
        self.path = path
        self.bundle = bundle
        self.closable = closable
    }

    // The system Safari alias may point at the sealed Cryptex installation.
    // Neither user-supplied aliases nor a second copy of another app qualifies.
    func matches(_ candidate: URL) -> Bool {
        let resolved = url.resolvingSymlinksInPath().path
        if resolved != path {
            let safari = URL(fileURLWithPath: "/System/Cryptexes/App/System/Applications/Safari.app")
            guard bundle == "com.apple.Safari", resolved == safari.resolvingSymlinksInPath().path
            else { return false }
        }
        return candidate.isFileURL && candidate.resolvingSymlinksInPath().path == resolved
            && (candidate.path == path || candidate.path == resolved || bundle == "com.apple.Safari")
    }

    func checkInstalled() throws -> SecRequirement {
        guard FileManager.default.fileExists(atPath: path) else { throw LiveFailure("app_not_installed") }
        let local = url.resolvingSymlinksInPath()
        guard matches(url), (try? local.resourceValues(forKeys: [.volumeIsLocalKey]))?.volumeIsLocal == true,
              let app = Bundle(url: local), app.bundleIdentifier == bundle,
              app.infoDictionary?["CFBundlePackageType"] as? String == "APPL",
              let executable = app.executableURL?.resolvingSymlinksInPath(),
              executable.deletingLastPathComponent().path == local.appendingPathComponent("Contents/MacOS").path,
              FileManager.default.isExecutableFile(atPath: executable.path),
              LivePolicy.allowsApplication(url, bundle: bundle, name: url.lastPathComponent, includeFinder: true)
        else { throw LiveFailure("app_not_allowed") }
        var code: SecStaticCode?
        var identity: SecRequirement?
        let trust = try requirement(bundle, appleOnly: appleOnly)
        guard SecStaticCodeCreateWithPath(local as CFURL, [], &code) == errSecSuccess, let code,
              SecStaticCodeCheckValidity(code, .noNetworkAccess, trust) == errSecSuccess,
              SecCodeCopyDesignatedRequirement(code, [], &identity) == errSecSuccess, let identity
        else { throw LiveFailure("untrusted_application") }
        return identity
    }
}

private let applications = [
    "calculator": SystemApp("/System/Applications/Calculator.app", "com.apple.calculator", closable: true),
    "dictionary": SystemApp("/System/Applications/Dictionary.app", "com.apple.Dictionary", closable: true),
    "chess": SystemApp("/System/Applications/Chess.app", "com.apple.Chess", closable: true),
    "editor": SystemApp("/System/Applications/TextEdit.app", "com.apple.TextEdit"),
    "preview": SystemApp("/System/Applications/Preview.app", "com.apple.Preview"),
    "finder": SystemApp("/System/Library/CoreServices/Finder.app", "com.apple.finder"),
    "lmstudio": SystemApp("/Applications/LM Studio.app", "ai.elementlabs.lmstudio"),
    "ollama": SystemApp("/Applications/Ollama.app", "com.electron.ollama"),
    "gemini": SystemApp("/Applications/Gemini.app", "com.google.GeminiMacOS"),
    "safari": SystemApp("/Applications/Safari.app", "com.apple.Safari"),
    "chrome": SystemApp("/Applications/Google Chrome.app", "com.google.Chrome"),
    "notes": SystemApp("/System/Applications/Notes.app", "com.apple.Notes"),
    "pages": SystemApp("/Applications/Pages.app", "com.apple.iWork.Pages"),
    "keynote": SystemApp("/Applications/Keynote.app", "com.apple.iWork.Keynote"),
    "numbers": SystemApp("/Applications/Numbers.app", "com.apple.iWork.Numbers"),
    "freecad": SystemApp("/Applications/FreeCAD.app", "org.freecad.FreeCAD"),
    "bambu": SystemApp("/Applications/BambuStudio.app", "com.bambulab.bambu-studio"),
    "vscode": SystemApp("/Applications/Visual Studio Code.app", "com.microsoft.VSCode")
]

private enum Request {
    case current
    case open(SystemApp)
    case close(SystemApp, LiveWindowID, String)

    static func read() throws -> Request {
        let invalid = LiveFailure("invalid_input")
        var info = stat()
        guard CommandLine.arguments.count == 1, fstat(STDIN_FILENO, &info) == 0,
              info.st_mode & S_IFMT == S_IFIFO else { throw invalid }
        var data = Data()
        while data.count <= 1024, let chunk = try FileHandle.standardInput.read(upToCount: 1025 - data.count),
              !chunk.isEmpty { data.append(chunk) }
        // All allowed values are flat ASCII identifiers. Disallow escapes,
        // duplicate keys and nested values before touching a running application.
        guard data.count <= 1024, !data.contains(92),
              let fields = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              data.filter({ $0 == 58 }).count == fields.count,
              let verb = fields["action"] as? String else { throw invalid }
        if verb == "current" && fields.count == 1 { return .current }
        guard let key = fields["app"] as? String, let app = applications[key] else { throw invalid }
        if verb == "open" && fields.count == 2 { return .open(app) }
        guard verb == "close", app.closable,
              Set(fields.keys) == ["action", "app", "pid", "bundle", "window", "close_token"],
              let binding = try? JSONDecoder().decode(LiveWindowID.self, from: data),
              binding.pid > 1, binding.bundle == app.bundle, binding.window > 0,
              let token = fields["close_token"] as? String,
              token.range(of: #"^[0-9a-f]{32}\z"#, options: .regularExpression) != nil
        else { throw invalid }
        return .close(app, binding, token)
    }
}

private func requirement(_ bundle: String, appleOnly: Bool) throws -> SecRequirement {
    guard bundle.range(of: #"^[A-Za-z0-9_.-]{2,200}\z"#, options: .regularExpression) != nil
    else { throw LiveFailure("app_not_allowed") }
    let distribution = """
    (anchor apple or (anchor apple generic and (
     certificate leaf[field.1.2.840.113635.100.6.1.9] exists or
     (certificate 1[field.1.2.840.113635.100.6.2.6] exists and
      certificate leaf[field.1.2.840.113635.100.6.1.13] exists))))
    """
    let store = "(anchor apple or (anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.9] exists))"
    let signer = bundle.hasPrefix("com.apple.iWork.") ? store : (appleOnly ? "anchor apple" : distribution)
    let expression = "identifier \"\(bundle)\" and " + signer
    var rule: SecRequirement?
    guard SecRequirementCreateWithString(expression as CFString, [], &rule) == errSecSuccess, let rule
    else { throw LiveFailure("untrusted_application") }
    return rule
}

private func verify(_ app: NSRunningApplication, expected: SystemApp? = nil,
                    identity: SecRequirement? = nil) throws {
    guard !app.isTerminated, app.processIdentifier > 1, let bundle = app.bundleIdentifier,
          let url = app.bundleURL, let executable = app.executableURL,
          Bundle(url: url)?.executableURL?.resolvingSymlinksInPath().path ==
            executable.resolvingSymlinksInPath().path,
          expected == nil || (bundle == expected?.bundle && expected?.matches(url) == true)
    else { throw LiveFailure("app_not_allowed") }
    let attrs = [kSecGuestAttributePid as String: NSNumber(value: app.processIdentifier)]
    var code: SecCode?
    let rule = try requirement(bundle, appleOnly: expected?.appleOnly ?? false)
    guard SecCodeCopyGuestWithAttributes(nil, attrs as CFDictionary, [], &code) == errSecSuccess,
          let code, SecCodeCheckValidity(code, .noNetworkAccess, rule) == errSecSuccess
    else { throw LiveFailure("untrusted_application") }
    if let identity, SecCodeCheckValidity(code, .noNetworkAccess, identity) != errSecSuccess {
        throw LiveFailure("untrusted_application")
    }
}

// Private modes have no uniform public AX attribute. Inspect only the title,
// document URL and top-level browser chrome, never page text or entered values.
private func checkPrivacy(_ bound: BoundWindow) throws {
    let privateMode = #"(?i)incognito|private[ -]?(browsing|window|mode|tab)|시크릿|비공개\s*(창|탭|브라우징)|개인\s*정보\s*보호\s*(브라우징|윈도우|탭)|inprivate"#
    func flagged(_ value: String) -> Bool {
        LivePolicy.clean(value).range(of: privateMode, options: .regularExpression) != nil
    }
    let denied = LiveFailure("protected_window")
    let title = LivePolicy.string(bound.node, kAXTitleAttribute)
    let protectedContent = #"(?i)private[ -]?(chat|conversation)|temporary[ -]?chat|locked[ -]?note|비공개\s*대화|임시\s*채팅|잠긴\s*메모|(?:^|[ /])\.env\b|\.(pem|p12|pfx|keychain)\b"#
    if flagged(title) || title.range(of: protectedContent, options: .regularExpression) != nil { throw denied }
    let document = LivePolicy.value(bound.node, kAXDocumentAttribute)
    let address = (document as? URL)?.absoluteString ?? (document as? String) ?? ""
    let decoded = address.removingPercentEncoding ?? address
    if LivePolicy.sensitive(decoded) || flagged(decoded)
        || decoded.range(of: protectedContent, options: .regularExpression) != nil { throw denied }
    let browser = bound.id.bundle.lowercased()
    guard ["safari", "chrome", "chromium", "brave", "firefox", "microsoft.edgemac", "vivaldi", "opera",
           "company.thebrowser"].contains(where: browser.contains) else { return }
    var queue: [(AXUIElement, Int)] = [(bound.node, 0)]
    var pos = 0
    while pos < queue.count && pos < 120 {
        let (node, depth) = queue[pos]
        pos += 1
        guard LivePolicy.owned(node, by: bound.id.pid) else { continue }
        let role = LivePolicy.string(node, kAXRoleAttribute)
        if role == "AXWebArea" || role == kAXMenuRole || role == kAXMenuBarRole { continue }
        let labels = [kAXTitleAttribute, kAXDescriptionAttribute, kAXIdentifierAttribute]
            .map { LivePolicy.string(node, $0) }.joined(separator: " ")
        if flagged(labels) { throw denied }
        if role == kAXTextFieldRole && labels.range(of: #"(?i)address|location|omnibox|주소|검색"#,
                                                     options: .regularExpression) != nil {
            let value = LivePolicy.string(node, kAXValueAttribute)
            if LivePolicy.sensitive(value.removingPercentEncoding ?? value) || flagged(value) { throw denied }
        }
        if depth < 7 && queue.count < 160 {
            let children = LivePolicy.value(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
            queue.append(contentsOf: children.prefix(32).map { ($0, depth + 1) })
        }
    }
}

private func choice(_ app: NSRunningApplication, expected: SystemApp? = nil,
                    identity: SecRequirement? = nil) throws -> LiveChoice {
    let bound = try LivePolicy.focused(app)
    try verify(app, expected: expected, identity: identity)
    try checkPrivacy(bound)
    guard let name = app.localizedName, bound.active(), LivePolicy.bounds(bound.node)?.integral == bound.bounds
    else { throw LiveFailure("focus_failed") }
    return LiveChoice(pid: bound.id.pid, bundle: bound.id.bundle, window: bound.id.window,
                      name: LivePolicy.clean(name))
}

// A one-use, local proof binds test cleanup to the original parent process,
// exact launch and exact window. A claimed created flag alone cannot confer it.
private struct Grant: Codable {
    let parent: pid_t
    let launched: TimeInterval
    let issued: TimeInterval
    let id: LiveWindowID

    private static func path(_ token: String) -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("skydive-auto-" + token)
    }

    static func create(_ app: NSRunningApplication, window: LiveChoice) -> String? {
        guard let date = app.launchDate, getppid() > 1 else { return nil }
        let grant = Grant(parent: getppid(), launched: date.timeIntervalSince1970,
                          issued: ProcessInfo.processInfo.systemUptime,
                          id: LiveWindowID(pid: window.pid, bundle: window.bundle, window: window.window))
        guard let data = try? JSONEncoder().encode(grant) else { return nil }
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let fd = Darwin.open(path(token).path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { return nil }
        defer { Darwin.close(fd) }
        let written = data.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, $0.count) }
        return written == data.count ? token : nil
    }

    static func consume(_ token: String, id: LiveWindowID) throws -> Grant {
        let denied = LiveFailure("close_not_authorized")
        let url = path(token)
        let fd = Darwin.open(url.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { throw denied }
        defer { Darwin.close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid(),
              info.st_nlink == 1, info.st_mode & 0o077 == 0, info.st_size > 0, info.st_size <= 512,
              flock(fd, LOCK_EX | LOCK_NB) == 0 else { throw denied }
        let data = FileHandle(fileDescriptor: fd, closeOnDealloc: false).readDataToEndOfFile()
        guard let grant = try? JSONDecoder().decode(Grant.self, from: data),
              grant.parent == getppid(), grant.parent > 1, grant.id.pid == id.pid,
              grant.id.window == id.window, grant.id.bundle == id.bundle,
              (0...1800).contains(ProcessInfo.processInfo.systemUptime - grant.issued),
              unlink(url.path) == 0 else { throw denied }
        return grant
    }
}

@MainActor private func launch(_ target: SystemApp) async throws -> Reply {
    let signature = try target.checkInstalled()
    let existing = NSRunningApplication.runningApplications(withBundleIdentifier: target.bundle)
        .filter { !$0.isTerminated }
    guard existing.count <= 1 else { throw LiveFailure("ambiguous_window") }
    if let alreadyOpen = existing.first { try verify(alreadyOpen, expected: target, identity: signature) }
    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    config.promptsUserIfNeeded = false
    config.addsToRecentItems = false
    config.allowsRunningApplicationSubstitution = false
    let before = Date()
    let app = try await NSWorkspace.shared.openApplication(at: target.url, configuration: config)
    guard existing.first.map({ $0.isEqual(app) }) != false else { throw LiveFailure("app_not_allowed") }
    let deadline = ProcessInfo.processInfo.systemUptime + 7
    repeat {
        guard !app.isTerminated else { throw LiveFailure("launch_failed") }
        if app.isFinishedLaunching && app.isActive {
            do {
                let window = try choice(app, expected: target, identity: signature)
                let created = existing.isEmpty && (app.launchDate.map { $0 >= before } ?? false)
                var reply = Reply(ok: true, window: window, created: created)
                if created && target.closable {
                    reply.close_token = Grant.create(app, window: window)
                }
                return reply
            } catch let problem as LiveFailure {
                if !["window_unavailable", "focus_failed"].contains(problem.name) { throw problem }
            }
        }
        try await Task.sleep(nanoseconds: 120_000_000)
    } while ProcessInfo.processInfo.systemUptime < deadline
    throw LiveFailure("window_unavailable")
}

private func closeTestWindow(_ target: SystemApp, id: LiveWindowID, token: String) throws -> Reply {
    let grant = try Grant.consume(token, id: id)
    let bound = try LivePolicy.bind(id)
    try verify(bound.app, expected: target)
    guard bound.app.launchDate?.timeIntervalSince1970 == grant.launched,
          let raw = LivePolicy.value(bound.node, kAXCloseButtonAttribute),
          CFGetTypeID(raw) == AXUIElementGetTypeID() else { throw LiveFailure("close_not_authorized") }
    let button = raw as! AXUIElement
    let edited = LivePolicy.value(button, "AXEdited") as? Bool
    guard LivePolicy.owned(button, by: id.pid),
          LivePolicy.string(button, kAXSubroleAttribute) == kAXCloseButtonSubrole,
          LivePolicy.value(button, kAXEnabledAttribute) as? Bool == true,
          let window = LivePolicy.value(button, kAXWindowAttribute), CFEqual(window, bound.node),
          edited != true, LivePolicy.value(bound.node, "AXEdited") as? Bool != true,
          edited == false || (target.bundle != "com.apple.Chess" &&
                              LivePolicy.value(bound.node, kAXDocumentAttribute) == nil),
          (LivePolicy.value(bound.node, "AXTabs") as? [AXUIElement] ?? []).count <= 1,
          CFEqual(try LivePolicy.bind(id).node, bound.node),
          AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
    else { throw LiveFailure("close_protected") }
    for _ in 0..<20 {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.08))
        let records = CGWindowListCopyWindowInfo(.optionIncludingWindow, id.window) as? [[String: Any]]
        if records?.isEmpty == true { return Reply(ok: true, closed: true) }
    }
    throw LiveFailure("close_unverified")
}

@main private enum AutoWindow {
    @MainActor static func main() async {
        let reply: Reply
        do {
            let request = try Request.read()
            guard AXIsProcessTrusted() else { throw LiveFailure("accessibility_required") }
            guard !IsSecureEventInputEnabled() else { throw LiveFailure("protected_window") }
            switch request {
            case .current:
                guard let current = NSWorkspace.shared.frontmostApplication
                else { throw LiveFailure("window_unavailable") }
                reply = Reply(ok: true, window: try choice(current))
            case let .open(target):
                reply = try await launch(target)
            case let .close(target, id, token):
                reply = try closeTestWindow(target, id: id, token: token)
            }
        } catch let failure as LiveFailure {
            reply = Reply(ok: false, error: failure.name)
        } catch {
            reply = Reply(ok: false, error: "launch_failed")
        }
        FileHandle.standardOutput.write(try! JSONEncoder().encode(reply))
    }
}
