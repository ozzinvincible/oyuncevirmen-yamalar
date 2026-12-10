#!/usr/bin/env python3
"""Topluluk havuzu: oyuncevirmen.com'da biriken, yamada olmayan satırları alır, çevirir ve oyunun ek satır
yamasına (yamalar/pool-<oyun>.json.gz) ekler. Ücretsiz çalışır: çevirmen Gemini (GEMINI_API_KEY
sırrı, AI Studio'nun ücretsiz anahtarı; faturalandırma açılmadıkça ücret çıkmaz). Kota dolunca durur; kalan satırlar bir sonraki çalışmada çevrilir."""
import gzip, hashlib, json, os, re, sys, time, unicodedata, urllib.request, urllib.error

HAVUZ_URL = os.environ.get("HAVUZ_URL", "https://oyuncevirmen.com/api/havuz.php")
IMLEC = "havuz-imleci.txt"
# oyuncevirmen.com/yonetim bu dosyayı okur: kaç satır çevrildi, kaçı zaten yamadaydı, kaçı elendi (birikimli).
DURUM = "havuz-durum.json"
YEDEK_ARALIK = 3 * 3600  # yedek zamanlama, ana çalışma bu kadar yakın zamanda olduysa bir şey yapmaz
YAMALAR = "yamalar"
PARTI = 40
EN_COK_ISTEK = int(os.environ.get("EN_COK_ISTEK", "120"))
GH_MODEL = os.environ.get("GH_MODEL", "openai/gpt-4.1-mini")
# Sırayla denenen modeller: ana model yoğunsa (503) ya da günlük kotası dolduysa sonrakine geçilir
# (her modelin ücretsiz kotası ayrıdır).
GEMINI_MODELS = [m.strip() for m in os.environ.get("GEMINI_MODELS", "gemini-flash-latest,gemini-flash-lite-latest").split(",") if m.strip()]
GEMINI_MODEL = GEMINI_MODELS[0]
# Ana yaması olmayan oyunların adları (kimlik → ad). Yoksa ad kimlikten üretilir; elle düzeltilebilir.
ADLAR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "oyun-adlari.json")
OYUN_KIMLIGI = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
YOK_SAY = {"deneme-oyun"}  # kurulum denetiminin satırı


def title_from_id(gid, names):
    """"assassins-creed-black-flag-resynced" → "Assassins Creed Black Flag Resynced" (adlar sözlüğünde yoksa)."""
    if names.get(gid):
        return names[gid]
    return " ".join(w if w.isdigit() else w.capitalize() for w in gid.split("-") if w)


def normalize(text):
    """Uygulamadaki TextMatch.Normalize ile aynı: küçük harf, harf/rakam/işaret dışı her şey tek boşluk."""
    out, space = [], False
    for ch in text.lower():
        if ch.isalnum() or unicodedata.category(ch).startswith("M"):
            if space and out:
                out.append(" ")
            out.append(ch)
            space = False
        else:
            space = True
    return "".join(out)


def key(text):
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()[:16]


