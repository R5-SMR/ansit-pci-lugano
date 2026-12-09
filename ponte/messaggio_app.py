#!/usr/bin/env python3
"""
Messaggi in evidenza dello stato maggiore – piccolo servizio web sul server ansit-srv1.
Mostra un modulo (protetto da nginx con password condivisa) e scrive /var/www/html/messaggio.json,
che le pagine del cockpit leggono e mostrano in evidenza.
Più messaggi attivi contemporaneamente (al massimo MASSIMO), ciascuno con scadenza obbligatoria:
un messaggio scaduto non viene più pubblicato. Ogni operazione è annotata nel giornale dell'archivio
(vedi archivio_app.py). Nessuna dipendenza oltre Python 3.

Formato del file:
  {"aggiornato": ..., "aggiornato_locale": ..., "messaggi": [{"id", "testo", "autore", "livello",
   "aggiornato", "aggiornato_locale", "scade", "scade_locale"}, ...],
   "testo": ..., "autore": ..., "livello": ...}
I campi "testo", "autore" e "livello" al primo livello ripetono il messaggio più rilevante: servono alle
pagine rimaste aperte con la versione precedente, che conosce un solo messaggio.
"""
import fcntl, json, html, os, secrets, threading, time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

FILE = os.environ.get("ANSIT_MESSAGGIO_FILE", "/var/www/html/messaggio.json")
PORTA = int(os.environ.get("ANSIT_MESSAGGIO_PORTA", "8081"))
TZ = ZoneInfo("Europe/Zurich")
MASSIMO = 4                 # messaggi attivi al massimo
DURATA_PREDEFINITA = 24     # ore
DURATA_MASSIMA = 30         # giorni
LIVELLI = {"urgente": "Urgente", "attenzione": "Attenzione", "info": "Informazione"}   # in ordine di rilevanza
GIORNI = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]

