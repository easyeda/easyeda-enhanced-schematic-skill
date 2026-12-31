"""Plan independent local sheets in one offline process. Never opens the editor."""
import argparse
import json
import os
from pathlib import Path
import sys

from safe_draw import prepare_files
from schematic import decode, dump, external_output, load, new_output


def work_file(folder, value):
    if not isinstance(value,str) or not value.strip() or ":" in value:
        raise ValueError("Use relative file names in the job directory")
    name=Path(value)
    if (name.anchor or ".." in name.parts or not name.name
            or any(p.endswith((" ", ".")) for p in name.parts)
            or (os.path.isreserved(name) if hasattr(os.path,"isreserved") else name.is_reserved())):
        raise ValueError("Invalid work file name")
    path=folder/name
    if path.is_symlink() or not path.resolve().is_relative_to(folder):
        raise ValueError("Work file leaves the job directory or is a symbolic link")
    return external_output(path)


def jobs(folder,rows):
    if not isinstance(rows,list) or not rows:
        raise ValueError("Expected a nonempty job list")
    required={"snapshot","plan","output"}
    queue=[]
    inputs=set()
    targets=set()
    for number,row in enumerate(rows,1):
        if not isinstance(row,dict) or not required<=row.keys()<=(required|{"preview"}):
            raise ValueError(f"Invalid fields in job {number}")
        paths={key:work_file(folder,name) for key,name in row.items()}
        inputs.update((paths["snapshot"].resolve(),paths["plan"].resolve()))
        preview=paths.get("preview")
        if preview and preview.suffix.lower()!=".svg":
            raise ValueError(f"Expected an SVG preview in job {number}")
        for target in (paths["output"],preview):
            if target is None:
                continue
            new_output(target)
            key=target.resolve()
            if key in targets:
                raise ValueError(f"Repeated output in job {number}")
            targets.add(key)
        queue.append(paths)
    if targets & inputs:
        raise ValueError("An output cannot supply input to another job")
    return queue


def run(job,diagnose):
    # Files are deliberately read again for every request. A previous native
    # measurement, draft or page identity is never used to plan another job.
    draft=prepare_files(job["snapshot"],job["plan"],diagnose=diagnose,preview=job.get("preview"))
    dump(job["output"],draft)
    return draft["phase"]


def stream(folder,diagnose,strict):
    """One local request per line. Return a receipt, never the input or draft."""
    folder=external_output(folder).resolve()
    if not folder.is_dir():
        raise ValueError("Choose an existing work directory")
    status=0
    for index,line in enumerate(sys.stdin,1):
        try:
            job,=jobs(folder,[decode(line)])
            phase=run(job,diagnose)
            if strict and phase=="hold":
                status=max(status,1)
        except (ValueError,OSError,RuntimeError,OverflowError):
            phase="error"
            status=2
        print(json.dumps(dict(index=index,phase=phase),separators=(",",":")),flush=True)
    return status


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path",type=Path,help="Local job list or, with --stream, an external work directory")
    parser.add_argument("--stream",action="store_true",help="Read local JSON jobs from standard input until EOF")
    parser.add_argument("--diagnose",action="store_true")
    parser.add_argument("--strict-exit",action="store_true",help="Exit 1 if any job is on hold")
    args=parser.parse_args()
    held=False
    try:
        if args.stream:
            sys.stdin.reconfigure(encoding="utf-8-sig")
            return stream(args.path,args.diagnose,args.strict_exit)
        # Preflight every path before producing the first output.
        manifest=external_output(args.path).resolve()
        for job in jobs(manifest.parent,load(manifest)):
            held |= run(job,args.diagnose)=="hold"
    except (ValueError,OSError,RuntimeError,OverflowError) as exc:
        parser.error(str(exc))
    return int(held and args.strict_exit)


if __name__=="__main__":
    sys.exit(main())
