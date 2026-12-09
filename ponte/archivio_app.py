#!/usr/bin/env python3
"""
Archivio dei messaggi in evidenza e delle piazze di lavoro – piccolo servizio web sul server ansit-srv1.
Legge il giornale /var/lib/ansit/giornale.jsonl, nel quale i moduli «messaggio» e «piazze di lavoro» annotano
ogni operazione (pubblicazione, modifica, proroga, rimozione), e lo presenta per periodo, con esportazione CSV.
Sola consultazione, protetta da nginx con la password condivisa; il giornale non sta nella cartella pubblica.
Gli eventi più vecchi di CONSERVAZIONE giorni vengono cancellati. Nessuna dipendenza oltre Python 3.
"""
import csv, fcntl, html, io, json, os, threading, time
from datetime import datetime, date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse, urlencode
from zoneinfo import ZoneInfo

GIORNALE = os.environ.get("ANSIT_GIORNALE", "/var/lib/ansit/giornale.jsonl")
PORTA = int(os.environ.get("ANSIT_ARCHIVIO_PORTA", "8083"))
TZ = ZoneInfo("Europe/Zurich")
CONSERVAZIONE = 365               # giorni
PERIODO_PREDEFINITO = 30          # giorni mostrati all'apertura
GIORNI = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
LIVELLI = {"urgente": "Urgente", "attenzione": "Attenzione", "info": "Informazione"}
EVENTI = {"pubblicato": "pubblicazione", "modificato": "modifica", "prorogato": "cambio della data di fine", "rimosso": "rimozione"}

