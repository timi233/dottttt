// Candidate only. Linked into the trusted host at build time. The desktop does not
// dlopen a helper supplied by a workspace, look up a launcher on PATH, or compile.
// macOS 14.4+ enforces the *actual Mach-O at exec*, not an earlier pathname check.
import Foundation
import LightweightCodeRequirements

private final class Run {
    let process = Process()
    let done = DispatchSemaphore(value: 0)
}

// Do not give the new process anything private: dir capabilities and plaintext
// remain in the parent until the pinned program acknowledges its private socket.
@_cdecl("pa_archive_launch_v1")
public func paArchiveLaunch(_ path: UnsafePointer<CChar>?, _ pin: UnsafePointer<UInt8>?,
                            _ fd: Int32) -> UnsafeMutableRawPointer? {
    guard #available(macOS 14.4, *), let path = path, let pin = pin, fd >= 3,
          let name = String(validatingUTF8: path), name.hasPrefix("/"),
          URL(fileURLWithPath: name).lastPathComponent == "macos_archive_capability_writer"
    else { return nil }
    let run = Run()
    do {
        let expected = Data(bytes: pin, count: 20)
        run.process.launchRequirement = try LaunchCodeRequirement.allOf { CodeDirectoryHash(expected) }
        run.process.executableURL = URL(fileURLWithPath: name)
        run.process.arguments = []
        run.process.environment = ["LC_ALL": "C"]
        run.process.currentDirectoryURL = URL(fileURLWithPath: "/", isDirectory: true)
        run.process.standardInput = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
        run.process.standardOutput = FileHandle.nullDevice
        run.process.standardError = FileHandle.nullDevice
        let done = run.done
        run.process.terminationHandler = { _ in done.signal() }
        try run.process.run()
        return Unmanaged.passRetained(run).toOpaque()
    } catch { return nil }
}

// Handle is consumed exactly once; an error is never reason to publish again.
@_cdecl("pa_archive_finish_v1")
public func paArchiveFinish(_ raw: UnsafeMutableRawPointer?, _ milliseconds: Int32) -> Int32 {
    guard let raw = raw else { return 13 }
    let run = Unmanaged<Run>.fromOpaque(raw).takeRetainedValue()
    let bounded = min(20000, max(0, Int(milliseconds)))
    guard run.done.wait(timeout: .now() + .milliseconds(bounded)) == .success else {
        // Parent closes the private socket first. A kernel file operation can
        // still complete after timeout: do not guess "cancelled", signal a PID
        // after a liveness check, retry, or remove a file on the caller's behalf.
        return 13
    }
    return run.process.terminationReason == .exit ? run.process.terminationStatus : 13
}
