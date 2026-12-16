#!/usr/bin/env python3
"""
divar_rent.py — کرال آگهی‌های دیوار، یکی‌کردن آگهی‌های تکراری و گزارش.
اجاره‌ی خانه: ارزان‌ترین نسخه‌ی هر خانه. خودرو و کیس (goods.py): ارزش‌گذاری هر آگهی نسبت به بازار.

اجرا:
    pip install requests pillow
    python divar_rent.py                  # یک بار اجرا
    python divar_rent.py --loop 30        # هر ۳۰ دقیقه یک بار

نکته: از endpointهای عمومی وب‌اپ divar.ir استفاده می‌کند (همان‌هایی که سایت
خودش صدا می‌زند). این endpointها غیررسمی‌اند و ممکن است تغییر کنند.
فقط برای استفاده‌ی شخصی و با سرعت کم اجرا کنید.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import requests

try:
    from PIL import Image
except ImportError:  # بدون Pillow، مقایسه‌ی عکس غیرفعال می‌شود
    Image = None

API = "https://api.divar.ir"
WEB = "https://divar.ir"
PAGINATION_TYPE = "type.googleapis.com/post_list.PaginationData"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# شناسه‌ی شهرها در دیوار (از پروژه‌ی MIT به نام divar-mcp)
CITY_SLUGS = {
    "tehran": "1", "karaj": "2", "mashhad": "3", "isfahan": "4", "tabriz": "5",
    "shiraz": "6", "ahvaz": "7", "qom": "8", "kermanshah": "9", "urmia": "10",
    "zahedan": "11", "rasht": "12", "kerman": "13", "hamedan": "14", "arak": "15",
    "yazd": "16", "ardabil": "17", "bandar-abbas": "18", "qazvin": "19", "zanjan": "20",
}

KINDS = ("rent", "car", "pc")
KIND_NAMES = {"rent": "اجاره", "car": "خودرو", "pc": "کیس"}
# تنظیمات پیش‌فرض هر نوع جست‌وجو؛ روی تنظیمات کلی می‌نشینند و خود جست‌وجو می‌تواند عوضشان کند.
KIND_DEFAULTS = {
    "rent": {},
    "car": {"exclude_terms": ["حواله", "اقساط", "اقساطی", "قسطی", "پیش پرداخت", "مزایده"],
            "exclude_agencies": False, "exclude_new": True, "filters": {}, "max_images_per_post": 3},
    "pc": {"exclude_terms": ["با هر بودجه", "اسمبل سفارشی", "اجاره", "خریدار انواع", "خریدار کیس",
                             "خریدار سیستم", "خریدار کامپیوتر", "خریدار و فروشنده", "خریدار قطعات", "خرید کیس",
                             "خرید سیستم", "خرید و فروش", "اقساط", "اقساطی", "قسطی", "اقسا طی"],
           "exclude_agencies": False, "filters": {}, "min_plausible_price": 5_000_000, "max_images_per_post": 3},
}

DEFAULT_CONFIG = {
    "search_urls": [],
    "searches": [],
    "max_pages": 5,
    "request_interval_seconds": 2.0,
    "conversion_rate_monthly": 0.03,
    "detail_refresh_hours": 12,
    "max_images_per_post": 5,
    "filters": {
        "max_deposit": None, "max_rent": None, "max_monthly_cost": None,
        "min_area": None, "max_area": None, "min_rooms": None,
    },
    "exclude_terms": ["همخانه", "هم خانه", "خوابگاه"],
    "exclude_agencies": False,
    "min_plausible_monthly_cost": 1_000_000,
    "report_path": "report.html",
    "db_path": "divar_rent.db",
    "telegram": {"bot_token": "", "chat_id": "", "max_photos": 4},
    "timezone": "Asia/Tehran",
    "schedule": {"interval_minutes": 60, "quiet_hours": ["00:00", "10:00"]},
}

# ------------------------------------------------------------------ متن و عدد

_FA = "۰۱۲۳۴۵۶۷۸۹"
_AR = "٠١٢٣٤٥٦٧٨٩"
_DIGITS = {ord(c): str(i) for i, c in enumerate(_FA)}
_DIGITS.update({ord(c): str(i) for i, c in enumerate(_AR)})


def en_digits(s) -> str:
    return str(s or "").translate(_DIGITS)


def fa_digits(s) -> str:
    return "".join(_FA[int(c)] if c.isdigit() else c for c in str(s))


def norm_text(s: str) -> str:
    s = en_digits(s).replace("ي", "ی").replace("ك", "ک").replace("ة", "ه")
    s = s.replace("\u200c", " ").replace("ـ", "")
    s = re.sub(r"[\u064B-\u065F\u0670\u0654]", "", s)
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def norm_key(s: str) -> str:
    return re.sub(r"[\s\u200c\u0654ٔ]", "", str(s or "")).replace("ي", "ی")


def parse_amount(text) -> int | None:
    """'۵۰۰٬۰۰۰٬۰۰۰ تومان' / '۱٫۵ میلیارد' / 'مجانی' → عدد به تومان (None یعنی توافقی/نامعلوم)."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text)
    t = en_digits(text).replace("\u200c", " ")
    if any(w in t for w in ("مجانی", "رایگان")):
        return 0
    t = t.replace("٫", ".").replace("٬", "").replace(",", "").replace("،", "")
    m = re.search(r"\d+(?:\.\d+)?", t.replace(" ", ""))
    if not m:
        return None
    value = float(m.group())
    if "میلیارد" in t:
        value *= 1_000_000_000
    elif "میلیون" in t:
        value *= 1_000_000
    elif "هزار" in t:
        value *= 1_000
    return int(value)


ROOM_WORDS = {"بدون اتاق": 0, "یک": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5}


def parse_rooms(v) -> int | None:
    t = str(v or "").strip()
    for word, n in ROOM_WORDS.items():
        if t.startswith(word):
            return n
    m = re.search(r"\d+", en_digits(t))
    return int(m.group()) if m else None


def parse_floor(v) -> int | None:
    t = en_digits(v)
    if "زیر" in t:
        return -1
    if "همکف" in t:
        return 0
    m = re.search(r"-?\d+", t)
    return int(m.group()) if m else None


