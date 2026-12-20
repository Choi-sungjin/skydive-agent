// Explicit GUI requests only. No audio files or cloud speech recognition.
import Foundation
import AVFoundation
import Speech

private let duration = 20.0
private typealias Reply = [String: Any]

private func failed(_ code: String) -> Reply { ["ok": false, "error": code] }

private func isPipe(_ fd: Int32) -> Bool {
    var info = stat()
    return fstat(fd, &info) == 0 && info.st_mode & S_IFMT == S_IFIFO
}

private func wait(until deadline: TimeInterval, while pending: () -> Bool) {
    while pending() && ProcessInfo.processInfo.systemUptime < deadline {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.025))
    }
}

private func appleRecognizer() -> SFSpeechRecognizer? {
    guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "ko-KR")),
          recognizer.locale.identifier.replacingOccurrences(of: "_", with: "-") == "ko-KR",
          recognizer.supportsOnDeviceRecognition else { return nil }
    return recognizer
}

private func status() -> Reply {
    let speech = SFSpeechRecognizer.authorizationStatus() == .authorized
    let microphone = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    let available = appleRecognizer()?.isAvailable == true
    var reply: Reply = ["ok": available && speech && microphone, "speech": speech,
                        "microphone": microphone, "available": available, "text": ""]
    if !available { reply["error"] = "on_device_unavailable" }
    else if !speech { reply["error"] = "speech_permission_required" }
    else if !microphone { reply["error"] = "microphone_permission_required" }
    return reply
}

// All state transitions run on the main queue. EOF means the parent vanished.
private final class Control {
    var finish = false
    var cancel = false
    let source = DispatchSource.makeReadSource(fileDescriptor: STDIN_FILENO, queue: .main)

    init() {
        source.setEventHandler { [weak self] in
            guard let self else { return }
            var bytes = [UInt8](repeating: 0, count: 32)
            let n = read(STDIN_FILENO, &bytes, bytes.count)
            if n == 7 && bytes.prefix(n).elementsEqual("finish\n".utf8) {
                self.finish = true
            } else {
                self.cancel = true
                self.source.cancel()
            }
        }
        source.resume()
    }

    deinit { source.cancel() }
}

private func permissions(apple: Bool, control: Control) -> String? {
    let deadline = ProcessInfo.processInfo.systemUptime + 30
    if apple {
        if SFSpeechRecognizer.authorizationStatus() == .notDetermined {
            SFSpeechRecognizer.requestAuthorization { _ in }
            wait(until: deadline) {
                !control.finish && !control.cancel && SFSpeechRecognizer.authorizationStatus() == .notDetermined
            }
        }
        if control.finish || control.cancel { return "cancelled" }
        guard SFSpeechRecognizer.authorizationStatus() == .authorized else { return "speech_permission_required" }
    }
    if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
        AVCaptureDevice.requestAccess(for: .audio) { _ in }
        wait(until: deadline) {
            !control.finish && !control.cancel && AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined
        }
    }
    if control.finish || control.cancel { return "cancelled" }
    guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else { return "microphone_permission_required" }
    return nil
}

// Track a pause after speech so users can finish hands-free. Only the local
// Whisper path retains PCM, capped at 20 seconds of mono float samples.
private final class Audio {
    let rate: Int
    private let lock = NSLock()
    private var total = 0, voiced = 0, lastVoice = 0
    private var data = Data()

    init(_ rate: Int) { self.rate = rate }

    func add(_ buffer: AVAudioPCMBuffer, store: Bool) {
        guard let samples = buffer.floatChannelData?[0] else { return }
        lock.lock()
        defer { lock.unlock() }
        let count = min(Int(buffer.frameLength), Int(duration) * rate - total)
        guard count > 0 else { return }
        var energy: Float = 0
        for i in 0..<count { energy += samples[i] * samples[i] }
        total += count
        if energy > Float(count) * 0.000064 {
            voiced += count
            lastVoice = total
        }
        if store { data.append(UnsafeRawBufferPointer(start: samples, count: count * 4).bindMemory(to: UInt8.self)) }
    }

    var ended: Bool {
        lock.lock()
        defer { lock.unlock() }
        return voiced >= rate / 5 && total - lastVoice >= rate * 2
    }

    func packet() -> Reply {
        lock.lock()
        defer { lock.unlock() }
        guard data.count >= rate / 5 * 4 else { return failed("no_speech") }
        return ["ok": true, "rate": rate, "pcm": data.base64EncodedString()]
    }
}

