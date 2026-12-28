#!/usr/bin/env python3
"""Prova di lettura del radar MeteoSvizzera (dati aperti). Non modifica le pagine del quadro della situazione.

Scrive in prove/radar/:
  rapporto.json    struttura dei file, ritardo di pubblicazione, ora più piovosa degli ultimi 14 giorni, misure delle stazioni
  bacini.geojson   aree parziali dei bacini imbriferi (UFAM, 2 km²) nel Luganese
  *.h5             pochi file originali, per preparare lo strato radar con dati reali
Fonti: MeteoSvizzera (collezione ogd-radar-precip); UFAM, Bacini imbriferi topografici dei corsi d'acqua svizzeri."""
import io
import json
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import h5py
import numpy as np
import requests

OUT = Path(__file__).resolve().parent.parent / "prove" / "radar"
STAC = "https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-radar-precip/items/{:%Y%m%d}-ch"
IDENTIFY = "https://api3.geo.admin.ch/rest/services/api/MapServer/identify"
LIVELLO = "ch.bafu.wasser-teileinzugsgebiete_2"
ADESSO = datetime.now(timezone.utc)
MAX_BYTE = 15_000_000
S = requests.Session()
S.headers["User-Agent"] = "ANSIT-PCi-LuganoCitta (prova radar)"
RAP = {"eseguita": ADESSO.isoformat(timespec="seconds"), "errori": []}

CPC = re.compile(r"^cpc(\d{2})(\d{3})(\d{4})(\d)_00060\.(\w{3})\.h5$", re.I)
RZC = re.compile(r"^rzc(\d{2})(\d{3})(\d{4})(\w{2})\.(\w{3})\.h5$", re.I)


def prendi(url, **k):
    for tentativo in (1, 2, 3):
        try:
            r = S.get(url, timeout=(10, 60), **k)
            r.raise_for_status()
            return r
        except Exception:
            if tentativo == 3:
                raise
            time.sleep(2 * tentativo)


def tempo(m):
    return (datetime.strptime(m.group(1) + m.group(2), "%y%j").replace(tzinfo=timezone.utc)
            + timedelta(hours=int(m.group(3)[:2]), minutes=int(m.group(3)[2:])))


def semplice(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, np.ndarray):
        return [semplice(x) for x in v.tolist()[:50]]
    if isinstance(v, np.generic):
        return semplice(v.item())
    return v if isinstance(v, (int, float, str, bool, type(None))) else str(v)


def struttura(byte):
    out = {}
    with h5py.File(io.BytesIO(byte), "r") as f:
        out["/"] = {"attributi": {k: semplice(v) for k, v in f.attrs.items()}}

        def visita(nome, o):
            v = {"attributi": {k: semplice(x) for k, x in o.attrs.items()}}
            if isinstance(o, h5py.Dataset):
                v.update(forma=list(o.shape), tipo=str(o.dtype))
            out[nome] = v
        f.visititems(visita)
    return out


def campo(byte):
    """Valori fisici del primo campo; NaN dove manca la misura."""
    with h5py.File(io.BytesIO(byte), "r") as f:
        trovati = []
        f.visititems(lambda n, o: trovati.append(n) if isinstance(o, h5py.Dataset) and o.ndim == 2 else None)
        nome = "dataset1/data1/data" if "dataset1/data1/data" in f else trovati[0]
        a = f[nome][()].astype("float64")
        att = {}
        pezzi = nome.split("/")
        for i in range(len(pezzi)):       # dal generale al particolare: vince l'attributo più vicino al dato
            p = "/".join(pezzi[:i] + ["what"])
            if p in f:
                att.update({k: semplice(v) for k, v in f[p].attrs.items()})
    nodata, undetect = att.get("nodata"), att.get("undetect")
    v = a * float(att.get("gain", 1)) + float(att.get("offset", 0))
    if undetect is not None:
        v[a == undetect] = 0
    if nodata is not None:
        v[a == nodata] = np.nan
    return v


