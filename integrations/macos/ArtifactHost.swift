// Only mission-owned documents. No Apple events, keystrokes, or clipboard.
import AppKit
import ApplicationServices
import CoreText
import PDFKit

private struct Failure: Error {
    let code: String
    init(_ code: String) { self.code = code }
}

private let box = CGRect(x: 0, y: 0, width: 595, height: 842)
private let content = CGRect(x: 50, y: 76, width: 495, height: 670)
private let ink = NSColor(srgbRed: 0.075, green: 0.15, blue: 0.24, alpha: 1)
private let teal = NSColor(srgbRed: 0, green: 0.40, blue: 0.40, alpha: 1)

private func styled(_ text: String, _ size: CGFloat, _ weight: NSFont.Weight,
                    _ color: NSColor, gap: CGFloat = 0) -> NSAttributedString {
    let para = NSMutableParagraphStyle()
    para.lineSpacing = size * 0.36
    para.paragraphSpacing = gap
    return NSAttributedString(string: text, attributes: [
        .font: NSFont.systemFont(ofSize: size, weight: weight),
        .paragraphStyle: para, .foregroundColor: color
    ])
}

private func render(_ text: String) throws -> Data {
    let lines = text.replacingOccurrences(of: "\r\n", with: "\n")
        .replacingOccurrences(of: "\r", with: "\n")
        .split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false)
    let title = String(lines[0])
    let report = NSMutableAttributedString(attributedString:
        styled(title + (lines.count == 2 ? "\n" : ""), 25, .bold, ink, gap: 18))
    if lines.count == 2 {
        report.append(styled(String(lines[1].drop(while: { $0 == "\n" })), 13, .regular, ink, gap: 6))
    }
    let framesetter = CTFramesetterCreateWithAttributedString(report)
    let output = NSMutableData()
    var bounds = box
    guard let destination = CGDataConsumer(data: output),
          let cg = CGContext(consumer: destination, mediaBox: &bounds, nil)
    else { throw Failure("pdf_context_failed") }
    var offset = 0
    var page = 0
    while offset < report.length {
        page += 1
        guard page <= 64 else { throw Failure("pdf_too_long") }
        cg.beginPDFPage(nil)
        cg.textMatrix = .identity
        cg.setFillColor(teal.cgColor)
        cg.fill(CGRect(x: 50, y: 773, width: 495, height: 2))
        cg.setFillColor(ink.withAlphaComponent(0.25).cgColor)
        cg.fill(CGRect(x: 50, y: 60, width: 495, height: 0.6))
        cg.textPosition = CGPoint(x: 50, y: 786)
        CTLineDraw(CTLineCreateWithAttributedString(styled("SKYDIVE   /   MISSION REPORT", 10, .bold, teal)), cg)
        cg.textPosition = CGPoint(x: 50, y: 38)
        CTLineDraw(CTLineCreateWithAttributedString(styled("PAGE   \(page)", 9, .semibold, ink)), cg)
        let frame = CTFramesetterCreateFrame(framesetter, CFRange(location: offset, length: 0),
                                             CGPath(rect: content, transform: nil), nil)
        let visible = CTFrameGetVisibleStringRange(frame)
        guard visible.length > 0 else { throw Failure("pdf_layout_failed") }
        CTFrameDraw(frame, cg)
        offset += visible.length
        cg.endPDFPage()
    }
    cg.closePDF()
    return output as Data
}

private func verifyPDF(_ data: Data, _ text: String) throws -> Int {
    guard let pdf = PDFDocument(data: data), (1...64).contains(pdf.pageCount)
    else { throw Failure("invalid_pdf") }
    var extracted = ""
    for i in 0..<pdf.pageCount {
        guard let page = pdf.page(at: i) else { throw Failure("invalid_pdf") }
        extracted += page.selection(for: content.insetBy(dx: -6, dy: -6))?.string ?? ""
    }
    func compact(_ s: String) -> String {
        // PDFKit drops emoji presentation selectors and adds its own line breaks.
        let scalars = s.precomposedStringWithCanonicalMapping.unicodeScalars
        return String(scalars.filter {
            !$0.properties.isWhitespace && $0.value != 0xfe0e && $0.value != 0xfe0f
        })
    }
    guard compact(extracted) == compact(text) else { throw Failure("pdf_content_mismatch") }
    return pdf.pageCount
}

private func attribute(_ node: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(node, key as CFString, &result) == .success else { return nil }
    return result
}

private func matches(_ value: CFTypeRef?, _ url: URL) -> Bool {
    if let u = value as? URL { return u.isFileURL && u.standardizedFileURL.path == url.path }
    guard let text = value as? String else { return false }
    if text == url.path { return true }
    guard let u = URL(string: text) else { return false }
    return u.isFileURL && u.standardizedFileURL.path == url.path
}

