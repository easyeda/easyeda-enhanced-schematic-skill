"""Offline guards for a single, independently stored, unwired copy."""
from pathlib import Path
import stat

from folder_sources import map_copies


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                    & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def project_file(path):
    require(isinstance(path, Path) and path.is_absolute() and path.is_file()
            and path.suffix.lower() == ".eprj3", "invalid-project-path")
    require(not linked(path) and not linked(path.parent)
            and path.resolve(strict=True) == path, "linked-project-path")
    return path.resolve(strict=True)


def folder_page(project, original, new_project, target, plan):
    """Fail before invoking a mutation. Never follow directory links in sch/."""
    copy = project_file(project)
    require(copy.stat().st_nlink == 1, "shared-project-file")
    require((original is not None) != new_project, "specify-original-or-new-project")
    keys = ("project", "schematic", "page")
    require(all(target.get(k) for k in (*keys, "tab")) and target.get("pages") == 1,
            "incomplete-or-multipage-target")
    bound = plan["target"]
    if new_project:
        require(not any(k in bound for k in keys), "new-project-needs-name-target")
        keys = tuple(k + "Name" for k in keys)
    else:
        source = project_file(original)
        require(not copy.samefile(source) and not copy.parent.samefile(source.parent)
                and not copy.parent.is_relative_to(source.parent)
                and not source.parent.is_relative_to(copy.parent), "shared-project-directory")
    require(all(bound.get(k) and bound[k] == target.get(k) for k in keys),
            "plan-target-mismatch")
    sch = copy.parent / "sch"
    require(sch.is_dir() and not linked(sch), "missing-or-linked-sch")
    queue, pages = [sch], []
    while queue:
        for child in queue.pop().iterdir():
            require(not linked(child) and child.resolve(strict=True).is_relative_to(sch),
                    "linked-sch-entry")
            if child.is_dir():
                queue.append(child)
            else:
                require(child.is_file() and child.stat().st_nlink == 1, "shared-sch-file")
                if child.suffix.lower() == ".esch2":
                    pages.append(child)
    require(len(pages) == 1, "expected-single-folder-page")
    page = pages[0]
    if not new_project:
        # Also catch a link pointing *from* the source back into the working copy.
        source_sch = source.parent / "sch"
        require(source_sch.is_dir() and not linked(source_sch), "missing-or-linked-original-sch")
        queue = [source_sch]
        while queue:
            for child in queue.pop().iterdir():
                require(not linked(child), "linked-original-sch-entry")
                if child.is_dir():
                    queue.append(child)
                elif child.suffix.lower() == ".esch2":
                    require(not page.samefile(child), "shared-sch-file")
    return page


def inventory(snap, plan, page, *, baseline):
    """Check part identity and pin inventory before editing, not unwired net names."""
    require(snap.get("netGaps") == [], "incomplete-native-netlist")
    parts = [c for c in snap["components"] if c["type"] == "part"]
    refs = [c["designator"] for c in parts]
    require(parts and sorted(refs) == sorted(plan["parts"]), "part-inventory")
    ids = [c.get("uniqueId") for c in parts]
    require(all(ids) and len(set(ids)) == len(ids), "missing-or-duplicate-unique-id")
    for c in parts:
        ref = c["designator"]
        spec, actual = plan["parts"][ref], c.get("native") or {}
        require(all(actual.get(k) and spec.get(k) for k in ("device", "symbol", "footprint", "mpn"))
                and spec.get("libraryUuid") and actual["mpn"] == spec["mpn"],
                "native-identity:" + ref)
        pins = sorted(spec["pinMap"])
        require(pins and all(sorted(p["number"] for p in source) == pins
                             for source in (actual.get("pins", []), c["pins"])),
                "pin-inventory:" + ref)
    return map_copies(snap, plan, page, match_layout=baseline, unwired=baseline)


def local_plan(plan, mapping):
    """Project only source IDs already validated against the selected library."""
    parts = {ref: dict(part, **{k: item["local"] for k, item in mapping["parts"][ref].items()})
             for ref, part in plan["parts"].items()}
    return dict(plan, parts=parts)
