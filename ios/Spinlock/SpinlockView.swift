import UIKit

/**
 * Draws [App]'s page at about 30 FPS on the main thread, at the display's resolution and stretched
 * to fill it. Taps and other events queue up for the next frame, so the app's state has a single owner.
 */
final class SpinlockView: UIView {
    private enum Event {
        case tap(CGPoint)
        case action(String)
        case imported(Imported)
    }

    private let app: App
    private var events: [Event] = []
    private var link: CADisplayLink?
    private var area = CGRect.zero  // where the page lands in the view
    private let pageLayer = CALayer()

    init(_ app: App) {
        self.app = app
        super.init(frame: .zero)
        backgroundColor = UIColor(cgColor: cgColor(Page.INK))  // the margins take the page colour
        isMultipleTouchEnabled = false
        pageLayer.contentsGravity = .resize
        // The page is drawn at the display's resolution, so the layer shows it pixel for pixel.
        pageLayer.magnificationFilter = .linear
        pageLayer.minificationFilter = .linear
        layer.addSublayer(pageLayer)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /** Queues a named action ("escape", "background", "permissions") for the next frame. */
    func send(_ action: String) { events.append(.action(action)) }

    /** Queues a picked workout file for the next frame. */
    func send(_ file: Imported) { events.append(.imported(file)) }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let touch = touches.first else { return }
        let point = touch.location(in: self)
        let a = area
        if a.width > 0 && a.contains(point) {
            events.append(.tap(CGPoint(x: (point.x - a.minX) * CGFloat(Page.W) / a.width,
                                       y: (point.y - a.minY) * CGFloat(Page.H) / a.height)))
        }
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if window != nil { start() } else { stop() }
    }

    /** Starts the 30 FPS frame clock. */
    func start() {
        guard link == nil else { return }
        let link = CADisplayLink(target: Ticker(self), selector: #selector(Ticker.tick))
        link.preferredFramesPerSecond = 30
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    /** Stops the frame clock, so the app can be closed safely afterwards. */
    func stop() {
        link?.invalidate()
        link = nil
    }

    override func safeAreaInsetsDidChange() {
        super.safeAreaInsetsDidChange()
        setNeedsLayout()
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        // The page fills the screen, stretched across; letters and sprites keep their shape (Page.squeeze).
        // Only the sides clear the camera cut-out; the home indicator hides itself.
        var room = bounds.inset(by: UIEdgeInsets(top: 0, left: safeAreaInsets.left, bottom: 0, right: safeAreaInsets.right))
        // A screen squarer than the page (an iPad) would squeeze the layout across until text overflows
        // its boxes, so there the whole page shows unstretched, centred, with bands above and below.
        let tallest = room.width * CGFloat(Page.H) / CGFloat(Page.W)
        if room.height > tallest {
            room = CGRect(x: room.minX, y: (room.midY - tallest / 2).rounded(.down), width: room.width, height: tallest.rounded(.down))
        }
        area = room
        // Draw at the display's resolution rather than enlarging a 960 x 600 bitmap unevenly.
        let scale = window?.screen.scale ?? UIScreen.main.scale
        app.page.resize(Int((area.width * scale).rounded()), Int((area.height * scale).rounded()))
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        pageLayer.frame = area
        CATransaction.commit()
    }

    private func handle(_ event: Event) {
        switch event {
        case .tap(let point):
            if let name = app.page.hit(point.x, point.y) { app.screen.action(name) }
        case .action(let name):
            if name == "background" { app.background() } else { app.screen.action(name) }
        case .imported(let file):
            app.imported(file)
        }
    }

    /** One frame: handle queued events, draw the screen and show the page. */
    fileprivate func step() {
        let now = nanoTime()
        while !events.isEmpty { handle(events.removeFirst()) }
        // Screens catch their own failures and show "Something went wrong" (App.wentWrong).
        app.screen.draw(now)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        pageLayer.contents = app.page.image()
        CATransaction.commit()
    }
}

/** The display link's target. It holds the view weakly, so the link does not keep the view alive. */
private final class Ticker: NSObject {
    weak var view: SpinlockView?

    init(_ view: SpinlockView) { self.view = view }

    @objc func tick() { view?.step() }
}
