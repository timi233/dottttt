#if !targetEnvironment(simulator)
#error("Disposable iOS Simulator only")
#endif
import SwiftUI

@main struct Harness: App {
    var body: some Scene {
        WindowGroup {
            Text("Local XCTest foreground ready")
                .accessibilityIdentifier("pa-runner-fixture-visible")
                .padding()
        }
    }
}
