// Draws Waterline's app icon (1024x1024 PNG): the page's lime wave mesh on its dark ground, with one
// brighter line across it, the waterline. Usage: swift mac/icon.swift OUT.png  (mac/install.sh runs it)
import AppKit

let size = 1024
let out = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "icon.png"
let cs = CGColorSpace(name: CGColorSpace.sRGB)!
let ctx = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0, space: cs,
                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
func rgb(_ r: Int, _ g: Int, _ b: Int, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat(r) / 255, green: CGFloat(g) / 255, blue: CGFloat(b) / 255, alpha: a)
}

// macOS icon grid: an 824-point rounded square centred on the 1024 canvas
let body = CGRect(x: 100, y: 100, width: 824, height: 824)
let shape = CGPath(roundedRect: body, cornerWidth: 186, cornerHeight: 186, transform: nil)

// soft drop shadow under the tile
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 28, color: rgb(0, 0, 0, 0.45))
ctx.addPath(shape)
ctx.setFillColor(rgb(10, 17, 20))
ctx.fillPath()
ctx.restoreGState()

ctx.saveGState()
ctx.addPath(shape)
ctx.clip()
// ground: --bg-2 at the top to --bg at the bottom
let ground = CGGradient(colorsSpace: cs, colors: [rgb(17, 29, 34), rgb(10, 17, 20)] as CFArray, locations: [0, 1])!
ctx.drawLinearGradient(ground, start: CGPoint(x: 512, y: 924), end: CGPoint(x: 512, y: 100), options: [])

// the mesh: rows of a rolling surface seen from above the front edge (y grows upward in CoreGraphics)
let cols = 26, rows = 13
func height(_ x: Double, _ z: Double) -> Double {
    0.11 * sin(3.1 * x + 2.4 * z) + 0.05 * cos(5.3 * z - 1.7 * x) + 0.03 * sin(7.0 * x - 3.0 * z)
}
func project(_ x: Double, _ z: Double) -> CGPoint {
    // z: 0 far .. 1 near. Near rows are wider, lower and taller in relief.
    let spread = 0.42 + 0.78 * z
    let sx = 512 + x * 470 * spread
    let baseY = 700 - pow(z, 1.1) * 540
    let sy = baseY + height(x, z) * (120 + 260 * z)
    return CGPoint(x: sx, y: sy)
}
var grid: [[CGPoint]] = []
for r in 0..<rows {
    let z = Double(r) / Double(rows - 1)
    grid.append((0..<cols).map { c in project(-1.25 + 2.5 * Double(c) / Double(cols - 1), z) })
}
ctx.setLineCap(.round)
ctx.setLineJoin(.round)
// lines across the depth (columns), faint
for c in 0..<cols {
    ctx.beginPath()
    for r in 0..<rows { r == 0 ? ctx.move(to: grid[r][c]) : ctx.addLine(to: grid[r][c]) }
    ctx.setStrokeColor(rgb(214, 240, 140, 0.10))
    ctx.setLineWidth(2)
    ctx.strokePath()
}
// rows, brighter toward the front
for r in 0..<rows {
    let z = Double(r) / Double(rows - 1)
    ctx.beginPath()
    for c in 0..<cols { c == 0 ? ctx.move(to: grid[r][c]) : ctx.addLine(to: grid[r][c]) }
    ctx.setStrokeColor(rgb(214, 240, 140, CGFloat(0.16 + 0.42 * z)))
    ctx.setLineWidth(CGFloat(1.6 + 2.4 * z))
    ctx.strokePath()
}
// dots at the crossings
for r in 0..<rows {
    let z = Double(r) / Double(rows - 1)
    let rad = CGFloat(2.2 + 5.2 * z)
    ctx.setFillColor(rgb(214, 240, 140, CGFloat(0.30 + 0.62 * z)))
    for p in grid[r] { ctx.fillEllipse(in: CGRect(x: p.x - rad, y: p.y - rad, width: rad * 2, height: rad * 2)) }
}
// the waterline: one level line across the tile, the brightest thing in it
let wy: CGFloat = 700
ctx.setShadow(offset: .zero, blur: 18, color: rgb(228, 251, 126, 0.55))
ctx.setStrokeColor(rgb(228, 251, 126))
ctx.setLineWidth(9)
ctx.beginPath()
ctx.move(to: CGPoint(x: 150, y: wy))
ctx.addLine(to: CGPoint(x: 874, y: wy))
ctx.strokePath()
ctx.restoreGState()

// a hairline edge so the tile holds its shape on a dark Dock
ctx.addPath(shape)
ctx.setStrokeColor(rgb(214, 240, 140, 0.16))
ctx.setLineWidth(3)
ctx.strokePath()

let img = ctx.makeImage()!
let rep = NSBitmapImageRep(cgImage: img)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
print("icon written: \(out)")
