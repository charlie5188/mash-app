// Captures the iPhone Mirroring window and turns gestures into mouse events.
//
//   mash-mirror-helper status            one JSON line, never prompts
//   mash-mirror-helper serve [--control] frames on stdout, commands on stdin
//   mash-mirror-helper panel             run controls beside the window, see panel.swift
//
// Gestures move the real cursor. iPhone Mirroring ignores events that are posted
// to its process, with or without the window in front (macOS 27.3.1).
//
// stdout packets in serve mode: type byte, little-endian u32 length, payload.
//   'F'  u32 width, u32 height, tightly packed BGRA pixels
//   'J'  JSON: ready, alive, gesture or error
import AppKit
import ApplicationServices
import CoreMedia
import CoreVideo
import ScreenCaptureKit

struct Failure: Error { let message: String }

struct Target {
    let id: CGWindowID
    let pid: pid_t
    let frame: CGRect
}

let arguments = Array(CommandLine.arguments.dropFirst())

func option(_ name: String) -> String? {
    guard let index = arguments.firstIndex(of: name), index + 1 < arguments.count else { return nil }
    return arguments[index + 1]
}

/// Tests point the helper at a stand-in window with --bundle-id.
let bundleID = option("--bundle-id") ?? "com.apple.ScreenContinuity"

// MARK: - Window lookup

func windowList(_ options: CGWindowListOption, _ id: CGWindowID = kCGNullWindowID) -> [[CFString: Any]] {
    (CGWindowListCopyWindowInfo(options, id) as? [[CFString: Any]]) ?? []
}

func bounds(_ row: [CFString: Any]) -> CGRect? {
    guard let raw = row[kCGWindowBounds] as? NSDictionary else { return nil }
    return CGRect(dictionaryRepresentation: raw)
}

func number(_ row: [CFString: Any], _ key: CFString) -> Int { (row[key] as? NSNumber)?.intValue ?? 0 }

func runningApp() -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).first
}

/// The phone screen is the largest ordinary window. Popovers and menus are smaller or layered.
func findTarget() -> Target? {
    guard let app = runningApp() else { return nil }
    return windowList([.optionOnScreenOnly, .excludeDesktopElements])
        .filter { number($0, kCGWindowOwnerPID) == Int(app.processIdentifier) && number($0, kCGWindowLayer) == 0 }
        .compactMap { row in
            bounds(row).map {
                Target(id: CGWindowID(number(row, kCGWindowNumber)), pid: app.processIdentifier, frame: $0)
            }
        }
        .filter { $0.frame.width >= 200 && $0.frame.height >= 200 }
        .max { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }
}

func requireTarget() throws -> Target {
    if let target = findTarget() { return target }
    throw Failure(message: runningApp() == nil
        ? "请先打开「iPhone 镜像」并连接手机"
        : "找不到 iPhone 镜像窗口，请取消最小化并放在当前桌面")
}

// MARK: - Connection

/// What the mirroring window shows. When the phone is unlocked, mirroring ends and
/// the same window turns upright and offers to connect again.
enum PhoneView {
    case landscape, portrait, disconnected

    /// The picture of a connected phone has no text elements. Every other page (in
    /// use, locked, connecting) has. The toolbar proves nothing: it hides itself
    /// while the pointer is elsewhere.
    static func read(_ target: Target) -> PhoneView {
        let app = AXUIElementCreateApplication(target.pid)
        AXUIElementSetMessagingTimeout(app, 1)
        let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
        if windows.contains(where: {
            attribute($0, kAXIdentifierAttribute) as? String == "iphone-mirroring-main" && hasText($0, depth: 6)
        }) { return .disconnected }
        return target.frame.width > target.frame.height ? .landscape : .portrait
    }

    private static func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
    }

    private static func hasText(_ element: AXUIElement, depth: Int) -> Bool {
        if attribute(element, kAXRoleAttribute) as? String == kAXStaticTextRole { return true }
        guard depth > 0, let children = attribute(element, kAXChildrenAttribute) as? [AXUIElement]
        else { return false }
        return children.contains { hasText($0, depth: depth - 1) }
    }
}

