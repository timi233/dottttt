"""Run only the opt-in inline Word browser case; unavailable evidence fails."""
import os
from pathlib import Path
import sys
import unittest


CASE = ("evidence.browser.test_inline_attachment_composer.InlineAttachmentComposer."
        "test_word_and_text_stay_in_chat_and_resume_the_original_last_word")
BROWSER_NAMES = frozenset({
    "chrome", "chrome.exe", "chromium", "chromium-browser", "chromium.exe",
    "google-chrome", "google chrome", "google chrome for testing",
    "msedge", "msedge.exe", "microsoft edge",
})


def browser_binary(value):
    if not value:
        raise ValueError("CHROME is required; no browser was run")
    requested = Path(value)
    if not requested.is_absolute() or value.startswith(("//", "\\\\")):
        raise ValueError("CHROME must be an absolute local browser binary path")
    binary = requested.resolve(strict=True)
    if (not binary.is_file() or binary.name.casefold() not in BROWSER_NAMES
            or not os.access(binary, os.X_OK)):
        raise ValueError("CHROME must identify an executable Chromium/Chrome/Edge binary")
    with binary.open("rb") as stream:
        magic = stream.read(4)
    if os.name == "nt":
        native = magic.startswith(b"MZ")
    elif sys.platform == "darwin":
        native = magic in {
            b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
        }
    else:
        native = magic == b"\x7fELF"
    if not native:
        raise ValueError("CHROME must be the native browser binary, not a launcher script")
    return binary


def main():
    try:
        binary = browser_binary(os.environ.get("CHROME"))
    except (ValueError, OSError, RuntimeError) as error:
        print(f"Browser preflight failed: {error}", file=sys.stderr)
        return 2
    os.environ["CHROME"] = str(binary)
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromName(CASE)
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        return 1
    cases = list(suite)
    if len(cases) != 1 or cases[0].id() != CASE:
        print("Expected exactly the inline Word browser case; nothing was run", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if (result.wasSuccessful() and result.testsRun == 1
            and not result.skipped and not result.expectedFailures):
        return 0
    print("Inline Word browser evidence requires one run, zero skips, and no failures", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
