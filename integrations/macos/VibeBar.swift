// A local, nonactivating AppKit composer. Its only transport is the parent's pipes.
import AppKit
import Darwin

private func anonymousPipe(_ descriptor: Int32) -> Bool {
    var info = stat()
    var path = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    return fstat(descriptor, &info) == 0 && info.st_mode & S_IFMT == S_IFIFO
        && isatty(descriptor) == 0 && fcntl(descriptor, F_GETPATH, &path) < 0
}

private struct Choice: Decodable, Sendable, Equatable {
    let id: String
    let name: String
    let agent: String?
    let model: String?
    let account: String?
    var agentTitle: String { agent ?? name }
    var modelTitle: String { model ?? "기본 모델" }
    var accountTitle: String { account ?? "현재 계정" }
}

private struct State: Decodable, Sendable {
    let choices: [Choice]
    let model: String
    let status: String
    let answer: String
    let running: Bool
    let live: Bool
    let busy: Bool
    let listening: Bool
    let armed: Bool
    let pending: Int
    let voice: String
    let automatic: Bool?
    let automaticAvailable: Bool?
    let prepareHint: String?
    let preparing: Bool?
    let hotkeys: String?
    let hotkeyHint: String?
    let speechLanguage: String?
    let permissionHint: String?

    static let idle = State(choices: [], model: "", status: "연결 중", answer: "", running: false,
                            live: false, busy: true, listening: false, armed: false, pending: 0, voice: "",
                            automatic: nil, automaticAvailable: nil, prepareHint: nil, preparing: nil,
                            hotkeys: nil, hotkeyHint: nil, speechLanguage: nil, permissionHint: nil)
    var selected: Choice? { choices.first { $0.id == model } }
    var modelName: String { selected?.name ?? "모델" }
    var automaticOn: Bool { automatic == true && model != "local" && armed }
    var canEnable: Bool {
        automaticAvailable == true && armed && !automaticOn && !busy && !running && !live &&
            !listening && model != "local" && choices.contains { $0.id == model }
    }
    var canResume: Bool { !armed && !busy && !running && !live && !listening && !choices.isEmpty }
    var canPick: Bool { armed && !busy && !running && !live && !listening && !choices.isEmpty }
    var preparation: String { prepareHint?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "" }
    var languageName: String { speechLanguage == "en" ? "English" : "한국어" }
}

private struct Command: Decodable, Sendable {
    let op: String
    let text: String?
    let original: String?
    let session: String?
}

let mint = NSColor(srgbRed: 0.43, green: 0.94, blue: 0.79, alpha: 1)
let ink = NSColor(srgbRed: 0.056, green: 0.155, blue: 0.145, alpha: 1)
let frost = NSColor(srgbRed: 0.91, green: 0.95, blue: 0.97, alpha: 1)
let quiet = NSColor(srgbRed: 0.66, green: 0.72, blue: 0.75, alpha: 1)
let coral = NSColor(srgbRed: 1, green: 0.52, blue: 0.49, alpha: 1)
let amber = NSColor(srgbRed: 1, green: 0.79, blue: 0.38, alpha: 1)
let shade = NSColor.white.withAlphaComponent(0.076)

private final class BarPanel: NSPanel {
    var shortcut: ((String) -> Void)?
    var reviewing = false
    var localShortcuts = UserDefaults.standard.bool(forKey: "SkydiveComposerShortcuts")
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard isVisible, isKeyWindow, (firstResponder as? NSTextView)?.hasMarkedText() != true
            else { return super.performKeyEquivalent(with: event) }
        let flags = event.modifierFlags.intersection([.command, .shift, .control, .option])
        if event.keyCode == 53 && flags.isEmpty {
            if !event.isARepeat { shortcut?("stop") }
            return true
        }
        // Non-Latin input sources may report a composed letter for a keyboard shortcut.
        let physical: [UInt16:String] = [0:"a", 37:"l", 35:"p", 6:"z", 7:"x", 8:"c", 9:"v", 12:"q", 13:"w", 2:"d"]
        let key = physical[event.keyCode] ?? event.charactersIgnoringModifiers?.lowercased()
        if flags == .command && (key == "w" || key == "q") {
            if !event.isARepeat { shortcut?(key == "w" ? "hide" : "quit") }
            return true
        }
        // Return and keyboard repeat can never approve a session. Optional
        // commands work only in the prompt, never in the answer or another app.
        if reviewing { return true }
        if localShortcuts && firstResponder is Composer {
            if flags == [.command, .shift], let key, let op = ["a":"automatic", "l":"watch", "p":"warm"][key] {
                if !event.isARepeat { shortcut?(op) }
                return true
            }
            if flags == .command && key == "d" {
                if !event.isARepeat { shortcut?("mic") }
                return true
            }
        }
        if flags == .command {
            guard let editor = firstResponder as? NSTextView else {
                return super.performKeyEquivalent(with: event)
            }
            switch key {
            case "a": editor.selectAll(nil)
            case "c": editor.copy(nil)
            case "x" where editor.isEditable: editor.cut(nil)
            case "v" where editor.isEditable:
                if let plain = NSPasteboard.general.string(forType: .string) {
                    editor.insertText(plain, replacementRange: editor.selectedRange())
                }
            case "z" where editor.isEditable: editor.undoManager?.undo()
            default: return super.performKeyEquivalent(with: event)
            }
            return true
        }
        if flags == [.command, .shift], key == "z", let text = firstResponder as? NSTextView,
           text.isEditable {
            text.undoManager?.redo()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

private final class Composer: NSTextView {
    var submit: (() -> Void)?
    var screen: (() -> Void)?
    var stop: (() -> Void)?
    var commit: (() -> Void)?
    var hint = "" { didSet { needsDisplay = true } }
    override var needsPanelToBecomeKey: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        if string.isEmpty && !hasMarkedText() {
            (hint as NSString).draw(at: textContainerOrigin, withAttributes: [
                .font: font ?? NSFont.systemFont(ofSize: 15), .foregroundColor: quiet
            ])
        }
    }

    override func didChangeText() {
        super.didChangeText()
        needsDisplay = true
        commit?()
    }

    override func keyDown(with event: NSEvent) {
        // The input method owns composition and its Return/Escape events.
        guard !hasMarkedText() else { super.keyDown(with: event); return }
        if event.modifierFlags.contains(.command),
           let panel = window as? BarPanel, panel.performKeyEquivalent(with: event) { return }
        let flags = event.modifierFlags.intersection([.command, .shift, .control, .option])
        if event.keyCode == 36 || event.keyCode == 76 {
            guard !event.isARepeat else { return }
            if flags == .option { screen?() }
            else if flags == .shift { insertText("\n", replacementRange: selectedRange()) }
            else if flags.isEmpty { submit?() }
            else { super.keyDown(with: event) }
        } else if event.keyCode == 53 && flags.isEmpty {
            if !event.isARepeat { stop?() }
        } else {
            super.keyDown(with: event)
        }
    }
}

private final class Surface: NSView {
    override var isFlipped: Bool { true }
    var compact = true
    var expanded = false
    override func draw(_ dirtyRect: NSRect) {
        let r: CGFloat = compact ? 21 : 22
        let focused = window?.isKeyWindow == true && window?.firstResponder is Composer
        let border: CGFloat = focused ? 1.5 : 1
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: border / 2, dy: border / 2),
                                xRadius: r, yRadius: r)
        NSGradient(starting: NSColor(srgbRed: 0.17, green: 0.185, blue: 0.20, alpha: compact ? 0.94 : 0.99),
                   ending: NSColor(srgbRed: 0.11, green: 0.126, blue: 0.14, alpha: compact ? 0.95 : 0.99))?
            .draw(in: path, angle: 90)
        let sky = NSColor(srgbRed: 0.51, green: 0.81, blue: 1.0, alpha: 0.96)
        (focused ? sky : NSColor.white.withAlphaComponent(0.17)).setStroke()
        path.lineWidth = border
        path.stroke()
        guard !compact else {
            NSColor.white.withAlphaComponent(0.13).setFill()
            NSRect(x: 100, y: 15, width: 1, height: 16).fill()
            return
        }
        NSColor.white.withAlphaComponent(0.09).setFill()
        NSRect(x: 16, y: 60, width: bounds.width - 32, height: 1).fill()
        if expanded { NSRect(x: 16, y: 98, width: bounds.width - 32, height: 1).fill() }
        NSColor.white.withAlphaComponent(0.26).setFill()
        NSBezierPath(roundedRect: NSRect(x: bounds.midX - 19, y: 5, width: 38, height: 3),
                     xRadius: 1.5, yRadius: 1.5).fill()
    }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
    override func resetCursorRects() {
        super.resetCursorRects()
        addCursorRect(NSRect(x: 12, y: 0, width: bounds.width - 24, height: 11), cursor: .openHand)
    }
}

