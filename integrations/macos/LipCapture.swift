// Local mouth geometry for a single, explicitly requested silent draft.
// Landmarks are mouth-relative. Optional RGB crops go only to an anonymous
// output pipe for the local Korean decoder. No full-frame or audio output.
import AVFoundation
import CoreImage
import CoreML
import Foundation
import Vision

private typealias Packet = [String: Any]
private struct Failure: Error {
    let code: String
    init(_ code: String) { self.code = code }
}

private func emit(_ packet: Packet) {
    guard var data = try? JSONSerialization.data(withJSONObject: packet) else { exit(1) }
    data.append(10)
    do { try FileHandle.standardOutput.write(contentsOf: data) } catch { exit(1) }
}

private func errorPacket(_ code: String) -> Packet {
    ["ok": false, "event": "error", "error": code]
}

private func camera() -> AVCaptureDevice? {
    guard let device = AVCaptureDevice.default(for: .video), device.isConnected else { return nil }
    // A nearby phone must not become the input by accident.
    if #available(macOS 14.0, *), device.deviceType == .continuityCamera || device.deviceType == .deskViewCamera {
        return AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .unspecified)
    }
    return device
}

private func status() -> Packet {
    let available = camera() != nil
    let auth: String
    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized: auth = "authorized"
    case .denied: auth = "denied"
    case .notDetermined: auth = "notDetermined"
    default: auth = "restricted"
    }
    let granted = auth == "authorized"
    var result: Packet = ["ok": granted && available, "available": available, "camera": granted, "authorization": auth]
    if !available { result["error"] = "camera_unavailable" }
    else if !granted { result["error"] = "camera_permission_required" }
    return result
}

private func anonymousPipe(_ fd: Int32) -> Bool {
    var info = stat()
    var path = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    return fstat(fd, &info) == 0 && info.st_mode & S_IFMT == S_IFIFO
        && fcntl(fd, F_GETPATH, &path) < 0
}

// The left and right corners delimit two paths, independent of Vision's
// winding and starting index. Sample each at six equal horizontal intervals.
private func contour(_ points: [CGPoint]) throws -> [CGPoint] {
    guard points.count >= 4, points.allSatisfy({ $0.x.isFinite && $0.y.isFinite }),
          let left = points.min(by: { $0.x < $1.x }),
          let right = points.max(by: { $0.x < $1.x }),
          right.x - left.x > 0.03 else { throw Failure("landmarks_unavailable") }
    var upper = [left], lower = [right]
    for step in 1...5 {
        let x = left.x + CGFloat(step) * (right.x - left.x) / 6
        var ys: [CGFloat] = []
        var a = points.last!
        for b in points {
            if min(a.x, b.x) <= x, x < max(a.x, b.x) {
                ys.append(a.y + (x - a.x) * (b.y - a.y) / (b.x - a.x))
            }
            a = b
        }
        guard let high = ys.min(), let low = ys.max() else { throw Failure("landmarks_unavailable") }
        upper.append(CGPoint(x: x, y: high))
        lower.insert(CGPoint(x: x, y: low), at: 1)
    }
    return upper + lower
}

private struct Geometry {
    let origin: CGPoint
    let scale: CGFloat
    let quality: CGFloat
    let cropTransform: CGAffineTransform
    let cropBounds: CGRect
    let outer: [[CGFloat]]
    let inner: [[CGFloat]]