// Inspect only the focused Finder window of the private mission folder.
private func selected(_ window: AXUIElement, _ url: URL) -> Bool {
    let folder = url.deletingLastPathComponent()
    guard matches(attribute(window, kAXDocumentAttribute), folder)
            || attribute(window, kAXTitleAttribute) as? String == folder.lastPathComponent
    else { return false }
    var stack: [(AXUIElement, Bool)] = [(window, false)]
    for _ in 0..<600 {
        guard let (node, parentSelected) = stack.popLast() else { break }
        let chosen = parentSelected || attribute(node, kAXSelectedAttribute) as? Bool == true
        if chosen {
            if matches(attribute(node, kAXURLAttribute), url) { return true }
            for key in [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute] {
                if let s = attribute(node, key) as? String,
                   s == url.lastPathComponent || s == url.deletingPathExtension().lastPathComponent { return true }
            }
        }
        let children = attribute(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
        stack.append(contentsOf: children.prefix(100).map { ($0, chosen) })
    }
    return false
}

private func checkWindow(_ url: URL, _ app: String, _ bundle: String, _ op: String) -> Bool {
    let candidates = NSRunningApplication.runningApplications(withBundleIdentifier: bundle)
    guard candidates.count == 1, let proc = candidates.first, proc.bundleURL?.path == app,
          !proc.isTerminated, !proc.isHidden else { return false }
    let root = AXUIElementCreateApplication(proc.processIdentifier)
    AXUIElementSetMessagingTimeout(root, 0.3)
    if op == "verify" {
        return (attribute(root, kAXWindowsAttribute) as? [AXUIElement] ?? []).contains {
            matches(attribute($0, kAXDocumentAttribute), url)
            && attribute($0, kAXMinimizedAttribute) as? Bool != true
        }
    }
    guard proc.isActive, let raw = attribute(root, kAXFocusedWindowAttribute),
          CFGetTypeID(raw) == AXUIElementGetTypeID() else { return false }
    let window = raw as! AXUIElement
    return op == "reveal" ? selected(window, url) : matches(attribute(window, kAXDocumentAttribute), url)
}

private func handle(_ input: [String: String]) throws -> [String: Any] {
    guard let op = input["op"], let text = input["text"], !text.isEmpty,
          text.unicodeScalars.count <= 12000 else { throw Failure("invalid_artifact_request") }
    if op == "render" {
        let data = try render(text)
        let count = try verifyPDF(data, text)
        return ["ok": true, "pdf": data.base64EncodedString(), "pages": count]
    }
    guard ["focus", "verify", "reveal"].contains(op),
          let folder = input["folder"], let file = input["file"],
          folder.range(of: #"^[a-f0-9]{16}\z"#, options: .regularExpression) != nil,
          file.range(of: #"^Skydive-[a-f0-9]{8}\.(txt|pdf)\z"#, options: .regularExpression) != nil
    else { throw Failure("invalid_artifact_path") }
    let base = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".local/share/skydive-agent/missions")
    let dir = base.appendingPathComponent(folder)
    let url = dir.appendingPathComponent(file)
    for path in [base, dir, url] {
        var info = stat()
        guard lstat(path.path, &info) == 0, info.st_uid == getuid(), info.st_mode & 0o077 == 0,
              path.resolvingSymlinksInPath().path == path.path,
              path == url ? (info.st_mode & S_IFMT == S_IFREG && info.st_nlink == 1
                   && info.st_size <= 16000000) : info.st_mode & S_IFMT == S_IFDIR
        else { throw Failure("unsafe_artifact_path") }
    }
    let data = try Data(contentsOf: url)
    let isPDF = url.pathExtension == "pdf"
    var report: [String: Any] = ["ok": true, "verified": true]
    if isPDF {
        report["pages"] = try verifyPDF(data, text)
    } else if data != Data(text.utf8) { throw Failure("artifact_changed") }
    guard AXIsProcessTrusted() else { throw Failure("accessibility_required") }
    let (app, bundle) = op == "reveal" ? ("/System/Library/CoreServices/Finder.app", "com.apple.finder") :
        (isPDF ? ("/System/Applications/Preview.app", "com.apple.Preview")
               : ("/System/Applications/TextEdit.app", "com.apple.TextEdit"))
    if op == "reveal" {
        NSWorkspace.shared.activateFileViewerSelecting([url])
        report["selected"] = true
    } else if op == "focus" {
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.promptsUserIfNeeded = false
        config.addsToRecentItems = false
        config.allowsRunningApplicationSubstitution = false
        NSWorkspace.shared.open([url], withApplicationAt: URL(fileURLWithPath: app),
                                configuration: config, completionHandler: nil)
    }
    let deadline = ProcessInfo.processInfo.systemUptime + (op == "verify" ? 0.8 : 10)
    repeat {
        if checkWindow(url, app, bundle, op) { return report }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.1))
    } while ProcessInfo.processInfo.systemUptime < deadline
    throw Failure(op == "reveal" ? "selection_unverified" : "document_unverified")
}

private func respond() -> [String: Any] {
    do {
        guard CommandLine.arguments.count == 1 else { throw Failure("invalid_artifact_request") }
        var data = Data()
        while data.count <= 150000,
              let piece = try FileHandle.standardInput.read(upToCount: 150001 - data.count),
              !piece.isEmpty { data.append(piece) }
        guard data.count <= 150000 else { throw Failure("invalid_artifact_request") }
        return try handle(JSONDecoder().decode([String: String].self, from: data))
    } catch let failure as Failure {
        return ["ok": false, "error": failure.code]
    } catch {
        return ["ok": false, "error": "artifact_unavailable"]
    }
}

let output = try JSONSerialization.data(withJSONObject: respond())
FileHandle.standardOutput.write(output)
