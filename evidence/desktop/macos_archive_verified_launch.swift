// Candidate only. Linked into the trusted host at build time. The desktop does not
// dlopen a helper supplied by a workspace, look up a launcher on PATH, or compile.
// Native gate 159137280260 observed a wrong pin launch/publication. Foundation
// launchRequirement alone is therefore NOT a verified enforcement boundary.
// The added Security checks are synthetic-candidate defense in depth, not proof
// of an atomic pre-execution or socket-peer identity guarantee.
import Foundation
import LightweightCodeRequirements
import Security

private final class Run {
    let process = Process()
    let done = DispatchSemaphore(value: 0)
    let requirement: SecRequirement
    init(_ requirement: SecRequirement) { self.requirement = requirement }
}

// Synthetic CI builds can expose only the most recent fixed stage number and
// OSStatus (or a numeric NSError code for throwing APIs). There is no logging,
// pathname, code hash, permission change, bypass or output in ordinary builds.
#if PA_FIXTURE_DIAGNOSTIC
private let fixtureDiagnosticLock = NSLock()
private var fixtureStage: Int32 = 0
private var fixtureStatus: Int32 = 0
private func recordStage(_ stage: Int32, _ status: Int32 = 0) {
    fixtureDiagnosticLock.lock()
    fixtureStage = stage
    fixtureStatus = status
    fixtureDiagnosticLock.unlock()
}
private func recordErrorStage(_ stage: Int32, _ error: Error) {
    recordStage(stage, Int32(clamping: (error as NSError).code))
}
@_cdecl("pa_archive_fixture_stage_v1")
public func paArchiveFixtureStage(_ stage: UnsafeMutablePointer<Int32>?,
                                  _ status: UnsafeMutablePointer<Int32>?) {
    guard let stage = stage, let status = status else { return }
    fixtureDiagnosticLock.lock()
    stage.pointee = fixtureStage
    status.pointee = fixtureStatus
    fixtureDiagnosticLock.unlock()
}
#else
private func recordStage(_ stage: Int32, _ status: Int32 = 0) {}
private func recordErrorStage(_ stage: Int32, _ error: Error) {}
#endif

// The expected hash is supplied by the independently sealed fixture/build,
// never computed from the file chosen for this invocation. A real developer
// signing identity/dependency policy is a separate, unsatisfied release gate.
private func strictRequirement(_ expected: Data) -> SecRequirement? {
    let hex = expected.map { String(format: "%02x", $0) }.joined()
    var requirement: SecRequirement?
    let status = SecRequirementCreateWithString("cdhash H\"\(hex)\"" as CFString,
                                                SecCSFlags(), &requirement)
    recordStage(2, status)
    guard status == errSecSuccess else { return nil }
    if requirement == nil { recordStage(3) }
    return requirement
}

private func checkStatic(_ url: URL, _ expected: Data,
                         _ requirement: SecRequirement) -> Bool {
    var candidate: SecStaticCode?
    let createStatus = SecStaticCodeCreateWithPath(url as CFURL, SecCSFlags(), &candidate)
    recordStage(4, createStatus)
    guard createStatus == errSecSuccess else { return false }
    guard let candidate = candidate else { recordStage(5); return false }
    let verifyStatus = SecStaticCodeCheckValidity(candidate,
        SecCSFlags(rawValue: UInt32(kSecCSStrictValidate)), requirement)
    recordStage(6, verifyStatus)
    guard verifyStatus == errSecSuccess else { return false }
    var details: CFDictionary?
    let infoStatus = SecCodeCopySigningInformation(candidate,
        SecCSFlags(rawValue: UInt32(kSecCSSigningInformation)), &details)
    recordStage(7, infoStatus)
    guard infoStatus == errSecSuccess else { return false }
    guard let fields = details as? [String: Any],
          let hash = fields[kSecCodeInfoUnique as String] as? Data
    else { recordStage(8); return false }
    recordStage(9)
    return hash == expected
}

// Do not give the new process anything private: dir capabilities and plaintext
// remain in the parent until the pinned program acknowledges its private socket.
@_cdecl("pa_archive_launch_v1")
public func paArchiveLaunch(_ path: UnsafePointer<CChar>?, _ pin: UnsafePointer<UInt8>?,
                            _ fd: Int32) -> UnsafeMutableRawPointer? {
    recordStage(1)
    guard #available(macOS 14.4, *), let path = path, let pin = pin, fd >= 3,
          let name = String(validatingUTF8: path), name.hasPrefix("/"),
          URL(fileURLWithPath: name).lastPathComponent == "macos_archive_capability_writer"
    else { return nil }
    let expected = Data(bytes: pin, count: 20)
    let url = URL(fileURLWithPath: name)
    guard let requirement = strictRequirement(expected),
          checkStatic(url, expected, requirement)
    else { return nil }
    let run = Run(requirement)
    do {
        run.process.launchRequirement = try LaunchCodeRequirement.allOf { CodeDirectoryHash(expected) }
    } catch {
        recordErrorStage(10, error)
        return nil
    }
    do {
        run.process.executableURL = url
        run.process.arguments = []
        run.process.environment = ["LC_ALL": "C"]
        run.process.currentDirectoryURL = URL(fileURLWithPath: "/", isDirectory: true)
        run.process.standardInput = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
        run.process.standardOutput = FileHandle.nullDevice
        run.process.standardError = FileHandle.nullDevice
        let done = run.done
        run.process.terminationHandler = { _ in done.signal() }
        try run.process.run()
        recordStage(12)
        return Unmanaged.passRetained(run).toOpaque()
    } catch {
        recordErrorStage(11, error)
        return nil
    }
}

