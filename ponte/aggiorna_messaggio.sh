#!/usr/bin/env bash
# Aggiorna sul server ansit-srv1 il modulo «messaggio in evidenza» alla versione con più messaggi e scadenza obbligatoria.
# Non tocca nginx né la password. Il messaggio eventualmente attivo viene conservato, con scadenza a 24 ore.
# Eseguire come root.
# Uso:  curl -fsSL https://raw.githubusercontent.com/R5-SMR/ansit-pci-lugano/main/ponte/aggiorna_messaggio.sh -o am.sh && sudo bash am.sh
set -euo pipefail
APP=/opt/ansit/messaggio_app.py
DATI=/var/www/html/messaggio.json
NG=/etc/nginx/sites-available/default
echo "== ANSIT – aggiornamento del modulo messaggio in evidenza =="
[ -f "$APP" ] || { echo "ERRORE: non trovo $APP. Eseguire prima installa_messaggio.sh."; exit 1; }
ORA=$(date +%Y%m%d%H%M%S)
NUOVO=$(mktemp)
curl -fsSL https://raw.githubusercontent.com/R5-SMR/ansit-pci-lugano/main/ponte/messaggio_app.py -o "$NUOVO"
grep -q "MASSIMO" "$NUOVO" || { echo "ERRORE: il file scaricato da GitHub è ancora la versione precedente. Caricare prima ponte/messaggio_app.py nel repository (o attendere qualche minuto) e ripetere. Nulla è stato modificato."; rm -f "$NUOVO"; exit 1; }
python3 -m py_compile "$NUOVO" || { echo "ERRORE: il file scaricato non è valido. Nulla è stato modificato."; rm -f "$NUOVO"; exit 1; }
cp "$APP" "$APP.prima.$ORA"
[ -f "$DATI" ] && cp "$DATI" "/opt/ansit/messaggio.json.prima.$ORA"
install -m 755 "$NUOVO" "$APP"; rm -f "$NUOVO"
chown www-data:www-data "$DATI" /var/www/html 2>/dev/null || true
systemctl restart ansit-messaggio.service
sleep 2
STATO=$(systemctl is-active ansit-messaggio.service || true)
if [ "$STATO" != "active" ]; then
  cp "$APP.prima.$ORA" "$APP"; systemctl restart ansit-messaggio.service
  echo "ERRORE: il nuovo modulo non parte; è stata ripristinata la versione precedente."
  exit 1
fi
HOST=$(grep -m1 -o '[0-9-]*\.sslip\.io' "$NG" || true)
CODICE=$(curl -s -o /dev/null -w '%{http_code}' "https://$HOST/messaggio/" || true)
FILE=$(curl -s -o /dev/null -w '%{http_code}' "https://$HOST/messaggio.json" || true)
echo
echo "== Concluso =="
echo "Servizio: $STATO (atteso: active)"
echo "Modulo:   https://$HOST/messaggio/      risposta $CODICE (atteso: 401, cioè chiede la password)"
echo "Dati:     https://$HOST/messaggio.json  risposta $FILE (atteso: 200)"
echo "Copia della versione precedente: $APP.prima.$ORA"
