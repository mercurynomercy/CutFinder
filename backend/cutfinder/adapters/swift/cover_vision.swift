// Vision helper for the cover generator and the rough-cut effects.
//   cover_vision ocr <img>...             one JSON line per image: {"t": [[text, y, height], ...]}
//   cover_vision mask <out_dir> <img>...  one JSON line per image:
//                                         {"people": [{"mask", "area", "top", "bottom", "x", "face"}, ...]}
//   cover_vision faces <img>...           one JSON line per image: {"f": [[x, y, width, height], ...]},
//                                         the centre and size of each face
//   cover_vision marks <img>...           as faces, each followed by the points between the lids of the
//                                         eye on the left, the one on the right, under the nose, and on
//                                         the lower lids of the eyes on the left and on the right
// Coordinates are normalised with the origin at the bottom-left.
import CoreImage
import Foundation
import Vision

func emit(_ object: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: object)
    print(String(data: data, encoding: .utf8)!)
    fflush(stdout)
}

func recognise(_ path: String) {
    // A whole-frame pass misses subtitle lines, so the bottom strip is read again on its own.
    let requests = [1.0, 0.25].map { height -> VNRecognizeTextRequest in
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.recognitionLevel = .accurate
        request.regionOfInterest = CGRect(x: 0, y: 0, width: 1, height: height)
        return request
    }
    try? VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform(requests)
    let items: [[Any]] = requests.flatMap { request in
        (request.results ?? []).compactMap { observation -> [Any]? in
            guard let candidate = observation.topCandidates(1).first else { return nil }
            // Boxes are relative to the region of interest.
            let box = observation.boundingBox, scale = request.regionOfInterest.height
            return [candidate.string, box.minY * scale, box.height * scale]
        }
    }
    emit(["t": items])
}

func faces(_ path: String) {
    let request = VNDetectFaceRectanglesRequest()
    try? VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
    let boxes = (request.results ?? []).map { face -> [Double] in
        let box = face.boundingBox
        return [box.midX, box.midY, box.width, box.height]
    }
    emit(["f": boxes])
}

func marks(_ path: String) {
    let request = VNDetectFaceLandmarksRequest()
    let size = CIImage(contentsOf: URL(fileURLWithPath: path))?.extent.size ?? CGSize(width: 1, height: 1)
    try? VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
    let rows = (request.results ?? []).compactMap { face -> [Double]? in
        guard let marks = face.landmarks, let one = marks.leftEye, let two = marks.rightEye, let nose = marks.nose
        else { return nil }
        let box = face.boundingBox
        func centre(_ region: VNFaceLandmarkRegion2D) -> [Double] {
            let points = region.normalizedPoints, count = Double(points.count)
            return [box.minX + box.width * points.map { Double($0.x) }.reduce(0, +) / count,
                    box.minY + box.height * points.map { Double($0.y) }.reduce(0, +) / count]
        }
        let pair = [one, two].sorted { centre($0)[0] < centre($1)[0] }
        let eyes = pair.map(centre)
        // Down the face, at a right angle to the line between the eyes, in pixels: heads tilt.
        let across = (eyes[1][0] - eyes[0][0]) * size.width, up = (eyes[1][1] - eyes[0][1]) * size.height
        let length = max(hypot(across, up), 1e-9), down = (x: up / length, y: -across / length)
        let lids = zip(pair, eyes).map { eye, middle -> [Double] in
            let depth = eye.normalizedPoints.map { point -> Double in
                (box.minX + box.width * Double(point.x) - middle[0]) * size.width * down.x
                    + (box.minY + box.height * Double(point.y) - middle[1]) * size.height * down.y
            }.max() ?? 0
            return [middle[0] + down.x * depth / size.width, middle[1] + down.y * depth / size.height]
        }
        let under = box.minY + box.height * Double(nose.normalizedPoints.map(\.y).min() ?? 0)
        return [box.midX, box.midY, box.width, box.height] + eyes[0] + eyes[1] + [centre(nose)[0], under]
            + lids[0] + lids[1]
    }
    emit(["f": rows])
}

/// A single-channel float mask as a plain array (row 0 is the top of the image).
func floats(_ buffer: CVPixelBuffer) -> [Float] {
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
    let stride = CVPixelBufferGetBytesPerRow(buffer)
    let base = CVPixelBufferGetBaseAddress(buffer)!
    var out = [Float](repeating: 0, count: width * height)
    for y in 0..<height {
        let row = base.advanced(by: y * stride).assumingMemoryBound(to: Float32.self)
        for x in 0..<width { out[y * width + x] = row[x] }
    }
    return out
}

