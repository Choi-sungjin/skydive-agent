// Optional Calculator-only video readout. Consume one fixed RGB clip on stdin.
// No Accessibility queries, source filenames, images on disk or network calls.
import CoreImage
import Foundation
import Vision

private let width = 384, height = 256, frameCount = 12
private let frameBytes = width * height * 3
private let displayRows = 84

private struct Change: Encodable {
    let frame: Int
    let value: String
}

private struct Reply: Encodable {
    let ok: Bool
    let changes: [Change]?
    let error: String?

    init(_ changes: [Change]) { ok = true; self.changes = changes; error = nil }
    init(error: String) { ok = false; changes = nil; self.error = error }
}

private func expression(_ raw: String) -> String? {
    let value = raw.replacingOccurrences(of: " ", with: "")
        .replacingOccurrences(of: "−", with: "-")
        .replacingOccurrences(of: "×", with: "*")
        .replacingOccurrences(of: "÷", with: "/")
    guard (1...40).contains(value.count),
          value.range(of: #"^[+-]?[0-9]+(?:[.,][0-9]+)*%?(?:[+*/=-][+-]?[0-9]+(?:[.,][0-9]+)*%?)*[+*/=.-]?\z"#,
                      options: .regularExpression) != nil else { return nil }
    return value
}

private func recognize(_ bytes: Data, context: CIContext) throws -> String? {
    guard let provider = CGDataProvider(data: bytes as CFData),
          let image = CGImage(width: width, height: displayRows, bitsPerComponent: 8, bitsPerPixel: 24,
                              bytesPerRow: width * 3, space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                              provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    else { return nil }
    let enlarged = CIImage(cgImage: image).applyingFilter("CILanczosScaleTransform",
        parameters: [kCIInputScaleKey: 4.0, kCIInputAspectRatioKey: 1.0])
    guard let region = context.createCGImage(enlarged, from: enlarged.extent) else { return nil }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.recognitionLanguages = ["en-US"]
    request.minimumTextHeight = 0.10
    try VNImageRequestHandler(cgImage: region).perform([request])
    let observations = (request.results ?? []).sorted { $0.boundingBox.height > $1.boundingBox.height }
    for item in observations {
        guard let candidate = item.topCandidates(1).first, candidate.confidence >= 0.5,
              let result = expression(candidate.string) else { continue }
        return result
    }
    return nil
}

private func run() throws -> Reply {
    guard CommandLine.arguments.count == 1 else { return Reply(error: "invalid_clip") }
    let limit = frameCount * frameBytes
    var clip = Data()
    while clip.count <= limit, let part = try FileHandle.standardInput.read(upToCount: limit + 1 - clip.count),
          !part.isEmpty { clip.append(part) }
    guard clip.count == limit else { return Reply(error: "invalid_clip") }
    let context = CIContext(options: [.cacheIntermediates: false])
    var changes: [Change] = []
    var previous = Data()
    for index in 0..<frameCount {
        let offset = index * frameBytes
        let display = clip.subdata(in: offset..<(offset + width * displayRows * 3))
        if display == previous { continue }
        previous = display
        let value = try autoreleasepool { try recognize(display, context: context) }
        if let value, value != changes.last?.value {
            changes.append(Change(frame: index + 1, value: value))
        }
    }
    return changes.isEmpty ? Reply(error: "no_readout") : Reply(changes)
}

private let reply = (try? run()) ?? Reply(error: "recognition_failed")
let packet = try JSONEncoder().encode(reply)
print(String(decoding: packet, as: UTF8.self))