private func record(apple: Bool) -> Reply {
    guard isPipe(STDIN_FILENO), isPipe(STDOUT_FILENO) else { return failed("pipe_required") }
    let control = Control()
    let recognizer = apple ? appleRecognizer() : nil
    if apple && recognizer == nil { return failed("on_device_unavailable") }
    if let error = permissions(apple: apple, control: control) { return failed(error) }
    if apple && recognizer?.isAvailable != true { return failed("on_device_unavailable") }

    let engine = AVAudioEngine()
    let input = engine.inputNode
    let format = input.outputFormat(forBus: 0)
    guard (8000...192000).contains(format.sampleRate), format.channelCount > 0,
          format.commonFormat == .pcmFormatFloat32, !format.isInterleaved
    else { return failed("microphone_unavailable") }
    let audio = Audio(Int(format.sampleRate))
    let request = apple ? SFSpeechAudioBufferRecognitionRequest() : nil
    request?.requiresOnDeviceRecognition = true
    request?.shouldReportPartialResults = false
    request?.taskHint = .dictation
    var task: SFSpeechRecognitionTask?
    var final: String?
    var error = false
    if let recognizer, let request {
        recognizer.queue = OperationQueue.main
        task = recognizer.recognitionTask(with: request) { result, failure in
            if let result, result.isFinal {
                final = result.bestTranscription.formattedString.trimmingCharacters(in: .whitespacesAndNewlines)
            } else if failure != nil {
                error = true
            }
        }
    }
    defer { task?.cancel() }
    let deadline = ProcessInfo.processInfo.systemUptime + duration
    input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
        if ProcessInfo.processInfo.systemUptime < deadline {
            audio.add(buffer, store: !apple)
            request?.append(buffer)
        }
    }
    do {
        defer {
            engine.stop()
            input.removeTap(onBus: 0)
            request?.endAudio()
        }
        engine.prepare()
        try engine.start()
        wait(until: deadline) {
            engine.isRunning && !control.cancel && !control.finish && !audio.ended && final == nil && !error
        }
    } catch {
        return failed("microphone_unavailable")
    }
    if control.cancel { return failed("cancelled") }
    if !apple { return audio.packet() }
    wait(until: ProcessInfo.processInfo.systemUptime + 4) { !control.cancel && final == nil && !error }
    if control.cancel { return failed("cancelled") }
    guard let text = final, !text.isEmpty else { return failed(error ? "recognition_failed" : "no_speech") }
    return ["ok": true, "text": text]
}

// The tap never writes the pipe. Allow a brief scheduler stall while a
// local model loads, then fail closed. This is a ceiling, not a delay:
// every loop drains all available bytes immediately (576 KB max at 48 kHz).
private final class StreamBuffer {
    private let lock = NSLock()
    private let limit: Int
    private var bytes = Data()
    private var failed = false

    init(rate: Int) { limit = 3 * rate * MemoryLayout<Float>.size }

    func append(_ buffer: AVAudioPCMBuffer) {
        lock.lock()
        defer { lock.unlock() }
        let count = Int(buffer.frameLength) * MemoryLayout<Float>.size
        guard !failed, let channel = buffer.floatChannelData?[0], bytes.count + count <= limit else {
            failed = true
            return
        }
        bytes.append(UnsafeRawBufferPointer(start: channel, count: count).bindMemory(to: UInt8.self))
    }

    func take() -> Data? {
        lock.lock()
        defer { lock.unlock() }
        let next = bytes
        bytes = Data()
        return failed ? nil : next
    }
}

// A single JSON line identifies the following mono, little-endian Float32
// stream. EOF on stdin cancels capture. Never write PCM to a file or terminal.
private func stream() throws -> Reply? {
    Thread.current.qualityOfService = .userInitiated
    guard isPipe(STDIN_FILENO), isPipe(STDOUT_FILENO) else { return failed("pipe_required") }
    let control = Control()
    if let error = permissions(apple: false, control: control) { return failed(error) }
    let engine = AVAudioEngine()
    let input = engine.inputNode
    let format = input.outputFormat(forBus: 0)
    guard (8000...192000).contains(format.sampleRate), format.channelCount > 0,
          format.commonFormat == .pcmFormatFloat32, !format.isInterleaved
    else { return failed("microphone_unavailable") }
    let rate = Int(format.sampleRate)
    let pending = StreamBuffer(rate: rate)
    input.installTap(onBus: 0, bufferSize: 512, format: format) { buffer, _ in
        pending.append(buffer)
    }
    defer {
        engine.stop()
        input.removeTap(onBus: 0)
    }
    do {
        engine.prepare()
        try engine.start()
    } catch {
        return failed("microphone_unavailable")
    }
    let pipe = FileHandle.standardOutput
    var header = try JSONSerialization.data(withJSONObject: ["ok": true, "rate": rate, "format": "f32le"])
    header.append(10)
    try pipe.write(contentsOf: header)
    var lastAudio = ProcessInfo.processInfo.systemUptime
    while engine.isRunning && !control.cancel && !control.finish {
        guard let block = pending.take() else { break }
        if !block.isEmpty {
            try pipe.write(contentsOf: block)
            lastAudio = ProcessInfo.processInfo.systemUptime
        } else if ProcessInfo.processInfo.systemUptime - lastAudio > 3 {
            break
        }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.012))
    }
    return nil
}

private func run() -> Reply {
    switch Array(CommandLine.arguments.dropFirst()) {
    case ["--status"]: return status()
    case ["--listen"]: return record(apple: true)
    case ["--capture"]: return record(apple: false)
    default: return failed("invalid_input")
    }
}

if Array(CommandLine.arguments.dropFirst()) == ["--stream"] {
    do {
        if let failure = try stream() {
            var header = try JSONSerialization.data(withJSONObject: failure)
            header.append(10)
            try FileHandle.standardOutput.write(contentsOf: header)
        }
    } catch {
        exit(1)
    }
} else {
    let output = try JSONSerialization.data(withJSONObject: run())
    FileHandle.standardOutput.write(output)
}
