"""
goods.py — آگهی‌های خرید (خودرو و کیس کامپیوتر): خواندن مشخصات، ارزش‌گذاری و کارت گزارش.

ارزش‌گذاری قانون‌محور است: از روی همه‌ی آگهی‌های همان جست‌وجو یک مدل قیمت ساخته می‌شود
(رگرسیون روی لگاریتم قیمت) و قیمت هر آگهی با «قیمت مورد انتظار» خودش مقایسه می‌شود.
value_pct مثبت یعنی آگهی ارزان‌تر از بازار است.
"""

from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path
from statistics import median

from divar_rent import (WEB, _amount_attr, _attr, en_digits, fa_digits, jaccard, money, norm_text, parse_amount,
                        shared_images)

# ------------------------------------------------------------------ کمک‌ها


def _num(v) -> int | None:
    m = re.search(r"\d+", en_digits(v).replace(",", "").replace("٬", ""))
    return int(m.group()) if m else None


def _has(text: str, *words) -> bool:
    t = norm_text(text)
    return any(norm_text(w) in t for w in words)


def _is_dealer(info: dict) -> bool:
    # دیوار business_type را برای خودرو و کامپیوتر خالی می‌دهد؛ ردیف لیست «نمایشگاه در …» دارد
    texts = info.get("row_texts") or []
    return len(texts) > 2 and _has(texts[2], "نمایشگاه", "فروشگاه")


def _base(info: dict, det: dict, kind: str) -> dict:
    a = det.get("attrs", {})
    price = _amount_attr(a, "قیمت")
    if price is None:  # متن ردیف لیست، مثلاً «۲,۴۰۰,۰۰۰,۰۰۰ تومان»
        for t in info.get("row_texts", []):
            if "تومان" in t:
                price = parse_amount(t)
                break
    return {
        "kind": kind,
        "token": info["token"],
        "url": f"{WEB}/v/{info['token']}",
        "title": det.get("title") or info["title"],
        "district": info.get("district") or "",
        "description": det.get("description", ""),
        "price": price,
        "agency": _is_dealer(info) or (bool(det.get("business_type")) and det.get("business_type") != "personal"),
        "images": det.get("images", []) or ([info["thumb"]] if info.get("thumb") else []),
        "photos": det.get("photos", []),
        "img_hashes": [],
    }


# ------------------------------------------------------------------ خودرو

def _body_issue(score: str | None, text: str) -> int | None:
    """۰ سالم، ۱ خط‌وخش/صافکاری بی‌رنگ، ۲ رنگ‌شدگی/تعویض/تصادفی، ۳ اوراقی. None یعنی نامعلوم."""
    if score:
        s = norm_text(score)
        if "اوراق" in s:
            return 3
        if any(w in s for w in ("رنگ شدگی", "رنگ شده", "دوررنگ", "دور رنگ", "تمام رنگ", "تصادف", "تعویض")):
            return 2
        if "بی خط" in s:  # «سالم و بی‌خط و خش»
            return 0
        if any(w in s for w in ("خط و خش", "صافکاری", "لیسه")):
            return 1
        if "سالم" in s:
            return 0
    t = norm_text(text)
    if any(w in t for w in ("تصادفی", "دوررنگ", "دور رنگ", "تمام رنگ", "اتاق تعویض")):
        return 2
    if any(w in t for w in ("بی رنگ", "بدون رنگ", "فابریک")):
        return 0
    return None


def build_car(info: dict, det: dict) -> dict:
    a = det.get("attrs", {})
    cond = det.get("conditions", {})
    l = _base(info, det, "car")
    km = _amount_attr(a, "کارکرد")
    if km is None:
        for t in info.get("row_texts", []):
            if "کیلومتر" in t:
                km = 0 if "صفر" in t else _num(t)
    year = None
    for y in re.findall(r"\d{4}", en_digits(_attr(a, "سالتولید", "مدل(") or "")):
        if 1300 < int(y) < 1500:
            year = int(y)
            break

    def score(*needles):
        for k, v in cond.items():
            if any(n in k for n in needles):
                return v
        return None

    body = score("بدنه")
    mech = [score("موتور"), score("شاسی"), score("گیربکس")]
    l.update({
        "model": _attr(a, "برندومدل") or "",
        "km": km, "year": year,
        "color": _attr(a, "رنگ") or "",
        "gearbox": _attr(a, "گیربکس") or "",
        "body": body or "",
        "body_issue": _body_issue(body, l["title"] + " " + l["description"]),
        "mech_issues": sum(1 for m in mech if m and "سالم" not in m),
        "conditions": cond,
    })
    return l


