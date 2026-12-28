#!/usr/bin/env python3
"""havuz.py sınaması (ağ yok): python -B -I araclar/test_havuz.py"""
import gzip, importlib.util, json, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("havuz", os.path.join(HERE, "havuz.py"))
havuz = importlib.util.module_from_spec(spec)
spec.loader.exec_module(havuz)


def write_pack(path, data):
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(data, f)


def run(rows, names=None, tmp=None):
    if tmp is None:
        tmp = tempfile.mkdtemp(prefix="havuz-test-")
        os.makedirs(os.path.join(tmp, "yamalar"))
    write_pack(os.path.join(tmp, "yamalar", "elden-ring.json.gz"),
               {"format": 2, "id": "elden-ring", "title": "Elden Ring",
                "entries": {havuz.key("Already in the main pack here."): "Zaten var."}})
    adlar = os.path.join(tmp, "oyun-adlari.json")
    with open(adlar, "w", encoding="utf-8") as f:
        json.dump(names or {}, f)
    havuz.ADLAR = adlar
    seen_titles = []
    havuz.http_json = lambda url, body=None, headers=None, timeout=240: {"satirlar": rows, "toplam": len(rows)}
    havuz.translate_gemini = lambda title, lines, *a: (seen_titles.append(title), [f"TR: {l}" for l in lines])[1]
    havuz.time.sleep = lambda s: None
    os.environ["GEMINI_API_KEY"] = "test"
    os.environ.pop("ANTHROPIC_API_KEY", None)
    old = os.getcwd()
    os.chdir(tmp)
    try:
        assert havuz.main() == 0
    finally:
        os.chdir(old)
    return tmp, seen_titles


def read(tmp, name):
    with gzip.open(os.path.join(tmp, "yamalar", name), "rt", encoding="utf-8") as f:
        return json.load(f)


rows = [
    {"id": 1, "oyun": "deneme-oyun", "metin": "This is a test line from the setup check.", "sayi": 1},
    {"id": 2, "oyun": "elden-ring", "metin": "Already in the main pack here.", "sayi": 1},
    {"id": 3, "oyun": "elden-ring", "metin": "Seek the Erdtree, Tarnished one.", "sayi": 1},
    {"id": 4, "oyun": "assassins-creed-black-flag-resynced", "metin": "Hoist the colours and make for Havana.", "sayi": 1},
    {"id": 5, "oyun": "Bad Id!", "metin": "This line has an invalid game id.", "sayi": 1},
    {"id": 6, "oyun": "ghost-of-yotei", "metin": "The snow hides every footprint tonight.", "sayi": 1},
]
tmp, titles = run(rows, names={"ghost-of-yotei": "Ghost of Yōtei"})
files = sorted(os.listdir(os.path.join(tmp, "yamalar")))
assert files == ["elden-ring.json.gz", "pool-assassins-creed-black-flag-resynced.json.gz",
                 "pool-elden-ring.json.gz", "pool-ghost-of-yotei.json.gz"], files

er = read(tmp, "pool-elden-ring.json.gz")
assert list(er["entries"].values()) == ["TR: Seek the Erdtree, Tarnished one."], er  # ana yamadaki satır atlandı
assert er["title"] == "Elden Ring (ek satırlar)", er["title"]

bf = read(tmp, "pool-assassins-creed-black-flag-resynced.json.gz")
assert bf["id"] == "pool-assassins-creed-black-flag-resynced"
assert bf["title"] == "Assassins Creed Black Flag Resynced (ek satırlar)", bf["title"]
assert bf["entries"] == {havuz.key("Hoist the colours and make for Havana."): "TR: Hoist the colours and make for Havana."}

gy = read(tmp, "pool-ghost-of-yotei.json.gz")
assert gy["title"] == "Ghost of Yōtei (ek satırlar)", gy["title"]
assert "Ghost of Yōtei" in titles and "Assassins Creed Black Flag Resynced" in titles, titles

