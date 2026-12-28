#!/usr/bin/env python3
"""Topluluk havuzu: oyuncevirmen.com'da biriken, yamada olmayan satırları alır, çevirir ve oyunun ek satır
yamasına (yamalar/pool-<oyun>.json.gz) ekler. Asıl çevirmen Claude (ANTHROPIC_API_KEY sırrı, Max planının aylık API
kredisi). Claude yoksa, kredisi ya da günlük tavanı dolduysa Gemini (GEMINI_API_KEY, ücretsiz) sürdürür. İkisi de
durursa kalan satırlar bir sonraki çalışmada çevrilir. Claude ayrıca birbirine benzeyip farklı çevrilmiş eski satırları
düzeltir (tutarlılık denetimi)."""
import collections, difflib, gzip, hashlib, json, os, re, sys, time, unicodedata, urllib.request, urllib.error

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
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-6")
CLAUDE_FIYAT = (4.0, 20.0)  # model değişirse güncelle: milyon token başına girdi, çıktı (dolar)
CLAUDE_GUNLUK_USD = float(os.environ.get("CLAUDE_GUNLUK_USD", "3"))  # bir çalışmanın tavanı; ayda en çok ~93 dolar
# Denetlenen satır öbekleri: aynı öbek her gece yeniden sorulmasın.
DENETIM = "havuz-denetim.json"
BENZER = 0.88  # bu kadar benzeyen iki İngilizce satır aynı satırın iki okunuşu sayılır
FARKLI = 0.75  # çevirileri bundan az benziyorsa tutarsız
# Ana yaması olmayan oyunların adları (kimlik → ad). Yoksa ad kimlikten üretilir; elle düzeltilebilir.
ADLAR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "oyun-adlari.json")
OYUN_KIMLIGI = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
YOK_SAY = {"deneme-oyun"}  # kurulum denetiminin satırı
# Tutarlılık kuralı: her parti oyunun sözlüğüyle (korunacak adlar, sabit terimler, hitap kuralları) ve önceki satırların
# bağlamıyla çevrilir; ardından kural denetimi yapılır, sorunlu satırlar bir editör geçişinde düzeltilir.
# sozluk/genel.json her oyuna, sozluk/<oyun>.json yalnız o oyuna uygulanır.
SOZLUK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sozluk")
BAGLAM = 4  # bir önceki partiden bağlam olarak verilen satır sayısı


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


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_guides = {}


def load_guide(gid):
    """Oyunun çeviri rehberi: genel sözlük + oyunun sözlüğü (oyununki öncelikli)."""
    if gid not in _guides:
        g = {"terms": {}, "keep": [], "rules": [], "lines": {}}
        for name in ("genel", gid):
            d = _read_json(os.path.join(SOZLUK, f"{name}.json")) if name and OYUN_KIMLIGI.match(name) else {}
            g["terms"].update(d.get("terms") or {})
            g["keep"] += [k for k in d.get("keep") or [] if k not in g["keep"]]
            g["rules"] += d.get("rules") or []
            g["lines"].update({normalize(k).lower(): v for k, v in (d.get("lines") or {}).items()})
        _guides[gid] = g
    return _guides[gid]


def _has(text, phrase):
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I) is not None


def _tr_lower(text):
    return text.replace("I", "ı").replace("İ", "i").lower()


def check(en, tr, guide):
    """Kural denetimi: korunacak ad düşmüş mü, sabit terim başka çevrilmiş mi. Sorunların listesi."""
    issues = []
    if not guide or not isinstance(tr, str):
        return issues
    low = _tr_lower(tr)
    for name in guide["keep"]:
        if _has(en, name) and name.lower() not in tr.lower():
            issues.append(f"'{name}' adı aynen kalmalı")
    for term, want in guide["terms"].items():
        # Tek sözcüklük hitap/küfür terimleri bağlama göre değişebilir; yalnız çok sözcüklü terimler zorunlu.
        if " " not in term.strip() or not _has(en, term):
            continue
        stem = _tr_lower(want)
        stem = stem[:max(3, len(stem) - 3)]
        if stem not in low:
            issues.append(f"'{term}' → '{want}' olmalı")
    return issues