// This is a *dynamic guest* check. It must not query the helper's current
// pathname in place of a running guest. No process signal, release or retry.
// The lifetime checks are conservative but not a kernel-held peer audit token
// or proof that no code executed/forked before attestation. In particular, the
// earlier unexpected launchRequirement result remains an ordinary release NO-GO.
@_cdecl("pa_archive_attest_v1")
public func paArchiveAttest(_ raw: UnsafeMutableRawPointer?) -> Int32 {
    recordStage(20)
    guard let raw = raw else { return 12 }
    let run = Unmanaged<Run>.fromOpaque(raw).takeUnretainedValue()
    guard run.process.isRunning else { recordStage(21); return 12 }
    let pid = run.process.processIdentifier
    guard pid > 0, run.process.isRunning else { recordStage(22); return 12 }
    var guest: SecCode?
    let attributes = [kSecGuestAttributePid as String: NSNumber(value: pid)] as CFDictionary
    let guestStatus = SecCodeCopyGuestWithAttributes(nil, attributes, SecCSFlags(), &guest)
    recordStage(23, guestStatus)
    guard guestStatus == errSecSuccess else { return 12 }
    guard let guest = guest else { recordStage(24); return 12 }
    let liveStatus = SecCodeCheckValidity(guest, SecCSFlags(), run.requirement)
    recordStage(25, liveStatus)
    guard liveStatus == errSecSuccess else { return 12 }
    guard run.process.isRunning, run.process.processIdentifier == pid
    else { recordStage(26); return 12 }
    recordStage(27)
    return 0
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

// Lifetime experiment ONLY. This flag is never used by the ordinary bridge,
// product build or v1 tests. The signed disposable marker fixture has only an
// empty socket, no workspace, directory rights, archive packet or user data.
// A ticket does not expose a Run pointer and cannot be passed to finish_v1.
// This is not a directory lease coordinator or an installed API.
#if PA_ARCHIVE_TIMEOUT_FIXTURE
private let timeoutFixtureLock = NSLock()
private var timeoutFixtureLast: UInt64 = 0
private var timeoutFixtureOwner: Run?
private var timeoutFixtureWaiting = false

@_cdecl("pa_archive_timeout_fixture_launch_v2")
public func paArchiveTimeoutFixtureLaunch(_ path: UnsafePointer<CChar>?,
                                          _ pin: UnsafePointer<UInt8>?,
                                          _ fd: Int32) -> UInt64 {
    timeoutFixtureLock.lock()
    defer { timeoutFixtureLock.unlock() }
    // One live or unobserved child at a time. Never wrap a consumed ticket or
    // replace an older retained Run merely because the caller stopped waiting.
    guard timeoutFixtureOwner == nil, timeoutFixtureLast < UInt64.max,
          let raw = paArchiveLaunch(path, pin, fd)
    else { return 0 }
    timeoutFixtureOwner = Unmanaged<Run>.fromOpaque(raw).takeRetainedValue()
    timeoutFixtureLast += 1
    return timeoutFixtureLast
}

@_cdecl("pa_archive_timeout_fixture_attest_v2")
public func paArchiveTimeoutFixtureAttest(_ ticket: UInt64) -> Int32 {
    timeoutFixtureLock.lock()
    defer { timeoutFixtureLock.unlock() }
    guard ticket != 0, ticket == timeoutFixtureLast,
          !timeoutFixtureWaiting, let run = timeoutFixtureOwner
    else { return 12 }
    // This temporary borrow cannot escape the locked scope. No v1 handle has
    // been returned to the test caller. Use the original live identity check.
    return paArchiveAttest(Unmanaged.passUnretained(run).toOpaque())
}

// Outcome is separate from the Process exit code. 0 = verified .exit, 1 =
// deadline/pending, 2 = verified non-.exit termination, 3 = invalid/busy.
// Only 0 or 2 writes status AND consumes this exact ticket. There is no
// signal, PID lookup, retry, replacement, file removal or timeout finalizer.
@_cdecl("pa_archive_timeout_fixture_wait_v2")
public func paArchiveTimeoutFixtureWait(_ ticket: UInt64, _ milliseconds: Int32,
                                        _ status: UnsafeMutablePointer<Int32>?) -> Int32 {
    guard let status = status else { return 3 }
    timeoutFixtureLock.lock()
    guard ticket != 0, ticket == timeoutFixtureLast,
          !timeoutFixtureWaiting, let run = timeoutFixtureOwner
    else {
        timeoutFixtureLock.unlock()
        return 3
    }
    timeoutFixtureWaiting = true
    timeoutFixtureLock.unlock()

    let bounded = min(20000, max(0, Int(milliseconds)))
    // The retained, exact Process termination handler signals this semaphore.
    // A timed-out wait does not consume its eventual signal or release Run.
    let finished = run.done.wait(timeout: .now() + .milliseconds(bounded)) == .success

    timeoutFixtureLock.lock()
    defer {
        timeoutFixtureWaiting = false
        timeoutFixtureLock.unlock()
    }
    guard finished else { return 1 }
    let outcome: Int32 = run.process.terminationReason == .exit ? 0 : 2
    status.pointee = run.process.terminationStatus
    timeoutFixtureOwner = nil
    return outcome
}
#endif
