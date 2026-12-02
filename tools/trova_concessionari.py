#!/usr/bin/env python3
"""
TROVA CONCESSIONARI
-------------------
1) Interroga OpenStreetMap (Overpass API, gratuita) e trova tutti i negozi /
   concessionari moto entro il raggio scelto.
2) Per ognuno che ha un sito web, apre la home e cerca la pagina
   "Usato / Occasioni / Pronta consegna / Km 0".
3) Controlla se in quella pagina c'e' gia' una MT-07.

Output (nella cartella principale del repo):
  concessionari.csv  -> elenco completo (anche quelli senza sito, da cercare a mano)
  dealers.yaml       -> pagine usato che alert.py monitorera' automaticamente

Uso:
  python tools/trova_concessionari.py
  python tools/trova_concessionari.py --radius 150 --solo-yamaha
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import warnings

import requests
import yaml
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # cartella del repo
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
OVERPASS = ["https://overpass-api.de/api/interpreter",
            "https://overpass.private.coffee/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter"]
QUERY = """
[out:json][timeout:180];
(
  nwr["shop"="motorcycle"](around:{r},{lat},{lon});
  nwr["shop"="motorcycle_repair"]["website"](around:{r},{lat},{lon});
);
out center tags;
"""
SCORES = [
    (re.compile(r"usat|occasion|second[ao][\s_-]?mano|pre[\s_-]?owned|used", re.I), 6),
    (re.compile(r"pronta[\s_-]?consegna|km[\s_-]?0\b|km[\s_-]?zero|disponibil|in[\s_-]?stock", re.I), 4),
    (re.compile(r"in[\s_-]?vendita|veicoli|moto[\s_-]?in|showroom|offert|promo", re.I), 2),
]
BAD = re.compile(r"ricamb|abbigliam|accessor|casco|caschi|officina|assistenza|noleggio|"
                 r"privacy|cookie|contatt|lavora|news|blog|facebook|instagram|whatsapp|youtube", re.I)
MODEL_RE = re.compile(r"\bmt[\s\-_./]*0?7(?!\d)", re.I)
MEDIA = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|pdf|mp4|zip)(?:\?|$)", re.I)
FOREIGN_TLD = re.compile(r"\.(?:ch|at|de|fr|li|si|com\.mt)(?:/|$)", re.I)
# Pagine usato del portale ufficiale Yamaha: caricano le moto via JavaScript
# con un'API protetta, quindi alert.py non puo' leggerle.
YAMAHA_JS = re.compile(r"yamaha-motor\.eu/concessionari/[^/]+/usato", re.I)
# Vetrine dei dealer ospitate dai portali che alert.py monitora gia'
REDUNDANT = re.compile(r"dealer\.moto\.it|autoscout24\.|subito\.it|insella\.it|dueruote\.it", re.I)
ITEM_QUERY = re.compile(r"[?&](?:product)?id=", re.I)


def haversine(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    x = math.sin(math.radians(c - a) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(x))


def overpass(lat, lon, radius_km):
    q = QUERY.format(r=int(radius_km * 1000), lat=lat, lon=lon)
    for attempt in range(2):
        for url in OVERPASS:
            try:
                print(f"Interrogo {url} ... (puo' richiedere 1-2 minuti)", flush=True)
                r = requests.post(url, data={"data": q}, headers={"User-Agent": "mt07-alert-dealer-finder"},
                                  timeout=200)
                r.raise_for_status()
                return json.loads(r.content.decode("utf-8")).get("elements", [])
            except Exception as ex:  # noqa: BLE001
                print("  errore:", str(ex)[:120], flush=True)
        time.sleep(30)
    sys.exit("Overpass (OpenStreetMap) non raggiungibile: riprova tra qualche minuto.")


def fix_url(u: str) -> str:
    u = (u or "").strip().split(";")[0].strip()
    if u and not u.startswith("http"):
        u = "https://" + u.lstrip("/")
    return u


def score_link(text: str, href: str) -> int:
    s = 0
    hay = f"{text} {href}"
    if BAD.search(hay):
        return 0
    for rx, pts in SCORES:
        if rx.search(hay):
            s += pts
    return s


def analyse(site: dict) -> dict:
    """Trova la pagina usato del sito e controlla se c'e' una MT-07."""
    out = {"used_page": "", "mt07_now": False, "yamaha_site": False, "note": ""}
    s = requests.Session()
    s.headers["User-Agent"] = UA
    try:
        r = s.get(site["website"], timeout=15)
        r.raise_for_status()
    except Exception as ex:  # noqa: BLE001
        out["note"] = f"sito non raggiungibile ({type(ex).__name__})"
        return out
    soup = BeautifulSoup(r.text, "html.parser")
    home_text = soup.get_text(" ", strip=True)
    out["yamaha_site"] = len(re.findall(r"yamaha", home_text, re.I)) >= 3
    base_dom = ".".join(urlparse(r.url).netloc.split(".")[-2:])
    cands = {}
    for a in soup.find_all("a", href=True):
        full = urljoin(r.url, a["href"]).split("#")[0]
        if MEDIA.search(full) or ITEM_QUERY.search(full):
            continue
        if YAMAHA_JS.search(full):          # link al microsito ufficiale Yamaha
            cands[full] = max(cands.get(full, 0), 6)
            continue
        if ".".join(urlparse(full).netloc.split(".")[-2:]) != base_dom:
            continue
        sc = score_link(a.get_text(" ", strip=True), full)
        if sc:
            cands[full] = max(cands.get(full, 0), sc)
    if MODEL_RE.search(home_text):
        cands.setdefault(r.url, 1)
    if YAMAHA_JS.search(site["website"]):
        cands.setdefault(site["website"], 6)
    best, best_score = "", -1
    for url, sc in sorted(cands.items(), key=lambda x: -x[1])[:4]:
        if "yamaha-motor.eu" in url.lower():
            out["yamaha_site"] = True
            if YAMAHA_JS.search(url):
                out["yamaha_js_page"] = url
            continue
        if REDUNDANT.search(url):            # vetrina su un portale gia' monitorato
            out["portal_page"] = url
            continue
        try:
            p = s.get(url, timeout=15)
            if p.status_code != 200:
                continue
        except Exception:  # noqa: BLE001
            continue
        txt = BeautifulSoup(p.text, "html.parser").get_text(" ", strip=True)
        mt = bool(MODEL_RE.search(txt))
        bikes = len(re.findall(r"\b(?:yamaha|honda|kawasaki|suzuki|ducati|bmw|ktm|triumph|aprilia)\b", txt, re.I))
        total = sc + (5 if mt else 0) + min(bikes, 10) / 2
        if total > best_score:
            best, best_score, out["mt07_now"] = url, total, mt
    out["used_page"] = best
    if best:
        pass
    elif out.get("yamaha_js_page") or "yamaha-motor.eu" in site["website"].lower():
        out["note"] = (f"usato sul portale ufficiale Yamaha ({out.get('yamaha_js_page') or site['website']}): "
                       "caricato via JavaScript, non leggibile dal bot -> monitoralo con Distill.io se ti interessa")
    elif out.get("portal_page"):
        out["note"] = f"vetrina su portale gia' monitorato ({out['portal_page']}): nessuna azione necessaria"
    else:
        out["note"] = "pagina usato non trovata (forse caricata via JavaScript): controlla a mano"
    out.pop("yamaha_js_page", None)
    out.pop("portal_page", None)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lat", type=float, default=45.4180)
    ap.add_argument("--lon", type=float, default=9.4002)
    ap.add_argument("--radius", type=float, default=250)
    ap.add_argument("--solo-yamaha", action="store_true", help="tieni solo i concessionari Yamaha")
    ap.add_argument("--includi-estero", action="store_true", help="tieni anche Svizzera/Austria")
    args = ap.parse_args()

    rows, seen = [], set()
    for el in overpass(args.lat, args.lon, args.radius):
        t = el.get("tags", {})
        lat = el.get("lat") or (el.get("center") or {}).get("lat")
        lon = el.get("lon") or (el.get("center") or {}).get("lon")
        if lat is None:
            continue
        name = t.get("name") or t.get("brand") or "(senza nome)"
        web = fix_url(t.get("website") or t.get("contact:website") or t.get("url") or "")
        country = (t.get("addr:country") or "").upper()
        if not args.includi_estero and ((country and country != "IT") or FOREIGN_TLD.search(web)):
            continue
        key = (web or name).lower()
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "name": name,
            "city": t.get("addr:city", ""),
            "province": t.get("addr:province", ""),
            "dist_km": round(haversine(args.lat, args.lon, lat, lon)),
            "website": web,
            "yamaha_osm": bool(re.search(r"yamaha", " ".join(map(str, t.values())), re.I)),
            "phone": t.get("phone") or t.get("contact:phone", ""),
        })
    print(f"Trovati {len(rows)} negozi/concessionari moto entro {args.radius:.0f} km "
          f"({sum(1 for r in rows if r['website'])} con sito web). Analizzo i siti...")

    with_site = [r for r in rows if r["website"]]
    with ThreadPoolExecutor(max_workers=10) as pool:
        for r, res in zip(with_site, pool.map(analyse, with_site)):
            r.update(res)
    for r in rows:
        r.setdefault("used_page", "")
        r.setdefault("mt07_now", False)
        r.setdefault("yamaha_site", False)
        r.setdefault("note", "" if r["website"] else "nessun sito in OSM: cerca su Google Maps")
        r["yamaha"] = r.pop("yamaha_osm") or r["yamaha_site"]
        r.pop("yamaha_site", None)

    if args.solo_yamaha:
        rows = [r for r in rows if r["yamaha"]]
    rows.sort(key=lambda r: (not r["mt07_now"], not r["yamaha"], r["dist_km"]))

    with open(os.path.join(ROOT, "concessionari.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["name", "city", "province", "dist_km", "yamaha", "mt07_now",
                                           "website", "used_page", "phone", "note"])
        w.writeheader()
        w.writerows(rows)

    snippet = [{"name": r["name"], "url": r["used_page"],
                "location": f"{r['city']} ({r['province']})".replace(" ()", "").strip(),
                "dist_km": r["dist_km"]}
               for r in rows if r["used_page"]]
    with open(os.path.join(ROOT, "dealers.yaml"), "w", encoding="utf-8") as fh:
        fh.write("# Pagine 'usato/pronta consegna' dei concessionari monitorate da alert.py.\n"
                 "# Generato da tools/trova_concessionari.py: cancella le righe che non ti interessano,\n"
                 "# aggiungine altre a mano con lo stesso formato (name / url / location).\n")
        yaml.safe_dump(snippet, fh, allow_unicode=True, sort_keys=False)

    print(f"\nFatto. concessionari.csv ({len(rows)} righe), dealers.yaml ({len(snippet)} pagine usato).")
    print(f"Con una MT-07 gia' in vetrina: {sum(1 for r in rows if r['mt07_now'])}")


if __name__ == "__main__":
    main()
