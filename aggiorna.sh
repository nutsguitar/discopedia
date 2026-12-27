#!/bin/bash
# Sul server: scarica l'ultima versione di Discopedia da GitHub e la installa.
set -e
B=https://raw.githubusercontent.com/nutsguitar/discopedia/main/app
cd /opt/discopedia
for f in recdates.py matching.py lineup.py works.py aicheck.py server.py social.py index.html manifest.json icon-180.png icon-512.png apply_catalog.py extra.json patch_01_links.tsv.gz patch_02_years.tsv.gz patch_03_tunes.tsv.gz patch_04_years.tsv.gz installa-server.sh; do
  curl -fsSL "$B/$f?$(date +%s)" -o "$f.new" && mv "$f.new" "$f"
done
echo ">>> File aggiornati da GitHub."
bash /opt/discopedia/installa-server.sh
