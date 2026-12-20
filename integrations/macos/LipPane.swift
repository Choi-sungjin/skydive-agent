// The panel receives relative lip contours and text only. It cannot open a
// device itself or submit any of its candidates to the selected agent.
import AppKit

struct LipChoice: Decodable, Sendable, Equatable {
    let text: String
    let source: String
}

struct LipState: Decodable, Sendable {
    let session: String
    let phase: String
    let detail: String
    let model: Bool
    let candidates: [LipChoice]
    let saved: [String]
    let outline: [Double]
    let canSave: Bool
    let training: String?
    let stage: String?
    let partial: String?
    let heading: String?
    let remaining: Int?

    var capturing: Bool { ["align", "face", "moving", "stream"].contains(phase) }
    var busy: Bool { capturing || ["starting", "thinking", "waiting"].contains(phase) }
    var inLesson: Bool { !(training ?? "").isEmpty }
}

// The two 12-point rings are sampled at known horizontal intervals. They
// illustrate opening and closure without reconstructing a person's face.
private final class LipOutline: NSView {
    override var isFlipped: Bool { true }
    var values: [Double] = [] { didSet { needsDisplay = true } }
    var active = false { didSet { needsDisplay = true } }

    override func draw(_ dirtyRect: NSRect) {
        let color = active ? mint : quiet
        let pad = NSBezierPath(roundedRect: bounds, xRadius: 13, yRadius: 13)
        color.withAlphaComponent(active ? 0.10 : 0.06).setFill()
        pad.fill()
        color.withAlphaComponent(0.25).setStroke()
        NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 13, yRadius: 13).stroke()
        let trace = active && values.count == 24 && values.allSatisfy { $0.isFinite && abs($0) <= 1 }
        let fallback: [Double] = [
            0, -0.05, -0.10, -0.075, -0.10, -0.05, 0, 0.07, 0.12, 0.14, 0.12, 0.07,
            0, -0.01, -0.015, -0.02, -0.015, -0.01, 0, 0.01, 0.015, 0.02, 0.015, 0.01
        ]
        let points = trace ? values : fallback
        for ring in 0...1 {
            let width = bounds.width * (ring == 0 ? 0.72 : 0.53)
            let curve = NSBezierPath()
            for i in 0..<12 {
                let x = bounds.midX + CGFloat(3 - abs(6 - i)) * width / 6
                let y = bounds.midY + min(0.42, max(-0.42, points[ring * 12 + i])) * bounds.height
                if i == 0 { curve.move(to: NSPoint(x: x, y: y)) }
                else { curve.line(to: NSPoint(x: x, y: y)) }
            }
            curve.close()
            (ring == 0 ? color.withAlphaComponent(0.15) : ink).setFill()
            curve.fill()
            color.withAlphaComponent(ring == 0 ? 0.95 : 0.65).setStroke()
            curve.lineJoinStyle = .round
            curve.lineWidth = ring == 0 ? 1.8 : 1
            curve.stroke()
        }
    }
}

