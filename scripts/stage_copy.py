"""Stage a single, unwired CLI headless .eprj3 copy. Never edit the source.

Failure can leave a partially edited copy. Keep it isolated and inspect the
receipt before retrying. A verified disk write still requires a separate reopen.
"""
import argparse
import json
from pathlib import Path
from subprocess import TimeoutExpired
import sys
from time import perf_counter

import cli_snapshot
import design_review
import preflight
import safe_draw
from folder_sources import verify_connections
from part_roles import connector_exceptions
from schematic import normalize, dump, check_outputs, external_output
from stage_guard import folder_page, inventory, local_plan, require


ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError,
          TimeoutExpired, OverflowError, IndexError)


def isolated(sessions, session, project, *, expected_mode=None):
    """Session identity only. The independent filesystem checks are in folder_page."""
    matches = [v for v in sessions if v.get("sessionId") is not None and str(v["sessionId"]) == session]
    if len(matches) != 1:
        return False
    m = matches[0]
    if not (m.get("origin") == "cli" and m.get("headless") is True and m.get("status") == "alive"
            and project.is_absolute() and project.is_file() and project.suffix.lower() == ".eprj3"
            and m.get("path") and Path(m["path"]).is_absolute()
            and project.resolve() == Path(m["path"]).resolve()
            and (expected_mode is None or m.get("mode") == expected_mode)):
        return False
    directory = project.resolve().parent
    for other in sessions:
        # An incomplete or closing entry does not prove exclusive access.
        if other is m or not other.get("path"):
            continue
        path = Path(other["path"])
        if (path.resolve().is_relative_to(directory)
                or (path.exists() and project.samefile(path))):
            return False
    return True


def script(name, raw, **extra):
    request = dict(target=raw["target"], body=raw["source"][raw["source"].index("\n"):], **extra)
    return "const input=" + json.dumps(request, ensure_ascii=True, allow_nan=False) + ";\n" + (
        Path(__file__).with_name(name).read_text(encoding="utf8"))


def encode_stage(raw, plan, *, project=None, original=None, new_project=False,
                 baseline=True, progress=None, snapshot=None):
    snap = snapshot if snapshot is not None else normalize(raw, raw["target"])
    if snap["wires"] or any(p["type"] not in ("part", "sheet") for p in snap["components"]):
        if progress is not None:
            progress["reason"] = "not-unwired"
        return None
    page = folder_page(project, original, new_project, raw["target"], plan)
    binding = inventory(snap, plan, page, baseline=baseline)
    if progress and "baselineFileSHA256" in progress:
        require(progress["baselineFileSHA256"] == binding["fileSHA256"], "file-changed-between-batches")
    if any(not r.get("terminal") for r in plan["rc"].values()):
        raise ValueError("missing-rc-terminal")
    draft = safe_draw.prepare(snap, plan, diagnose=True)
    if draft["status"] != "planned":
        if progress is not None:
            progress.update(reason="planning-deferred", diagnostics=draft.get("diagnostics", []))
        return None
    if progress is not None:
        progress.update(layoutMode=draft["layoutMode"], projectedQuality=draft["quality"])
    # A slow planner must not carry a stale file binding into an edit.
    require(page == folder_page(project, original, new_project, raw["target"], plan)
            and binding == inventory(snap, plan, page, baseline=baseline), "folder-changed-during-planning")
    if progress is not None and baseline:
        progress["baselineFileSHA256"] = binding["fileSHA256"]
        progress["baselineBodySHA256"] = snap["bodySHA256"]
    return script("draw_stage.js", raw, draft=draft, rc=plan["rc"], ics=plan["ics"],
                  returns=plan["returns"], connectors=sorted(connector_exceptions(plan)))


def identities(data):
    return {c["id"]: (c.get("uniqueId"), c["designator"], c["rotation"], c["mirror"],
                      *((c.get("native") or {}).get(k) for k in ("mpn", "device", "symbol", "footprint")))
            for c in data["components"] if c["type"] == "part"}


def measured(snap, plan, initial, traces=None):
    """Live visual and pin checks. Saved source identity and DRC remain separate."""
    if (not initial or identities(snap) != initial or not safe_draw.valid_inputs(snap, plan, readback=True)
            or snap.get("netGaps") != []):
        return False
    # Native layout_review includes symbol envelopes, text and wire checks.
    # Repeating the projected-draft pass would visit the same strokes twice.
    if traces is None:
        traces = []
    _, checks = preflight.page_checks(snap, plan, traces)
    if any(checks.values()) or {r["ref"] for r in traces} != set(plan["rc"]):
        return False
    for part in snap["components"]:
        if part["type"] != "part":
            continue
        pins = plan["parts"][part["designator"]]["pinMap"]
        actual = part["native"]["pins"]
        if sorted(pins) != sorted(p["number"] for p in actual):
            return False
        for p in actual:
            rule = pins[p["number"]]
            want = "" if rule.get("nc", rule["net"] == "NC") else rule["net"]
            if (p.get("net") or "") != want:
                return False
    return True