PAGINA = """<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ANSIT – Messaggi in evidenza</title>
<style>
body{font:16px/1.4 -apple-system,Segoe UI,Roboto,sans-serif;max-width:680px;margin:0 auto;padding:12px;color:#1b1f1d;background:#f3f4f2}
h1{font-size:1.25em;margin:.4em 0 .2em}h2{font-size:1.05em;margin:1.4em 0 .4em}
label{display:block;margin:.8em 0 .25em;font-weight:600}
input,textarea,button,select{font:inherit}
input[type=text],input[type=datetime-local],textarea,select{width:100%;padding:.55em;border:1px solid #bbb;border-radius:6px;box-sizing:border-box;background:#fff}
textarea{height:6em}
button,a.btn{display:inline-block;padding:.6em 1em;border-radius:6px;border:0;background:#1b1f1d;color:#fff;cursor:pointer;min-height:44px;box-sizing:border-box;text-decoration:none}
button.sec,a.btn.sec{background:#e6e8e5;color:#1b1f1d}button.rosso{background:#b3261e}
.rapidi{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}.rapidi button{flex:1;min-width:64px;padding:.4em .3em}
.avviso{background:#fff3c4;border-left:5px solid #f08a1f;padding:.6em 1em;margin:.8em 0;border-radius:4px}
.ok{background:#e3f1e7;border-left:5px solid #2e7d4f;padding:.6em 1em;margin:.8em 0;border-radius:4px}
.msg{background:#fff;border:1px solid #d6d9d4;border-left:6px solid #8a918c;border-radius:6px;padding:.6em .8em;margin:.5em 0}
.msg.attenzione{border-left-color:#f08a1f;background:#fff9e3}.msg.urgente{border-left-color:#b3261e;background:#fdecea}
.msg.sel{outline:3px solid #1565c0}
.msg b{display:block;white-space:pre-wrap;overflow-wrap:anywhere}.msg small{display:block}
.msg .azioni{display:flex;gap:6px;flex-wrap:wrap;margin-top:.5em}.msg form{margin:0}
.etichetta{display:inline-block;font-size:.75em;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#5c645f}
.msg.urgente .etichetta{color:#b3261e}.msg.attenzione .etichetta{color:#a65a00}
small{color:#5c645f}
</style></head><body>
<h1>Quadro della situazione – messaggi in evidenza</h1>
<p><small>Compaiono in cima alle pagine «Regione Lugano Città», «Ticino» e «Picchetto» entro un minuto, i più rilevanti per primi, e spariscono da soli alla scadenza. Al massimo %MASSIMO% messaggi attivi.</small></p>
%ESITO%
<h2>Messaggi attivi (%NUMERO% di %MASSIMO%)</h2>
%ELENCO%
<h2 id="modulo">%TITOLO%</h2>
%PIENO%
<form method="post" action="./" id="f">
<input type="hidden" name="gettone" value="%GETTONE%"><input type="hidden" name="azione" value="%AZIONE%"><input type="hidden" name="id" value="%ID%">
<label for="testo">Messaggio</label>
<textarea id="testo" name="testo" maxlength="600" required placeholder="Es.: CP 51 in esercizio, posto comando a Cadro, prossimo rapporto 16:00.">%TESTO%</textarea>
<label for="autore">Firma (funzione o nome)</label>
<input type="text" id="autore" name="autore" maxlength="60" required value="%AUTORE%" placeholder="Es.: C SM">
<label for="livello">Rilevanza</label>
<select id="livello" name="livello">%OPZIONI%</select>
<label for="scade">Valido fino a (obbligatorio)</label>
<input type="datetime-local" id="scade" name="scade" required min="%ADESSO%" max="%MAX%" value="%SCADE%">
<div class="rapidi"><button type="button" class="sec" data-ore="2">2 ore</button><button type="button" class="sec" data-ore="6">6 ore</button><button type="button" class="sec" data-ore="12">12 ore</button><button type="button" class="sec" data-ore="24">24 ore</button><button type="button" class="sec" data-ore="72">3 giorni</button><button type="button" class="sec" data-ore="168">7 giorni</button></div>
<p><button type="submit" %DISATTIVO%>%PULSANTE%</button> %ANNULLA%</p>
</form>
<p><small>Aggiornato %ORA%. Utenza condivisa: ogni modifica vale per tutti. Ogni operazione resta nell'<a href="../archivio/">archivio</a> per 12 mesi.</small></p>
<script>
(function(){
  var due = function(n){ return (n < 10 ? "0" : "") + n; };
  document.querySelectorAll("button[data-ore]").forEach(function(b){ b.addEventListener("click", function(){
    var d = new Date("%ADESSO%:00"); d.setHours(d.getHours() + parseInt(b.dataset.ore, 10));
    document.getElementById("scade").value = d.getFullYear() + "-" + due(d.getMonth() + 1) + "-" + due(d.getDate()) + "T" + due(d.getHours()) + ":" + due(d.getMinutes());
  }); });
  document.querySelectorAll("form[data-conferma]").forEach(function(f){ f.addEventListener("submit", function(e){ if (!window.confirm(f.dataset.conferma)) e.preventDefault(); }); });
  if (location.search.indexOf("modifica=") >= 0) document.getElementById("modulo").scrollIntoView();
})();
</script>
</body></html>"""

TIPO = "messaggio"
GIORNALE = os.environ.get("ANSIT_GIORNALE", "/var/lib/ansit/giornale.jsonl")   # archivio, fuori dalla cartella pubblica


def registra(evento, dati, t=None, **altro):
    """Annota l'operazione nel giornale dell'archivio (una riga per evento, mai sovrascritta).
    Un errore qui non deve mai impedire la pubblicazione."""
    try:
        riga = json.dumps({"t": t or datetime.now(TZ).isoformat(timespec="seconds"), "tipo": TIPO, "evento": evento,
                           "id": dati.get("id"), "dati": dati, **altro}, ensure_ascii=False)
        with open(GIORNALE + ".lock", "a") as blocco:
            fcntl.flock(blocco, fcntl.LOCK_EX)
            with open(GIORNALE, "a", encoding="utf-8") as f:
                f.write(riga + "\n")
    except Exception:
        pass