PAGINA = """<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ANSIT – Archivio</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css" crossorigin="">
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js" crossorigin=""></script>
<style>
body{font:16px/1.4 -apple-system,Segoe UI,Roboto,sans-serif;max-width:860px;margin:0 auto;padding:12px;color:#1b1f1d;background:#f3f4f2}
h1{font-size:1.25em;margin:.4em 0 .2em}h2{font-size:1.05em;margin:1.4em 0 .4em}
label{display:block;margin:0 0 .25em;font-weight:600;font-size:.9em}
input,button,select{font:inherit}
input[type=text],input[type=date],select{width:100%;padding:.5em;border:1px solid #bbb;border-radius:6px;box-sizing:border-box;background:#fff}
button,a.btn{display:inline-block;padding:.55em 1em;border-radius:6px;border:0;background:#1b1f1d;color:#fff;cursor:pointer;min-height:42px;box-sizing:border-box;text-decoration:none}
a.btn.sec{background:#e6e8e5;color:#1b1f1d}
form.filtri{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;align-items:end;background:#fff;border:1px solid #d6d9d4;border-radius:6px;padding:10px}
form.filtri .largo{grid-column:span 2}
.azioni{display:flex;gap:8px;flex-wrap:wrap;margin:.8em 0}
#mappa{height:340px;border:1px solid #bbb;border-radius:6px;background:#fff}
.voce{background:#fff;border:1px solid #d6d9d4;border-left:6px solid #8a918c;border-radius:6px;padding:.55em .8em;margin:.5em 0}
.voce.attenzione{border-left-color:#f08a1f}.voce.urgente{border-left-color:#b3261e}.voce.cantiere{border-left-color:#1565c0}
.voce b.t{display:block;white-space:pre-wrap;overflow-wrap:anywhere}
.voce small{display:block;color:#5c645f}
.etichetta{display:inline-block;font-size:.75em;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#5c645f;margin-right:.6em}
.esito{display:inline-block;font-size:.75em;font-weight:700;border-radius:10px;padding:.05em .6em;background:#e6e8e5;color:#1b1f1d}
.esito.attivo{background:#e3f1e7;color:#1e5c38}.esito.rimosso{background:#fdecea;color:#8c1d18}
details{margin-top:.3em}summary{cursor:pointer;color:#5c645f;font-size:.85em}
details ul{margin:.3em 0 0;padding-left:1.2em;font-size:.9em}details li{overflow-wrap:anywhere}
.pin{background:#1565c0;color:#fff;border:2px solid #fff;border-radius:50%;width:24px;height:24px;line-height:20px;text-align:center;font-weight:700;font-size:12px;box-shadow:0 1px 4px rgba(0,0,0,.5)}
.pin.chiuso{background:#8a918c}
small{color:#5c645f}
@media (max-width:640px){form.filtri{grid-template-columns:1fr 1fr}}
@media print{form.filtri,.azioni,#mappa{display:none}body{background:#fff;max-width:none}}
</style></head><body>
<h1>Quadro della situazione – archivio</h1>
<p><small>Messaggi in evidenza e piazze di lavoro pubblicati nel quadro della situazione, con ogni modifica. Sola consultazione; conservazione %CONSERVAZIONE%. Documento interno: può contenere nomi di militi.</small></p>
<form class="filtri" method="get" action="./">
<div><label for="dal">Dal</label><input type="date" id="dal" name="dal" value="%DAL%" required></div>
<div><label for="al">Al (compreso)</label><input type="date" id="al" name="al" value="%AL%" required></div>
<div><label for="tipo">Che cosa</label><select id="tipo" name="tipo">%TIPI%</select></div>
<div><button type="submit" style="width:100%">Mostra</button></div>
<div class="largo"><label for="q">Testo cercato (facoltativo)</label><input type="text" id="q" name="q" value="%Q%" maxlength="60" placeholder="Es.: cp 51, Cadro, neve"></div>
</form>
<div class="azioni"><a class="btn sec" href="./?%CSV%">Esporta in CSV (Excel)</a><a class="btn sec" href="./?%OGGI%">Oggi</a><a class="btn sec" href="./?%SETTE%">Ultimi 7 giorni</a><a class="btn sec" href="./?%TUTTO%">Tutti i 12 mesi</a><a class="btn sec" href="../messaggio/">Messaggi</a><a class="btn sec" href="../cantieri/">Piazze di lavoro</a></div>
%CORPO%
<p><small>Situazione al %ORA%. Un elemento compare se è stato pubblicato anche solo per una parte del periodo scelto.</small></p>
<script>
(function(){
  var punti = %PUNTI%, el = document.getElementById("mappa");
  if (!el || !punti.length || !window.L) return;
  var m = L.map("mappa", {scrollWheelZoom: false}).setView([46.005, 8.95], 12);
  L.tileLayer("https://wmts.geo.admin.ch/1.0.0/ch.swisstopo.pixelkarte-grau/default/current/3857/{z}/{x}/{y}.jpeg", {attribution: "© swisstopo", maxZoom: 19, minZoom: 9}).addTo(m);
  var pulito = function(s){ return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); };
  punti.forEach(function(p){
    L.marker([p.lat, p.lon], {icon: L.divIcon({className: "", html: '<div class="pin ' + (p.attivo ? "" : "chiuso") + '">L</div>', iconSize: [24, 24], iconAnchor: [12, 12]})})
      .bindTooltip("<b>" + pulito(p.nome) + "</b><br>" + pulito(p.periodo)).addTo(m);
  });
  m.fitBounds(L.latLngBounds(punti.map(function(p){ return [p.lat, p.lon]; })).pad(.3), {maxZoom: 15});
})();
</script>
</body></html>"""


def adesso():
    return datetime.now(TZ)


def istante(testo):
    try:
        t = datetime.fromisoformat(str(testo))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=TZ)).astimezone(TZ)


def giorno(testo, predefinito):
    try:
        return date.fromisoformat(testo)
    except (TypeError, ValueError):
        return predefinito


def locale(t, anno=False):
    """«mer 09.12. 11:41», con l'anno quando serve."""
    return GIORNI[t.weekday()] + t.strftime(" %d.%m.%Y %H:%M" if anno else " %d.%m. %H:%M")


