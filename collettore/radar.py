"""Radar MeteoSvizzera (dati aperti, collezione ogd-radar-precip) per il quadro della situazione.

- CombiPrecip (CPC): somma di 60 minuti corretta con i pluviometri, nuova ogni 5 minuti -> pioggia media sui bacini;
- PRECIP (RZC): intensità istantanea ogni 5 minuti -> immagini per la carta (archivio/stato/radar_carta.json).

Griglia nazionale: 640 righe x 710 colonne da 1 km, LV95, angolo nord-ovest E 2255000 / N 1480000 (verificata il 28.12.2026
con 17 pluviometri: scarto medio 0,25 mm). Sta in un modulo a parte: se qualcosa non funziona, il resto del ciclo continua."""
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import h5py
import numpy as np

STAC = "https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-radar-precip/items/{:%Y%m%d}-ch"
CPC = re.compile(r"^cpc(\d{5})(\d{4})(\d)_00060\.\w+\.h5$", re.I)
RZC = re.compile(r"^rzc(\d{5})(\d{4})\w{2}\.\w+\.h5$", re.I)
FORMA = (640, 710)
RIGHE, COLONNE = (300, 440), (385, 525)      # ritaglio per la carta: E 2640-2780, N 1040-1180 km
CLASSI = [0.2, 1, 3, 10, 20, 40]             # mm/h, limiti inferiori delle classi 1-6
IMMAGINI = 19                                # 90 minuti a passi di 5
ORE = 24
ETA_MAX = 60                                 # minuti: oltre, il radar è «non disponibile»


def _tempo(m):
    return datetime.strptime(m.group(1) + m.group(2), "%y%j%H%M").replace(tzinfo=timezone.utc)


def _iso(t):
    return t.strftime("%Y-%m-%dT%H:%MZ")


def _da_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)


def campo(byte):
    """Valori in mm o mm/h; NaN dove manca la misura."""
    with h5py.File(io.BytesIO(byte), "r") as f:
        v = f["dataset1/data1/data"][()].astype("float64")
        w = f["dataset1/data1/what"].attrs
        gain, offset, nodata, undetect = (float(w.get(k, d)) for k, d in (("gain", 1), ("offset", 0), ("nodata", np.nan), ("undetect", 0)))
    if v.shape != FORMA:
        raise ValueError(f"griglia inattesa {v.shape}")
    manca, asciutto = np.isnan(v) | (v == nodata), v == undetect
    v = v * gain + offset
    v[asciutto] = 0
    v[manca | ~np.isfinite(v)] = np.nan
    return v


def media_bacini(v, bacini):
    """{nome: [media pesata, massimo]}; None se meno dell'80 % del bacino ha un valore."""
    out = {}
    for b in bacini:
        c = np.array(b["celle"])
        val, peso = v[c[:, 0].astype(int), c[:, 1].astype(int)], c[:, 2]
        ok = ~np.isnan(val)
        if peso[ok].sum() < 0.8 * peso.sum():
            out[b["nome"]] = None
            continue
        interne = ok & (peso >= 0.3)
        out[b["nome"]] = [round(float((val[ok] * peso[ok]).sum() / peso[ok].sum()), 2),
                          round(float(val[interne if interne.any() else ok].max()), 1)]
    return out


def immagine(v):
    """Ritaglio in classi, una cifra per cella (0 = sotto 0,2 mm/h, - = senza dato), da nord a sud e da ovest a est."""
    r = v[RIGHE[0]:RIGHE[1], COLONNE[0]:COLONNE[1]]
    k = np.digitize(np.nan_to_num(r), CLASSI).astype("U1")
    k[np.isnan(r)] = "-"
    return "".join(k.ravel())


