import UIKit

/** The colour [argb] (0xAARRGGBB) as a CGColor. */
func cgColor(_ argb: UInt32) -> CGColor {
    CGColor(srgbRed: CGFloat((argb >> 16) & 0xff) / 255, green: CGFloat((argb >> 8) & 0xff) / 255,
            blue: CGFloat(argb & 0xff) / 255, alpha: CGFloat((argb >> 24) & 0xff) / 255)
}

/// A bitmap in 0xAARRGGBB pixels that draws as a CGImage (Android's Bitmap).
final class Bitmap {
    let width: Int, height: Int
    var pixels: [UInt32]

    init(_ width: Int, _ height: Int, fill: UInt32 = 0) {
        self.width = width
        self.height = height
        pixels = [UInt32](repeating: fill, count: width * height)
    }

    func set(_ x: Int, _ y: Int, _ color: UInt32) {
        if x >= 0 && y >= 0 && x < width && y < height { pixels[y * width + x] = color }
    }

    /// The pixels as an image, nearest-neighbour scaled by [scale].
    func image(scale: Int = 1) -> CGImage? {
        var src = pixels
        var w = width, h = height
        if scale > 1 {
            w = width * scale; h = height * scale
            src = [UInt32](repeating: 0, count: w * h)
            for y in 0..<h { for x in 0..<w { src[y * w + x] = pixels[(y / scale) * width + x / scale] } }
        }
        let data = src.withUnsafeBytes { Data($0) }
        guard let provider = CGDataProvider(data: data as CFData) else { return nil }
        // 0xAARRGGBB little-endian words are BGRA bytes: 32-bit little-endian with alpha first.
        let info = CGBitmapInfo(rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        return CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: w * 4,
                       space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: info, provider: provider,
                       decode: nil, shouldInterpolate: false, intent: .defaultIntent)
    }
}

/**
 * The desktop GUI's 960 x 600 page (`spinlock/gui.py`): its colours, aliased text, flat buttons with
 * a one-pixel border, the slanted-stripe header and the course profile. Screens draw here in page
 * coordinates (origin top left); the view scales the page to the display with hard pixel edges.
 */
final class Page {
    static let W = 960
    static let H = 600
    static let INK: UInt32 = 0xff12231f
    static let DECK: UInt32 = 0xff1d322c
    static let LINE: UInt32 = 0xff3c5147
    static let PAPER: UInt32 = 0xfff6f0d6
    static let MUTED: UInt32 = 0xffbbcbba
    static let ORANGE: UInt32 = 0xffffa064
    static let MINT: UInt32 = 0xffb4dc9a

    private(set) var canvas: CGContext
    /// Display pixels per page unit, across and down; the view stretches the page to fill the screen.
    private(set) var scaleX: CGFloat = 1
    private(set) var scaleY: CGFloat = 1
    var buttons: [(String, CGRect)] = []
    private var graphKey: String?
    private var graph: CGImage?
    private var graphSize = (0, 0)
    private var fonts: [Int: UIFont] = [:]

    init() { canvas = Page.context(Page.W, Page.H, 1, 1) }

    /// How much narrower text and sprites draw so they keep their shape on a page stretched across.
    var squeeze: CGFloat { scaleY / scaleX }

    /// Draws later frames at [width] x [height] display pixels, the page stretched to fill them.
    func resize(_ width: Int, _ height: Int) {
        guard width > 0, height > 0, width != canvas.width || height != canvas.height else { return }
        scaleX = CGFloat(width) / CGFloat(Page.W)
        scaleY = CGFloat(height) / CGFloat(Page.H)
        canvas = Page.context(width, height, scaleX, scaleY)
    }

