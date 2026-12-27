public struct Greeter {
    public let name: String

    public init(name: String = "{{APP_NAME}}") {
        self.name = name
    }

    public func greet() -> String {
        "Hello, \(name)!"
    }
}