def read_pack(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def pack_keys(data):
    keys = set()
    hashed = isinstance(data.get("format"), int) and data["format"] >= 2
    for name in ("entries", "segments"):
        for k in (data.get(name) or {}):
            keys.add(k if hashed else key(k))
    return keys


def http_json(url, body=None, headers=None, timeout=240):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"User-Agent": "OyunCevirmen-havuz", "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise RuntimeError(f"JSON olmayan yanıt ({r.status} {r.geturl()} {r.headers.get('Content-Type')}): {raw[:300]!r}")


class KotaDoldu(Exception):
    pass


class DakikalikKota(Exception):
    """Dakikalık istek sınırı: bir dakika bekleyince geçer."""


def gemini_quota_error(e):
    """Gemini 429 yanıtındaki kota kimliğine bakar: dakikalık sınır beklenir, günlük sınır o günü bitirir."""
    try:
        body = e.read().decode("utf-8", "replace")
    except Exception:
        body = ""
    ids = re.findall(r'"quotaId"\s*:\s*"([^"]+)"', body)
    print(f"Gemini {e.code}: {', '.join(ids) or body[:300]}")
    if ids and all("PerMinute" in q for q in ids):
        return DakikalikKota(", ".join(ids))
    if any("PerDay" in q for q in ids):
        return KotaDoldu("günlük ücretsiz kota doldu")
    return KotaDoldu(f"Gemini: {e.code}")


def prompt(title, lines):
    system = (f"Sen \"{title}\" oyununun profesyonel Türkçe altyazı çevirmenisin. Sana oyundaki İngilizce diyalog "
              "satırları JSON dizisi olarak verilecek. Her birini doğal, akıcı, oyuncuların konuştuğu gibi Türkçe "
              "altyazıya çevir. Karakter, yer, marka ve görev adlarını çevirme. Argo ve küfrün tonunu koru. Anlamı "
              "eklemeden ya da kısaltmadan ver. Yalnız şu biçimde JSON döndür: {\"ceviriler\": [\"...\", ...]} — "
              "dizi girdiyle aynı uzunlukta ve aynı sırada olmalı.")
    return system, json.dumps(lines, ensure_ascii=False)


def translate_github(title, lines):
    system, user = prompt(title, lines)
    try:
        res = http_json("https://models.github.ai/inference/chat/completions", {
            "model": GH_MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
        }, {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"})
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise KotaDoldu(f"GitHub Models: {e.code}")
        raise
    return json.loads(res["choices"][0]["message"]["content"]).get("ceviriler")


def translate_gemini(title, lines):
    system, user = prompt(title, lines)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    try:
        res = http_json(url, {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json",
                                 "responseSchema": {"type": "OBJECT", "required": ["ceviriler"], "properties": {
                                     "ceviriler": {"type": "ARRAY", "items": {"type": "STRING"}}}}},
        }, {"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise gemini_quota_error(e)
        if e.code == 403:
            raise KotaDoldu(f"Gemini: {e.code}")
        raise
    text = res["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text).get("ceviriler")


GECICI = {500, 502, 503, 504}
BEKLEME = (30, 60, 120, 240)  # Gemini yoğunken 503 veriyor; bu kadar bekleyip yeniden dener


def with_retry(fn, title, lines):
    """Geçici sunucu hatalarında (5xx, zaman aşımı) bekleyip yeniden dener; kalıcı hatayı ve kotayı hemen iletir."""
    for i, wait in enumerate((*BEKLEME, None)):
        try:
            return fn(title, lines)
        except urllib.error.HTTPError as e:
            if e.code not in GECICI or wait is None:
                raise
            reason = f"HTTP {e.code}"
        except DakikalikKota as e:
            if wait is None:
                raise KotaDoldu(f"dakikalık kota ({e})")
            reason, wait = "dakikalık kota", max(wait, 65)
        except (urllib.error.URLError, TimeoutError) as e:
            if wait is None:
                raise
            reason = str(e)[:80]
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            # Model bozuk ya da eksik JSON döndürdü: kısa bekleyip yeniden sor.
            if wait is None:
                raise
            reason, wait = f"bozuk yanıt: {str(e)[:60]}", min(wait, 10)
        print(f"Geçici hata ({reason}), {wait} sn sonra yeniden deneniyor ({i + 1}/{len(BEKLEME)}).")
        time.sleep(wait)


def plausible(en, tr):
    if not isinstance(tr, str):
        return False
    tr = tr.strip()
    if not tr or tr == en.strip():
        return False
    if re.search(r"(\w)\1{6,}", tr) or re.search(r"\b(\w+)\b(?:[\s,.!?…-]+\1\b){3,}", tr, re.I):
        return False
    ratio = len(tr) / max(1, len(en))
    return 0.3 <= ratio <= 3.5


def read_status():
    try:
        with open(DURUM, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(old, cursor, outcomes, run):
    """Satır sonuçlarını (oyun, "cevrilen"|"hazir"|"elenen") önceki sayılara ekleyip durum dosyasını yazar."""
    games = {g: dict(v) for g, v in (old.get("oyunlar") or {}).items() if isinstance(v, dict)}
    totals = {k: int(old.get(k) or 0) for k in ("cevrilen", "hazir", "elenen")}
    for gid, outcome in outcomes:
        g = games.setdefault(gid or "?", {"cevrilen": 0, "hazir": 0, "elenen": 0})
        g[outcome] = int(g.get(outcome) or 0) + 1
        totals[outcome] += 1
    data = {"son_calisma": int(time.time()), "imlec": cursor, **totals,
            "son": run, "oyunlar": dict(sorted(games.items()))}
    with open(DURUM, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def main():
    status = read_status()
    if os.environ.get("HAVUZ_YEDEK") == "true" and int(status.get("son_calisma") or 0) > time.time() - YEDEK_ARALIK:
        print("Yedek zamanlama: ana çalışma zaten yapılmış, çıkılıyor.")
        return 0
    use_gemini = bool(os.environ.get("GEMINI_API_KEY"))
    if not use_gemini and not os.environ.get("HAVUZ_GITHUB_MODELS"):
        print("GEMINI_API_KEY sırrı yok: çeviri atlandı, satırlar havuzda bekliyor.")
        return 0
    if os.environ.get("HAVUZ_DENEME") == "true":
        fn = translate_gemini if use_gemini else translate_github
        out = fn("Marvel's Spider-Man 2", ["We have to find Kraven before he hunts again.",
                                          "Hey, Miles, you good? That was a close one."])
        print("Deneme çevirisi:", json.dumps(out, ensure_ascii=False))
        return 0 if isinstance(out, list) and len(out) == 2 else 1
    catalog = {}
    for name in os.listdir(YAMALAR):
        if not name.endswith(".json.gz") or name.startswith("pool-"):
            continue
        gid = name[:-8]
        data = read_pack(os.path.join(YAMALAR, name))
        catalog[gid] = {"title": data.get("title") or gid, "keys": pack_keys(data)}

    cursor = int(open(IMLEC).read().strip() or 0) if os.path.exists(IMLEC) else 0
    try:
        got = http_json(f"{HAVUZ_URL}?sonra={cursor}&adet=5000", timeout=60)
    except Exception as e:
        print(f"Havuz okunamadı ({e}); çıkılıyor.")
        return 0
    rows = got.get("satirlar") or []
    print(f"Havuzda {len(rows)} yeni satır (imleç {cursor}, toplam {got.get('toplam')}).")
    if not rows:
        write_status(status, cursor, [], {"satir": 0, "cevrilen": 0, "istek": 0, "durdu": None})
        return 0

    pools = {}
    try:
        with open(ADLAR, encoding="utf-8") as f:
            names = json.load(f)
    except (OSError, ValueError):
        names = {}

    def pool_of(gid):
        if gid not in pools:
            path = os.path.join(YAMALAR, f"pool-{gid}.json.gz")
            data = read_pack(path) if os.path.exists(path) else {}
            hashed = isinstance(data.get("format"), int) and data["format"] >= 2
            entries = {(k if hashed else key(k)): v for k, v in (data.get("entries") or {}).items()}
            segments = {(k if hashed else key(k)): v for k, v in (data.get("segments") or {}).items()}
            pools[gid] = {"data": data, "entries": entries, "segments": segments,
                          "keys": set(entries) | set(segments), "changed": False}
        return pools[gid]

    def game_info(gid):
        """Ana yaması olan oyunda o yamanın adı ve satırları; olmayanda yalnız havuz dosyası (yoksa açılır)."""
        if gid not in catalog:
            title = (pool_of(gid)["data"].get("title") or "").replace("(ek satırlar)", "").strip()
            catalog[gid] = {"title": title or title_from_id(gid, names), "keys": set(), "main": False}
        return catalog[gid]

    def known(gid):
        return bool(gid) and (gid in catalog or (OYUN_KIMLIGI.match(gid) is not None and gid not in YOK_SAY))

    def translate(title, lines):
        return (translate_gemini if use_gemini else translate_github)(title, lines)

    def translate_with_fallback(title, lines):
        """Gemini'de ana model kalıcı olarak yoğunsa ya da kotası dolduysa sıradaki modelle sürdürür."""
        global GEMINI_MODEL
        while True:
            try:
                return with_retry(translate, title, lines)
            except (KotaDoldu, urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
                transient = not isinstance(e, urllib.error.HTTPError) or e.code in GECICI
                rest = GEMINI_MODELS[GEMINI_MODELS.index(GEMINI_MODEL) + 1:] if GEMINI_MODEL in GEMINI_MODELS else []
                if not use_gemini or not transient or not rest:
                    raise
                print(f"{GEMINI_MODEL} kullanılamıyor ({str(e)[:120]}); {rest[0]} modeline geçiliyor.")
                GEMINI_MODEL = rest[0]

    print("Çevirmen:", f"Gemini ({GEMINI_MODEL})" if use_gemini else f"GitHub Models ({GH_MODEL})")

    # Satırlar id sırasıyla, aynı oyundan 40'lık partiler halinde çevrilir; imleç yalnız bitirilen yere ilerler.
    requests_made, added, new_cursor = 0, 0, cursor
    batch, batch_game, batch_last_id = [], None, cursor
    stopped = False
    stop_reason = None
    outcome = {}  # satır id → (oyun, sonuç); yalnız imlecin geçtikleri sayılır

    def flush():
        nonlocal requests_made, added, new_cursor, batch, batch_game, stopped, stop_reason
        if not batch:
            return True
        if requests_made >= EN_COK_ISTEK:
            stopped, stop_reason = True, f"günlük istek sınırı ({EN_COK_ISTEK})"
            return False
        info, pool = game_info(batch_game), pool_of(batch_game)
        lines = [r["metin"] for r in batch]
        try:
            out = translate_with_fallback(info["title"], lines)
            requests_made += 1
        except KotaDoldu as e:
            print("Kota doldu:", e)
            stopped, stop_reason = True, f"kota doldu ({e})"
            return False
        except Exception as e:
            # Kalıcı olmayabilir: imleci ilerletmeden dur, satırlar bir sonraki çalışmada yeniden denenir.
            print("Çeviri hatası, bugünlük duruldu:", e)
            stopped, stop_reason = True, f"çeviri hatası ({str(e)[:160]})"
            return False
        ok = isinstance(out, list) and len(out) == len(lines)
        for i, r in enumerate(batch):
            en = lines[i]
            if not ok or not plausible(en, out[i]):
                outcome[r["id"]] = (batch_game, "elenen")
            elif key(en) in pool["keys"]:
                outcome[r["id"]] = (batch_game, "hazir")
            else:
                pool["entries"][key(en)] = out[i].strip()
                pool["keys"].add(key(en))
                pool["changed"] = True
                added += 1
                outcome[r["id"]] = (batch_game, "cevrilen")
        new_cursor = batch[-1]["id"]
        batch, batch_game = [], None
        time.sleep(13)  # dakikada en çok ~4-5 istek (ücretsiz sınırın altında)
        return True

    for r in rows:
        gid, text, rid = r.get("oyun"), (r.get("metin") or "").strip(), int(r["id"])
        if not (known(gid) and text):
            outcome[rid] = (gid, "elenen")
            wanted = False
        else:
            wanted = (key(text) not in game_info(gid)["keys"] and key(text) not in pool_of(gid)["keys"]
                      and all(key(text) != key(b["metin"]) for b in batch))
            if not wanted:
                outcome[rid] = (gid, "hazir")
        if not wanted:
            if not batch:
                new_cursor = rid
            continue
        if batch and (gid != batch_game or len(batch) >= PARTI):
            if not flush():
                break
        batch.append(r)
        batch_game = gid
    if not stopped:
        if flush() and not stopped:
            new_cursor = max(new_cursor, rows[-1]["id"])

    for gid, pool in pools.items():
        if not pool["changed"]:
            continue
        old = pool["data"]
        source = old.get("source") or ""
        if "Oyun Çevirmen topluluk havuzu" not in source:
            source = (source + " + " if source else "") + "Oyun Çevirmen topluluk havuzu"
        data = {"format": 2, "id": f"pool-{gid}", "title": old.get("title") or f"{game_info(gid)['title']} (ek satırlar)",
                "source": source, "entries": dict(sorted(pool["entries"].items()))}
        if pool["segments"]:
            data["segments"] = dict(sorted(pool["segments"].items()))
        path = os.path.join(YAMALAR, f"pool-{gid}.json.gz")
        with open(path, "wb") as f:
            with gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as gz:
                gz.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        print(f"{path}: {len(pool['entries'])} satır")

    with open(IMLEC, "w") as f:
        f.write(str(new_cursor))
    done = [v for rid, v in sorted(outcome.items()) if rid <= new_cursor]
    write_status(status, new_cursor, done, {"satir": len(done), "cevrilen": added, "istek": requests_made,
                                            "durdu": stop_reason, "model": GEMINI_MODEL if use_gemini else GH_MODEL})
    print(f"Eklenen çeviri: {added}, istek: {requests_made}, yeni imleç: {new_cursor}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