/// One mask per person. The foreground mask has crisp edges but merges people who touch;
/// the person masks tell them apart but are soft. So each foreground pixel goes to the
/// most likely person, and pixels no person claims (a held cup, a hand) join the
/// neighbouring person they are attached to, up to a short reach, so that a stall or a
/// table they happen to touch stays out.
func mask(_ path: String, into out: String, context: CIContext) throws {
    let url = URL(fileURLWithPath: path)
    let handler = VNImageRequestHandler(url: url)
    let personRequest = VNGeneratePersonInstanceMaskRequest()
    let foregroundRequest = VNGenerateForegroundInstanceMaskRequest()
    let faceRequest = VNDetectFaceRectanglesRequest()
    try handler.perform([personRequest, foregroundRequest, faceRequest])
    guard let people = personRequest.results?.first, !people.allInstances.isEmpty else {
        return emit(["people": []])
    }

    var width = 0, height = 0
    var likely: [Float] = []
    var owner: [UInt8] = []
    var union: [Float] = []
    var labels: [UInt8] = []
    for instance in people.allInstances {
        let buffer = try people.generateScaledMaskForImage(forInstances: IndexSet(integer: instance), from: handler)
        let values = floats(buffer)
        if likely.isEmpty {
            width = CVPixelBufferGetWidth(buffer)
            height = CVPixelBufferGetHeight(buffer)
            likely = [Float](repeating: 0.5, count: values.count)
            owner = [UInt8](repeating: 0, count: values.count)
            union = [Float](repeating: 0, count: values.count)
        }
        labels.append(UInt8(instance))
        for i in 0..<values.count {
            union[i] = max(union[i], values[i])
            if values[i] > likely[i] { likely[i] = values[i]; owner[i] = UInt8(instance) }
        }
    }
    var foreground = union
    if let result = foregroundRequest.results?.first {
        foreground = floats(try result.generateScaledMaskForImage(forInstances: result.allInstances, from: handler))
    }

    // Grow each person into the unclaimed foreground next to them.
    var queue: [Int] = []
    for i in 0..<owner.count {
        if foreground[i] <= 0.05 { owner[i] = 0 } else if owner[i] != 0 { queue.append(i) }
    }
    for _ in 0..<(width / 32) where !queue.isEmpty {
        var grown: [Int] = []
        for i in queue {
            let x = i % width
            for next in [x > 0 ? i - 1 : -1, x < width - 1 ? i + 1 : -1, i - width, i + width]
            where next >= 0 && next < owner.count && owner[next] == 0 && foreground[next] > 0.05 {
                owner[next] = owner[i]
                grown.append(next)
            }
        }
        queue = grown
    }

    // Whose mask each face sits on; someone seen from behind has none.
    let faced = Set((faceRequest.results ?? []).map { face -> UInt8 in
        let x = min(width - 1, max(0, Int(face.boundingBox.midX * CGFloat(width))))
        let y = min(height - 1, max(0, Int((1 - face.boundingBox.midY) * CGFloat(height))))
        return owner[y * width + x]
    })

    let stem = url.deletingPathExtension().lastPathComponent
    var rows: [[String: Any]] = []
    for label in labels {
        var pixels = [UInt8](repeating: 0, count: owner.count)
        var count = 0, sumX = 0, topPixels = 0, bottomPixels = 0
        for i in 0..<owner.count where owner[i] == label {
            pixels[i] = UInt8(min(1, max(0, foreground[i])) * 255)
            if foreground[i] <= 0.5 { continue }
            count += 1
            sumX += i % width
            if i / width < 6 { topPixels += 1 }
            if i / width >= height - 6 { bottomPixels += 1 }
        }
        if count == 0 { continue }
        let target = "\(out)/\(stem)_person\(label).png"
        let image = CIImage(
            bitmapData: Data(pixels), bytesPerRow: width, size: CGSize(width: width, height: height),
            format: .L8, colorSpace: CGColorSpace(name: CGColorSpace.linearGray)!)
        try context.writePNGRepresentation(
            of: image, to: URL(fileURLWithPath: target),
            format: .L8, colorSpace: CGColorSpace(name: CGColorSpace.linearGray)!)
        rows.append([
            "mask": target, "area": Double(count) / Double(owner.count),
            "top": topPixels >= 200, "bottom": bottomPixels >= 200,
            "x": Double(sumX) / Double(count) / Double(width), "face": faced.contains(label),
        ])
    }
    emit(["people": rows])
}

var arguments = Array(CommandLine.arguments.dropFirst())
switch arguments.first {
case "ocr":
    for path in arguments.dropFirst() { autoreleasepool { recognise(path) } }
case "faces":
    for path in arguments.dropFirst() { autoreleasepool { faces(path) } }
case "marks":
    for path in arguments.dropFirst() { autoreleasepool { marks(path) } }
case "mask" where arguments.count >= 2:
    let context = CIContext()
    let out = arguments[1]
    for path in arguments.dropFirst(2) {
        autoreleasepool {
            do { try mask(path, into: out, context: context) } catch { emit(["people": []]) }
        }
    }
default:
    FileHandle.standardError.write("usage: cover_vision ocr <img>... | faces|marks <img>... | mask <out_dir> <img>...\n".data(using: .utf8)!)
    exit(2)
}
