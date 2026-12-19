// Local user gesture only. Launching an app does not grant access to any window.
import AppKit
import ApplicationServices
import Security
import UniformTypeIdentifiers

private struct Reply: Encodable {
    let ok: Bool
    var pid: pid_t?
    var bundle: String?
    var error: String?
}

private func validInvocation() -> Bool {
    // A pipe, a terminal, a file or command-line arguments must never drive this picker.
    var actual = stat(), null = stat()
    return CommandLine.arguments.count == 1 && fstat(STDIN_FILENO, &actual) == 0
        && stat("/dev/null", &null) == 0 && actual.st_mode & S_IFMT == S_IFCHR
        && actual.st_rdev == null.st_rdev
}

private struct Selection {
    let url: URL
    let identifier: String
    let executable: URL
    let trust: SecRequirement
    let designated: SecRequirement

    init(_ selected: URL) throws {
        let denied = LiveFailure("app_not_allowed")
        let path = selected.standardizedFileURL
        guard selected.isFileURL, selected.host?.isEmpty != false, path.pathExtension == "app",
              path.resolvingSymlinksInPath().path == path.path,
              !path.deletingLastPathComponent().pathComponents.contains(where: {
                  $0.lowercased().hasSuffix(".app") || $0.hasPrefix(".")
              }),
              let flags = try? path.resourceValues(forKeys: [.isAliasFileKey, .isDirectoryKey,
                  .isApplicationKey, .isHiddenKey, .volumeIsLocalKey]),
              flags.volumeIsLocal == true, flags.isApplication == true, flags.isDirectory == true,
              flags.isAliasFile != true, flags.isHidden != true,
              let app = Bundle(url: path), app.bundleURL.path == path.path,
              let id = app.bundleIdentifier,
              id.range(of: #"^[a-zA-Z0-9_.-]{2,200}\z"#, options: .regularExpression) != nil,
              let info = app.infoDictionary, info["CFBundlePackageType"] as? String == "APPL",
              let binary = app.executableURL,
              binary.resolvingSymlinksInPath().path == binary.path,
              binary.deletingLastPathComponent().path == path.appendingPathComponent("Contents/MacOS").path,
              FileManager.default.isExecutableFile(atPath: binary.path)
        else { throw denied }
        for key in ["LSUIElement", "LSBackgroundOnly"] {
            if let value = info[key], !["0", "false", "no"].contains(String(describing: value).lowercased()) {
                throw denied
            }
        }
        let names = [path.deletingPathExtension().lastPathComponent,
                     info["CFBundleName"] as? String,
                     app.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String].compactMap { $0 }
        guard names.allSatisfy({ LivePolicy.allowsApplication(path, bundle: id, name: $0) })
        else { throw denied }

        // Apple system, Mac App Store or Developer ID Application distribution.
        // Keep Launch Services and Gatekeeper checks intact.
        let expression = """
        identifier "\(id)" and (anchor apple or (anchor apple generic and (
          certificate leaf[field.1.2.840.113635.100.6.1.9] exists or
          (certificate 1[field.1.2.840.113635.100.6.2.6] exists and
           certificate leaf[field.1.2.840.113635.100.6.1.13] exists))))
        """
        let checks = SecCSFlags(rawValue: kSecCSCheckAllArchitectures | kSecCSStrictValidate |
                                kSecCSCheckNestedCode).union(.noNetworkAccess)
        var requirement: SecRequirement?, identity: SecRequirement?, code: SecStaticCode?
        guard SecRequirementCreateWithString(expression as CFString, [], &requirement) == errSecSuccess,
              let requirement,
              SecStaticCodeCreateWithPath(path as CFURL, [], &code) == errSecSuccess, let code,
              SecStaticCodeCheckValidity(code, checks, requirement) == errSecSuccess,
              SecCodeCopyDesignatedRequirement(code, [], &identity) == errSecSuccess, let identity
        else { throw LiveFailure("untrusted_application") }
        url = path
        identifier = id
        executable = binary
        trust = requirement
        designated = identity
    }

    func verify(_ app: NSRunningApplication) throws {
        guard app.processIdentifier > 1, !app.isTerminated, app.bundleIdentifier == identifier,
              app.bundleURL?.path == url.path, app.executableURL?.path == executable.path
        else { throw LiveFailure("app_not_allowed") }
        let attrs = [kSecGuestAttributePid as String: NSNumber(value: app.processIdentifier)]
        var code: SecCode?
        guard SecCodeCopyGuestWithAttributes(nil, attrs as CFDictionary, [], &code) == errSecSuccess,
              let code, SecCodeCheckValidity(code, .noNetworkAccess, trust) == errSecSuccess,
              SecCodeCheckValidity(code, .noNetworkAccess, designated) == errSecSuccess
        else { throw LiveFailure("untrusted_application") }
    }
}

@main private enum ChooseApplication {
    @MainActor private static func pick() throws -> Selection {
        guard AXIsProcessTrusted() else { throw LiveFailure("accessibility_required") }
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        if #available(macOS 14.0, *) { app.activate() }
        else { app.activate(ignoringOtherApps: true) }
        let panel = NSOpenPanel()
        panel.title = "Skydive · 앱 열기"
        panel.message = "설치된 앱 한 개를 엽니다. 공유할 창은 라이브 제어에서 따로 선택하세요."
        panel.prompt = "앱 열기"
        panel.directoryURL = URL(fileURLWithPath: "/Applications", isDirectory: true)
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.canCreateDirectories = false
        panel.treatsFilePackagesAsDirectories = false
        panel.resolvesAliases = false
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.applicationBundle]
        panel.allowsOtherFileTypes = false
        guard panel.runModal() == .OK, panel.urls.count == 1, let url = panel.url
        else { throw LiveFailure("cancelled") }
        return try Selection(url)
    }

    @MainActor private static func launch(_ chosen: Selection) async throws -> Reply {
        let config = NSWorkspace.OpenConfiguration()
        config.promptsUserIfNeeded = false
        config.addsToRecentItems = false
        config.activates = true
        config.allowsRunningApplicationSubstitution = false
        let app = try await NSWorkspace.shared.openApplication(at: chosen.url, configuration: config)
        try chosen.verify(app)
        let pid = app.processIdentifier
        let deadline = ProcessInfo.processInfo.systemUptime + 10
        var reason = LiveFailure("window_unavailable")
        repeat {
            guard !app.isTerminated else { throw LiveFailure("launch_failed") }
            if app.isFinishedLaunching {
                guard app.activationPolicy == .regular else { throw LiveFailure("app_not_allowed") }
                for entry in LivePolicy.choices() where entry.pid == pid && entry.bundle == chosen.identifier {
                    let key = LiveWindowID(pid: pid, bundle: entry.bundle, window: entry.window)
                    do {
                        let bound = try LivePolicy.bind(key)
                        guard bound.app.isEqual(app) else { throw LiveFailure("app_not_allowed") }
                        return Reply(ok: true, pid: pid, bundle: chosen.identifier)
                    } catch let error as LiveFailure {
                        reason = error
                    }
                }
            }
            try await Task.sleep(nanoseconds: 180_000_000)
        } while ProcessInfo.processInfo.systemUptime < deadline
        throw reason
    }

    @MainActor static func main() async {
        let reply: Reply
        do {
            guard validInvocation() else { throw LiveFailure("invalid_input") }
            reply = try await launch(pick())
        } catch let failure as LiveFailure {
            reply = Reply(ok: false, error: failure.name)
        } catch {
            reply = Reply(ok: false, error: "launch_failed")
        }
        FileHandle.standardOutput.write(try! JSONEncoder().encode(reply))
    }
}