def initial_status(reason):
    return dict(status="deferred", reason=reason, staged=False, changed=0, copyTouched=False,
                copySaved=False, persisted=False, drcPassed=False, diskVerified=False,
                reopenedVerified=False)


def failed(progress, exc):
    # CLI errors may include user project content. Keep only the exception class
    # for those errors, plus the phase already recorded ahead of the call.
    if isinstance(exc, (ValueError, KeyError)):
        progress["detail"] = str(exc)[:250]
    progress["errorType"] = type(exc).__name__
    return progress


def save_checked(exe, session, project, expected, plan, initial, raw, *,
                 original=None, new_project=False, progress=None, readers=1):
    """Verify source identity before save, then actual disk layout and wire records."""
    state = progress if progress is not None else initial_status("save-check")

    def matches():
        return isolated(cli_snapshot.call(exe, "session", "list"), session, project,
                        expected_mode=expected.get("mode"))

    def bound_page():
        return folder_page(project, original, new_project, raw["target"], plan)

    try:
        state["reason"] = "save-target"
        if (expected.get("window") != session or not matches() or
                any(raw["target"].get(k) != expected.get(k) for k in ("project", "page", "schematic", "tab"))):
            return None
        snap = normalize(raw, raw["target"])
        state["reason"] = "pre-save-live-check"
        if not measured(snap, plan, initial):
            return None
        state["reason"] = "pre-save-source"
        page = bound_page()
        mapping = inventory(snap, plan, page, baseline=False)
        if "baselineFileSHA256" in state:
            require(mapping["fileSHA256"] == state["baselineFileSHA256"], "file-changed-before-save")
        # The file need not contain unsaved moves or new power symbols yet.
        # Evaluate the live geometry against the verified local library IDs.
        before = preflight.inspect_page(snap, local_plan(plan, mapping))
        if before["findings"] or {r["ref"] for r in before["rcPaths"]} != set(plan["rc"]):
            state.update(reason="pre-save-preflight", byCode=before.get("byCode", {}))
            return None
        code = script("save_copy.js", raw)
        state["reason"] = "save-binding-changed"
        if (not matches() or page != bound_page()
                or mapping != inventory(snap, plan, page, baseline=False)):
            return None
        state.update(reason="save-invoke", copySaved="unknown")
        receipt = cli_snapshot.call(exe, "invoke", "--session", session, "--timeout", "120000",
                                    "--code-file", "-", code=code)
        saved = receipt.get("saved")
        state.update(copySaved=saved if type(saved) is bool else "unknown",
                     persisted=receipt.get("persisted") is True, drcPassed=receipt.get("drc") is True)
        if (receipt.get("state") != "verified" or not all(receipt.get(k) is True
                for k in ("drc", "saved", "persisted"))):
            state["reason"] = receipt.get("reason") or "save-unconfirmed"
            return None
        state["reason"] = "post-save-binding"
        if not matches() or page != bound_page():
            return None
        after = cli_snapshot.read(exe, session, expected, readers=readers)
        final = normalize(after, after["target"])
        state["reason"] = "post-save-live-check"
        if final["bodySHA256"] != snap["bodySHA256"] or not measured(final, plan, initial):
            return None
        state["reason"] = "post-save-folder-check"
        checks = preflight.inspect_page(final, plan, page)
        if checks["findings"] or checks["rcPaths"] != before["rcPaths"]:
            state["byCode"] = checks.get("byCode", {})
            return None
        evidence = checks["folderEvidence"]
        require(mapping["parts"] == evidence["parts"], "library-changed-during-save")
        state["reason"] = "post-save-connection-check"
        count = verify_connections(page, evidence["fileSHA256"], after["source"], raw["target"]["page"])
        return dict(copySaved=True, drcPassed=True, persisted=True, rcPaths=checks["rcPaths"],
                    diskVerified=True, diskSegments=count, reopenedVerified=False,
                    bodySHA256=final["bodySHA256"], fileSHA256=evidence["fileSHA256"])
    except ERRORS as exc:
        failed(state, exc)
        return None