    init(_ face: VNFaceObservation, size: CGSize) throws {
        let box = face.boundingBox
        guard box.width * size.width >= 78, box.height * size.height >= 78 else {
            throw Failure("face_too_small")
        }
        guard abs(face.yaw?.doubleValue ?? 0) < 0.55, abs(face.pitch?.doubleValue ?? 0) < 0.55 else {
            throw Failure("face_angle")
        }
        guard let landmarks = face.landmarks else { throw Failure("landmarks_unavailable") }
        // Correct for the aspect ratio of both the source and face rectangle.
        func pixels(_ region: VNFaceLandmarkRegion2D?) throws -> [CGPoint] {
            guard let region, region.pointCount >= 3 else { throw Failure("landmarks_unavailable") }
            return try region.normalizedPoints.map { p in
                let x = box.minX + p.x * box.width
                let y = box.minY + p.y * box.height
                guard (0...1).contains(x), (0...1).contains(y) else { throw Failure("face_angle") }
                return CGPoint(x: x * size.width, y: (1 - y) * size.height)
            }
        }
        func center(_ points: [CGPoint]) -> CGPoint {
            let n = CGFloat(points.count)
            return CGPoint(x: points.map(\.x).reduce(0,+)/n, y: points.map(\.y).reduce(0,+)/n)
        }
        var a = center(try pixels(landmarks.leftEye))
        var b = center(try pixels(landmarks.rightEye))
        if a.x > b.x { swap(&a, &b) }
        let dx = b.x - a.x, dy = b.y - a.y
        let distance = hypot(dx, dy)
        guard distance > 28 else { throw Failure("face_too_small") }
        guard abs(atan2(dy, dx)) < 0.60 else { throw Failure("face_angle") }
        let midpoint = center([a,b])
        func aligned(_ p: CGPoint) -> CGPoint {
            let x = p.x - midpoint.x, y = p.y - midpoint.y
            return CGPoint(x: (x*dx + y*dy)/(distance*distance),
                           y: (y*dx - x*dy)/(distance*distance))
        }
        let outside = try contour(pixels(landmarks.outerLips).map(aligned))
        let inside = try contour(pixels(landmarks.innerLips).map(aligned))
        let mouth = center([outside[0], outside[6]])
        let width = outside[6].x - outside[0].x
        guard (0.24...1.48).contains(width), abs(mouth.x) < 0.46, (0.3...1.75).contains(mouth.y),
              inside[6].x - inside[0].x < width * 1.15 else { throw Failure("landmarks_unavailable") }
        func pairs(_ ring: [CGPoint]) throws -> [[CGFloat]] {
            try ring.map { point in
                let x = point.x - mouth.x, y = point.y - mouth.y
                guard abs(x) < 1, abs(y) < 1 else { throw Failure("landmarks_unavailable") }
                return [(x*100_000).rounded()/100_000, (y*100_000).rounded()/100_000]
            }
        }
        outer = try pairs(outside)
        inner = try pairs(inside)
        origin = midpoint
        scale = distance
        let confidence = CGFloat(min(face.confidence, landmarks.confidence))
        guard confidence.isFinite, confidence > 0.2 else { throw Failure("landmarks_unavailable") }
        quality = min(1, confidence, distance / 68)

        // Core Image uses an upward Y axis. Stabilize with the two eyes,
        // never mouth width: lip protrusion and spreading carry information.
        let cx = midpoint.x + mouth.x * dx - mouth.y * dy
        let cy = size.height - (midpoint.y + mouth.x * dy + mouth.y * dx)
        let radius = distance * 0.6
        let limit = radius * (abs(dx) + abs(dy)) / distance
        guard cx >= limit, cx + limit <= size.width, cy >= limit, cy + limit <= size.height else {
            throw Failure("face_angle")
        }
        cropBounds = CGRect(x: (cx - limit) / size.width, y: (cy - limit) / size.height,
                            width: 2 * limit / size.width, height: 2 * limit / size.height)
        let factor = CGFloat(Patch.width) / (2 * radius)
        cropTransform = CGAffineTransform(translationX: CGFloat(Patch.width) / 2, y: CGFloat(Patch.width) / 2)
            .scaledBy(x: factor, y: factor)
            .rotated(by: atan2(dy, dx))
            .translatedBy(x: -cx, y: -cy)
    }
}

// Optional, in-memory input to the local visual speech recognizer. This
// path is never entered for landmark-only drafts or the permission probe.
private final class Patch {
    static let width = 224
    private let context: CIContext
    private let space = CGColorSpace(name: CGColorSpace.sRGB)!
    private let bounds = CGRect(x: 0, y: 0, width: width, height: width)

    init(context: CIContext) { self.context = context }