def riprendi(attivi, quando):
    """All'avvio: mette nel giornale ciò che è attivo e non vi compare ancora (elementi precedenti all'archivio)."""
    try:
        noti = set()
        if os.path.exists(GIORNALE):
            for riga in open(GIORNALE, encoding="utf-8"):
                try:
                    v = json.loads(riga)
                except ValueError:
                    continue
                if v.get("tipo") == TIPO:
                    noti.add(v.get("id"))
        for x in attivi:
            if x.get("id") and x["id"] not in noti:
                registra("pubblicato", x, t=x.get(quando) or None, ripreso=True)
    except Exception:
        pass


GETTONE = secrets.token_hex(16)   # impedisce che un'altra pagina invii il modulo all'insaputa dell'utente
BLOCCO = threading.Lock()         # il modulo e la pulizia periodica non scrivono insieme
ESITI = {}                        # esito dell'ultima operazione, mostrato una volta dopo il reindirizzamento


def adesso():
    return datetime.now(TZ)


def locale(t):
    """Data e ora leggibili: «gio 10.12. 11:41»."""
    return GIORNI[t.weekday()] + t.strftime(" %d.%m. %H:%M")


def istante(testo):
    """Istante da testo ISO; None se non valido."""
    try:
        t = datetime.fromisoformat(str(testo))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=TZ)


def _grezzi():
    """Tutti i messaggi presenti nel file, anche scaduti; accetta il formato precedente (un solo messaggio)."""
    try:
        d = json.load(open(FILE, encoding="utf-8"))
    except Exception:
        return [], False
    if not isinstance(d, dict):
        return [], False
    if isinstance(d.get("messaggi"), list):
        return [m for m in d["messaggi"] if isinstance(m, dict)], False
    if d.get("testo"):   # formato precedente: diventa un messaggio con la scadenza predefinita
        t = adesso()
        fine = t + timedelta(hours=DURATA_PREDEFINITA)
        return [{"id": secrets.token_hex(4), "testo": str(d["testo"])[:600], "autore": str(d.get("autore", ""))[:60],
                 "livello": d.get("livello") if d.get("livello") in LIVELLI else "info",
                 "aggiornato": d.get("aggiornato") or t.isoformat(timespec="seconds"),
                 "aggiornato_locale": d.get("aggiornato_locale") or t.strftime("%d.%m.%Y %H:%M"),
                 "scade": fine.isoformat(timespec="seconds"), "scade_locale": locale(fine)}], True
    return [], False


def attivi(messaggi):
    t = adesso()
    buoni = [m for m in messaggi if m.get("testo") and (istante(m.get("scade")) or t) > t]
    ordine = list(LIVELLI)
    # i più rilevanti per primi, a pari rilevanza il più recente
    buoni.sort(key=lambda m: m.get("aggiornato", ""), reverse=True)
    buoni.sort(key=lambda m: ordine.index(m["livello"]) if m.get("livello") in ordine else len(ordine))
    return buoni


def leggi():
    """Messaggi non scaduti, in ordine di pubblicazione."""
    return attivi(_grezzi()[0])


def scrivi(messaggi):
    messaggi = attivi(messaggi)
    t = adesso()
    primo = messaggi[0] if messaggi else {}
    d = {"aggiornato": t.isoformat(timespec="seconds"),
         "aggiornato_locale": primo.get("aggiornato_locale") or t.strftime("%d.%m.%Y %H:%M"),
         "messaggi": messaggi,
         "testo": primo.get("testo", ""), "autore": primo.get("autore", ""), "livello": primo.get("livello", "info")}
    tmp = FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, FILE)


def pulisci():
    """Toglie dal file i messaggi scaduti e converte il formato precedente."""
    with BLOCCO:
        grezzi, vecchio = _grezzi()
        if vecchio or len(attivi(grezzi)) != len(grezzi):
            scrivi(grezzi)


def pulizia_periodica():
    while True:
        time.sleep(30)
        try:
            pulisci()
        except Exception:
            pass