with open(os.path.join(tmp, "havuz-imleci.txt")) as f:
    assert f.read().strip() == "6"

# İkinci çalışma: var olan havuz dosyasındaki satır yeniden çevrilmez, başlık dosyadan okunur.
tmp2, titles2 = run([{"id": 7, "oyun": "assassins-creed-black-flag-resynced", "metin": "Hoist the colours and make for Havana.", "sayi": 2}], tmp=tmp)
assert titles2 == [], titles2


def durum(tmp):
    with open(os.path.join(tmp, "havuz-durum.json"), encoding="utf-8") as f:
        return json.load(f)


# Durum dosyası: panel buradan "çevirisi tamamlanan" sayısını okur; sayılar çalışmalar boyunca birikir.
d = durum(tmp)
assert d["imlec"] == 7, d
assert (d["cevrilen"], d["hazir"], d["elenen"]) == (3, 2, 2), d  # 1. çalışma: 3 çeviri, 1 hazır, 2 elenen; 2. çalışma: 1 hazır
assert d["oyunlar"]["elden-ring"] == {"cevrilen": 1, "hazir": 1, "elenen": 0}, d["oyunlar"]
assert d["oyunlar"]["assassins-creed-black-flag-resynced"] == {"cevrilen": 1, "hazir": 1, "elenen": 0}, d["oyunlar"]
assert d["son"]["cevrilen"] == 0 and d["son"]["satir"] == 1, d["son"]
assert isinstance(d["son_calisma"], int) and d["son_calisma"] > 0

# Kota yarıda dolarsa yalnız imlecin geçtiği satırlar sayılır; kalanlar bekleyen olarak kalır.
calls = []
def quota(title, lines, *a):
    calls.append(title)
    if len(calls) > 1:
        raise havuz.KotaDoldu("test")
    return [f"TR: {l}" for l in lines]
tmp3 = tempfile.mkdtemp(prefix="havuz-test-")
os.makedirs(os.path.join(tmp3, "yamalar"))
rows3 = [
    {"id": 10, "oyun": "elden-ring", "metin": "Seek the Erdtree, Tarnished one.", "sayi": 1},
    {"id": 11, "oyun": "elden-ring", "metin": "Already in the main pack here.", "sayi": 1},
    {"id": 12, "oyun": "ghost-of-yotei", "metin": "The snow hides every footprint tonight.", "sayi": 1},
    {"id": 13, "oyun": "ghost-of-yotei", "metin": "Another line that will wait for tomorrow.", "sayi": 1},
]
def run_quota():
    write_pack(os.path.join(tmp3, "yamalar", "elden-ring.json.gz"),
               {"format": 2, "id": "elden-ring", "title": "Elden Ring",
                "entries": {havuz.key("Already in the main pack here."): "Zaten var."}})
    havuz.http_json = lambda url, body=None, headers=None, timeout=240: {"satirlar": rows3, "toplam": 4}
    havuz.translate_gemini = quota
    old = os.getcwd(); os.chdir(tmp3)
    try:
        assert havuz.main() == 0
    finally:
        os.chdir(old)
run_quota()
d3 = durum(tmp3)
assert d3["imlec"] == 10, d3  # id 10 çevrildi; 11 parti açıkken geldi, 12-13 kota yüzünden bekliyor
assert (d3["cevrilen"], d3["hazir"], d3["elenen"]) == (1, 0, 0), d3  # bekleyenler sayılmaz
assert d3["son"]["durdu"], d3["son"]

# Yedek zamanlama: ana çalışma son 3 saatte yapıldıysa hiçbir şeye dokunmadan çıkar.
os.environ["HAVUZ_YEDEK"] = "true"
havuz.http_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("yedek çalışma havuza gitmemeli"))
old = os.getcwd(); os.chdir(tmp3)
try:
    assert havuz.main() == 0
finally:
    os.chdir(old)
    del os.environ["HAVUZ_YEDEK"]
