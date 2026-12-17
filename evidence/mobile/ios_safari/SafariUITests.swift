#if !targetEnvironment(simulator)
#error("Disposable iPhone Simulator only")
#endif
import Darwin
import Foundation
import XCTest

final class SafariUITests: XCTestCase {
    // Only these fixed names and elapsed times leave the temporary test bundle.
    private func mark(_ name: String) {
        print("PA_SAFARI_UI:\(name):\(ProcessInfo.processInfo.systemUptime)")
        fflush(stdout)
    }

    @MainActor
    private func address(_ safari: XCUIApplication, editing: Bool) throws -> XCUIElement {
        let names: NSArray = [
            "Address", "URL", "Address and Search", "Search or enter website name",
            "Search or enter web address", "TabBarItemTitle"
        ]
        let match = NSPredicate(format: "identifier IN %@ OR label IN %@ OR placeholderValue IN %@",
                                names, names, names)
        var queries = [safari.textFields, safari.searchFields]
        if !editing { queries += [safari.buttons, safari.staticTexts, safari.otherElements] }
        let deadline = ProcessInfo.processInfo.systemUptime + 20
        repeat {
            for query in queries {
                let candidate = query.matching(match).firstMatch
                if candidate.exists && candidate.isHittable { return candidate }
            }
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.3))
        } while ProcessInfo.processInfo.systemUptime < deadline
        // Don't accept consents, bypass interstitials, tap coordinates or dump page data.
        XCTFail(editing ? "No editable Safari address field" : "No visible Safari address control")
        throw NSError(domain: "Probe", code: 1)
    }

    @MainActor
    private func openLoopback(path: String) throws -> XCUIApplication {
        let url = "http://127.0.0.1:__HTTP_PORT__/" + path
        guard let parsed = URLComponents(string: url), let port = parsed.port,
              (1024...65535).contains(port), path == "" || path == "preflight",
              url == "http://127.0.0.1:\(port)/" + path else {
            throw NSError(domain: "Invalid fixture URL", code: 2)
        }
        mark("safariinit")
        let safari = XCUIApplication(bundleIdentifier: "com.apple.mobilesafari")
        mark("launch")
        safari.launch()
        XCTAssertTrue(safari.wait(for: .runningForeground, timeout: 25))
        mark("foreground")
        let control = try address(safari, editing: false)
        mark("address")
        control.tap()
        let input = try address(safari, editing: true)
        // Safari can restore the previous preflight tab on the same disposable device.
        // Only clear the address field; never type the restored value anywhere.
        if let value = input.value as? String, value != input.placeholderValue, !value.isEmpty {
            input.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: value.utf16.count))
        }
        input.typeText(url)
        // Never submit an autocomplete/search result or a partial address.
        guard input.value as? String == url else {
            XCTFail("Safari did not retain the literal URL")
            throw NSError(domain: "Fixture URL was altered", code: 3)
        }
        mark("entered")
        input.typeText("\n")
        mark("submitted")
        return safari
    }

    @MainActor
    func testHTTPPreflight() throws {
        mark("entry")
        continueAfterFailure = false
        let safari = try openLoopback(path: "preflight")
        let marker = safari.webViews.staticTexts["Probe HTTP preflight ready"]
        XCTAssertTrue(marker.waitForExistence(timeout: 25))
        XCTAssertTrue(marker.isHittable)
        mark("preflight")
    }

    @MainActor
    func testDeniedBootstrap() throws {
        mark("entry")
        continueAfterFailure = false
        let safari = try openLoopback(path: "")

        for (label, phase) in [("Probe HTTP ready", "http"), ("Probe HTTPS ready", "https")] {
            let link = safari.webViews.links[label]
            XCTAssertTrue(link.waitForExistence(timeout: 25))
            XCTAssertTrue(link.isHittable)
            mark(phase)
            link.tap()
        }
        let notice = safari.webViews.staticTexts.matching(
            NSPredicate(format: "label CONTAINS %@", "未获得续聊权限")).firstMatch
        XCTAssertTrue(notice.waitForExistence(timeout: 25))
        XCTAssertTrue(notice.isHittable)
        XCTAssertTrue(safari.webViews.links["打开配对页"].isHittable)
        mark("denied")
    }
}