# ------------------------------------------------------------------ کیس

_PARTS = None


def parts() -> dict:
    global _PARTS
    if _PARTS is None:
        p = json.loads((Path(__file__).with_name("pc_parts.json")).read_text(encoding="utf-8"))
        p["gpu_re"] = [(name, re.compile(rx), score) for name, rx, score in p["gpus"]]
        _PARTS = p
    return _PARTS


def _spaced(text: str) -> str:
    """'RTX4070Ti' → 'rtx 4070 ti'؛ تا الگوها مرز کلمه داشته باشند."""
    t = norm_text(text).replace("_", " ")
    t = re.sub(r"(?<=\d)(?=[^\d\s])|(?<=[^\d\s])(?=\d)", " ", t)
    return t.replace("رایزن", "ryzen").replace("زئون", "xeon")


def find_gpu(t: str) -> tuple[str, int] | None:
    best = None
    for name, rx, score in parts()["gpu_re"]:
        if rx.search(t) and (best is None or score > best[1]):
            best = (name, score)
    return best


def find_cpu(t: str) -> tuple[str, int] | None:
    c = parts()["cpu"]
    found = []
    for m in re.finditer(r"\bi ([3579]) (\d{4,5})\b", t):
        tier, num = m.group(1), m.group(2)
        gen = num[:2] if len(num) == 5 else num[0]
        if gen in c["intel_gen"]:
            found.append((f"Core i{tier}-{num}", c["intel_tier"][tier] * c["intel_gen"][gen]))
    for m in re.finditer(r"\bultra ([579]) (\d{3})\b", t):
        found.append((f"Core Ultra {m.group(1)} {m.group(2)}", c["intel_tier"][m.group(1)] * c["intel_ultra"]))
    for m in re.finditer(r"\b(?:ryzen|r) ([3579]) (\d{4})( x 3 d)?", t):
        tier, num = m.group(1), m.group(2)
        if num[0] in c["amd_gen"]:
            f = c["amd_tier"][tier] * c["amd_gen"][num[0]] * (c["x3d_bonus"] if m.group(3) else 1)
            found.append((f"Ryzen {tier} {num}{'X3D' if m.group(3) else ''}", f))
    if not found and re.search(r"\bxeon\b|\be 5 \d{4} v\b", t):
        return "Xeon", c["xeon"]
    if not found:
        return None
    name, f = max(found, key=lambda x: x[1])
    return name, round(min(f, 1.1) * 100)


RAM_SIZES = {4, 8, 12, 16, 24, 32, 48, 64, 96, 128}


def find_ram(t: str) -> int | None:
    unit = r"(?:gb|g|گیگ|گیگابایت)"
    for rx in (rf"\b(\d{{1,3}}) ?{unit}? ?(?:ram|رم)\b",
               rf"\b(?:ram|رم) ?(?:ddr ?\d)? ?(\d{{1,3}}) ?{unit}",
               rf"\b(\d{{1,3}}) ?{unit} ?ddr ?\d"):
        for m in re.finditer(rx, t):
            if int(m.group(1)) in RAM_SIZES:
                return int(m.group(1))
    return None


def build_pc(info: dict, det: dict) -> dict:
    a = det.get("attrs", {})
    l = _base(info, det, "pc")
    t = _spaced(l["title"] + " " + l["description"])
    gpu, cpu, ram = find_gpu(t), find_cpu(t), find_ram(t)
    perf = None
    if gpu:
        ram_part = min(ram or 16, 64) / 64 * 100
        perf = round(0.7 * gpu[1] + 0.25 * (cpu[1] if cpu else 40) + 0.05 * ram_part, 1)
    l.update({
        "condition": _attr(a, "وضعیت") or "",
        "system_type": _attr(a, "نوعسیستم") or "",
        "gpu": gpu[0] if gpu else None, "gpu_score": gpu[1] if gpu else None,
        "cpu": cpu[0] if cpu else None, "cpu_score": cpu[1] if cpu else None,
        "ram": ram, "perf": perf,
    })
    return l


