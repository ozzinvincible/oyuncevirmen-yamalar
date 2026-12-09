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
    havuz.translate_gemini = lambda title, lines: (seen_titles.append(title), [f"TR: {l}" for l in lines])[1]
    havuz.time.sleep = lambda s: None
    os.environ["GEMINI_API_KEY"] = "test"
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
print("havuz.py sınaması geçti")
