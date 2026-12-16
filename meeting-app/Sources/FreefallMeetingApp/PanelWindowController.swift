import AppKit
import SwiftUI
import WebKit

/// Native window hosting the live SSE approval panel (`/panel`) inside a WKWebView.
@MainActor
final class PanelWindowController: NSObject {
    private var window: NSWindow?
    private var webView: WKWebView?
    private var currentURL: URL?

    func open(url: URL) {
        self.currentURL = url
        if window == nil {
            let cfg = WKWebViewConfiguration()
            cfg.websiteDataStore = .nonPersistent()
            let wv = WKWebView(frame: NSRect(x: 0, y: 0, width: 1080, height: 720), configuration: cfg)
            wv.setValue(false, forKey: "drawsBackground")
            self.webView = wv

            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 1080, height: 720),
                styleMask: [.titled, .closable, .resizable, .miniaturizable],
                backing: .buffered,
                defer: false
            )
            win.minSize = NSSize(width: 780, height: 520)
            win.title = "Freefall Meeting"
            win.backgroundColor = NSColor(calibratedRed: 0.063, green: 0.071, blue: 0.090, alpha: 1.0)
            win.isReleasedWhenClosed = false
            win.contentView = wv
            win.center()
            self.window = win
        }

        webView?.load(URLRequest(url: url))
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

@MainActor
final class MainWindowController {
    private var window: NSWindow?
    private let controller: MeetingController
    private let onOpenSettings: () -> Void
    private let onQuit: () -> Void

    init(
        controller: MeetingController,
        onOpenSettings: @escaping () -> Void,
        onQuit: @escaping () -> Void
    ) {
        self.controller = controller
        self.onOpenSettings = onOpenSettings
        self.onQuit = onQuit
    }

    func open() {
        if window == nil {
            let view = MenuBarPopoverView(
                controller: controller,
                onOpenSettings: onOpenSettings,
                onQuit: onQuit
            )
            let hosting = NSHostingController(rootView: view)
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 360, height: 420),
                styleMask: [.titled, .closable, .miniaturizable],
                backing: .buffered,
                defer: false
            )
            win.title = "Freefall Meeting"
            win.isReleasedWhenClosed = false
            win.contentViewController = hosting
            win.center()
            self.window = win
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

@MainActor
final class SettingsWindowController {
    private var window: NSWindow?
    private let controller: MeetingController

    init(controller: MeetingController) {
        self.controller = controller
    }

    func open() {
        if window == nil {
            let view = SettingsView(controller: controller)
            let hosting = NSHostingController(rootView: view)
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 480, height: 470),
                styleMask: [.titled, .closable],
                backing: .buffered,
                defer: false
            )
            win.title = "Freefall Meeting Settings"
            win.isReleasedWhenClosed = false
            win.contentViewController = hosting
            win.center()
            self.window = win
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