class Dizin:
    """Bir oyunun çevrilmiş satırları; benzer İngilizce satırı bulmak için sözcük dizini."""

    def __init__(self):
        self.pairs, self.norm, self.words = [], [], collections.defaultdict(list)

    def add(self, en, tr):
        i = len(self.pairs)
        self.pairs.append((en, tr))
        self.norm.append(normalize(en))
        for w in set(self.norm[i].split()):
            self.words[w].append(i)

    def near(self, text, least):
        """[(benzerlik, sıra)], en benzer önce. Çok sık geçen sözcükler aday üretmez."""
        n = normalize(text)
        words = set(n.split())
        found = collections.Counter(i for w in words if len(self.words.get(w, ())) < 400 for i in self.words.get(w, ()))
        out = []
        for i, common in found.items():
            if common < 0.5 * max(len(words), len(set(self.norm[i].split()))):
                continue
            ratio = difflib.SequenceMatcher(None, n, self.norm[i], autojunk=False).ratio()
            if ratio >= least:
                out.append((ratio, i))
        return sorted(out, reverse=True)


def similar_lines(index, lines, limit=30):
    """Yeni satırlara benzeyen, daha önce çevrilmiş satırlar (satır başına en çok iki)."""
    out = []
    for line in lines:
        for _, i in index.near(line, 0.7)[:2]:
            if index.pairs[i] not in out:
                out.append(index.pairs[i])
    return out[:limit]


