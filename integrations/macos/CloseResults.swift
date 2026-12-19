// Local-only cleanup for Skydive output documents. Never quit an app, save,
// discard edits, dismiss sheets or close an arbitrary document by its title.
import AppKit
import ApplicationServices

private func attr(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value
}

private func urlOf(_ element: AXUIElement) -> URL? {
    guard let value = attr(element, kAXDocumentAttribute) else { return nil }
    if let u = value as? URL, u.isFileURL { return u.standardizedFileURL }
    guard let s = value as? String else { return nil }
    if s.hasPrefix("/") { return URL(fileURLWithPath: s).standardizedFileURL }
    if let u = URL(string: s), u.isFileURL { return u.standardizedFileURL }
    return nil
}

private let root = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent(".local/share/skydive-agent", isDirectory: true)
private let args = Array(CommandLine.arguments.dropFirst())
private let close = args.first == "--close"
private let scope = Set(args.dropFirst())
guard args.first == "--list" || close, !scope.isEmpty, AXIsProcessTrusted(),
      scope.allSatisfy({$0 == "generated" || $0.range(of: #"^[0-9a-f]{16}\z"#,options:.regularExpression) != nil})
else { exit(2) }

private func owned(_ url: URL, kind: String) -> Bool {
    let dir = kind == "finder" ? url : url.deletingLastPathComponent()
    let name = dir.lastPathComponent
    guard scope.contains("generated") || scope.contains(name) else { return false }
    let note = dir.path == root.appendingPathComponent("notes").path && kind == "editor"
    guard note || (dir.deletingLastPathComponent().path == root.appendingPathComponent("missions").path &&
        name.range(of: #"^[0-9a-f]{16}\z"#,options:.regularExpression) != nil) else { return false }
    if kind != "finder" {
        let pattern = note ? #"^Skydive-[a-z0-9_]{8}\.txt\z"# :
            (kind == "editor" ? #"^Skydive-[0-9a-f]{8}\.txt\z"# : #"^Skydive-[0-9a-f]{8}\.pdf\z"#)
        guard url.lastPathComponent.range(of: pattern, options:.regularExpression) != nil else { return false }
    }
    for path in [dir,url] {
        var info = stat()
        guard lstat(path.path,&info)==0, info.st_uid == getuid(), info.st_mode & 0o077 == 0,
              path.resolvingSymlinksInPath().path == path.path,
              path.path == dir.path ? info.st_mode & S_IFMT == S_IFDIR :
                (info.st_mode & S_IFMT == S_IFREG && info.st_nlink == 1) else { return false }
    }
    return true
}

private func target(_ window: AXUIElement, _ kind: String) -> URL? {
    if let url = urlOf(window) { return owned(url,kind:kind) ? url : nil }
    // Finder often omits AXDocument. Require a private generated directory
    // and one of its exact artifact file names inside the same window.
    guard kind == "finder", let title = attr(window,kAXTitleAttribute) as? String,
          title.range(of: #"^[0-9a-f]{16}\z"#,options:.regularExpression) != nil else { return nil }
    let dir = root.appendingPathComponent("missions").appendingPathComponent(title)
    guard owned(dir,kind:kind), let names = try? FileManager.default.contentsOfDirectory(atPath:dir.path) else { return nil }
    var files = Set<String>()
    for name in names {
        let path = dir.appendingPathComponent(name)
        if owned(path,kind:name.hasSuffix(".pdf") ? "preview" : "editor") {
            files.insert(name)
            files.insert(path.deletingPathExtension().lastPathComponent)
        }
    }
    guard !files.isEmpty else { return nil }
    var nodes = [window]
    for _ in 0..<700 {
        guard let node = nodes.popLast() else { break }
        for key in [kAXTitleAttribute,kAXValueAttribute,kAXDescriptionAttribute] {
            if let s = attr(node,key) as? String, files.contains(s) { return dir }
        }
        nodes.append(contentsOf:(attr(node,kAXChildrenAttribute) as? [AXUIElement] ?? []).prefix(100))
    }
    return nil
}

private let apps = [("editor","com.apple.TextEdit","/System/Applications/TextEdit.app"),
                    ("preview","com.apple.Preview","/System/Applications/Preview.app"),
                    ("finder","com.apple.finder","/System/Library/CoreServices/Finder.app")]
private var reports: [String:[String:Int]] = [:]
for (kind,id,path) in apps {
    var summary: [String:Int] = [:]
    for app in NSRunningApplication.runningApplications(withBundleIdentifier:id) where app.bundleURL?.path == path {
        let ax = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(ax, 0.6)
        let windows = attr(ax, kAXWindowsAttribute) as? [AXUIElement] ?? []
        for win in windows {
            guard let url = target(win,kind) else { continue }
            summary["found",default:0] += 1
            guard let raw = attr(win,kAXCloseButtonAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID()
            else { continue }
            let button = raw as! AXUIElement
            let edited = attr(button, "AXEdited") as? Bool
            guard edited != true, (kind == "finder" || edited == false),
                  (attr(win,"AXSheets") as? [AXUIElement] ?? []).isEmpty,
                  (attr(win,"AXTabs") as? [AXUIElement] ?? []).count <= 1
            else { summary[edited == true ? "edited" : "protected",default:0] += 1; continue }
            guard attr(button,kAXEnabledAttribute) as? Bool == true,
                  target(win,kind)?.path == url.path else { continue }
            summary["eligible",default:0] += 1
            if close && AXUIElementPerformAction(button,kAXPressAction as CFString) == .success {
                summary["requested",default:0] += 1
            }
        }
    }
    reports[kind] = summary
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject:reports))
