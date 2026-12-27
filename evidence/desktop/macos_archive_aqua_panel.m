// Source-only hosted fixture. The panel process has no directory capability.
// A modal return supplies a display hint, not authority to open any URL.
#import <AppKit/AppKit.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static bool env_is(const char *name, const char *value) {
    const char *s = getenv(name);
    return s && !strcmp(s, value);
}

static bool fixture_parent(const char *path) {
    char root[PATH_MAX], prefix[PATH_MAX], actual[PATH_MAX];
    const char *temp = getenv("RUNNER_TEMP");
    struct stat info;
    if (!temp || !realpath(temp, root) || strnlen(path, PATH_MAX) == PATH_MAX)
        return false;
    int n = snprintf(prefix, sizeof(prefix), "%s/pa-aqua-panel.", root);
    return n > 0 && n < (int)sizeof(prefix) &&
        !strncmp(path, prefix, (size_t)n) && realpath(path, actual) && !strcmp(path, actual) &&
        !lstat(path, &info) && S_ISDIR(info.st_mode) &&
        info.st_uid == geteuid() && (info.st_mode & 07777) == 0700;
}

static bool visible_modal(NSOpenPanel *p) {
    // Some OS versions delegate the panel to a remote process. Do not use
    // global events or accessibility APIs as a fallback on such systems.
    return [NSApp modalWindow] == p && [NSApp keyWindow] == p &&
        p.isVisible && p.isKeyWindow && p.windowNumber > 0;
}

static bool post_key(NSOpenPanel *p, unsigned short code, NSString *chars) {
    if (!visible_modal(p)) return false;
    for (int down = 1; down >= 0; --down) {
        NSEvent *event = [NSEvent keyEventWithType:(down ? NSEventTypeKeyDown : NSEventTypeKeyUp)
            location:NSZeroPoint modifierFlags:0 timestamp:NSProcessInfo.processInfo.systemUptime
            windowNumber:p.windowNumber context:nil characters:chars
            charactersIgnoringModifiers:chars isARepeat:NO keyCode:code];
        if (!event) return false;
        // App-local event queue of this visible key modal. No CGEvent,
        // external PID, default-button invocation or forced modal response.
        [NSApp postEvent:event atStart:NO];
    }
    return true;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 3 || !geteuid() || getuid() != geteuid() ||
            !env_is("GITHUB_ACTIONS","true") || !env_is("RUNNER_OS","macOS") ||
            !env_is("RUNNER_ENVIRONMENT","github-hosted") ||
            !env_is("DOT_RUNNER_KIND","github-hosted") ||
            !fixture_parent(argv[1])) return 20;
        bool cancel = !strcmp(argv[2],"cancel");
        if (!cancel && strcmp(argv[2],"choose")) return 20;
        NSString *parent = [[NSFileManager defaultManager]
            stringWithFileSystemRepresentation:argv[1] length:strlen(argv[1])];
        if (!parent) return 20;
        [NSApplication sharedApplication];
        if (![NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory]) return 21;
        [NSApp finishLaunching];
        [NSApp activate];
        NSOpenPanel *panel = [NSOpenPanel openPanel];
        panel.title = @"Dottttt synthetic directory selection";
        panel.message = @"Only an existing synthetic directory is selectable.";
        panel.prompt = @"Choose";
        panel.canChooseFiles = NO;
        panel.canChooseDirectories = YES;
        panel.allowsMultipleSelection = NO;
        panel.canCreateDirectories = NO;
        panel.resolvesAliases = NO;
        panel.showsHiddenFiles = NO;
        panel.treatsFilePackagesAsDirectories = NO;
        // Start in the fixture parent, never preselect the target URL.
        // The sole visible child must be selected through actual panel UI.
        panel.directoryURL = [NSURL fileURLWithPath:parent isDirectory:YES];

        __block int posted = 0;
        __block int ticks = 0;
        NSTimer *driver = [NSTimer timerWithTimeInterval:0.4 repeats:YES block:^(NSTimer *timer) {
            if (++ticks > 20) { // Fail, never force a successful modal return.
                [timer invalidate];
                fprintf(stderr, "PA_AQUA_NO_GO visible_modal_or_response posted=%d\n", posted);
                exit(22);
            }
            if (posted == (cancel ? 1 : 2)) return; // One gesture sequence, no retry.
            if (!visible_modal(panel)) {
                if (posted != 0) exit(23);
                return;
            }
            bool sent = false;
            if (cancel) {
                sent = post_key(panel, 53, @"\033");
            } else if (!posted) {
                unichar key = NSDownArrowFunctionKey;
                sent = post_key(panel, 125, [NSString stringWithCharacters:&key length:1]);
            } else {
                sent = post_key(panel, 36, @"\r");
            }
            if (!sent) exit(23);
            ++posted;
        }];
        [[NSRunLoop currentRunLoop] addTimer:driver forMode:NSModalPanelRunLoopMode];
        NSModalResponse answer = [panel runModal];
        [driver invalidate];
        if (cancel && posted == 1 && answer == NSModalResponseCancel) {
            puts("PA_AQUA_CANCEL");
            return 0;
        }
        if (cancel || posted != 2 || answer != NSModalResponseOK) return 24;
        // Read only the genuine modal result. No URL assignment, alias
        // resolution, file operation, metadata query or directory traversal.
        NSArray<NSURL *> *urls = panel.URLs;
        if (urls.count != 1 || !urls.firstObject.isFileURL ||
            urls.firstObject.host.length) return 25;
        const char *hint = urls.firstObject.fileSystemRepresentation;
        if (!hint || hint[0] != '/' || strnlen(hint, PATH_MAX) == PATH_MAX ||
            strchr(hint, '\n') || strchr(hint, '\r')) return 25;
        printf("PA_AQUA_SELECTED\n%s\n", hint);
        return 0;
    }
}