def eventi():
    """Tutte le righe valide del giornale, in ordine di tempo."""
    righe = []
    try:
        with open(GIORNALE, encoding="utf-8") as f:
            for riga in f:
                try:
                    v = json.loads(riga)
                except ValueError:
                    continue
                if isinstance(v, dict) and isinstance(v.get("dati"), dict) and v.get("id") and istante(v.get("t")):
                    righe.append(v)
    except OSError:
        pass
    righe.sort(key=lambda v: istante(v["t"]))
    return righe


def voci():
    """Un elemento per ogni messaggio o piazza di lavoro, ricostruito dai suoi eventi."""
    gruppi = {}
    for v in eventi():
        gruppi.setdefault((v.get("tipo"), v["id"]), []).append(v)
    ora = adesso()
    esito = []
    for (tipo, ident), ev in gruppi.items():
        if tipo not in ("messaggio", "cantiere"):
            continue
        dati = ev[-1]["dati"]
        inizio = istante(ev[0]["t"])
        if tipo == "messaggio":
            scadenza = istante(dati.get("scade"))
        else:   # la data di fine è compresa: vale fino alle 23:59 di quel giorno
            try:
                g = date.fromisoformat(str(dati.get("fino")))
                scadenza = datetime(g.year, g.month, g.day, 23, 59, tzinfo=TZ)
            except ValueError:
                scadenza = None
        rimosso = next((istante(e["t"]) for e in ev if e.get("evento") == "rimosso"), None)
        scadenza = scadenza or rimosso or inizio
        if rimosso and rimosso < scadenza:
            stato, fine = "rimosso", rimosso
        elif scadenza <= ora:
            stato, fine = "scaduto", scadenza
        else:
            stato, fine = "attivo", scadenza
        esito.append({"tipo": tipo, "id": ident, "dati": dati, "eventi": ev, "inizio": inizio, "fine": fine, "stato": stato,
                      "ripreso": bool(ev[0].get("ripreso"))})
    esito.sort(key=lambda x: x["inizio"], reverse=True)
    return esito


def scelta(q):
    """Filtri della richiesta, con valori predefiniti e limiti."""
    oggi = adesso().date()
    dal = giorno(q.get("dal", [""])[0], oggi - timedelta(days=PERIODO_PREDEFINITO))
    al = giorno(q.get("al", [""])[0], oggi)
    if al < dal:
        dal, al = al, dal
    tipo = q.get("tipo", ["tutti"])[0]
    return dal, al, tipo if tipo in ("tutti", "messaggio", "cantiere") else "tutti", " ".join(q.get("q", [""])[0].split())[:60]


def filtra(dal, al, tipo, testo):
    da = datetime(dal.year, dal.month, dal.day, tzinfo=TZ)
    a = datetime(al.year, al.month, al.day, tzinfo=TZ) + timedelta(days=1)
    t = testo.casefold()
    scelte = []
    for x in voci():
        if tipo != "tutti" and x["tipo"] != tipo:
            continue
        if not (x["inizio"] < a and x["fine"] >= da):
            continue
        if t and t not in " ".join(str(e["dati"].get(k, "")) for e in x["eventi"] for k in ("testo", "autore", "nome", "nota")).casefold():
            continue
        scelte.append(x)
    return scelte


def periodo(x):
    if x["stato"] == "attivo":
        return f"dal {locale(x['inizio'])} · in corso, fino a {locale(x['fine'])}"
    verbo = "rimosso" if x["stato"] == "rimosso" else "scaduto"
    return f"dal {locale(x['inizio'])} al {locale(x['fine'])} ({verbo})"


