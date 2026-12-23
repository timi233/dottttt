"""Offline launch-boundary diagnostics; no driver, CLI, simulator or workflow entry."""
from hashlib import sha256
from pathlib import Path
from . import ios_xctest_foreground_probe as archive

# The original archived source is never edited or rerun. Make a private staged
# copy and insert flush-only observations; none replace, remove, or relax a wait.
_RUNNER = "b6634d803dab81731dad1f5e6ffb98e6bdfd51d8f6dcc2eace1775b950213bfa"
_DETAIL = "PA_XCTEST_STEP:"
_POINTS = (
    ("        let app = XCUIApplication()", "creating_app"),
    ("        app.launch()", "calling_launch"),
    ("        guard app.wait(for: .runningForeground, timeout: 15) else {", "launch_returned"),
    ('            XCTFail("Synthetic host app did not become foreground")', "foreground_wait_failed"),
    ('        let marker = app.staticTexts["pa-runner-fixture-visible"]', "locating_marker"),
    ("        guard marker.waitForExistence(timeout: 10), marker.isHittable,", "checking_marker"),
    ('            XCTFail("Exact visible synthetic marker unavailable")', "marker_unavailable"),
)
_PASS_ORDER = ("entry", "creating_app", "calling_launch", "launch_returned",
               "foreground", "locating_marker", "checking_marker", "visible")
_FAILURE = {"launch_returned": "foreground_wait_failed", "checking_marker": "marker_unavailable"}
_NEXT = {None: "case_entry", "entry": "begin_app_creation", "creating_app": "app_creation_return",
         "calling_launch": "synchronous_launch_return", "launch_returned": "foreground_wait_result",
         "foreground": "begin_marker_lookup", "locating_marker": "marker_lookup_return",
         "checking_marker": "marker_wait_and_checks", "visible": "xctest_case_pass_record"}


def stage(folder):
    """Stage a source candidate only. Caller supplies a new, empty scratch folder."""
    folder = Path(folder)
    if not folder.is_dir() or any(folder.iterdir()):
        raise ValueError("expected empty staging directory")
    project = archive._stage_project(folder)
    path = folder / "RunnerUITests.swift"
    original = path.read_bytes()
    if sha256(original).hexdigest() != _RUNNER:
        raise ValueError("archived fixture changed")
    rows = original.decode("utf-8").splitlines(keepends=True)
    for anchor, name in _POINTS:
        if rows.count(anchor + "\n") != 1:
            raise ValueError("expected unique native operation")
        idx = rows.index(anchor + "\n")
        indent = anchor[:len(anchor) - len(anchor.lstrip())]
        rows.insert(idx, f'{indent}print("{_DETAIL}{name}"); fflush(stdout)\n')
    path.write_bytes("".join(rows).encode("utf-8"))
    return project


def classify(output, process_status):
    """Return only bounded enums. A last observed phase never proves a crash."""
    if not isinstance(output, bytes) or len(output) > archive._BOUND or process_status not in (
            "deadline", "ok", "child_exit"):
        return {"scope": "unusable"}
    active = started = passed = False
    seen = []
    for raw in output.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if line.startswith("Test Case "):
            found = archive._CASE.fullmatch(line)
            if found and found[1] == "started." and not started:
                active = started = True
            elif found and found[1].startswith("passed ") and active and tuple(seen) == _PASS_ORDER:
                active, passed = False, True
            elif (active and " failed (" in line
                  and archive._CASE.fullmatch(line.replace(" failed (", " passed (", 1))):
                active = False
            else:
                return {"scope": "unusable"}
        elif line.startswith("Test Suite ") and active:
            return {"scope": "unusable"}
        elif line.startswith((archive._MARK, _DETAIL)):
            if not active:
                return {"scope": "unusable"}
            detail = line.startswith(_DETAIL)
            name = line[len(_DETAIL) if detail else len(archive._MARK):]
            if (name in archive._EXPECTED) == detail:
                return {"scope": "unusable"}
            last = seen[-1] if seen else None
            if ((len(seen) < len(_PASS_ORDER) and name == _PASS_ORDER[len(seen)]
                 and last not in _FAILURE.values()) or (last in _FAILURE and _FAILURE[last] == name)):
                seen.append(name)
            else:
                return {"scope": "unusable"}
    last = seen[-1] if seen else None
    if last in _FAILURE.values():
        next_step = "native_check_reported_false"
    elif not started:
        next_step = "xctest_case_start"
    else:
        next_step = "none" if passed else _NEXT[last]
    return {"scope": "selected_fixture", "process": process_status, "last_observed": last,
            "next_unconfirmed": next_step,
            "fixture_case_pass_observed": passed and process_status == "ok"}
