"""Conservative Munzur schedule discovery. Never writes the live data file.
The candidate JSON is intended for human review before merging a PR.
"""
import argparse, csv, json, re, time, unicodedata, zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit, unquote, urlunsplit
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup

FIELDS = {'course':'courseSchedulePdf','midterm':'midtermPdf','final':'finalPdf','excuse':'excusePdf','makeup':'makeupPdf'}
EXT = {'.pdf','.xls','.xlsx','.xlsm','.doc','.docx','.png','.jpg','.jpeg','.webp'}
MONTHS = dict(zip('ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik'.split(), range(1,13)))

def norm(s):
    s = unquote(str(s or '')).replace('ı','i').replace('İ','I').lower()
    s = ''.join(c for c in unicodedata.normalize('NFKD',s) if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+',' ',s).strip()

def key(row): return tuple(row[k] for k in ('educationLevel','academicUnit','department'))
def allowed(u):
    try:
        p=urlsplit(u); h=p.hostname or ''
        return p.scheme=='https' and (h=='munzur.edu.tr' or h.endswith('.munzur.edu.tr')) and not p.username and not p.password and p.port in (None,443)
    except ValueError: return False

def canonical(base,href):
    u=urljoin(base,href); p=urlsplit(u)
    return urlunsplit((p.scheme,p.netloc,p.path or '/',p.query,'')) if allowed(u) else ''

def ext(u): return PurePosixPath(unquote(urlsplit(u).path)).suffix.lower()
def kind(s):
    t=norm(s)
    if any(x in t for x in ('mezuniyet','tek ders','staj','formasyon','yaz okulu','sonuc','basvuru','itiraz','sinav takvimi','akademik takvim')): return None
    if not any(x in t for x in ('program','cizelge','schedule')): return None
    if 'mazeret' in t: return 'excuse'
    if 'butunleme' in t: return 'makeup'
    final = any(x in t for x in ('final','genel sinav','yariyil sonu sinav','donem sonu sinav'))
    midterm = any(x in t for x in ('vize','ara sinav','arasinav','midterm'))
    if final and midterm: return None
    if final: return 'final'
    if midterm: return 'midterm'
    if any(x in t for x in ('ders program','ders cizelge','haftalik ders','course schedule')): return 'course'
    return None

def period(today):
    y=today.year if today.month>=9 else today.year-1
    return f'{y}-{y+1}', ('guz' if today.month>=9 or today.month==1 else 'bahar')

def years(s):
    out=set()
    for a,b in re.findall(r'(?<!\d)(20\d{2}|[2-3]\d)\s*[-–—/]\s*(20\d{2}|[2-3]\d)(?!\d)',unquote(str(s))):
        a=int(a)+(2000 if len(a)==2 else 0); b=int(b)+(2000 if len(b)==2 else 0)
        if b==a+1: out.add(f'{a}-{b}')
    return out

def parse_date(s):
    t=norm(s)
    for a,b,c in re.findall(r'\b(\d{1,2}) ([a-z]+|\d{1,2}) (20\d{2})\b',t):
        try: return date(int(c),int(b) if b.isdigit() else MONTHS[b],int(a))
        except (ValueError,KeyError): pass
    return None

def relevance(text,published,today):
    yr,term=period(today); ys=years(text); n=norm(text); terms={x for x in ('guz','bahar') if re.search(r'\b'+x+r'\b',n)}
    if ys and ys!={yr}: return 'reject','other_or_conflicting_year'
    if terms and terms!={term}: return 'reject','other_or_conflicting_term'
    if published and published>today: return 'reject','future_publication'
    y=int(yr[:4]); earliest=date(y,8,1) if term=='guz' else date(y+1,1,1)
    if published and published<earliest: return 'reject','old_publication'
    if ys=={yr} and terms=={term}: return 'verified','explicit_year_term'
    # Date-only evidence is allowed in the unambiguous core of the active term.
    if published and period(published)==(yr,term) and published.month not in (1,8):
        return 'verified','current_publication_date'
    return 'review','missing_or_ambiguous_period'

def soup(raw): return BeautifulSoup(raw,'html.parser')
def cards(doc,base):
    seen=set()
    for a in doc.select('a.site-news__card[href]'):
        u=canonical(base,a['href']); title=a.select_one('.site-news__title'); dt=a.select_one('.site-news__date')
        if not u or u in seen or title is None: continue
        seen.add(u)
        yield u,title.get_text(' ',strip=True),parse_date(dt.get_text(' ',strip=True)) if dt else None

def menu_like(s):
    t=norm(s)
    return any(x in t for x in ('bilgi belge','bilgiler','belgeler','dokuman','dosyalar','ogrenci','egitim','ogretim','ders program','sinav program','ders ve sinav','duyuru','akademik')) and not any(x in t for x in ('personel','akademik takvim','akademik kadro','aday ogrenci','ogrenci topluluk','ogrenci konseyi','haberler','etkinlikler','formasyon','yaz okulu','iletisim','contact','ulasim bilgileri'))

class Fetch:
    def __init__(self):
        self.s=requests.Session(); self.s.headers['User-Agent']='MunzurMobilScheduleIndex/1.0 (public university schedules)'; self.cache={}
    def get(self,u,document=False):
        if not allowed(u): raise ValueError('URL not allowed')
        for _ in range(5):
            time.sleep(.25)
            with self.s.get(u,timeout=(8,15),allow_redirects=False,stream=True,headers={'Range':'bytes=0-8191'} if document else {}) as r:
                if r.is_redirect:
                    u=canonical(u,r.headers.get('Location',''))
                    if not u: raise ValueError('redirect not allowed')
                    continue
                if r.status_code not in (200,206): raise ValueError(f'HTTP {r.status_code}')
                limit=8192 if document else 4_000_000
                chunks=[]; total=0
                for b in r.iter_content(8192):
                    chunks.append(b); total+=len(b)
                    if total>=limit: break
                raw=b''.join(chunks)
                if not document and total>=limit: raise ValueError('HTML size limit')
                return u,raw,r.headers.get('Content-Type','')
        raise ValueError('redirect limit')
    def page(self,u):
        if u not in self.cache:
            final,raw,ct=self.get(u)
            if 'html' not in ct.lower() and b'<html' not in raw[:2048].lower(): raise ValueError('not HTML')
            if urlsplit(final).hostname!=urlsplit(u).hostname: raise ValueError('cross-host HTML redirect')
            self.cache[u]=soup(raw)
        return self.cache[u]
    def verify(self,u):
        final,raw,ct=self.get(u,True); e=ext(final) or ext(u)
        if e=='.pdf': ok=raw[:1024].find(b'%PDF-')>=0
        elif e in ('.xls','.doc'): ok=raw.startswith(bytes.fromhex('D0CF11E0A1B11AE1'))
        elif e in ('.xlsx','.xlsm','.docx'): ok=raw.startswith(b'PK\x03\x04')
        elif e=='.png': ok=raw.startswith(b'\x89PNG\r\n\x1a\n')
        elif e in ('.jpg','.jpeg'): ok=raw.startswith(b'\xff\xd8\xff')
        elif e=='.webp': ok=raw.startswith(b'RIFF') and raw[8:12]==b'WEBP'
        else: ok=False
        if not ok: raise ValueError('file signature mismatch')
        return final

def candidate(u,title,published,source,kind_,today,scope='department'):
    state,reason=relevance(title+' '+unquote(u),published,today)
    if scope!='department' and state=='verified': state,reason='review','shared_or_parent_scope'
    return {'type':kind_,'title':title,'publicationDate':published.isoformat() if published else '', 'sourceUrl':source,'url':u,'status':state,'reason':reason,'scope':scope}


def document_kind(title, label, url):
    # The announcement title and link label are stronger evidence than filenames.
    # A generic form can mention multiple exams; it is not a verified schedule.
    a, b, c = kind(title), kind(label), kind(unquote(urlsplit(url).path))
    filename = norm(PurePosixPath(unquote(urlsplit(url).path)).name)
    mixed = ('final' in filename and any(x in filename for x in ('vize','ara sinav','arasinav','midterm')))
    selected = a or b or c
    if not selected: return None, ''
    if mixed or len({x for x in (a,b,c) if x}) > 1:
        return selected, 'conflicting_document_type'
    if re.search(r'\bform\s*\d+\b', filename) and filename.endswith('formu docx'):
        return selected, 'possible_blank_form'
    return selected, ''

# Scope aliases are intentionally narrow and keyed by official department host.
# Derived from the V2 report, not from fuzzy matching across different units.
SUBPROGRAMS = {
    'tmyohukuk': {'Adalet': ['adalet']},
    'tmyooli': {'Aşçılık': ['ascilik']},
    'tmyobil': {'Bilgisayar Programcılığı': ['bilgisayar programciligi']},
    'tmyosaglik': {'Evde Hasta Bakımı': ['evde hasta bakimi']},
    'tmyogida': {'Gıda Teknolojisi': ['gida teknolojisi']},
    'tmyoyonorg': {'İşletme Yönetimi': ['isletme yonetimi']},
    'tmyokimya': {'Laboratuvar Teknolojisi': ['laboratuvar teknolojisi']},
    'tmyofinans': {'Maliye': ['maliye']},
    'tmyotasarim': {'Moda (belge adı)': ['vize moda']},
    'tmyobhu': {'Organik Tarım': ['organik tarim', 'organik tarin']},
    'tmyosh': {'Sosyal Hizmetler': ['sosyal hizmetler']},
    'tmyotiht': {'Tıbbi Dokümantasyon ve Sekreterlik': ['tibbi dok', 'tibbi dokumantasyon'], 'İlk ve Acil Yardım': ['ilk ve acil yardim']},
    'tmyoydk': {'Uygulamalı İngilizce (belge adı)': ['uygulamali ingilizce']},
    'pmyooli': {'Turizm ve Otel İşletmeciliği': ['turizm ve otel isletmeciligi']},
    'pmyofinans': {'Bankacılık (belge adı)': ['bankacilik']},
    'pmyotht': {'Tıbbi Dokümantasyon ve Sekreterlik': ['tibbi dokumantasyon', 'tds'], 'Optisyenlik': ['optisyenlik']},
}

def phrase(text, token):
    return bool(re.search(r'(?<![a-z0-9])'+re.escape(token)+r'(?![a-z0-9])', text))

def restrict_program_scope(c, row):
    if c['status'] != 'verified': return c
    text = norm(c['title']+' '+c['url'])
    dept = norm(row['department']); level = norm(row['educationLevel'])
    def review(reason): return dict(c,status='review',reason=reason)
    def scoped(label): return dict(c,scopeLabel=label)
    if any(x in text for x in ('formasyon','yaz okulu','mezuniyet sinav','tek ders sinav','staj program')):
        return review('out_of_scope_document')
    cohort = any(x in text for x in ('kayitlanan','kayitlilar','kayitli ogrenci','girisli','yili sonrasi','yili oncesi','oncesi kayit','sonrasi kayit'))
    if cohort: return review('cohort_or_track_needs_review')
    grad = any(phrase(text,x) for x in ('yuksek lisans','lisansustu','doktora','tezli','tezsiz','anabilim dali'))
    if level != 'lisansustu' and grad: return review('other_education_level')
    if level == 'on lisans':
        host = (urlsplit(c.get('sourceUrl','')).hostname or '').split('.')[0]
        labels = [label for label, aliases in SUBPROGRAMS.get(host,{}).items() if any(phrase(text,a) for a in aliases)]
        if len(labels)==1 and '(belge adı)' not in labels[0]: return scoped(labels[0])
        return review('subprogram_scope_needs_review')
    if level == 'lisansustu':
        yl,dr = phrase(dept,'yl'),phrase(dept,'dr')
        phd=phrase(text,'doktora'); master=phrase(text,'yuksek lisans')
        thesis=phrase(text,'tezli'); nonthesis=phrase(text,'tezsiz')
        if (phd and (master or thesis or nonthesis)) or (thesis and nonthesis): return review('graduate_track_needs_review')
        if (phd and yl and not dr) or ((master or thesis or nonthesis) and dr and not yl): return review('other_education_level')
        if thesis: return scoped('Tezli yüksek lisans')
        if nonthesis: return scoped('Tezsiz yüksek lisans')
        if phd: return scoped('Doktora')
        if master: return scoped('Yüksek lisans (tür belirtilmemiş)')
        if yl and dr: return review('graduate_track_needs_review')
    return c


def select_documents(candidates,k):
    """Distinct explicit scopes may coexist; multiple URLs in one scope are ambiguous."""
    groups=defaultdict(dict)
    for c in candidates:
        if c['type']==k and c['status']=='verified':
            group=groups[c.get('scopeLabel','')]
            old=group.get(c['url'])
            if old is None or c.get('publicationDate','')>old.get('publicationDate',''): group[c['url']]=c
    if not groups: return [],'no_verified_candidate'
    # Unknown/general scope cannot be safely combined with named tracks.
    if '' in groups and len(groups)>1: return [],'ambiguous_multiple_documents'
    accepted=[next(iter(g.values())) for g in groups.values() if len(g)==1]
    if any(len(g)>1 for g in groups.values()):
        return accepted,'partial_scope_conflict' if accepted else 'ambiguous_multiple_documents'
    return accepted,'verified_candidate' if len(accepted)==1 else 'verified_multiple_documents'

def scan_host(base,today,scope):
    f=Fetch(); results=[]; errors=[]; seen=set(); queue=[]; host=urlsplit(base).hostname
    def enqueue(u,title='',published=None,depth=0,rank=5):
        if not u or urlsplit(u).hostname!=host or ext(u) in EXT or u in seen: return
        seen.add(u); queue.append((rank,u,title,published,depth))
    enqueue(base,rank=0); enqueue(urljoin(base,'/duyurular'),rank=0)
    # Generic menu links are discovered from real HTML, not assumed routes.
    visited=0; root_ok=False; verified_cache={}
    while queue and visited<24:
        queue.sort(key=lambda x:x[0]); _,u,parent_title,published,depth=queue.pop(0); visited+=1
        try: doc=f.page(u)
        except Exception as e: errors.append({'url':u,'error':str(e)}); continue
        if u==base or u==urljoin(base,'/duyurular'): root_ok=True
        for link,title,dt in cards(doc,u):
            k=kind(title)
            if not k: continue
            state,reason=relevance(title+' '+link,dt,today)
            if state!='reject': enqueue(link,title,dt,depth+1,1 if state=='verified' else 3)
        heading=doc.select_one('h1'); heading=heading.get_text(' ',strip=True) if heading else ''
        title=parent_title if kind(parent_title) else (heading or parent_title)
        if published is None:
            dt=doc.select_one('time, .site-detail__date') if '/duyurular/' in urlsplit(u).path else None
            if dt: published=parse_date(dt.get_text(' ',strip=True))
        local=[]
        for a in doc.select('a[href]'):
            link=canonical(u,a['href']); label=a.get_text(' ',strip=True)
            if not link: continue
            if ext(link) in EXT:
                k, type_issue=document_kind(title,label,link)
                if not k: continue
                if any(x in norm(label+' '+unquote(urlsplit(link).path)) for x in ('formasyon','yaz okulu','mezuniyet sinav','tek ders sinav','staj program')): continue
                # Do not inherit schedule context from an unrelated file on a mixed page.
                if not kind(label+' '+unquote(urlsplit(link).path)) and not parent_title and not kind(heading): continue
                c=candidate(link,' '.join(filter(None,[title,label])),published,u,k,today,scope)
                if c['status']=='reject': continue
                if type_issue: c.update(status='review',reason=type_issue)
                if c['status']=='verified':
                    file_host=urlsplit(link).hostname
                    first_path=urlsplit(link).path.strip('/').split('/')[0].lower()
                    if file_host!=host and not (file_host=='cdn.munzur.edu.tr' and first_path==host.split('.')[0]):
                        c.update(status='review',reason='cross_department_file_needs_review')
                if c['status']=='verified':
                    try:
                        if link not in verified_cache: verified_cache[link]=f.verify(link)
                        c['url']=verified_cache[link]
                    except Exception as e: c.update(status='review',reason='file_check_failed: '+str(e))
                local.append(c)
            elif depth<2 and urlsplit(link).hostname==host and not a.select_one('.site-news__title'):
                t=label+' '+unquote(urlsplit(link).path)
                if menu_like(t) and '/duyurular/' not in urlsplit(link).path:
                    enqueue(link,label,None,depth+1,2 if kind(t) else 4)
        if kind(title) and not local and (parent_title or u!=base):
            # HTML tables, images, or pages with no downloadable file need manual confirmation.
            c=candidate(u,title,published,u,kind(title),today,scope)
            if c['status']!='reject': c.update(status='review',reason='no_verified_downloadable_document'); local.append(c)
        results.extend(local)
    unique={}
    for c in results:
        k=(c['type'],c['url']); prev=unique.get(k)
        if prev is None or (c['status']=='verified',c['publicationDate'])>(prev['status']=='verified',prev['publicationDate']): unique[k]=c
    f.s.close()
    return {'candidates':list(unique.values()),'errors':errors,'rootOk':root_ok,'visited':visited,'limitReached':bool(queue)}

def pick(candidates,k):
    cs=[c for c in candidates if c['type']==k and c['status']=='verified']
    if not cs: return None,'no_verified_candidate'
    # Until multi-document UI exists, never silently choose different files.
    if len({c['url'] for c in cs}) > 1: return None,'ambiguous_multiple_documents'
    return max(cs,key=lambda c:c['publicationDate']),'verified_candidate'

def read_json(p): return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def write_json(p,data): Path(p).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

def offline(zip_path,today,out):
    rows=[]; counts=Counter()
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if not n.endswith('.html'): continue
            host=n.replace('\\','/').split('/')[-1][:-5]; base='https://'+host+'/duyurular'
            for u,title,dt in cards(soup(z.read(n)),base):
                k=kind(title)
                if not k: continue
                state,reason=relevance(title+' '+u,dt,today); counts[state]+=1
                rows.append({'host':host,'type':k,'title':title,'date':dt.isoformat() if dt else '', 'sourceUrl':u,'status':('period_match_only' if state=='verified' else state),'reason':reason})
    write_json(out/'offline_candidates.json',rows)
    with (out/'offline_candidates.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]) if rows else ['host']); w.writeheader(); w.writerows(rows)
    print('OFFLINE title/date candidates only:',dict(counts)); return rows

def main():
    p=argparse.ArgumentParser(); p.add_argument('--snapshot'); p.add_argument('--replay',help='Replay a prior scan_details.json without network; never eligible for PR'); p.add_argument('--today'); p.add_argument('--out',default='scan_output'); p.add_argument('--workers',type=int,default=3); p.add_argument('--only-host'); args=p.parse_args()
    today=date.fromisoformat(args.today) if args.today else datetime.now(ZoneInfo('Europe/Istanbul')).date(); yr,term=period(today)
    out=Path(args.out); out.mkdir(parents=True,exist_ok=True)
    if args.snapshot: offline(args.snapshot,today,out); return
    mapping=read_json('data/program_sources.json'); old=read_json('data/academic_programs_v3.json' if Path('data/academic_programs_v3.json').exists() else 'data/academic_programs.json'); bykey={key(x):x for x in mapping}
    if len(bykey)!=len(mapping) or len({key(x) for x in old})!=len(old) or set(bykey)!=set(map(key,old)): raise SystemExit('Mapping mismatch: update program_sources.json before scanning')
    active=[x for x in mapping if x['scanIncluded'] and x.get('departmentUrl') and allowed(x['departmentUrl'])]
    freq=Counter(urlsplit(x['departmentUrl']).hostname for x in active)
    roots={x['departmentUrl']:('department' if freq[urlsplit(x['departmentUrl']).hostname]==1 else 'shared') for x in active}
    for x in active:
        u=x.get('unitUrl')
        if u and allowed(u): roots.setdefault(u,'parent')
    if args.only_host: roots={u:s for u,s in roots.items() if urlsplit(u).hostname==args.only_host}
    def run(entry):
        u,scope=entry; print('SCAN',u,scope,flush=True); return u,scan_host(u,today,scope)
    if args.replay:
        scans=read_json(args.replay)
        if set(scans)!=set(roots): raise SystemExit('Replay roots do not match current mappings')
    else:
        with ThreadPoolExecutor(max_workers=max(1,min(args.workers,4))) as pool: scans=dict(pool.map(run,roots.items()))
    records=[]; report=[]; states=Counter()
    for row in old:
        src=bykey[key(row)]; u=src.get('departmentUrl'); result=scans.get(u); parent=scans.get(src.get('unitUrl'))
        # Parent pages can be shared across departments. Preserve their links for review, never automatically assign them.
        dept_token=norm(re.sub(r'\([^)]*\)','',src['department'])); dept_token=re.sub(r'\b(bolumu|anabilim dali|programi)\b','',dept_token).strip()
        parent_hits=[dict(c,status='review',reason='parent_department_match_needs_review') for c in (parent or {}).get('candidates',[]) if dept_token and dept_token in norm(c['title']+' '+c['url'])]
        candidates=[restrict_program_scope(c,row) for c in (result or {}).get('candidates',[])]+parent_hits
        new=dict(row); new['programAcademicYear']=yr; new['programTerm']=term; new['departmentUrl']=u or ''; new['programSources']={}; new['programDocuments']=[]
        for k,field in FIELDS.items():
            selected,why=select_documents(candidates,k)
            typed=[c for c in candidates if c['type']==k]
            incomplete=not result or not result['rootOk'] or bool(result['errors'] or result['limitReached'])
            # Retain only a previously verified current-period document if the scan is
            # incomplete and no competing candidate is available. Never carry old terms.
            if not selected and not typed and incomplete and src['scanIncluded'] and row.get('programAcademicYear')==yr and row.get('programTerm')==term:
                prior=row.get('programDocuments') or []
                if not prior:
                    previous=(row.get('programSources') or {}).get(k,{})
                    prior=[previous] if row.get(field) and previous.get('url')==row[field] else []
                selected=[c for c in prior if c.get('type')==k and c.get('status')=='verified' and allowed(c.get('url','')) and allowed(c.get('sourceUrl',''))]
                if selected: why='retained_prior_verified_after_scan_failure'
            new['programDocuments'].extend(selected)
            found=selected[0] if len(selected)==1 and not selected[0].get('scopeLabel') else None
            # Legacy consumers must not mistake a scoped document for a whole-department one.
            new[field]=found['url'] if found else ''
            if found: new['programSources'][k]=found
            if not src['scanIncluded']: why='non_program_mapping'
            elif not result or not result['rootOk']: why='source_unavailable' if not selected else why
            elif not selected and typed and why=='no_verified_candidate': why='needs_review'
            elif not selected and why=='no_verified_candidate' and incomplete: why='scan_incomplete_no_candidate'
            states[why]+=1
            report.append({**dict(zip(('educationLevel','academicUnit','department'),key(row))),'type':k,'status':why,'oldUrl':row.get(field,''),'newUrl':new[field],'selectedDocuments':selected,'candidates':typed})
        if any(new.get(k)!=row.get(k) for k in list(FIELDS.values())+['programAcademicYear','programTerm','programSources','programDocuments']): new['updatedAt']=today.isoformat()
        records.append(new)
    roots_ok=sum(s['rootOk'] for s in scans.values()); verified_count=sum(len(row['programDocuments']) for row in records);
    # Fail closed for pilot, widespread network failure, or zero verified links.
    eligible=not args.replay and not args.only_host and bool(scans) and roots_ok/len(scans)>=.8 and verified_count>0
    summary={'academicYear':yr,'term':term,'date':today.isoformat(),'programs':len(records),'roots':len(scans),'rootsOk':roots_ok,'verifiedLinks':verified_count,'statuses':dict(states),'eligibleForReviewPR':eligible,'pilotOnly':bool(args.only_host),'replayOnly':bool(args.replay),'legacyLinks':sum(bool(row.get(field)) for row in records for field in FIELDS.values())}
    write_json(out/'academic_programs.candidate.json',records); write_json(out/'review_report.json',report); write_json(out/'scan_details.json',scans); write_json(out/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