def scadenza_valida(testo):
    """Scadenza (ora locale del modulo) nel futuro ed entro DURATA_MASSIMA giorni; None se non valida."""
    try:
        t = datetime.fromisoformat(testo).replace(tzinfo=TZ)
    except (TypeError, ValueError):
        return None
    return t if adesso() < t <= adesso() + timedelta(days=DURATA_MASSIMA, minutes=5) else None


def campi(dati):
    """Campi del modulo controllati; restituisce (campi, errore)."""
    testo = dati.get("testo", [""])[0].strip()[:600]
    autore = " ".join(dati.get("autore", [""])[0].split())[:60]
    livello = dati.get("livello", ["info"])[0]
    fine = scadenza_valida(dati.get("scade", [""])[0])
    if not testo:
        return None, "manca il testo."
    if not autore:
        return None, "manca la firma."
    if fine is None:
        return None, f"la scadenza è obbligatoria e deve stare tra adesso e {DURATA_MASSIMA} giorni."
    t = adesso()
    return {"testo": testo, "autore": autore, "livello": livello if livello in LIVELLI else "info",
            "aggiornato": t.isoformat(timespec="seconds"), "aggiornato_locale": t.strftime("%d.%m.%Y %H:%M"),
            "scade": fine.isoformat(timespec="seconds"), "scade_locale": locale(fine)}, None


def applica(dati):
    """Esegue l'azione richiesta dal modulo; restituisce (classe, messaggio)."""
    azione = dati.get("azione", [""])[0]
    with BLOCCO:
        messaggi = leggi()
        if azione == "aggiungi":
            nuovo, errore = campi(dati)
            if errore:
                return "avviso", "Messaggio non salvato: " + errore
            if len(messaggi) >= MASSIMO:
                return "avviso", f"Messaggio non salvato: ci sono già {MASSIMO} messaggi attivi, rimuoverne uno."
            nuovo["id"] = secrets.token_hex(4)
            scrivi(messaggi + [nuovo])
            registra("pubblicato", nuovo)
            return "ok", f"Messaggio salvato, valido fino a {nuovo['scade_locale']}."
        ident = dati.get("id", [""])[0]
        trovato = next((m for m in messaggi if m.get("id") == ident), None)
        if trovato is None:
            return "avviso", "Messaggio non trovato: forse è scaduto o è già stato rimosso da un altro utente."
        if azione == "elimina":
            scrivi([m for m in messaggi if m.get("id") != ident])
            registra("rimosso", trovato)
            return "ok", "Messaggio rimosso."
        if azione == "modifica":
            nuovo, errore = campi(dati)
            if errore:
                return "avviso", "Modifica non salvata: " + errore
            trovato.update(nuovo)
            scrivi(messaggi)
            registra("modificato", trovato)
            return "ok", f"Messaggio aggiornato, valido fino a {nuovo['scade_locale']}."
    return "avviso", "Richiesta non riconosciuta."