assert durum(tmp3) == d3
# Geçici sunucu hatası (503) yeniden denenir; ikinci denemede gelen çeviri kaydedilir.
import urllib.error
attempts = []
def busy(title, lines):
    attempts.append(1)
    if len(attempts) == 1:
        raise urllib.error.HTTPError("u", 503, "Service Unavailable", None, None)
    return [f"TR: {l}" for l in lines]
assert havuz.with_retry(busy, "Elden Ring", ["Seek the Erdtree, Tarnished one."]) == ["TR: Seek the Erdtree, Tarnished one."]
assert len(attempts) == 2
try:
    havuz.with_retry(lambda t, l: (_ for _ in ()).throw(urllib.error.HTTPError("u", 400, "Bad", None, None)), "x", ["y"])
    raise AssertionError("400 yeniden denenmemeli")
except urllib.error.HTTPError as e:
    assert e.code == 400
# Dakikalık kota (429, PerMinute) beklenip yeniden denenir; günlük kota hemen durdurur.
import io
def http429(quota):
    body = json.dumps({"error": {"code": 429, "details": [{"violations": [{"quotaId": quota}]}]}}).encode()
    return urllib.error.HTTPError("u", 429, "Too Many Requests", None, io.BytesIO(body))
calls429 = []
def per_minute(title, lines):
    calls429.append(1)
    if len(calls429) == 1:
        raise havuz.gemini_quota_error(http429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"))
    return ["TR"]
assert havuz.with_retry(per_minute, "x", ["y"]) == ["TR"] and len(calls429) == 2
e = havuz.gemini_quota_error(http429("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
assert isinstance(e, havuz.KotaDoldu) and "günlük" in str(e), e
try:
    havuz.with_retry(lambda t, l: (_ for _ in ()).throw(e), "x", ["y"])
    raise AssertionError("günlük kota yeniden denenmemeli")
except havuz.KotaDoldu:
    pass
# Ana model yoğun ya da kotası doluysa yedek modele geçilir ve çeviri sürer.
tmp4 = tempfile.mkdtemp(prefix="havuz-test-")
os.makedirs(os.path.join(tmp4, "yamalar"))
write_pack(os.path.join(tmp4, "yamalar", "elden-ring.json.gz"), {"format": 2, "id": "elden-ring", "title": "Elden Ring", "entries": {}})
used = []
def by_model(title, lines, *a):
    used.append(havuz.GEMINI_MODEL)
    if havuz.GEMINI_MODEL == "ana":
        raise urllib.error.HTTPError("u", 503, "Service Unavailable", None, None)
    return [f"TR: {l}" for l in lines]
havuz.GEMINI_MODELS = ["ana", "yedek"]
havuz.GEMINI_MODEL = "ana"
havuz.translate_gemini = by_model
havuz.http_json = lambda url, body=None, headers=None, timeout=240: {"satirlar": [
    {"id": 20, "oyun": "elden-ring", "metin": "Seek the Erdtree, Tarnished one.", "sayi": 1}], "toplam": 1}
old = os.getcwd(); os.chdir(tmp4)
try:
    assert havuz.main() == 0
finally:
    os.chdir(old)
d4 = durum(tmp4)
assert d4["cevrilen"] == 1 and d4["imlec"] == 20, d4
assert used[-1] == "yedek" and "ana" in used, used
assert d4["son"]["model"] == "yedek", d4["son"]
# Bozuk JSON yanıtı yeniden denenir.
bad = []
def broken(title, lines):
    bad.append(1)
    if len(bad) == 1:
        return json.loads('{"ceviriler": ["a" "b"]}')
    return ["TR"]
assert havuz.with_retry(broken, "x", ["y"]) == ["TR"] and len(bad) == 2

# Tutarlılık kuralı: sözlük + bağlam + denetim + editör geçişi.
tmp5 = tempfile.mkdtemp(prefix="havuz-test-")
os.makedirs(os.path.join(tmp5, "yamalar"))
soz = os.path.join(tmp5, "sozluk")
os.makedirs(soz)
with open(os.path.join(soz, "genel.json"), "w", encoding="utf-8") as f:
    json.dump({"terms": {"fast travel": "hızlı seyahat"}, "lines": {"Reloading!": "Şarjör değiştiriyorum!"},
               "rules": ["Varsayılan hitap 'sen'."]}, f, ensure_ascii=False)
with open(os.path.join(soz, "gta-6.json"), "w", encoding="utf-8") as f:
    json.dump({"keep": ["Lucia", "Vice City"], "terms": {"what the fuck": "bu da ne amına koyayım"}}, f, ensure_ascii=False)
havuz.SOZLUK = soz
havuz._guides.clear()
g = havuz.load_guide("gta-6")
assert g["keep"] == ["Lucia", "Vice City"] and "fast travel" in g["terms"] and g["rules"], g
assert havuz.check("Lucia, get in!", "Lusiya, bin!", g) == ["'Lucia' adı aynen kalmalı"]
assert havuz.check("Lucia, get in!", "Lucia, bin!", g) == []
assert havuz.check("What the fuck, man?", "Ne oluyor be?", g)  # çok sözcüklü terim zorunlu
assert havuz.check("What the fuck, man?", "Bu da ne amına koyayım, dostum?", g) == []
assert havuz.check("Use fast travel.", "Hızlı seyahati kullan.", g) == []  # ek alan terim de kabul
sys_, user = havuz.prompt("Grand Theft Auto VI", ["Lucia, use fast travel."], g, [("Hey.", "Selam.")])
assert "Lucia" in sys_ and "fast travel = hızlı seyahat" in sys_ and "Vice City" not in sys_, sys_
assert "Hey. → Selam." in sys_ and "Varsayılan hitap" in sys_, sys_
calls, contexts, reviews = [], [], []
def tr5(title, lines, guide=None, context=None, similar=None):
    calls.append(list(lines)); contexts.append(context)
    return ["Lusiya, gel." if l.startswith("Lucia") else f"TR: {l}" for l in lines]
def rv5(title, items, guide=None):
    reviews.append(items)
    return [t.replace("Lusiya", "Lucia") for _, t, _ in items]
havuz.translate_gemini, havuz.review_gemini = tr5, rv5
havuz.PARTI = 2
rows5 = [{"id": 31, "oyun": "gta-6", "metin": "Reloading!", "sayi": 1},
         {"id": 32, "oyun": "gta-6", "metin": "Lucia, come here.", "sayi": 1},
         {"id": 33, "oyun": "gta-6", "metin": "We're done here.", "sayi": 1}]
havuz.http_json = lambda url, body=None, headers=None, timeout=240: {"satirlar": rows5, "toplam": 3}
old = os.getcwd(); os.chdir(tmp5)
try:
    assert havuz.main() == 0
finally:
    os.chdir(old)
p5 = read(tmp5, "pool-gta-6.json.gz")["entries"]
assert p5[havuz.key("Reloading!")] == "Şarjör değiştiriyorum!", p5  # hazır satır modele sorulmadı
assert p5[havuz.key("Lucia, come here.")] == "Lucia, gel.", p5      # editör düzeltti
assert calls[0] == ["Lucia, come here."] and len(reviews) == 1, (calls, reviews)
assert contexts[0] is None and contexts[1] == [("Reloading!", "Şarjör değiştiriyorum!"), ("Lucia, come here.", "Lucia, gel.")], contexts

havuz.PARTI = 40
# Claude: önce o çevirir, benzer eski satırları görür, tutarsız eski çevirileri düzeltir; olmazsa Gemini sürdürür.
EN = ["Add to the trunk now.", "Add to the trunk nov.", "I can do that for you, man.", "I can't do that for you, man."]
ESKI = ["Bagaja ekle şimdi.", "Sepete at gitsin.", "Bunu senin için yaparım.", "Bunu yapamam."]


def claude_run(translate, audit, rows=None, gemini=None, tmp=None):
    if tmp is None:
        tmp = tempfile.mkdtemp(prefix="havuz-test-")
        os.makedirs(os.path.join(tmp, "yamalar"))
        write_pack(os.path.join(tmp, "yamalar", "pool-ghost.json.gz"),
                   {"format": 2, "id": "pool-ghost", "title": "Ghost (ek satırlar)",
                    "entries": {havuz.key(e): t for e, t in zip(EN, ESKI)}})
        with open(os.path.join(tmp, "havuz-imleci.txt"), "w") as f:
            f.write("4")
    every = [{"id": i + 1, "oyun": "ghost", "metin": e} for i, e in enumerate(EN)] + (rows or [])
    def fetch(url, body=None, headers=None, timeout=240):
        after = int(url.split("sonra=")[1].split("&")[0])
        return {"satirlar": [r for r in every if r["id"] > after], "toplam": len(every)}
    havuz.http_json, havuz.translate_claude, havuz.audit_claude = fetch, translate, audit
    havuz.translate_gemini = gemini or (lambda *a: (_ for _ in ()).throw(AssertionError("Gemini çağrılmamalı")))
    os.environ["ANTHROPIC_API_KEY"] = "test"
    old = os.getcwd(); os.chdir(tmp)
    try:
        assert havuz.main() == 0
    finally:
        os.chdir(old)
        del os.environ["ANTHROPIC_API_KEY"]
    return tmp


seen_similar, audits = [], []
def tr6(title, lines, guide=None, context=None, similar=None):
    seen_similar.append(similar)
    return [f"TR: {l}" for l in lines]
def au6(title, groups, guide=None):
    audits.append(groups)
    return ["Bagaja ekle." if "trunk" in en else tr for g in groups for en, tr in g]
yeni = [{"id": 5, "oyun": "ghost", "metin": "Add to the trunk, now!!", "sayi": 1},
        {"id": 6, "oyun": "ghost", "metin": "Add to the trunk mow.", "sayi": 1}]
tmp6 = claude_run(tr6, au6, yeni)
assert ("Add to the trunk now.", "Bagaja ekle şimdi.") in seen_similar[0], seen_similar
p6 = read(tmp6, "pool-ghost.json.gz")["entries"]
assert {p6[havuz.key(e)] for e in (EN[0], EN[1], "Add to the trunk mow.")} == {"Bagaja ekle."}, p6
assert p6[havuz.key(EN[2])] == ESKI[2] and p6[havuz.key(EN[3])] == ESKI[3], p6  # farklı anlam korunur
assert durum(tmp6)["son"]["tutarlilik"] == 3 and durum(tmp6)["imlec"] == 6, durum(tmp6)
# Aynı öbek ertesi gece yeniden sorulmaz; yeni satır olmasa da çalışma sorunsuz biter.
n = len(audits)
claude_run(tr6, au6, yeni, tmp=tmp6)
assert len(audits) == n, audits[n:]

# Kredi biterse parti Gemini ile sürer ve denetim yapılmaz; Gemini yoksa satırlar bekler.
def broke(*a, **k):
    raise havuz.ClaudeOlmadi("kredi bitti")
def no_audit(*a, **k):
    raise AssertionError("denetim yapılmamalı")
tmp7 = claude_run(broke, no_audit, yeni, gemini=lambda title, lines, *a: [f"G: {l}" for l in lines])
assert read(tmp7, "pool-ghost.json.gz")["entries"][havuz.key("Add to the trunk mow.")] == "G: Add to the trunk mow."
assert durum(tmp7)["son"]["claude"] == "kredi bitti", durum(tmp7)
key_ = os.environ.pop("GEMINI_API_KEY")
tmp8 = claude_run(broke, no_audit, yeni)
os.environ["GEMINI_API_KEY"] = key_
assert durum(tmp8)["imlec"] == 5 and durum(tmp8)["son"]["durdu"], durum(tmp8)
print("havuz.py sınaması geçti")
