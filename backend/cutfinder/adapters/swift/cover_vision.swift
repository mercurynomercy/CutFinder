// Vision helper for the cover generator.
//   cover_vision ocr <img>...             one JSON line per image: {"t": [[text, y, height], ...]}
//   cover_vision mask <out_dir> <img>...  one JSON line per image: {"mask", "area", "top", "bottom"} or {}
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

/// Foreground instances at least a quarter the size of the largest one.
func mask(_ path: String, into out: String, context: CIContext) throws {
    let url = URL(fileURLWithPath: path)
    let handler = VNImageRequestHandler(url: url)
    let request = VNGenerateForegroundInstanceMaskRequest()
    try handler.perform([request])
    guard let result = request.results?.first else { return emit([:]) }

    // Pixel count, plus whether the mask touches the top / bottom rows.
    func measure(_ buffer: CVPixelBuffer) -> (count: Int, top: Bool, bottom: Bool, total: Int) {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
        let stride = CVPixelBufferGetBytesPerRow(buffer)
        let base = CVPixelBufferGetBaseAddress(buffer)!
        var count = 0, topPixels = 0, bottomPixels = 0
        for y in 0..<height {
            let row = base.advanced(by: y * stride).assumingMemoryBound(to: Float32.self)
            for x in 0..<width where row[x] > 0.5 {
                count += 1
                if y < 6 { topPixels += 1 }
                if y >= height - 6 { bottomPixels += 1 }
            }
        }
        return (count, topPixels >= 200, bottomPixels >= 200, width * height)
    }

    var areas: [(Int, Int)] = []
    for instance in result.allInstances {
        let buffer = try result.generateScaledMaskForImage(forInstances: IndexSet(integer: instance), from: handler)
        areas.append((instance, measure(buffer).count))
    }
    guard let largest = areas.map({ $0.1 }).max() else { return emit([:]) }
    let keep = IndexSet(areas.filter { $0.1 * 4 >= largest }.map { $0.0 })
    let buffer = try result.generateScaledMaskForImage(forInstances: keep, from: handler)
    let stats = measure(buffer)
    let target = "\(out)/\(url.deletingPathExtension().lastPathComponent)_mask.png"
    try context.writePNGRepresentation(
        of: CIImage(cvPixelBuffer: buffer), to: URL(fileURLWithPath: target),
        format: .L8, colorSpace: CGColorSpace(name: CGColorSpace.linearGray)!)
    emit(["mask": target, "area": Double(stats.count) / Double(stats.total), "top": stats.top, "bottom": stats.bottom])
}

var arguments = Array(CommandLine.arguments.dropFirst())
switch arguments.first {
case "ocr":
    for path in arguments.dropFirst() { autoreleasepool { recognise(path) } }
case "mask" where arguments.count >= 2:
    let context = CIContext()
    let out = arguments[1]
    for path in arguments.dropFirst(2) {
        autoreleasepool {
            do { try mask(path, into: out, context: context) } catch { emit([:]) }
        }
    }
default:
    FileHandle.standardError.write("usage: cover_vision ocr <img>... | mask <out_dir> <img>...\n".data(using: .utf8)!)
    exit(2)
}
