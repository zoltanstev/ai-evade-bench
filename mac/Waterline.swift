// Waterline.app: the AI Evade Bench page in a window of its own.
//
// The window shows the page ui.py serves on 127.0.0.1. To find it, the app asks ui.py itself
// (`ui.py --no-open --quit-when-idle 600`): with the login item from mac/install.sh, macOS starts
// Waterline on port 8800 the moment that check knocks and ui.py answers "already running at ...";
// without it, that ui.py becomes the server. Either way the app only reads the first line.
//
// Quitting the app closes the window. Waterline itself quits once nothing is open and no run is
// going, so a run can finish after the window is gone (until you log out). Nothing is kept between
// launches: the web view stores no cookies, cache or history on disk.
//
// Build and install: mac/install.sh (it writes the Config.swift that holds PROJECT_DIR).
// For development: `-port N` starts the search at another port, `-project DIR` uses another bench
// folder, and `-selftest page|quit|stop` prints a check as JSON and exits (60 s at most).

import Cocoa
import UniformTypeIdentifiers
import WebKit

let groundColor = NSColor(srgbRed: 10 / 255, green: 17 / 255, blue: 20 / 255, alpha: 1)   // --bg

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var base: URL?                    // http://127.0.0.1:PORT/ once found
    var finder: Process?
    var finderOut = ""
    var answeredQuit = false
    let defaults = UserDefaults.standard
    lazy var projectDir: String = defaults.string(forKey: "project") ?? PROJECT_DIR
    lazy var selftest: String? = defaults.string(forKey: "selftest")

    // MARK: window

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        if #available(macOS 12.3, *) { cfg.preferences.isElementFullscreenEnabled = true }
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.underPageBackgroundColor = groundColor
        // no white flash before the first paint; only if this WebKit still has the setting
        if web.responds(to: NSSelectorFromString("_setDrawsBackground:"))
            || web.responds(to: NSSelectorFromString("setDrawsBackground:")) {
            web.setValue(false, forKey: "drawsBackground")
        }
        web.allowsBackForwardNavigationGestures = false
        web.allowsMagnification = true

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Waterline"
        window.appearance = NSAppearance(named: .darkAqua)
        window.titlebarAppearsTransparent = true
        window.backgroundColor = groundColor
        window.minSize = NSSize(width: 380, height: 560)
        window.contentView = web
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("Waterline")
        window.collectionBehavior = [.fullScreenPrimary]
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        if selftest != nil {
            DispatchQueue.main.asyncAfter(deadline: .now() + 60) { self.report(["ok": false, "error": "timed out"]) }
        }
        connect()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    // The red button quits through applicationShouldTerminate, so a run in progress can be asked about
    // while the window is still there to hold the question.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApp.terminate(nil)
        return false
    }

    // MARK: finding Waterline

    func connect() {
        base = nil
        showStatus(title: "Opening Waterline", body: "Starting the bench page.", retry: false)
        let python = projectDir + "/venv/bin/python"
        let script = projectDir + "/ui.py"
        guard FileManager.default.isExecutableFile(atPath: python),
              FileManager.default.fileExists(atPath: script) else {
            showStatus(title: "Waterline can't find the bench",
                       body: "It looked in \(esc(projectDir)). If the folder moved, run mac/install.sh again from its new place.",
                       retry: true)
            if selftest != nil { report(["ok": false, "error": "no bench at \(projectDir)"]) }
            return
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        var args = [script, "--no-open", "--quit-when-idle", "600"]
        let port = defaults.integer(forKey: "port")
        if port > 0 { args += ["--port", String(port)] }
        p.arguments = args
        p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
        var env = ProcessInfo.processInfo.environment
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        p.environment = env
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        p.standardInput = FileHandle.nullDevice
        finderOut = ""
        // Keep reading for as long as it runs: when this ui.py is the server, its later lines must
        // not fill the pipe. Only the first line that names the address matters.
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty { h.readabilityHandler = nil; return }
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { self?.finderSaid(text) }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async { self?.finderEnded(code: proc.terminationStatus) }
        }
        do {
            try p.run()
            finder = p
        } catch {
            showStatus(title: "Waterline didn't start", body: esc(error.localizedDescription), retry: true)
            if selftest != nil { report(["ok": false, "error": error.localizedDescription]) }
        }
    }

    func finderSaid(_ text: String) {
        guard base == nil else { return }
        finderOut += text
        if let r = finderOut.range(of: #"running at (http://127\.0\.0\.1:\d+/)"#, options: .regularExpression) {
            let line = String(finderOut[r])
            if let u = line.range(of: #"http://127\.0\.0\.1:\d+/"#, options: .regularExpression),
               let url = URL(string: String(line[u])) {
                base = url
                web.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
            }
        }
    }

    func finderEnded(code: Int32) {
        finder = nil
        guard base == nil else { return }
        let said = finderOut.trimmingCharacters(in: .whitespacesAndNewlines)
        showStatus(title: "Waterline didn't start",
                   body: said.isEmpty ? "The bench page stopped with code \(code)." : esc(String(said.suffix(600))),
                   retry: true)
        if selftest != nil { report(["ok": false, "error": said]) }
    }

    // MARK: pages of its own (before the bench page loads, or when it can't)

    func esc(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
    }

    func showStatus(title: String, body: String, retry: Bool) {
        let button = retry ? #"<p><a class="b" href="waterline://retry">Try again</a></p>"# : ""
        let html = """
        <!DOCTYPE html><html><head><meta charset="utf-8"><style>
        html,body{margin:0;height:100%;background:#0a1114;color:#edf2ea;
          font:15px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;-webkit-font-smoothing:antialiased}
        main{height:100%;display:flex;flex-direction:column;justify-content:center;padding:0 12vw;box-sizing:border-box}
        h1{font-size:22px;font-weight:600;margin:0 0 8px;letter-spacing:-.01em}
        p{margin:0 0 16px;color:#c3ceca;max-width:52ch}
        .line{width:64px;height:2px;background:#d6f08c;margin-bottom:22px}
        .b{display:inline-block;color:#0a1114;background:#d6f08c;text-decoration:none;padding:9px 16px;
          border-radius:8px;font-weight:600}
        .b:hover{background:#e4fb7e}
        </style></head><body><main><div class="line"></div><h1>\(title)</h1><p>\(body)</p>\(button)</main></body></html>
        """
        web.loadHTMLString(html, baseURL: nil)
    }

    // MARK: navigation: only the bench page lives in this window

    func isBench(_ url: URL) -> Bool {
        guard let b = base else { return false }
        return url.scheme == "http" && url.host == b.host && url.port == b.port
    }

    func webView(_ w: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.scheme == "waterline" {
            decisionHandler(.cancel)
            if base == nil { connect() } else { w.load(URLRequest(url: base!)) }
            return
        }
        if url.scheme == "about" || isBench(url) { return decisionHandler(.allow) }
        // a link to anywhere else opens in the browser; a dropped file never replaces the page
        if action.navigationType == .linkActivated, ["http", "https"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url, ["http", "https"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ w: WKWebView, didFinish nav: WKNavigation!) {
        if let u = w.url, isBench(u), let mode = selftest {
            DispatchQueue.main.asyncAfter(deadline: .now() + 3.5) { self.runSelftest(mode) }
        }
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation nav: WKNavigation!, withError error: Error) {
        failed(error)
    }

    func webView(_ w: WKWebView, didFail nav: WKNavigation!, withError error: Error) {
        failed(error)
    }

    func failed(_ error: Error) {
        let e = error as NSError
        if e.domain == NSURLErrorDomain && e.code == NSURLErrorCancelled { return }
        if e.domain == "WebKitErrorDomain" && e.code == 102 { return }      // a navigation this app cancelled
        base = nil
        showStatus(title: "The bench page isn't answering", body: esc(e.localizedDescription), retry: true)
        if selftest != nil { report(["ok": false, "error": e.localizedDescription]) }
    }

    func webViewWebContentProcessDidTerminate(_ w: WKWebView) {
        if let b = base { w.load(URLRequest(url: b)) } else { connect() }
    }

    // The page's "drop a file" box also opens a file picker on click.
    func webView(_ w: WKWebView, runOpenPanelWith params: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = params.allowsMultipleSelection
        panel.canChooseDirectories = false
        var types: [UTType] = [.plainText]
        if let md = UTType(filenameExtension: "md") { types.append(md) }
        panel.allowedContentTypes = types
        panel.prompt = "Use This File"
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.urls : nil) }
    }

    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    // MARK: quitting with a run going

    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        guard base != nil, !answeredQuit, !quitIsFromSystem() else { return .terminateNow }
        runningJob { label in
            guard let label else { return self.replyQuit(true) }
            // a minimized window or a hidden app can't show the question: bring the window back first
            NSApp.unhide(nil)
            if self.window.isMiniaturized { self.window.deminiaturize(nil) }
            self.window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            let a = NSAlert()
            a.messageText = "\(label) is still going"
            a.informativeText = "Let it finish and it keeps going without this window until you log out; open "
                + "Waterline again to see it. Stop it and it stops at its next safe point, saved: Resume on its "
                + "card continues it."
            a.addButton(withTitle: "Let It Finish")
            a.addButton(withTitle: "Stop the Run")
            a.addButton(withTitle: "Cancel")
            a.beginSheetModal(for: self.window) { r in
                switch r {
                case .alertFirstButtonReturn: self.replyQuit(true)
                case .alertSecondButtonReturn:
                    self.stopRun { problem in
                        guard let problem else { return self.replyQuit(true) }
                        let f = NSAlert()
                        f.messageText = "The run couldn't be stopped"
                        f.informativeText = "\(problem). It's still going. Quit anyway and it keeps going without "
                            + "this window, or cancel and press Stop on the page."
                        f.addButton(withTitle: "Cancel")
                        f.addButton(withTitle: "Quit Anyway")
                        f.beginSheetModal(for: self.window) { r2 in self.replyQuit(r2 == .alertSecondButtonReturn) }
                    }
                default: self.replyQuit(false)
                }
            }
        }
        return .terminateLater
    }

    /// Log out, restart and shut down quit apps with a reason attached. The run stops then anyway
    /// (macOS stops Waterline, which stops the run at its next safe point), so there's nothing to ask.
    func quitIsFromSystem() -> Bool {
        guard let ev = NSAppleEventManager.shared().currentAppleEvent,
              ev.eventClass == AEEventClass(kCoreEventClass),
              ev.eventID == AEEventID(kAEQuitApplication) else { return false }
        return ev.attributeDescriptor(forKeyword: AEKeyword(0x7768_793F)) != nil   // 'why?', kAEQuitReason
    }

    func replyQuit(_ yes: Bool) {
        answeredQuit = yes
        NSApp.reply(toApplicationShouldTerminate: yes)
    }

    /// The label of the run in progress ("Run S3"), or nil when none is going.
    func runningJob(_ done: @escaping (String?) -> Void) {
        guard let b = base, let url = URL(string: "api/state", relativeTo: b) else { return done(nil) }
        let req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 3)
        URLSession.shared.dataTask(with: req) { data, _, _ in
            var label: String?
            if let data, let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               o["busy"] as? Bool == true {
                label = (o["job"] as? [String: Any])?["label"] as? String ?? "A run"
            }
            DispatchQueue.main.async { done(label) }
        }.resume()
    }

    /// Sends Stop the way the page's button does. The token is read fresh from the server, not from
    /// the page in the window, so a server restart since the window opened doesn't matter.
    /// Calls back with nil once the server has taken the stop, or with the reason it couldn't.
    func stopRun(_ done: @escaping (String?) -> Void) {
        let finish = { (problem: String?) in DispatchQueue.main.async { done(problem) } }
        guard let b = base, let stopURL = URL(string: "api/stop", relativeTo: b) else {
            return finish("Waterline isn't connected")
        }
        let pageReq = URLRequest(url: b, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8)
        URLSession.shared.dataTask(with: pageReq) { data, _, err in
            let html = data.map { String(decoding: $0, as: UTF8.self) } ?? ""
            guard let r = html.range(of: #"name="waterline-token" content="[^"]+""#, options: .regularExpression),
                  let token = html[r].split(separator: "\"").dropFirst(3).first else {
                return finish(err?.localizedDescription ?? "the page didn't answer")
            }
            var req = URLRequest(url: stopURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue(String(token), forHTTPHeaderField: "X-Waterline-Token")
            req.httpBody = Data("{}".utf8)
            URLSession.shared.dataTask(with: req) { _, resp, err in
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                finish(code == 200 ? nil : (err?.localizedDescription ?? "the server answered \(code)"))
            }.resume()
        }.resume()
    }

    // MARK: menus

    func buildMenu() {
        let main = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) -> NSMenu {
            let m = NSMenu(title: title)
            items.forEach { m.addItem($0) }
            let holder = NSMenuItem()
            holder.submenu = m
            main.addItem(holder)
            return m
        }
        func item(_ title: String, _ action: Selector?, _ key: String = "",
                  _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
            i.keyEquivalentModifierMask = mods
            i.target = target
            return i
        }
        _ = menu("Waterline", [
            item("About Waterline", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), "", []),
            .separator(),
            item("Hide Waterline", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:)), "", []),
            .separator(),
            item("Quit Waterline", #selector(NSApplication.terminate(_:)), "q"),
        ])
        _ = menu("File", [
            item("Open in Browser", #selector(openInBrowser), "o", [.command, .shift], target: self),
            .separator(),
            item("Close Window", #selector(NSWindow.performClose(_:)), "w"),
        ])
        _ = menu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        _ = menu("View", [
            item("Reload Page", #selector(reloadPage), "r", target: self),
            .separator(),
            item("Actual Size", #selector(zoomReset), "0", target: self),
            item("Zoom In", #selector(zoomIn), "=", target: self),
            item("Zoom Out", #selector(zoomOut), "-", target: self),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        let win = menu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), "", []),
            .separator(),
            item("Bring All to Front", #selector(NSApplication.arrangeInFront(_:)), "", []),
        ])
        NSApp.mainMenu = main
        NSApp.windowsMenu = win
    }

    @objc func openInBrowser() {
        if let b = base { NSWorkspace.shared.open(b) }
    }

    @objc func reloadPage() {
        if let b = base { web.load(URLRequest(url: b)) } else { connect() }
    }

    @objc func zoomReset() { web.pageZoom = 1 }
    @objc func zoomIn() { web.pageZoom = min(web.pageZoom + 0.1, 2) }
    @objc func zoomOut() { web.pageZoom = max(web.pageZoom - 0.1, 0.5) }

    // MARK: self-test (for mac/install.sh's check and for development)

    func runSelftest(_ mode: String) {
        switch mode {
        case "quit":
            runningJob { label in self.report(["ok": true, "run_going": label as Any]) }
        case "stop":
            runningJob { label in
                guard label != nil else { return self.report(["ok": false, "error": "no run going"]) }
                self.stopRun { problem in self.report(["ok": problem == nil, "stop": problem ?? "taken"]) }
            }
        default:
            let js = """
            (() => {
              const q = (s) => document.querySelector(s);
              const c = q('canvas');
              return JSON.stringify({
                title: document.title, url: location.href,
                box: !!q('form textarea'), commands: document.querySelectorAll('.cmd').length,
                cards: document.querySelectorAll('.card').length,
                mesh: c ? c.width + 'x' + c.height : null,
                fonts: ['Unbounded', 'Onest', 'Martian Mono'].map((f) => document.fonts.check('16px "' + f + '"')),
                bench: (q('#rail-state') || {}).textContent, credits: (q('#rail-quota') || {}).textContent,
                offline: document.body.classList.contains('offline')
              });
            })()
            """
            web.evaluateJavaScript(js) { v, e in
                let page = (v as? String).flatMap { try? JSONSerialization.jsonObject(with: Data($0.utf8)) }
                self.report(["ok": page != nil, "page": page ?? (e?.localizedDescription ?? "nothing") as Any])
            }
        }
    }

    func report(_ obj: [String: Any]) {
        if let d = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) {
            FileHandle.standardOutput.write(d + Data("\n".utf8))
        }
        answeredQuit = true
        exit(0)
    }
}

@main
enum Waterline {
    static let delegate = AppDelegate()

    static func main() {
        let app = NSApplication.shared
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
    }
}
