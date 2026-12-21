#if !targetEnvironment(simulator)
#error("Disposable iOS Simulator only")
#endif
import Darwin
import XCTest

final class RunnerUITests: XCTestCase {
    private func mark(_ marker: String) {
        print("PA_XCTEST_FOREGROUND:\(marker)")
        fflush(stdout)
    }

    @MainActor
    func testForegroundFixture() throws {
        mark("entry")
        continueAfterFailure = false
        // The scheme targets only the separately built local fixture.
        let app = XCUIApplication()
        app.launch()
        guard app.wait(for: .runningForeground, timeout: 15) else {
            XCTFail("Synthetic host app did not become foreground")
            return
        }
        mark("foreground")

        let marker = app.staticTexts["pa-runner-fixture-visible"]
        guard marker.waitForExistence(timeout: 10), marker.isHittable,
              marker.label == "Local XCTest foreground ready" else {
            XCTFail("Exact visible synthetic marker unavailable")
            return
        }
        mark("visible")
    }
}