    func rgb(_ buffer: CVPixelBuffer, orientation: CGImagePropertyOrientation, geometry: Geometry) -> String {
        let source = CIImage(cvPixelBuffer: buffer).oriented(orientation)
        let image = source.transformed(by: geometry.cropTransform).cropped(to: bounds)
        var bytes = Data(count: Self.width * Self.width * 4)
        bytes.withUnsafeMutableBytes { (raw: UnsafeMutableRawBufferPointer) in
            context.render(image, toBitmap: raw.baseAddress!, rowBytes: 4 * Self.width,
                           bounds: bounds, format: .RGBA8, colorSpace: space)
            for i in 0..<(Self.width * Self.width) {
                raw[3*i] = raw[4*i]
                raw[3*i+1] = raw[4*i+1]
                raw[3*i+2] = raw[4*i+2]
            }
        }
        return bytes.prefix(Self.width * Self.width * 3).base64EncodedString()
    }
}

// Track a single subject for this take only. Never emit bystander geometry,
// face rectangles or identities. Once acquired, centrality cannot change the
// selection: even a larger new face must remain outside the tracked box.
private struct Subject {
    let box: CGRect
    let eyes: CGPoint
    let scale: CGFloat
    let time: Double

    private static func area(_ r: CGRect) -> CGFloat {
        r.isNull ? 0 : r.width * r.height
    }

    static func select(_ faces: [VNFaceObservation], size: CGSize, prior: Subject?,
                       time: Double, tolerance: Double) throws -> VNFaceObservation {
        if let prior, time - prior.time > tolerance { throw Failure("face_changed") }
        guard !faces.isEmpty else { throw Failure("no_face") }
        let eligible = faces.filter {
            $0.boundingBox.width * size.width >= 78 && $0.boundingBox.height * size.height >= 78
        }
        guard !eligible.isEmpty else { throw Failure("face_too_small") }
        let target: VNFaceObservation
        if let prior {
            let overlaps = eligible.filter { face in
                let box = face.boundingBox
                let common = area(prior.box.intersection(box))
                let union = area(prior.box) + area(box) - common
                return common >= (time - prior.time > 0.32 ? 0.64 : 0.4) * union
            }
            guard overlaps.count == 1 else { throw Failure("face_changed") }
            target = overlaps[0]
        } else {
            func priority(_ face: VNFaceObservation) -> CGFloat {
                let box = face.boundingBox
                return hypot(box.midX - 0.5, (box.midY - 0.5) * 0.65) - 0.3 * sqrt(area(box))
            }
            let ranked = eligible.sorted { priority($0) < priority($1) }
            target = ranked[0]
            if ranked.count > 1 && priority(ranked[1]) - priority(target) < 0.08 {
                throw Failure("multiple_faces")
            }
            let center = target.boundingBox
            guard abs(center.midX - 0.5) <= 0.32, abs(center.midY - 0.5) <= 0.38
            else { throw Failure("face_angle") }
        }
        for other in faces where other !== target {
            let box = other.boundingBox
            let overlap = area(target.boundingBox.intersection(box))
            if overlap > 0.18 * min(area(box), area(target.boundingBox)) {
                throw Failure("multiple_faces")
            }
        }
        return target
    }
}

// Camera and test-video paths use identical selection and geometry checks.
private final class Analyzer {
    // Use a single software context for both request preprocessing and
    // optional crops. Vision would otherwise create a default context.
    private let context: CIContext
    private let patch: Patch?
    private let tolerance: Double
    init(rgb: Bool) {
        tolerance = continuous ? 1.2 : 0.32
        let software = CIContext(options: [.cacheIntermediates: false, .useSoftwareRenderer: true])
        context = software
        patch = rgb ? Patch(context: software) : nil
    }

