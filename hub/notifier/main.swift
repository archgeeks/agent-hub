// 数智中台通知程序（AgentHubNotifier.app）：用系统通知中心发「持续」样式的通知，点通知跳回终端标签。
// 用法（由中台服务调用）：
//   AgentHubNotifier post --id ID --title T [--subtitle S] [--body B] [--thread G] [--pid N] [--port 8765]
//   AgentHubNotifier clear ID [ID...]     撤掉已发出的通知（事情处理完了）
//   AgentHubNotifier clear-all
//   AgentHubNotifier status               授权与样式
//   AgentHubNotifier icon OUT.png         画图标（构建时用）
// 不带参数启动 = 用户点了通知，系统把它拉起来处理点击。
import AppKit
import Foundation
import UserNotifications

let args = CommandLine.arguments
let center = UNUserNotificationCenter.current()

func opt(_ k: String) -> String? {
    if let i = args.firstIndex(of: "--" + k), i + 1 < args.count { return args[i + 1] }
    return nil
}

func jump(pid: Int, port: Int) {
    guard let url = URL(string: "http://127.0.0.1:\(port)/api/live/jump") else { return }
    var req = URLRequest(url: url, timeoutInterval: 5)
    req.httpMethod = "POST"
    req.setValue("1", forHTTPHeaderField: "X-Hub")
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.httpBody = try? JSONSerialization.data(withJSONObject: ["pid": pid])
    let sem = DispatchSemaphore(value: 0)
    URLSession.shared.dataTask(with: req) { _, _, _ in sem.signal() }.resume()
    _ = sem.wait(timeout: .now() + 6)
}

final class Delegate: NSObject, UNUserNotificationCenterDelegate {
    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        let info = r.notification.request.content.userInfo
        if r.actionIdentifier != UNNotificationDismissActionIdentifier, let pid = info["pid"] as? Int {
            jump(pid: pid, port: info["port"] as? Int ?? 8765)
        }
        done()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { exit(0) }
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification,
                                withCompletionHandler h: @escaping (UNNotificationPresentationOptions) -> Void) {
        h([.banner, .list])
    }
}

func drawIcon(_ out: String) {
    let s: CGFloat = 1024
    let img = NSImage(size: NSSize(width: s, height: s))
    img.lockFocus()
    let bg = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 185, yRadius: 185)
    NSColor(calibratedRed: 0.13, green: 0.125, blue: 0.118, alpha: 1).setFill()
    bg.fill()
    let tile: CGFloat = 250, gap: CGFloat = 54, x0: CGFloat = (s - tile * 2 - gap) / 2
    let colors = [NSColor(calibratedRed: 0.76, green: 0.41, blue: 0.23, alpha: 1),   // 左上：中台橙
                  NSColor(white: 0.55, alpha: 1), NSColor(white: 0.55, alpha: 1), NSColor(white: 0.55, alpha: 1)]
    for i in 0..<4 {
        let col = CGFloat(i % 2), row = CGFloat(1 - i / 2)
        let r = NSRect(x: x0 + col * (tile + gap), y: x0 + row * (tile + gap), width: tile, height: tile)
        colors[i].setFill()
        NSBezierPath(roundedRect: r, xRadius: 46, yRadius: 46).fill()
    }
    // 右下角绿点：在线
    NSColor(calibratedRed: 0.18, green: 0.70, blue: 0.40, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: 700, y: 140, width: 170, height: 170)).fill()
    img.unlockFocus()
    if let t = img.tiffRepresentation, let b = NSBitmapImageRep(data: t),
       let png = b.representation(using: .png, properties: [:]) {
        try? png.write(to: URL(fileURLWithPath: out))
    }
}

let delegate = Delegate()
center.delegate = delegate
center.setNotificationCategories([UNNotificationCategory(
    identifier: "agent",
    actions: [UNNotificationAction(identifier: "jump", title: "跳到终端", options: [.foreground])],
    intentIdentifiers: [], options: [])])

let mode = args.count > 1 ? args[1] : ""
switch mode {
case "icon":
    drawIcon(args.count > 2 ? args[2] : "icon.png")
    exit(0)
case "post":
    center.requestAuthorization(options: [.alert, .sound]) { ok, err in
        guard ok else { print("denied \(err.map { "\($0)" } ?? "")"); exit(2) }
        let c = UNMutableNotificationContent()
        c.title = opt("title") ?? ""
        if let s = opt("subtitle") { c.subtitle = s }
        c.body = opt("body") ?? ""
        c.threadIdentifier = opt("thread") ?? "hub"
        c.categoryIdentifier = "agent"
        if let p = opt("pid"), let n = Int(p) { c.userInfo = ["pid": n, "port": Int(opt("port") ?? "") ?? 8765] }
        let req = UNNotificationRequest(identifier: opt("id") ?? UUID().uuidString, content: c, trigger: nil)
        center.add(req) { e in
            print(e == nil ? "ok" : "error \(e!)")
            exit(e == nil ? 0 : 1)
        }
    }
case "clear":
    center.removeDeliveredNotifications(withIdentifiers: Array(args.dropFirst(2)))
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { print("ok"); exit(0) }
case "clear-all":
    center.removeAllDeliveredNotifications()
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { print("ok"); exit(0) }
case "status":
    center.getNotificationSettings { s in
        let auth = ["notDetermined", "denied", "authorized", "provisional", "ephemeral"]
        let style = ["none", "banner", "alert"]
        print("auth=\(auth[min(Int(s.authorizationStatus.rawValue), 4)]) style=\(style[min(Int(s.alertStyle.rawValue), 2)])")
        exit(0)
    }
default:
    // 用户点了通知：系统拉起本程序，交给 delegate 处理；没事 15 秒后自己退出
    DispatchQueue.main.asyncAfter(deadline: .now() + 15) { exit(0) }
}
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
app.run()