def storia(x, e):
    """Elenco delle operazioni, mostrato solo se ce n'è più d'una."""
    if len(x["eventi"]) < 2:
        return ""
    righe = []
    for v in x["eventi"]:
        d = v["dati"]
        if v.get("evento") == "rimosso":
            dettaglio = ""
        elif x["tipo"] == "messaggio":
            dettaglio = f': «{e(d.get("testo", ""))}» ({e(LIVELLI.get(d.get("livello"), ""))}, {e(d.get("autore", ""))}, fino a {e(d.get("scade_locale", ""))})'
        else:
            dettaglio = f': fino al {e(d.get("fino", ""))} compreso'
        righe.append(f'<li>{e(locale(istante(v["t"])))} – {e(EVENTI.get(v.get("evento"), str(v.get("evento"))))}{dettaglio}</li>')
    return f'<details><summary>{len(x["eventi"])} operazioni</summary><ul>{"".join(righe)}</ul></details>'


def pagina(q):
    dal, al, tipo, testo = scelta(q)
    scelte = filtra(dal, al, tipo, testo)
    e = lambda s: html.escape(str(s)).replace("%", "&#37;")   # il testo degli utenti non può contenere segnaposto
    messaggi = [x for x in scelte if x["tipo"] == "messaggio"]
    piazze = [x for x in scelte if x["tipo"] == "cantiere"]
    corpo = []
    if tipo in ("tutti", "messaggio"):
        corpo.append(f"<h2>Messaggi in evidenza ({len(messaggi)})</h2>")
        for x in messaggi:
            d = x["dati"]
            liv = d.get("livello") if d.get("livello") in LIVELLI else "info"
            corpo.append(f'<div class="voce {liv}"><span class="etichetta">{e(LIVELLI[liv])}</span><span class="esito {x["stato"]}">{x["stato"]}</span>'
                         f'<b class="t">{e(d.get("testo", ""))}</b><small>{e(d.get("autore", ""))} · {e(periodo(x))}</small>{storia(x, e)}</div>')
        if not messaggi:
            corpo.append("<p><small>Nessun messaggio nel periodo.</small></p>")
    punti = []
    if tipo in ("tutti", "cantiere"):
        corpo.append(f"<h2>Piazze di lavoro ({len(piazze)})</h2>")
        if piazze:
            corpo.append('<div id="mappa"></div>')
        for x in piazze:
            d = x["dati"]
            try:
                lat, lon = float(d.get("lat")), float(d.get("lon"))
                punti.append({"nome": str(d.get("nome", "")), "lat": lat, "lon": lon, "attivo": x["stato"] == "attivo", "periodo": periodo(x)})
                posizione = (f' · <a href="https://map.geo.admin.ch/#/map?lang=it&amp;swisssearch={lat:.5f},{lon:.5f}" '
                             f'target="_blank" rel="noopener">{lat:.5f}, {lon:.5f}</a>')
            except (TypeError, ValueError):
                posizione = ""
            corpo.append(f'<div class="voce cantiere"><span class="etichetta">Piazza di lavoro</span><span class="esito {x["stato"]}">{x["stato"]}</span>'
                         f'<b class="t">{e(d.get("nome", ""))}</b><small>{e(d.get("nota", ""))}</small><small>{e(periodo(x))}{posizione}</small>{storia(x, e)}</div>')
        if not piazze:
            corpo.append("<p><small>Nessuna piazza di lavoro nel periodo.</small></p>")
    oggi = adesso().date()
    base = {"tipo": tipo, "q": testo}
    link = lambda d, a, **altro: html.escape(urlencode({"dal": d.isoformat(), "al": a.isoformat(), **base, **altro}))
    nomi = {"tutti": "Messaggi e piazze di lavoro", "messaggio": "Solo messaggi", "cantiere": "Solo piazze di lavoro"}
    return (PAGINA.replace("%CONSERVAZIONE%", "12 mesi" if CONSERVAZIONE == 365 else f"{CONSERVAZIONE} giorni")
            .replace("%DAL%", dal.isoformat()).replace("%AL%", al.isoformat())
            .replace("%TIPI%", "".join(f'<option value="{k}"{" selected" if k == tipo else ""}>{v}</option>' for k, v in nomi.items()))
            .replace("%CSV%", link(dal, al, formato="csv")).replace("%OGGI%", link(oggi, oggi))
            .replace("%SETTE%", link(oggi - timedelta(days=6), oggi)).replace("%TUTTO%", link(oggi - timedelta(days=CONSERVAZIONE), oggi))
            .replace("%ORA%", adesso().strftime("%d.%m.%Y %H:%M"))
            .replace("%PUNTI%", json.dumps(punti, ensure_ascii=False).replace("</", "<\\/").replace("%", "\\u0025"))
            .replace("%Q%", e(testo)).replace("%CORPO%", "".join(corpo)))