    // Keep inference off the display GPU even when a local model occupies
    // it. Each analyzer processes frames serially and reuses its request.
    private let rectangles = VNDetectFaceRectanglesRequest()
    private let landmarks = VNDetectFaceLandmarksRequest()
    private var configured = false
    private func preferCPU(_ request: VNRequest) throws {
        request.preferBackgroundProcessing = true
        if #available(macOS 14.0, *) {
            let stages = try request.supportedComputeStageDevices
            guard stages[.main] != nil else { throw Failure("landmarks_unavailable") }
            for (stage, supported) in stages {
                guard let cpu = supported.first(where: {
                    if case .cpu = $0 { return true }
                    return false
                }) else { throw Failure("landmarks_unavailable") }
                request.setComputeDevice(cpu, for: stage)
            }
        } else {
            request.usesCPUOnly = true
        }
    }

    private var start: Double?
    private var previousSlot = -1
    private var previous: Subject?
    private var lastGap = "no_face"

    func process(_ sample: CMSampleBuffer, orientation: CGImagePropertyOrientation = .up,
                 duration: Double) throws -> Bool {
        let timestamp = CMSampleBufferGetPresentationTimeStamp(sample).seconds
        guard timestamp.isFinite, let image = CMSampleBufferGetImageBuffer(sample) else {
            throw Failure("video_unavailable")
        }
        if start == nil { start = timestamp }
        let time = timestamp - start!
        guard time.isFinite, time >= 0 else { throw Failure("video_unavailable") }
        if time >= duration { return false }
        // Cap processing at one real sample per 30 Hz model slot. Preserve
        // native timestamps and leave dropped/slow frames for resampling by
        // the decoder, without changing the camera settings for other apps.
        let slot = Int((time * 30).rounded())
        if slot <= previousSlot { return true }
        previousSlot = slot
        var size = CGSize(width: CVPixelBufferGetWidth(image), height: CVPixelBufferGetHeight(image))
        if [.left, .right, .leftMirrored, .rightMirrored].contains(orientation) {
            size = CGSize(width: size.height, height: size.width)
        }
        if !configured {
            landmarks.revision = VNDetectFaceLandmarksRequestRevision3
            landmarks.constellation = .constellation76Points
            try preferCPU(rectangles)
            try preferCPU(landmarks)
            configured = true
        }
        let handler = VNImageRequestHandler(cvPixelBuffer: image, orientation: orientation,
                                            options: [.ciContext: context])
        try handler.perform([rectangles])
        do {
            let selected = try Subject.select(rectangles.results ?? [], size: size,
                                              prior: previous, time: time, tolerance: tolerance)
            // Ask Vision for the expensive contour computation only on the
            // selected subject. No second unsupervised face search is needed.
            landmarks.inputFaceObservations = [selected]
            try handler.perform([landmarks])
            guard let results = landmarks.results, results.count == 1
            else { throw Failure("landmarks_unavailable") }
            let shape = try Geometry(results[0], size: size)
            // Never emit a patch containing another detected face, even if it
            // is too small to qualify as a tracking target.
            guard !(rectangles.results ?? []).contains(where: {
                $0 !== selected && shape.cropBounds.intersects($0.boundingBox)
            }) else { throw Failure("multiple_faces") }
            if let prior = previous {
                let shift = hypot(shape.origin.x-prior.eyes.x, shape.origin.y-prior.eyes.y)
                let recovering = time - prior.time > 0.32
                let ratio = recovering ? 0.86...1.16 : 0.75...1.32
                guard ratio.contains(Double(shape.scale/prior.scale)),
                      shift < prior.scale * (recovering ? 0.28 : 0.55) else { throw Failure("face_changed") }
            }
            previous = Subject(box: selected.boundingBox, eyes: shape.origin,
                               scale: shape.scale, time: time)
            var packet: Packet = ["event":"frame", "ok":true, "t":time, "quality":shape.quality,
                                  "outer":shape.outer, "inner":shape.inner]
            if let patch { packet["rgb"] = patch.rgb(image, orientation: orientation, geometry: shape) }
            emit(packet)
        } catch let failure as Failure {
            // Wait before acquiring a target. After lock, never reassign the
            // take to another face when the track becomes ambiguous or lost.
            // Suppress ambiguous frames entirely. A brief missed detection
            // may recover only against the last known box and eye position.
            if let previous, time - previous.time > tolerance {
                throw Failure("face_changed")
            }
            lastGap = failure.code
            emit(["event":"gap", "ok":true, "t":time, "reason":lastGap])
        }
        return true
    }

    func finish() {
        if previous != nil { emit(["event":"end", "ok":true]) }
        else { emit(errorPacket(start == nil ? "video_unavailable" : lastGap)) }
    }
}