# ------------------------------------------------------------------ فیلتر

NEW_CAR_KM = 1000  # نمایشگاه‌ها خودروی صفر را با چند ده کیلومتر کارکرد می‌گذارند


def excluded(l: dict, sc: dict) -> bool:
    """آگهی‌هایی که اصلاً جزو بازار این جست‌وجو نیستند (و در مدل قیمت هم نمی‌آیند)."""
    text = norm_text(l["title"] + " " + l["description"])
    if any(norm_text(t) in text for t in sc.get("exclude_terms", [])):
        return True
    if sc.get("exclude_agencies") and l["agency"]:
        return True
    if l["kind"] == "car" and sc.get("exclude_new") and l.get("km") is not None and l["km"] <= NEW_CAR_KM:
        return True
    return False


def in_range(l: dict, sc: dict) -> bool:
    f = sc.get("filters") or {}
    checks = [("max_price", l.get("price"), lambda v, lim: v <= lim),
              ("min_price", l.get("price"), lambda v, lim: v >= lim),
              ("min_year", l.get("year"), lambda v, lim: v >= lim),
              ("max_km", l.get("km"), lambda v, lim: v <= lim),
              ("min_perf", l.get("perf"), lambda v, lim: v >= lim)]
    return all(f.get(k) is None or v is None or ok(v, f[k]) for k, v, ok in checks)


# ------------------------------------------------------------------ رگرسیون

def _solve(A: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-12:
            continue
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c] / M[c][c]
                M[r] = [x - f * y for x, y in zip(M[r], M[c])]
    return [M[i][n] / M[i][i] if abs(M[i][i]) >= 1e-12 else 0.0 for i in range(n)]


def _lstsq(X: list[list[float]], y: list[float], ridge: float = 1e-3) -> list[float]:
    k = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) + (ridge if i == j and i else 0) for j in range(k)] for i in range(k)]
    return _solve(A, [sum(r[i] * v for r, v in zip(X, y)) for i in range(k)])


def _dot(b, x):
    return sum(p * q for p, q in zip(b, x))


def robust_fit(X: list[list[float]], y: list[float]) -> list[float]:
    """کمترین مربعات، بعد یک بار دیگر بدون داده‌های پرت (باقیمانده بیش از ۲٫۵ MAD)."""
    b = _lstsq(X, y)
    res = [v - _dot(b, x) for x, v in zip(X, y)]
    mid = median(res)
    mad = median(abs(r - mid) for r in res) * 1.4826
    if mad > 0:
        keep = [i for i, r in enumerate(res) if abs(r - mid) <= 2.5 * mad]
        if len(keep) >= len(X[0]) + 3 and len(keep) < len(X):
            b = _lstsq([X[i] for i in keep], [y[i] for i in keep])
    return b


def _apply_fit(items: list[dict], feats, min_n: int) -> bool:
    """روی آگهی‌های قابل‌اعتماد مدل می‌سازد و expected/value_pct را برای همه پر می‌کند."""
    train = [l for l in items if not l["suspicious"] and feats(l) is not None]
    if len(train) < min_n:
        return False
    b = robust_fit([feats(l) for l in train], [math.log(l["price"]) for l in train])
    for l in items:
        x = feats(l)
        if x is None or l["suspicious"]:
            continue
        l["expected"] = int(math.exp(_dot(b, x)))
        l["value_pct"] = (l["expected"] - l["price"]) / l["expected"]
    return True


