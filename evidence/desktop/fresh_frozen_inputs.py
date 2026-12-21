"""Reviewable inputs for the *planned* isolated first-run QA onedir.

These are data, not a command builder, complete module dependency list or spec.
No entry or output exists because of this module. The four direct adapter
pins cover only the identified Python source bytes, not any transitive import,
freezer, bootloader, runtime hook, resource, or application behavior.
"""
from dataclasses import dataclass
from hashlib import sha256

from evidence.desktop.fresh_frozen_plan import ADAPTERS, PLAN, OnedirPlan, validate_plan


# Source review point, not the revision of a built or running program.
REVIEWED_AT = "f96d3f82df9fe1a8bc21aebdba6e9a353333da3b"
INPUTS_ONLY = "direct_adapter_bytes_match_entry_not_reviewed"


@dataclass(frozen=True, slots=True)
class AdapterSource:
    module: str
    size: int
    sha256: str

    @property
    def path(self):
        return self.module + ".py"


_DIRECT = (
    AdapterSource("windows_fresh_desktop_supervisor", 3432,
                  "bf52daca7a9bd3be6ba1b9c49955b957f29f8c321a874a9e59d40e8f7144724e"),
    AdapterSource("windows_launcher", 44908,
                  "4077e3993860572b8f09b11082c8afc3681c8d5036d4da5286205e9ea22085d1"),
    AdapterSource("windows_ordinary_fresh_storage", 11396,
                  "862e6c125cd799e2831bc95e2227a61845a3141c622e17691984ba54176c7098"),
    AdapterSource("windows_ordinary_owned_runtime", 10310,
                  "6b8b59f612289e4f6c2649c45b4ec1da790835c90d86daa02a2cc4395fd9a2c1"),
)


@dataclass(frozen=True, slots=True)
class PlannedInputs:
    # Relative strings interpreted only as data for review at checkout root.
    # No program, interpreter, shell command, runnable entry bytes or fallback.
    reserved_entry: str
    mode_options: tuple[str, ...]
    path_and_name_options: tuple[tuple[str, str], ...]
    hidden_imports: tuple[tuple[str, str], ...]
    direct_sources: tuple[AdapterSource, ...]


def describe_inputs(plan: OnedirPlan = PLAN) -> PlannedInputs:
    validate_plan(plan)
    if tuple(row.module for row in _DIRECT) != ADAPTERS:
        raise ValueError("adapter_source_review_required")
    return PlannedInputs(
        plan.entry_source, ("--onedir", "--windowed"),
        (("--name", plan.name), ("--distpath", plan.distribution),
         ("--workpath", plan.work), ("--specpath", plan.spec),
         ("--paths", "."), ("--contents-directory", plan.contents_directory)),
        tuple(("--hidden-import", row.module) for row in _DIRECT), _DIRECT,
    )


def check_direct_sources(files: tuple[tuple[str, bytes], ...], *, plan: OnedirPlan = PLAN) -> str:
    """Check *only* the four reviewed direct adapter blobs already in memory.

    files is the chosen build-input subset, not a directory inventory. An
    absent reserved entry in this subset does not attest absence on disk.
    A future entry needs separate review; this gate must never accept one,
    execute it, or return a build/installation/launch verdict.
    """
    desc = describe_inputs(plan)
    if type(files) is not tuple or len(files) > len(_DIRECT) + 1:
        raise ValueError("input_set_mismatch")
    expected = {row.path: row for row in desc.direct_sources}
    seen = set()
    for item in files:
        if (type(item) is not tuple or len(item) != 2 or type(item[0]) is not str
                or type(item[1]) is not bytes):
            raise ValueError("invalid_source_item")
        path, data = item
        if path == desc.reserved_entry:
            raise ValueError("entry_source_not_reviewed")
        if path not in expected or path in seen:
            raise ValueError("input_set_mismatch")
        ref = expected[path]
        if len(data) != ref.size or sha256(data).hexdigest() != ref.sha256:
            raise ValueError("direct_source_changed")
        seen.add(path)
    if seen != expected.keys():
        raise ValueError("input_set_mismatch")
    return INPUTS_ONLY