    private static func context(_ width: Int, _ height: Int, _ sx: CGFloat, _ sy: CGFloat) -> CGContext {
        let info = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        let canvas = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                               space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: info)!
        // Page coordinates: origin top left, y down, as on Android and in pygame.
        canvas.translateBy(x: 0, y: CGFloat(height))
        canvas.scaleBy(x: sx, y: -sy)
        canvas.setShouldAntialias(false)  // hard pixel edges, like SDL; text alone is smoothed
        canvas.interpolationQuality = .none
        return canvas
    }

    /// The page as an image for the view.
    func image() -> CGImage? { canvas.makeImage() }

    /// [r] in page coordinates as a pixel rectangle of [image].
    func pixels(_ r: CGRect) -> CGRect {
        CGRect(x: r.minX * scaleX, y: r.minY * scaleY, width: r.width * scaleX, height: r.height * scaleY).integral
    }

    private func font(_ size: Int) -> UIFont {
        if let f = fonts[size] { return f }
        // pygame's default font at [size] is about 0.69 of it in pixels.
        let f = UIFont.systemFont(ofSize: CGFloat(size) * 0.69, weight: .bold)
        fonts[size] = f
        return f
    }

    private func attributes(_ size: Int, _ color: UInt32) -> [NSAttributedString.Key: Any] {
        [.font: font(size), .foregroundColor: UIColor(cgColor: cgColor(color))]
    }

    /// Draws [value] with its line top at [y]; returns its width.
    @discardableResult
    func text(_ value: String, _ x: CGFloat, _ y: CGFloat, _ size: Int = 15, _ color: UInt32 = Page.PAPER, right: Bool = false) -> CGFloat {
        let attrs = attributes(size, color)
        let s = value as NSString
        let width = s.size(withAttributes: attrs).width * squeeze
        let f = font(size)
        // Android draws at the baseline y + size * 0.62; UIKit draws from the line's top (baseline - ascender).
        let top = y + CGFloat(size) * 0.62 - f.ascender
        canvas.saveGState()
        canvas.translateBy(x: right ? x - width : x, y: 0)
        canvas.scaleBy(x: squeeze, y: 1)  // undo the page's stretch so letters keep their shape
        canvas.setShouldAntialias(scaleY > 1)  // smooth text when the page is drawn at display resolution
        UIGraphicsPushContext(canvas)
        s.draw(at: CGPoint(x: 0, y: top), withAttributes: attrs)
        UIGraphicsPopContext()
        canvas.restoreGState()
        return width
    }

    func textWidth(_ value: String, _ size: Int) -> CGFloat {
        (value as NSString).size(withAttributes: attributes(size, Page.PAPER)).width * squeeze
    }

    func rect(_ x: Int, _ y: Int, _ w: Int, _ h: Int, _ color: UInt32) {
        canvas.setFillColor(cgColor(color))
        canvas.fill(CGRect(x: x, y: y, width: w, height: h))
    }

    private func outline(_ r: CGRect, _ color: UInt32) {
        canvas.setStrokeColor(cgColor(color))
        canvas.setLineWidth(1)
        canvas.stroke(r.insetBy(dx: 0.5, dy: 0.5))
    }

    func line(_ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int, _ color: UInt32, width: Int = 1) {
        canvas.setStrokeColor(cgColor(color))
        canvas.setLineWidth(CGFloat(width))
        canvas.setLineCap(.butt)
        canvas.beginPath()
        canvas.move(to: CGPoint(x: CGFloat(x0) + 0.5, y: CGFloat(y0) + 0.5))
        canvas.addLine(to: CGPoint(x: CGFloat(x1) + 0.5, y: CGFloat(y1) + 0.5))
        canvas.strokePath()
    }

    func button(_ name: String, _ x: Int, _ y: Int, _ w: Int, _ h: Int, _ title: String,
                primary: Bool = false, size: Int = 21, center: Bool = false) {
        let r = CGRect(x: x, y: y, width: w, height: h)
        buttons.append((name, r))
        rect(x, y, w, h, primary ? Page.ORANGE : Page.DECK)
        outline(r, primary ? Page.ORANGE : Page.LINE)
        canvas.saveGState()
        canvas.clip(to: CGRect(x: x + 4, y: y, width: w - 8, height: h))
        let left = center ? r.midX - textWidth(title, size) / 2 : CGFloat(x + 10)
        text(title, left, r.midY - CGFloat(size) * 0.38, size, primary ? Page.INK : Page.PAPER)
        canvas.restoreGState()
    }

    /// A square settings button with a pixel cog.
    func gear(_ name: String, _ x: Int, _ y: Int, _ w: Int, _ h: Int) {
        button(name, x, y, w, h, "")
        let cx = x + w / 2
        let cy = y + h / 2
        for (dx, dy) in [(0, -1), (1, 0), (0, 1), (-1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1)] {
            let size = dx != 0 && dy != 0 ? 4 : 5
            rect(cx + dx * 8 - size / 2, cy + dy * 8 - size / 2, size, size, Page.PAPER)
        }
        canvas.setFillColor(cgColor(Page.PAPER))
        canvas.fillEllipse(in: CGRect(x: CGFloat(cx) + 0.5 - 7, y: CGFloat(cy) + 0.5 - 7, width: 14, height: 14))
        canvas.setFillColor(cgColor(Page.DECK))
        canvas.fillEllipse(in: CGRect(x: CGFloat(cx) + 0.5 - 3, y: CGFloat(cy) + 0.5 - 3, width: 6, height: 6))
    }

    func header(_ mode: String, _ course: String = "") {
        buttons.removeAll()
        rect(0, 0, Page.W, Page.H, Page.INK)
        canvas.setFillColor(cgColor(Page.ORANGE))
        for x in [14, 22, 30] {
            let x = CGFloat(x)
            canvas.beginPath()
            canvas.move(to: CGPoint(x: x, y: 24))
            canvas.addLine(to: CGPoint(x: x + 6, y: 11))
            canvas.addLine(to: CGPoint(x: x + 10, y: 11))
            canvas.addLine(to: CGPoint(x: x + 4, y: 24))
            canvas.closePath()
            canvas.fillPath()
        }
        text("SPINLOCK", 49, 6, 31)
        if !course.isEmpty {
            line(188, 8, 188, 28, Page.LINE)
            text(course, 201, 10, 21)
        }
        text(mode, CGFloat(Page.W) - 17, 10, 20, Page.MINT, right: true)
    }

    /// The course silhouette from [elevations], cached by [key]; only its position marker moves.
    func profile(_ key: String, _ elevations: [Double], _ fraction: Double, _ x: Int, _ y: Int, _ width: Int = 207, _ height: Int = 28) {
        if graphKey != key || graphSize != (width, height) || graph == nil {
            let g = Bitmap(width, height, fill: Page.INK)
            let low = elevations.min() ?? 0
            let high = elevations.max() ?? 0
            for i in 0..<width {
                let h = elevations[(i * (elevations.count - 1)) / max(1, width - 1)]
                let top = height - 2 - Int(((h - low) * Double(height - 4) / max(high - low, 1.0)).rounded())
                for py in max(0, top)..<height { g.set(i, py, Page.LINE) }
                g.set(i, min(max(top, 0), height - 1), Page.MINT)
            }
            graph = g.image()
            graphKey = key
            graphSize = (width, height)
        }
        if let graph { draw(graph, CGRect(x: x, y: y, width: width, height: height)) }
        let mark = x + Int((fraction * Double(width - 1)).rounded())
        rect(mark - 1, y, 2, height, Page.ORANGE)
    }

    /// Draws [image] upright into [r] (page coordinates), nearest-neighbour.
    func draw(_ image: CGImage, _ r: CGRect) {
        canvas.saveGState()
        // Undo the page's y flip for this image so it is not drawn upside down.
        canvas.translateBy(x: 0, y: r.minY + r.maxY)
        canvas.scaleBy(x: 1, y: -1)
        canvas.draw(image, in: r)
        canvas.restoreGState()
    }

    /// Wraps [value] in 25-size text across the page from [x], as `gui.text_block` does.
    func textBlock(_ value: String, _ x: Int, _ y0: Int) {
        var y = CGFloat(y0)
        var line = ""
        let room = CGFloat(Page.W - 2 * x)
        for raw in value.split(separator: " ").map(String.init) where !raw.isEmpty {
            var word = raw
            if textWidth("\(line) \(word)", 25) > room {
                text(line, CGFloat(x), y, 25)
                y += 27
                line = ""
            }
            while textWidth(word, 25) > room {
                text(String(word.prefix(50)), CGFloat(x), y, 25)
                y += 27
                word = String(word.dropFirst(50))
            }
            line = "\(line) \(word)".trimmingCharacters(in: .whitespaces)
        }
        text(line, CGFloat(x), y, 25)
    }

    func hit(_ x: CGFloat, _ y: CGFloat) -> String? {
        let p = CGPoint(x: Int(x), y: Int(y))
        return buttons.last { $0.1.contains(p) }?.0
    }
}

