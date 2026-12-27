// Run controls that stay beside the iPhone Mirroring window. While the run is held
// the Mac is free for other work, so they show only with that window or Mash in front.
//
//   mash-mirror-helper panel [--shortcut LABEL]
//
// stdin:  one JSON object per change, {"state": …, "completed": n}
// stdout: "pause" or "stop" for each click, "away" when mirroring ends and "back"
//         when the phone shows a landscape picture again.
// Closing stdin ends the panel.
import AppKit

private let panelSize = CGSize(width: 384, height: 64)
private let gap: CGFloat = 8

/// Global coordinates here have their origin at the top left, like window lists.
/// Prefer a side that hides neither the game nor its touch targets.
func panelOrigin(beside phone: CGRect, within screen: CGRect) -> CGPoint {
    let centered = min(max(phone.midX - panelSize.width / 2, screen.minX), screen.maxX - panelSize.width)
    let middle = min(max(phone.midY - panelSize.height / 2, screen.minY), screen.maxY - panelSize.height)
    for origin in [
        CGPoint(x: centered, y: phone.maxY + gap),
        CGPoint(x: centered, y: phone.minY - gap - panelSize.height),
        CGPoint(x: phone.maxX + gap, y: middle),
        CGPoint(x: phone.minX - gap - panelSize.width, y: middle),
    ] where screen.contains(CGRect(origin: origin, size: panelSize)) {
        return origin
    }
    // The phone fills the screen. Its top strip is the window toolbar, not the game.
    return CGPoint(x: centered, y: max(screen.minY, phone.minY + 38 - panelSize.height))
}

/// Mash starts this process, so it is the parent.
func panelIsWanted(state: String, front: pid_t?, phone: pid_t, mash: pid_t = getppid()) -> Bool {
    guard state == "paused" || state == "checking" else { return true }
    return front == phone || front == mash
}

private final class PanelButton: NSView {
    private let label = NSTextField(labelWithString: "")
    private let action: () -> Void
    var color: NSColor { didSet { needsDisplay = true } }
    var enabled = true { didSet { alphaValue = enabled ? 1 : 0.55 } }

    init(_ frame: CGRect, color: NSColor, action: @escaping () -> Void) {
        self.color = color
        self.action = action
        super.init(frame: frame)
        label.textColor = .white
        label.alignment = .center
        addSubview(label)
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
    }

    required init?(coder: NSCoder) { nil }

    func show(_ title: String, _ hint: String? = nil) {
        let text = NSMutableAttributedString(
            string: title, attributes: [.font: NSFont.systemFont(ofSize: 17, weight: .semibold)])
        if let hint {
            text.append(NSAttributedString(
                string: "  \(hint)", attributes: [.font: NSFont.systemFont(ofSize: 13, weight: .medium)]))
        }
        text.addAttribute(.foregroundColor, value: NSColor.white, range: NSRange(location: 0, length: text.length))
        label.attributedStringValue = text
        label.sizeToFit()
        label.setFrameOrigin(CGPoint(x: (bounds.width - label.frame.width) / 2,
                                     y: (bounds.height - label.frame.height) / 2))
        setAccessibilityLabel(title)
    }

    override func draw(_ dirtyRect: NSRect) {
        color.setFill()
        NSBezierPath(roundedRect: bounds, xRadius: 10, yRadius: 10).fill()
    }

    override func hitTest(_ point: NSPoint) -> NSView? { frame.contains(point) ? self : nil }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    // Act on the press: a gesture can move the cursor before the release.
    override func mouseDown(with event: NSEvent) { if enabled { action() } }
    override func accessibilityPerformPress() -> Bool {
        if enabled { action() }
        return enabled
    }
}

private final class RunPanel {
    private let shortcut = option("--shortcut")
    private let title = NSTextField(labelWithString: "自动刷本中")
    private let detail = NSTextField(labelWithString: "")
    private let panel: NSPanel
    private var pause: PanelButton!
    private var stop: PanelButton!
    private var shown = ("running", 0)
    private var away = false
    private var missed = 0
    private var portrait = false