def cella(v):
    """Testo per il CSV: su una riga e mai interpretabile da Excel come formula."""
    s = " ".join(str(v if v is not None else "").split())
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def tabella(q):
    dal, al, tipo, testo = scelta(q)
    f = io.StringIO()
    w = csv.writer(f, delimiter=";", lineterminator="\r\n")
    w.writerow(["Tipo", "Inizio", "Fine", "Esito", "Rilevanza", "Testo / nome", "Firma / nota", "Latitudine", "Longitudine", "Operazioni", "Identificativo"])
    for x in sorted(filtra(dal, al, tipo, testo), key=lambda x: x["inizio"]):
        d = x["dati"]
        m = x["tipo"] == "messaggio"
        w.writerow([cella(v) for v in (
            "Messaggio" if m else "Piazza di lavoro", x["inizio"].strftime("%d.%m.%Y %H:%M"), x["fine"].strftime("%d.%m.%Y %H:%M"),
            "in corso" if x["stato"] == "attivo" else x["stato"], LIVELLI.get(d.get("livello"), "") if m else "",
            d.get("testo") if m else d.get("nome"), d.get("autore") if m else d.get("nota"),
            "" if m else d.get("lat"), "" if m else d.get("lon"), len(x["eventi"]), x["id"])])
    return "﻿" + f.getvalue(), f"ansit_archivio_{dal.isoformat()}_{al.isoformat()}.csv"


def sfoltisci():
    """Toglie dal giornale gli eventi più vecchi del periodo di conservazione."""
    limite = adesso() - timedelta(days=CONSERVAZIONE)
    if not os.path.exists(GIORNALE):
        return
    with open(GIORNALE + ".lock", "a") as blocco:
        fcntl.flock(blocco, fcntl.LOCK_EX)
        tenute, tolte = [], 0
        with open(GIORNALE, encoding="utf-8") as f:
            for riga in f:
                try:
                    t = istante(json.loads(riga).get("t"))
                except ValueError:
                    t = None
                if t and t < limite:
                    tolte += 1
                elif riga.strip():
                    tenute.append(riga if riga.endswith("\n") else riga + "\n")
        if tolte:
            tmp = GIORNALE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(tenute)
            os.replace(tmp, GIORNALE)


def sfoltimento_periodico():
    while True:
        try:
            sfoltisci()
        except Exception:
            pass
        time.sleep(24 * 3600)


class H(BaseHTTPRequestHandler):
    def _rispondi(self, codice, corpo, tipo="text/html; charset=utf-8", nome=None):
        b = corpo.encode("utf-8")
        self.send_response(codice); self.send_header("Content-Type", tipo); self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Robots-Tag", "noindex")
        if nome:
            self.send_header("Content-Disposition", f'attachment; filename="{nome}"')
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        try:
            if q.get("formato", [""])[0] == "csv":
                corpo, nome = tabella(q)
                self._rispondi(200, corpo, "text/csv; charset=utf-8", nome)
            else:
                self._rispondi(200, pagina(q))
        except Exception as ex:
            self._rispondi(500, "<p>Archivio non leggibile: " + html.escape(str(ex)[:160]) + "</p>")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=sfoltimento_periodico, daemon=True).start()
    HTTPServer(("127.0.0.1", PORTA), H).serve_forever()
