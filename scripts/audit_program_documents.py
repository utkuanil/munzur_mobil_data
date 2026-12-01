"""Read-only document audit of scan output directory or review ZIP. No GitHub writes."""
import argparse, csv, io, json, re, unicodedata, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse, urljoin
import requests
from pypdf import PdfReader
from docx import Document
from openpyxl import load_workbook
import xlrd

LIMIT = 20 * 1024 * 1024

def normalize(text):
    text = str(text).replace("ı", "i").replace("İ", "I").lower()
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))

def official(url):
    u = urlparse(url)
    return (u.scheme == "https" and u.hostname == "cdn.munzur.edu.tr"
            and not u.username and not u.password and u.port in (None, 443))

def download(url):
    for _ in range(5):
        if not official(url):
            raise ValueError("non_official_file_url")
        with requests.get(url, timeout=(10, 30), stream=True,
                          allow_redirects=False,
                          headers={"User-Agent": "MunzurMobilProgramAudit/1.0"}) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers["Location"])
                continue
            resp.raise_for_status()
            buf = bytearray()
            for chunk in resp.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > LIMIT:
                    raise ValueError("file_size_limit")
            return bytes(buf)
    raise ValueError("redirect_limit")

def extract(blob, ext):
    b = io.BytesIO(blob)
    if ext == ".pdf":
        if not blob.startswith(b"%PDF"):
            raise ValueError("bad_pdf_signature")
        reader = PdfReader(b)
        return "\n".join(p.extract_text() or "" for p in reader.pages[:20])
    if ext == ".docx":
        d = Document(b)
        pieces = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                pieces.extend(c.text for c in row.cells)
        for sec in d.sections:
            pieces.extend(p.text for p in sec.header.paragraphs)
        return "\n".join(pieces)
    if ext == ".xlsx":
        wb = load_workbook(b, read_only=True, data_only=True)
        try:
            return "\n".join(str(c) for ws in wb.worksheets
                             for row in ws.iter_rows(max_row=250, max_col=40, values_only=True)
                             for c in row if c is not None)
        finally:
            wb.close()
    if ext == ".xls":
        wb = xlrd.open_workbook(file_contents=blob, on_demand=True)
        try:
            return "\n".join(str(c) for ws in wb.sheets()
                             for i in range(min(ws.nrows, 250))
                             for c in ws.row_values(i)[:40])
        finally:
            wb.release_resources()
    if ext == ".doc":
        raise ValueError("legacy_doc_manual_review")
    raise ValueError("unsupported_extension")

def signals(text, year, term, kind, scope):
    n = normalize(text)
    # Only explicit consecutive academic-year pairs count. Ordinary dates don't.
    years = {f"{int(x)}-{int(y)}" for x,y in
             re.findall(r"(?<!\d)(20\d{2})\s*[-/–—]\s*(20\d{2})(?!\d)", n)
             if int(y) == int(x)+1}
    terms = {t for t in ("guz", "bahar") if re.search(r"\b"+t+r"\b", n)}
    patterns = {
        "course": r"haftalik ders|ders program|ders cizelge|ders plani",
        "midterm": r"ara\s*sinav|vize",
        "final": r"final|genel sinav|yariyil sonu sinav",
        "excuse": r"mazeret",
        "makeup": r"butunleme",
    }
    # Templates can mention multiple types, so this is evidence, not approval.
    kinds = {k for k,p in patterns.items() if re.search(p,n)}
    scope_match = ("not_applicable" if not scope else
                   "present" if normalize(scope) in n else "not_found")
    flags=[]
    if len(n.strip()) < 80: flags.append("text_short_or_scanned")
    if year not in years: flags.append("academic_year_not_explicit")
    if years-{year}: flags.append("other_academic_year_present")
    if term not in terms: flags.append("term_not_explicit")
    if terms-{term}: flags.append("other_term_present")
    if kind not in kinds: flags.append("expected_type_not_found")
    if kinds-{kind}: flags.append("other_type_present")
    if scope_match == "not_found": flags.append("scope_label_not_found")
    return {"years_found": "|".join(sorted(years)),
            "terms_found": "|".join(sorted(terms)),
            "types_found": "|".join(sorted(kinds)),
            "scope_evidence": scope_match,
            "audit_status": "review_required" if flags else "consistent_text_evidence",
            "flags": "|".join(flags)}

def audit(item):
    base, doc, year, term = item
    row = {**base, "type": doc["type"], "scopeLabel": doc.get("scopeLabel",""),
           "source_reason": doc.get("reason",""), "title":doc.get("title",""),
           "url": doc["url"], "sourceUrl":doc.get("sourceUrl",""),
           "publicationDate":doc.get("publicationDate",""),
           "bytes":0, "text_chars":0, "years_found":"", "terms_found":"",
           "types_found":"", "scope_evidence":"", "audit_status":"review_required", "flags":""}
    try:
        ext = Path(urlparse(doc["url"]).path).suffix.lower()
        if ext == ".doc":
            row["flags"]="legacy_doc_manual_review"
            return row
        blob=download(doc["url"])
        row["bytes"]=len(blob)
        text=extract(blob,ext)
        row["text_chars"]=len(text)
        row.update(signals(text,year,term,doc["type"],row["scopeLabel"]))
    except Exception as e:
        # No document text or sensitive student data exported.
        row["flags"]=type(e).__name__+":"+str(e)[:160] if isinstance(e, ValueError) else type(e).__name__
    return row

def main():
    p=argparse.ArgumentParser()
    p.add_argument("review_zip")
    p.add_argument("--out",default="munzur_belge_icerik_kontrol.csv")
    p.add_argument("--summary-out", default=None)
    args=p.parse_args()
    source=Path(args.review_zip)
    if source.is_dir():
        programs=json.loads((source/"academic_programs.candidate.json").read_text(encoding="utf-8"))
        summary=json.loads((source/"summary.json").read_text(encoding="utf-8"))
    else:
        with zipfile.ZipFile(source) as z:
            programs=json.loads(z.read("academic_programs.candidate.json"))
            summary=json.loads(z.read("summary.json"))
    jobs=[]
    for item in programs:
        base={k:item[k] for k in ("educationLevel","academicUnit","department")}
        for d in item.get("programDocuments",[]):
            jobs.append((base,d,summary["academicYear"],summary["term"]))

    rows=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i,row in enumerate(pool.map(audit,jobs),1):
            rows.append(row)
            print(f"{i}/{len(jobs)} {row['audit_status']} {row['department']}",flush=True)
    fields=["educationLevel","academicUnit","department","type","scopeLabel",
            "source_reason","title","url","sourceUrl","publicationDate","bytes",
            "text_chars","years_found","terms_found","types_found","scope_evidence",
            "audit_status","flags"]
    with open(args.out,"w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields,delimiter=";")
        w.writeheader()
        w.writerows(rows)
    counts=Counter(r["audit_status"] for r in rows)
    result={"academicYear":summary["academicYear"], "term":summary["term"],
            "candidateDocuments":len(jobs), "auditedDocuments":len(rows),
            "consistentTextEvidence":counts["consistent_text_evidence"],
            "reviewRequired":counts["review_required"],
            "auditComplete":len(rows)==len(jobs),
            "manualApprovalRequired":True}
    if args.summary_out:
        Path(args.summary_out).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(dict(counts))
    print("Report:",args.out)
    print("Text evidence is not automatic approval. Check ambiguous, scoped and scanned files manually.")
if __name__=="__main__":
    main()