// MARK: - Output

let outputLock = NSLock()

func writeAll(_ base: UnsafeRawPointer, _ count: Int) {
    var sent = 0
    while sent < count {
        let result = write(STDOUT_FILENO, base + sent, count - sent)
        if result > 0 { sent += result } else if errno != EINTR { exit(0) } // The reader is gone.
    }
}

func packet(_ kind: Character, _ length: Int, _ body: () -> Void) {
    outputLock.lock()
    defer { outputLock.unlock() }
    var header = Data([kind.asciiValue!])
    withUnsafeBytes(of: UInt32(length).littleEndian) { header.append(contentsOf: $0) }
    header.withUnsafeBytes { writeAll($0.baseAddress!, $0.count) }
    body()
}

func jsonData(_ value: [String: Any]) -> Data {
    (try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])) ?? Data("{}".utf8)
}

func send(_ value: [String: Any]) {
    let data = jsonData(value)
    packet("J", data.count) { data.withUnsafeBytes { writeAll($0.baseAddress!, $0.count) } }
}

func die(_ message: String) -> Never {
    send(["event": "error", "error": message])
    exit(1)
}

// MARK: - Capture

final class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
    private var stream: SCStream?
    private var pixels = CGSize.zero
    private let queue = DispatchQueue(label: "mash.mirror.capture")
    private(set) var windowID: CGWindowID = 0

    private static func configuration(_ size: CGSize) -> SCStreamConfiguration {
        let config = SCStreamConfiguration()
        config.width = Int(size.width)
        config.height = Int(size.height)
        config.pixelFormat = kCVPixelFormatType_32BGRA
        config.minimumFrameInterval = CMTime(value: 1, timescale: 15)
        config.queueDepth = 3
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.scalesToFit = true
        return config
    }

    private static func pixelSize(_ filter: SCContentFilter, _ frame: CGRect) -> CGSize {
        let scale = CGFloat(filter.pointPixelScale)
        return CGSize(width: (frame.width * scale).rounded(), height: (frame.height * scale).rounded())
    }

    private func filter(for target: Target) async throws -> SCContentFilter {
        let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
        guard let window = content.windows.first(where: { $0.windowID == target.id }) else {
            throw Failure(message: "无法读取 iPhone 镜像窗口，请重新连接")
        }
        return SCContentFilter(desktopIndependentWindow: window)
    }

    func start(_ target: Target) async throws {
        let filter = try await filter(for: target)
        send(["event": "scale", "value": Double(filter.pointPixelScale)])
        pixels = Self.pixelSize(filter, target.frame)
        windowID = target.id
        let stream = SCStream(filter: filter, configuration: Self.configuration(pixels), delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: queue)
        try await stream.startCapture()
        self.stream = stream
    }

    /// Follow resizing, moving to another display and rotation of the phone.
    func follow(_ target: Target) async throws {
        guard let stream else { return }
        let filter = try await filter(for: target)
        let size = Self.pixelSize(filter, target.frame)
        if target.id != windowID {
            try await stream.updateContentFilter(filter)
            windowID = target.id
        } else if size == pixels {
            return
        }
        send(["event": "scale", "value": Double(filter.pointPixelScale)])
        try await stream.updateConfiguration(Self.configuration(size))
        pixels = size
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        die("iPhone 镜像画面采集中断：\(error.localizedDescription)")
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sample: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, let image = sample.imageBuffer,
              let info = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false)
                as? [[SCStreamFrameInfo: Any]],
              let raw = info.first?[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete
        else { return }
        CVPixelBufferLockBaseAddress(image, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(image) else { return }
        let width = CVPixelBufferGetWidth(image), height = CVPixelBufferGetHeight(image)
        let stride = CVPixelBufferGetBytesPerRow(image)
        packet("F", 8 + width * height * 4) {
            withUnsafeBytes(of: (UInt32(width).littleEndian, UInt32(height).littleEndian)) {
                writeAll($0.baseAddress!, 8)
            }
            if stride == width * 4 {
                writeAll(base, stride * height)
            } else {
                for row in 0..<height { writeAll(base + row * stride, width * 4) }
            }
        }
    }
}

