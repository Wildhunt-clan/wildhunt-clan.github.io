#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GG-SYNC v1 — синхронизация описаний с godforge.gg в клановый сайт Wild Hunt.

Что делает:
  1. Обходит godforge.gg (карта сайта / индексные страницы) и собирает страницы
     героев, оружия и отпечатков.
  2. Разбирает текстовые секции: умения (уровни), пробуждения, отпечаток,
     эффект/уровни/локация оружия.
  3. Сравнивает со снапшотом прошлого запуска и готовит:
       gg_data.json    — свежие описания (их сайт накладывает поверх встроенных);
       gg_changes.json — блок «Изменения» (было -> стало, с подсветкой слов);
       changes_archive.json — вся история изменений.
  Тир-листы НЕ трогает: они, как и раньше, приходят на сайт из Google-таблиц.

Запуск:
  python gg_sync.py --baseline        # первый запуск: только зафиксировать базу
  python gg_sync.py                   # синхронизация: данные + изменения
  python gg_sync.py --out "C:\\site"   # куда писать файлы (по умолчанию — рядом со скриптом)
  python gg_sync.py --diag            # подробный отчёт: что удалось распарсить
  python gg_sync.py --selftest        # офлайн-проверка логики

Файлы gg_data.json и gg_changes.json кладутся рядом с HTML сайта — тот сам
их подхватывает (GG-SYNC уже встроен в страницу). Расписание — любой планировщик
(cron, Планировщик Windows, GitHub Actions).
"""

import argparse, difflib, hashlib, json, os, re, sys, time
import urllib.request, urllib.error

BASE = "https://godforge.gg"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
CACHE_DIR = ".gg_cache"
CACHE_TTL = 6 * 3600          # час-точно не менять, 6 часов по умолчанию
DELAY = 1.0                   # пауза между запросами, сек
MAX_PAGES = 400

# --- нормализация имён: слаг на godforge.gg -> имя героя на сайте (HERO[...] ключи) ---
MANUAL_NAMES = {
    # "morgan-le-fay": "Morgan Le Fay",   # при необходимости дописывать сюда
}

def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())

def slug_to_name(slug):
    slug = slug.strip().strip("/")
    if slug in MANUAL_NAMES:
        return MANUAL_NAMES[slug]
    parts = re.split(r"[-_\s]+", slug)
    out = " ".join(p[:1].upper() + p[1:] for p in parts if p)
    return out

# ============================= HTTP =============================
def fetch(url, ttl=CACHE_TTL):
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = hashlib.md5(url.encode()).hexdigest()
    path = os.path.join(CACHE_DIR, key + ".txt")
    if os.path.exists(path):
        if time.time() - os.path.getmtime(path) < ttl:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", "replace")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    time.sleep(DELAY)
    return html

# ============================= HTML -> текст =============================
TAG_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
BLOCK_END = re.compile(r"</(p|div|h[1-6]|li|tr|section|article|td|th)>", re.I)
TAG = re.compile(r"<[^>]+>")

def html_to_text(html):
    html = TAG_RE.sub(" ", html)
    html = BLOCK_END.sub("\n", html)
    txt = TAG.sub(" ", html)
    txt = txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    txt = txt.replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n\s*\n+", "\n", txt)
    return txt.strip()

# ============================= Парсеры =============================
AB_MARKS = [
    ("Basic", "Базовая"), ("Basic Skill", "Базовая"),
    ("Active", "Основная"), ("Core", "Основная"), ("Core Skill", "Основная"),
    ("Ultimate", "Ульта"), ("Ult", "Ульта"),
    ("Passive", "Пассивка"), ("Leader", "Лидер"),
]
LEVEL_RE = re.compile(r"\b(?:Level|Lvl|Rank)\s*([1-6])\s*[:\-–]\s*(.+)", re.I)

def find_sections(text):
    """Режет текст страницы по заголовкам — устойчиво к смене вёрстки."""
    lines = [l.strip() for l in text.split("\n")]
    return [l for l in lines if l]

def parse_hero(txt):
    """Достаёт умения, уровни, пробуждения, отпечаток. Best-effort."""
    out = {"abilities": "", "skills": [], "awakenings": [], "imprint": None}
    low = txt.lower()

    # --- умения: по маркерам Basic/Active/Ultimate/Passive ---
    blocks = {}
    marks = [(m.start(), ru) for en, ru in AB_MARKS
             for m in re.finditer(r"(?m)^\s*" + re.escape(en) + r"\b\s*[:\-–]?", txt, re.I)]
    marks.sort()
    for i, (pos, ru) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(txt)
        block = txt[pos:end].strip()
        # имя умения: слово(а) перед двоеточием
        head = re.match(r"^\s*([A-Za-zА-Яа-яЁё' \-]+?)\s*[:\-–]\s*(.*)$", block, re.S)
        body = block
        if head and head.group(1).strip().lower() not in ("basic","active","core","ultimate","passive","leader","ult"):
            body = head.group(0).strip()
        body = re.sub(r"^\s*[A-Za-z ]+\s*[:\-–]\s*", "", body, count=1)
        blocks.setdefault(ru, body.strip())

    if blocks:
        parts = []
        for ru, body in blocks.items():
            body = re.sub(r"\s+", " ", body)
            parts.append(ru + ": " + body)
        out["abilities"] = "\n".join(parts)

    # --- уровни умений ---
    lvls = {}
    for m in LEVEL_RE.finditer(txt):
        lvls.setdefault(m.group(1), m.group(2).strip())
    if lvls:
        out["skills"] = [{"ability": "", "type": "",
                          "lvls": [lvls.get(str(i), "") for i in range(2, 7)],
                          "note": ""}]

    # --- пробуждения ---
    aw = []
    for m in re.finditer(r"(?m)^\s*(?:Awakening|Awaken)\s*([1-9])\s*[:\-–]\s*(.+)$", txt, re.I):
        aw.append({"step": m.group(1), "ability": "", "effect": m.group(2).strip(), "note": ""})
    if aw:
        out["awakenings"] = aw

    # --- отпечаток ---
    im = re.search(r"(?is)imprint\s*bonus?\s*[:\-–]?\s*(.+?)(?:\n\s*\n|Overview|Skills|$)", txt)
    if not im:
        im = re.search(r"(?is)imprint\s*[:\-–]\s*(.+?)(?:\n\s*\n|$)", txt)
    if im:
        eff = re.sub(r"\s+", " ", im.group(1)).strip()
        nm = re.search(r"(?is)imprint[^:\n]*[:\-–]\s*([A-Z][A-Za-z' \-]{3,40})", txt)
        out["imprint"] = {"name_en": (nm.group(1).strip() if nm else ""), "effect": eff}
    return out

def parse_weapon(txt):
    out = {}
    def grab(pat):
        m = re.search(pat, txt, re.I | re.S)
        return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    out["effect"] = grab(r"(?is)\beffect\s*[:\-–]\s*(.+?)(?:\n\s*\n|Levels?|Location|$)")
    lv = [m.group(2).strip() for m in sorted(
        LEVEL_RE.finditer(txt), key=lambda m: int(m.group(1)))]
    if lv:
        out["levels"] = " / ".join(lv)
    out["loc"] = grab(r"(?is)\blocation\s*[:\-–]\s*(.+?)(?:\n\s*\n|$)")
    out["cd"] = grab(r"(?is)\bcooldown\s*[:\-–]\s*([^\n]{1,30})")
    if re.search(r"\blegendary\b", txt, re.I): out["rarity"] = "Легендарное"
    elif re.search(r"\bepic\b", txt, re.I): out["rarity"] = "Эпическое"
    elif re.search(r"\brare\b", txt, re.I): out["rarity"] = "Редкое"
    return out

# ============================= Обход =============================
def discover():
    """Карта сайта godforge.gg: сначала sitemap.xml, иначе индексные страницы."""
    urls = {"heroes": [], "weapons": [], "imprints": []}
    try:
        sm = fetch(BASE + "/sitemap.xml", ttl=24 * 3600)
        found = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sm)
    except Exception:
        found = []
    if not found:
        for p in ("/heroes", "/weapons", "/imprints"):
            try:
                page = fetch(BASE + p)
                found += re.findall(r'href="(/[^"#?]+)"', page)
            except Exception:
                pass
        found = [BASE + u for u in found if u.startswith("/")]
    for u in found:
        if "/heroes/" in u: urls["heroes"].append(u)
        elif "/weapons/" in u: urls["weapons"].append(u)
        elif "/imprints/" in u or "/imprint/" in u: urls["imprints"].append(u)
    for k in urls:
        seen, dedup = set(), []
        for u in urls[k]:
            if u not in seen:
                seen.add(u); dedup.append(u)
        urls[k] = dedup[:MAX_PAGES]
    return urls

def crawl(diag=False):
    urls = discover()
    if diag:
        print("[diag] найдено: героев %d, оружий %d, отпечатков %d" %
              (len(urls["heroes"]), len(urls["weapons"]), len(urls["imprints"])))
    heroes, weapons, imprints = {}, {}, {}
    for u in urls["heroes"]:
        slug = u.rstrip("/").split("/")[-1]
        name = slug_to_name(slug)
        try:
            page = fetch(u)
            p = parse_hero(html_to_text(page))
            heroes[name] = p
            if diag:
                print("[diag] %s: умения=%s уровни=%s пробуждения=%s отпечаток=%s" % (
                    name, "да" if p["abilities"] else "НЕТ",
                    len(p["skills"]), len(p["awakenings"]),
                    "да" if p["imprint"] else "НЕТ"))
        except Exception as e:
            if diag: print("[diag] ошибка %s: %s" % (u, e))
    for u in urls["weapons"]:
        slug = u.rstrip("/").split("/")[-1]
        name = slug_to_name(slug)
        try:
            page = fetch(u)
            weapons[name] = parse_weapon(html_to_text(page))
        except Exception as e:
            if diag: print("[diag] ошибка %s: %s" % (u, e))
    # отпечатки, найденные на страницах героев (у каждого героя свой)
    for name, p in heroes.items():
        if p.get("imprint"):
            imprints[name] = p["imprint"]
    return heroes, weapons, imprints

# ============================= Дифф =============================
def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def word_diff_html(a, b):
    toks = lambda s: re.findall(r"\S+|\s+", s)
    ta, tb = toks(a or ""), toks(b or "")
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    out = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.append(esc("".join(ta[i1:i2])))
        elif op == "delete":
            out.append("<del>" + esc("".join(ta[i1:i2])) + "</del>")
        elif op == "insert":
            out.append("<ins>" + esc("".join(tb[j1:j2])) + "</ins>")
        else:
            out.append("<del>" + esc("".join(ta[i1:i2])) + "</del>")
            out.append("<ins>" + esc("".join(tb[j1:j2])) + "</ins>")
    return "".join(out)

def collect_pairs(overrides):
    """Плоский список (kind, title, key, old_text, new_text) по всем секциям."""
    for en, txt in (overrides.get("heroAbilities") or {}).items():
        yield ("skills", "Герой %s — умения" % en, "heroAbilities|" + en, txt)
    for en, arr in (overrides.get("skills") or {}).items():
        for i, s in enumerate(arr or []):
            if s.get("lvls"):
                yield ("skills", "Герой %s — уровни умений" % en, "skills|%s|%d" % (en, i), " / ".join(s["lvls"]))
    for en, o in (overrides.get("imprints") or {}).items():
        if o.get("effect"):
            yield ("imprint", "Отпечаток %s" % en, "imprint|" + en, o["effect"])
    for en, o in (overrides.get("weapons") or {}).items():
        if o.get("effect"):
            yield ("weapon", "Оружие %s" % en, "weapon|" + en, o["effect"])

# ============================= Основной ход =============================
def build_package(heroes, weapons, imprints):
    heroAbilities, skills, awakenings, imps, wpn = {}, {}, {}, {}, {}
    for name, p in heroes.items():
        if p.get("abilities"): heroAbilities[name] = p["abilities"]
        if p.get("skills"): skills[name] = p["skills"]
        if p.get("awakenings"): awakenings[name] = p["awakenings"]
        if p.get("imprint"): imps[name] = p["imprint"]
    for name, p in weapons.items():
        wpn[name] = p
    return {
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S+03:00"),
        "source": BASE,
        "overrides": {"heroAbilities": heroAbilities, "skills": skills,
                      "awakenings": awakenings, "imprints": imps, "weapons": wpn},
    }

def flatten(pkg):
    """Текущее состояние в плоском виде для снапшота: ключ -> текст."""
    flat = {}
    ov = pkg["overrides"]
    for en, t in (ov.get("heroAbilities") or {}).items():
        flat["skills|" + en] = t
    for en, arr in (ov.get("skills") or {}).items():
        for i, s in enumerate(arr or []):
            flat["skills|%s|%d|lvls" % (en, i)] = " / ".join(s.get("lvls") or [])
    for en, o in (ov.get("imprints") or {}).items():
        if o.get("effect"): flat["imprint|" + en] = o["effect"]
    for en, o in (ov.get("weapons") or {}).items():
        for k in ("effect", "levels", "loc", "cd"):
            if o.get(k): flat["weapon|%s|%s" % (en, k)] = o[k]
    return flat

def make_changes(old_flat, new_flat, ts):
    items = []
    for key, new_text in new_flat.items():
        old_text = old_flat.get(key)
        if old_text is None:
            items.append({"id": hashlib.md5(key.encode()).hexdigest()[:10],
                          "ts": ts, "kind": key.split("|")[0],
                          "title": key.replace("|", " — "),
                          "diff_html": "<ins>" + esc(new_text[:600]) + "</ins>"})
        elif old_text != new_text:
            items.append({"id": hashlib.md5(key.encode()).hexdigest()[:10],
                          "ts": ts, "kind": key.split("|")[0],
                          "title": key.replace("|", " — "),
                          "diff_html": word_diff_html(old_text, new_text)})
    for key, old_text in old_flat.items():
        if key not in new_flat:
            items.append({"id": hashlib.md5(key.encode()).hexdigest()[:10],
                          "ts": ts, "kind": "gone",
                          "title": key.replace("|", " — "),
                          "diff_html": "<del>" + esc(old_text[:300]) + "</del>"})
    return items

def selftest():
    old = {"imprint|Hel": "When this hero defeats an enemy, increase this hero's Divinity by 50%.",
           "weapon|aegis": "Shield allies."}
    new = {"imprint|Hel": "When this hero defeats an enemy, increase this hero's Divinity by 100%.",
           "weapon|aegis": "Shield allies."}
    ch = make_changes(old, new, "2026-12-03")
    assert len(ch) == 1 and "50%" in ch[0]["diff_html"] and "100%" in ch[0]["diff_html"]
    assert "<del>" in ch[0]["diff_html"] and "<ins>" in ch[0]["diff_html"]
    pkg = build_package({"Anubis": {"abilities": "Basic: test", "skills": [], "awakenings": [], "imprint": None}}, {}, {})
    flat = flatten(pkg)
    assert flat["skills|Anubis"] == "Базовая: test" or "test" in flat["skills|Anubis"]
    print("SELFTEST OK")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", action="store_true", help="первый запуск: зафиксировать базу")
    ap.add_argument("--out", default=".", help="куда писать gg_data.json / gg_changes.json")
    ap.add_argument("--diag", action="store_true", help="подробный отчёт парсинга")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest(); return

    os.makedirs(args.out, exist_ok=True)
    snap_path = os.path.join(CACHE_DIR, "snapshot.json")
    arch_path = os.path.join(CACHE_DIR, "changes_archive.json")
    old_flat = {}
    if os.path.exists(snap_path):
        with open(snap_path, "r", encoding="utf-8") as f:
            old_flat = json.load(f)

    heroes, weapons, imprints = crawl(diag=args.diag)
    pkg = build_package(heroes, weapons, imprints)
    new_flat = flatten(pkg)
    ts = time.strftime("%Y-%m-%d")
    items = [] if args.baseline else make_changes(old_flat, new_flat, ts)

    archive = []
    if os.path.exists(arch_path):
        with open(arch_path, "r", encoding="utf-8") as f:
            archive = json.load(f)
    archive.extend(items)

    with open(os.path.join(args.out, "gg_data.json"), "w", encoding="utf-8") as f:
        json.dump(pkg, f, ensure_ascii=False, indent=1)
    with open(os.path.join(args.out, "gg_changes.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_at": pkg["fetched_at"], "items": items[-60:]}, f, ensure_ascii=False, indent=1)
    with open(arch_path, "w", encoding="utf-8") as f:
        json.dump(archive, f, ensure_ascii=False, indent=1)
    with open(snap_path, "w", encoding="utf-8") as f:
        json.dump(new_flat, f, ensure_ascii=False, indent=1)

    print("Готово: героев %d, оружий %d, отпечатков %d; изменений: %d" %
          (len(heroes), len(weapons), len(imprints), len(items)))
    print("gg_data.json и gg_changes.json записаны в:", os.path.abspath(args.out))

if __name__ == "__main__":
    main()