private final class LipLabelField: NSTextField {
    override var needsPanelToBecomeKey: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

final class LipPane: NSView, NSTextFieldDelegate {
    override var isFlipped: Bool { true }
    var send: ((String, String?) -> Void)?
    var onResize: (() -> Void)?
    private var settingsOpen = false
    private(set) var snapshot = LipState(session: "", phase: "idle", detail: "", model: false,
                                        candidates: [], saved: [], outline: [], canSave: false,
                                        training: nil, stage: nil, partial: nil, heading: nil, remaining: nil)
    private let glyph = LipOutline()
    private let title = NSTextField(labelWithString: "")
    private let detail = NSTextField(wrappingLabelWithString: "")
    private let explanation = NSTextField(labelWithString: "")
    private let separator = NSBox()
    private let word = LipLabelField()
    private let target = NSTextField(wrappingLabelWithString: "")
    private let preview = NSTextField(wrappingLabelWithString: "")
    private let deletion = NSTextField(labelWithString: "")
    private lazy var personal = Chip("내 단어 읽기", self, #selector(readPersonal))
    private lazy var train = Chip("맞춤 학습", self, #selector(beginTraining))
    private lazy var start = Chip("입모양 읽기 시작", self, #selector(toggleCapture))
    private lazy var settings = Chip("입모양 설정", self, #selector(toggleSettings))
    private lazy var save = Chip("내 단어 저장", self, #selector(enroll))
    private lazy var library = Chip("내 단어 관리", self, #selector(manage))
    private lazy var keep = Chip("삭제 취소", self, #selector(cancelDeletion))
    private lazy var remove = Chip("삭제 확인", self, #selector(confirmDeletion))
    private var rows: [Chip] = []
    private var pendingDeletion: String?
    private var pendingSave: String?
    private var personalOnly = false

    init() {
        super.init(frame: .zero)
        separator.boxType = .separator
        glyph.setAccessibilityElement(false)
        for label in [title, explanation, deletion] {
            label.maximumNumberOfLines = 1
            label.lineBreakMode = .byTruncatingTail
            label.textColor = quiet
            label.font = .systemFont(ofSize: 12, weight: .medium)
        }
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        detail.font = .systemFont(ofSize: 12)
        detail.maximumNumberOfLines = 2
        detail.lineBreakMode = .byTruncatingTail
        detail.textColor = quiet
        target.textColor = mint
        target.alignment = .center
        target.lineBreakMode = .byCharWrapping
        target.setAccessibilityLabel("연습할 문구")
        preview.font = .systemFont(ofSize: 15, weight: .medium)
        preview.lineBreakMode = .byCharWrapping
        preview.maximumNumberOfLines = 2
        preview.setAccessibilityLabel("실시간 예측")
        train.style("person.crop.circle", "맞춤 학습", tint: quiet, fill: shade)
        personal.style("book", "내 단어", tint: frost, fill: shade)
        personal.toolTip = "이 Mac에 등록한 입모양과 바로 비교합니다."
        deletion.textColor = coral
        word.delegate = self
        word.isEditable = true
        word.isSelectable = true
        word.isBezeled = true
        word.bezelStyle = .roundedBezel
        word.usesSingleLineMode = true
        word.controlSize = .regular
        word.font = .systemFont(ofSize: 13)
        word.placeholderString = "단어 또는 쉼표로 구분한 문구"
        word.setAccessibilityLabel("내 단어 입력")
        word.toolTip = "한 문구당 64자까지 입력하세요. 맞춤 학습은 쉼표로 문구를 구분하세요."
        keep.style("", "취소", fill: shade)
        remove.style("trash", "삭제", tint: coral, fill: coral.withAlphaComponent(0.14))
        for view in [separator, glyph, title, detail, start, settings, explanation, preview,
                     word, save, library, deletion, keep, remove, personal, train, target] as [NSView] { addSubview(view) }
        setAccessibilityElement(false)
    }

    required init?(coder: NSCoder) { nil }

    private var composing: Bool {
        (window?.firstResponder as? NSTextView)?.hasMarkedText() == true
    }

    private var label: String {
        let raw = word.currentEditor()?.string ?? word.stringValue
        return raw.trimmingCharacters(in: .whitespacesAndNewlines).precomposedStringWithCanonicalMapping
    }

    private var validLabel: Bool {
        let text = label
        return (1...64).contains(text.unicodeScalars.count)
            && text.rangeOfCharacter(from: .controlCharacters) == nil
    }

    private var trainingList: String? {
        guard label.contains(",") else { return nil }
        let items = label.components(separatedBy: ",").map {
            $0.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        }
        guard (2...6).contains(items.count), Set(items).count == items.count,
              items.allSatisfy({ (1...64).contains($0.unicodeScalars.count) &&
                  $0.rangeOfCharacter(from: .controlCharacters) == nil }) else { return nil }
        return items.joined(separator: ",")
    }

    private func updateSave() {
        let custom = label.contains(",")
        let invalidList = custom && trainingList == nil
        train.isEnabled = !snapshot.inLesson && !snapshot.busy && !composing && !invalidList
            && pendingSave == nil && pendingDeletion == nil
        train.toolTip = invalidList ? "서로 다른 문구 2~6개를 쉼표로 구분하세요." :
            custom ? "입력한 문구로 맞춤 학습" : "기본 문구로 맞춤 학습"
        save.isEnabled = snapshot.canSave && !snapshot.busy && !composing && validLabel && pendingSave == nil
        save.style("plus", "저장", tint: mint, fill: mint.withAlphaComponent(0.13))
        word.textColor = !composing && !label.isEmpty && !validLabel && trainingList == nil ? coral : frost
    }

    func controlTextDidChange(_ obj: Notification) {
        updateSave()
        // The field editor may still own a Korean marked range until the
        // next run-loop turn. Never rewrite or replace the user's draft here.
        DispatchQueue.main.async { [weak self] in self?.updateSave() }
    }

    func controlTextDidEndEditing(_ obj: Notification) { updateSave() }

    // Keep the newest words visible when the ongoing utterance exceeds two lines.
    // Hovering still exposes the full draft. No edits are made to the composer.
    private func updatePreview(_ text: String, width: CGFloat) {
        preview.textColor = text.isEmpty ? quiet : mint
        preview.toolTip = text.isEmpty ? nil : text
        guard !text.isEmpty else {
            preview.stringValue = "여기에 실시간 예측이 표시됩니다."
            return
        }
        let lineWidth = max(100, width - (width < 620 ? 26 : 36) - 26)
        let font = preview.font ?? NSFont.systemFont(ofSize: 18)
        var suffix = ""
        var used: CGFloat = 0
        var lines = 1
        for letter in text.reversed() {
            let size = (String(letter) as NSString).size(withAttributes: [.font: font]).width
            if used + size > lineWidth || letter.isNewline {
                if lines == 2 { suffix = "…" + suffix; break }
                lines += 1
                used = 0
            }
            suffix.insert(letter, at: suffix.startIndex)
            used += size
        }
        preview.stringValue = suffix
    }

    func render(_ state: LipState, width: CGFloat) {
        let fresh = state.session != snapshot.session
        if fresh { personalOnly = false }
        if fresh || state.inLesson || state.busy { settingsOpen = false }
        let acknowledgement = pendingSave != nil && (fresh || state.detail != snapshot.detail
            || state.canSave != snapshot.canSave || state.saved != snapshot.saved)
        let rerender = fresh || snapshot.phase != state.phase || snapshot.model != state.model
            || snapshot.training != state.training || snapshot.stage != state.stage
            || snapshot.saved != state.saved || snapshot.candidates != state.candidates
            || (!state.busy && snapshot.detail != state.detail)
            || snapshot.canSave != state.canSave || frame.width != width || frame.height == 0 || acknowledgement
        if rerender || snapshot.partial != state.partial {
            updatePreview(state.partial?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "", width: width)
        }
        snapshot = state
        glyph.active = ["face", "moving", "stream"].contains(state.phase)
        glyph.values = state.outline
        if detail.stringValue != state.detail { detail.stringValue = state.detail }
        detail.toolTip = state.detail
        if let text = pendingSave, acknowledgement {
            if !state.canSave && state.saved.contains(text) && !composing && label == text {
                word.stringValue = ""
            }
            pendingSave = nil
        }
        if fresh || state.busy || state.inLesson || !state.saved.contains(pendingDeletion ?? "") { pendingDeletion = nil }
        if rerender { arrange(width) }
        // Progress and camera guidance can change without a phase or geometry change.
        updateTitle(state)
    }

    private func updateTitle(_ state: LipState) {
        let fallback = [
            "idle": state.model ? "한국어 무음 입력" : "무음 입력",
            "starting": "카메라 준비 중", "align": "얼굴 찾는 중", "stream": "실시간 읽기",
            "face": "발음 대기", "moving": "입모양 읽는 중", "thinking": "문구 예측 중",
            "result": "무음 입력 결과", "error": "입모양을 읽지 못했습니다", "lesson": "맞춤 학습",
            "waiting": "다음 발음 대기", "done": "맞춤 학습 완료"
        ][state.phase] ?? "무음 입력"
        let heading = state.heading?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var text = heading.isEmpty ? fallback : heading
        if state.inLesson, let stage = state.stage, !stage.isEmpty { text += " · " + stage }
        var full = text
        if state.capturing, let seconds = state.remaining, seconds >= 0 {
            full += " · \(seconds)초 남음"
            let attrs: [NSAttributedString.Key: Any] = [.font: title.font ?? NSFont.systemFont(ofSize: 15)]
            for value in [full, text + " · \(seconds)초"] {
                if (value as NSString).size(withAttributes: attrs).width + 6 <= title.frame.width {
                    text = value
                    break
                }
            }
        }
        if title.stringValue != text { title.stringValue = text }
        if title.toolTip != full { title.toolTip = full }
        title.textColor = state.phase == "error" ? coral : state.capturing ? mint : frost
    }

    private func arrange(_ width: CGFloat) {
        let state = snapshot
        let edge: CGFloat = 11
        let space = width - 2 * edge
        separator.frame = NSRect(x: edge, y: 0, width: space, height: 1)
        glyph.frame = NSRect(x: edge, y: 7, width: 32, height: 26)
        // The parent owns both dismissal and the camera toggle. Keep only
        // the available capture actions on this one-line status strip.
        settings.isHidden = state.busy || state.inLesson
        settings.style(settingsOpen ? "chevron.up" : "gearshape", tint: settingsOpen ? mint : quiet,
                       fill: settingsOpen ? shade : .clear, size: 13)
        settings.toolTip = settingsOpen ? "설정 접기" : "맞춤 학습과 내 단어 관리"
        settings.setAccessibilityValue(settingsOpen ? "펼침" : "접힘")
        settings.frame = NSRect(x: width - edge - 26, y: 7, width: 26, height: 26)
        let right = settings.isHidden ? width - edge : settings.frame.minX - 5
        let startWidth: CGFloat = width < 390 ? 87 : 99
        start.frame = NSRect(x: right - startWidth, y: 7, width: startWidth, height: 26)
        personal.isHidden = settings.isHidden || !state.model
        personal.isEnabled = pendingSave == nil && pendingDeletion == nil
        let short = width < 432
        let personalWidth: CGFloat = short ? 27 : 73
        personal.frame = NSRect(x: start.frame.minX - personalWidth - 5, y: 7, width: personalWidth, height: 26)
        personal.style("book", short ? "" : "내 단어", tint: frost, fill: shade, size: 11, round: 9)
        let x = glyph.frame.maxX + 7
        let actionX = personal.isHidden ? start.frame.minX : personal.frame.minX
        title.frame = NSRect(x: x, y: 11, width: max(0, actionX - x - 6), height: 18)
        detail.maximumNumberOfLines = 2
        detail.frame = NSRect(x: edge, y: 37, width: space, height: 32)
        start.isEnabled = (!state.busy || state.capturing) && pendingDeletion == nil
        let lessonButton = state.phase == "error" ? "다시 시도" : "연습 시작"
        let buttonLabel = state.capturing ? "입모양 읽기 마침" :
            state.phase == "waiting" ? "다음 발음 대기" : state.inLesson ? lessonButton : "입모양 읽기 시작"
        start.setAccessibilityLabel(buttonLabel)
        start.toolTip = buttonLabel
        if state.capturing {
            start.style("stop.fill", "읽기 마침", tint: ink, fill: coral)
        } else if state.busy {
            start.style("hourglass", state.phase == "thinking" ? "분석 중" :
                state.phase == "waiting" ? "잠시 대기" : "준비 중", fill: shade)
        } else if state.inLesson {
            start.style("video.fill", lessonButton, tint: ink, fill: mint)
        } else {
            start.style("video.fill", state.model ? "실시간 읽기" : "읽기 시작",
                        tint: ink, fill: mint)
            if state.model { start.toolTip = "등록하지 않은 한국어 문장도 카메라로 읽습니다." }
        }
        rows.forEach { $0.removeFromSuperview() }
        rows.removeAll()
        target.isHidden = !state.inLesson
        preview.isHidden = true
        if !settingsOpen {
            if word.currentEditor() != nil { window?.makeFirstResponder(nil) }
            for v in [word, save, library, train, explanation, deletion, keep, remove] as [NSView] {
                v.isHidden = true
            }
        }
        if state.inLesson, let phrase = state.training {
            let ready = ["face", "moving"].contains(state.phase)
            target.textColor = ready ? mint : frost
            target.stringValue = (ready ? "지금   " : "") + phrase
            target.font = .systemFont(ofSize: phrase.count > 25 ? 15 : 19, weight: .semibold)
            target.toolTip = phrase
            let bounds = NSRect(x: 0, y: 0, width: space, height: 125)
            let h = max(25, ceil(target.cell?.cellSize(forBounds: bounds).height ?? 25) + 3)
            target.frame = NSRect(x: edge, y: 70, width: space, height: h)
            setPaneSize(width, height: 78 + h)
            return
        }
        target.stringValue = ""
        if state.model && !personalOnly && state.busy && state.candidates.isEmpty {
            // No panel resize between successive draft revisions.
            detail.maximumNumberOfLines = 1
            detail.frame = NSRect(x: edge, y: 36, width: space, height: 16)
            preview.isHidden = false
            preview.frame = NSRect(x: edge, y: 53, width: space, height: 38)
            setPaneSize(width, height: 95)
            return
        }

        let candidates = Array(state.candidates.prefix(4))
        let messageBox = NSRect(x: 0, y: 0, width: space, height: 32)
        let messageHeight = ceil(detail.cell?.cellSize(forBounds: messageBox).height ?? 16)
        let singleLine = messageHeight <= 18
        detail.frame.size.height = singleLine ? 18 : 32
        var y: CGFloat = singleLine ? 59 : 71
        for (index, candidate) in candidates.enumerated() {
            let hint = "후보 \(index + 1) · \(candidate.text)"
            let row = Chip(hint, self, #selector(pick(_:)))
            row.tag = index
            row.frame = NSRect(x: edge, y: y, width: space, height: 25)
            // Personal matches may be available while the Korean decoder is
            // still working. A local pick closes the session and cancels it.
            row.isEnabled = (!state.busy || state.phase == "thinking") && pendingDeletion == nil
            row.style("", candidate.text, tint: frost, fill: shade)
            row.toolTip = candidate.text
            row.setAccessibilityHelp(candidate.source)
            row.alignment = .left
            let text = NSMutableAttributedString(string: "    \(index + 1)   \(candidate.source)     ",
                attributes: [.foregroundColor: mint, .font: NSFont.systemFont(ofSize: 11, weight: .semibold)])
            text.append(NSAttributedString(string: candidate.text,
                attributes: [.foregroundColor: frost, .font: NSFont.systemFont(ofSize: 13, weight: .medium)]))
            row.attributedTitle = text
            rows.append(row)
            addSubview(row)
            y += 28
        }
        if settingsOpen {
            y += 3
            arrangeSettings(width, y: y, edge: edge)
            y += 48
        }
        setPaneSize(width, height: y + 5)
    }

    private func setPaneSize(_ width: CGFloat, height: CGFloat) {
        frame = NSRect(x: 0, y: 46, width: width, height: height)
    }

    private func arrangeSettings(_ width: CGFloat, y: CGFloat, edge: CGFloat) {
        let deleting = pendingDeletion != nil
        for v in [word, save, train, library] as [NSView] { v.isHidden = deleting }
        for v in [deletion, keep, remove] as [NSView] { v.isHidden = !deleting }
        let compact = width < 445
        let libraryWidth: CGFloat = compact ? 30 : 88
        library.frame = NSRect(x: width - edge - libraryWidth, y: y, width: libraryWidth, height: 27)
        library.isEnabled = !snapshot.saved.isEmpty && pendingSave == nil
        library.style("book.closed", compact ? "" : "단어장 \(snapshot.saved.count)", tint: frost, fill: shade)
        train.frame = NSRect(x: library.frame.minX - 87, y: y, width: 82, height: 27)
        save.frame = NSRect(x: train.frame.minX - 62, y: y, width: 57, height: 27)
        word.frame = NSRect(x: edge, y: y, width: max(0, save.frame.minX - edge - 5), height: 27)
        if let name = pendingDeletion {
            deletion.stringValue = "‘\(name)’ 입모양을 지울까요?"
            deletion.toolTip = deletion.stringValue
            remove.frame = NSRect(x: width - edge - 64, y: y, width: 64, height: 27)
            keep.frame = NSRect(x: remove.frame.minX - 61, y: y, width: 56, height: 27)
            deletion.frame = NSRect(x: edge, y: y + 5, width: max(0, keep.frame.minX - edge - 6), height: 18)
        }
        updateSave()
        explanation.isHidden = false
        explanation.stringValue = "문구와 입술 움직임 특징만 이 Mac에 저장하며 영상은 남기지 않습니다."
        explanation.frame = NSRect(x: edge, y: y + 31, width: width - 2 * edge, height: 17)
        explanation.toolTip = explanation.stringValue
    }

    @objc private func toggleSettings() {
        guard !settings.isHidden, !snapshot.busy, !snapshot.inLesson, !composing else { return }
        settingsOpen.toggle()
        pendingDeletion = nil
        arrange(frame.width)
        updateTitle(snapshot)
        onResize?()
    }

    @objc private func toggleCapture() {
        guard start.isEnabled, !composing else { return }
        if !snapshot.capturing { personalOnly = false }
        send?(snapshot.capturing ? "lip_finish" : "lip_start", nil)
    }

    @objc private func readPersonal() {
        guard !personal.isHidden, personal.isEnabled, !snapshot.busy, !snapshot.inLesson, !composing else { return }
        personalOnly = true
        send?("lip_personal", nil)
    }

    @objc private func beginTraining() {
        guard train.isEnabled, !train.isHidden, !snapshot.inLesson, !snapshot.busy, !composing else { return }
        if label.contains(",") && trainingList == nil { return }
        personalOnly = false
        send?("lip_train", trainingList)
    }

    @objc private func pick(_ sender: NSButton) {
        let index = sender.tag
        guard rows.indices.contains(index), rows[index] === sender, sender.isEnabled,
              snapshot.candidates.indices.contains(index), !composing else { return }
        send?("lip_pick", snapshot.candidates[index].text)
    }

    @objc private func enroll() {
        guard save.isEnabled, snapshot.canSave, validLabel, !composing else { return }
        let text = label
        pendingSave = text
        updateSave()
        send?("lip_save", text)
    }

    @objc private func manage() {
        guard !composing, !snapshot.busy, !snapshot.saved.isEmpty else { return }
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.addItem(withTitle: "지울 단어 선택", action: nil, keyEquivalent: "").isEnabled = false
        for name in snapshot.saved {
            let item = menu.addItem(withTitle: name, action: #selector(askDeletion(_:)), keyEquivalent: "")
            item.representedObject = name
            item.target = self
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: library.bounds.maxY), in: library)
    }

    @objc private func askDeletion(_ item: NSMenuItem) {
        guard let name = item.representedObject as? String, snapshot.saved.contains(name),
              !composing, !snapshot.busy, window?.isVisible == true else { return }
        pendingDeletion = name
        arrange(frame.width)
    }

    @objc private func cancelDeletion() {
        pendingDeletion = nil
        arrange(frame.width)
    }

    @objc private func confirmDeletion() {
        guard let name = pendingDeletion, snapshot.saved.contains(name),
              !composing, !snapshot.busy else { return }
        cancelDeletion()
        send?("lip_delete", name)
    }
}
