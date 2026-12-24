#!/bin/bash
# Installa Discopedia sul server (lo lancia il comando "carica" dal Mac). Si puo' rilanciare senza danni.
set -e
echo ">>> Attendo che il server finisca la preparazione iniziale..."
sudo cloud-init status --wait >/dev/null 2>&1 || true
if ! command -v caddy >/dev/null; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -q
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q caddy python3
fi
# porte del sito aperte anche nel firewall interno della macchina
for p in 80 443; do
  sudo iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || sudo iptables -I INPUT 5 -p tcp --dport $p -j ACCEPT
done
sudo mkdir -p /etc/iptables && sudo sh -c 'iptables-save > /etc/iptables/rules.v4'
sudo tee /etc/systemd/system/discopedia.service >/dev/null <<'UNIT'
[Unit]
Description=Discopedia
After=network-online.target
[Service]
User=ubuntu
WorkingDirectory=/opt/discopedia
Environment=PORT=8000
Environment=BROWSER=true
Environment=HTTPS=1
ExecStart=/usr/bin/python3 -u server.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
UNIT
sudo tee /etc/caddy/Caddyfile.nuovo >/dev/null <<'CADDY'
discopedia.duckdns.org {
	encode gzip
	reverse_proxy 127.0.0.1:8000 {
		lb_try_duration 20s
	}
}
:80 {
	redir https://discopedia.duckdns.org{uri}
}
CADDY
sudo systemctl daemon-reload
sudo systemctl enable --now discopedia >/dev/null 2>&1
# la porta d'ingresso si tocca solo se e' cambiata: durante il riavvio dell'app fa aspettare chi apre il sito invece di dare errore
if ! sudo cmp -s /etc/caddy/Caddyfile.nuovo /etc/caddy/Caddyfile; then
  sudo mv /etc/caddy/Caddyfile.nuovo /etc/caddy/Caddyfile
  sudo systemctl reload caddy || sudo systemctl restart caddy
fi
sudo systemctl is-active -q caddy || sudo systemctl restart caddy
sudo systemctl restart discopedia
# catalogo completo (tutta la musica): solo se manca ancora
if [ -f /opt/discopedia/apply_catalog.py ] && ! pgrep -f apply_catalog.py >/dev/null; then
  if ! python3 -c "import sqlite3,sys; sys.exit(0 if sqlite3.connect('file:/opt/discopedia/catalog.sqlite?mode=ro',uri=True).execute(\"SELECT 1 FROM meta WHERE k='allmusic_v1'\").fetchone() else 1)" 2>/dev/null; then
    cd /opt/discopedia && nohup sh -c 'python3 -u apply_catalog.py && sudo systemctl restart discopedia' > /opt/discopedia/catalogo.log 2>&1 &
    echo ">>> Il catalogo completo si sta installando in sottofondo (circa un'ora). Il sito resta acceso."
  fi
fi
echo ">>> Aspetto che il sito riparta (fino a un paio di minuti)..."
for n in $(seq 60); do
  curl -s -o /dev/null -m 5 -w "%{http_code}" http://127.0.0.1:8000/ | grep -q 200 && break
  sleep 2
done
IP=discopedia.duckdns.org
if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8000/ | grep -q 200; then
  echo ""
  echo ">>> FATTO! Discopedia e' online: https://$IP"
else
  echo ">>> Qualcosa non va, ultime righe del registro:"
  sudo journalctl -u discopedia -n 30 --no-pager
fi
