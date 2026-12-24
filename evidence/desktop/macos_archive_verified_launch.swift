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

// The expected hash is supplied by the independently sealed fixture/build,
// never computed from the file chosen for this invocation. A real developer
// signing identity/dependency policy is a separate, unsatisfied release gate.
private func strictRequirement(_ expected: Data) -> SecRequirement? {
    let hex = expected.map { String(format: "%02x", $0) }.joined()
    var requirement: SecRequirement?
    guard SecRequirementCreateWithString("cdhash H'\(hex)'" as CFString,
                                          SecCSFlags(), &requirement) == errSecSuccess
    else { return nil }
    return requirement
}

private func checkStatic(_ url: URL, _ expected: Data,
                         _ requirement: SecRequirement) -> Bool {
    var candidate: SecStaticCode?
    guard SecStaticCodeCreateWithPath(url as CFURL, SecCSFlags(), &candidate) == errSecSuccess,
          let candidate = candidate,
          SecStaticCodeCheckValidity(candidate,
              SecCSFlags(rawValue: UInt32(kSecCSStrictValidate)), requirement) == errSecSuccess
    else { return false }
    var details: CFDictionary?
    guard SecCodeCopySigningInformation(candidate,
            SecCSFlags(rawValue: UInt32(kSecCSSigningInformation)), &details) == errSecSuccess,
          let fields = details as? [String: Any],
          let hash = fields[kSecCodeInfoUnique as String] as? Data
    else { return false }
    return hash == expected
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
    let expected = Data(bytes: pin, count: 20)
    let url = URL(fileURLWithPath: name)
    guard let requirement = strictRequirement(expected),
          checkStatic(url, expected, requirement)
    else { return nil }
    let run = Run(requirement)
    do {
        run.process.launchRequirement = try LaunchCodeRequirement.allOf { CodeDirectoryHash(expected) }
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
        return Unmanaged.passRetained(run).toOpaque()
    } catch { return nil }
}

// This is a *dynamic guest* check. It must not query the helper's current
// pathname in place of a running guest. No process signal, release or retry.
// The lifetime checks are conservative but not a kernel-held peer audit token
// or proof that no code executed/forked before attestation. In particular, the
// earlier unexpected launchRequirement result remains an ordinary release NO-GO.
@_cdecl("pa_archive_attest_v1")
public func paArchiveAttest(_ raw: UnsafeMutableRawPointer?) -> Int32 {
    guard let raw = raw else { return 12 }
    let run = Unmanaged<Run>.fromOpaque(raw).takeUnretainedValue()
    guard run.process.isRunning else { return 12 }
    let pid = run.process.processIdentifier
    guard pid > 0, run.process.isRunning else { return 12 }
    var guest: SecCode?
    let attributes = [kSecGuestAttributePid as String: NSNumber(value: pid)] as CFDictionary
    guard SecCodeCopyGuestWithAttributes(nil, attributes, SecCSFlags(), &guest) == errSecSuccess,
          let guest = guest,
          SecCodeCheckValidity(guest, SecCSFlags(), run.requirement) == errSecSuccess,
          run.process.isRunning, run.process.processIdentifier == pid
    else { return 12 }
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