def _leggi(p):
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def radar(base, adesso, tz, prendi_json, prendi_byte, log):
    """prendi_json(url) e prendi_byte(url) sono le funzioni di rete del collettore. Restituisce la sintesi per le pagine."""
    bacini = json.loads((base / "config" / "bacini_radar.json").read_text(encoding="utf-8"))["bacini"]
    stato_p, carta_p = base / "archivio" / "stato" / "radar.json", base / "archivio" / "stato" / "radar_carta.json"
    elenchi = {}

    def elenco(giorno):
        """File del giorno (UTC): {'cpc': {ora: url}, 'rzc': {ora: url}}."""
        if giorno not in elenchi:
            e = {"cpc": {}, "rzc": {}}
            qualita = {}
            try:
                att = prendi_json(STAC.format(giorno)).get("assets") or {}
            except Exception as x:
                log(f"Radar: elenco del {giorno:%d.%m.} non letto ({str(x)[:80]})")
                att = {}
            for a in att.values():
                nome = str(a.get("href", "")).rsplit("/", 1)[-1]
                m = CPC.match(nome)
                if m:       # a parità di ora vale il file con la qualità più alta
                    t = _tempo(m)
                    if int(m.group(3)) >= qualita.get(t, -1):
                        qualita[t], e["cpc"][t] = int(m.group(3)), a["href"]
                    continue
                m = RZC.match(nome)
                if m:
                    e["rzc"][_tempo(m)] = a["href"]
            elenchi[giorno] = e
        return elenchi[giorno]

    oggi = adesso.date()

    def url(prod, t):
        return elenco(t.date())[prod].get(t)

    def ultimo(prod):
        for g in (oggi, oggi - timedelta(days=1)):
            v = [t for t in elenco(g)[prod] if t <= adesso + timedelta(minutes=5)]
            if v:
                return max(v)
        return None

    # --- bacini: valori orari a passi di 5 minuti conservati per 25 ore, così le somme non richiedono di riscaricare i file
    t0 = ultimo("cpc")
    if t0 is None:
        raise RuntimeError("nessun file radar trovato")
    firma = [[b["nome"], b["id_ufam"], len(b["celle"])] for b in bacini]
    stato = _leggi(stato_p)
    ore = stato.get("ore") or {} if stato.get("firma") == firma else {}
    servono = [t0 - timedelta(hours=k) for k in range(ORE)] + [t0 - timedelta(minutes=5 * k) for k in range(1, 12)]
    da_leggere = [t for t in dict.fromkeys(servono) if _iso(t) not in ore and url("cpc", t)]

    def leggi_cpc(t):
        try:
            return _iso(t), media_bacini(campo(prendi_byte(url("cpc", t))), bacini)
        except Exception as x:
            log(f"Radar: {_iso(t)} non letto ({str(x)[:80]})")
            return _iso(t), None
    with ThreadPoolExecutor(6) as ex:
        ore.update({k: v for k, v in ex.map(leggi_cpc, da_leggere) if v})
    limite = t0 - timedelta(hours=ORE + 1)
    ore = {k: ore[k] for k in sorted(ore) if _da_iso(k) >= limite}
    stato_p.parent.mkdir(parents=True, exist_ok=True)
    stato_p.write_text('{"firma":' + json.dumps(firma, ensure_ascii=False) + ',"ore":{\n' + ",\n".join(
        json.dumps(k) + ":" + json.dumps(v, ensure_ascii=False, separators=(",", ":")) for k, v in ore.items()) + "\n}}", encoding="utf-8")

    righe = []
    for b in bacini:
        n = b["nome"]
        serie = [(ore.get(_iso(t0 - timedelta(hours=k))) or {}).get(n) for k in range(ORE)]
        def somma(h):
            v = [x[0] for x in serie[:h] if x]
            return round(sum(v), 1) if v else None
        riga = {"nome": n, "area_km2": b["area_km2"], "pioggia_1h": round(serie[0][0], 1) if serie[0] else None, "massimo_1h": serie[0][1] if serie[0] else None}
        for h in (3, 6, 24):
            riga[f"pioggia_{h}h"] = somma(h)
            riga[f"incompleta_{h}h"] = any(x is None for x in serie[:h])
        righe.append(riga)

    # --- immagini per la carta
    vecchie = _leggi(carta_p)
    griglia = {"e0": 2255000 + COLONNE[0] * 1000, "n0": 1480000 - RIGHE[0] * 1000, "passo": 1000,
               "colonne": COLONNE[1] - COLONNE[0], "righe": RIGHE[1] - RIGHE[0], "classi": CLASSI}
    note = {x["ora"]: x["celle"] for x in vecchie.get("immagini") or []} if vecchie.get("griglia") == griglia else {}
    r0 = ultimo("rzc")
    tempi = [r0 - timedelta(minutes=5 * k) for k in range(IMMAGINI - 1, -1, -1)] if r0 else []

    def leggi_rzc(t):
        k = _iso(t)
        if k in note:
            return k, note[k]
        try:
            return k, immagine(campo(prendi_byte(url("rzc", t)))) if url("rzc", t) else None
        except Exception as x:
            log(f"Radar: immagine {k} non letta ({str(x)[:80]})")
            return k, None
    with ThreadPoolExecutor(6) as ex:
        imm = [(k, c) for k, c in ex.map(leggi_rzc, tempi) if c]
    if imm:
        carta_p.write_text('{"fonte":"MeteoSvizzera, radar delle precipitazioni","griglia":' + json.dumps(griglia) + ',"immagini":[\n' + ",\n".join(
            json.dumps({"ora": k, "celle": c}, separators=(",", ":")) for k, c in imm) + "\n]}", encoding="utf-8")

    eta = int((adesso - t0).total_seconds() // 60)
    log(f"Radar: bacini delle {t0.astimezone(tz):%H:%M} ({len(da_leggere)} file letti), {len(imm)} immagini")
    return {"disponibile": eta <= ETA_MAX, "motivo": None if eta <= ETA_MAX else f"ultimo dato di {eta} minuti fa",
            "fonte": "MeteoSvizzera, CombiPrecip (radar e pluviometri)", "ora": _iso(t0), "ora_locale": f"{t0.astimezone(tz):%d.%m. %H:%M}",
            "eta_minuti": eta, "bacini": righe, "carta_ora": imm[-1][0] if imm else None}
