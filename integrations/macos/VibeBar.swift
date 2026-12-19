// A local, nonactivating AppKit composer. Its only transport is the parent's pipes.
import AppKit
import Darwin

private func anonymousPipe(_ descriptor: Int32) -> Bool {
    var info = stat()
    var path = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    return fstat(descriptor, &info) == 0 && info.st_mode & S_IFMT == S_IFIFO
        && isatty(descriptor) == 0 && fcntl(descriptor, F_GETPATH, &path) < 0
}

private struct Choice: Decodable, Sendable {
    let id: String
    let name: String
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

    static let idle = State(choices: [], model: "", status: "연결 중", answer: "", running: false,
                            live: false, busy: true, listening: false, armed: false, pending: 0, voice: "",
                            automatic: nil, automaticAvailable: nil)
    var modelName: String { choices.first { $0.id == model }?.name ?? "모델" }
    var automaticOn: Bool { automatic == true && model != "local" && armed }
    var canEnable: Bool {
        automaticAvailable == true && armed && !automaticOn && !busy && !running && !live &&
            !listening && model != "local" && choices.contains { $0.id == model }
    }
}

private struct Command: Decodable, Sendable {
    let op: String
    let text: String?
}

private let mint = NSColor(srgbRed: 0.43, green: 0.94, blue: 0.79, alpha: 1)
private let ink = NSColor(srgbRed: 0.056, green: 0.155, blue: 0.145, alpha: 1)
private let frost = NSColor(srgbRed: 0.91, green: 0.95, blue: 0.97, alpha: 1)
private let quiet = NSColor(srgbRed: 0.66, green: 0.72, blue: 0.75, alpha: 1)
private let coral = NSColor(srgbRed: 1, green: 0.52, blue: 0.49, alpha: 1)
private let amber = NSColor(srgbRed: 1, green: 0.79, blue: 0.38, alpha: 1)
private let shade = NSColor.white.withAlphaComponent(0.076)

private final class BarPanel: NSPanel {
    var shortcut: ((String) -> Void)?
    var reviewing = false
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection([.command, .shift, .control, .option])
        if event.keyCode == 53 && flags.isEmpty {
            if (firstResponder as? NSTextView)?.hasMarkedText() == true {
                return super.performKeyEquivalent(with: event)
            }
            shortcut?("stop")
            return true
        }
        // Non-Latin input sources may report a composed letter for a keyboard shortcut.
        let physical: [UInt16:String] = [0:"a", 37:"l", 35:"p", 6:"z", 7:"x", 8:"c", 9:"v", 12:"q", 13:"w", 2:"d"]
        let key = physical[event.keyCode] ?? event.charactersIgnoringModifiers?.lowercased()
        if flags == [.command, .shift], key == "a" {
            if !event.isARepeat { shortcut?("automatic") }
            return true
        }
        // Return and keyboard repeat can never approve a session.
        if reviewing {
            if flags == .command && key == "w" { shortcut?("hide") }
            if flags == .command && key == "q" { shortcut?("quit") }
            return true
        }
        if flags == [.command, .shift], key == "l" {
            if !event.isARepeat { shortcut?("watch") }
            return true
        }
        if flags == [.command, .shift], key == "p" {
            if !event.isARepeat { shortcut?("warm") }
            return true
        }
        if flags == .command {
            switch key {
            case "d": shortcut?("mic")
            case "w": shortcut?("hide")
            case "q": shortcut?("quit")
            default:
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
        if event.keyCode == 36 || event.keyCode == 76 {
            if event.modifierFlags.contains(.option) {
                screen?()
            } else if event.modifierFlags.contains(.shift) {
                insertText("\n", replacementRange: selectedRange())
            } else {
                submit?()
            }
        } else if event.keyCode == 53 {
            stop?()
        } else {
            super.keyDown(with: event)
        }
    }
}

private final class Surface: NSView {
    override var isFlipped: Bool { true }
    var compact = true
    var expanded = false
    var onHover: (() -> Void)?
    private(set) var hovered = false
    private var tracking: NSTrackingArea?

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let tracking { removeTrackingArea(tracking) }
        let area = NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                  owner: self, userInfo: nil)
        addTrackingArea(area)
        tracking = area
    }

    override func mouseEntered(with event: NSEvent) {
        hovered = true
        onHover?()
    }

    override func mouseExited(with event: NSEvent) {
        hovered = false
        onHover?()
    }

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
        guard !compact else { return }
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

