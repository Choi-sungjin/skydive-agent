// One user-initiated Korean draft. No background listener or cloud fallback.
import Foundation
import AVFoundation
import Speech

private struct Reply: Encodable {
    let ok: Bool
    let text: String?
    let error: String?

    init(text: String) { self.ok = true; self.text = text; self.error = nil }
    init(error: String) { self.ok = false; self.text = nil; self.error = error }
}

private func wait(until deadline: TimeInterval, while pending: () -> Bool) {
    while pending() && ProcessInfo.processInfo.systemUptime < deadline {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.025))
    }
}

private func permissions(interactive: Bool) -> String? {
    // Both prompts share a deadline. Status probes never request authorization.
    let deadline = ProcessInfo.processInfo.systemUptime + 30
    if SFSpeechRecognizer.authorizationStatus() == .notDetermined && interactive {
        SFSpeechRecognizer.requestAuthorization { _ in }
        wait(until: deadline) { SFSpeechRecognizer.authorizationStatus() == .notDetermined }
    }
    guard SFSpeechRecognizer.authorizationStatus() == .authorized else { return "speech_permission_required" }
    if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined && interactive {
        AVCaptureDevice.requestAccess(for: .audio) { _ in }
        wait(until: deadline) { AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined }
    }
    guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else { return "microphone_permission_required" }
    return nil
}

// The recognizer delivers results on the main queue. Accept only a final
// transcript, never a hypothesis duplicated while the user is speaking.
private final class Transcript {
    var text: String?
    var failed = false
    var pending: Bool { text == nil && !failed }
}

private func listen(_ recognizer: SFSpeechRecognizer) -> Reply {
    guard recognizer.supportsOnDeviceRecognition, recognizer.isAvailable
    else { return Reply(error: "on_device_unavailable") }
    let request = SFSpeechAudioBufferRecognitionRequest()
    request.requiresOnDeviceRecognition = true
    request.shouldReportPartialResults = false
    request.taskHint = .dictation

    let engine = AVAudioEngine()
    let input = engine.inputNode
    let format = input.outputFormat(forBus: 0)
    guard format.sampleRate > 0, format.channelCount > 0 else { return Reply(error: "microphone_unavailable") }

    let transcript = Transcript()
    recognizer.queue = OperationQueue.main
    let task = recognizer.recognitionTask(with: request) { result, error in
        if let result, result.isFinal {
            transcript.text = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
        } else if error != nil {
            transcript.failed = true
        }
    }
    defer { task.cancel() }
    let end = ProcessInfo.processInfo.systemUptime + 6
    input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
        if ProcessInfo.processInfo.systemUptime < end { request.append(buffer) }
    }
    do {
        defer {
            engine.stop()
            input.removeTap(onBus: 0)
            request.endAudio()
        }
        engine.prepare()
        try engine.start()
        wait(until: end) { transcript.pending && engine.isRunning }
    } catch {
        return Reply(error: "microphone_unavailable")
    }
    // Audio is already stopped while the local recognizer finishes.
    wait(until: ProcessInfo.processInfo.systemUptime + 3) { transcript.pending }
    guard let text = transcript.text, !text.isEmpty else {
        return Reply(error: transcript.failed ? "recognition_failed" : "no_speech")
    }
    return Reply(text: text)
}

private func run() -> Reply {
    let args = CommandLine.arguments
    guard args.count == 2, ["--status", "--listen"].contains(args[1]) else { return Reply(error: "invalid_input") }
    let interactive = args[1] == "--listen"
    guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "ko-KR")),
          recognizer.locale.identifier.replacingOccurrences(of: "_", with: "-") == "ko-KR",
          recognizer.supportsOnDeviceRecognition
    else { return Reply(error: "on_device_unavailable") }
    if let error = permissions(interactive: interactive) { return Reply(error: error) }
    guard recognizer.isAvailable else { return Reply(error: "on_device_unavailable") }
    guard interactive else { return Reply(text: "") }
    return listen(recognizer)
}

let output = try JSONEncoder().encode(run())
print(String(decoding: output, as: UTF8.self))