// Explicit local test input only. Do not open external references, audio
// tracks or playlists. No camera permission is requested for test videos.
private func video(_ path: String, rgb: Bool) async throws {
    var info = stat()
    let url = URL(fileURLWithPath: path)
    guard path.hasPrefix("/"), ["mp4","mov","m4v"].contains(url.pathExtension.lowercased()),
          lstat(path, &info) == 0, info.st_mode & S_IFMT == S_IFREG, (1...536870912).contains(info.st_size)
    else { throw Failure("invalid_input") }
    let asset = AVURLAsset(url: url, options: [
        AVURLAssetReferenceRestrictionsKey: AVAssetReferenceRestrictions.forbidAll.rawValue])
    guard let track = try await asset.loadTracks(withMediaType: .video).first else {
        throw Failure("video_unavailable")
    }
    let matrix = try await track.load(.preferredTransform)
    let orientation: CGImagePropertyOrientation
    if abs(matrix.a) > abs(matrix.b) {
        orientation = matrix.a > 0 ? (matrix.d > 0 ? .up : .upMirrored) :
                                      (matrix.d < 0 ? .down : .downMirrored)
    } else {
        orientation = matrix.b > 0 ? (matrix.c < 0 ? .right : .leftMirrored) :
                                      (matrix.c > 0 ? .left : .rightMirrored)
    }
    let reader = try AVAssetReader(asset: asset)
    // Native video range NV12 avoids a forced BGRA conversion in the
    // video decoder. Vision and Core Image can both consume it directly.
    let output = AVAssetReaderTrackOutput(track: track, outputSettings: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange])
    output.alwaysCopiesSampleData = false
    guard reader.canAdd(output) else { throw Failure("video_unavailable") }
    reader.add(output)
    guard reader.startReading() else { throw Failure("video_unavailable") }
    defer { reader.cancelReading() }
    let analyzer = Analyzer(rgb: rgb)
    emit(["event":"ready", "ok":true])
    while let sample = output.copyNextSampleBuffer() {
        let more = try autoreleasepool { try analyzer.process(sample, orientation: orientation, duration: 30) }
        if !more { break }
    }
    guard reader.status != .failed else { throw Failure("video_unavailable") }
    analyzer.finish()
}

private final class CameraFrames: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let analyzer: Analyzer
    let duration: Double
    var finished = false
    var failure: String?
    var lastFrame = ProcessInfo.processInfo.systemUptime

    init(_ duration: Double, rgb: Bool) {
        self.duration = duration
        analyzer = Analyzer(rgb: rgb)
    }

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard !finished else { return }
        lastFrame = ProcessInfo.processInfo.systemUptime
        do {
            finished = try !analyzer.process(sampleBuffer, duration: duration)
        } catch {
            failure = (error as? Failure)?.code ?? "camera_unavailable"
            finished = true
        }
    }
}