def ritaglio(v):
    """Ticino e dintorni, supponendo la griglia nazionale 710 x 640 km (E 2255-2965, N 840-1480, prima riga a nord)."""
    return v[1480 - 1170:1480 - 1070, 2670 - 2255:2745 - 2255] if v.shape == (640, 710) else v


def passo(nome):
    def d(f):
        try:
            t = time.time()
            r = f()
            RAP.setdefault("durate_s", {})[nome] = round(time.time() - t, 1)
            print("ok ", nome, flush=True)
            return r
        except Exception as e:
            RAP["errori"].append(f"{nome}: {type(e).__name__}: {str(e)[:300]}")
            traceback.print_exc()
    return d


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    voci = {"cpc": {}, "rzc": {}}       # {prodotto: {ora: (nome, url, aggiornato, qualità)}}
    salvati = {"byte": 0}

    def salva(nome, byte):
        if salvati["byte"] + len(byte) > MAX_BYTE:
            RAP["errori"].append(f"{nome}: non salvato, limite di spazio")
            return
        (OUT / nome).write_bytes(byte)
        salvati["byte"] += len(byte)
        RAP.setdefault("file_salvati", {})[nome] = len(byte)

    @passo("elenco")
    def _():
        giorni = {}
        for g in range(0, 15):
            try:
                r = prendi(STAC.format(ADESSO - timedelta(days=g)))
            except Exception as e:
                giorni[g] = str(e)[:100]
                continue
            att = r.json().get("assets") or {}
            altri = {}
            for nome, a in att.items():
                nome = a.get("href", nome).rsplit("/", 1)[-1]
                for prod, rx in (("cpc", CPC), ("rzc", RZC)):
                    m = rx.match(nome)
                    if m:
                        q, t = (int(m.group(4)) if prod == "cpc" else 0), tempo(m)
                        # a parità di ora vale la qualità più alta, poi l'aggiornamento più recente
                        if t not in voci[prod] or (q, a.get("updated", "")) >= (voci[prod][t][3], voci[prod][t][2]):
                            voci[prod][t] = (nome, a["href"], a.get("updated", ""), q)
                        break
                k = re.sub(r"\d{9}", "#", nome, count=1)
                altri[k] = altri.get(k, 0) + 1
            giorni[g] = {"byte_elenco": len(r.content), "file": len(att), "forme_dei_nomi": dict(sorted(altri.items(), key=lambda x: -x[1])[:25])}
        RAP["giorni"] = giorni
        RAP["conteggio"] = {p: len(v) for p, v in voci.items()}

    @passo("ultimi")
    def _():
        RAP["ultimi"] = {}
        for prod, v in voci.items():
            ultime = []
            for t in sorted(v)[-13:]:
                agg = datetime.fromisoformat(v[t][2].replace("Z", "+00:00")) if v[t][2] else None
                ultime.append({"nome": v[t][0], "ora": t.isoformat(), "aggiornato": v[t][2],
                               "ritardo_pubblicazione_min": round((agg - t).total_seconds() / 60, 1) if agg else None})
            t = max(v)
            b = prendi(v[t][1]).content
            salva("ultimo_" + v[t][0], b)
            c = campo(b)
            RAP["ultimi"][prod] = {"eta_ultimo_min": round((ADESSO - t).total_seconds() / 60, 1), "ultimi": ultime, "struttura": struttura(b),
                                   "forma": list(c.shape), "massimo": float(np.nanmax(c)), "senza_dato": int(np.isnan(c).sum())}

    @passo("ora_piovosa")
    def _():
        ore = [t for t in sorted(voci["cpc"]) if t.minute == 0]

        def media(t):
            try:
                r = ritaglio(campo(prendi(voci["cpc"][t][1]).content))
                return t, float(np.nanmean(r)), float(np.nanmax(r))
            except Exception:
                return t, -1.0, -1.0
        with ThreadPoolExecutor(8) as ex:
            esiti = list(ex.map(media, ore))
        buoni = sorted((e for e in esiti if e[1] >= 0), key=lambda e: -e[1])
        RAP["pioggia_ticino"] = {"ore_lette": len(buoni), "ore_non_lette": len(esiti) - len(buoni),
                                 "piu_piovose": [{"ora": t.isoformat(), "media_mm": round(a, 2), "massimo_mm": round(b, 1)} for t, a, b in buoni[:12]]}
        t0 = buoni[0][0]
        RAP["ora_scelta"] = t0.isoformat()
        b = prendi(voci["cpc"][t0][1]).content
        salva("pioggia_" + voci["cpc"][t0][0], b)
        for k in range(12, -1, -1):
            t = t0 - timedelta(minutes=5 * k)
            if t in voci["rzc"]:
                salva("pioggia_" + voci["rzc"][t][0], prendi(voci["rzc"][t][1]).content)

    @passo("stazioni")
    def _():
        # misure orarie al suolo attorno all'ora scelta: servono a controllare posizione e orientamento della griglia
        t0 = datetime.fromisoformat(RAP["ora_scelta"])
        out = {}
        for rete, ids in (("smn", "lug otl mag sbo com pio cev roe cim gen bia".split()), ("smn-precip", "cto col blz msg bos fai air".split())):
            for i in ids:
                for tipo in ("recent", "now"):
                    try:
                        righe = prendi(f"https://data.geo.admin.ch/ch.meteoschweiz.ogd-{rete}/{i}/ogd-{rete}_{i}_h_{tipo}.csv").text.splitlines()
                    except Exception:
                        continue
                    testa = righe[0].strip().split(";")
                    if "rre150h0" not in testa:
                        break
                    for riga in righe[1:]:
                        c = riga.strip().split(";")
                        try:
                            t = datetime.strptime(c[1], "%d.%m.%Y %H:%M").replace(tzinfo=timezone.utc)
                        except (ValueError, IndexError):
                            continue
                        if abs((t - t0).total_seconds()) <= 2 * 3600:
                            out.setdefault(i.upper(), {})[t.isoformat()] = c[testa.index("rre150h0")]
        RAP["stazioni_mm_h"] = out

    @passo("bacini")
    def _():
        elementi = {}

        def leggi(e, n, l=4000):
            da = 0
            while True:
                r = prendi(IDENTIFY, params={"geometryType": "esriGeometryEnvelope", "geometry": f"{e},{n},{e + l},{n + l}", "sr": 2056,
                                             "layers": f"all:{LIVELLO}", "tolerance": 0, "returnGeometry": "true", "geometryFormat": "geojson",
                                             "lang": "it", "limit": 50, "offset": da}).json().get("results") or []
                for x in r:
                    elementi[x.get("featureId", x.get("id"))] = {"type": "Feature", "id": x.get("featureId", x.get("id")), "geometry": x.get("geometry"),
                                                                 "properties": x.get("properties") or x.get("attributes") or {}}
                if len(r) < 50 or da > 1000:
                    return
                da += 50
        for e in range(2704000, 2728000, 4000):
            for n in range(1084000, 1116000, 4000):
                leggi(e, n)
        punti = {}
        for nome, (e, n) in {"Cassarate, Pregassona": (2717900, 1097600), "Vedeggio, Agno": (2713300, 1095700), "Scairolo, Barbengo": (2713900, 1090000)}.items():
            r = prendi(IDENTIFY, params={"geometryType": "esriGeometryPoint", "geometry": f"{e},{n}", "sr": 2056, "layers": f"all:{LIVELLO}", "tolerance": 0,
                                         "returnGeometry": "false", "lang": "it"}).json().get("results") or []
            punti[nome] = [{"id": x.get("featureId"), **(x.get("attributes") or x.get("properties") or {})} for x in r]
        RAP["bacini"] = {"aree": len(elementi), "ai_punti_di_misura": punti}

        def arrotonda(c):
            return [arrotonda(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0]), round(c[1])]
        for x in elementi.values():
            if x["geometry"] and x["geometry"].get("coordinates"):
                x["geometry"]["coordinates"] = arrotonda(x["geometry"]["coordinates"])
        (OUT / "bacini.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": list(elementi.values())}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    (OUT / "rapporto.json").write_text(json.dumps(RAP, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: RAP.get(k) for k in ("conteggio", "ora_scelta", "file_salvati", "errori", "durate_s")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
