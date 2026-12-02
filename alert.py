#!/usr/bin/env python3
"""
MT-07 ALERT
-----------
Controlla Subito, AutoScout24, Moto.it, portali minori e siti dei concessionari,
filtra gli annunci di Yamaha MT-07 entro il raggio scelto e invia una notifica
Telegram (e/o ntfy) per ogni annuncio NUOVO.

Uso:
  python alert.py                 # esecuzione normale (GitHub Actions)
  python alert.py --dry-run       # mostra cosa notificherebbe, non invia e non salva
  python alert.py --samples 3     # invia anche 3 annunci di esempio (test del bot)
  python alert.py --only subito   # esegue una sola fonte (debug)

Variabili d'ambiente:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   (Telegram)
  NTFY_TOPIC                             (opzionale, notifiche ntfy.sh)
"""
from __future__ import annotations

import argparse
import html as htmlmod
import json
import math
import os
import re
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional
from urllib.parse import unquote, urljoin, urlparse, urlunparse

import requests
import yaml
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

ROOT =os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.yaml")
STATE_PATH = os.path.join(ROOT, "seen.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

SOURCE_LABEL = {"subito": "Subito.it", "autoscout24": "AutoScout24", "motoit": "Moto.it"}

# Capoluoghi di provincia (sigla -> lat, lon) per stimare la distanza
# quando un portale indica solo la provincia.
_PROV = """
AG 37.31 13.58|AL 44.91 8.61|AN 43.62 13.52|AO 45.74 7.32|AP 42.85 13.58|AQ 42.35 13.40|AR 43.46 11.88
AT 44.90 8.21|AV 40.91 14.79|BA 41.12 16.87|BG 45.70 9.67|BI 45.57 8.05|BL 46.14 12.22|BN 41.13 14.78
BO 44.49 11.34|BR 40.63 17.94|BS 45.54 10.22|BT 41.32 16.28|BZ 46.50 11.35|CA 39.22 9.12|CB 41.56 14.66
CE 41.07 14.33|CH 42.35 14.17|CL 37.49 14.06|CN 44.39 7.55|CO 45.81 9.09|CR 45.13 10.02|CS 39.30 16.25
CT 37.50 15.09|CZ 38.91 16.59|EN 37.57 14.28|FC 44.22 12.04|FE 44.84 11.62|FG 41.46 15.54|FI 43.77 11.25
FM 43.16 13.72|FR 41.64 13.35|GE 44.41 8.93|GO 45.94 13.62|GR 42.76 11.11|IM 43.89 8.03|IS 41.59 14.23
KR 39.08 17.13|LC 45.86 9.40|LE 40.35 18.17|LI 43.55 10.31|LO 45.31 9.50|LT 41.47 12.90|LU 43.84 10.50
MB 45.58 9.27|MC 43.30 13.45|ME 38.19 15.55|MI 45.46 9.19|MN 45.16 10.79|MO 44.65 10.93|MS 44.04 10.14
MT 40.67 16.60|NA 40.85 14.27|NO 45.45 8.62|NU 40.32 9.33|OR 39.90 8.59|PA 38.12 13.36|PC 45.05 9.69
PD 45.41 11.88|PE 42.46 14.21|PG 43.11 12.39|PI 43.72 10.40|PN 45.96 12.66|PO 43.88 11.10|PR 44.80 10.33
PT 43.93 10.91|PU 43.91 12.91|PV 45.19 9.16|PZ 40.64 15.80|RA 44.42 12.20|RC 38.11 15.65|RE 44.70 10.63
RG 36.93 14.73|RI 42.40 12.86|RM 41.90 12.50|RN 44.06 12.57|RO 45.07 11.79|SA 40.68 14.77|SI 43.32 11.33
SO 46.17 9.87|SP 44.10 9.82|SR 37.08 15.29|SS 40.73 8.56|SU 39.17 8.52|SV 44.31 8.48|TA 40.46 17.25
TE 42.66 13.70|TN 46.07 11.12|TO 45.07 7.69|TP 38.02 12.51|TR 42.56 12.65|TS 45.65 13.78|TV 45.67 12.24
UD 46.06 13.24|VA 45.82 8.83|VB 45.92 8.55|VC 45.32 8.42|VE 45.44 12.33|VI 45.55 11.55|VR 45.44 10.99
VT 42.42 12.11|VV 38.68 16.10
"""
PROVINCES = {}
for _chunk in _PROV.replace("\n", "|").split("|"):
    _p = _chunk.split()
    if len(_p) == 3:
        PROVINCES[_p[0]] = (float(_p[1]), float(_p[2]))

# --------------------------------------------------------------------------- #
#  Modello dati
# --------------------------------------------------------------------------- #
@dataclass
class Ad:
    source: str                     # es. "subito", "dealer:Moto Rossi"
    uid: str                        # id univoco nella fonte
    url: str
    title: str
    price: Optional[int] = None
    year: Optional[int] = None
    km: Optional[int] = None
    location: str = ""
    dist_km: Optional[float] = None
    seller: str = ""
    image: Optional[str] = None
    condition: str = ""             # Usato / Nuovo / Km 0 ...
    text: str = ""                  # testo extra (per riconoscere 35 kW ecc.)
    structured: bool = False        # dati veicolo affidabili (categoria moto del portale)
    model_confirmed: bool = False   # il portale conferma che e' una MT-07

    @property
    def key(self) -> str:
        return f"{self.source}:{self.uid}"

    @property
    def label(self) -> str:
        if self.source.startswith("dealer:"):
            return self.source.split(":", 1)[1]
        if self.source.startswith("generic:"):
            return self.source.split(":", 1)[1]
        return SOURCE_LABEL.get(self.source, self.source)


# --------------------------------------------------------------------------- #
#  Utility
# --------------------------------------------------------------------------- #
_local = threading.local()


def session() -> requests.Session:
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({
            "User-Agent": UA,
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.6",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                      "application/json;q=0.9,*/*;q=0.8",
        })
        _local.s = s
    return s


def get(url: str, **kw) -> requests.Response:
    last = ""
    for attempt in range(2):
        try:
            r = session().get(url, timeout=25, **kw)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code in (403, 404, 410):
                break
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(3)
    raise RuntimeError(f"{last} su {url}")


def to_int(s) -> Optional[int]:
    if s is None:
        return None
    digits = re.sub(r"[^\d]", "", str(s))
    return int(digits) if digits else None


def haversine(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


HOME = (45.4180, 9.4002)


def province_dist(sigla: Optional[str]) -> Optional[float]:
    if not sigla:
        return None
    c = PROVINCES.get(sigla.upper())
    return haversine(HOME[0], HOME[1], c[0], c[1]) if c else None


# Solo forme esplicite: "(MI)" oppure "Rozzano - MI" a fine stringa.
# (Una ricerca libera di 2 maiuscole scambierebbe "MT-07" per Matera.)
SIGLA_RES = [re.compile(r"\(([A-Z]{2})\)"),
             re.compile(r"[-–,]\s*([A-Z][A-Za-z])\s*$")]


# CAP (prime 2-3 cifre) -> provincia, per testi tipo "20089 Rozzano"
_CAP = ("00RM 01VT 02RI 03FR 04LT 05TR 06PG 07SS 08NU 09CA 10TO 11AO 12CN 13VC 139BI 14AT 15AL 16GE 17SV "
        "18IM 19SP 20MI 208MB 209MB 21VA 22CO 23LC 231SO 24BG 25BS 26CR 269LO 27PV 28NO 289VB 29PC 30VE "
        "31TV 32BL 33UD 3317PN 330PN 34TS 3417GO 35PD 36VI 37VR 38TN 39BZ 40BO 41MO 42RE 43PR 44FE 45RO "
        "46MN 47FC 479RN 48RA 50FI 51PT 52AR 53SI 54MS 55LU 56PI 57LI 58GR 59PO 60AN 61PU 62MC 63AP 639FM "
        "64TE 65PE 66CH 67AQ 70BA 71FG 72BR 73LE 74TA 75MT 76BT 80NA 81CE 82BN 83AV 84SA 85PZ 86CB 8617IS "
        "87CS 88CZ 889KR 89RC 899VV 90PA 91TP 92AG 93CL 94EN 95CT 96SR 97RG 98ME")
CAP_PREFIX = {x[:-2]: x[-2:] for x in _CAP.split()}
CAP_RE = re.compile(r"\b(\d{5})\s+[A-ZÀ-Ú][a-zà-ú]")


def find_sigla(text: str) -> Optional[str]:
    for rx in SIGLA_RES:
        for m in rx.finditer(text or ""):
            s = m.group(1).upper()
            if s in PROVINCES:
                return s
    m = CAP_RE.search(text or "")
    if m:
        cap = m.group(1)
        for n in (4, 3, 2):
            if cap[:n] in CAP_PREFIX:
                return CAP_PREFIX[cap[:n]]
    return None


_NUM = r"(\d{1,3}(?:[.\s'’]\d{3})+|\d{3,6})"
PRICE_RES = [re.compile(r"(?:€|eur(?:o)?)\s*" + _NUM + r"(?:,\d{1,2})?", re.I),
             re.compile(_NUM + r"(?:,\d{1,2})?\s*(?:€|eur(?:o)?\b)", re.I)]
KM_RES = [re.compile(r"\bkm\.?\s*:?\s*(\d{1,3}(?:[.'’]\d{3})+|\d{1,6})\b", re.I),   # "Km 13.000"
          re.compile(r"(\d{1,3}(?:[.\s'’]\d{3})+|\d{1,6})\s*km\b", re.I)]          # "13.000 km"
KM0_RE = re.compile(r"\bkm\s*0\b|\bkm0\b|\bkm\s*zero\b|chilometri\s*zero", re.I)
YEAR_RES = [re.compile(r"\b(?:0?[1-9]|1[0-2])[/.-](201[4-9]|202\d)\b"),
            re.compile(r"(?:anno|immatricolazion\w*|immatr\.?|imm\.)\D{0,8}(201[4-9]|202\d)", re.I),
            re.compile(r"\b(201[4-9]|202\d)\b")]
A2_RE = re.compile(r"\b35\s?kw\b|\ba2\b|depotenziat|\bdepo\b|limitat[ao]\b|\b4[78]\s?cv\b", re.I)


def first_price(text: str) -> Optional[int]:
    for rx in PRICE_RES:
        for m in rx.finditer(text):
            v = to_int(m.group(1))
            if v and 300 <= v <= 30000:
                return v
    return None


def first_km(text: str) -> Optional[int]:
    if KM0_RE.search(text):
        return 0
    for rx in KM_RES:
        for m in rx.finditer(text):
            raw = m.group(1)
            if re.fullmatch(r"20[0-3]\d", raw):   # probabilmente un anno, non i km
                continue
            v = to_int(raw)
            if v is not None and v <= 250000:
                return v
    return None


def clean_title(t: str) -> str:
    t = re.sub(r"\s+", " ", t or "").strip()
    t = re.sub(r"^\d+\s+(?:immagini|foto)\s+", "", t, flags=re.I)
    return re.split(r"\s\|\s|€|\s[Kk]m\s", t)[0].strip()


def first_year(text: str) -> Optional[int]:
    for rx in YEAR_RES:
        m = rx.search(text)
        if m:
            return int(m.group(1))
    return None


def norm_url(u: str) -> str:
    p = urlparse(u)
    q = "&".join(x for x in p.query.split("&")
                 if x and not x.lower().startswith(("utm_", "fbclid", "gclid", "ref=")))
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urlunparse(("https", host, p.path.rstrip("/") or "/", "", q, ""))


def reg_domain(netloc: str) -> str:
    return ".".join(netloc.lower().split(":")[0].split(".")[-2:])


def log(*a):
    print(*a, flush=True)


# --------------------------------------------------------------------------- #
#  Fonte: Subito.it (API JSON pubblica usata dal sito)
# --------------------------------------------------------------------------- #
def fetch_subito(cfg: dict, model_re) -> list[Ad]:
    out: dict[str, Ad] = {}
    for q in cfg.get("queries", ["mt-07"]):
        r = get("https://hades.subito.it/v1/search/items",
                params={"q": q, "c": 3, "t": "s", "lim": int(cfg.get("per_query", 50)), "start": 0},
                headers={"X-Subito-Channel": "web", "Accept": "application/json"})
        for a in r.json().get("ads", []):
            feats = {f.get("uri"): f.get("values") or [] for f in a.get("features", [])}

            def fv(uri, k="key"):
                v = feats.get(uri)
                return v[0].get(k) if v else None

            uid = (a.get("urn") or "").split(":")[-1]
            url = (a.get("urls") or {}).get("default")
            if not uid or not url:
                continue
            geo = a.get("geo") or {}
            town, city = geo.get("town") or {}, geo.get("city") or {}
            if town.get("lat") and town.get("lon"):
                dist = haversine(HOME[0], HOME[1], town["lat"], town["lon"])
            else:
                dist = province_dist(city.get("short_name"))
            adv = a.get("advertiser") or {}
            seller = adv.get("shop_name") or ("Concessionario" if adv.get("company") else "Privato")
            imgs = a.get("images") or []
            img = (imgs[0].get("cdn_base_url") + "?rule=gallery-desktop-1x-auto") \
                if imgs and imgs[0].get("cdn_base_url") else None
            model = " ".join(v.get("value", "") for v in feats.get("/bike", []) if v.get("level") == 1)
            year, km = to_int(fv("/year")), to_int(fv("/mileage_scalar"))
            out[uid] = Ad(
                source="subito", uid=uid, url=url, title=a.get("subject", ""),
                price=to_int(fv("/price")), year=year, km=km,
                location=f"{town.get('value', '')} ({city.get('short_name', '')})".strip(),
                dist_km=dist, seller=seller, image=img,
                condition=fv("/vehicle_status", "value") or "",
                text=a.get("body", ""),
                structured=year is not None and km is not None,
                model_confirmed=bool(model_re.search(model)),
            )
        time.sleep(1)
    return list(out.values())


# --------------------------------------------------------------------------- #
#  Fonte: AutoScout24 (JSON __NEXT_DATA__ della pagina risultati)
# --------------------------------------------------------------------------- #
AS24_OFFER = {"U": "Usato", "N": "Nuovo", "D": "Dimostrativo", "S": "Km 0", "J": "Aziendale", "O": "Epoca"}


def fetch_autoscout24(cfg: dict, model_re) -> list[Ad]:
    out: dict[str, Ad] = {}
    base = cfg["url"]
    for page in range(1, int(cfg.get("pages", 2)) + 1):
        url = base + (f"&page={page}" if page > 1 else "")
        html = get(url).text
        m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
        if not m:
            raise RuntimeError("__NEXT_DATA__ non trovato (layout cambiato o blocco anti-bot)")
        listings = json.loads(m.group(1))["props"]["pageProps"].get("listings") or []
        for l in listings:
            v, tr = l.get("vehicle") or {}, l.get("tracking") or {}
            loc, sel = l.get("location") or {}, l.get("seller") or {}
            details = " ".join(d.get("data", "") for d in (l.get("vehicleDetails") or []))
            fr = tr.get("firstRegistration") or ""
            year = int(fr[-4:]) if re.search(r"\d{4}$", fr) else first_year(details)
            km = to_int(tr.get("mileage")) if tr.get("mileage") not in (None, "") else to_int(v.get("mileageInKm"))
            imgs = l.get("images") or []
            img = re.sub(r"/\d+x\d+\.\w+$", "/720x540.jpg", imgs[0]) if imgs else None
            title = " ".join(x for x in (v.get("make"), v.get("model"), v.get("modelVersionInput")) if x) \
                or l.get("title", "")
            out[l["id"]] = Ad(
                source="autoscout24", uid=l["id"], url=urljoin("https://www.autoscout24.it", l.get("url", "")),
                title=title, price=(l.get("price") or {}).get("priceRaw") or to_int(tr.get("price")),
                year=year, km=km, location=f"{loc.get('zip', '')} {loc.get('city', '')}".strip(),
                dist_km=loc.get("distanceToSearchLocationInKm"),
                seller=sel.get("companyName") or ("Privato" if sel.get("type") == "Private" else ""),
                image=img, condition=AS24_OFFER.get(v.get("offerType"), ""),
                text=f"{title} {details}", structured=True, model_confirmed=True,
            )
        if len(listings) < 20:
            break
        time.sleep(1.5)
    return list(out.values())


# --------------------------------------------------------------------------- #
#  Fonte: Moto.it (HTML; non ordina per data -> scansione completa periodica)
# --------------------------------------------------------------------------- #
def fetch_motoit(cfg: dict, model_re, pages: int) -> list[Ad]:
    out: dict[str, Ad] = {}
    base = cfg["url"].rstrip("/")
    for page in range(1, pages + 1):
        url = base if page == 1 else f"{base}/pagina-{page}"
        soup = BeautifulSoup(get(url).text, "html.parser")
        found = 0
        for li in soup.select("li.list-item"):
            a = li.select_one(".mcard-title a[href]") or li.select_one("a.app-add-search[href]")
            if not a:
                continue
            href = urljoin("https://www.moto.it", a["href"])
            m = re.search(r"/(\d{5,})/?$", href)
            if not m:
                continue
            year = km = None
            for g in li.select(".mcard-grid-item"):
                t = g.get_text(" ", strip=True)
                if re.fullmatch(r"(19|20)\d{2}", t):
                    year = int(t)
                elif re.search(r"\bkm\b", t, re.I):
                    km = to_int(t)
            city = li.select_one(".mcard-grid-city")
            loc = city.get_text(" ", strip=True) if city else ""
            seller_el = li.select_one(".mcard-seller")
            logo = li.select_one(".mcard-grid-item--uimg img[alt]")
            seller = (logo.get("alt") if logo and logo.get("alt") else
                      seller_el.get_text(" ", strip=True) if seller_el else "")
            price_el = li.select_one(".mcard-price-value")
            img_el = li.select_one("figure img")
            img = (img_el.get("src") or img_el.get("data-src") or "") if img_el else ""
            if "cdn-img.moto.it" in img:
                img = img.split("?")[0]          # jpeg a piena risoluzione
            out[m.group(1)] = Ad(
                source="motoit", uid=m.group(1), url=href, title=a.get_text(" ", strip=True),
                price=to_int(price_el.get_text()) if price_el else None, year=year, km=km,
                location=loc, dist_km=province_dist(find_sigla(loc)), seller=seller,
                image=img or None, text=a.get_text(" ", strip=True), structured=True, model_confirmed=True,
            )
            found += 1
        if found == 0 or not soup.find("a", href=re.compile(rf"/pagina-{page + 1}(?:\D|$)")):
            break
        time.sleep(1.0)
    return list(out.values())


# --------------------------------------------------------------------------- #
#  Fonte generica: portali minori e siti dei concessionari
#  Trova i link agli annunci MT-07, risale alla "card" che li contiene ed
#  estrae prezzo / km / anno / provincia / foto dal testo della card.
# --------------------------------------------------------------------------- #
SKIP_LINK = re.compile(r"(?:pagina|page)[-=/]?\d+|[?&](?:sort|order|ordina)=|/(?:tag|categor|news|blog)/"
                       r"|\.(?:jpe?g|png|webp|gif|svg|pdf|mp4)(?:\?|$)", re.I)


def _card_for(a, base, keys) -> object:
    node, best = a, a
    for _ in range(8):
        parent = node.parent
        if parent is None or parent.name in ("body", "html", "[document]"):
            break
        seen = set()
        for x in parent.find_all("a", href=True):
            k = norm_url(urljoin(base, x["href"]))
            if k in keys:
                seen.add(k)
                if len(seen) > 1:
                    break
        if len(seen) > 1 or len(parent.get_text(" ", strip=True)) > 1500:
            break
        best = node = parent
    return best


def _card_image(card, base) -> Optional[str]:
    # <img>, <source> e componenti tipo <lazy-image> / <nuxt-img>
    for img in card.find_all(lambda t: t.name in ("img", "source") or t.name.endswith(("image", "img"))):
        meta = f"{img.get('alt', '')} {' '.join(img.get('class') or [])}".lower()
        if "logo" in meta:
            continue
        for attr in ("data-src", "data-lazy-src", "data-original", "src"):
            v = (img.get(attr) or "").strip()
            low = v.lower()
            if v and not low.startswith("data:") and not low.endswith((".svg", ".gif")) \
                    and not any(x in low for x in ("logo", "loghi", "placeholder")):
                return urljoin(base, v.split()[0])
        ss = img.get("srcset") or img.get("data-srcset")
        if ss:
            return urljoin(base, ss.split(",")[0].split()[0])
    m = re.search(r"background-image:\s*url\(['\"]?([^'\")]+)", str(card))
    return urljoin(base, m.group(1)) if m else None


def fetch_generic(src: dict, model_re, source_id: str, is_dealer: bool) -> list[Ad]:
    """Legge src["url"] e, se ci sono page_url (con {n}) e pages, anche le pagine 2..pages.
    Si ferma alla prima pagina che non porta annunci nuovi o che da' errore."""
    urls = [src["url"]]
    if src.get("page_url"):
        urls += [src["page_url"].format(n=n) for n in range(2, int(src.get("pages", 1)) + 1)]
    out, seen = [], set()
    for i, url in enumerate(urls):
        try:
            page_ads = _fetch_generic_page(url, src, model_re, source_id, is_dealer)
        except Exception:
            if i == 0:
                raise
            break
        new = [a for a in page_ads if a.uid not in seen]
        if not new:
            break
        seen.update(a.uid for a in new)
        out.extend(new)
    return out


# --- dati strutturati: per i siti che non mettono link agli annunci nell'HTML ------- #
# (JSON-LD schema.org, oppure l'elenco veicoli in JSON che la pagina trasforma in schede)
_FIELDS = {
    "make": ("make", "marca", "brand", "manufacturer"),
    "version": ("version", "versione", "allestimento", "trim"),
    "year": ("anno", "year", "modelYear", "registrationYear", "annoImmatricolazione", "immatricolazione",
             "firstRegistration", "vehicleModelDate", "productionDate", "modelDate"),
    "km": ("km", "chilometri", "chilometraggio", "mileage", "kilometers", "mileageFromOdometer"),
    "price": ("prezzo", "price", "salePrice", "prezzoVendita"),
    "image": ("immagine", "image", "foto", "img", "thumbnail", "cover", "picture"),
    "url": ("url", "link", "permalink", "detailUrl", "href"),
    "id": ("id", "vehicleId", "codice", "sku"),
}
_MODEL_KEY_RE = re.compile(r'"(?:model|modello|modelName|model_name)"\s*:\s*"([^"\\]{1,80})"')
_LD_TYPES = {"Product", "Vehicle", "Motorcycle", "Car", "IndividualProduct"}


def _pick(obj: dict, kind: str):
    for k in _FIELDS[kind]:
        v = obj.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _num(v) -> Optional[int]:
    if isinstance(v, dict):
        v = v.get("value", v.get("price"))
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            return int(float(s))
        d = re.sub(r"\D", "", re.split(r",\d{1,2}\b", s)[0])
        return int(d) if d else None
    return None


def _year(v) -> Optional[int]:
    m = re.search(r"\b(19[5-9]\d|20\d\d)\b", str(v)) if v is not None else None
    return int(m.group(1)) if m else None


def _img(v, base) -> Optional[str]:
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, dict):
        v = v.get("url") or v.get("contentUrl")
    return urljoin(base, v) if isinstance(v, str) and v.strip() else None


def _vehicle(obj: dict, base: str, name: str = "") -> dict:
    """Campi utili da un oggetto JSON (inventario o schema.org)."""
    offers = obj.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    price = _num(_pick(offers, "price")) if isinstance(offers, dict) else None
    model = obj.get("model") or obj.get("modello") or obj.get("modelName") or ""
    make = _pick(obj, "make")
    make = make.get("name", "") if isinstance(make, dict) else make or ""
    title = name or obj.get("name") or " ".join(str(x) for x in (make, model, _pick(obj, "version") or "") if x)
    url = _pick(obj, "url")
    typ = str(obj.get("type") or "").upper()
    return {
        "title": str(title).strip(), "url": urljoin(base, url) if isinstance(url, str) else None,
        "id": str(_pick(obj, "id") or ""), "price": price or _num(_pick(obj, "price")),
        "year": _year(_pick(obj, "year")) or _year(title), "km": _num(_pick(obj, "km")),
        "image": _img(_pick(obj, "image"), base),
        "condition": {"USED": "Usato", "NEW": "Nuovo", "KM0": "Km 0", "KM_0": "Km 0"}.get(typ, ""),
    }


def _jsonld_vehicles(blocks: list[str], base: str, model_re) -> list[dict]:
    found = []

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
            return
        if not isinstance(x, dict):
            return
        t = x.get("@type")
        types = set(t if isinstance(t, list) else [t])
        if "ListItem" in types:
            item = x.get("item")
            url = x.get("url") or (item.get("url") if isinstance(item, dict) else item)
            name = x.get("name") or (item.get("name") if isinstance(item, dict) else "") or ""
            if isinstance(url, str) and model_re.search(name):
                v = _vehicle(item if isinstance(item, dict) else {}, base, name)
                v["url"] = urljoin(base, url)
                found.append(v)
        elif types & _LD_TYPES and model_re.search(str(x.get("name", ""))):
            found.append(_vehicle(x, base))
        for v in x.values():
            if isinstance(v, (dict, list)):
                walk(v)

    for b in blocks:
        try:
            walk(json.loads(b))
        except (ValueError, TypeError):
            continue
    return found


def _inventory_vehicles(raw: str, base: str, model_re) -> list[dict]:
    """Oggetti JSON nel sorgente con "model": "MT-07" (es. elenco veicoli che la pagina disegna via JS)."""
    found, dec = [], json.JSONDecoder()
    for m in _MODEL_KEY_RE.finditer(raw):
        if not model_re.search(m.group(1)):
            continue
        pos = m.start()
        for _ in range(8):                      # risalgo fino alla "{" dell'oggetto che contiene la chiave
            start = raw.rfind("{", 0, pos)
            if start < 0:
                break
            try:
                obj, end = dec.raw_decode(raw, start)
            except ValueError:
                pos = start
                continue
            if end > m.start() and isinstance(obj, dict):
                v = _vehicle(obj, base)
                if v["price"] or v["km"]:           # scarta liste di modelli/compatibilita' ricambi
                    found.append(v)
                break
            pos = start
    return found


def _detail_info(url: str, model_re) -> dict:
    """Prezzo/km/anno/foto dalla pagina dell'annuncio (JSON-LD, poi og:title/og:image)."""
    try:
        r = get(url)
    except Exception:
        return {}
    soup = BeautifulSoup(r.text, "html.parser")
    blocks = [s.string or s.get_text() for s in soup.find_all("script", type=re.compile(r"ld\+json", re.I))]
    info = next((v for v in _jsonld_vehicles(blocks, r.url, model_re) if v.get("price") or v.get("km")), {})
    og = {m.get("property"): m.get("content", "") for m in soup.find_all("meta", property=re.compile("^og:"))}
    info = dict(info)
    info["price"] = info.get("price") or first_price(og.get("og:title", ""))
    info["image"] = info.get("image") or (urljoin(r.url, og["og:image"]) if og.get("og:image") else None)
    text = soup.get_text(" ", strip=True)
    info["km"] = info.get("km") or first_km(og.get("og:description", "")) or first_km(text[:4000])
    return info


def _structured_ads(raw, ld_blocks, base, src, model_re, source_id, is_dealer) -> list[Ad]:
    items = _jsonld_vehicles(ld_blocks, base, model_re) or _inventory_vehicles(raw, base, model_re)
    out, seen, base_norm = [], set(), norm_url(base)
    for n, v in enumerate(items):
        if not v["title"] or not model_re.search(v["title"]):
            continue
        detail = v["url"] if v["url"] and norm_url(v["url"]) != base_norm else None
        if detail and not v["price"] and n < 6:          # mancano i dati: li leggo dalla scheda
            for k, val in _detail_info(detail, model_re).items():
                if val and not v.get(k):
                    v[k] = val
        uid = norm_url(detail) if detail else f"{base_norm}#{v['id'] or re.sub(r'\W+', '-', v['title'].lower())}"
        if uid in seen:
            continue
        seen.add(uid)
        loc = src.get("location") or ""
        out.append(Ad(
            source=source_id, uid=uid, url=detail or base, title=clean_title(v["title"])[:150],
            price=v["price"], year=v["year"], km=v["km"], location=loc,
            dist_km=src.get("dist_km") if src.get("dist_km") is not None else province_dist(find_sigla(loc)),
            seller=src.get("name", "") if is_dealer else "", image=v["image"], condition=v["condition"],
            text=v["title"], structured=v["year"] is not None and v["km"] is not None, model_confirmed=True,
        ))
    return out


def _fetch_generic_page(url: str, src: dict, model_re, source_id: str, is_dealer: bool) -> list[Ad]:
    r = get(url)
    base = r.url
    raw = r.text
    soup = BeautifulSoup(raw, "html.parser")
    ld_blocks = [s.string or s.get_text() for s in soup.find_all("script", type=re.compile(r"ld\+json", re.I))]
    for t in soup(["script", "style", "noscript", "footer", "nav"]):
        t.decompose()
    pat = re.compile(src["link_pattern"], re.I) if src.get("link_pattern") else None
    dom, base_norm = reg_domain(urlparse(base).netloc), norm_url(base)

    internal: dict[str, list] = {}   # url normalizzato -> [anchor, ...]
    full_url: dict[str, str] = {}    # url normalizzato -> url originale (per il link)
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        full = urljoin(base, href).split("#")[0]
        pu = urlparse(full)
        if reg_domain(pu.netloc) != dom or SKIP_LINK.search(full):
            continue
        k = norm_url(full)
        if k != base_norm:
            internal.setdefault(k, []).append(a)
            full_url.setdefault(k, full)

    def is_ad(k, anchors):
        pu = urlparse(k)
        if pat and not pat.search(pu.path + ("?" + pu.query if pu.query else "")):
            return False
        hay = " ".join([unquote(pu.path)] + [x.get_text(" ", strip=True) + " " + (x.get("title") or "")
                                             for x in anchors])
        return bool(model_re.search(hay))

    ads = {k: v for k, v in internal.items() if is_ad(k, v)}
    if not ads:
        # nessun link agli annunci nell'HTML: provo i dati strutturati della pagina
        return _structured_ads(raw, ld_blocks, base, src, model_re, source_id, is_dealer)

    # link "fratelli" = altri annunci (anche di altri modelli) per delimitare le card
    def shape(k):
        segs = urlparse(k).path.strip("/").split("/")
        return segs[0], len(segs)

    if pat:
        siblings = {k for k in internal
                    if pat.search(urlparse(k).path + ("?" + urlparse(k).query if urlparse(k).query else ""))}
    else:
        shapes = {shape(k) for k in ads}
        siblings = {k for k in internal if shape(k) in shapes}
    siblings |= set(ads)

    out = []
    for k, anchors in ads.items():
        card = _card_for(anchors[0], base, siblings)
        text = card.get_text(" ", strip=True)
        heads = [h.get_text(" ", strip=True) for h in card.find_all(["h1", "h2", "h3", "h4", "h5"])]
        heads = [h for h in heads if model_re.search(h)]
        title = clean_title(heads[0] if heads else
                            max((x.get_text(" ", strip=True) for x in anchors), key=len, default=""))
        if len(title) < 6:
            img = card.find("img", alt=True)
            title = (img.get("alt") if img else "") or unquote(urlparse(k).path.rstrip("/").split("/")[-1]).replace("-", " ")
        loc = src.get("location") or ""
        sig = find_sigla(loc) or find_sigla(text)
        dist = src.get("dist_km") if src.get("dist_km") is not None else province_dist(sig)
        year, km = first_year(text), first_km(text)
        out.append(Ad(
            source=source_id, uid=k, url=full_url[k], title=title[:150], price=first_price(text), year=year, km=km,
            location=loc or (sig or ""), dist_km=dist, seller=src.get("name", "") if is_dealer else "",
            image=_card_image(card, base), text=text[:600],
            structured=year is not None and km is not None,
        ))
    return out


# --------------------------------------------------------------------------- #
#  Filtri
# --------------------------------------------------------------------------- #
def kw_hit(title: str, words) -> Optional[str]:
    t = title.lower()
    for w in words or []:
        if re.search(r"(?<![a-z0-9])" + re.escape(str(w).lower()), t):
            return str(w)
    return None


def evaluate(ad: Ad, cfg: dict, model_re) -> tuple[bool, str]:
    f = cfg.get("filters") or {}
    if not (ad.model_confirmed or model_re.search(ad.title)):
        return False, "modello diverso"
    w = kw_hit(ad.title, cfg.get("hard_negative_keywords"))
    if w:
        return False, f"parola esclusa '{w}'"
    if not ad.structured:
        w = kw_hit(ad.title, cfg.get("negative_keywords"))
        if w:
            return False, f"ricambio/accessorio '{w}'"
    if ad.price is not None and ad.price < int(cfg.get("min_price") or 0):
        return False, f"prezzo {ad.price} troppo basso (ricambio?)"
    if f.get("max_price") and ad.price is not None and ad.price > f["max_price"]:
        return False, "oltre budget"
    if f.get("min_year") and ad.year is not None and ad.year < f["min_year"]:
        return False, "anno troppo vecchio"
    if f.get("max_km") and ad.km is not None and ad.km > f["max_km"]:
        return False, "troppi km"
    power = (f.get("power") or "tutte").lower()
    is_a2 = bool(A2_RE.search(f"{ad.title} {ad.text}"))
    if power == "solo_a2" and not is_a2:
        return False, "non depotenziata"
    if power == "solo_piena" and is_a2:
        return False, "depotenziata"
    radius = float((cfg.get("home") or {}).get("radius_km", 250))
    if ad.dist_km is None:
        if not f.get("keep_unknown_location", True):
            return False, "posizione sconosciuta"
    elif ad.dist_km > radius:
        return False, f"{round(ad.dist_km)} km"
    return True, ""


def fingerprint(ad: Ad) -> Optional[str]:
    """Stessa moto su piu' portali / ripubblicata: anno + prezzo (~100 EUR) + km (~500).
    Solo per moto usate (>=1000 km): le km0/nuove a listino sarebbero tutte uguali."""
    if ad.price and ad.year and ad.km is not None and ad.km >= 1000:
        return f"{ad.year}|{round(ad.price / 100)}|{round(ad.km / 500)}"
    return None


# --------------------------------------------------------------------------- #
#  Notifiche
# --------------------------------------------------------------------------- #
def fmt_eur(p):
    return f"{p:,}".replace(",", ".") + " €" if p is not None else "prezzo n/d"


def fmt_km(k):
    return (f"{k:,}".replace(",", ".") + " km") if k is not None else "km n/d"


def build_caption(ad: Ad, kind: str = "new", old_price=None, prefix: str = "") -> str:
    def e(s, quote=False):
        return htmlmod.escape(str(s), quote=quote)
    head = {"new": "🆕", "drop": "📉 RIBASSO"}.get(kind, "")
    lines = [f"{prefix}{head} <b>{e(ad.title[:120])}</b>"]
    price = f"💶 <b>{fmt_eur(ad.price)}</b>"
    if kind == "drop" and old_price:
        price += f" <s>{fmt_eur(old_price)}</s>"
    lines.append(f"{price}  ·  📅 {ad.year or 'anno n/d'}  ·  🛣 {fmt_km(ad.km)}")
    extra = [x for x in (ad.condition, "⚡ 35 kW / A2" if A2_RE.search(f'{ad.title} {ad.text}') else "") if x]
    if extra:
        lines.append(" · ".join(extra))
    parts = [ad.location] if ad.location else []
    if ad.dist_km is not None:
        parts.append(f"{round(ad.dist_km)} km da te")
    lines.append(f"📍 {e(' · '.join(parts) or 'località n/d')}")
    if ad.seller:
        lines.append(f"🏪 {e(ad.seller)}")
    lines.append(f'🔗 <a href="{e(ad.url, quote=True)}">Apri su {e(ad.label)}</a>')
    return "\n".join(lines)[:1024]


class Notifier:
    def __init__(self, dry: bool):
        self.dry = dry
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.ntfy = os.environ.get("NTFY_TOPIC", "").strip()
        self.failed = 0
        self.sent = 0
        if not dry and not ((self.token and self.chat) or self.ntfy):
            sys.exit("ERRORE: imposta TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID (o NTFY_TOPIC).")

    def _tg(self, method: str, data: dict) -> bool:
        for _ in range(3):
            try:
                r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", data=data, timeout=30)
            except requests.RequestException as ex:
                log("  Telegram errore rete:", type(ex).__name__)
                return False
            if r.status_code == 429:
                time.sleep(int(r.json().get("parameters", {}).get("retry_after", 5)) + 1)
                continue
            if not r.ok:
                log(f"  Telegram {method} -> {r.status_code}: {r.text[:200]}")
            return r.ok
        return False

    def ad(self, ad: Ad, kind="new", old_price=None, prefix=""):
        cap = build_caption(ad, kind, old_price, prefix)
        if self.dry:
            log("\n--- NOTIFICA ---\n" + re.sub(r"<[^>]+>", "", cap) + f"\n[foto] {ad.image}")
            return
        if self.token and self.chat:
            ok = ad.image and self._tg("sendPhoto", {"chat_id": self.chat, "photo": ad.image,
                                                     "caption": cap, "parse_mode": "HTML"})
            if not ok:
                ok = self._tg("sendMessage", {"chat_id": self.chat, "text": cap, "parse_mode": "HTML"})
            if ok:
                self.sent += 1
            else:
                self.failed += 1
        if self.ntfy:
            plain = re.sub(r"<[^>]+>", "", cap).split("\n")
            body = {"topic": self.ntfy, "title": plain[0][:120], "message": "\n".join(plain[1:-1]),
                    "click": ad.url, "tags": ["motorcycle"]}
            if ad.image:
                body["attach"] = ad.image
            try:
                requests.post("https://ntfy.sh/", json=body, timeout=20)
            except requests.RequestException:
                pass
        time.sleep(1.2)

    def text(self, msg: str):
        if self.dry:
            log("\n--- MESSAGGIO ---\n" + msg)
            return
        if self.token and self.chat:
            if self._tg("sendMessage", {"chat_id": self.chat, "text": msg, "parse_mode": "HTML",
                                        "disable_web_page_preview": "true"}):
                self.sent += 1
            else:
                self.failed += 1
        if self.ntfy:
            try:
                requests.post("https://ntfy.sh/", json={"topic": self.ntfy, "title": "MT-07 Alert",
                                                        "message": re.sub(r"<[^>]+>", "", msg)}, timeout=20)
            except requests.RequestException:
                pass


# --------------------------------------------------------------------------- #
#  Stato (seen.json)
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            st = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        st = {}
    for k, v in (("seen", {}), ("fp", {}), ("seeded", []), ("health", {}), ("meta", {})):
        st.setdefault(k, v)
    return st


def save_state(st: dict):
    today = date.today().isoformat()
    cutoff = date.fromordinal(date.today().toordinal() - 60).isoformat()
    st["seen"] = {k: v for k, v in st["seen"].items() if v.get("d", today) >= cutoff}
    st["fp"] = {k: v for k, v in st["fp"].items() if v.get("d", today) >= cutoff}
    with open(STATE_PATH, "w", encoding="utf-8") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=0, sort_keys=True)


# --------------------------------------------------------------------------- #
#  Main
# --------------------------------------------------------------------------- #
def main():
    global HOME
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--samples", type=int, default=int(os.environ.get("SEND_SAMPLES") or 0))
    ap.add_argument("--only", default=os.environ.get("ONLY_SOURCE", "").strip())
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    with open(CONFIG_PATH, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    home = cfg.get("home") or {}
    HOME = (float(home.get("lat", HOME[0])), float(home.get("lon", HOME[1])))
    model_re = re.compile(cfg.get("model_regex") or r"\bmt[\s\-_./]*0?7(?!\d)", re.I)
    srcs = cfg.get("sources") or {}
    st = load_state()
    before = json.dumps(st, sort_keys=True)
    notifier = Notifier(args.dry_run)
    now = datetime.now(timezone.utc)

    # ---- definizione dei job -------------------------------------------- #
    jobs = []  # (source_id, kind, callable)
    if srcs.get("subito", {}).get("enabled", True):
        jobs.append(("subito", "portal", lambda: fetch_subito(srcs["subito"], model_re)))
    if srcs.get("autoscout24", {}).get("enabled", True):
        jobs.append(("autoscout24", "portal", lambda: fetch_autoscout24(srcs["autoscout24"], model_re)))
    if srcs.get("motoit", {}).get("enabled", True):
        mc = srcs["motoit"]
        last_full = st["meta"].get("motoit_full")
        hours = float(mc.get("full_scan_every_hours", 2))
        full = ("motoit" not in st["seeded"] or not last_full or
                (now - datetime.fromisoformat(last_full)).total_seconds() > hours * 3600)
        pages = int(mc.get("max_pages", 40)) if full else int(mc.get("pages", 4))
        if full and not args.dry_run:
            st["meta"]["motoit_full_pending"] = now.isoformat(timespec="minutes")
        jobs.append(("motoit", "portal", lambda p=pages: fetch_motoit(mc, model_re, p)))
    for g in srcs.get("generic") or []:
        sid = f"generic:{g['name']}"
        jobs.append((sid, "portal", lambda g=g, sid=sid: fetch_generic(g, model_re, sid, False)))
    dealers = list(srcs.get("dealers") or [])
    dealers_file = os.path.join(ROOT, "dealers.yaml")
    if os.path.exists(dealers_file):
        with open(dealers_file, encoding="utf-8") as fh:
            dealers += [d for d in (yaml.safe_load(fh) or []) if isinstance(d, dict) and d.get("url")]
    for d in dealers:
        sid = f"dealer:{d.get('name') or urlparse(d['url']).netloc}"
        jobs.append((sid, "dealer", lambda d=d, sid=sid: fetch_generic(d, model_re, sid, True)))
    if args.only:
        jobs = [j for j in jobs if args.only.lower() in j[0].lower()]

    # ---- esecuzione parallela ------------------------------------------- #
    def run(job):
        sid, kind, fn = job
        t0 = time.time()
        try:
            res = fn()
            log(f"[{sid}] {len(res)} annunci letti ({time.time() - t0:.1f}s)")
            return sid, kind, res, None
        except Exception as ex:  # noqa: BLE001
            log(f"[{sid}] ERRORE: {ex}")
            return sid, kind, [], str(ex)[:200]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, jobs))

    # ---- elaborazione ---------------------------------------------------- #
    today = date.today().isoformat()
    to_send, warnings, seeded_now, samples = [], [], [], []
    for sid, kind, ads, err in results:
        h = st["health"].get(sid, {"fails": 0, "warned": False})
        failed = err is not None or (kind == "portal" and not ads)
        if failed:
            h = {**h, "fails": h.get("fails", 0) + 1, "err": err or "0 annunci trovati (layout cambiato?)"}
            limit = 8 if kind == "portal" else 48
            if h["fails"] >= limit and not h.get("warned"):
                warnings.append(f"⚠️ <b>{htmlmod.escape(sid)}</b> non funziona da {h['fails']} controlli: "
                                f"{htmlmod.escape(h['err'])}")
                h["warned"] = True
            st["health"][sid] = h
            if err is not None:
                continue
        else:
            if h.get("warned"):
                warnings.append(f"✅ <b>{htmlmod.escape(sid)}</b> di nuovo funzionante")
            if h.get("fails"):
                st["health"][sid] = {"fails": 0, "warned": False}
            if sid == "motoit" and st["meta"].get("motoit_full_pending"):
                st["meta"]["motoit_full"] = st["meta"].pop("motoit_full_pending")

        first_time = sid not in st["seeded"]
        for ad in ads:
            ok, why = evaluate(ad, cfg, model_re)
            if ok:
                samples.append(ad)
            elif args.verbose:
                log(f"   scartato ({why}): {ad.title[:60]} | {ad.url}")
            prev = st["seen"].get(ad.key)
            if prev is not None:
                if (ok and not first_time and (cfg.get("notify") or {}).get("price_drop_alerts", True)
                        and ad.price and prev.get("p") and ad.price <= prev["p"] - 50):
                    to_send.append(("drop", ad, prev["p"]))
                if prev.get("d") != today or (ad.price and prev.get("p") != ad.price):
                    st["seen"][ad.key] = {"d": today, "p": ad.price}
                    fp = fingerprint(ad)
                    if fp and fp in st["fp"]:
                        st["fp"][fp]["d"] = today
                continue
            st["seen"][ad.key] = {"d": today, "p": ad.price}
            fp = fingerprint(ad)
            dup = fp and fp in st["fp"] and st["fp"][fp].get("k") != ad.key
            if fp and not dup:
                st["fp"][fp] = {"d": today, "k": ad.key}
            elif dup:
                st["fp"][fp]["d"] = today
            if first_time or not ok:
                continue
            if dup:
                log(f"   duplicato di {st['fp'][fp]['k']}: {ad.url}")
                continue
            to_send.append(("new", ad, None))
        if first_time and not err and (ads or kind == "dealer"):
            st["seeded"].append(sid)
            seeded_now.append(f"{sid} ({len(ads)})")

    # ---- invio ----------------------------------------------------------- #
    if args.dry_run:
        log(f"\n=== DRY-RUN: {len(samples)} annunci passano i filtri ===")
        for ad in samples:
            notifier.ad(ad)
        return

    if seeded_now:
        shown = seeded_now[:25] + ([f"…e altre {len(seeded_now) - 25} fonti"] if len(seeded_now) > 25 else [])
        notifier.text("✅ <b>MT-07 Alert: nuove fonti attivate</b>\nAnnunci gia' online memorizzati "
                      "(non notificati):\n• " + "\n• ".join(htmlmod.escape(x) for x in shown)
                      + "\nDa ora ricevi solo i NUOVI annunci.")
    for ad in samples[:max(0, args.samples)]:
        notifier.ad(ad, prefix="🧪 TEST ")
    cap = int((cfg.get("notify") or {}).get("max_per_run", 20))
    for kind, ad, old in to_send[:cap]:
        notifier.ad(ad, kind, old)
    if len(to_send) > cap:
        notifier.text(f"…e altri {len(to_send) - cap} annunci (limite max_per_run). Controlla i portali.")
    if warnings:
        notifier.text("\n".join(warnings))
    log(f"\nTelegram: {notifier.sent} messaggi inviati, {notifier.failed} falliti"
        f" | nuovi annunci: {min(len(to_send), cap)} | test: {min(len(samples), max(0, args.samples))}"
        f" | fonti attivate: {len(seeded_now)} | avvisi: {len(warnings)}")

    if notifier.failed:
        # Non salvo lo stato: al prossimo giro gli annunci verranno ri-notificati.
        sys.exit(f"ERRORE: {notifier.failed} messaggi Telegram non inviati. "
                 "Controlla TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID e di aver premuto Avvia sul bot.")
    if json.dumps(st, sort_keys=True) != before:
        save_state(st)


if __name__ == "__main__":
    main()