def inconsistent_groups(index, guide):
    """Birbirine çok benzeyip farklı çevrilmiş satır öbekleri ve sözlük kuralına uymayan tek satırlar."""
    parent = list(range(len(index.pairs)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    bad = {i for i, (en, tr) in enumerate(index.pairs) if check(en, tr, guide)}
    for i, (en, tr) in enumerate(index.pairs):
        for _, j in index.near(en, BENZER):
            if j <= i:
                continue
            parent[root(j)] = root(i)
            if difflib.SequenceMatcher(None, normalize(tr), normalize(index.pairs[j][1]), autojunk=False).ratio() < FARKLI:
                bad.update((i, j))
    groups = collections.defaultdict(list)
    for i in range(len(index.pairs)):
        groups[root(i)].append(i)
    return [[index.pairs[i] for i in g] for g in groups.values() if any(i in bad for i in g)]


def group_id(group):
    return hashlib.sha256("|".join(sorted(key(en) for en, _ in group)).encode()).hexdigest()[:16]


def prompt(title, lines, guide=None, context=None, similar=None):
    system = (f"Sen \"{title}\" oyununun profesyonel Türkçe altyazı çevirmenisin. Sana oyundaki İngilizce diyalog "
              "satırları JSON dizisi olarak verilecek. Her birini doğal, akıcı, oyuncuların konuştuğu gibi Türkçe "
              "altyazıya çevir. Karakter, yer, marka ve görev adlarını çevirme. Argo ve küfrün tonunu koru. Anlamı "
              "eklemeden ya da kısaltmadan ver. Satırlar oyundaki sırayla gelir: bağlamı kullan, aynı ifadeyi her "
              "yerde aynı çevir, bir karakterin hitabı (sen/siz) sahne boyunca değişmesin. Satırlar ekrandan okunduğu "
              "için harfleri bozuk ya da ucu kesik olabilir: asıl cümleyi anla, onu düzgün Türkçeyle çevir, bozukluğu "
              "çeviriye taşıma. Ne dediği anlaşılamayan satır için uydurma, boş dize ver.")
    if guide:
        text = " ".join(lines)
        keep = [k for k in guide["keep"] if _has(text, k)]
        terms = {k: v for k, v in guide["terms"].items() if _has(text, k)}
        if keep:
            system += "\nAynen bırakılacak adlar: " + ", ".join(keep) + "."
        if terms:
            system += "\nSabit terimler (her zaman böyle çevir): " + "; ".join(f"{k} = {v}" for k, v in terms.items()) + "."
        if guide["rules"]:
            system += "\nKurallar:\n- " + "\n- ".join(guide["rules"])
    if context:
        system += ("\nBağlam, hemen önceki satırlar ve çevirileri (bunları çevirme, yalnız tutarlılık için):\n"
                   + "\n".join(f"{en} → {tr}" for en, tr in context))
    if similar:
        system += ("\nDaha önce çevrilmiş benzer satırlar (aynı cümlenin başka okunuşuysa aynı çeviriyi kullan; "
                   "eski çeviri belirgin yanlışsa doğrusunu yaz):\n" + "\n".join(f"{en} → {tr}" for en, tr in similar))
    system += ("\nYalnız şu biçimde JSON döndür: {\"ceviriler\": [\"...\", ...]} — dizi girdiyle aynı uzunlukta ve "
               "aynı sırada olmalı.")
    return system, json.dumps(lines, ensure_ascii=False)


def review_prompt(title, items, guide=None):
    system = (f"Sen \"{title}\" oyununun Türkçe altyazı editörüsün. Sana İngilizce satır, taslak çeviri ve denetimin "
              "bulduğu sorunlar verilecek. Sorunları gidererek çeviriyi düzelt; doğal ve akıcı kalsın, anlam değişmesin.")
    if guide and guide["rules"]:
        system += "\nKurallar:\n- " + "\n- ".join(guide["rules"])
    system += ("\nYalnız şu biçimde JSON döndür: {\"ceviriler\": [\"...\", ...]} — her öğe için düzeltilmiş çeviri, "
               "girdiyle aynı sırada.")
    return system, json.dumps([{"en": en, "taslak": tr, "sorunlar": iss} for en, tr, iss in items], ensure_ascii=False)


def audit_prompt(title, groups, guide=None):
    system = (f"Sen \"{title}\" oyununun Türkçe altyazı editörüsün. Sana öbekler halinde İngilizce satırlar ve şimdiki "
              "çevirileri verilecek. Bir öbekteki satırlar birbirine çok benziyor; çoğu, aynı cümlenin ekrandan farklı "
              "(harfi bozuk, ucu kesik) okunmuş hali. Öbekteki okunuşları karşılaştırıp asıl cümleyi bul ve anlama en "
              "yakın, doğal çeviriyi yaz. Aynı cümlenin okunuşları aynı çeviriyi alsın. Gerçekten farklı şey söyleyen "
              "satırları (olumlu/olumsuz, farklı sayı, ad ya da yön) birbirine benzetme. Zaten doğru olan çeviriyi "
              "değiştirme.")
    if guide:
        text = " ".join(en for g in groups for en, _ in g)
        keep = [k for k in guide["keep"] if _has(text, k)]
        terms = {k: v for k, v in guide["terms"].items() if _has(text, k)}
        if keep:
            system += "\nAynen bırakılacak adlar: " + ", ".join(keep) + "."
        if terms:
            system += "\nSabit terimler: " + "; ".join(f"{k} = {v}" for k, v in terms.items()) + "."
        if guide["rules"]:
            system += "\nKurallar:\n- " + "\n- ".join(guide["rules"])
    system += ("\nYalnız şu biçimde JSON döndür: {\"ceviriler\": [\"...\", ...]} — bütün öbeklerin bütün satırları için "
               "birer çeviri, girdideki sırayla tek dizide.")
    return system, json.dumps([[{"en": en, "tr": tr} for en, tr in g] for g in groups], ensure_ascii=False)


class ClaudeOlmadi(Exception):
    """Claude bu isteği yapamadı. kalici: bu çalışmada yeniden denemenin anlamı yok (anahtar, kredi, tavan)."""

    def __init__(self, message, kalici=True):
        super().__init__(message)
        self.kalici = kalici


_claude_client = None
claude_usd = 0.0  # bu çalışmada harcanan (yaklaşık)


def _claude(system, user, count):
    """Çeviri dizisini döndürür. Geçici hataları (429, 5xx, bağlantı) SDK kendisi yeniden dener."""
    global _claude_client, claude_usd
    try:
        import anthropic
    except ImportError:
        raise ClaudeOlmadi("anthropic paketi kurulu değil")
    if _claude_client is None:
        _claude_client = anthropic.Anthropic(max_retries=4)
    problem = ""
    for _ in range(2):  # şemaya ya da satır sayısına uymayan yanıt bir kez daha sorulur
        if claude_usd >= CLAUDE_GUNLUK_USD:
            raise ClaudeOlmadi(f"günlük tavan doldu ({CLAUDE_GUNLUK_USD:g} dolar)")
        try:
            res = _claude_client.beta.messages.create(
                model=CLAUDE_MODEL, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": user}],
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": {
                    "type": "object", "required": ["ceviriler"], "additionalProperties": False,
                    "properties": {"ceviriler": {"type": "array", "items": {"type": "string"}}}}}})
        except anthropic.AuthenticationError:
            raise ClaudeOlmadi("anahtar geçersiz")
        except anthropic.RateLimitError as e:
            raise ClaudeOlmadi(f"hız ya da harcama sınırı ({str(e)[:120]})")
        except anthropic.APIStatusError as e:  # kredi bitince 400 "credit balance is too low" gelir
            raise ClaudeOlmadi(f"HTTP {e.status_code} ({str(e)[:160]})")
        except anthropic.APIConnectionError as e:
            raise ClaudeOlmadi(f"bağlantı hatası ({str(e)[:120]})")
        u = res.usage
        claude_usd += ((u.input_tokens or 0) * CLAUDE_FIYAT[0] + (u.output_tokens or 0) * CLAUDE_FIYAT[1]) / 1e6
        if res.stop_reason == "refusal":
            raise ClaudeOlmadi("model bu partiyi reddetti", kalici=False)
        if res.stop_reason != "end_turn":
            problem = f"yanıt yarım kaldı ({res.stop_reason})"
            continue
        try:
            out = json.loads([b.text for b in res.content if b.type == "text"][-1])["ceviriler"]
        except (ValueError, KeyError, IndexError):
            problem = "bozuk yanıt"
            continue
        if len(out) == count:
            return out
        problem = f"{count} yerine {len(out)} çeviri geldi"
    raise ClaudeOlmadi(problem, kalici=False)


