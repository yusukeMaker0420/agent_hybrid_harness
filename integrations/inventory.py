"""Print a CSV of installed runtime dependencies. Run in a full installation."""

import csv
import sys
from importlib.metadata import distribution

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def collect(extra: str) -> dict[str, set[str]]:
    root = "guarded-ai-dev-harness"
    parents: dict[str, set[str]] = {}
    pending = [(root, extra)]
    seen = set()
    while pending:
        name, feature = pending.pop()
        if (name, feature) in seen:
            continue
        seen.add((name, feature))
        for raw in distribution(name).requires or []:
            requirement = Requirement(raw)
            if requirement.marker and not requirement.marker.evaluate({"extra": feature}):
                continue
            key = canonicalize_name(requirement.name)
            installed = distribution(key)
            if not requirement.specifier.contains(installed.version):
                raise ValueError(f"{name} requires {raw}, found {installed.version}")
            parents.setdefault(key, set()).add(name)
            pending.extend((key, child) for child in {""} | requirement.extras)
    return parents


def main() -> None:
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("package", "version", "group", "relation", "license_metadata", "required_by"))
    core, docs, visual, full = (collect(group) for group in ("", "docs", "visual", "full"))
    for name, parents in sorted(full.items()):
        dep = distribution(name)
        meta = dep.metadata
        label = meta.get("License-Expression") or meta.get("License")
        if not label or label == "UNKNOWN" or "\n" in label:
            label = (
                " / ".join(
                    item.split(" :: ")[-1]
                    for item in meta.get_all("Classifier", [])
                    if item.startswith("License :: ")
                )
                or "CHECK LICENSE FILE"
            )
        group = (
            "core"
            if name in core
            else "+".join(
                key for key, packages in (("docs", docs), ("visual", visual)) if name in packages
            )
        )
        relation = "direct" if "guarded-ai-dev-harness" in parents else "transitive"
        writer.writerow(
            (name, dep.version, group or "full", relation, label, " ".join(sorted(parents)))
        )


if __name__ == "__main__":
    main()