def money(x) -> str:
    if x is None:
        return "توافقی"
    if x == 0:
        return "۰"
    if x >= 1_000_000_000:
        s = f"{x / 1_000_000_000:.2f}".rstrip("0").rstrip(".") + " میلیارد"
    elif x >= 1_000_000:
        s = f"{x / 1_000_000:.1f}".rstrip("0").rstrip(".") + " میلیون"
    else:
        s = f"{x:,}"
    return fa_digits(s)


# ------------------------------------------------------------------ HTTP

class Divar:
    def __init__(self, interval: float):
        self.interval = interval
        self.last = 0.0
        self.s = requests.Session()
        self.s.headers.update({
            "user-agent": UA, "accept": "application/json, text/plain, */*",
            "accept-language": "fa-IR,fa;q=0.9", "origin": WEB, "referer": WEB + "/",
        })

    def _wait(self, interval=None):
        gap = (interval if interval is not None else self.interval) - (time.time() - self.last)
        if gap > 0:
            time.sleep(gap)
        self.last = time.time()

    def _call(self, method, url, **kw):
        for attempt in range(4):
            self._wait()
            try:
                r = self.s.request(method, url, timeout=30, **kw)
            except requests.RequestException as e:
                err = e
            else:
                if r.status_code == 429 or r.status_code >= 500:
                    err = RuntimeError(f"HTTP {r.status_code}")
                else:
                    return r
            time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"دسترسی به دیوار ممکن نشد: {err}")

    def search(self, body: dict) -> dict:
        r = self._call("POST", API + "/v8/postlist/w/search", json=body)
        if r.status_code >= 400:
            raise ValueError(f"HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def count(self, body: dict) -> int | None:
        """تعداد تقریبی آگهی‌های جست‌وجو (همان عددی که سایت روی دکمه‌ی «نمایش … آگهی» نشان می‌دهد)."""
        try:
            r = self._call("POST", API + "/v8/postlist/w/approximate-post-count", json=body)
            return int(r.json()["count"]) if r.ok else None
        except Exception:
            return None

    def detail(self, token: str) -> dict:
        r = self._call("GET", f"{API}/v8/posts-v2/web/{token}")
        r.raise_for_status()
        return r.json()

    def image(self, url: str) -> bytes | None:
        try:
            self._wait(0.3)
            r = self.s.get(url, timeout=20)
            return r.content if r.ok else None
        except requests.RequestException:
            return None


# ------------------------------------------------------------------ URL → درخواست جست‌وجو

SKIP_PARAMS = {"map_bbox", "map_place_hash", "map_interacted", "page"}
CORE_KEYS = {"category", "districts", "bbox", "brand_model"}

# نام دسته در آدرس سایت با نامش در API فرق دارد؛ بقیه‌ی دسته‌ها همان‌طور فرستاده می‌شوند.
CATEGORY_SLUGS = {
    "rent-residential": "residential-rent",
    "rent-apartment": "apartment-rent",
    "rent-villa": "house-villa-rent",
    "car": "light",
}


def url_to_body(url: str) -> tuple[dict, list[str]]:
    """آدرس صفحه‌ی جست‌وجوی دیوار را (با فیلترهایش) به بدنه‌ی درخواست API تبدیل می‌کند."""
    warnings = []
    parts = urlsplit(url)
    path = [unquote(p) for p in parts.path.split("/") if p]
    if not path or path[0] != "s" or len(path) < 3:
        raise ValueError(f"آدرس جست‌وجوی دیوار نیست: {url}")
    city_slug, category = path[1], path[2]
    qs = {k: v[0] for k, v in parse_qs(parts.query).items()}

    city_ids = []
    if "cities" in qs:
        city_ids = [c for c in qs.pop("cities").split(",") if c]
    elif city_slug in CITY_SLUGS:
        city_ids = [CITY_SLUGS[city_slug]]
    else:
        raise ValueError(f"شهر «{city_slug}» شناخته نشد؛ در دیوار شهر را انتخاب کن تا "
                         "پارامتر cities در آدرس بیاید، یا آن را به CITY_SLUGS اضافه کن.")
    if len(path) > 3:
        warnings.append(f"محله‌ی «{path[3]}» داخل مسیر آدرس است و اعمال نمی‌شود؛ "
                        "محله‌ها را از فیلتر «محله» انتخاب کن تا به صورت districts= در آدرس بیایند.")

    data = {"category": {"str": {"value": CATEGORY_SLUGS.get(category, category)}}}
    query = qs.pop("q", None)
    for key, val in qs.items():
        if key in SKIP_PARAMS or key.startswith("map_"):
            continue
        if key == "bbox":  # محدوده‌ی کشیده‌شده روی نقشه: طول و عرض جغرافیایی دو گوشه
            data[key] = {"repeated_float": {"value": [{"value": float(v)} for v in val.split(",")]}}
        elif key == "districts" or re.fullmatch(r"[\d,]+", val) and "," in val:
            data[key] = {"repeated_string": {"value": [v for v in val.split(",") if v]}}
        elif re.fullmatch(r"-?\d*-\d*|\d+-", val) and "-" in val:
            lo, _, hi = val.partition("-") if not val.startswith("-") else ("", "-", val[1:])
            rng = {}
            if lo:
                rng["minimum"] = int(lo)
            if hi:
                rng["maximum"] = int(hi)
            data[key] = {"number_range": rng}
        elif val == "true":
            data[key] = {"boolean": {}}
        else:
            data[key] = {"repeated_string": {"value": val.split(",")}}

    body = {"city_ids": city_ids, "search_data": {"form_data": {"data": data}}}
    if query:
        body["search_data"]["query"] = query
    return body, warnings


def iter_search(dv: Divar, body: dict, max_pages: int):
    cursor = None
    for page in range(1, max_pages + 1):
        b = json.loads(json.dumps(body))
        b["pagination_data"] = {"@type": PAGINATION_TYPE, "page": page, "page_size": 24, **(cursor or {})}
        try:
            resp = dv.search(b)
        except ValueError as e:
            # اگر API فیلتری را نپذیرفت، فقط با دسته و محله دوباره تلاش کن؛
            # بقیه‌ی فیلترها سمت ما (بخش filters در config) اعمال می‌شوند.
            data = body["search_data"]["form_data"]["data"]
            if set(data) - CORE_KEYS:
                print(f"  ! API فیلترها را نپذیرفت ({e}). جست‌وجو فقط با دسته و محله ادامه پیدا می‌کند.")
                body["search_data"]["form_data"]["data"] = {k: v for k, v in data.items() if k in CORE_KEYS}
                yield from iter_search(dv, body, max_pages - page + 1)
                return
            raise
        for w in resp.get("list_widgets", []):
            if w.get("widget_type") == "POST_ROW":
                yield w.get("data") or {}
        pag = resp.get("pagination") or {}
        if not pag.get("has_next_page") or not pag.get("data"):
            return
        cursor = {k: v for k, v in pag["data"].items() if k not in ("@type", "search_uid", "viewed_tokens")}


# ------------------------------------------------------------------ تجزیه‌ی آگهی

def row_info(row: dict) -> dict:
    payload = (row.get("action") or {}).get("payload") or {}
    web = payload.get("web_info") or {}
    texts = [row.get(k) or "" for k in ("top_description_text", "middle_description_text", "bottom_description_text")]
    return {
        "token": row.get("token") or payload.get("token"),
        "title": (row.get("title") or "").strip(),
        "district": web.get("district_persian") or "",
        "row_texts": texts,
        "sig": "|".join([row.get("title") or ""] + texts[:2]),
        "thumb": row.get("image_url"),
    }


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def parse_detail(p: dict) -> dict:
    out = {"description": "", "attrs": {}, "conditions": {}, "features": [], "images": [], "photos": [],
           "district_id": None,
           "business_type": (p.get("webengage") or {}).get("business_type")}
    for sec in p.get("sections", []):
        for w in sec.get("widgets", []):
            wt, d = w.get("widget_type"), w.get("data") or {}
            if wt == "LEGEND_TITLE_ROW" and d.get("title"):
                out["title"] = d["title"]
            elif wt == "DESCRIPTION_ROW":
                out["description"] = d.get("text") or ""
            elif wt == "GROUP_INFO_ROW":
                for it in d.get("items") or []:
                    if it.get("title"):
                        out["attrs"][norm_key(it["title"])] = it.get("value")
            elif wt == "SCORE_ROW" and d.get("title"):  # وضعیت موتور/شاسی/بدنه در آگهی خودرو
                out["conditions"][d["title"]] = d.get("descriptive_score") or ""
            elif wt == "GROUP_FEATURE_ROW":
                out["features"] += [it.get("title") for it in d.get("items") or [] if it.get("title")]
            elif d.get("title") and d.get("value") is not None:
                out["attrs"][norm_key(d["title"])] = d.get("value")
            if sec.get("section_name") == "IMAGE":
                for it in d.get("items") or []:
                    img = it.get("image") or {}
                    if img.get("url"):
                        out["images"].append(img.get("thumbnail_url") or img["url"])
                        out["photos"].append(img["url"])  # اندازه‌ی اصلی، برای تلگرام
            if sec.get("section_name") == "TAGS":
                for chip in ((d.get("chip_list") or {}).get("chips") or []):
                    form = (((chip.get("action") or {}).get("payload") or {}).get("search_data") or {}).get("form_data") or {}
                    ids = (((form.get("data") or {}).get("districts") or {}).get("repeated_string") or {}).get("value")
                    if ids and not out["district_id"]:
                        out["district_id"] = ids[0]
    if not out["description"]:  # گاهی توضیحات فقط داخل یک بخش بازشونده است
        for d in _walk(p):
            if d.get("widget_type") == "DESCRIPTION_ROW" and (d.get("data") or {}).get("text"):
                out["description"] = d["data"]["text"]
                break
    out["convertible"] = "قابل تبدیل" in json.dumps(p, ensure_ascii=False)
    # آخرین راه: هر ویجتی که هم credit و هم rent دارد
    out["slider"] = None
    for d in _walk(p):
        if "credit" in d and "rent" in d:
            c, r = d["credit"], d["rent"]
            c = c.get("value") if isinstance(c, dict) else c
            r = r.get("value") if isinstance(r, dict) else r
            out["slider"] = (parse_amount(c), parse_amount(r))
            break
    return out


def _attr(attrs: dict, *needles):
    for k, v in attrs.items():
        if any(n in k for n in needles):
            return v
    return None


def _amount_attr(attrs: dict, *needles):
    for k, v in attrs.items():
        if any(n in k for n in needles):
            amount = parse_amount(v)
            if amount is not None:
                return amount
    return None


def build_listing(info: dict, det: dict) -> dict:
    a = det.get("attrs", {})
    deposit = _amount_attr(a, "ودیعه", "رهن")
    rent = _amount_attr(a, "اجاره")
    if (deposit is None or rent is None) and det.get("slider"):
        deposit = deposit if deposit is not None else det["slider"][0]
        rent = rent if rent is not None else det["slider"][1]
    for t in info.get("row_texts", []):  # متن ردیف لیست، اگر جزئیات چیزی نداد
        if deposit is None and ("ودیعه" in t or "رهن" in t):
            deposit = parse_amount(t)
        if rent is None and "اجاره" in t:
            rent = parse_amount(t)
    area = _amount_attr(a, "متراژ")
    year = _amount_attr(a, "ساخت")
    floor_raw = _attr(a, "طبقه")
    return {
        "token": info["token"],
        "url": f"{WEB}/v/{info['token']}",
        "title": det.get("title") or info["title"],
        "district": info.get("district") or "",
        "district_id": det.get("district_id"),
        "description": det.get("description", ""),
        "deposit": deposit, "rent": rent,
        "convertible": det.get("convertible", False),
        "area": area, "rooms": parse_rooms(_attr(a, "اتاق")),
        "year": year if year and 1300 < year < 1500 else None,
        "floor": parse_floor(floor_raw) if floor_raw is not None else None,
        "features": det.get("features", []),
        "agency": bool(det.get("business_type")) and det.get("business_type") != "personal",
        "images": det.get("images", []) or ([info["thumb"]] if info.get("thumb") else []),
        "photos": det.get("photos", []),
        "img_hashes": [],
    }


# ------------------------------------------------------------------ تشخیص تکراری

def dhash(data: bytes) -> int | None:
    if Image is None or not data:
        return None
    try:
        im = Image.open(io.BytesIO(data)).convert("L").resize((9, 8), Image.LANCZOS)
    except Exception:
        return None
    px = list(im.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def shingles(text: str) -> set:
    w = norm_text(text).split()
    return set(zip(w, w[1:], w[2:])) if len(w) >= 3 else set(w)


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def shared_images(x: dict, y: dict) -> int:
    hx, hy = x["img_hashes"], y["img_hashes"]
    return sum(1 for h in hx if any(hamming(h, g) <= 6 for g in hy)) if hx and hy else 0


def same_house(x: dict, y: dict, sx: set, sy: set) -> bool:
    shared = shared_images(x, y)
    if shared >= 3:
        return True

    def known(k):
        return x.get(k) is not None and y.get(k) is not None

    if known("floor") and x["floor"] != y["floor"]:
        return False
    if known("rooms") and x["rooms"] != y["rooms"]:
        return False
    if known("year") and abs(x["year"] - y["year"]) > 1:
        return False
    area_close = known("area") and abs(x["area"] - y["area"]) <= max(2, 0.03 * x["area"])
    area_conflict = known("area") and not area_close
    if area_conflict and shared < 2:
        return False
    text = jaccard(sx, sy)
    struct = area_close and known("rooms") and (known("year") or known("floor"))
    return (shared >= 2
            or (shared >= 1 and (area_close or text >= 0.3))
            or (struct and text >= 0.25)
            or (text >= 0.6 and (area_close or not known("area"))))


def cluster(listings: list[dict], same=same_house, key="area",
            tol=lambda v: max(2, 0.03 * v), pair_unknown=True) -> list[list[dict]]:
    """آگهی‌های یک مورد را گروه می‌کند. جفت‌های کاندید: عکس مشترک، یا مقدار key نزدیک (در حد tol)."""
    parent = list(range(len(listings)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    sh = [shingles(l["title"] + " " + l["description"]) for l in listings]
    cand = set()
    bands: dict = {}
    for i, l in enumerate(listings):
        for h in l["img_hashes"]:
            for b in range(8):  # فاصله‌ی ≤۷ یعنی دست‌کم یک بایت عیناً یکی است
                bands.setdefault((b, (h >> (8 * b)) & 0xFF), set()).add(i)
    for members in bands.values():
        if len(members) < 40:  # بایت‌های خیلی رایج اطلاعاتی ندارند
            m = sorted(members)
            cand.update((a, b) for k, a in enumerate(m) for b in m[k + 1:])
    by_key = sorted((l[key], i) for i, l in enumerate(listings) if l.get(key))
    for k, (v, i) in enumerate(by_key):
        for v2, j in by_key[k + 1:]:
            if v2 - v > tol(v):
                break
            cand.add((min(i, j), max(i, j)))
    if pair_unknown:
        no_key = [i for i, l in enumerate(listings) if not l.get(key)]
        cand.update((min(i, j), max(i, j)) for i in no_key for j in range(len(listings)) if i != j)

    for i, j in cand:
        if find(i) != find(j) and same(listings[i], listings[j], sh[i], sh[j]):
            parent[find(i)] = find(j)
    groups: dict = {}
    for i, l in enumerate(listings):
        groups.setdefault(find(i), []).append(l)
    return list(groups.values())


# ------------------------------------------------------------------ قیمت

def monthly_cost(l: dict, rate: float) -> int | None:
    if l["deposit"] is None and l["rent"] is None:
        return None
    return int((l["rent"] or 0) + (l["deposit"] or 0) * rate)


def pick_best(group: list[dict], cfg: dict) -> tuple[dict, bool]:
    rate, floor_cost = cfg["conversion_rate_monthly"], cfg["min_plausible_monthly_cost"]
    for l in group:
        l["cost"] = monthly_cost(l, rate)
        l["suspicious"] = l["cost"] is None or l["cost"] < floor_cost
    ok = [l for l in group if not l["suspicious"]]
    if ok:
        return min(ok, key=lambda l: l["cost"]), False
    return group[0], True


def passes_filters(l: dict, cfg: dict) -> bool:
    f = cfg.get("filters") or {}
    text = norm_text(l["title"] + " " + l["description"])
    if any(norm_text(t) in text for t in cfg.get("exclude_terms", [])):
        return False
    if cfg.get("exclude_agencies") and l["agency"]:
        return False
    checks = [("max_deposit", l["deposit"], lambda v, lim: v <= lim),
              ("max_rent", l["rent"], lambda v, lim: v <= lim),
              ("max_monthly_cost", l.get("cost"), lambda v, lim: v <= lim),
              ("min_area", l["area"], lambda v, lim: v >= lim),
              ("max_area", l["area"], lambda v, lim: v <= lim),
              ("min_rooms", l["rooms"], lambda v, lim: v >= lim)]
    return all(f.get(k) is None or v is None or ok(v, f[k]) for k, v, ok in checks)


# ------------------------------------------------------------------ پایگاه داده

def open_db(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS posts(token TEXT PRIMARY KEY, data TEXT, sig TEXT,
            first_seen REAL, last_seen REAL, detail_at REAL, run INTEGER);
        CREATE TABLE IF NOT EXISTS notified(token TEXT PRIMARY KEY, best_cost INTEGER, at REAL);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL);
        CREATE TABLE IF NOT EXISTS baselines(search TEXT PRIMARY KEY, at REAL);
    """)
    return db


# ------------------------------------------------------------------ گزارش HTML

CSS = """
:root{--paper:#F3F5F4;--ink:#1D2B33;--muted:#5E6F78;--line:#D5DDDF;--brand:#2E5E6E;--new:#B4532A;--card:#fff}
@media (prefers-color-scheme:dark){:root{--paper:#131A1E;--ink:#E3EAED;--muted:#93A4AC;--line:#2A363C;--brand:#7FB3C2;--new:#E08A5F;--card:#1A2328}}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);
font-family:Vazirmatn,"Vazir",Tahoma,"Segoe UI",sans-serif;line-height:1.7}
main{max-width:860px;margin:0 auto;padding:28px 16px 60px}
h1{font-size:1.6rem;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 24px;font-size:.92rem}
.house{display:grid;grid-template-columns:120px 1fr auto;gap:16px;align-items:start;
background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:12px}
.house img{width:120px;height:90px;object-fit:cover;border-radius:6px;background:var(--line)}
.house h2{font-size:1rem;margin:0 0 2px}.house h2 a{color:inherit;text-decoration:none}
.house h2 a:hover,.house h2 a:focus-visible{text-decoration:underline;outline:none}
.facts{color:var(--muted);font-size:.86rem;margin:0}
.cost{text-align:left;white-space:nowrap}.cost b{display:block;font-size:1.35rem;color:var(--brand)}
.cost span{font-size:.8rem;color:var(--muted)}
.tag{display:inline-block;font-size:.75rem;padding:0 8px;border-radius:20px;border:1px solid var(--line);margin-left:4px}
.tag.new{border-color:var(--new);color:var(--new)}
details{grid-column:1/-1;font-size:.85rem;color:var(--muted)}details a{color:var(--brand)}
summary{cursor:pointer}h3{margin:36px 0 12px;font-size:1rem;color:var(--muted)}
.cost span{display:block}.cost b.meh{color:var(--muted)}
nav{display:flex;flex-wrap:wrap;gap:6px 18px;margin:0 0 8px}nav a{color:var(--brand)}
h2.sec{font-size:1.3rem;margin:40px 0 2px}section:first-of-type h2.sec{margin-top:8px}
@media (max-width:600px){.house{grid-template-columns:80px 1fr}.house img{width:80px;height:64px}
.cost{grid-column:1/-1;text-align:right}}
"""


def render_rent(groups: list[tuple[dict, list[dict], bool, bool]], cfg: dict, stats: dict) -> tuple[str, str]:
    """کارت‌های بخش اجاره و خط توضیح زیر عنوانش."""
    def card(best, group, suspicious, is_new):
        tags = []
        if is_new:
            tags.append('<span class="tag new">جدید</span>')
        if best["convertible"]:
            tags.append('<span class="tag">قابل تبدیل</span>')
        if best["agency"]:
            tags.append('<span class="tag">مشاور املاک</span>')
        facts = [best["district"],
                 f"{fa_digits(best['area'])} متر" if best["area"] else None,
                 f"{fa_digits(best['rooms'])} خواب" if best["rooms"] is not None else None,
                 f"ساخت {fa_digits(best['year'])}" if best["year"] else None,
                 {0: "همکف", -1: "زیرهمکف"}.get(best["floor"], f"طبقه {fa_digits(best['floor'])}")
                 if best["floor"] is not None else None]
        others = sorted((l for l in group if l is not best), key=lambda l: l.get("cost") or 10**15)
        more = ""
        if others:
            items = "".join(
                f'<li><a href="{l["url"]}" target="_blank" rel="noopener">{html.escape(l["title"])}</a>'
                f' — ودیعه {money(l["deposit"])}، اجاره {money(l["rent"])}</li>' for l in others)
            more = f"<details><summary>{fa_digits(len(others))} آگهی دیگر از همین خانه</summary><ul>{items}</ul></details>"
        img = f'<img src="{html.escape(best["images"][0])}" alt="" loading="lazy" onerror="this.style.visibility=`hidden`">' if best["images"] else "<img alt=''>"
        cost = "نامشخص" if suspicious else money(best["cost"])
        return (f'<article class="house">{img}<div><h2><a href="{best["url"]}" target="_blank" rel="noopener">'
                f'{html.escape(best["title"])}</a></h2><p class="facts">{html.escape("، ".join(f for f in facts if f))}</p>'
                f'<p class="facts">ودیعه {money(best["deposit"])} | اجاره {money(best["rent"])}</p>{"".join(tags)}</div>'
                f'<div class="cost"><b>{cost}</b><span>هزینه‌ی ماهانه‌ی معادل</span></div>{more}</article>')

    good = [g for g in groups if not g[2]]
    bad = [g for g in groups if g[2]]
    good.sort(key=lambda g: g[0]["cost"])
    rate = fa_digits(f"{cfg['conversion_rate_monthly'] * 100:g}")
    body = "".join(card(*g) for g in good)
    if bad:
        body += "<h3>قیمت توافقی یا غیرواقعی</h3>" + "".join(card(*g) for g in bad)
    if not groups:
        body = NOTHING_FOUND
    sub = (f"{fa_digits(stats['groups'])} خانه از {fa_digits(stats['posts'])} آگهی، ارزان‌ترین اول. "
           f"هزینه‌ی معادل = اجاره + {rate}٪ ودیعه در ماه.")
    return body, sub


NOTHING_FOUND = ("<p>آگهی‌ای با این فیلترها پیدا نشد. فیلترهای آدرس جست‌وجو یا بخش filters "
                 "در config.json را بازتر کن.</p>")


def render_page(sections: list[tuple[str, str, str]], cfg: dict) -> str:
    """sections: (نام جست‌وجو، کارت‌ها، خط توضیح)؛ هر جست‌وجوی فعال یک بخش."""
    now = fa_digits(datetime.now(ZoneInfo(cfg["timezone"])).strftime("%H:%M"))
    nav = ("<nav>" + "".join(f'<a href="#s{i}">{html.escape(name)}</a>' for i, (name, _, _) in enumerate(sections))
           + "</nav>") if len(sections) > 1 else ""
    body = "".join(f'<section id="s{i}"><h2 class="sec">{html.escape(name)}</h2><p class="sub">{sub}</p>{cards}</section>'
                   for i, (name, cards, sub) in enumerate(sections))
    return (f'<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>آگهی‌های دیوار</title>'
            f'<style>{CSS}</style></head><body><main><h1>آگهی‌های دیوار</h1>'
            f'<p class="sub">به‌روزرسانی {now}</p>{nav}{body}</main></body></html>')


# ------------------------------------------------------------------ تلگرام

def alert_text(reason: str, best: dict, n: int) -> str:
    if best.get("kind", "rent") != "rent":
        import goods
        return goods.alert_text(reason, best, n)
    extra = f"\n({fa_digits(n)} آگهی از همین خانه، ارزان‌ترین:)" if n > 1 else ""
    year = f"\nسال ساخت: {fa_digits(best['year'])}" if best.get("year") else ""
    return (f"<b>{reason}</b>{extra}\n{html.escape(best['title'])}\n{html.escape(best['district'])}"
            f"\nودیعه {money(best['deposit'])} | اجاره {money(best['rent'])}"
            f"\nهزینه‌ی معادل ماهانه: {money(best['cost'])}{year}\n{best['url']}")


def to_jpeg(data: bytes | None) -> bytes | None:
    """عکس‌های دیوار webp هستند؛ تلگرام JPEG را بی‌دردسر به‌عنوان عکس نشان می‌دهد."""
    if not data or Image is None:
        return data
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
        im.thumbnail((1280, 1280))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return None


def telegram(cfg: dict, text: str, photos: list[bytes] = ()) -> bool:
    """پیام را می‌فرستد؛ اگر عکس باشد به‌صورت آلبوم و متن به‌عنوان توضیح عکس اول. True یعنی رسید."""
    tg = cfg.get("telegram") or {}
    if not tg.get("bot_token") or not tg.get("chat_id"):
        return False
    if len(photos) > 1:
        media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(photos))]
        media[0].update(caption=text, parse_mode="HTML")
        method, data = "sendMediaGroup", {"media": json.dumps(media)}
        files = {f"p{i}": (f"p{i}.jpg", b) for i, b in enumerate(photos)}
    elif photos:
        method, data, files = "sendPhoto", {"caption": text, "parse_mode": "HTML"}, {"photo": ("p.jpg", photos[0])}
    else:
        method, data, files = "sendMessage", {"text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}, None
    try:
        for _ in range(2):
            r = requests.post(f"https://api.telegram.org/bot{tg['bot_token']}/{method}", timeout=60,
                              data={"chat_id": tg["chat_id"], **data}, files=files)
            if r.status_code != 429:
                break
            # محدودیت سرعت تلگرام: همان‌قدر که خودش می‌گوید صبر کن و یک بار دیگر بفرست
            time.sleep(((r.json().get("parameters") or {}).get("retry_after") or 5) + 1)
        if not r.ok:  # مثلاً توکن یا chat_id اشتباه
            print(f"  ! تلگرام پیام را نپذیرفت: HTTP {r.status_code} {r.text[:200]}")
            return bool(photos) and telegram(cfg, text)  # دست‌کم متن اعلان برسد
        return True
    except requests.RequestException as e:
        # متن خطا آدرس درخواست را دارد؛ توکن نباید در لاگ بماند
        print(f"  ! ارسال تلگرام ناموفق بود: {str(e).replace(tg['bot_token'], '***')}")
        return bool(photos) and telegram(cfg, text)


def send_alert(cfg: dict, dv: Divar, reason: str, best: dict, n: int) -> bool:
    tg = cfg["telegram"]
    if not tg.get("bot_token") or not tg.get("chat_id"):
        return False
    # آگهی‌هایی که قبل از اضافه شدن photos ذخیره شده‌اند فقط عکس کوچک دارند
    urls = (best.get("photos") or best["images"])[:min(int(tg.get("max_photos") or 0), 10)]
    photos = [p for p in (to_jpeg(dv.image(u)) for u in urls) if p]
    return telegram(cfg, alert_text(reason, best, n), photos)


# ------------------------------------------------------------------ اجرای اصلی

def search_cfg(cfg: dict, search: dict) -> dict:
    """تنظیمات مؤثر یک جست‌وجو: تنظیمات کلی ← پیش‌فرض نوعش ← خود جست‌وجو."""
    sc = json.loads(json.dumps({k: v for k, v in cfg.items() if k != "searches"}))
    sc.update(json.loads(json.dumps(KIND_DEFAULTS[search["kind"]])))
    for k, v in search.items():
        if k == "filters":
            sc["filters"] = {**(sc.get("filters") or {}), **v}
        else:
            sc[k] = v
    return sc


def builder(kind: str):
    if kind == "rent":
        return build_listing
    import goods
    return goods.build_car if kind == "car" else goods.build_pc


def crawl(dv: Divar, db, search: dict, sc: dict, now: float, run_id: int, seen: dict):
    """آگهی‌های یک جست‌وجو را می‌خواند و در posts ذخیره می‌کند؛ seen: توکن → نام جست‌وجو."""
    build, refresh = builder(search["kind"]), sc["detail_refresh_hours"] * 3600
    for url in search["urls"]:
        body, warns = url_to_body(url)
        for w in warns:
            print("  !", w)
        print(f"جست‌وجو ({search['name']}): {url}")
        total, cap = dv.count(body), sc["max_pages"] * 24
        if total is not None:
            note = f"؛ با max_pages={sc['max_pages']} حداکثر {fa_digits(f'{cap:,}')} تا خوانده می‌شود" if total > cap else ""
            print(f"  حدود {fa_digits(f'{total:,}')} آگهی{note}")
        for row in iter_search(dv, body, sc["max_pages"]):
            info = row_info(row)
            if not info["token"]:
                continue
            seen[info["token"]] = search["name"]
            old = db.execute("SELECT data, sig, detail_at FROM posts WHERE token=?", (info["token"],)).fetchone()
            if (old and old[1] == info["sig"] and now - (old[2] or 0) < refresh
                    and json.loads(old[0]).get("kind", "rent") == search["kind"]):
                db.execute("UPDATE posts SET last_seen=?, run=? WHERE token=?", (now, run_id, info["token"]))
                continue
            try:
                listing = build(info, parse_detail(dv.detail(info["token"])))
            except Exception as e:
                print(f"  ! جزئیات {info['token']} گرفته نشد: {e}")
                continue
            prev = json.loads(old[0]) if old else None
            if prev and prev.get("images") == listing["images"]:
                listing["img_hashes"] = prev.get("img_hashes", [])
            else:
                for u in listing["images"][: sc["max_images_per_post"]]:
                    h = dhash(dv.image(u))
                    if h is not None:
                        listing["img_hashes"].append(h)
            db.execute("""INSERT INTO posts(token,data,sig,first_seen,last_seen,detail_at,run)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET
                          data=excluded.data, sig=excluded.sig, last_seen=excluded.last_seen,
                          detail_at=excluded.detail_at, run=excluded.run""",
                       (info["token"], json.dumps(listing, ensure_ascii=False), info["sig"], now, now, now, run_id))
            print(f"  + {listing['title'][:50]}")
        db.commit()


def group_listings(kind: str, items: list[dict], sc: dict) -> tuple[list, str]:
    """فیلتر، ارزش‌گذاری و یکی‌کردن تکراری‌ها → [(best, group, suspicious, is_new)] و خط توضیح بخش."""
    if kind == "rent":
        for l in items:
            l["cost"] = monthly_cost(l, sc["conversion_rate_monthly"])
        kept = [l for l in items if passes_filters(l, sc)]
        groups = []
        for g in cluster(kept):
            best, suspicious = pick_best(g, sc)
            groups.append((best, g, suspicious, all(l["is_new"] for l in g)))
        return groups, ""
    import goods
    pool = [l for l in items if not goods.excluded(l, sc)]
    method = goods.valuate(pool, kind, sc)  # مدل قیمت روی کل بازار، نه فقط بازه‌ی فیلترها
    kept = [l for l in pool if goods.in_range(l, sc)]
    if kind == "car":
        clusters = cluster(kept, same=goods.same_car, key="km", tol=lambda v: 0, pair_unknown=False)
    else:
        clusters = cluster(kept, same=goods.same_pc, key="price", tol=lambda v: 0, pair_unknown=False)
    groups = []
    for g in clusters:
        ok = [l for l in g if not l["suspicious"]]
        best = min(ok, key=lambda l: l["price"]) if ok else g[0]
        groups.append((best, g, not ok, all(l["is_new"] for l in g)))
    groups.sort(key=lambda g: goods.sort_key(g[0]))
    return groups, method


def run(cfg: dict):
    dv = Divar(cfg["request_interval_seconds"])
    db = open_db(cfg["db_path"])
    now = time.time()
    searches = [s for s in cfg["searches"] if s["enabled"]]
    # پایه به‌ازای هر جست‌وجو ثبت می‌شود: اجرای اول یک جست‌وجوی تازه فقط پایه را ثبت می‌کند و پیام نمی‌دهد.
    # پایه فقط وقتی ثبت می‌شود که اجرا تا آخر رفته باشد، تا اجرای نیمه‌کاره باعث سیل پیام نشود.
    baselined = {r[0] for r in db.execute("SELECT search FROM baselines")}
    if not baselined and db.execute("SELECT 1 FROM notified LIMIT 1").fetchone():
        # دیتابیس نسخه‌ی قبل (فقط اجاره) که پایه‌اش را قبلاً ثبت کرده
        baselined = {s["name"] for s in cfg["searches"] if s["kind"] == "rent"}
        db.executemany("INSERT OR IGNORE INTO baselines VALUES(?,?)", [(n, now) for n in baselined])
    run_id = db.execute("INSERT INTO runs(at) VALUES(?)", (now,)).lastrowid

    seen: dict = {}
    for s in searches:
        crawl(dv, db, s, search_cfg(cfg, s), now, run_id, seen)

    by_search: dict = {}
    for token, data, first_seen in db.execute("SELECT token, data, first_seen FROM posts WHERE run=?", (run_id,)):
        if token in seen:
            l = json.loads(data)
            l.setdefault("kind", "rent")
            l["is_new"] = first_seen >= now
            by_search.setdefault(seen[token], []).append(l)

    sections, alerts = [], []
    for s in searches:
        sc, items = search_cfg(cfg, s), by_search.get(s["name"], [])
        groups, method = group_listings(s["kind"], items, sc)
        found = []
        for best, g, suspicious, _ in groups:
            if suspicious:
                continue
            tokens = [l["token"] for l in g]
            marks = ",".join("?" * len(tokens))
            prev = db.execute(f"SELECT MIN(best_cost) FROM notified WHERE token IN ({marks})", tokens).fetchone()[0]
            reason = NEW_REASON[s["kind"]] if prev is None else ("قیمت بهتر" if best["cost"] < prev * 0.99 else None)
            if reason:
                found.append((reason, best, len(g)))
                db.executemany("INSERT OR REPLACE INTO notified VALUES(?,?,?)", [(t, best["cost"], now) for t in tokens])
        if s["name"] in baselined:
            alerts += found
        else:
            db.execute("INSERT OR IGNORE INTO baselines VALUES(?,?)", (s["name"], now))
            print(f"اجرای اول «{s['name']}» بود؛ برای جلوگیری از سیل پیام، اعلان تلگرامش از اجرای بعدی فرستاده می‌شود.")
        stats = {"groups": len(groups), "posts": sum(len(g[1]) for g in groups)}
        if s["kind"] == "rent":
            cards, sub = render_rent(groups, sc, stats)
        else:
            import goods
            cards = goods.render_section(groups, s["kind"]) or NOTHING_FOUND
            sub = f"{fa_digits(stats['groups'])} مورد از {fa_digits(stats['posts'])} آگهی، باارزش‌ترین اول. {method}"
        sections.append((s["name"], cards, sub))
        print(f"{s['name']}: {len(items)} آگهی → {len(groups)} مورد، {len(found)} مورد جدید یا ارزان‌تر.")
    db.commit()

    Path(cfg["report_path"]).write_text(render_page(sections, cfg), encoding="utf-8")
    print(f"گزارش: {Path(cfg['report_path']).resolve()}")
    for reason, best, n in alerts:
        send_alert(cfg, dv, reason, best, n)
    print(f"{len(alerts)} اعلان.")


NEW_REASON = {"rent": "خانه‌ی جدید", "car": "خودروی جدید", "pc": "کیس جدید"}


def load_config(path: str) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    # config.local.json (در git نیست) برای توکن و تنظیمات شخصی، روی config.json اعمال می‌شود
    local = Path(path).with_name(Path(path).stem + ".local.json")
    for p in (Path(path), local):
        if not p.exists() and p == local:
            continue
        for k, v in json.loads(p.read_text(encoding="utf-8")).items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    # روی GitHub Actions توکن از Secrets می‌آید
    for key, env in (("bot_token", "TELEGRAM_BOT_TOKEN"), ("chat_id", "TELEGRAM_CHAT_ID")):
        if os.environ.get(env):
            cfg["telegram"][key] = os.environ[env]
    # search_urls (قالب قدیمی) یعنی یک جست‌وجوی اجاره
    raw = cfg["searches"] or ([{"kind": "rent", "urls": cfg["search_urls"]}] if cfg["search_urls"] else [])
    searches = []
    for s in raw:
        s = dict(s)
        s.setdefault("kind", "rent")
        if s["kind"] not in KINDS:
            sys.exit(f"نوع جست‌وجوی «{s['kind']}» شناخته نشد؛ یکی از {', '.join(KINDS)} بگذار.")
        s.setdefault("name", KIND_NAMES[s["kind"]])
        s.setdefault("enabled", True)
        url = s.pop("url", None)
        s["urls"] = s.get("urls") or ([url] if url else [])
        if not s["urls"]:
            sys.exit(f"جست‌وجوی «{s['name']}» آدرس (url) ندارد.")
        searches.append(s)
    names = [s["name"] for s in searches]
    if len(set(names)) != len(names):
        sys.exit("نام جست‌وجوها (name) باید متفاوت باشد.")
    if not any(s["enabled"] for s in searches):
        sys.exit("در config.json هیچ جست‌وجوی فعالی نیست؛ دست‌کم یکی از searches را enabled: true کن.")
    cfg["searches"] = searches
    return cfg


def _minutes(hhmm) -> int:
    h, _, m = str(hhmm).partition(":")
    return int(h) * 60 + int(m or 0)


def should_run(cfg: dict) -> tuple[bool, str]:
    """اجرای زمان‌بندی‌شده: بیرون از ساعت سکوت و دست‌کم interval_minutes بعد از اجرای قبلی."""
    sch = cfg["schedule"]
    now = datetime.now(ZoneInfo(cfg["timezone"]))
    quiet = sch.get("quiet_hours")
    if quiet:
        start, end, m = _minutes(quiet[0]), _minutes(quiet[1]), now.hour * 60 + now.minute
        if (start <= m < end) if start <= end else (m >= start or m < end):
            return False, f"ساعت سکوت است ({quiet[0]} تا {quiet[1]})"
    db_path = Path(cfg["db_path"])
    if db_path.exists():
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            last = db.execute("SELECT MAX(at) FROM runs").fetchone()[0]
        if last:
            # زمان‌بندی گیت‌هاب چند دقیقه جابه‌جا می‌شود؛ کمی زودتر هم قبول است
            interval = sch["interval_minutes"]
            ago = (time.time() - last) / 60
            if ago < interval - min(5, interval / 4):
                return False, f"اجرای قبلی {fa_digits(int(ago))} دقیقه پیش بود (فاصله: {fa_digits(interval)} دقیقه)"
    return True, ""


def send_test(cfg: dict, name: str | None = None):
    """یک آگهی واقعی از یک جست‌وجوی فعال را با قالب اعلان‌ها به تلگرام می‌فرستد؛ به دیتابیس دست نمی‌زند."""
    tg = cfg["telegram"]
    if not tg.get("bot_token") or not tg.get("chat_id"):
        sys.exit("توکن یا chat_id تلگرام تنظیم نشده است.")
    active = [s for s in cfg["searches"] if s["enabled"] and (name is None or s["name"] == name)]
    if not active:
        sys.exit(f"جست‌وجوی فعالی با نام «{name}» نیست.")
    s = active[0]
    sc, build = search_cfg(cfg, s), builder(s["kind"])
    dv = Divar(cfg["request_interval_seconds"])
    body, _ = url_to_body(s["urls"][0])
    for row in iter_search(dv, body, 1):
        info = row_info(row)
        if not info["token"]:
            continue
        l = build(info, parse_detail(dv.detail(info["token"])))
        if s["kind"] == "rent":
            l["cost"] = monthly_cost(l, cfg["conversion_rate_monthly"])
            if l["cost"] and l["cost"] >= cfg["min_plausible_monthly_cost"]:
                break
        else:
            import goods
            if l["price"] and not goods.excluded(l, sc):
                break
    else:
        sys.exit("آگهی‌ای برای پیام تست پیدا نشد.")
    if not send_alert(cfg, dv, "پیام تست", l, 1):
        sys.exit("پیام تست فرستاده نشد.")
    print(f"پیام تست فرستاده شد: {l['url']}")


def main():
    ap = argparse.ArgumentParser(description="کرال آگهی‌های دیوار با حذف تکراری‌ها و ارزش‌گذاری")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--scheduled", action="store_true",
                    help="فقط اگر طبق schedule در config وقتش باشد اجرا کن (برای cron و GitHub Actions)")
    ap.add_argument("--loop", nargs="?", type=float, const=0, default=None,
                    help="مدام طبق schedule اجرا کن؛ عدد اختیاری interval_minutes را عوض می‌کند")
    ap.add_argument("--test-telegram", action="store_true", help="فقط یک پیام نمونه به تلگرام بفرست")
    ap.add_argument("--search", help="با --test-telegram: نام جست‌وجو (پیش‌فرض: اولین جست‌وجوی فعال)")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.test_telegram:
        return send_test(cfg, args.search)
    if args.loop is None:
        ok, why = should_run(cfg) if args.scheduled else (True, "")
        if not ok:
            print(f"اجرا نشد: {why}")
            return
        return run(cfg)
    if args.loop:
        cfg["schedule"]["interval_minutes"] = args.loop
    while True:
        if should_run(cfg)[0]:
            try:
                run(cfg)
            except Exception as e:
                print(f"خطا: {e}")
        time.sleep(60)


if __name__ == "__main__":
    main()