// MARK: - Gestures

struct Contact {
    let action: Int
    let x: Double
    let y: Double
    let atMs: Int

    init?(_ raw: [String: Any]) {
        guard let action = raw["action"] as? Int, (0...2).contains(action),
              let x = raw["x"] as? Double, let y = raw["y"] as? Double,
              (0...1).contains(x), (0...1).contains(y),
              let atMs = raw["atMs"] as? Int, atMs >= 0
        else { return nil }
        (self.action, self.x, self.y, self.atMs) = (action, x, y, atMs)
    }

    /// Coordinates arrive normalized to the captured window.
    func point(in frame: CGRect) -> CGPoint {
        CGPoint(x: frame.minX + frame.width * x, y: frame.minY + frame.height * y)
    }
}

func frontmostPID() -> pid_t? {
    // The ordered window list does not depend on workspace notifications.
    windowList([.optionOnScreenOnly, .excludeDesktopElements])
        .first { number($0, kCGWindowLayer) == 0 && (($0[kCGWindowAlpha] as? NSNumber)?.doubleValue ?? 1) > 0 }
        .map { pid_t(number($0, kCGWindowOwnerPID)) }
}

func bringForward(_ target: Target) throws {
    func ready() -> Bool {
        NSRunningApplication(processIdentifier: target.pid)?.isActive == true && frontmostPID() == target.pid
    }
    if ready() { return }
    let element = AXUIElementCreateApplication(target.pid)
    AXUIElementSetAttributeValue(element, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
    NSRunningApplication(processIdentifier: target.pid)?.activate()
    for _ in 0..<40 {
        usleep(25_000)
        if ready() {
            usleep(80_000) // The first click after activation can be swallowed.
            return
        }
    }
    throw Failure(message: "无法将 iPhone 镜像切到前台，本次点击已取消")
}

/// Never click whatever happens to be covering the phone. Menu bar and system
/// overlays sit on higher layers and may be transparent, so they are ignored.
func requireUncovered(_ target: Target, _ point: CGPoint) throws {
    let top = windowList([.optionOnScreenOnly, .excludeDesktopElements]).first { row in
        (0..<20).contains(number(row, kCGWindowLayer))
            && ((row[kCGWindowAlpha] as? NSNumber)?.doubleValue ?? 1) > 0
            && (bounds(row)?.contains(point) ?? false)
    }
    guard let top, number(top, kCGWindowOwnerPID) == Int(target.pid) else {
        let owner = top?[kCGWindowOwnerName] as? String ?? "其他窗口"
        throw Failure(message: "iPhone 镜像被「\(owner)」遮挡，本次点击已取消")
    }
}

func requireGame(_ target: Target) throws {
    guard PhoneView.read(target) == .landscape else {
        throw Failure(message: "iPhone 镜像已断开或不是横屏，本次点击已取消")
    }
}

func perform(_ events: [Contact]) throws {
    guard events.count >= 2, events.first?.action == 0, events.last?.action == 1,
          events.dropFirst().dropLast().allSatisfy({ $0.action == 2 })
    else { throw Failure(message: "手势格式错误") }
    // Since macOS 27.3 control can be allowed for single apps. That is not enough:
    // the system then drops posted mouse events without reporting an error.
    guard CGPreflightPostEventAccess() else {
        throw Failure(message: "缺少模拟鼠标点击的权限，请在系统设置 → 隐私与安全性 → System & App Protection Override 中允许 Mash 控制整台 Mac（macOS 27.3 之前为「辅助功能」），然后重新启动 Mash")
    }
    try requireGame(requireTarget()) // Leave the screen alone if the phone is gone.
    try bringForward(requireTarget())
    let target = try requireTarget() // Activation can move the window or its toolbar.
    try requireGame(target)
    for event in events where event.action != 1 { try requireUncovered(target, event.point(in: target.frame)) }

    let source = CGEventSource(stateID: .hidSystemState)
    let restore = CGEvent(source: nil)?.location
    func post(_ type: CGEventType, _ point: CGPoint) throws {
        guard let event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point,
                                  mouseButton: .left)
        else { throw Failure(message: "无法创建鼠标事件") }
        if type != .mouseMoved { event.setIntegerValueField(.mouseEventClickState, value: 1) }
        event.post(tap: .cghidEventTap)
    }

    let first = events[0].point(in: target.frame)
    try post(.mouseMoved, first)
    usleep(20_000)
    let started = DispatchTime.now().uptimeNanoseconds
    var last = first
    var pressed = false
    defer {
        if pressed { try? post(.leftMouseUp, last) }
        if let restore {
            usleep(15_000)
            CGWarpMouseCursorPosition(restore)
            CGAssociateMouseAndMouseCursorPosition(1)
        }
    }
    for event in events {
        let due = started + UInt64(event.atMs) * 1_000_000
        let now = DispatchTime.now().uptimeNanoseconds
        if due > now { usleep(UInt32((due - now) / 1000)) }
        switch event.action {
        case 0:
            pressed = true
            try post(.leftMouseDown, last)
        case 2:
            last = event.point(in: target.frame)
            try post(.leftMouseDragged, last)
        default:
            last = event.point(in: target.frame)
            try post(.leftMouseUp, last)
            pressed = false
        }
    }
}