def translate_claude(title, lines, guide=None, context=None, similar=None):
    return _claude(*prompt(title, lines, guide, context, similar), len(lines))


def review_claude(title, items, guide=None):
    return _claude(*review_prompt(title, items, guide), len(items))


def audit_claude(title, groups, guide=None):
    return _claude(*audit_prompt(title, groups, guide), sum(map(len, groups)))


def translate_github(title, lines, guide=None, context=None, similar=None):
    return _github(*prompt(title, lines, guide, context, similar))


def review_github(title, items, guide=None):
    return _github(*review_prompt(title, items, guide))


def _github(system, user):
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


def translate_gemini(title, lines, guide=None, context=None, similar=None):
    return _gemini(*prompt(title, lines, guide, context, similar))


def review_gemini(title, items, guide=None):
    return _gemini(*review_prompt(title, items, guide))


def _gemini(system, user):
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


def with_retry(fn, *args):
    """Geçici sunucu hatalarında (5xx, zaman aşımı) bekleyip yeniden dener; kalıcı hatayı ve kotayı hemen iletir."""
    for i, wait in enumerate((*BEKLEME, None)):
        try:
            return fn(*args)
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


def past_rows(until):
    """İmlecin geçtiği (daha önce işlenmiş) satırlar. İngilizceleri yamada durmaz, yalnız havuzda vardır."""
    rows, after = [], 0
    while after < until:
        part = http_json(f"{HAVUZ_URL}?sonra={after}&adet=5000", timeout=60).get("satirlar") or []
        rows += [r for r in part if int(r["id"]) <= until]
        if len(part) < 5000:
            break
        after = int(part[-1]["id"])
    return rows


