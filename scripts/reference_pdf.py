"""Find exact printed net names in one local reference PDF. No source edits or OCR.

This checks text locations, never actual connectivity, compliance or device identity.
Run with --net NAME or --expect NAME PAGE. Page numbers start at 1.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def locate(document, names, expected=()):
    """Scan each PDF page once. Do not merge names, strip suffixes or infer wiring."""
    targets={}
    for name in names:
        targets.setdefault(name,set())
    for name,page in expected:
        if type(page) is not int or page<1:
            raise ValueError("Page numbers start at 1")
        targets.setdefault(name,set()).add(page)
    if not targets or not all(isinstance(k,str) and k and k.isprintable()
                              and not any(c.isspace() for c in k) for k in targets):
        raise ValueError("Provide one or more exact single-token labels")
    if document.needs_pass or not document.is_pdf or len(document)<1:
        raise ValueError("Use a readable, unencrypted PDF")
    counts={k:{} for k in targets}
    empty=[]
    for page in document:
        n=page.number+1
        found_text=False
        for word in page.get_text("words"):
            token=word[4]
            if not token.strip():
                continue
            found_text=True
            if token in counts:
                hits=counts[token]
                hits[n]=hits.get(n,0)+1
        if not found_text:
            empty.append(n)
    rows=[]
    for name,pages in targets.items():
        hits=counts[name]
        rows.append(dict(name=name,occurrences=sum(hits.values()),pages=sorted(hits),
                         expectedPages=sorted(pages),
                         missingTextOn=sorted(n for n in pages if n<=len(document) and n not in hits),
                         outsideDocument=sorted(n for n in pages if n>len(document))))
    check=bool(empty) or any(not t["pages"] or t["missingTextOn"] or t["outsideDocument"] for t in rows)
    return dict(schema="sch-reference-text/1",status="manual_review" if check else "text_matches",
                pages=len(document),noTextPages=empty,labels=rows,
                evidence="Exact PDF word matches only. Verify the rendered pages and native netlist.",
                connectivityVerified=False,written=False)


def inspect_file(path, names, expected=()):
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError("Install PyMuPDF to read local reference PDFs") from exc
    content=Path(path).read_bytes()
    if not content.startswith(b"%PDF-"):
        raise ValueError("Expected a PDF")
    try:
        with pymupdf.open(stream=content,filetype="pdf") as pdf:
            data=locate(pdf,names,expected)
    except (RuntimeError,ValueError,TypeError) as exc:
        raise ValueError("Cannot inspect reference: "+str(exc)[:180]) from exc
    data["sha256"]=hashlib.sha256(content).hexdigest()
    return data


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf",type=Path)
    parser.add_argument("--net",action="append",default=[],help="Case-sensitive printed net name")
    parser.add_argument("--expect",action="append",nargs=2,metavar=("NAME","PAGE"),default=[],
                        help="Check an explicit destination page, repeatable")
    args=parser.parse_args()
    if not args.net and not args.expect:
        parser.error("Use --net NAME or --expect NAME PAGE")
    try:
        expected=[(label,int(page)) for label,page in args.expect]
        result=inspect_file(args.pdf,args.net,expected)
    except (ValueError,OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(result["status"]!="text_matches")


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.exit(main())
