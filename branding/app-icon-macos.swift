import AppKit

let N: CGFloat = 1024
let cs = CGColorSpaceCreateDeviceRGB()
let ctx = CGContext(data: nil, width: Int(N), height: Int(N), bitsPerComponent: 8, bytesPerRow: 0,
                    space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
// Top-left origin.
ctx.translateBy(x: 0, y: N); ctx.scaleBy(x: 1, y: -1)
func c(_ hex: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(red: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255, blue: CGFloat(hex & 0xFF) / 255, alpha: a)
}
func rr(_ r: CGRect, _ rad: CGFloat) -> CGPath { CGPath(roundedRect: r, cornerWidth: rad, cornerHeight: rad, transform: nil) }

// 1. macOS squircle tile (824pt body on the 1024 grid) with a soft drop shadow.
let tile = CGRect(x: 100, y: 100, width: 824, height: 824)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 28, color: c(0x000000, 0.28))
ctx.addPath(rr(tile, 185)); ctx.setFillColor(c(0x3B6EF5)); ctx.fillPath()
ctx.restoreGState()
ctx.saveGState()
ctx.addPath(rr(tile, 185)); ctx.clip()
let bg = CGGradient(colorsSpace: cs, colors: [c(0x6A97FF), c(0x3B6EF5), c(0x2448C2)] as CFArray, locations: [0, 0.5, 1])!
ctx.drawLinearGradient(bg, start: CGPoint(x: 512, y: 100), end: CGPoint(x: 512, y: 924), options: [])
ctx.restoreGState()

// Striped clapper strip.
func strip(_ r: CGRect) {
    ctx.saveGState()
    ctx.addPath(rr(r, 16)); ctx.setFillColor(c(0xFFFFFF)); ctx.fillPath()
    ctx.addPath(rr(r, 16)); ctx.clip()
    ctx.setFillColor(c(0x1E3A8A))
    var x = r.minX - 40
    while x < r.maxX + 40 {
        let p = CGMutablePath()
        p.move(to: CGPoint(x: x, y: r.maxY)); p.addLine(to: CGPoint(x: x + 44, y: r.maxY))
        p.addLine(to: CGPoint(x: x + 44 + 50, y: r.minY)); p.addLine(to: CGPoint(x: x + 50, y: r.minY)); p.closeSubpath()
        ctx.addPath(p); ctx.fillPath()
        x += 96
    }
    ctx.restoreGState()
}

// 2. Clapperboard (artwork nudged to optical center).
ctx.translateBy(x: -38, y: -24)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: c(0x0B1F5C, 0.35))
ctx.addPath(rr(CGRect(x: 236, y: 420, width: 470, height: 330), 40)); ctx.setFillColor(c(0xFFFFFF)); ctx.fillPath()
ctx.restoreGState()
strip(CGRect(x: 236, y: 420, width: 470, height: 78))
// "Script" lines on the slate.
ctx.setFillColor(c(0xC7D6FB))
ctx.addPath(rr(CGRect(x: 282, y: 548, width: 250, height: 26), 13)); ctx.fillPath()
ctx.addPath(rr(CGRect(x: 282, y: 604, width: 170, height: 26), 13)); ctx.fillPath()
ctx.addPath(rr(CGRect(x: 282, y: 660, width: 210, height: 26), 13)); ctx.fillPath()
// Open clapper arm, hinged at the top-left.
ctx.saveGState()
ctx.translateBy(x: 244, y: 404)
ctx.rotate(by: -0.30)
ctx.setShadow(offset: CGSize(width: 0, height: -6), blur: 14, color: c(0x0B1F5C, 0.30))
strip(CGRect(x: -8, y: -78, width: 470, height: 78))
ctx.restoreGState()

// 3. Magnifier over the lower-right of the slate.
let center = CGPoint(x: 668, y: 660), R: CGFloat = 118
let d = 1 / CGFloat(2).squareRoot()
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: c(0x0B1F5C, 0.40))
ctx.setLineCap(.round); ctx.setLineWidth(58); ctx.setStrokeColor(c(0xFFFFFF))
ctx.move(to: CGPoint(x: center.x + (R + 20) * d, y: center.y + (R + 20) * d))
ctx.addLine(to: CGPoint(x: center.x + (R + 150) * d, y: center.y + (R + 150) * d)); ctx.strokePath()
ctx.addEllipse(in: CGRect(x: center.x - R, y: center.y - R, width: 2 * R, height: 2 * R))
ctx.setFillColor(c(0xE4EDFF)); ctx.fillPath()
ctx.restoreGState()
// Lens glass + ring.
ctx.saveGState()
ctx.addEllipse(in: CGRect(x: center.x - R, y: center.y - R, width: 2 * R, height: 2 * R)); ctx.clip()
let lens = CGGradient(colorsSpace: cs, colors: [c(0xFFFFFF), c(0xBFD2FF)] as CFArray, locations: [0, 1])!
ctx.drawLinearGradient(lens, start: CGPoint(x: center.x - R, y: center.y - R), end: CGPoint(x: center.x + R, y: center.y + R), options: [])
// Play triangle in the lens — "finding the cut".
let t = CGMutablePath()
t.move(to: CGPoint(x: center.x - 30, y: center.y - 46)); t.addLine(to: CGPoint(x: center.x + 50, y: center.y))
t.addLine(to: CGPoint(x: center.x - 30, y: center.y + 46)); t.closeSubpath()
ctx.addPath(t); ctx.setFillColor(c(0x3B6EF5)); ctx.fillPath()
ctx.restoreGState()
ctx.setLineWidth(34); ctx.setStrokeColor(c(0xFFFFFF))
ctx.addEllipse(in: CGRect(x: center.x - R, y: center.y - R, width: 2 * R, height: 2 * R)); ctx.strokePath()

let img = ctx.makeImage()!
let rep = NSBitmapImageRep(cgImage: img)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