def pagina(esito="", modifica=""):
    messaggi = leggi()
    e = lambda x: html.escape(str(x)).replace("%", "&#37;")   # il testo degli utenti non può contenere segnaposto
    t = adesso()
    in_modifica = next((m for m in messaggi if m.get("id") == modifica), None) if modifica else None
    if modifica and in_modifica is None:
        esito += '<div class="avviso">Il messaggio da modificare non c\'è più: forse è scaduto o è stato rimosso.</div>'
    righe = []
    for m in messaggi:
        liv = m.get("livello") if m.get("livello") in LIVELLI else "info"
        sel = " sel" if in_modifica is m else ""
        righe.append(
            f'<div class="msg {liv}{sel}"><span class="etichetta">{e(LIVELLI[liv])}</span><b>{e(m["testo"])}</b>'
            f'<small>{e(m.get("autore", ""))} · {e(m.get("aggiornato_locale", ""))} · valido fino a <b style="display:inline">{e(m.get("scade_locale", ""))}</b></small>'
            f'<div class="azioni"><a class="btn sec" href="./?modifica={e(m["id"])}">Modifica</a>'
            f'<form method="post" action="./" data-conferma="Rimuovere questo messaggio dal quadro della situazione?"><input type="hidden" name="gettone" value="{GETTONE}">'
            f'<input type="hidden" name="azione" value="elimina"><input type="hidden" name="id" value="{e(m["id"])}"><button type="submit" class="rosso">Rimuovi</button></form></div></div>')
    pieno = not in_modifica and len(messaggi) >= MASSIMO
    liv_sel = in_modifica.get("livello", "info") if in_modifica else "info"
    fine = istante(in_modifica.get("scade")) if in_modifica else None
    fine = (fine or t + timedelta(hours=DURATA_PREDEFINITA)).astimezone(TZ)
    opzioni = "".join(f'<option value="{k}"{" selected" if k == liv_sel else ""}>{v}</option>' for k, v in reversed(list(LIVELLI.items())))
    return (PAGINA.replace("%ESITO%", esito).replace("%GETTONE%", GETTONE)
            .replace("%NUMERO%", str(len(messaggi))).replace("%MASSIMO%", str(MASSIMO))
            .replace("%ELENCO%", "".join(righe) or "<p><small>Nessun messaggio attivo.</small></p>")
            .replace("%TITOLO%", "Modifica del messaggio" if in_modifica else "Nuovo messaggio")
            .replace("%PIENO%", f'<div class="avviso">Sono già attivi {MASSIMO} messaggi: per aggiungerne uno occorre prima rimuoverne o modificarne uno.</div>' if pieno else "")
            .replace("%AZIONE%", "modifica" if in_modifica else "aggiungi").replace("%ID%", e(in_modifica["id"]) if in_modifica else "")
            .replace("%OPZIONI%", opzioni)
            .replace("%ADESSO%", t.strftime("%Y-%m-%dT%H:%M")).replace("%MAX%", (t + timedelta(days=DURATA_MASSIMA)).strftime("%Y-%m-%dT%H:%M"))
            .replace("%SCADE%", fine.strftime("%Y-%m-%dT%H:%M"))
            .replace("%DISATTIVO%", "disabled" if pieno else "")
            .replace("%PULSANTE%", "Salva le modifiche" if in_modifica else "Pubblica il messaggio")
            .replace("%ANNULLA%", '<a class="btn sec" href="./">Annulla</a>' if in_modifica else "")
            .replace("%ORA%", t.strftime("%d.%m.%Y %H:%M"))
            .replace("%TESTO%", e(in_modifica["testo"]) if in_modifica else "")
            .replace("%AUTORE%", e(in_modifica.get("autore", "")) if in_modifica else ""))


class H(BaseHTTPRequestHandler):
    def _rispondi(self, codice, corpo):
        b = corpo.encode("utf-8")
        self.send_response(codice); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        esito = ESITI.pop(q.get("e", [""])[0], "")
        self._rispondi(200, pagina(esito, q.get("modifica", [""])[0]))

    def do_POST(self):
        n = min(int(self.headers.get("Content-Length", 0) or 0), 20000)
        dati = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        if dati.get("gettone", [""])[0] != GETTONE:
            # pagina rimasta aperta da prima di un riavvio del servizio, oppure invio da un'altra origine
            self._rispondi(200, pagina('<div class="avviso">La pagina era scaduta: è stata ricaricata, ripetere l\'operazione.</div>'))
            return
        try:
            classe, testo = applica(dati)
        except Exception as ex:
            classe, testo = "avviso", "Operazione non riuscita: " + str(ex)[:120]
        # reindirizzamento: ricaricando la pagina il messaggio non viene inviato una seconda volta
        chiave = secrets.token_hex(6)
        if len(ESITI) > 50:
            ESITI.clear()
        ESITI[chiave] = f'<div class="{classe}">{html.escape(testo).replace("%", "&#37;")}</div>'
        self.send_response(303); self.send_header("Location", "./?e=" + chiave); self.send_header("Content-Length", "0"); self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    try:
        pulisci()
    except Exception:
        pass
    riprendi(leggi(), "aggiornato")
    threading.Thread(target=pulizia_periodica, daemon=True).start()
    HTTPServer(("127.0.0.1", PORTA), H).serve_forever()