def valuate(items: list[dict], kind: str, sc: dict) -> str:
    """suspicious، expected و value_pct را پر می‌کند؛ یک خط توضیح روش برای گزارش برمی‌گرداند."""
    for l in items:
        l["expected"] = l["value_pct"] = None
        l["cost"] = l.get("price")
    if kind == "car":
        by_model: dict = {}
        for l in items:
            if l["price"]:
                by_model.setdefault(l["model"], []).append(l["price"])
        med = {m: median(v) for m, v in by_model.items()}
        for l in items:
            l["suspicious"] = not l["price"] or l["price"] < 0.4 * med.get(l["model"], 0)
        models = sorted(med, key=lambda m: -len(by_model[m]))[1:]  # مدل پرتعداد = مبنا

        def feats(l):
            if l["year"] is None or l["km"] is None:
                return None
            bi = l["body_issue"]
            return ([1.0, l["year"] - 1400, l["km"] / 10_000, bi or 0, 1.0 if bi is None else 0.0,
                     l["mech_issues"], 1.0 if l["agency"] else 0.0]
                    + [1.0 if l["model"] == m else 0.0 for m in models])

        ok = _apply_fit(items, feats, max(12, 7 + len(models) + 5))
        return ("قیمت مورد انتظار از روی همه‌ی آگهی‌های همین جست‌وجو با مدل، سال، کارکرد، وضعیت بدنه و فنی "
                "و نمایشگاهی بودن برآورد شده است." if ok else "آگهی‌ها برای ارزش‌گذاری کافی نبودند.")
    # کیس
    floor = sc.get("min_plausible_price", 5_000_000)
    for l in items:
        l["suspicious"] = not l["price"] or l["price"] < floor
        l["perf_per_10m"] = round(l["perf"] / (l["price"] / 10_000_000), 2) if l["perf"] and l["price"] else None

    def feats(l):
        if l["gpu_score"] is None:
            return None
        c = norm_text(l["condition"])
        return [1.0, l["gpu_score"] / 10, (l["cpu_score"] or 0) / 10, 1.0 if l["cpu_score"] is None else 0.0,
                (l["ram"] or 0) / 16, 1.0 if l["ram"] is None else 0.0,
                1.0 if c == "نو" else 0.0, 1.0 if "تعمیر" in c else 0.0, 1.0 if l["agency"] else 0.0]

    ok = _apply_fit(items, feats, 20)
    return ("امتیاز قدرت از کارت گرافیک، پردازنده و رم داخل متن آگهی (جدول pc_parts.json) حساب شده و قیمت "
            "مورد انتظار از روی آگهی‌های دیگر با همان قدرت و وضعیت برآورد شده است."
            if ok else "امتیاز قدرت از متن آگهی حساب شده؛ آگهی‌ها برای برآورد قیمت بازار کافی نبودند.")


def sort_key(l: dict):
    """بیشترین ارزش اول؛ بعد قدرت به ازای قیمت؛ بعد ارزان‌تر."""
    v = l.get("value_pct")
    return (v is None, -(v or 0), -(l.get("perf_per_10m") or 0), l.get("price") or 10**15)


# ------------------------------------------------------------------ تکراری

def same_car(x: dict, y: dict, sx: set, sy: set) -> bool:
    shared = shared_images(x, y)
    if shared >= 2:
        return True
    if x["model"] != y["model"] or x["year"] != y["year"]:
        return False
    if x["km"] is None or x["km"] != y["km"] or x["color"] != y["color"]:
        return False
    return shared >= 1 or jaccard(sx, sy) >= 0.4


def same_pc(x: dict, y: dict, sx: set, sy: set) -> bool:
    shared, text = shared_images(x, y), jaccard(sx, sy)
    if shared >= 2 or text >= 0.8:
        return True
    return bool(x["gpu"]) and (x["gpu"], x["cpu"], x["ram"]) == (y["gpu"], y["cpu"], y["ram"]) \
        and (shared >= 1 or text >= 0.5)


# ------------------------------------------------------------------ نمایش

def value_label(l: dict) -> str:
    v = l.get("value_pct")
    if v is None:
        return ""
    pct = fa_digits(f"{abs(v) * 100:.0f}")
    return f"{pct}٪ زیر بازار" if v >= 0.005 else (f"{pct}٪ بالای بازار" if v <= -0.005 else "هم‌قیمت بازار")


def facts(l: dict) -> list[str]:
    if l["kind"] == "car":
        km = "کارکرد نامعلوم" if l["km"] is None else fa_digits(format(l["km"], ",")) + " کیلومتر"
        return [x for x in (l["model"], fa_digits(l["year"]) if l["year"] else None, km, l["color"],
                            f"بدنه: {l['body']}" if l["body"] else None,
                            "ایراد فنی اعلام‌شده" if l["mech_issues"] else None) if x]
    return [x for x in (l["gpu"] and l["gpu"].upper(), l["cpu"], f"{fa_digits(l['ram'])}GB رم" if l["ram"] else None,
                        l["condition"]) if x]