private final class Chip: NSButton {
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
        let icon = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        image = icon?.withSymbolConfiguration(.init(pointSize: size, weight: .semibold))
        imagePosition = text.isEmpty ? .imageOnly : .imageLeading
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

// Reuse the nonactivating input panel for consent. An application-modal alert
// could make Skydive the frontmost app and change which window the user meant.
private final class ConsentPage: NSView {
    override var isFlipped: Bool { true }

    init(width: CGFloat, model: String, target: AnyObject, accept: Selector, cancel: Selector) {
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
        paragraph("\(model) 자동 모드를 켤까요?", amber, 17)
        paragraph("현재 창 또는 요청한 Gazebo Sim·MuJoCo·Foxglove·Chrome 창의 실시간 영상과 지시가 선택한 모델에 전송됩니다. 민감한 창을 닫아 주세요.")
        paragraph("요청한 여러 창을 함께 보며 공개 웹 탐색과 앱 조작을 실행합니다. 연속 관찰은 반복 호출로 사용량이 늘어납니다. Esc로 중지하세요.")
        if model == "Muse" {
            paragraph("자동 모드에서 ⌘⇧P로 Muse를 미리 준비할 수 있습니다. 약 19GB의 메모리가 필요합니다.", quiet, 12)
        } else if model == "Qwen VL" {
            paragraph("작업 시작을 앞당기기 위해 로컬 모델을 미리 불러옵니다. 메모리 사용량이 늘어납니다.", quiet, 12)
        }
        paragraph("마이크를 켜면 인식한 문장을 즉시 전달합니다. 지정한 음성 신호는 모델이 준비한 동작을 바로 실행할 수 있습니다.", amber)
        paragraph("이 세션의 선택한 모델에만 적용됩니다. 모델 변경, 중지 또는 종료 시 해제됩니다.", quiet, 12)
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

private final class Bar: NSObject, NSApplicationDelegate, NSWindowDelegate {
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
    private lazy var automatic = Chip("자동 모드  ⌘⇧A", self, #selector(toggleAutomatic))
    private lazy var watch = Chip("연속 관찰 시작  ⌘⇧L  ·  지시한 창의 영상을 반복해서 보냅니다", self, #selector(startWatching))
    private lazy var watchItem = NSMenuItem(title: "이 지시로 연속 관찰 시작", action: #selector(startWatching),
                                           keyEquivalent: "l")
    private lazy var warmItem = NSMenuItem(title: "Muse 미리 준비 · 메모리 약 19GB",
                                          action: #selector(warmMuse), keyEquivalent: "p")
    private lazy var autoItem = NSMenuItem(title: "자동 모드 켜기", action: #selector(toggleAutomatic),
                                          keyEquivalent: "a")
    private lazy var screen = Chip("화면 작업 시작 · 창 선택  ⌥↩", self, #selector(startScreen))
    private lazy var details = Chip("상세 창", self, #selector(openDetails))
    private lazy var voice = Chip("음성 입력  ⌘D", self, #selector(mic))
    private lazy var submit = Chip("보내기  ↩", self, #selector(send))
    private lazy var stop = Chip("중지  Esc", self, #selector(halt))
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
    private var review: Review?
    private var monitor: Timer?
    private var modePending = false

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
        surface.onHover = { [weak self] in self?.hoverTools() }
        panel.shortcut = { [weak self] key in
            guard let self else { return }
            switch key {
            case "automatic": self.toggleAutomatic()
            case "warm": self.warmMuse()
            case "watch": self.startWatching()
            case "mic": self.mic()
            case "hide": self.hide()
            case "quit": self.shutdown(notify: true)
            default: self.halt()
            }
        }
        configure(typing, text: input, editing: true)
        configure(reading, text: answer, editing: false)
        input.setAccessibilityLabel("Skydive 명령 입력")
        input.toolTip = "Enter 보내기  ·  ⇧↩ 줄바꿈  ·  ⌥↩ 화면 작업  ·  ⌘D 음성 입력  ·  ⌘⇧A 자동 모드  ·  ⌘⇧L 연속 관찰"
        answer.setAccessibilityLabel("응답 내용")
        input.submit = { [weak self] in self?.send() }
        input.screen = { [weak self] in self?.startScreen() }
        input.stop = { [weak self] in self?.halt() }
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
        for view in [typing, reading, status, summary, answerTitle, model, automatic, screen, watch, details, voice,
                     submit, stop, fold, dismiss, reopen, expand, copy] as [NSView] {
            surface.addSubview(view)
        }
        fold.style("minus", tint: quiet)
        dismiss.style("xmark", tint: quiet)
        copy.style("doc.on.doc", "복사", tint: frost, fill: shade)
        let menu = NSMenu()
        menu.autoenablesItems = false
        autoItem.keyEquivalentModifierMask = [.command, .shift]
        autoItem.target = self
        menu.addItem(autoItem)
        watchItem.keyEquivalentModifierMask = [.command, .shift]
        watchItem.target = self
        menu.addItem(watchItem)
        warmItem.keyEquivalentModifierMask = [.command, .shift]
        warmItem.target = self
        menu.addItem(warmItem)
        menu.addItem(.separator())
        for (title, action) in [("모델과 작업 도구 펼치기", #selector(openTools)),
                                ("상세 창 열기", #selector(openDetails)),
                                ("입력창 숨기기", #selector(hide)), ("Skydive 종료", #selector(quit))] {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        surface.menu = menu
        dismiss.menu = menu
        refresh()
        layout(center: true)
        if ProcessInfo.processInfo.environment["SKYDIVE_START_HIDDEN"] != "1" {
            panel.orderFrontRegardless()
        }
        emit("ready")
        listen()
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

    private var longDraft: Bool {
        input.string.contains(where: { $0.isNewline }) || (input.string as NSString).size(withAttributes: [
            .font: input.font ?? NSFont.systemFont(ofSize: 15)
        ]).width > 165
    }

    private func fitDraft() {
        guard !input.hasMarkedText() else { return }
        let typed = !input.string.isEmpty
        if surface.compact && (longDraft || typed) {
            surface.compact = false
            refresh()
        } else if !surface.compact && !toolsOpen && !typed && state.answer.isEmpty {
            surface.compact = true
            surface.expanded = false
            refresh()
        } else {
            hoverTools()
        }
    }

    private func hoverTools() {
        guard surface.compact else { return }
        let visible = surface.hovered
        screen.isHidden = !visible
        dismiss.isHidden = !visible
        submit.isHidden = input.string.isEmpty
        reopen.isHidden = !visible && state.answer.isEmpty
    }

    private func layout(center: Bool = false) {
        guard review == nil else { return }
        let display = center ? (NSScreen.screens.first { $0.frame.contains(NSEvent.mouseLocation) }
                                ?? NSScreen.main) : (panel.screen ?? NSScreen.main)
        guard let visible = display?.visibleFrame else { return }
        let small = surface.compact
        let open = !small && surface.expanded
        let approval = state.pending > 0
        let compactWidth: CGFloat = approval ? 482 : working ? 452 : 418
        let width = min(small ? compactWidth : 702, visible.width - 20)
        let narrow = width < 555
        let bounds = (state.answer as NSString).boundingRect(
            with: NSSize(width:max(48, width-62),height:1000),
            options:[.usesLineFragmentOrigin,.usesFontLeading],
            attributes:[.font:answer.font ?? NSFont.systemFont(ofSize:14)])
        let answerHeight = min(340, max(192, ceil(bounds.height)+170), visible.height-28)
        let height = small ? CGFloat(42) : open ? answerHeight : 99
        let centerX = center ? visible.midX : panel.frame.midX
        let topY = center ? visible.maxY - 10 : panel.frame.maxY
        let origin = NSPoint(x: max(visible.minX, min(centerX - width / 2, visible.maxX - width)),
                             y: max(visible.minY, min(topY - height, visible.maxY - height)))
        let frame = NSRect(origin: origin, size: NSSize(width: width, height: height)).integral
        if !panel.frame.equalTo(frame) { panel.setFrame(frame, display: true) }
        for view in [status, summary, model, fold] as [NSView] { view.isHidden = small }
        for view in [reading, answerTitle, copy] as [NSView] { view.isHidden = !open }
        watch.isHidden = small || !state.automaticOn || working || width < 540
        screen.isHidden = false
        submit.isHidden = false
        dismiss.isHidden = false
        reopen.isHidden = !small
        expand.isHidden = small || state.answer.isEmpty
        details.isHidden = small && !approval
        stop.isHidden = !working
        stop.style(state.armed ? "stop.fill" : "play.fill", small ? "" : (state.armed ? "중지" : "재개"), tint: coral, fill: coral.withAlphaComponent(0.15),
                   size: 12, round: small ? 14 : 10)
        screen.style("macwindow", small || narrow ? "" : "화면 작업", tint: small ? quiet : frost,
                     fill: small ? .clear : shade, size: small ? 14 : 12)
        if small {
            // Keep the mic, text and click targets still when hover tools appear.
            automatic.frame = NSRect(x: 9, y: 7, width: 58, height: 28)
            voice.frame = NSRect(x: width - 39, y: 5, width: 32, height: 32)
            submit.frame = NSRect(x: width - 72, y: 6, width: 30, height: 30)
            screen.frame = NSRect(x: width - 100, y: 7, width: 26, height: 28)
            reopen.frame = NSRect(x: width - 126, y: 7, width: 26, height: 28)
            dismiss.frame = NSRect(x: width - 152, y: 7, width: 26, height: 28)
            stop.frame = NSRect(x: width - 184, y: 7, width: 28, height: 28)
            let right = width - (working ? 187 : 155)
            details.frame = NSRect(x: right - 69, y: 7, width: 68, height: 28)
            place(typing, x: 78, y: 11, width: max(24, right - (approval ? 150 : 81)), height: 22)
            hoverTools()
        } else {
            place(typing, x: 18, y: 11, width: width - 123, height: 46)
            voice.frame = NSRect(x: width - 93, y: 15, width: 37, height: 37)
            submit.frame = NSRect(x: width - 49, y: 15, width: 37, height: 37)
            model.frame = NSRect(x: 12, y: 65, width: 112, height: 27)
            automatic.frame = NSRect(x: 130, y: 65, width: 58, height: 27)
            screen.frame = NSRect(x: 194, y: 65, width: narrow ? 32 : 88, height: 27)
            let detailWidth: CGFloat = approval ? 80 : 58
            let right = width - 66 - detailWidth
            fold.frame = NSRect(x: width - 63, y: 66, width: 25, height: 26)
            dismiss.frame = NSRect(x: width - 36, y: 66, width: 25, height: 26)
            details.frame = NSRect(x: right, y: 65, width: detailWidth, height: 27)
            stop.frame = NSRect(x: right - 61, y: 65, width: 56, height: 27)
            let end = right - (working ? 66 : 5)
            let hasAnswer = !state.answer.isEmpty
            let shortWatch = width < 640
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
        let changing = modePending || review != nil
        let enabled = state.automaticOn
        automatic.isEnabled = !changing && (enabled || state.canEnable)
        automatic.style(enabled ? "bolt.fill" : "bolt", "자동", tint: enabled ? ink : quiet,
                        fill: enabled ? amber : shade, size: 11, round: surface.compact ? 14 : 10)
        automatic.toolTip = (enabled ? "자동 모드 켜짐 · 수동으로 전환" :
            state.model == "local" ? "모델을 선택하면 자동 모드를 켤 수 있습니다" :
            "이 모델에 자동 모드 허용") + "  ⌘⇧A"
        automatic.setAccessibilityLabel(automatic.toolTip ?? "자동 모드")
        autoItem.title = enabled ? "자동 모드 끄기" : "자동 모드 켜기"
        autoItem.state = enabled ? .on : .off
        autoItem.isEnabled = automatic.isEnabled
        warmItem.isHidden = state.model != "muse-glimmer-1.5"
        warmItem.isEnabled = enabled && !active && !changing && !state.listening && !state.busy
            && !state.status.contains("준비 중")
        let canSubmit = !changing && state.armed && (!state.listening || active) && (!state.busy || active)
        watchItem.isEnabled = enabled && canSubmit && !active && !input.string.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        watch.isEnabled = watchItem.isEnabled
        watch.alphaValue = watch.isEnabled ? 1 : 0.65
        submit.isEnabled = canSubmit && !input.string.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        submit.style("arrow.up", tint: ink, fill: mint, size: 16, round: surface.compact ? 15 : 18.5)
        submit.toolTip = active ? "추가 지시 보내기  ↩" : enabled ? "자동으로 요청 보내기  ↩" : "보내기  ↩"
        screen.isEnabled = !changing && state.armed && !state.busy && !active && !state.listening
        screen.alphaValue = screen.isEnabled ? 1 : 0.55
        model.isEnabled = !changing && !state.busy && !active && !state.listening
        model.style("chevron.down", state.modelName, tint: mint, fill: mint.withAlphaComponent(0.11), size: 10)
        voice.isEnabled = !changing && (state.listening || (state.armed && (!state.busy || state.live) &&
                                                            (!state.running || state.live)))
        voice.style(state.listening ? "waveform" : "mic.fill",
                    tint: state.listening ? coral : active ? mint : frost,
                    fill: state.listening ? coral.withAlphaComponent(0.18) : surface.compact ? .clear : shade,
                    size: 16, round: surface.compact ? 16 : 18.5)
        let micAction = state.listening ? "음성 입력 중지" : active ? "작업 중 음성 지시" : "받아쓰기"
        voice.toolTip = (enabled ? (state.listening ? "듣기 중지" : "마이크 켜기") +
            " · 자동 모드에서 음성은 즉시 전송됩니다" : micAction) + "  ⌘D  " + state.voice
        voice.setAccessibilityLabel(voice.toolTip ?? "음성 입력")
        voice.setAccessibilityValue(state.listening ? state.voice + " · " + state.status : "꺼짐")
    }

    private func refresh() {
        if state.answer.isEmpty { surface.expanded = false }
        if answer.string != state.answer {
            answer.string = state.answer
            answer.setSelectedRange(NSRange(location: 0, length: 0))
            answer.scrollToBeginningOfDocument(nil)
        }
        let active = state.running || state.live
        let description = state.listening ? state.voice + " · " + state.status : state.status
        if active && surface.compact {
            let phase = state.status.hasPrefix("발화 감지") ? "발화 감지 · 동작 보류" : state.status
            input.hint = state.modelName + " · " + phase
        } else if active {
            input.hint = state.listening ? "말하거나 추가 지시를 입력하세요" : "추가 지시를 입력하세요"
        } else if state.listening {
            input.hint = state.status
        } else {
            input.hint = state.automaticOn ? "자동으로 작업 요청" : "컴퓨터 제어"
        }
        input.setAccessibilityHelp(description)
        status.stringValue = description.isEmpty ? "입력 대기" : description
        status.textColor = state.listening ? coral : state.armed ? mint : quiet
        status.toolTip = status.stringValue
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

    @objc private func startWatching() {
        guard state.automaticOn, panel.isVisible, watch.isEnabled, !input.hasMarkedText() else { return }
        submitted = input.string
        emit("watch", text: input.string)
    }

    @objc private func warmMuse() {
        guard panel.isVisible, state.model == "muse-glimmer-1.5", state.automaticOn,
              !warmItem.isHidden, warmItem.isEnabled, !input.hasMarkedText() else { return }
        toolsOpen = true
        surface.compact = false
        refresh()
        emit("warm_muse")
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
        guard state.canEnable, !input.hasMarkedText(),
              let prior = NSWorkspace.shared.frontmostApplication,
              prior.processIdentifier != getpid(), !prior.isTerminated,
              let visible = (panel.screen ?? NSScreen.main)?.visibleFrame else { return }
        let context = Review(model: state.model, app: prior, windowID: Review.frontWindow(of: prior),
                             editing: panel.firstResponder === input, frame: panel.frame)
        let page = ConsentPage(width: min(490, visible.width - 20), model: state.modelName,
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
        updateButtons()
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

    @objc private func chooseModel() {
        guard model.isEnabled else { return }
        let menu = NSMenu()
        menu.autoenablesItems = false
        for choice in state.choices {
            let entry = NSMenuItem(title: choice.name, action: #selector(pickModel(_:)), keyEquivalent: "")
            entry.target = self
            entry.representedObject = choice.id
            entry.state = choice.id == state.model ? .on : .off
            menu.addItem(entry)
        }
        menu.addItem(.separator())
        if let item = autoItem.copy() as? NSMenuItem {
            item.target = self
            menu.addItem(item)
        }
        let quit = NSMenuItem(title: "Skydive 종료", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: -4), in: model)
    }

    @objc private func pickModel(_ sender: NSMenuItem) {
        guard model.isEnabled, let id = sender.representedObject as? String,
              state.choices.contains(where: { $0.id == id }) else { return }
        emit("select", model: id)
    }

    @objc private func send() { submitText("send") }
    @objc private func startScreen() { submitText("screen") }

    private func submitText(_ op: String) {
        guard !input.hasMarkedText(), op == "send" ? submit.isEnabled : screen.isEnabled else { return }
        submitted = input.string
        emit(op, text: input.string)
    }

    @objc private func mic() { if voice.isEnabled { emit("mic") } }
    @objc private func halt() {
        if review != nil { cancelReview() }
        else { emit("stop") }
    }
    @objc private func openDetails() { emit("details") }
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
        cancelReview()
        let recenter = !panel.isVisible
        layout(center: recenter)
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(input)
        flushDrafts()
    }

    @objc private func openTools() {
        toolsOpen = true
        surface.compact = false
        surface.expanded = !state.answer.isEmpty
        refresh()
        show()
    }

    @objc private func collapse() {
        toolsOpen = false
        surface.compact = true
        surface.expanded = false
        panel.makeFirstResponder(nil)
        panel.resignKey()
        refresh()
        emit("hide")
    }

    @objc private func hide() {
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
        case "state":
            guard let snapshot = try? JSONDecoder().decode(State.self, from: data) else { return }
            if (!snapshot.answer.isEmpty && snapshot.answer != state.answer) || !snapshot.armed {
                surface.compact = false
                surface.expanded = !snapshot.answer.isEmpty
                toolsOpen = true
            }
            state = snapshot
            modePending = false
            if let review, !review.valid(for: snapshot) { cancelReview() }
            refresh()
        case "show": show()
        case "hide": hide()
        case "toggle":
            if panel.isVisible { hide() } else { show() }
        case "draft":
            if let text = command.text, !text.isEmpty {
                deferred.append(text)
                flushDrafts()
            }
        case "accepted":
            if let value = command.text, let sent = submitted, !input.hasMarkedText(),
               value.utf8.elementsEqual(sent.utf8), value.utf8.elementsEqual(input.string.utf8) {
                submitted = nil
                input.string = ""
                input.undoManager?.removeAllActions()
                input.needsDisplay = true
                updateButtons()
                fitDraft()
            }
        case "quit": shutdown(notify: false)
        default: break
        }
    }

    private func emit(_ op: String, text: String? = nil, model: String? = nil) {
        var payload = ["op": op]
        payload["text"] = text
        payload["model"] = model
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
        cancelReview()
        if panel.isVisible { layout(center: true) }
    }

    func windowDidBecomeKey(_ notification: Notification) {
        hoverTools()
        surface.needsDisplay = true
        fitDraft()
    }

    func windowDidResignKey(_ notification: Notification) {
        hoverTools()
        surface.needsDisplay = true
    }
}

guard CommandLine.arguments.count == 1, anonymousPipe(STDIN_FILENO), anonymousPipe(STDOUT_FILENO)
else { exit(2) }
signal(SIGPIPE, SIG_IGN)
let application = NSApplication.shared
application.setActivationPolicy(.accessory)
private let bar = Bar()
application.delegate = bar
application.run()
