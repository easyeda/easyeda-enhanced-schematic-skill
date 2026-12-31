"""Read one already active EasyEDA Pro schematic through the official desktop CLI."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
from pathlib import Path
from schematic import normalize, load, dump, decode, check_outputs, external_output


def call(exe, *args, code=None):
    proc = subprocess.run([str(exe), *args], input=(code or "").encode("utf8"),
                          capture_output=True, timeout=150 if code else 45,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        response = decode(proc.stdout)
    except ValueError as exc:
        raise RuntimeError(f"CLI returned no usable JSON for {args[0]}") from exc
    if (proc.returncode or not isinstance(response, dict) or response.get("ok") is not True
            or "value" not in response):
        raise RuntimeError(f"CLI {args[0]} failed: {str(response)[:550]}")
    return response["value"]


def probe(exe, session):
    if not exe.is_absolute() or not exe.is_file() or not session.strip() or session.startswith("-"):
        raise ValueError("Provide an absolute CLI executable path and an explicit session ID")
    # Only these independent read-only probes may overlap. Await all three
    # before invoke. Never parallelize editor mutations or consistency barriers.
    with ThreadPoolExecutor(max_workers=3) as pool:
        health = pool.submit(call, exe, "doctor")
        listed = pool.submit(call, exe, "session", "list")
        mode_info = pool.submit(call, exe, "mode", "query", "--session", session)
        doctor = health.result()
        if doctor.get("connected") is not True or doctor.get("versionMatch") is not True:
            raise RuntimeError("Check CLI connection and version")
        sessions = [s for s in listed.result() if str(s["sessionId"]) == session]
        if len(sessions) != 1:
            raise ValueError("No unique matching session")
        info = mode_info.result()
        mode = info.get("mode")
        row = sessions[0]
        # Older read-only clients can omit metadata. Never ignore a contradiction.
        if (not isinstance(mode, str) or not mode.strip()
                or str(info.get("sessionId", session)) != session
                or info.get("status", "alive") != "alive"
                or row.get("status", "alive") != "alive"
                or row.get("mode", mode) != mode):
            raise ValueError("Session ID, mode or status changed during probe")
    return dict(window=session, mode=mode, version=doctor["bridgeVersion"])


def read(exe, session, expected=None, png=False, *, readers=1):
    if type(readers) is not int or readers not in (1, 2, 4):
        raise ValueError("Set readers to 1, 2 or 4")
    env = probe(exe, session)
    if expected is not None and (not isinstance(expected, dict) or
                                 any(expected.get(k) != v for k, v in env.items())):
        raise ValueError("Window, mode or version changed")
    body = "\n".join(Path(__file__).with_name(name).read_text(encoding="utf8")
                     for name in ("visual.js", "snapshot.js"))
    args = json.dumps(dict(expected=expected, png=png, readers=readers), ensure_ascii=False)
    result = call(exe, "invoke", "--session", session, "--timeout", "120000",
                  "--args", args, "--code-file", "-", code=body)
    if expected is None:
        return {**env, **result}
    if {**env, **result["target"]} != expected:
        raise ValueError("Active page changed")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", required=True, type=Path)
    parser.add_argument("--session", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("current").add_argument("target", type=Path, nargs="?")
    cap = sub.add_parser("capture")
    cap.add_argument("target", type=Path)
    cap.add_argument("snapshot", type=Path)
    cap.add_argument("--png", type=Path, help="Native PNG for a single-page schematic")
    cap.add_argument("--readers", type=int, choices=(1,2,4), default=1,
                     help="Bounded simultaneous component reads, default 1 for compatibility")
    a = parser.parse_args()
    if a.action == "current":
        check_outputs(parser, a.target)
        t = read(a.cli, a.session)
        if a.target:
            dump(a.target, t)
        print(json.dumps(t, ensure_ascii=False, indent=2))
        return
    check_outputs(parser, a.snapshot, a.png)
    target = load(a.target)
    if not isinstance(target, dict) or not all(target.get(k) for k in ("project", "schematic", "page", "tab")):
        parser.error("Use the target JSON from current")
    if a.snapshot.exists() or (a.png and (a.png.exists() or a.snapshot.resolve() == a.png.resolve())):
        parser.error("Use distinct, new output paths")
    raw = read(a.cli, a.session, target, bool(a.png), readers=a.readers)
    snapshot = normalize(raw, target)
    if a.png:
        data = base64.b64decode(raw["png"], validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Expected native PNG, got a different file type")
        with external_output(a.png).open("xb") as f:
            f.write(data)
    dump(a.snapshot, snapshot)
    print(json.dumps(snapshot["counts"], ensure_ascii=False))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    main()