func readCommands() {
    while let line = readLine() {
        guard let value = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
              value["cmd"] as? String == "gesture"
        else { continue }
        var reply: [String: Any] = ["event": "gesture", "id": value["id"] ?? 0, "ok": true]
        do {
            let raw = value["events"] as? [[String: Any]] ?? []
            let events = raw.compactMap(Contact.init)
            guard events.count == raw.count else { throw Failure(message: "手势坐标无效") }
            try perform(events)
        } catch {
            reply["ok"] = false
            reply["error"] = (error as? Failure)?.message ?? error.localizedDescription
        }
        send(reply)
    }
    exit(0) // stdin closed: the owner exited or stopped the stream.
}

// MARK: - Entry

func status() {
    let target = findTarget()
    var value: [String: Any] = [
        "running": runningApp() != nil,
        "screenRecording": CGPreflightScreenCaptureAccess(),
        "accessibility": CGPreflightPostEventAccess(),
    ]
    if let frame = target?.frame { value["window"] = ["width": frame.width, "height": frame.height] }
    print(String(decoding: jsonData(value), as: UTF8.self))
}

func serve() {
    signal(SIGPIPE, SIG_IGN)
    let control = arguments.contains("--control")
    if !CGPreflightScreenCaptureAccess() {
        CGRequestScreenCaptureAccess()
        die("缺少「屏幕录制」权限，请在系统设置 → 隐私与安全性 → 录屏与系统录音中允许 Mash，然后重新启动 Mash")
    }
    if control && !CGPreflightPostEventAccess() {
        CGRequestPostEventAccess()
        die("缺少模拟鼠标点击的权限，请在系统设置 → 隐私与安全性 → System & App Protection Override 中允许 Mash 控制整台 Mac（macOS 27.3 之前为「辅助功能」），然后重新启动 Mash")
    }
    let capture = Capture()
    Task {
        do {
            let target = try requireTarget()
            try await capture.start(target)
            send(["event": "ready", "width": target.frame.width, "height": target.frame.height])
            // ScreenCaptureKit is silent while the picture is still. The heartbeat
            // separates an unchanged screen from a window that is gone.
            while true {
                try await Task.sleep(nanoseconds: 500_000_000)
                try await capture.follow(requireTarget())
                send(["event": "alive"])
            }
        } catch {
            die((error as? Failure)?.message ?? "iPhone 镜像采集失败：\(error.localizedDescription)")
        }
    }
    Thread.detachNewThread(readCommands)
    // NSRunningApplication only refreshes isActive while the main run loop runs.
    withExtendedLifetime(capture) { NSApplication.shared.setActivationPolicy(.prohibited); RunLoop.main.run() }
}

switch arguments.first {
case "status": status()
case "serve": serve()
case "panel": showPanel()
default:
    FileHandle.standardError.write(Data("usage: mash-mirror-helper status | serve [--control] | panel\n".utf8))
    exit(2)
}
