#if !targetEnvironment(simulator)
#error("This empty Xcode target is for a disposable simulator only")
#endif
import SwiftUI

// TEST_TARGET_NAME requires an app dependency, not a wrapper for Safari.
// The test never launches this app or embeds a web view.
@main struct Harness: App {
    var body: some Scene { WindowGroup { Color.clear } }
}
