import unittest
from unittest.mock import patch
from datetime import date
from scan_programs import norm, kind, period, relevance, parse_date, cards, soup, candidate, pick, allowed, scan_host, document_kind, restrict_program_scope, select_documents, menu_like

TODAY=date(2026,12,1)
class TestPrograms(unittest.TestCase):
    def test_types(self):
        for text,k in [('VİZE MAZERET SINAV PROGRAMI','excuse'),('BÜTÜNLEME SINAV PROGRAMI','makeup'),('Genel Sınav Programı','final'),('Ara sınav çizelgesi','midterm'),('Haftalık Ders Programı','course')]:
            self.assertEqual(kind(text),k)
        self.assertIsNone(kind('Mezuniyet sınavı programı'))
    def test_terms(self):
        self.assertEqual(period(TODAY),('2026-2027','guz'))
        self.assertEqual(period(date(2027,1,25)),('2026-2027','guz'))
        self.assertEqual(period(date(2027,2,1)),('2026-2027','bahar'))
        self.assertEqual(period(date(2027,9,1)),('2027-2028','guz'))
    def test_old_wrong_term(self):
        self.assertEqual(relevance('Final 2025-2026 Bahar',date(2026,5,21),TODAY)[0],'reject')
        self.assertEqual(relevance('Final 2026-2027 Bahar',date(2026,11,1),TODAY)[0],'reject')
        self.assertEqual(relevance('2026-2027 Güz 2025-2026',None,TODAY)[0],'reject')
    def test_explicit_and_date(self):
        self.assertEqual(relevance('2026-2027 GÜZ',None,TODAY)[0],'verified')
        self.assertEqual(relevance('26-27 GÜZ',None,TODAY)[0],'verified')
        self.assertEqual(relevance('Ders Programı',date(2026,10,19),TODAY)[0],'verified')
        self.assertEqual(relevance('Ders Programı',None,TODAY)[0],'review')
        self.assertEqual(relevance('2026-2027 Güz',date(2026,12,2),TODAY)[0],'reject')
    def test_dates_and_dedupe(self):
        self.assertEqual(parse_date('7 Kasım 2026'),date(2026,11,7))
        raw='<a class="site-news__card" href="/duyurular/test"><h3 class="site-news__title">Vize Programı</h3><span class="site-news__date">7 Kasım 2026</span></a>'
        self.assertEqual(len(list(cards(soup(raw*3),'https://bilmuh.munzur.edu.tr/duyurular'))),1)
    def test_parent_and_ambiguous(self):
        a=candidate('https://cdn.munzur.edu.tr/bilmuh/a.pdf','Vize Programı 2026-2027 Güz',TODAY,'https://bilmuh.munzur.edu.tr/','midterm',TODAY)
        b=dict(a,url='https://cdn.munzur.edu.tr/bilmuh/b.pdf')
        self.assertIsNone(pick([a,b],'midterm')[0])
        self.assertEqual(pick([a],'midterm')[0],a)
        self.assertEqual(candidate(a['url'],a['title'],TODAY,a['sourceUrl'],'midterm',TODAY,'parent')['status'],'review')
    def test_host_allowlist(self):
        self.assertTrue(allowed('https://cdn.munzur.edu.tr/a.pdf'))
        for u in ('http://munzur.edu.tr','https://munzur.edu.tr.example.com','https://foo@munzur.edu.tr','https://munzur.edu.tr:123'):
            self.assertFalse(allowed(u))
    def test_crawl_menu_and_announcement(self):
        base='https://bilmuh.munzur.edu.tr/'
        html={base: '<h1>Bilgisayar Mühendisliği</h1><a href="/bilgi-belge">Bilgi / Belge</a>',base+'duyurular':'<a class="site-news__card" href="/duyurular/vize"><h3 class="site-news__title">2026-2027 Güz Vize Programı</h3><span class="site-news__date">7 Kasım 2026</span></a><a class="site-news__card" href="/duyurular/eski"><h3 class="site-news__title">2025-2026 Bahar Final Programı</h3><span class="site-news__date">21 Mayıs 2026</span></a>',base+'duyurular/vize':'<h1>2026-2027 Güz Vize Programı</h1><a href="https://cdn.munzur.edu.tr/bilmuh/vize.pdf">Vize Programı</a>',base+'bilgi-belge':'<h1>Bilgi / Belge</h1><a href="https://cdn.munzur.edu.tr/bilmuh/2026-2027-guz-ders-programi.xlsx">2026-2027 Güz Ders Programı</a><a href="https://cdn.munzur.edu.tr/other/2026-2027-guz-final-programi.pdf">2026-2027 Güz Final Programı</a>'}
        class MockFetcher:
            def __init__(self): self.s=self
            def close(self): pass
            def page(self,u): return soup(html[u])
            def verify(self,u): return u
        with patch('scan_programs.Fetch',MockFetcher):
            result=scan_host(base,TODAY,'department')
        self.assertTrue(result['rootOk'])
        self.assertIsNotNone(pick(result['candidates'],'midterm')[0])
        self.assertIsNotNone(pick(result['candidates'],'course')[0])
        self.assertIsNone(pick(result['candidates'],'final')[0])
        self.assertTrue(any(c['reason']=='cross_department_file_needs_review' for c in result['candidates']))
    def test_mixed_form(self):
        u='https://cdn.munzur.edu.tr/bilabd/media/form-42-lisansustu-sinav-vize-final-programi-formu.docx'
        self.assertEqual(document_kind('2026-2027 Güz Dönemi Ara Sınav Programı','İndir',u),('midterm','conflicting_document_type'))
        self.assertEqual(document_kind('Vize Programı','Final Programı','https://cdn.munzur.edu.tr/bilmuh/final.pdf'),('midterm','conflicting_document_type'))
        self.assertIsNone(kind('Vize Final Programı'))
    def test_scope(self):
        c={'status':'verified','title':'2026-2027 Vize Programı','url':'https://cdn.munzur.edu.tr/a.pdf'}
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Ön Lisans','department':'Hukuk'})['status'],'review')
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisansüstü','department':'Kimya (YL-DR)'})['status'],'review')
        self.assertEqual(restrict_program_scope(dict(c,title='2026 yılında kayıtlanan öğrenciler için Vize Programı'),{'educationLevel':'Lisans','department':'Gastronomi'})['status'],'review')
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisans','department':'Bilgisayar Mühendisliği'})['status'],'verified')
    def test_distinct_dates_do_not_resolve_scope(self):
        c={'type':'midterm','status':'verified','url':'https://cdn.munzur.edu.tr/a.pdf','publicationDate':'2026-11-01'}
        d=dict(c,url='https://cdn.munzur.edu.tr/b.pdf',publicationDate='2026-11-07')
        self.assertEqual(pick([c,d],'midterm')[1],'ambiguous_multiple_documents')
    def test_contact_not_discovered(self):
        self.assertFalse(menu_like('Öğrenci İletişim /iletisim'))
        self.assertTrue(menu_like('Bilgi / Belge'))
    def test_scoped_myo(self):
        row={'educationLevel':'Ön Lisans','department':'Tıbbi Hizmetler ve Teknikler'}
        c={'status':'verified','type':'midterm','title':'Vize Sınav Programı','sourceUrl':'https://tmyotiht.munzur.edu.tr/duyurular/vize','url':'https://cdn.munzur.edu.tr/tmyotiht/media/tibbi-dok-guz-ara-sinav.docx'}
        a=restrict_program_scope(c,row)
        b=restrict_program_scope(dict(c,url='https://cdn.munzur.edu.tr/tmyotiht/media/ilk-ve-acil-yardim-guz-ara-sinav.docx'),row)
        self.assertEqual(a['scopeLabel'],'Tıbbi Dokümantasyon ve Sekreterlik')
        self.assertEqual(b['scopeLabel'],'İlk ve Acil Yardım')
        self.assertEqual(select_documents([a,b],'midterm'),([a,b],'verified_multiple_documents'))
        self.assertEqual(restrict_program_scope(dict(c,sourceUrl='https://other.munzur.edu.tr/'),row)['status'],'review')
    def test_same_scope_revision_ambiguous(self):
        a={'status':'verified','type':'midterm','scopeLabel':'Optisyenlik','url':'https://cdn.munzur.edu.tr/pmyotht/a.pdf'}
        b=dict(a,url='https://cdn.munzur.edu.tr/pmyotht/b.pdf')
        c=dict(a,scopeLabel='Tıbbi Dokümantasyon ve Sekreterlik',url='https://cdn.munzur.edu.tr/pmyotht/c.pdf')
        self.assertEqual(select_documents([a,b,c],'midterm'),([c],'partial_scope_conflict'))
        self.assertEqual(select_documents([a,dict(c,scopeLabel='')],'midterm'),([], 'ambiguous_multiple_documents'))
    def test_grad_scope(self):
        c={'status':'verified','title':'Tezli yüksek lisans vize programı','url':'https://cdn.munzur.edu.tr/sbkyabd/a.pdf'}
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisansüstü','department':'SBKY (YL-DR)'})['scopeLabel'],'Tezli yüksek lisans')
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisansüstü','department':'SBKY (DR)'})['status'],'review')
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisans','department':'SBKY'})['status'],'review')
        self.assertEqual(restrict_program_scope(dict(c,title='Tezli ve tezsiz yüksek lisans vize programı'),{'educationLevel':'Lisansüstü','department':'SBKY (YL)'})['status'],'review')
    def test_out_of_scope_file(self):
        c={'status':'verified','title':'Ara Sınav Programı','url':'https://cdn.munzur.edu.tr/cg/media/pedagojik-formasyon-ara-sinav-programi.pdf'}
        self.assertEqual(restrict_program_scope(c,{'educationLevel':'Lisans','department':'Çocuk Gelişimi'})['status'],'review')
if __name__=='__main__': unittest.main()
