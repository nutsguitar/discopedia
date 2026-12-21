#!/usr/bin/env python3
"""Sul server: scarica da GitHub l'aggiornamento "tutta la musica" e lo aggiunge al catalogo.
Si puo' rilanciare: se e' gia' stato applicato non fa niente."""
import hashlib, os, sqlite3, sys, time, urllib.request, gzip, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "catalog.sqlite")
BASE = "https://raw.githubusercontent.com/nutsguitar/discopedia/main/data/"
NAME = "allmusic_v1"

def done(db):
    try:
        return db.execute("SELECT 1 FROM meta WHERE k=?", (NAME,)).fetchone() is not None
    except sqlite3.Error:
        return False

db = sqlite3.connect(DB)
if done(db):
    print(">>> Catalogo completo gia' installato.")
    sys.exit(0)
db.close()

work = os.path.join(HERE, "_patch")
os.makedirs(work, exist_ok=True)
man = urllib.request.urlopen(BASE + "parts.txt", timeout=60).read().decode().split()
parts = [(man[i], man[i + 1]) for i in range(0, len(man), 2)]   # sha256 nome
print(">>> Scarico l'aggiornamento del catalogo: %d pezzi" % len(parts), flush=True)
for k, (sha, name) in enumerate(parts):
    dest = os.path.join(work, name)
    for attempt in range(6):
        if os.path.exists(dest) and hashlib.sha256(open(dest, "rb").read()).hexdigest() == sha:
            break
        try:
            with urllib.request.urlopen(BASE + name, timeout=120) as r, open(dest + ".tmp", "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            os.replace(dest + ".tmp", dest)
        except Exception as e:
            print("    riprovo (%s)" % e, flush=True)
            time.sleep(10)
    else:
        sys.exit("!!! Non riesco a scaricare " + name)
    print("    %d/%d" % (k + 1, len(parts)), flush=True)

patch = os.path.join(work, "patch.sqlite")
print(">>> Ricompongo...", flush=True)
with open(patch, "wb") as out:
    gz = os.path.join(work, "patch.sqlite.gz")
    with open(gz, "wb") as g:
        for sha, name in parts:
            with open(os.path.join(work, name), "rb") as f:
                shutil.copyfileobj(f, g, 1 << 20)
    for sha, name in parts:
        os.remove(os.path.join(work, name))
    with gzip.open(gz) as f:
        shutil.copyfileobj(f, out, 1 << 20)
    os.remove(gz)

print(">>> Aggiungo i dischi al catalogo (puo' volerci un'ora sul server piccolo; il sito intanto resta acceso)...", flush=True)
NEW = DB + ".new"
shutil.copyfile(DB, NEW)
db = sqlite3.connect(NEW)
db.execute("PRAGMA cache_size=-100000")
db.execute("ATTACH ? AS p", (patch,))
db.executescript("""
BEGIN;
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
INSERT OR IGNORE INTO album SELECT * FROM p.album;
INSERT INTO credit SELECT * FROM p.credit;
INSERT INTO track SELECT * FROM p.track;
INSERT INTO work SELECT * FROM p.work;
INSERT OR IGNORE INTO person SELECT * FROM p.person_new;
UPDATE person SET n_albums=u.n_albums, instrument=u.instrument FROM p.person_upd u WHERE person.id=u.id;
INSERT OR REPLACE INTO tune SELECT * FROM p.tune_up;
INSERT INTO meta VALUES ('allmusic_v1', datetime('now'));
COMMIT;
""")
db.execute("DETACH p")
db.close()
os.replace(NEW, DB)
os.remove(patch)
for f in ("search.sqlite",):
    try:
        os.remove(os.path.join(HERE, f))
    except OSError:
        pass
print(">>> Catalogo completo installato.", flush=True)
