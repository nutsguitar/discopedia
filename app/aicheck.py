"""Artisti segnalati come produzioni dell'intelligenza artificiale.
Le liste sono pubbliche e curate da altri: si scaricano una volta al giorno e restano su questo server.
Un profilo si riconosce dal suo codice Spotify, mai dal nome: molti progetti AI prendono il nome di un artista vero.

Livelli, dal piu' sicuro:
  full   l'artista stesso dichiara che la musica e' fatta con l'AI                 (Soul Over AI)
  hand   ascoltato e controllato da una persona                                    (loved.music)
  part   l'artista dichiara di usare l'AI, ma non e' chiaro quanto                 (Soul Over AI)
  crowd  segnalato dagli ascoltatori, senza una conferma                           (Soul Over AI, Spotify AI Blocker)
"""
import csv, io, json, os, re, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "ai_lists.json")
RAW = "https://raw.githubusercontent.com/"
SOURCES = {   # nome: (indirizzo, quante voci ci si aspetta almeno)
    "soul": (RAW + "xoundbyte/soul-over-ai/main/dist/artists.json", 1000),
    "loved": (RAW + "gounetmusic/loved-music-ai-artists/main/ai-artists.csv", 1500),
    "blocker": (RAW + "CennoxX/spotify-ai-blocker/main/SpotifyAiArtists.csv", 8000),
}
ORDER = ("full", "hand", "part", "crowd")
DAY = 86400
NOT_AI = set()   # codici Spotify di artisti segnalati per errore: aggiungerli qui li toglie per sempre
ID = re.compile(r"[A-Za-z0-9]{22}")

_lock = threading.Lock()
_ids, _names, _date = {}, {}, 0

def name_key(n):
    return " ".join(re.findall(r"\w+", (n or "").lower()))

def parse(src, txt):
    """[codice, nome, livello] per ogni artista di una lista."""
    if src == "soul":
        lv = {"full": "full", "confirmed": "part", "partial": "part"}
        return [[x["spotify"], x.get("name") or "", lv.get(x.get("disclosure"), "crowd")]
                for x in json.loads(txt) if ID.fullmatch(x.get("spotify") or "") and not x.get("removed")]
    lv = "hand" if src == "loved" else "crowd"
    return [[r["id"], r.get("artist") or "", lv] for r in csv.DictReader(io.StringIO(txt)) if ID.fullmatch(r.get("id") or "")]

def load(data):
    global _ids, _names, _date
    ids, names = {}, {}
    for rows in data["lists"].values():
        for i, n, lv in rows:
            if i not in NOT_AI and (i not in ids or ORDER.index(lv) < ORDER.index(ids[i])):
                ids[i] = lv
            if i not in NOT_AI and name_key(n):
                names[name_key(n)] = 1
    with _lock:
        _ids, _names, _date = ids, names, data["t"]

def refresh():
    """Scarica le liste. Se una non risponde, o arriva quasi vuota, si tiene quella di prima."""
    try:
        with open(FILE) as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {"t": 0, "lists": {}}
    if time.time() - old["t"] < DAY and set(old["lists"]) == set(SOURCES):
        if not _ids:
            load(old)
        return True
    new, ok = dict(old["lists"]), True
    for src, (url, least) in SOURCES.items():
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Discopedia"}), timeout=60) as r:
                rows = parse(src, r.read(20_000_000).decode("utf-8-sig"))
            if len(rows) < max(least, len(new.get(src, [])) * .7):
                raise ValueError("solo %d voci" % len(rows))
            new[src] = rows
        except Exception as e:
            ok = False
            print("Lista AI %s non aggiornata: %s" % (src, e), flush=True)
    if new:
        data = {"t": time.time() if ok else old["t"], "lists": new}
        if ok or set(new) != set(old["lists"]):
            with open(FILE + ".tmp", "w") as f:
                json.dump(data, f)
            os.replace(FILE + ".tmp", FILE)
        load(data)
    return ok

def worker():
    while True:
        try:
            ok = refresh()
        except Exception as e:
            ok = False
            print("Liste AI:", e, flush=True)
        time.sleep(3600 if ok else 900)

def post_ai(b, known=None):
    """ids = codici Spotify; names = nomi, per gli elenchi senza codici: li' si puo' dire solo che il nome coincide.
    known(nome) dice se nel catalogo c'e' un musicista con quel nome: in quel caso non si segnala niente."""
    if not _ids:
        return {"ok": 0}
    txt = lambda k: [str(x)[:200] for x in (b.get(k) if isinstance(b.get(k), list) else [])[:20000]]
    names = [n for n in txt("names") if name_key(n) in _names]
    return {"ok": 1, "ids": {i: _ids[i] for i in txt("ids") if i in _ids},
            "names": [n for n in names[:300] if not (known and known(n))]}