final class Chip: NSButton {
    private var hover: NSTrackingArea?
    private var resting = NSColor.clear
    private var over = false

    init(_ tooltip: String, _ target: AnyObject, _ selector: Selector) {
        super.init(frame: .zero)
        self.target = target
        action = selector
        setButtonType(.momentaryPushIn)
        isBordered = false
        focusRingType = .none
        wantsLayer = true
        toolTip = tooltip
        setAccessibilityLabel(tooltip)
        (cell as? NSButtonCell)?.lineBreakMode = .byTruncatingTail
    }

    required init?(coder: NSCoder) { nil }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    func style(_ symbol: String, _ text: String = "", tint: NSColor = frost,
               fill: NSColor = .clear, size: CGFloat = 12, round: CGFloat = 10) {
        let icon = symbol.isEmpty ? nil : NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        image = icon?.withSymbolConfiguration(.init(pointSize: size, weight: .semibold))
        imageHugsTitle = true
        imagePosition = symbol.isEmpty ? .noImage : text.isEmpty ? .imageOnly : .imageLeft
        contentTintColor = tint
        attributedTitle = NSAttributedString(string: text, attributes: [
            .foregroundColor: tint, .font: NSFont.systemFont(ofSize: 12, weight: .semibold)
        ])
        resting = fill
        layer?.cornerRadius = round
        layer?.cornerCurve = .continuous
        highlight()
    }

    private func highlight() {
        let color = over && isEnabled ? resting.blended(withFraction: 0.15, of: .white) ?? resting : resting
        layer?.backgroundColor = color.cgColor
        alphaValue = isEnabled ? 1 : 0.55
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let hover { removeTrackingArea(hover) }
        let next = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(next)
        hover = next
    }
    override func mouseEntered(with event: NSEvent) { over = true; highlight() }
    override func mouseExited(with event: NSEvent) { over = false; highlight() }
}

// Draft changes stay in this panel until the user applies one exact route.
// No credentials or account addresses are displayed or sent back to the bridge.
private final class ProfilePage: NSView {
    override var isFlipped: Bool { true }
    let origin: String
    let options: [Choice]
    private(set) var selection: Choice
    private var last: [String:String]
    var changed: (() -> Void)?
    var finish: ((String?) -> Void)?
    private let wasAutomatic: Bool

    init(state: State, current: Choice, recent: [String:String]) {
        origin = current.id
        selection = current
        options = state.choices
        last = recent
        wasAutomatic = state.automaticOn
        super.init(frame: .zero)
        setAccessibilityElement(false)
    }

    required init?(coder: NSCoder) { nil }

