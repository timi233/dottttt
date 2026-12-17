// Hosted-only third lifetime. Launch the copied .app through NSWorkspace,
// not its Mach-O executable. Never look up an app by name to launch or quit.
#import <AppKit/AppKit.h>
#import <dispatch/dispatch.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 4) return 1;
        NSString *identity = @"com.dottttt.local";
        NSURL *bundle = [NSURL fileURLWithPath:@(argv[1]) isDirectory:YES];
        NSURL *binary = [bundle URLByAppendingPathComponent:@"Contents/MacOS/Dottttt"];
        if ([NSRunningApplication runningApplicationsWithBundleIdentifier:identity].count) return 2;

        NSWorkspaceOpenConfiguration *config = [NSWorkspaceOpenConfiguration configuration];
        config.createsNewApplicationInstance = YES;
        config.allowsRunningApplicationSubstitution = NO;
        config.addsToRecentItems = NO;
        config.promptsUserIfNeeded = NO;
        config.arguments = @[@"--db", @(argv[2]), @"--port", @(argv[3])];
        // The parent supplies a minimal synthetic home, not the job environment.
        NSDictionary *env = NSProcessInfo.processInfo.environment;
        config.environment = @{@"HOME": env[@"HOME"], @"TMPDIR": env[@"TMPDIR"],
                               @"XDG_CONFIG_HOME": env[@"XDG_CONFIG_HOME"],
                               @"XDG_DATA_HOME": env[@"XDG_DATA_HOME"],
                               @"XDG_CACHE_HOME": env[@"XDG_CACHE_HOME"],
                               @"XDG_STATE_HOME": env[@"XDG_STATE_HOME"],
                               @"XDG_RUNTIME_DIR": env[@"XDG_RUNTIME_DIR"]};
        [NSWorkspace.sharedWorkspace openApplicationAtURL:bundle configuration:config
            completionHandler:^(NSRunningApplication *app, NSError *error) {
                if (error || app.processIdentifier <= 1 || ![app.bundleIdentifier isEqualToString:identity]
                        || ![app.bundleURL.URLByResolvingSymlinksInPath.path isEqualToString:bundle.path]
                        || ![app.executableURL.URLByResolvingSymlinksInPath.path isEqualToString:binary.path]) {
                    exit(3);
                }
                // Keep the main run loop active for NSRunningApplication
                // updates; the parent closes the pipe after its HTTP checks.
                dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{
                    printf("%d\n", app.processIdentifier);
                    fflush(stdout);
                    if (getchar() != EOF || ![app terminate]) exit(4);
                    for (int i = 0; i < 80 && !app.isTerminated; ++i) {
                        [NSThread sleepForTimeInterval:0.1];
                    }
                    exit(app.isTerminated ? 0 : 5);
                });
            }];
        for (;;) {
            @autoreleasepool {
                [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.2]];
            }
        }
    }
}
