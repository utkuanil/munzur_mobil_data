"""Build a content-screened V3 review candidate; never publishes or merges."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

FIELDS = {"course":"courseSchedulePdf","midterm":"midtermPdf","final":"finalPdf",
          "excuse":"excusePdf","makeup":"makeupPdf"}
IDENTITY = ("educationLevel","academicUnit","department")
def identity(row):
    return tuple(row[k] for k in IDENTITY)
def doc_key(row, doc):
    return (*identity(row), doc["type"], doc["url"], doc.get("scopeLabel",""))
def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
def write(path, value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

def prepare(programs, rows, scan, audit, legacy, previous=None):
    if len({identity(p) for p in programs}) != len(programs) or set(map(identity, programs)) != set(map(identity,legacy)):
        raise ValueError("Program identity mismatch")
    year, term = scan["academicYear"], scan["term"]
    if (audit["academicYear"],audit["term"]) != (year,term) or not audit["auditComplete"]:
        raise ValueError("Incomplete or wrong-period audit")
    docs = {}
    for p in programs:
        if (p["programAcademicYear"],p["programTerm"]) != (year,term):
            raise ValueError("Wrong program period")
        for d in p["programDocuments"]:
            k=doc_key(p,d)
            if k in docs or d["type"] not in FIELDS or d.get("status")!="verified":
                raise ValueError("Duplicate or invalid candidate document")
            docs[k]=d
    audits={}
    for row in rows:
        k=doc_key(row,row)
        if k in audits or row["audit_status"] not in ("consistent_text_evidence","review_required"):
            raise ValueError("Duplicate or unknown audit status")
        audits[k]=row
    if set(docs)!=set(audits) or len(docs)!=scan["verifiedLinks"] or len(docs)!=audit["auditedDocuments"] or len(docs)!=audit["candidateDocuments"]:
        raise ValueError("Candidate/audit mismatch")
    counts=Counter(r["audit_status"] for r in rows)
    if counts["consistent_text_evidence"]!=audit["consistentTextEvidence"] or counts["review_required"]!=audit["reviewRequired"]:
        raise ValueError("Audit counts mismatch")
    old={identity(p):p for p in (previous or [])}
    result=[]
    for p in programs:
        n=dict(p)
        n["programDocuments"]=[d for d in p["programDocuments"] if audits[doc_key(p,d)]["audit_status"]=="consistent_text_evidence"]
        n["programSources"]={}
        for kind, field in FIELDS.items():
            # Never promote a previously scoped/ambiguous document to a legacy field.
            selected=[d for d in n["programDocuments"] if d["type"]==kind and not d.get("scopeLabel") and d["url"]==p.get(field)]
            n[field]=selected[0]["url"] if len(selected)==1 else ""
            if n[field]: n["programSources"][kind]=selected[0]
        prior=old.get(identity(p))
        if prior and {k:v for k,v in n.items() if k!="updatedAt"}=={k:v for k,v in prior.items() if k!="updatedAt"}:
            n["updatedAt"]=prior.get("updatedAt",n.get("updatedAt",""))
        result.append(n)
    published={doc_key(p,d) for p in result for d in p["programDocuments"]}
    removed=[dict(zip((*IDENTITY,"type","url","scopeLabel"),doc_key(p,d))) for p in (previous or []) for d in p.get("programDocuments",[]) if doc_key(p,d) not in published]
    report={"academicYear":year,"term":term,"programs":len(result),"screenedDocuments":len(published),
            "excludedForReview":counts["review_required"],"programsWithDocuments":sum(bool(p["programDocuments"]) for p in result),
            "byType":dict(Counter(d["type"] for p in result for d in p["programDocuments"])),
            "removedFromPreviousV3":removed,"manualApprovalRequired":True}
    return result,report

def main():
    p=argparse.ArgumentParser()
    p.add_argument("scan_dir")
    p.add_argument("--legacy",default="data/academic_programs.json")
    p.add_argument("--previous",default="data/academic_programs_v3.json")
    args=p.parse_args()
    folder=Path(args.scan_dir)
    with (folder/"document_content_audit.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f,delimiter=";"))
    previous=read(args.previous) if Path(args.previous).exists() else None
    result,report=prepare(read(folder/"academic_programs.candidate.json"),rows,read(folder/"summary.json"),read(folder/"document_content_summary.json"),read(args.legacy),previous)
    write(folder/"academic_programs_v3.candidate.json",result)
    write(folder/"publication_review.json",report)
    print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=="__main__":
    main()