def card(best: dict, group: list[dict], suspicious: bool, is_new: bool) -> str:
    tags = ['<span class="tag new">جدید</span>'] if is_new else []
    if best["agency"]:
        tags.append(f'<span class="tag">{"نمایشگاه" if best["kind"] == "car" else "فروشگاه"}</span>')
    lines = [html.escape("، ".join(facts(best)))]
    if best["kind"] == "pc" and best.get("perf") is not None:
        ppp = f"، {fa_digits(best['perf_per_10m'])} به ازای هر ۱۰ میلیون" if best.get("perf_per_10m") else ""
        lines.append(f"امتیاز قدرت {fa_digits(best['perf'])}{ppp}")
    others = sorted((l for l in group if l is not best), key=lambda l: l.get("price") or 10**15)
    more = ""
    if others:
        items = "".join(f'<li><a href="{l["url"]}" target="_blank" rel="noopener">{html.escape(l["title"])}</a>'
                        f' — {money(l["price"])}</li>' for l in others)
        more = f"<details><summary>{fa_digits(len(others))} آگهی دیگر از همین مورد</summary><ul>{items}</ul></details>"
    img = (f'<img src="{html.escape(best["images"][0])}" alt="" loading="lazy" onerror="this.style.visibility=`hidden`">'
           if best["images"] else "<img alt=''>")
    label = value_label(best)
    cls = "good" if (best.get("value_pct") or 0) >= 0.005 else "meh"
    if suspicious:
        right = f'<b class="meh">{money(best["price"])}</b><span>قیمت نامعلوم یا غیرواقعی</span>'
    elif label:
        right = (f'<b class="{cls}">{label}</b><span>قیمت {money(best["price"])}</span>'
                 f'<span>برآورد بازار {money(best["expected"])}</span>')
    else:
        right = f'<b>{money(best["price"])}</b><span>بدون برآورد بازار</span>'
    return (f'<article class="house">{img}<div><h2><a href="{best["url"]}" target="_blank" rel="noopener">'
            f'{html.escape(best["title"])}</a></h2>'
            + "".join(f'<p class="facts">{x}</p>' for x in lines)
            + f'<p class="facts">{html.escape(best["district"])}</p>{"".join(tags)}</div>'
            f'<div class="cost">{right}</div>{more}</article>')


def render_section(groups: list, kind: str) -> str:
    """کارت‌های یک بخش خودرو/کیس: اول آگهی‌های ارزش‌گذاری‌شده، بعد بقیه."""
    good = sorted((g for g in groups if not g[2] and g[0].get("value_pct") is not None), key=lambda g: sort_key(g[0]))
    rest = sorted((g for g in groups if not g[2] and g[0].get("value_pct") is None), key=lambda g: sort_key(g[0]))
    bad = [g for g in groups if g[2]]
    body = "".join(card(*g) for g in good)
    if rest:
        title = "مشخصات نامعلوم (کارت گرافیک پیدا نشد)" if kind == "pc" else "بدون برآورد بازار"
        body += f"<h3>{title}</h3>" + "".join(card(*g) for g in rest)
    if bad:
        body += "<h3>قیمت توافقی یا غیرواقعی</h3>" + "".join(card(*g) for g in bad)
    return body


def alert_text(reason: str, best: dict, n: int) -> str:
    extra = f"\n({fa_digits(n)} آگهی از همین مورد، ارزان‌ترین:)" if n > 1 else ""
    value = ""
    if best.get("value_pct") is not None:
        value = f"\nارزش: <b>{value_label(best)}</b> (برآورد بازار {money(best['expected'])})"
    perf = ""
    if best["kind"] == "pc" and best.get("perf") is not None:
        perf = f"\nامتیاز قدرت: {fa_digits(best['perf'])}"
    return (f"<b>{reason}</b>{extra}\n{html.escape(best['title'])}\n{html.escape('، '.join(facts(best)))}"
            f"\n{html.escape(best['district'])}\nقیمت: {money(best['price'])}{perf}{value}\n{best['url']}")