private func capture(_ duration: Double, rgb: Bool) throws {
    guard anonymousPipe(STDIN_FILENO), anonymousPipe(STDOUT_FILENO) else { throw Failure("pipe_required") }
    // No open issuer means no camera. EOF, malformed commands or a dead
    // owner end this short-lived process, even during activation or detection.
    var incoming = pollfd(fd: STDIN_FILENO, events: Int16(POLLIN), revents: 0)
    guard poll(&incoming, 1, 0) == 0 else { throw Failure("cancelled") }
    let control = DispatchSource.makeReadSource(fileDescriptor: STDIN_FILENO, queue: .global(qos: .userInitiated))
    let sink = CameraFrames(duration, rgb: rgb)
    control.setEventHandler {
        var bytes = [UInt8](repeating: 0, count: 32)
        let n = read(STDIN_FILENO, &bytes, bytes.count)
        guard n == 7, bytes.prefix(n).elementsEqual("finish\n".utf8) else { _exit(0) }
        DispatchQueue.main.async { sink.finished = true }
    }
    control.resume()
    defer { control.cancel() }
    let clock = ProcessInfo.processInfo
    if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
        AVCaptureDevice.requestAccess(for: .video) { _ in }
        let deadline = clock.systemUptime + 30
        while !sink.finished && clock.systemUptime < deadline &&
                AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
            RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.025))
        }
    }
    guard !sink.finished else { throw Failure("cancelled") }
    guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else {
        throw Failure("camera_permission_required")
    }
    // A hung camera driver must not extend the lifetime of this helper.
    DispatchQueue.global().asyncAfter(deadline: .now() + 6 + duration) { _exit(1) }
    guard let device = camera() else { throw Failure("camera_unavailable") }
    let session = AVCaptureSession()
    let input = try AVCaptureDeviceInput(device: device)
    let output = AVCaptureVideoDataOutput()
    guard input.ports.allSatisfy({ $0.mediaType != .audio }), session.canAddInput(input) else {
        throw Failure("camera_unavailable")
    }
    session.addInput(input)
    if session.canSetSessionPreset(.hd1280x720) { session.sessionPreset = .hd1280x720 }
    output.alwaysDiscardsLateVideoFrames = true
    output.setSampleBufferDelegate(sink, queue: .main)
    guard session.canAddOutput(output) else { throw Failure("camera_unavailable") }
    session.addOutput(output)
    let supported = output.availableVideoPixelFormatTypes
    let preferred = [kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, kCVPixelFormatType_420YpCbCr8BiPlanarFullRange]
    if let format = preferred.first(where: supported.contains) {
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: format]
    }
    guard let connection = output.connection(with: .video) else { throw Failure("camera_unavailable") }
    if connection.isVideoMirroringSupported {
        connection.automaticallyAdjustsVideoMirroring = false
        connection.isVideoMirrored = false
    }
    if #available(macOS 14.0, *) {
        let coordinator = AVCaptureDevice.RotationCoordinator(device: device, previewLayer: nil)
        let angle = coordinator.videoRotationAngleForHorizonLevelCapture
        if connection.isVideoRotationAngleSupported(angle) { connection.videoRotationAngle = angle }
    }
    session.startRunning()
    guard session.isRunning else { throw Failure("camera_unavailable") }
    sink.lastFrame = clock.systemUptime
    let deadline = sink.lastFrame + duration
    DispatchQueue.global().asyncAfter(deadline: .now() + duration + 1) { _exit(1) }
    emit(["event":"ready", "ok":true])
    while !sink.finished && clock.systemUptime < deadline {
        guard session.isRunning, device.isConnected,
              clock.systemUptime - sink.lastFrame < 3 else {
            sink.failure = "camera_unavailable"
            break
        }
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.015))
    }
    sink.finished = true
    output.setSampleBufferDelegate(nil, queue: nil)
    session.stopRunning()
    if let failure = sink.failure { throw Failure(failure) }
    sink.analyzer.finish()
}

private let arguments = Array(CommandLine.arguments.dropFirst())
private let wantRGB = arguments.last == "--rgb"
private let options = wantRGB ? Array(arguments.dropLast()) : arguments
private let continuous = wantRGB && options.last == "--continuous"
private let args = continuous ? Array(options.dropLast()) : options
if arguments == ["--status"] {
    emit(status())
} else if wantRGB && !anonymousPipe(STDOUT_FILENO) {
    emit(errorPacket("pipe_required"))
} else if args.count == 2 && args[0] == "--video" {
    DispatchQueue.global().asyncAfter(deadline: .now() + 90) { _exit(1) }
    Task {
        do { try await video(args[1], rgb: wantRGB) }
        catch { emit(errorPacket((error as? Failure)?.code ?? "video_unavailable")) }
        exit(0)
    }
    RunLoop.main.run()
} else if args.first == "--capture" && args.count <= 2,
          let duration = Double(args.count == 1 ? "15" : args[1]), (1...30).contains(duration) {
    do { try capture(duration, rgb: wantRGB) }
    catch { emit(errorPacket((error as? Failure)?.code ?? "camera_unavailable")) }
} else {
    emit(errorPacket("invalid_input"))
}
