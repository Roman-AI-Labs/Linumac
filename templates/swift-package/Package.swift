// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "{{SAFE_NAME}}",
    platforms: [.iOS(.v{{DEPLOYMENT_TARGET_MAJOR}}), .macOS(.v13)],
    products: [
        .library(name: "{{SAFE_NAME}}", targets: ["{{SAFE_NAME}}"])
    ],
    targets: [
        .target(name: "{{SAFE_NAME}}"),
        .testTarget(name: "{{SAFE_NAME}}Tests", dependencies: ["{{SAFE_NAME}}"])
    ]
)