/// `gui.rider_sprite`: the rear-view rider at the GUI's pixel pitch, feet half a crank turn apart.
enum Rider {
    private static var cache: [Int: CGImage] = [:]

    static func sprite(_ phase: Int, _ blink: Bool) -> CGImage {
        let key = phase * 2 + (blink ? 1 : 0)
        if let s = cache[key] { return s }
        let s = draw(phase, blink)
        cache[key] = s
        return s
    }

    private static func c(_ hex: String) -> UInt32 { 0xff000000 | UInt32(hex.dropFirst(), radix: 16)! }

    private static func draw(_ phase: Int, _ blink: Bool) -> CGImage {
        let b = Bitmap(25, 32)
        let tire = c("#17232a"), bib = c("#283545"), seam = c("#465263")
        let skin = c("#bf8264"), light = c("#f0bf94"), shoe = c("#efe8d6")

        func rect(_ x: Int, _ y: Int, _ w: Int, _ h: Int, _ color: UInt32) {
            for px in x..<(x + w) { for py in y..<(y + h) { b.set(px, py, color) } }
        }

        // pygame's thick line: a run of [width] pixels across the line's minor axis at every step.
        func line(_ x0: Int, _ y0: Int, _ x1: Int, _ y1: Int, _ color: UInt32, _ width: Int = 1) {
            let steep = abs(y1 - y0) >= abs(x1 - x0)
            let n = max(abs(x1 - x0), abs(y1 - y0))
            for i in 0...n {
                let x = n == 0 ? x0 : x0 + Int((Double(x1 - x0) * Double(i) / Double(n)).rounded())
                let y = n == 0 ? y0 : y0 + Int((Double(y1 - y0) * Double(i) / Double(n)).rounded())
                for k in 0..<width {
                    let o = k - width / 2
                    if steep { rect(x + o, y, 1, 1, color) } else { rect(x, y + o, 1, 1, color) }
                }
            }
        }

        // Filled ellipse in the box (Android's drawOval without anti-aliasing): pixel centres inside.
        func oval(_ x0: Double, _ y0: Double, _ x1: Double, _ y1: Double, _ color: UInt32, blend: Bool = false) {
            let cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, rx = (x1 - x0) / 2, ry = (y1 - y0) / 2
            for py in Int(y0)..<Int(y1.rounded(.up)) {
                for px in Int(x0)..<Int(x1.rounded(.up)) {
                    let dx = (Double(px) + 0.5 - cx) / rx, dy = (Double(py) + 0.5 - cy) / ry
                    if dx * dx + dy * dy <= 1 { b.set(px, py, color) }
                }
            }
        }

        // Shadow: argb(100, 12, 20, 20), premultiplied for the image.
        let a: UInt32 = 100
        oval(3, 28, 23, 31, a << 24 | (12 * a / 255) << 16 | (20 * a / 255) << 8 | (20 * a / 255))
        oval(10, 17, 15, 30, tire)
        line(12, 23, 12, 28, c("#849198"))
        let left = [0, -2, -4, -2][phase]
        let right = [-4, -2, 0, -2][phase]
        func floorDiv(_ a: Int, _ b: Int) -> Int { Int((Double(a) / Double(b)).rounded(.down)) }
        for (side, offset) in [(-1, left), (1, right)] {
            let x = 12 + side * 4
            line(12, 20, x, 25 + offset, seam, 2)
            line(12 + side * 3, 15, x, 20 + floorDiv(offset, 2), bib, 4)
            line(x, 20 + floorDiv(offset, 2), x, 24 + offset, skin, 3)
            line(x - 1, 21 + floorDiv(offset, 2), x - 1, 23 + offset, light)
            rect(x - 1, 24 + offset, 4, 2, shoe)
        }
        rect(8, 17, 9, 2, tire)
        rect(11, 19, 3, 1, blink ? c("#ed5143") : c("#872f32"))
        // Left-lit helmet, jersey pockets and bent elbows, in the TUI rider's colours.
        let colors: [Character: UInt32] = [
            "w": c("#fff3db"), "h": c("#cbd3cf"), "v": c("#788489"), "n": skin,
            "a": light, "o": c("#ed792d"), "s": c("#ba4d25"), "y": c("#ffac58"),
            "b": bib, "d": tire, "g": seam,
        ]
        let body = [
            ".......wwwh......", "......wwvwhh.....", "......whvwhv.....",
            ".......hnnv......", "......yanaso.....", "....yyoooooss....",
            "...yyyooooooss...", "..ayyoowwwwooso..", "..aaoyyyyyyossn..",
            ".aannooooooosnna.", ".an.oyyyyyoss.na.", ".nd.oyooyooss.dn.",
            "..d..sssssss..d..", ".....gbbbbbs.....", ".....gbbbbbb.....",
            "......bbdbb......",
        ]
        for (y, row) in body.enumerated() {
            for (x, pixel) in row.enumerated() where pixel != "." {
                b.set(x + 4, y + 1, colors[pixel]!)
            }
        }
        return b.image(scale: 3)!
    }
}