    // Layout wraps long model lists without introducing a second floating window.
    func arrange(_ width: CGFloat) {
        if frame.width == width && !subviews.isEmpty { return }
        subviews.forEach { $0.removeFromSuperview() }
        let edge: CGFloat = 18
        let left: CGFloat = width < 480 ? edge + 64 : edge + 82
        var y: CGFloat = 16
        let line = NSBox()
        line.boxType = .separator
        line.frame = NSRect(x: edge, y: 0, width: width - 2 * edge, height: 1)
        addSubview(line)

        func label(_ text: String, x: CGFloat, y: CGFloat, w: CGFloat, color: NSColor = quiet) {
            let field = NSTextField(labelWithString: text)
            field.frame = NSRect(x: x, y: y, width: w, height: 18)
            field.font = .systemFont(ofSize: 12, weight: .semibold)
            field.textColor = color
            field.lineBreakMode = .byTruncatingTail
            field.toolTip = text
            addSubview(field)
        }
        func row(_ title: String, _ values: [Choice], _ key: KeyPath<Choice,String>, _ pick: Selector) {
            label(title, x: edge, y: y + 7, w: left - edge - 3)
            var x = left
            var seen = Set<String>()
            let distinct = values.filter { seen.insert($0[keyPath:key]).inserted }
            for choice in distinct {
                let value = choice[keyPath:key]
                let active = value == selection[keyPath:key]
                let w = min(width - left - edge, max(76, ceil((value as NSString).size(withAttributes: [
                    .font: NSFont.systemFont(ofSize: 12, weight: .semibold)
                ]).width) + 40))
                if x > left && x + w > width - edge {
                    x = left
                    y += 37
                }
                let text = value.hasPrefix(title + " ") ? value : title + " " + value
                let button = Chip(text, self, pick)
                button.identifier = NSUserInterfaceItemIdentifier(choice.id)
                button.frame = NSRect(x: x, y: y, width: w, height: 31)
                button.style(active ? "checkmark" : "", value, tint: active ? ink : frost,
                             fill: active ? mint : shade, size: 10)
                button.setAccessibilityValue(active ? "선택됨" : "선택 안 됨")
                button.isEnabled = distinct.count > 1
                if distinct.count == 1 { button.alphaValue = 0.86 }
                addSubview(button)
                x += w + 6
            }
            y += 43
        }
        row("에이전트", options, \.agentTitle, #selector(pickAgent(_:)))
        let models = options.filter { $0.agentTitle == selection.agentTitle }
        row("모델", models, \.modelTitle, #selector(pickVariant(_:)))
        row("계정", models.filter { $0.modelTitle == selection.modelTitle },
            \.accountTitle, #selector(pickAccount(_:)))
        let warning = wasAutomatic && selection.id != origin
        let caption = warning ? "변경하면 자동 모드가 꺼집니다" : selection.name
        let breakLine = width < 514
        label(caption, x: edge, y: y + 9, w: width - (breakLine ? 2 * edge : 235),
              color: warning ? amber : frost)
        if breakLine { y += 30 }
        let back = Chip("선택 취소  Esc", self, #selector(cancel))
        back.style("xmark", "취소", fill: shade)
        back.frame = NSRect(x: width - edge - 190, y: y, width: 76, height: 33)
        addSubview(back)
        let apply = Chip("선택 적용", self, #selector(confirm))
        apply.style("checkmark", "선택 적용", tint: ink, fill: mint)
        apply.frame = NSRect(x: width - edge - 106, y: y, width: 106, height: 33)
        addSubview(apply)
        frame = NSRect(x: 0, y: 99, width: width, height: y + 48)
    }

    private func select(_ choice: Choice) {
        guard choice != selection else { return }
        last[selection.agentTitle] = selection.id
        selection = choice
        let width = frame.width
        frame.size.width = 0
        arrange(width)
        changed?()
    }
    private func item(_ button: NSButton) -> Choice? {
        options.first { $0.id == button.identifier?.rawValue }
    }
    @objc private func pickAgent(_ button: NSButton) {
        guard let choice = item(button), choice.agentTitle != selection.agentTitle else { return }
        let recent = last[choice.agentTitle]
        select(options.first { $0.id == recent && $0.agentTitle == choice.agentTitle } ?? choice)
    }
    @objc private func pickVariant(_ button: NSButton) {
        guard let choice = item(button) else { return }
        select(options.first {
            $0.agentTitle == choice.agentTitle && $0.modelTitle == choice.modelTitle
                && $0.accountTitle == selection.accountTitle
        } ?? choice)
    }
    @objc private func pickAccount(_ button: NSButton) {
        if let choice = item(button) { select(choice) }
    }
    @objc private func cancel() { finish?(nil) }
    @objc private func confirm() { finish?(selection.id) }
}

// Reuse the nonactivating input panel for consent. An application-modal alert
// could make Skydive the frontmost app and change which window the user meant.
private final class ConsentPage: NSView {
    override var isFlipped: Bool { true }

    init(width: CGFloat, state: State, target: AnyObject, accept: Selector, cancel: Selector) {
        super.init(frame: .zero)
        wantsLayer = true
        layer?.backgroundColor = NSColor(srgbRed: 0.105, green: 0.122, blue: 0.14, alpha: 1).cgColor
        layer?.cornerRadius = 20
        layer?.borderColor = amber.withAlphaComponent(0.62).cgColor
        layer?.borderWidth = 1
        var y: CGFloat = 20
        func paragraph(_ text: String, _ color: NSColor = frost, _ size: CGFloat = 13) {
            let label = NSTextField(wrappingLabelWithString: text)
            label.font = .systemFont(ofSize: size, weight: size > 13 ? .semibold : .regular)
            label.textColor = color
            label.maximumNumberOfLines = 0
            let bounds = NSRect(x: 0, y: 0, width: width - 44, height: 1000)
            let height = ceil(label.cell?.cellSize(forBounds: bounds).height ?? 60) + 3
            label.frame = NSRect(x: 22, y: y, width: bounds.width, height: height)
            addSubview(label)
            y += height + 10
        }
        paragraph("\(state.modelName) 자동 모드를 켤까요?", amber, 17)
        paragraph("할 일을 입력하고 Enter를 누르세요. 마이크를 켜면 말한 내용도 인식되는 대로 전달됩니다. 작업 중에도 지시를 바꿀 수 있습니다.")
        paragraph("선택한 모델에 현재 창과 요청한 앱의 실시간 영상, 지시를 보냅니다. 앱 조작과 공개 웹 탐색을 실행할 수 있습니다. 민감한 창은 먼저 닫아 주세요.")
        paragraph("영상이 바뀌거나 연속 관찰을 켜면 모델을 추가로 호출해 사용량이 늘어날 수 있습니다. 음성 신호로 지정한 동작은 인식 즉시 실행될 수 있습니다.", amber)
        if let hint = state.permissionHint, !hint.isEmpty {
            paragraph(hint, coral, 13)
        } else if !state.preparation.isEmpty {
            paragraph(state.preparation, quiet, 12)
        }
        paragraph("에이전트·모델·계정을 바꾸거나 작업을 중지하거나 앱을 종료하면 자동 모드가 해제됩니다. 입력창에서 Esc로 중지할 수 있습니다.", quiet, 12)
        let back = Chip("자동 모드 취소  Esc", target, cancel)
        back.style("xmark", "수동 유지", fill: shade)
        back.frame = NSRect(x: width - 256, y: y, width: 108, height: 34)
        let grant = Chip("이 모델에 자동 모드 허용", target, accept)
        grant.style("bolt.fill", "자동 켜기", tint: ink, fill: amber)
        grant.frame = NSRect(x: width - 140, y: y, width: 118, height: 34)
        addSubview(back)
        addSubview(grant)
        setFrameSize(NSSize(width: width, height: y + 52))
    }

    required init?(coder: NSCoder) { nil }
}

private struct Review {
    let model: String
    let app: NSRunningApplication
    let windowID: CGWindowID?
    let editing: Bool
    let frame: NSRect

    // Compare IDs only while consent is visible. No titles or window content.
    static func frontWindow(of app: NSRunningApplication) -> CGWindowID? {
        let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        let rows = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]]
        return rows?.first { row in
            row[kCGWindowOwnerPID as String] as? pid_t == app.processIdentifier &&
                row[kCGWindowLayer as String] as? Int == 0
        }?[kCGWindowNumber as String] as? CGWindowID
    }

    func valid(for state: State) -> Bool {
        state.model == model && state.canEnable && !app.isTerminated &&
            NSWorkspace.shared.frontmostApplication == app && Self.frontWindow(of: app) == windowID
    }
}

private final class Bar: NSObject, NSApplicationDelegate, NSWindowDelegate, NSMenuDelegate {
    private let panel = BarPanel(contentRect: NSRect(x: 0, y: 0, width: 356, height: 42),
                                 styleMask: [.borderless, .nonactivatingPanel],
                                 backing: .buffered, defer: false)
    private let surface = Surface()
    private let input = Composer()
    private let answer = NSTextView()
    private let typing = NSScrollView()
    private let reading = NSScrollView()
    private let status = NSTextField(labelWithString: "")
    private let summary = NSTextField(labelWithString: "")
    private let answerTitle = NSTextField(labelWithString: "응답")
    private lazy var model = Chip("모델 선택", self, #selector(chooseModel))
    private lazy var automatic = Chip("자동 모드", self, #selector(toggleAutomatic))
    private lazy var watch = Chip("연속 관찰 시작", self, #selector(startWatching))
    private let tray = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private lazy var screen = Chip("화면 작업 시작 · 창 선택  ⌥↩", self, #selector(startScreen))
    private lazy var details = Chip("상세 창", self, #selector(openDetails))
    private lazy var lips = Chip("입모양 입력", self, #selector(toggleLips))
    private var lipPage: LipPane?
    private var lipSession: String?
    private var pendingCandidate: String?
    private lazy var voice = Chip("음성 입력", self, #selector(mic))
    private lazy var submit = Chip("보내기  ↩", self, #selector(send))
    private lazy var stop = Chip("중지  Esc", self, #selector(haltOrResume))
    private lazy var fold = Chip("작게 접기", self, #selector(collapse))
    private lazy var dismiss = Chip("입력창 숨기기  ⌘W", self, #selector(hide))
    private lazy var reopen = Chip("모델과 작업 도구 펼치기", self, #selector(openTools))
    private lazy var expand = Chip("응답 펼치기 또는 접기", self, #selector(toggleAnswer))
    private lazy var copy = Chip("응답 복사", self, #selector(copyAnswer))
    private var state = State.idle
    private var quitting = false
    private var deferred: [String] = []
    private var toolsOpen = false
    private var submitted: String?
    private var lastPrompt: String?
    private var review: Review?
    private var monitor: Timer?
    private var modePending = false
    private var picker: ProfilePage?
    private var recentChoices: [String:String] = [:]

    func applicationDidFinishLaunching(_ notification: Notification) {
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isExcludedFromWindowsMenu = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.appearance = NSAppearance(named: .darkAqua)
        panel.delegate = self
        panel.contentView = surface
        surface.compact = true
        panel.shortcut = { [weak self] key in
            guard let self else { return }
            switch key {
            case "automatic": self.toggleAutomatic()
            case "warm": self.prepareModel()
            case "watch": self.startWatching()
            case "mic": self.mic()
            case "hide": self.hide()
            case "quit": self.shutdown(notify: true)
            default: self.escape()
            }
        }
        configure(typing, text: input, editing: true)
        configure(reading, text: answer, editing: false)
        input.setAccessibilityLabel("Skydive 명령 입력")
        answer.setAccessibilityLabel("응답 내용")
        input.submit = { [weak self] in self?.send() }
        input.screen = { [weak self] in self?.startScreen() }
        input.stop = { [weak self] in self?.escape() }
        input.commit = { [weak self] in
            self?.updateButtons()
            DispatchQueue.main.async {
                self?.flushDrafts()
                self?.fitDraft()
            }
        }
        status.font = .systemFont(ofSize: 11, weight: .semibold)
        summary.font = .systemFont(ofSize: 11)
        summary.textColor = quiet
        answerTitle.font = .systemFont(ofSize: 12, weight: .semibold)
        answerTitle.textColor = mint
        for label in [status, summary, answerTitle] {
            label.lineBreakMode = .byTruncatingTail
            label.maximumNumberOfLines = 1
            label.isSelectable = false
        }
        for view in [typing, reading, status, summary, answerTitle, model, automatic, screen, watch, details, voice, lips,
                     submit, stop, fold, dismiss, reopen, expand, copy] as [NSView] {
            surface.addSubview(view)
        }
        fold.style("minus", tint: quiet)
        dismiss.style("xmark", tint: quiet)
        copy.style("doc.on.doc", "복사", tint: frost, fill: shade)
        tray.menu = actionMenu()
        tray.button?.setAccessibilityLabel("Skydive Agent")
        let menu = actionMenu()
        surface.menu = menu
        dismiss.menu = menu
        refresh()
        layout(center: true)
        if ProcessInfo.processInfo.environment["SKYDIVE_START_HIDDEN"] != "1" {
            show()
        }
        emit("ready")
        listen()
    }

    private func actionMenu() -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.delegate = self
        return menu
    }

    private func keyHint(_ key: String) -> String { panel.localShortcuts ? "  " + key : "" }

    private var canPrepare: Bool {
        lipSession == nil && picker == nil && state.automaticOn && state.canPick && !state.preparation.isEmpty && state.preparing != true &&
            !modePending && review == nil
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        @discardableResult
        func add(_ title: String, _ action: Selector? = nil, enabled: Bool = true) -> NSMenuItem {
            let item = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            item.target = self
            item.isEnabled = action != nil && enabled
            return item
        }
        let mode = state.armed ? (state.automaticOn ? "자동 켜짐" : "수동") : "중지됨"
        add("Skydive Agent  ·  \(state.modelName)  ·  \(mode)")
        if let hint = state.hotkeyHint, !hint.isEmpty { add(hint) }
        add("입력창 열기", #selector(reopenPanel))
        add("상단 가운데로 이동", #selector(recenter))
        add(lipSession == nil ? "입모양 입력 열기" : "입모양 입력 닫기", #selector(toggleLips),
            enabled: lipSession != nil || canOpenLips)
        add("에이전트 · 모델 · 계정 선택", #selector(showPicker), enabled: state.canPick && review == nil)
        add("이전 지시 불러오기", #selector(restorePrompt), enabled: canRestore)
        if panel.isVisible { add("입력창 숨기기", #selector(hide)) }
        if state.armed {
            add("중지", #selector(halt))
        } else {
            add("다시 시작", #selector(resume), enabled: state.canResume)
        }
        menu.addItem(.separator())
        if panel.isVisible {
            let toggle = state.automaticOn ? "자동 모드 끄기" : "자동 모드 켜기"
            add(toggle + keyHint("⌘⇧A"), #selector(toggleAutomatic), enabled: automatic.isEnabled)
            add("이 지시로 연속 관찰 시작" + keyHint("⌘⇧L"), #selector(startWatching), enabled: watch.isEnabled)
            if !state.preparation.isEmpty {
                add("모델 미리 준비" + keyHint("⌘⇧P"), #selector(prepareModel),
                    enabled: canPrepare).toolTip = state.preparation
            }
        }
        add("상세 창 열기", #selector(openDetails), enabled: review == nil)
        menu.addItem(.separator())
        add("음성 인식 언어")
        for (code, label) in [("ko", "한국어"), ("en", "English")] {
            let item = add(label, #selector(selectLanguage(_:)),
                           enabled: state.canPick && state.speechLanguage != nil && review == nil)
            item.state = state.speechLanguage == code ? .on : .off
            item.representedObject = code
        }
        menu.addItem(.separator())
        add("전역 단축키")
        for (preset, label) in [("default", "기본   ⌃⇧Space  /  ⌃⇧F12"),
                                ("alternate", "보조   ⌃⌥⇧Space  /  ⌃⌥⇧F12"),
                                ("off", "전역 단축키 끔")] {
            let item = add(label, #selector(selectHotkeys(_:)), enabled: state.hotkeys != nil)
            item.state = state.hotkeys == preset ? .on : .off
            item.representedObject = preset
        }
        let local = add("입력창 전용 단축키", #selector(toggleLocalShortcuts))
        local.state = panel.localShortcuts ? .on : .off
        local.toolTip = "입력 중에만 ⌘D 마이크 · ⌘⇧A 자동 모드 · ⌘⇧L 연속 관찰 · ⌘⇧P 모델 준비"
        menu.addItem(.separator())
        add("권한 다시 확인", #selector(checkPermissions))
        if let hint = state.permissionHint, !hint.isEmpty {
            add(hint)
            add("손쉬운 사용 설정 열기", #selector(showAccessibility))
            add("화면 기록 설정 열기", #selector(showScreenCapture))
        }
        add("Skydive 종료", #selector(quit))
    }

    @objc private func checkPermissions() {
        emit("permissions")
    }

    @objc private func showAccessibility() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func showScreenCapture() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func selectHotkeys(_ sender: NSMenuItem) {
        guard let preset = sender.representedObject as? String, state.hotkeys != nil else { return }
        emit("hotkeys", preset: preset)
    }

    @objc private func selectLanguage(_ sender: NSMenuItem) {
        guard let language = sender.representedObject as? String, state.canPick, state.speechLanguage != nil,
              review == nil else { return }
        emit("language", language: language)
    }

    @objc private func toggleLocalShortcuts() {
        panel.localShortcuts.toggle()
        UserDefaults.standard.set(panel.localShortcuts, forKey: "SkydiveComposerShortcuts")
        updateButtons()
    }

    private var canRestore: Bool {
        lipSession == nil && lastPrompt != nil && input.string.isEmpty && !input.hasMarkedText() && deferred.isEmpty &&
            state.canPick && review == nil
    }

    @objc private func restorePrompt() {
        // Restore locally for editing. The user decides whether to send again.
        guard canRestore, let prompt = lastPrompt else { return }
        show()
        input.insertText(prompt, replacementRange: input.selectedRange())
        input.scrollRangeToVisible(input.selectedRange())
    }

    private func configure(_ scroll: NSScrollView, text: NSTextView, editing: Bool) {
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = true
        scroll.scrollerStyle = .overlay
        scroll.autohidesScrollers = true
        scroll.hasHorizontalScroller = false
        text.drawsBackground = false
        text.isRichText = false
        text.importsGraphics = false
        text.isEditable = editing
        text.isSelectable = true
        text.allowsUndo = editing
        text.font = NSFont.systemFont(ofSize: editing ? 15 : 14, weight: .regular)
        text.textColor = frost
        text.insertionPointColor = mint
        text.isAutomaticQuoteSubstitutionEnabled = false
        text.isAutomaticDashSubstitutionEnabled = false
        text.isAutomaticSpellingCorrectionEnabled = false
        text.isAutomaticTextReplacementEnabled = false
        text.isAutomaticLinkDetectionEnabled = false
        text.isContinuousSpellCheckingEnabled = false
        text.isHorizontallyResizable = false
        text.isVerticallyResizable = true
        text.autoresizingMask = [.width]
        text.minSize = .zero
        text.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        text.textContainerInset = NSSize(width: 0, height: 1)
        text.textContainer?.lineFragmentPadding = 0
        text.textContainer?.containerSize = NSSize(width: 500, height: CGFloat.greatestFiniteMagnitude)
        text.textContainer?.widthTracksTextView = true
        scroll.documentView = text
    }

    private func place(_ scroll: NSScrollView, x: CGFloat, y: CGFloat, width: CGFloat, height: CGFloat) {
        scroll.frame = NSRect(x: x, y: y, width: width, height: height)
        if let text = scroll.documentView as? NSTextView {
            let size = scroll.contentSize
            text.minSize = size
            text.setFrameSize(NSSize(width: size.width, height: max(size.height, text.frame.height)))
            text.sizeToFit()
        }
    }

    private var working: Bool {
        !state.armed || state.running || state.live || state.listening || state.busy
    }

    private func fitDraft() {
        guard !input.hasMarkedText(), surface.compact else { return }
        // Do not move other controls or unfold the panel as the user types.
        let shouldHide = input.string.isEmpty || lipSession != nil
        if submit.isHidden != shouldHide {
            layout()
            return
        }
        input.scrollRangeToVisible(input.selectedRange())
    }

    private func layout(center: Bool = false) {
        guard review == nil else { return }
        let display = center ? (NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) }
                                ?? NSScreen.main) : (panel.screen ?? NSScreen.main)
        guard let visible = display?.visibleFrame else { return }
        let small = surface.compact
        let open = !small && surface.expanded && picker == nil && lipSession == nil
        let approval = state.pending > 0
        let compactWidth: CGFloat = approval && lipSession == nil ? 544 : 500
        let width = min(small ? compactWidth : 588, visible.width - 20)
        picker?.arrange(width)
        if let pane = lipPage, pane.frame.width != width {
            pane.render(pane.snapshot, width: width)
        }
        let narrow = width < 600
        let bounds = (state.answer as NSString).boundingRect(
            with: NSSize(width:max(48, width-62),height:1000),
            options:[.usesLineFragmentOrigin,.usesFontLeading],
            attributes:[.font:answer.font ?? NSFont.systemFont(ofSize:14)])
        let answerHeight = min(340, max(192, ceil(bounds.height)+170), visible.height-28)
        let height = small ? 46 + (lipPage?.frame.height ?? 0) : open ? answerHeight : 99 + (picker?.frame.height ?? 0)
        let centerX = center ? visible.midX : panel.frame.midX
        let topY = center ? visible.maxY - 10 : panel.frame.maxY
        let origin = NSPoint(x: max(visible.minX, min(centerX - width / 2, visible.maxX - width)),
                             y: max(visible.minY, min(topY - height, visible.maxY - height)))
        let frame = NSRect(origin: origin, size: NSSize(width: width, height: height)).integral
        if !panel.frame.equalTo(frame) { panel.setFrame(frame, display: true) }
        for view in [status, summary, fold] as [NSView] { view.isHidden = small }
        for view in [reading, answerTitle, copy] as [NSView] { view.isHidden = !open }
        watch.isHidden = small || !state.automaticOn || working || width < 540
        screen.isHidden = false
        submit.isHidden = false
        dismiss.isHidden = false
        reopen.isHidden = !small || lipSession != nil
        lips.isHidden = false
        expand.isHidden = small || state.answer.isEmpty || picker != nil || lipSession != nil
        details.isHidden = small && (!approval || lipSession != nil)
        stop.isHidden = !working
        let stopColor = state.armed ? coral : mint
        let stopTitle = state.armed ? "중지" : state.canResume ? "다시 시작" : "대기 중"
        stop.isEnabled = state.armed || state.canResume
        stop.toolTip = state.armed ? "중지  Esc" : "다시 시작 · 자동 모드와 마이크는 꺼진 상태로 돌아갑니다"
        stop.setAccessibilityLabel(stop.toolTip ?? stopTitle)
        stop.style(state.armed ? "stop.fill" : "play.fill", small ? "" : stopTitle,
                   tint: stopColor, fill: stopColor.withAlphaComponent(0.15), size: 12, round: small ? 14 : 10)
        screen.style("macwindow", small || narrow ? "" : "창 선택", tint: small ? quiet : frost,
                     fill: small ? .clear : shade, size: small ? 14 : 12)
        if small {
            // The close target stays visible and stationary even while dictating.
            let activeCamera = lipPage?.snapshot.capturing == true
            let title = state.model == "local" ? "에이전트" : state.selected?.agentTitle ?? "모델"
            model.style("chevron.down", title, tint: mint, fill: .clear, size: 9)
            model.frame = NSRect(x: 9, y: 8, width: 86, height: 30)
            dismiss.frame = NSRect(x: width - 36, y: 8, width: 28, height: 30)
            reopen.frame = NSRect(x: width - 64, y: 8, width: 28, height: 30)
            automatic.frame = NSRect(x: width - 120, y: 8, width: 54, height: 30)
            automatic.isHidden = lipSession != nil
            voice.isHidden = lipSession != nil
            voice.frame = NSRect(x: width - 154, y: 7, width: 32, height: 32)
            lips.style(activeCamera ? "video.fill" : "video", tint: lipSession != nil ? ink : frost,
                       fill: lipSession != nil ? mint : .clear, size: 14, round: 14)
            lips.frame = NSRect(x: width - (lipSession != nil ? 72 : 188), y: 7, width: 32, height: 32)
            var edge = lips.frame.minX - 3
            submit.isHidden = input.string.isEmpty || lipSession != nil
            if !submit.isHidden {
                edge -= 32
                submit.frame = NSRect(x: edge, y: 8, width: 30, height: 30)
            }
            if !stop.isHidden {
                edge -= 31
                stop.frame = NSRect(x: edge, y: 9, width: 28, height: 28)
            }
            if !details.isHidden {
                edge -= 68
                details.frame = NSRect(x: edge, y: 9, width: 66, height: 28)
            }
            screen.isHidden = true
            place(typing, x: 111, y: 12, width: max(36, edge - 115), height: 22)
            fitDraft()
        } else {
            automatic.isHidden = false
            voice.isHidden = false
            let cameraWidth: CGFloat = narrow ? 37 : 90
            let cameraX = width - 101 - cameraWidth
            place(typing, x: 18, y: 11, width: cameraX - 28, height: 46)
            lips.frame = NSRect(x: cameraX, y: 15, width: cameraWidth, height: 37)
            let activeCamera = lipPage?.snapshot.capturing == true
            lips.style(activeCamera ? "video.fill" : "video", narrow ? "" : "입모양",
                       tint: activeCamera ? ink : mint,
                       fill: activeCamera ? mint : mint.withAlphaComponent(lipSession != nil ? 0.22 : 0.09),
                       size: 14, round: 16)
            voice.frame = NSRect(x: width - 93, y: 15, width: 37, height: 37)
            submit.frame = NSRect(x: width - 49, y: 15, width: 37, height: 37)
            let full = width >= 750
            let title = state.model == "local" ? "에이전트" :
                full ? state.modelName : state.selected?.agentTitle ?? "에이전트"
            model.style(picker == nil ? "chevron.down" : "chevron.up", title,
                        tint: mint, fill: mint.withAlphaComponent(0.11), size: 10)
            model.frame = NSRect(x: 12, y: 65, width: full ? 222 : narrow ? 94 : 112, height: 27)
            automatic.frame = NSRect(x: model.frame.maxX + 6, y: 65, width: 86, height: 27)
            screen.frame = NSRect(x: automatic.frame.maxX + 6, y: 65, width: narrow ? 32 : 78, height: 27)
            let detailWidth: CGFloat = approval ? 80 : 58
            let right = width - 66 - detailWidth
            fold.frame = NSRect(x: width - 63, y: 66, width: 25, height: 26)
            dismiss.frame = NSRect(x: width - 36, y: 66, width: 25, height: 26)
            details.frame = NSRect(x: right, y: 65, width: detailWidth, height: 27)
            let stopWidth: CGFloat = state.armed ? 60 : 86
            stop.frame = NSRect(x: right - stopWidth - 5, y: 65, width: stopWidth, height: 27)
            let end = (working ? stop.frame.minX : right) - 5
            let hasAnswer = !state.answer.isEmpty
            let shortWatch = width < 665
            watch.frame = NSRect(x: screen.frame.maxX + 6, y: 65, width: shortWatch ? 32 : 91, height: 27)
            watch.style("eye", shortWatch ? "" : "연속 관찰", tint: mint, fill: mint.withAlphaComponent(0.10), size: 12)
            let start = (watch.isHidden ? screen.frame.maxX : watch.frame.maxX) + 10
            let textWidth = max(0, end - start - (hasAnswer ? 28 : 1))
            status.frame = NSRect(x: start, y: hasAnswer ? 65 : 71, width: textWidth, height: 15)
            summary.frame = NSRect(x: start, y: 79, width: textWidth, height: 15)
            expand.frame = NSRect(x: end - 27, y: 65, width: 25, height: 27)
            if open {
                answerTitle.frame = NSRect(x: 18, y: 112, width: 124, height: 19)
                copy.frame = NSRect(x: width - 75, y: 106, width: 60, height: 26)
                place(reading, x: 18, y: 140, width: width - 36, height: height - 154)
            }
        }
        surface.needsDisplay = true
        panel.invalidateShadow()
    }

    private func updateButtons() {
        let active = state.running || state.live
        let changing = modePending || review != nil || picker != nil || lipSession != nil
        lips.isEnabled = lipSession != nil || canOpenLips
        lips.toolTip = lipSession != nil ? "무음 입력 닫기" : state.listening ?
            "마이크를 끈 뒤 입모양 입력을 열 수 있습니다" : "카메라로 입모양을 읽고 초안 만들기 · 마이크 사용 안 함"
        lips.setAccessibilityLabel("입모양 입력")
        let enabled = state.automaticOn
        let pickFirst = state.model == "local"
        automatic.isEnabled = !changing && (enabled || state.canEnable || (pickFirst && state.canPick))
        automatic.style(enabled ? "bolt.fill" : "bolt", surface.compact ? "자동" : enabled ? "자동 켜짐" : "자동 켜기", tint: enabled ? ink : frost,
                        fill: enabled ? amber : shade, size: 11, round: surface.compact ? 14 : 10)
        automatic.toolTip = (enabled ? "자동 모드 켜짐 · 수동으로 전환" :
            !state.armed ? "다시 시작을 누른 뒤 자동 모드를 켜세요" :
            pickFirst ? "먼저 화면을 볼 모델을 선택하세요" :
            state.automaticAvailable != true ? "자동 모드를 사용할 수 없습니다. 설치 상태를 확인하세요" :
            "선택한 모델에 자동 모드 허용") + keyHint("⌘⇧A")
        automatic.setAccessibilityLabel(automatic.toolTip ?? "자동 모드")
        let canSubmit = !changing && state.armed && (!state.listening || state.live) &&
            (!state.busy || state.live) && (!state.running || state.live)
        let filled = !input.string.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        watch.isEnabled = enabled && canSubmit && !active && filled
        watch.toolTip = "연속 관찰 시작 · 지시한 창의 영상을 반복해서 보냅니다" + keyHint("⌘⇧L")
        watch.setAccessibilityLabel(watch.toolTip ?? "연속 관찰")
        watch.alphaValue = watch.isEnabled ? 1 : 0.65
        submit.isEnabled = canSubmit && filled
        submit.style("arrow.up", tint: ink, fill: mint, size: 16, round: surface.compact ? 15 : 18.5)
        submit.toolTip = active ? "추가 지시 보내기  ↩" : enabled ? "자동으로 요청 보내기  ↩" : "보내기  ↩"
        screen.isEnabled = canSubmit && !active
        screen.alphaValue = screen.isEnabled ? 1 : 0.55
        model.isEnabled = !modePending && review == nil && lipSession == nil && state.canPick
        model.toolTip = "에이전트 · 모델 · 계정 선택  " + state.modelName
        model.setAccessibilityLabel("에이전트 · 모델 · 계정 선택")
        model.setAccessibilityValue(state.modelName)
        voice.isEnabled = !changing && (state.listening || (state.armed && (!state.busy || state.live) &&
                                                            (!state.running || state.live)))
        voice.style(state.listening ? "waveform" : "mic.fill",
                    tint: state.listening ? coral : active ? mint : frost,
                    fill: state.listening ? coral.withAlphaComponent(0.18) : surface.compact ? .clear : shade,
                    size: 16, round: surface.compact ? 16 : 18.5)
        let micAction = state.listening ? "음성 입력 중지" : active ? "작업 중 음성 지시" : "받아쓰기"
        voice.toolTip = (enabled ? (state.listening ? "듣기 중지" : "마이크 켜기") +
            " · 자동 모드에서 음성은 즉시 전송됩니다" : micAction) + keyHint("⌘D") +
            "  " + state.voice + " · " + state.languageName
        voice.setAccessibilityLabel(voice.toolTip ?? "음성 입력")
        voice.setAccessibilityValue(state.listening ? state.voice + " · " + state.status : "꺼짐")
        input.toolTip = "Enter 보내기  ·  ⇧↩ 줄바꿈  ·  ⌥↩ 창 선택  ·  Esc 중지" +
            keyHint("·  ⌘D 마이크  ·  ⌘⇧A 자동 모드  ·  ⌘⇧L 연속 관찰")
        dismiss.toolTip = "입력창 숨기기  ⌘W  ·  메뉴 막대에서 다시 열기"
    }

    private func refresh() {
        if state.answer.isEmpty { surface.expanded = false }
        if answer.string != state.answer {
            answer.string = state.answer
            answer.setSelectedRange(NSRange(location: 0, length: 0))
            answer.scrollToBeginningOfDocument(nil)
        }
        let active = state.running || state.live
        let description = lipSession != nil ? (state.live ? "무음 입력 · 작업은 전송 또는 계속으로 재개" : "무음 입력 · 후보를 고른 뒤 전송하세요") : picker != nil ? "조합을 고르고 선택 적용을 누르세요" :
            state.listening ? state.voice + " · " + state.status : state.status
        if lipSession != nil {
            input.hint = "후보를 고르면 여기에 입력됩니다"
        } else if !state.armed {
            input.hint = state.canResume ? "▶ 눌러 다시 시작" : state.status
        } else if active && surface.compact {
            let phase = state.status.hasPrefix("발화 감지") ? "발화 감지 · 동작 보류" : state.status
            input.hint = phase
        } else if state.live {
            input.hint = state.listening ? "말하거나 추가 지시를 입력하세요" : "추가 지시를 입력하세요"
        } else if active || state.busy {
            input.hint = state.status
        } else if state.listening {
            input.hint = state.status
        } else if surface.compact && !state.answer.isEmpty {
            input.hint = "답변 도착 · 말풍선 열기"
        } else {
            input.hint = state.automaticOn ? (surface.compact ? "지시 입력 또는 마이크" :
                "할 일을 적고 Enter를 누르거나 마이크를 켜고 말하세요") :
                surface.compact ? "할 일을 입력하세요" :
                state.model == "local" ? "에이전트를 선택하고 자동을 켜거나 로컬 명령을 입력하세요" :
                "질문을 입력하세요. 지금 보는 화면에서 작업하려면 자동을 켜세요"
        }
        input.setAccessibilityHelp(description)
        status.stringValue = description.isEmpty ? "입력 대기" : description
        status.textColor = state.listening ? coral : state.armed ? mint : quiet
        status.toolTip = status.stringValue
        tray.button?.image = NSImage(systemSymbolName: lipPage?.snapshot.capturing == true ? "video.fill" : state.listening ? "waveform.circle.fill" : "paperplane.fill",
                                    accessibilityDescription: "Skydive Agent")
        tray.button?.toolTip = "Skydive Agent  ·  " + description
        summary.stringValue = state.answer.split(whereSeparator: { $0.isNewline }).first.map(String.init) ?? ""
        details.style(state.pending > 0 ? "checkmark.circle.fill" : "sidebar.right",
                      state.pending > 0 ? "승인 \(state.pending)" : "상세",
                      tint: state.pending > 0 ? ink : frost, fill: state.pending > 0 ? mint : shade)
        details.toolTip = state.pending > 0 ? "승인 대기 중인 작업 열기" : "상세 창 열기"
        details.setAccessibilityLabel(details.toolTip ?? "상세")
        expand.style(surface.expanded ? "chevron.up" : "chevron.down", tint: quiet)
        reopen.style(state.answer.isEmpty ? "chevron.down" : "text.bubble.fill",
                     tint: state.answer.isEmpty ? quiet : mint)
        reopen.toolTip = state.answer.isEmpty ? state.modelName + " · 모델 선택 및 상세 창" : "응답과 작업 도구 열기"
        updateButtons()
        layout()
    }

    private var canOpenLips: Bool {
        !quitting && !modePending && review == nil && picker == nil && !state.busy &&
            (!state.running || state.live) && !state.listening && !input.hasMarkedText()
    }

    @objc private func toggleLips() {
        if lipSession != nil { closeLips(); return }
        guard canOpenLips else { return }
        if !panel.isVisible { show() }
        let session = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        lipSession = session
        surface.compact = true
        surface.expanded = false
        toolsOpen = false
        refresh()
        emit("lip_open", session: session)
    }

    private func closeLips(notify: Bool = true) {
        guard let session = lipSession else { return }
        lipSession = nil
        pendingCandidate = nil
        lipPage?.removeFromSuperview()
        lipPage = nil
        if notify { emit("lip_close", session: session) }
        refresh()
        if panel.isKeyWindow { panel.makeFirstResponder(input) }
    }

    private func lipState(_ update: LipState) {
        guard update.session == lipSession, panel.isVisible else { return }
        let page = lipPage ?? LipPane()
        if lipPage == nil {
            lipPage = page
            page.onResize = { [weak self] in self?.layout() }
            page.send = { [weak self, weak page] op, text in
                guard let self, let page, page === self.lipPage, let session = self.lipSession else { return }
                if op == "lip_close" { self.closeLips(); return }
                if op == "lip_pick" {
                    guard let text, self.pendingCandidate == nil, !self.input.hasMarkedText(),
                          page.snapshot.candidates.contains(where: { $0.text == text }) else { return }
                    guard self.lipInsertion(text) != nil else {
                        self.status.stringValue = "1,000자를 넘습니다. 초안을 줄여 주세요."
                        return
                    }
                    self.pendingCandidate = text
                }
                self.emit(op, text: text, session: session)
            }
            surface.addSubview(page)
        }
        let before = page.frame.height
        let phase = page.snapshot.phase
        page.render(update, width: surface.frame.width)
        if phase != update.phase || before != page.frame.height { refresh() }
    }

    private func acceptLipDraft(_ command: Command) {
        guard let text = command.text, let session = command.session, lipSession == session,
              text == pendingCandidate, panel.isVisible, !input.hasMarkedText() else { return }
        pendingCandidate = nil
        guard let word = lipInsertion(text) else { return }
        let range = input.selectedRange()
        panel.makeFirstResponder(input)
        input.insertText(word, replacementRange: range)
        input.scrollRangeToVisible(input.selectedRange())
    }

    private func lipInsertion(_ text: String) -> String? {
        let range = input.selectedRange()
        let original = input.string as NSString
        guard range.location != NSNotFound, NSMaxRange(range) <= original.length else { return nil }
        var word = text
        if range.length == 0 && range.location > 0 {
            let left = original.substring(to: range.location)
            if left.last?.isWhitespace == false { word = " " + word }
        }
        if range.length == 0 && range.location < original.length {
            let right = original.substring(from: range.location)
            if right.first?.isWhitespace == false && right.first?.isPunctuation == false { word += " " }
        }
        return original.replacingCharacters(in: range, with: word).unicodeScalars.count <= 1000 ? word : nil
    }

    @objc private func startWatching() {
        guard state.automaticOn, panel.isVisible, watch.isEnabled, !input.hasMarkedText() else { return }
        submitted = input.string
        emit("watch", text: input.string)
    }

    @objc private func prepareModel() {
        guard panel.isVisible, canPrepare, !input.hasMarkedText() else { return }
        emit("warm")
    }

    @objc private func toggleAutomatic() {
        if review != nil { cancelReview(); return }
        guard panel.isVisible, automatic.isEnabled, !modePending else { return }
        if state.automaticOn {
            modePending = true
            updateButtons()
            emit("manual")
            return
        }
        if state.model == "local" {
            chooseModel()
            return
        }
        guard state.canEnable, !input.hasMarkedText(),
              let prior = NSWorkspace.shared.frontmostApplication,
              prior.processIdentifier != getpid(), !prior.isTerminated,
              let visible = (panel.screen ?? NSScreen.main)?.visibleFrame else {
            status.stringValue = "작업할 창을 먼저 열어 주세요"
            return
        }
        let context = Review(model: state.model, app: prior, windowID: Review.frontWindow(of: prior),
                             editing: panel.firstResponder === input, frame: panel.frame)
        let page = ConsentPage(width: min(490, visible.width - 20), state: state,
                               target: self, accept: #selector(confirmAutomatic), cancel: #selector(cancelReview))
        guard context.valid(for: state) else { return }
        review = context
        panel.reviewing = true
        updateButtons()
        panel.makeFirstResponder(nil)
        let size = page.frame.size
        let x = min(visible.maxX - size.width, max(visible.minX, panel.frame.midX - size.width / 2))
        let y = min(visible.maxY - size.height, max(visible.minY, panel.frame.maxY - size.height))
        panel.setFrame(NSRect(origin: NSPoint(x: x, y: y), size: size), display: false)
        panel.contentView = page
        panel.invalidateShadow()
        panel.makeKeyAndOrderFront(nil)
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didActivateApplicationNotification, NSWorkspace.activeSpaceDidChangeNotification] {
            center.addObserver(self, selector: #selector(contextChanged(_:)), name: name, object: nil)
        }
        monitor = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in
            guard let self, let review = self.review else { return }
            if !review.valid(for: self.state) { self.cancelReview() }
        }
    }

    @objc private func contextChanged(_ notification: Notification) {
        guard let review else { return }
        if notification.name == NSWorkspace.activeSpaceDidChangeNotification || !review.valid(for: state) {
            cancelReview()
        }
    }

    @objc private func confirmAutomatic() {
        guard let context = review else { return }
        let confirmed = context.valid(for: state)
        cancelReview()
        guard confirmed, context.valid(for: state), !quitting, panel.isVisible else { return }
        modePending = true
        refresh()
        panel.makeFirstResponder(input)
        emit("auto", model: context.model)
    }

    @objc private func cancelReview() {
        guard let context = review else { return }
        review = nil
        monitor?.invalidate()
        monitor = nil
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        panel.reviewing = false
        panel.contentView = surface
        panel.setFrame(context.frame, display: false)
        refresh()
        if context.editing && panel.isKeyWindow { panel.makeFirstResponder(input) }
        // Restore only focus accidentally taken by this process. Never steal
        // focus back if the user deliberately switched to another application.
        if NSWorkspace.shared.frontmostApplication?.processIdentifier == getpid(),
           !context.app.isTerminated {
            _ = context.app.activate(options: [])
        }
    }

    @objc private func showPicker() {
        show()
        chooseModel()
    }

    @objc private func chooseModel() {
        if picker != nil { endSelection(); return }
        guard model.isEnabled, state.canPick, !input.hasMarkedText(),
              let current = state.selected else { return }
        surface.compact = false
        let form = ProfilePage(state: state, current: current, recent: recentChoices)
        picker = form
        form.changed = { [weak self] in self?.layout() }
        form.finish = { [weak self] id in self?.endSelection(id) }
        surface.addSubview(form)
        refresh()
    }

    private func endSelection(_ id: String? = nil) {
        guard let form = picker else { return }
        picker = nil
        surface.compact = !toolsOpen
        form.removeFromSuperview()
        if let id, form.origin == state.model, id != state.model, id == form.selection.id,
           state.canPick, !modePending, !input.hasMarkedText(), state.choices == form.options {
            modePending = true
            emit("select", model: id)
        }
        refresh()
        if panel.isKeyWindow { panel.makeFirstResponder(input) }
    }

    @objc private func send() { submitText("send") }
    @objc private func startScreen() { submitText("screen") }

    private func submitText(_ op: String) {
        guard !input.hasMarkedText(), op == "send" ? submit.isEnabled : screen.isEnabled else { return }
        submitted = input.string
        emit(op, text: input.string)
    }

    @objc private func mic() { if voice.isEnabled { emit("mic") } }
    private func escape() {
        if lipSession != nil { hide() }
        else if picker != nil || review != nil || working { halt() }
        else { hide() }
    }

    @objc private func halt() {
        if lipSession != nil { closeLips() }
        else if picker != nil { endSelection() }
        else if review != nil { cancelReview() }
        else if state.armed { emit("stop") }
    }
    @objc private func haltOrResume() {
        if state.armed {
            if lipSession != nil { closeLips(); emit("stop") } else { halt() }
        } else { resume() }
    }
    @objc private func resume() {
        guard state.canResume, review == nil else { return }
        closeLips()
        show()
        emit("resume")
    }
    @objc private func openDetails() { closeLips(); endSelection(); emit("details") }
    @objc private func quit() { shutdown(notify: true) }
    @objc private func copyAnswer() {
        guard !state.answer.isEmpty else { return }
        let board = NSPasteboard.general
        board.clearContents()
        board.setString(state.answer, forType: .string)
    }

    @objc private func toggleAnswer() {
        guard !state.answer.isEmpty else { return }
        surface.expanded.toggle()
        refresh()
    }

    @objc private func show() {
        reveal(recenter: false)
    }

    @objc private func recenter() {
        reveal(recenter: true)
    }

    @objc private func reopenPanel() {
        // A separate scope dialog may also belong to this prompt.
        show()
        emit("reopen")
    }

    private func reveal(recenter: Bool) {
        closeLips()
        endSelection()
        cancelReview()
        toolsOpen = false
        surface.compact = true
        surface.expanded = false
        refresh()
        if recenter { layout(center: true) }
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(input)
        flushDrafts()
    }

    @objc private func openTools() {
        toolsOpen = true
        surface.compact = false
        surface.expanded = !state.answer.isEmpty
        refresh()
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(input)
    }

    @objc private func collapse() {
        closeLips()
        endSelection()
        toolsOpen = false
        surface.compact = true
        surface.expanded = false
        panel.makeFirstResponder(nil)
        panel.resignKey()
        refresh()
    }

    @objc private func hide() {
        closeLips()
        endSelection()
        cancelReview()
        guard panel.isVisible else { return }
        panel.orderOut(nil)
        emit("hide")
    }

    private func flushDrafts() {
        guard !input.hasMarkedText(), !deferred.isEmpty else { return }
        let text = deferred.joined()
        deferred.removeAll()
        input.insertText(text, replacementRange: input.selectedRange())
        input.scrollRangeToVisible(input.selectedRange())
    }

    private func receive(_ command: Command, data: Data) {
        switch command.op {
        case "lip_state":
            if let update = try? JSONDecoder().decode(LipState.self, from: data) { lipState(update) }
        case "lip_closed":
            if command.session == lipSession { closeLips(notify: false) }
        case "lip_draft": acceptLipDraft(command)
        case "state":
            guard let snapshot = try? JSONDecoder().decode(State.self, from: data) else { return }
            if snapshot.model != state.model || snapshot.listening || (snapshot.running && !snapshot.live) ||
                (state.armed && !snapshot.armed) { closeLips() }
            if snapshot.model != state.model {
                submitted = nil
                lastPrompt = nil
            }
            if toolsOpen && !snapshot.answer.isEmpty && snapshot.answer != state.answer {
                surface.expanded = true
            }
            state = snapshot
            if let selected = state.selected { recentChoices[selected.agentTitle] = selected.id }
            modePending = false
            if let form = picker, !snapshot.canPick || form.origin != snapshot.model || form.options != snapshot.choices {
                endSelection()
            }
            if let review, !review.valid(for: snapshot) { cancelReview() }
            refresh()
        case "show": show()
        case "hide": hide()
        case "toggle":
            if panel.isVisible, panel.isKeyWindow,
               panel.screen?.visibleFrame.contains(panel.frame) == true { hide() }
            else { show() }
        case "draft":
            if let text = command.text, !text.isEmpty {
                deferred.append(text)
                flushDrafts()
            }
        case "recover":
            // A late dialog close must not replace newer work or IME composition.
            guard let original = command.original, let edited = command.text,
                  !input.hasMarkedText(), deferred.isEmpty, original.utf8.elementsEqual(input.string.utf8),
                  submitted == nil || submitted?.utf8.elementsEqual(original.utf8) == true else { return }
            submitted = nil
            if !original.utf8.elementsEqual(edited.utf8) {
                input.insertText(edited, replacementRange: NSRange(location: 0, length: input.string.utf16.count))
                input.scrollRangeToVisible(input.selectedRange())
            }
        case "accepted":
            guard let value = command.text, let sent = submitted, value.utf8.elementsEqual(sent.utf8) else { return }
            submitted = nil
            if !sent.isEmpty { lastPrompt = sent }
            guard !input.hasMarkedText(), value.utf8.elementsEqual(input.string.utf8) else { return }
            input.string = ""
            input.undoManager?.removeAllActions()
            input.needsDisplay = true
            updateButtons()
            fitDraft()
        case "quit": shutdown(notify: false)
        default: break
        }
    }

    private func emit(_ op: String, text: String? = nil, model: String? = nil, preset: String? = nil,
                      language: String? = nil, session: String? = nil) {
        var payload = ["op": op]
        payload["text"] = text
        payload["model"] = model
        payload["preset"] = preset
        payload["language"] = language
        payload["session"] = session
        guard var data = try? JSONEncoder().encode(payload) else { return }
        data.append(10)
        do { try FileHandle.standardOutput.write(contentsOf: data) }
        catch { shutdown(notify: false) }
    }

    private func listen() {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            while let line = readLine() {
                let data = Data(line.utf8)
                guard data.count <= 1_048_576,
                      let command = try? JSONDecoder().decode(Command.self, from: data) else { continue }
                DispatchQueue.main.async { self?.receive(command, data: data) }
            }
            DispatchQueue.main.async { self?.shutdown(notify: false) }
        }
    }

    private func shutdown(notify: Bool) {
        guard !quitting else { return }
        cancelReview()
        quitting = true
        if notify { emit("quit") }
        NSApp.terminate(nil)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !quitting { quitting = true; emit("quit") }
        return .terminateNow
    }

    func applicationDidChangeScreenParameters(_ notification: Notification) {
        closeLips()
        cancelReview()
        if panel.isVisible { layout(center: true) }
    }

    func windowDidBecomeKey(_ notification: Notification) {
        surface.needsDisplay = true
        fitDraft()
    }

    func windowDidResignKey(_ notification: Notification) {
        surface.needsDisplay = true
    }
}

@main
private enum AppMain {
    @MainActor static func main() {
        guard CommandLine.arguments.count == 1, anonymousPipe(STDIN_FILENO), anonymousPipe(STDOUT_FILENO)
        else { exit(2) }
        signal(SIGPIPE, SIG_IGN)
        let application = NSApplication.shared
        application.setActivationPolicy(.accessory)
        let bar = Bar()
        application.delegate = bar
        withExtendedLifetime(bar) { application.run() }
    }
}
