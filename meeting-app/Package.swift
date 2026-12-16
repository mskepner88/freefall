// swift-tools-version: 6.0
// FreefallMeeting: standalone pure-Swift macOS menu-bar client for Meeting Mode.
// Never requests Accessibility, Input Monitoring, or Apple Events automation.
import PackageDescription

let v5: [SwiftSetting] = [.swiftLanguageMode(.v5)]

let package = Package(
    name: "FreefallMeeting",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "MeetingCore", targets: ["MeetingCore"]),
        .executable(name: "FreefallMeeting", targets: ["FreefallMeetingApp"]),
    ],
    targets: [
        .target(
            name: "MeetingCore",
            swiftSettings: v5,
            linkerSettings: [.linkedFramework("Security")]
        ),
        .executableTarget(
            name: "FreefallMeetingApp",
            dependencies: ["MeetingCore"],
            swiftSettings: v5,
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("Carbon"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("CoreMedia"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("Security"),
                .linkedFramework("UserNotifications"),
                .linkedFramework("WebKit"),
            ]
        ),
        .testTarget(
            name: "MeetingCoreTests",
            dependencies: ["MeetingCore"],
            swiftSettings: v5
        ),
    ]
)