def main():
    global claude_usd
    claude_usd = 0.0
    status = read_status()
    if os.environ.get("HAVUZ_YEDEK") == "true" and int(status.get("son_calisma") or 0) > time.time() - YEDEK_ARALIK:
        print("Yedek zamanlama: ana çalışma zaten yapılmış, çıkılıyor.")
        return 0
    use_gemini = bool(os.environ.get("GEMINI_API_KEY"))
    use_github = not use_gemini and bool(os.environ.get("HAVUZ_GITHUB_MODELS"))
    use_claude = bool(os.environ.get("ANTHROPIC_API_KEY"))
    if not (use_claude or use_gemini or use_github):
        print("ANTHROPIC_API_KEY ve GEMINI_API_KEY sırları yok: çeviri atlandı, satırlar havuzda bekliyor.")
        return 0
    if os.environ.get("HAVUZ_DENEME") == "true":
        fn = translate_claude if use_claude else translate_gemini if use_gemini else translate_github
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
    if not rows and not use_claude:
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

    def translate(*args):
        return (translate_gemini if use_gemini else translate_github)(*args)

    def review(*args):
        return (review_gemini if use_gemini else review_github)(*args)

    claude_off = None  # Claude bu çalışmada bırakıldıysa nedeni
    used = collections.Counter()  # çevirmen → istek

    def translate_with_fallback(*args, fn=translate):
        """Önce Claude; olmazsa Gemini. Gemini'de ana model yoğunsa ya da kotası dolduysa sıradaki modelle sürdürür."""
        global GEMINI_MODEL
        nonlocal claude_off
        if use_claude and not claude_off:
            try:
                out = (translate_claude if fn is translate else review_claude)(*args)
                used[CLAUDE_MODEL] += 1
                return out
            except ClaudeOlmadi as e:
                print("Claude:", e)
                if e.kalici:
                    claude_off = str(e)
        if not (use_gemini or use_github):
            raise KotaDoldu(f"Claude: {claude_off or 'parti çevrilemedi'}")
        out = other_engine(*args, fn=fn)
        used[GEMINI_MODEL if use_gemini else GH_MODEL] += 1
        return out

    def other_engine(*args, fn):
        global GEMINI_MODEL
        while True:
            try:
                return with_retry(fn, *args)
            except (KotaDoldu, urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
                transient = not isinstance(e, urllib.error.HTTPError) or e.code in GECICI
                rest = GEMINI_MODELS[GEMINI_MODELS.index(GEMINI_MODEL) + 1:] if GEMINI_MODEL in GEMINI_MODELS else []
                if not use_gemini or not transient or not rest:
                    raise
                print(f"{GEMINI_MODEL} kullanılamıyor ({str(e)[:120]}); {rest[0]} modeline geçiliyor.")
                GEMINI_MODEL = rest[0]

    # Oyunların çevrilmiş satırları (İngilizcesi havuzdan, Türkçesi yamadan): tutarlılık bunlara bakılarak sağlanır.
    past = collections.defaultdict(list)
    try:
        for r in past_rows(cursor):
            past[r.get("oyun")].append((r.get("metin") or "").strip())
    except Exception as e:
        print(f"Eski satırlar okunamadı ({e}); benzer satırlara bakılmadan sürüyor.")
    indexes = {}

    def index_of(gid):
        if gid not in indexes:
            indexes[gid] = Dizin()
            if known(gid):
                entries = pool_of(gid)["entries"]
                for en in past.get(gid, ()):
                    if key(en) in entries:
                        indexes[gid].add(en, entries[key(en)])
        return indexes[gid]

    print("Çevirmen:", f"Claude ({CLAUDE_MODEL})" if use_claude else f"Gemini ({GEMINI_MODEL})" if use_gemini else f"GitHub Models ({GH_MODEL})")

    # Satırlar id sırasıyla, aynı oyundan 40'lık partiler halinde çevrilir; imleç yalnız bitirilen yere ilerler.
    requests_made, added, new_cursor = 0, 0, cursor
    batch, batch_game, batch_last_id = [], None, cursor
    stopped = False
    stop_reason = None
    outcome = {}  # satır id → (oyun, sonuç); yalnız imlecin geçtikleri sayılır
    context = {}  # oyun → son çevrilen (en, tr) satırları
    reviewed = 0

    def flush():
        nonlocal requests_made, added, new_cursor, batch, batch_game, stopped, stop_reason, reviewed
        if not batch:
            return True
        if requests_made >= EN_COK_ISTEK:
            stopped, stop_reason = True, f"günlük istek sınırı ({EN_COK_ISTEK})"
            return False
        info, pool = game_info(batch_game), pool_of(batch_game)
        guide = load_guide(batch_game)
        lines = [r["metin"] for r in batch]
        try:
            # Sözlükteki hazır satırlar modele sorulmaz.
            out = [guide["lines"].get(normalize(l).lower()) for l in lines]
            ask = [i for i, t in enumerate(out) if t is None]
            if ask:
                got = translate_with_fallback(info["title"], [lines[i] for i in ask], guide, context.get(batch_game),
                                              similar_lines(index_of(batch_game), [lines[i] for i in ask]))
                requests_made += 1
                if isinstance(got, list) and len(got) == len(ask):
                    for i, t in zip(ask, got):
                        out[i] = t
                else:
                    out = None
            # Kural denetimi; sorunlu satırlar tek bir editör isteğinde düzeltilir.
            flagged = [(i, check(lines[i], out[i], guide)) for i in range(len(lines))] if out else []
            flagged = [(i, iss) for i, iss in flagged if iss]
            if flagged and requests_made < EN_COK_ISTEK:
                fixed = translate_with_fallback(info["title"], [(lines[i], out[i], iss) for i, iss in flagged], guide,
                                                fn=review)
                requests_made += 1
                if isinstance(fixed, list) and len(fixed) == len(flagged):
                    for (i, iss), t in zip(flagged, fixed):
                        if plausible(lines[i], t) and len(check(lines[i], t, guide)) < len(iss):
                            out[i] = t
                            reviewed += 1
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
                index_of(batch_game).add(en, out[i].strip())
                added += 1
                outcome[r["id"]] = (batch_game, "cevrilen")
        if ok:
            context[batch_game] = [(lines[i], out[i].strip()) for i in range(len(lines))
                                   if plausible(lines[i], out[i])][-BAGLAM:]
        new_cursor = batch[-1]["id"]
        batch, batch_game = [], None
        if not use_claude or claude_off:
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
    if not stopped and rows:
        if flush() and not stopped:
            new_cursor = max(new_cursor, rows[-1]["id"])

    # Tutarlılık denetimi: benzer satırların farklı çevirileri ve sözlüğe uymayanlar Claude'a öbek öbek sorulur.
    fixed_count = 0
    if use_claude and not claude_off:
        seen = set(_read_json(DENETIM).get("obekler") or [])
        before = len(seen)
        for gid in sorted(g for g in set(past) | set(indexes) if known(g)):
            guide, pool = load_guide(gid), pool_of(gid)
            groups = [g[i:i + PARTI] for g in inconsistent_groups(index_of(gid), guide) for i in range(0, len(g), PARTI)]
            groups = [g for g in groups if group_id(g) not in seen]
            while groups and not claude_off:
                part = [groups.pop(0)]
                while groups and sum(map(len, part)) + len(groups[0]) <= PARTI:
                    part.append(groups.pop(0))
                try:
                    out = audit_claude(game_info(gid)["title"], part, guide)
                    used[CLAUDE_MODEL] += 1
                except ClaudeOlmadi as e:
                    print("Claude (denetim):", e)
                    if e.kalici:
                        claude_off = str(e)
                    continue
                for (en, old_tr), t in zip([p for g in part for p in g], out):
                    if plausible(en, t) and t.strip() != old_tr and len(check(en, t, guide)) <= len(check(en, old_tr, guide)):
                        pool["entries"][key(en)] = t.strip()
                        pool["changed"] = True
                        fixed_count += 1
                seen.update(map(group_id, part))
        if len(seen) != before:
            with open(DENETIM, "w", encoding="utf-8") as f:
                json.dump({"obekler": sorted(seen)}, f, indent=0)
                f.write("\n")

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
                                            "durdu": stop_reason, "tutarlilik": fixed_count,
                                            "dolar": round(claude_usd, 3), "claude": claude_off,
                                            "model": used.most_common(1)[0][0] if used else
                                            CLAUDE_MODEL if use_claude else GEMINI_MODEL if use_gemini else GH_MODEL})
    print(f"Eklenen çeviri: {added}, editörde düzeltilen: {reviewed}, tutarlılık için düzeltilen: "
          f"{fixed_count}, Claude: {claude_usd:.2f} dolar, istek: {requests_made}, yeni imleç: {new_cursor}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
