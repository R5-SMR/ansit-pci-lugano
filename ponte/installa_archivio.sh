#!/usr/bin/env bash
# Aggiunge al server ansit-srv1 l'archivio dei messaggi in evidenza e delle piazze di lavoro:
# aggiorna i due moduli (che da ora annotano ogni operazione nel giornale) e installa la pagina di consultazione,
# protetta dalla stessa utenza. Il giornale sta in /var/lib/ansit, fuori dalla cartella pubblica.
# Ciò che è attivo al momento dell'installazione entra nell'archivio; il passato non viene ricostruito.
# Eseguire come root.
# Uso:  curl -fsSL https://raw.githubusercontent.com/R5-SMR/ansit-pci-lugano/main/ponte/installa_archivio.sh -o ia.sh && sudo bash ia.sh
set -euo pipefail
NG=/etc/nginx/sites-available/default
RAW=https://raw.githubusercontent.com/R5-SMR/ansit-pci-lugano/main/ponte
ORA=$(date +%Y%m%d%H%M%S)
echo "== ANSIT – archivio di messaggi e piazze di lavoro =="
[ -f /etc/nginx/.htpasswd ] || { echo "ERRORE: manca /etc/nginx/.htpasswd. Eseguire prima installa_messaggio.sh."; exit 1; }
grep -q "location /messaggio/" "$NG" || { echo "ERRORE: nella configurazione di nginx non trovo il modulo del messaggio. Nulla è stato modificato."; exit 1; }
for f in messaggio_app.py cantieri_app.py; do [ -f "/opt/ansit/$f" ] || { echo "ERRORE: non trovo /opt/ansit/$f. Nulla è stato modificato."; exit 1; }; done

# 1. scarica e controlla tutto prima di toccare qualcosa
TMP=$(mktemp -d)
for f in messaggio_app.py cantieri_app.py archivio_app.py; do
  curl -fsSL "$RAW/$f" -o "$TMP/$f"
  grep -q "giornale.jsonl" "$TMP/$f" || { echo "ERRORE: $f scaricato da GitHub è ancora la versione precedente. Caricare prima i file nel repository (o attendere qualche minuto) e ripetere. Nulla è stato modificato."; rm -rf "$TMP"; exit 1; }
  python3 -m py_compile "$TMP/$f" || { echo "ERRORE: $f scaricato non è valido. Nulla è stato modificato."; rm -rf "$TMP"; exit 1; }
done

# 2. cartella del giornale: accessibile solo al servizio, mai pubblicata da nginx
install -d -o www-data -g www-data -m 750 /var/lib/ansit

# 3. moduli
for f in messaggio_app.py cantieri_app.py; do cp "/opt/ansit/$f" "/opt/ansit/$f.prima.$ORA"; done
for f in messaggio_app.py cantieri_app.py archivio_app.py; do install -m 755 "$TMP/$f" "/opt/ansit/$f"; done
rm -rf "$TMP"
cat > /etc/systemd/system/ansit-archivio.service <<'SV'
[Unit]
Description=ANSIT archivio di messaggi e piazze di lavoro
After=network.target
[Service]
ExecStart=/usr/bin/python3 /opt/ansit/archivio_app.py
Restart=always
User=www-data
[Install]
WantedBy=multi-user.target
SV
systemctl daemon-reload
systemctl enable ansit-archivio.service >/dev/null 2>&1
systemctl restart ansit-messaggio.service ansit-cantieri.service ansit-archivio.service
sleep 2
for s in ansit-messaggio ansit-cantieri; do
  if [ "$(systemctl is-active $s.service || true)" != "active" ]; then
    for f in messaggio_app.py cantieri_app.py; do cp "/opt/ansit/$f.prima.$ORA" "/opt/ansit/$f"; done
    systemctl restart ansit-messaggio.service ansit-cantieri.service
    echo "ERRORE: $s non parte con la nuova versione; sono stati ripristinati i due moduli precedenti."
    exit 1
  fi
done

# 4. nginx: solo la pagina protetta, nessun accesso diretto al giornale
if grep -q "location /archivio/" "$NG"; then
  echo "nginx: l'archivio è già configurato, lascio la configurazione com'è."
else
  COPIA="$NG.prima-dell-archivio.$ORA"
  cp "$NG" "$COPIA"
  sed -i '/location \/messaggio\/ /a\    location /archivio/ { auth_basic "ANSIT - archivio"; auth_basic_user_file /etc/nginx/.htpasswd; proxy_pass http://127.0.0.1:8083/; }' "$NG"
  if nginx -t 2>/dev/null; then
    systemctl reload nginx
    echo "nginx: configurazione aggiornata (copia della precedente in $COPIA)."
  else
    cp "$COPIA" "$NG"; nginx -t && systemctl reload nginx
    echo "ERRORE: la nuova configurazione di nginx non era valida ed è stata ripristinata quella precedente. I moduli registrano già le operazioni, ma la pagina dell'archivio non è raggiungibile."
    exit 1
  fi
fi
sleep 1
HOST=$(grep -m1 -o '[0-9-]*\.sslip\.io' "$NG" || true)
risposta() { curl -s -o /dev/null -w '%{http_code}' "$1" || true; }
echo
echo "== Concluso =="
echo "Servizi:   messaggio $(systemctl is-active ansit-messaggio.service || true), piazze di lavoro $(systemctl is-active ansit-cantieri.service || true), archivio $(systemctl is-active ansit-archivio.service || true) (attesi: active)"
echo "Archivio:  https://$HOST/archivio/   risposta $(risposta "https://$HOST/archivio/") (atteso: 401, cioè chiede la password)"
echo "Messaggi:  https://$HOST/messaggio/  risposta $(risposta "https://$HOST/messaggio/") (atteso: 401)"
echo "Piazze:    https://$HOST/cantieri/   risposta $(risposta "https://$HOST/cantieri/") (atteso: 401)"
echo "Giornale non pubblico:  risposta $(risposta "https://$HOST/giornale.jsonl") (atteso: 404)"
echo "Elementi già attivi ripresi nell'archivio: $( [ -f /var/lib/ansit/giornale.jsonl ] && wc -l < /var/lib/ansit/giornale.jsonl || echo 0 )"
echo "Accesso con la stessa utenza e password dei messaggi."