    init() {
        panel = NSPanel(contentRect: CGRect(origin: .zero, size: panelSize),
                        styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.title = "Mash 刷本控制"

        let content = NSView(frame: CGRect(origin: .zero, size: panelSize))
        content.wantsLayer = true
        content.layer?.backgroundColor = NSColor(white: 0.11, alpha: 0.96).cgColor
        content.layer?.cornerRadius = 16
        content.layer?.borderWidth = 1
        content.layer?.borderColor = NSColor(white: 1, alpha: 0.18).cgColor
        title.font = .systemFont(ofSize: 14, weight: .semibold)
        title.textColor = .white
        title.frame = CGRect(x: 16, y: 33, width: 116, height: 19)
        detail.font = .systemFont(ofSize: 12)
        detail.textColor = NSColor(white: 1, alpha: 0.7)
        detail.frame = CGRect(x: 16, y: 14, width: 116, height: 16)
        pause = PanelButton(CGRect(x: 134, y: 10, width: 158, height: 44), color: .systemBlue) { print("pause") }
        stop = PanelButton(CGRect(x: 300, y: 10, width: 74, height: 44), color: .systemRed) { print("stop") }
        stop.show("停止")
        for view in [title, detail, pause!, stop!] { content.addSubview(view) }
        panel.contentView = content
        update("running", 0)
    }

    func update(_ state: String, _ completed: Int) {
        shown = (state, completed)
        detail.stringValue = "已完成 \(completed) 轮"
        pause.enabled = state == "running" || state == "paused"
        stop.enabled = state != "stopping"
        pause.color = state == "paused" ? .systemGreen : .systemBlue
        switch state {
        case "paused":
            title.stringValue = "已暂停"
            pause.show("▶ 继续", shortcut)
        case "pausing":
            title.stringValue = "自动刷本中"
            pause.show("正在暂停…")
        case "checking":
            title.stringValue = "编队检查未通过"
            pause.show("请到 Mash 处理")
        case "stopping":
            title.stringValue = "正在停止…"
            pause.show("❙❙ 暂停", shortcut)
        default:
            title.stringValue = "自动刷本中"
            pause.show("❙❙ 暂停", shortcut)
        }
        if away && state != "stopping" {
            title.stringValue = portrait ? "iPhone 已连接" : "iPhone 已断开"
            pause.enabled = false
            pause.color = .systemOrange
            pause.show(portrait ? "请打开 FGO" : "等待重新连接")
        }
    }

    private func watch(_ phone: Target) {
        let view = PhoneView.read(phone)
        let ready = view == .landscape
        missed = ready ? 0 : missed + 1
        let nowAway = away ? !ready : missed >= 3 // Ignore a single odd reading.
        let nowPortrait = view == .portrait
        guard nowAway != away || nowPortrait != portrait else { return }
        if nowAway != away { print(nowAway ? "away" : "back") }
        (away, portrait) = (nowAway, nowPortrait)
        update(shown.0, shown.1)
    }

    func follow() {
        guard let target = findTarget(), let primary = NSScreen.screens.first else {
            return panel.orderOut(nil)
        }
        watch(target) // Also while hidden: the phone can leave at any time.
        let front = NSWorkspace.shared.frontmostApplication?.processIdentifier
        guard panelIsWanted(state: shown.0, front: front, phone: target.pid) else {
            return panel.orderOut(nil)
        }
        let phone = target.frame
        let flip = { (rect: CGRect) in
            CGRect(x: rect.minX, y: primary.frame.maxY - rect.maxY, width: rect.width, height: rect.height)
        }
        let screens = NSScreen.screens.map { flip($0.visibleFrame) }
        let overlap = { (screen: CGRect) -> CGFloat in
            let shared = screen.intersection(phone)
            return shared.isNull ? 0 : shared.width * shared.height
        }
        guard let screen = screens.max(by: { overlap($0) < overlap($1) }) else { return }
        let frame = flip(CGRect(origin: panelOrigin(beside: phone, within: screen), size: panelSize))
        if panel.frame != frame { panel.setFrame(frame, display: true) }
        if !panel.isVisible { panel.orderFrontRegardless() }
    }
}

func showPanel() {
    setvbuf(stdout, nil, _IOLBF, 0)
    signal(SIGPIPE, SIG_IGN)
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    let panel = RunPanel()
    panel.follow()
    let timer = Timer(timeInterval: 0.2, repeats: true) { _ in panel.follow() }
    RunLoop.main.add(timer, forMode: .common)
    Thread.detachNewThread {
        while let line = readLine() {
            guard let value = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
                  let state = value["state"] as? String
            else { continue }
            let completed = value["completed"] as? Int ?? 0
            DispatchQueue.main.async { panel.update(state, completed) }
        }
        exit(0)
    }
    app.run()
}