def run(exe, session, project, expected, plan, *, save_copy=False, original=None, new_project=False, readers=1):
    hold = initial_status("session-mismatch")

    def matches():
        return isolated(cli_snapshot.call(exe, "session", "list"), session, project,
                        expected_mode=expected.get("mode"))

    try:
        if expected.get("window") != session:
            return hold
        seen = set()
        initial = None
        for _ in range(5):
            hold["reason"] = "session-mismatch"
            if not matches():
                return hold
            hold["reason"] = "capture-before-edit"
            raw = cli_snapshot.read(exe, session, expected, readers=readers)
            snap = normalize(raw, raw["target"])
            if initial is None:
                initial = identities(snap)
            if not initial or identities(snap) != initial or snap["bodySHA256"] in seen:
                return dict(hold, reason="identity-changed-or-stalled")
            seen.add(snap["bodySHA256"])
            hold["reason"] = "pre-edit-check"
            code = encode_stage(raw, plan, project=project, original=original, new_project=new_project,
                                baseline=len(seen) == 1, progress=hold, snapshot=snap)
            if not code:
                return hold
            if not matches():
                return dict(hold, reason="session-changed")
            hold.update(reason="drawing-invoke", copyTouched=True if hold["changed"] else "unknown")
            answer = cli_snapshot.call(exe, "invoke", "--session", session, "--timeout", "120000",
                                       "--code-file", "-", code=code)
            changed = answer.get("changed")
            if type(changed) is not int or changed < 0:
                return dict(hold, reason="invalid-edit-receipt")
            hold["changed"] += changed
            hold["copyTouched"] = bool(hold["changed"]) or answer.get("copyTouched", False)
            if answer.get("state") == "remeasure" and changed:
                continue
            if (answer.get("state") != "capture" or not answer.get("wireReadbackBeforeMarkers")
                    or answer.get("rcVerified") != len(plan["rc"]) or not matches()):
                return dict(hold, reason=answer.get("reason") or "invalid-drawing-readback")
            hold["reason"] = "capture-after-edit"
            end = cli_snapshot.read(exe, session, expected, readers=readers)
            final = normalize(end, end["target"])
            traces = []
            if not measured(final, plan, initial, traces):
                return dict(hold, reason="post-edit-check")
            result = dict(hold, **stage_status(answer))
            result.update(placementBatches=len(seen)-1, rcPaths=traces, changed=hold["changed"],
                          nativeInkAndNetsChecked=True, bodySHA256=final["bodySHA256"])
            result.pop("reason", None)
            if save_copy:
                receipt = save_checked(exe, session, project, expected, plan, initial, end,
                                       original=original, new_project=new_project, progress=hold, readers=readers)
                if not receipt:
                    return hold
                result.update(receipt, status="saved-copy")
            return result
        return dict(hold, reason="placement-batch-limit")
    except ERRORS as exc:
        return failed(hold, exc)


def stage_status(answer):
    if answer.get("state") not in ("capture", "remeasure"):
        return dict(initial_status(answer.get("reason") or "held"),
                    changed=answer.get("changed", 0), copyTouched=bool(answer.get("changed")))
    return dict(status=answer["state"], staged=True, needsNativeReview=True,
                **{k: answer[k] for k in ("changed", "segments", "rcVerified", "verifiedLeads",
                                           "labels", "wireReadbackBeforeMarkers") if k in answer})


def authorized_plan(a):
    if a.visual_trial:
        return design_review.decode(a.plan.read_bytes())
    report, plan = design_review.review_loaded(a.plan, a.approval)
    require(report.get("status") == "approved" and plan is not None, "plan-not-approved")
    scopes = report.get("scopes", [])
    require(isinstance(scopes, list) and "draw-copy" in scopes and
            (not a.save_copy or "save-copy" in scopes), "approval-scope")
    path = Path(report.get("copyPath") or "")
    require(path.is_absolute() and path.resolve() == a.copy.resolve(), "approval-copy-mismatch")
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", required=True, type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--copy", required=True, type=Path)
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--original", type=Path, help="Absolute path of the source .eprj3, never edited")
    origin.add_argument("--new-project", action="store_true",
                        help="Explicitly declare a newly created, independent name-bound project")
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--readers", type=int, choices=(1,2,4), default=1,
                        help="Overlap only independent read-only component queries")
    parser.add_argument("--save-copy", action="store_true",
                        help="Request a save only after all checks pass")
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument("--approval", type=Path)
    auth.add_argument("--visual-trial", action="store_true",
                      help="Explicitly requested visual trial only. Never grants design approval.")
    a = parser.parse_args()
    check_outputs(parser, a.output)
    try:
        external_output(a.copy)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    if a.output.suffix.lower() != ".json" or a.output.exists() or not a.output.parent.is_dir():
        parser.error("Use a new .json result in an existing directory")
    if any(p and a.output.resolve().is_relative_to(p.resolve().parent) for p in (a.original, a.copy)):
        parser.error("Keep the result outside project directories")
    started = perf_counter()
    status = initial_status("authorization")
    try:
        plan = authorized_plan(a)
        status["reason"] = "input-binding"
        require(a.cli.is_absolute() and a.cli.is_file() and a.session.strip()
                and not a.session.startswith("-"), "invalid-cli-or-session")
        target = design_review.decode(a.target.read_bytes())
        folder_page(a.copy, a.original, a.new_project, target, plan)
        status = run(a.cli, a.session, a.copy, target, plan, save_copy=a.save_copy,
                     original=a.original, new_project=a.new_project, readers=a.readers)
    except ERRORS as exc:
        failed(status, exc)
    status.update(elapsedMs=round((perf_counter()-started)*1000,2), readers=a.readers)
    dump(a.output, dict(status, visualTrial=a.visual_trial, approvedForProduction=False))
    return int(status["status"] not in ("capture", "saved-copy"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
