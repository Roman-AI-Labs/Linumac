import XCTest
@testable import {{SAFE_NAME}}

final class {{SAFE_NAME}}Tests: XCTestCase {
    func testGreeting() {
        XCTAssertEqual(Greeter().greet(), "Hello, {{APP_NAME}}!")
    }
}
