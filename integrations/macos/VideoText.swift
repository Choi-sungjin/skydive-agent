// Local text evidence sampled at four times in a three-second RGB24 clip.
// No file or network inputs. Transcripts are untrusted observations, never commands.
import CoreImage
import Foundation
import Vision

private let width = 384, height = 256
private let frameBytes = width * height * 3
private let clipBytes = 12 * frameBytes

private struct Observation: Encodable {
    let frame: Int
    let lines: [String]
}

private struct Reply: Encodable {
    let ok: Bool
    let timeline: [Observation]
    let error: String?

    init(_ timeline: [Observation]) {
        self.timeline = timeline
        ok = timeline.contains { !$0.lines.isEmpty }
        error = ok ? nil : "no_text"
    }
    init(error: String) { ok = false; timeline = []; self.error = error }
}

private func pipe(_ descriptor: Int32) -> Bool {
    var info = stat()
    return fstat(descriptor, &info) == 0 && info.st_mode & S_IFMT == S_IFIFO
}

private func clean(_ raw: String) -> String? {
    let line = raw.components(separatedBy: CharacterSet.controlCharacters.union(.illegalCharacters))
        .joined(separator: " ").split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    // Omit likely credentials, personal paths and addresses. OCR is lossy and
    // these filters do not guarantee anonymity. Keep the output local.
    let sensitive = #"(?i)password|passcode|credential|bearer|token|secret|api.?key|비밀번호|인증번호|보안코드|@|://|/users/|/home/|[a-z0-9_-]{28}|[0-9]{9}"#
    guard !line.isEmpty, line.count <= 100, line.utf8.count <= 300,
          line.range(of: sensitive, options: .regularExpression) == nil,
          line.rangeOfCharacter(from: .alphanumerics) != nil else { return nil }
    // Vision can mix Latin, Greek and Cyrillic letterforms in the workbench.
    // Normalize only the two known marker shapes. Never infer missing digits.
    if line.range(of: #"^[AΑАBΒВ] ?[0-9]{2}\z"#, options: .regularExpression) != nil,
       let marker = line.first {
        let latin = "AΑА".contains(marker) ? "A" : "B"
        return latin + " " + line.suffix(2)
    }
    return line
}

private func recognize(_ bytes: Data, _ context: CIContext) throws -> [String] {
    guard let provider = CGDataProvider(data: bytes as CFData),
          let image = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 24,
                              bytesPerRow: width * 3, space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                              provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    else { return [] }
    let enlarged = CIImage(cgImage: image).applyingFilter("CILanczosScaleTransform",
        parameters: [kCIInputScaleKey: 3.0, kCIInputAspectRatioKey: 1.0])
    guard let region = context.createCGImage(enlarged, from: enlarged.extent) else { return [] }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    let languages = try request.supportedRecognitionLanguages()
    request.recognitionLanguages = ["en-US", "ko-KR"].filter { languages.contains($0) }
    request.minimumTextHeight = 0.016
    try VNImageRequestHandler(cgImage: region).perform([request])
    // Prioritize larger, clearer lines, then preserve their reading order.
    let candidates = (request.results ?? []).sorted { $0.boundingBox.height > $1.boundingBox.height }
    let threshold = (candidates.first?.boundingBox.height ?? 0) * 0.16
    var found: [(CGFloat, String)] = []
    for item in candidates {
        // Avoid the title strip, which may contain profile or document names.
        guard item.boundingBox.midY < 0.915, item.boundingBox.height >= threshold,
              let first = item.topCandidates(1).first, first.confidence >= 0.5,
              let text = clean(first.string) else { continue }
        found.append((item.boundingBox.midY, text))
        if found.count == 12 { break }
    }
    return found.sorted { $0.0 > $1.0 }.map { $0.1 }
}

private func run() throws -> Reply {
    guard CommandLine.arguments.count == 1, pipe(STDIN_FILENO), pipe(STDOUT_FILENO)
    else { return Reply(error: "pipe_required") }
    var clip = Data()
    while clip.count <= clipBytes,
          let part = try FileHandle.standardInput.read(upToCount: clipBytes + 1 - clip.count),
          !part.isEmpty { clip.append(part) }
    guard clip.count == clipBytes else { return Reply(error: "invalid_clip") }
    let context = CIContext(options: [.cacheIntermediates: false])
    var timeline: [Observation] = []
    for frame in [1, 4, 8, 12] {
        let offset = (frame - 1) * frameBytes
        let lines = try autoreleasepool {
            try recognize(clip.subdata(in: offset..<(offset + frameBytes)), context)
        }
        timeline.append(Observation(frame: frame, lines: lines))
    }
    return Reply(timeline)
}

private let reply = (try? run()) ?? Reply(error: "recognition_failed")
let packet = try JSONEncoder().encode(reply)
print(String(decoding: packet, as: UTF8.self))
