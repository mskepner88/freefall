import AppKit
import SwiftUI

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var popover: NSPopover!
    private let controller = MeetingController()
    private var pillController: FloatingPillController!
    private var panelController = PanelWindowController()
    private var settingsController: SettingsWindowController!
    private var mainWindowController: MainWindowController!
    private var hotKeys: GlobalHotKeyManager?
    private var callWatcher: MeetingCallWatcher?

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Regular Dock app so it is always visible and clickable in the Dock + top menu bar.
        NSApp.setActivationPolicy(.regular)
        installMainMenu()

        pillController = FloatingPillController(controller: controller)
        settingsController = SettingsWindowController(controller: controller)
        mainWindowController = MainWindowController(
            controller: controller,
            onOpenSettings: { [weak self] in self?.settingsController.open() },
            onQuit: { [weak self] in
                Task {
                    await self?.controller.stopMeeting()
                    NSApp.terminate(nil)
                }
            }
        )

        controller.onStatusChanged = { [weak self] in
            self?.refreshMenuBarIcon()
            self?.pillController.updateVisibility()
        }
        controller.onOpenPanelRequested = { [weak self] url in
            self?.popover.performClose(nil)
            self?.panelController.open(url: url)
        }

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = statusItem.button {
            button.action = #selector(togglePopover)
            button.target = self
        }
        refreshMenuBarIcon()

        let pop = NSPopover()
        pop.behavior = .transient
        pop.contentViewController = NSHostingController(
            rootView: MenuBarPopoverView(
                controller: controller,
                onOpenSettings: { [weak self] in
                    self?.popover.performClose(nil)
                    self?.settingsController.open()
                },
                onQuit: { [weak self] in
                    Task {
                        await self?.controller.stopMeeting()
                        NSApp.terminate(nil)
                    }
                }
            )
        )
        self.popover = pop

        hotKeys = GlobalHotKeyManager(
            onToggleRecording: { [weak self] in
                self?.controller.toggleRecording()
            },
            onTogglePTT: { [weak self] in
                guard let self, self.controller.isRecording else { return }
                self.controller.togglePTT()
            }
        )

        callWatcher = MeetingCallWatcher(
            isEnabled: { [weak self] in self?.controller.settings.detectMeetingApps ?? false },
            isRecording: { [weak self] in self?.controller.isRecording ?? false },
            onStartRequested: { [weak self] in
                guard let self, !self.controller.isRecording else { return }
                Task { await self.controller.startMeeting() }
            }
        )

        mainWindowController.open()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        mainWindowController.open()
        return true
    }

    private func installMainMenu() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Settings...", action: #selector(openSettingsMenu), keyEquivalent: ",")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Freefall Meeting", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let winItem = NSMenuItem()
        mainMenu.addItem(winItem)
        let winMenu = NSMenu(title: "Window")
        winMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = winMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func openSettingsMenu() {
        settingsController.open()
    }

    func applicationWillTerminate(_ notification: Notification) {
        let sem = DispatchSemaphore(value: 0)
        Task {
            await controller.stopMeeting()
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + 2.0)
    }

    @objc private func togglePopover() {
        guard let button = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(nil)
        } else {
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    private func refreshMenuBarIcon() {
        guard let button = statusItem.button else { return }
        let symbol = controller.isRecording ? "waveform.circle.fill" : "waveform"
        let img = NSImage(systemSymbolName: symbol, accessibilityDescription: "Freefall Meeting")
        img?.isTemplate = !controller.isRecording
        button.image = img
        if controller.isRecording {
            button.contentTintColor = controller.isPTTActive ? .systemOrange : .systemRed
        } else {
            button.contentTintColor = nil
        }
        let pending = controller.waitingActions.count
        button.title = pending > 0 ? " \(pending)" : ""
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.run()
}
