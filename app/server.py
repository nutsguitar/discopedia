#!/usr/bin/env python3
"""Discopedia: server locale. Avvio: python3 server.py   poi apri http://localhost:8000"""
import json, os, random, re, shutil, signal, sqlite3, ssl, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from functools import lru_cache
import social
import html
import itertools
import queue
import hashlib
from recdates import recordings
import matching
import lineup
import works
import aicheck

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "catalog.sqlite")
PORT = int(os.environ.get("PORT", "8000"))
UA = "Discopedia/0.4 ( enricolenociguitar@gmail.com )"
local = threading.local()
# una sola configurazione sicura per tutte le connessioni in uscita: crearla ogni volta costa molto su un server piccolo
urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context())))

LIMIT = 40   # secondi: oltre, una lettura del catalogo si interrompe invece di bloccare tutti gli altri
def _late():
    return 1 if time.time() > getattr(local, "until", float("inf")) else 0

def open_ro(path):
    c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, check_same_thread=False, timeout=20)
    c.set_progress_handler(_late, 20000)
    return c

def db():
    if not hasattr(local, "c"):
        local.c = open_ro(DB)
        local.c.row_factory = sqlite3.Row
    return local.c

def q(sql, *a):
    return [dict(r) for r in db().execute(sql, a)]

def one(sql, *a):
    r = db().execute(sql, a).fetchone()
    return dict(r) if r else None

def J(s, d=None):
    try:
        return json.loads(s) if s else d
    except Exception:
        return d

GL = None
PNAME = {}
def glead():
    """Gruppi a nome del leader e doppioni della stessa persona -> la persona giusta."""
    global GL
    if GL is None:
        GL = {}
        for t in ("SELECT gid, pid FROM group_lead", "SELECT a, c FROM person_alias"):
            try:
                GL.update(dict(db().execute(t).fetchall()))
            except sqlite3.OperationalError:
                pass
    return GL

def pname(pid):
    if pid not in PNAME:
        r = one("SELECT name FROM person WHERE id=?", pid)
        PNAME[pid] = clean(r["name"]) if r else ""
    return PNAME[pid]

def leaders_of(raw):
    """Gruppi a nome del leader (Grant Stewart Quartet) mostrati come il leader stesso."""
    out, seen = [], set()
    for x in J(raw, []):
        pid = glead().get(x["id"], x["id"])
        if pid in seen:
            continue
        seen.add(pid)
        out.append({"id": pid, "n": pname(pid) if pid != x["id"] else clean(x["n"])})
    return out

SINGLE_D = {"Single", "7\"", "45 RPM", "78 RPM", "EP", "Maxi-Single", "10\""}
def is_single(a):
    try:
        F = json.loads(a.get("formats") or "[]")
    except Exception:
        return False
    d = {x for f in F for x in (f.get("d") or [])}
    return bool(d & SINGLE_D) and not (d & {"LP", "Album", "Compilation", "Mini-Album"})

ALT_RE = re.compile(r"\b(alt(ernate|ernative)?\.?\s*(take|track|version)?|take\s*\d+|incomplete|false start|breakdown|bonus|rehearsal|outtake)\b", re.I)
def split_reissue(a, tr):
    """Se il disco originale e' un vinile ma la scaletta viene da una ristampa in CD,
    separa i brani aggiunti (dischi in piu', take alternative) dalla scaletta originale."""
    try:
        F = json.loads(a.get("formats") or "[]")
    except Exception:
        F = []
    # intestazione "Bonus tracks": da li' in poi sono aggiunte delle ristampe
    for i, t in enumerate(tr):
        if not (t.get("dur") or "").strip() and re.search(r"bonus|not on (the )?original|previously unreleased", t["title"] or "", re.I) and i >= 2:
            return tr[:i], [x for x in tr[i + 1:] if (x.get("dur") or "").strip() or not re.search(r"bonus", x["title"] or "", re.I)]
    vinyl = [f for f in F if f.get("n") in ("Vinyl", "Shellac")]
    if not vinyl or not tr:
        return tr, []
    side = [bool(re.match(r"^[A-Za-z]{1,2}\d{0,2}[a-z]?$", t.get("pos") or "")) for t in tr]
    if any(side):   # lati del vinile + CD/DVD del cofanetto: l'originale sono i lati
        ex = [t for t in tr if re.match(r"^(CD|DVD|BD|Blu|VHS|SACD|Video|File|\d+[-.])", t.get("pos") or "", re.I)]
        return ([t for t in tr if t not in ex], ex) if ex and sum(side) >= 2 else (tr, [])
    head = lambda t: not (t.get("pos") or "").strip() and not (t.get("dur") or "").strip()
    while tr and head(tr[0]) and re.search(r"stereo|mono|original|album|disc|cd\b", tr[0]["title"] or "", re.I):
        tr = tr[1:]
    # la scaletta ricomincia (versione mono, prove, concerto): da li' in poi sono aggiunte
    key = lambda t: norm_title(re.sub(r"\s+-\s+.*(mono|stereo|version|take|remaster).*$", "", t["title"] or "", flags=re.I))
    seen, stop = set(), len(tr)
    for i, t in enumerate(tr):
        if len(seen) >= 3 and head(t) and re.search(r"mono|stereo|session|live|alternat|outtake|reference|rehears|demo|\bdis[ck]\b|\bcd\b", t["title"] or "", re.I):
            stop = i
            break
        k = key(t)
        if len(seen) >= 3 and k in seen and (i + 1 == len(tr) or key(tr[i + 1]) in seen):
            stop = i
            break
        seen.add(k)
    tail, tr = [t for t in tr[stop:] if not head(t)], tr[:stop]
    try:
        qty = sum(int(f.get("q") or 1) for f in vinyl)
    except ValueError:
        qty = 1
    keep, extra = [], []
    for t in tr:
        m = re.match(r"^(\d+)[-.]", t.get("pos") or "")
        disc = int(m.group(1)) if m else 99 if re.match(r"^(DVD|BD|Blu|VHS|CD-?ROM|Video|File)", t.get("pos") or "", re.I) else 1
        if not (t.get("dur") or "").strip() and re.search(r"bonus", t["title"] or "", re.I):
            continue
        (extra if disc > qty or ALT_RE.search(t["title"] or "") else keep).append(t)
    if len(keep) < 2:
        return tr, tail
    return keep, extra + tail

LP_ERA = 1962
def early_lp(a):
    """Un LP dei primi anni che raccoglie i 78 giri o i 10 pollici di un artista (Dexter Rides Again, Dig): Discogs lo segna
    come raccolta, ma per chi lo cerca e' l'album. I best of piu' recenti e le raccolte di artisti vari restano raccolte."""
    if not (a.get("comp") and a.get("year") and a["year"] <= LP_ERA and 1 <= len(real_leaders(a.get("leaders"))) <= 3):
        return False
    media = {f.get("n") for f in J(a.get("formats"), [])}
    return not media or bool(media & {"Vinyl", "Shellac"})     # un CD "del 1950" ha solo l'anno sbagliato

def parent_rows(a):
    """Per un singolo: gli album dello stesso leader da cui viene, dal piu' vicino nel tempo.
    Devono contenere entrambi i lati; se dell'altro lato non c'e' traccia, l'album deve essere uscito subito dopo."""
    L = leaders_of(a.get("leaders"))
    sides = list(dict.fromkeys(t["norm"] for t in q("SELECT norm FROM track WHERE album=? AND norm IS NOT NULL AND norm<>'' ORDER BY n", a["id"])))[:4]
    if not L or not sides:
        return []
    out = []
    for x in q("""SELECT al.* FROM track tr JOIN album al ON al.id=tr.album JOIN credit c ON c.album=al.id AND c.person=? AND c.kind='leader'
                  WHERE tr.norm=? AND al.id<>? GROUP BY al.id""", L[0]["id"], sides[0], a["id"]):
        if is_single(x) or x.get("comp"):
            continue
        gap = x["year"] - a["year"] if x["year"] and a["year"] else None
        if gap is not None and gap < -1:   # l'album e' piu' vecchio del singolo
            continue
        both = len(sides) > 1 and one("SELECT 1 FROM track WHERE album=? AND norm=?", x["id"], sides[1])
        if both or (gap is not None and gap <= 3):
            out.append((not both, gap if gap is not None else 99, -(x["versions"] or 0), x["id"], x))
    return [r[-1] for r in sorted(out, key=lambda r: r[:4])]

def parent_album(a):
    r = parent_rows(a)
    return album_card(r[0]) if r else None

TITLE_ALIAS = {"m4300": "Led Zeppelin IV"}   # su Discogs si chiama "Untitled"
def atitle(a):
    return TITLE_ALIAS.get(a["id"]) or (a["title"] or "").strip()

def album_card(a):
    L = leaders_of(a.get("leaders"))
    return {"id": a["id"], "t": atitle(a), "y": a["year"], **({"ry": 1} if a.get("ed") else {}), "l": a.get("label"), "cv": a.get("cover"),
            "a": [x["n"] for x in L][:2], "aid": [x["id"] for x in L][:1]}

def clean(n):
    return re.sub(r"\s\(\d+\)$", "", n or "")

# ---------------------------------------------------------------- API
# ---------------------------------------------------------------- velocita' su server piccoli
SEARCH_DB = os.path.join(HERE, "search2.sqlite")   # nome nuovo = indice rifatto da capo
OLD_SEARCH = os.path.join(HERE, "search.sqlite")    # indice della versione precedente: serve finche' il nuovo non e' pronto
POOLS_F = os.path.join(HERE, "pools.json")
POOLS = {}

def is_fresh(path):
    return os.path.exists(path) and os.path.getmtime(path) >= os.path.getmtime(DB)

def build_search():
    """Indice di ricerca a parole (FTS5). Le righe sono scritte dalla piu' alla meno diffusa: cosi' i primi risultati
    si trovano subito, senza leggere dal disco tutte le corrispondenze (con "jo" erano centinaia di MB)."""
    if is_fresh(SEARCH_DB):
        return
    tmp = SEARCH_DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    free = shutil.disk_usage(HERE).free / 1e9
    if free < 4:   # meglio tenere l'indice vecchio che riempire il disco
        raise RuntimeError("servono 4 GB liberi sul disco, ce ne sono %.1f" % free)
    print("Preparo l'indice di ricerca (in sottofondo, solo la prima volta)...", flush=True)
    s = sqlite3.connect(tmp)
    s.create_function("atitle", 2, lambda i, t: atitle({"id": i, "title": t}), deterministic=True)
    s.execute("ATTACH ? AS c", (DB,))
    s.executescript("""
PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-48000;
CREATE VIRTUAL TABLE fa USING fts5(title, aid UNINDEXED, y UNINDEXED, prefix='2 3', columnsize=0, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE fp USING fts5(name, pid UNINDEXED, n UNINDEXED, inst UNINDEXED, y0 UNINDEXED, y1 UNINDEXED, prefix='2 3', columnsize=0, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE ft USING fts5(title, norm UNINDEXED, prefix='2 3', columnsize=0, tokenize='unicode61 remove_diacritics 2');
INSERT INTO fa(title,aid,y) SELECT atitle(id,title),id,year FROM c.album ORDER BY versions DESC;
INSERT INTO ft(title,norm) SELECT title,norm FROM c.tune ORDER BY n DESC;
-- chi suona in quali dischi: per trovare artista+titolo e dischi insieme senza aprire le schede una a una
CREATE TABLE al(aid TEXT PRIMARY KEY, rid INTEGER, y INTEGER) WITHOUT ROWID;
INSERT OR IGNORE INTO al SELECT aid,rowid,y FROM fa ORDER BY aid;
CREATE TABLE pc(person INTEGER, rid INTEGER, comp INTEGER, y INTEGER, PRIMARY KEY(person,rid)) WITHOUT ROWID;
INSERT OR IGNORE INTO pc SELECT k.person,al.rid,k.comp,al.y FROM c.credit k CROSS JOIN al ON al.aid=k.album
  WHERE k.kind IN ('leader','musician') AND k.person IS NOT NULL ORDER BY k.person,al.rid,k.comp;
INSERT INTO fp(name,pid,n,inst,y0,y1) SELECT p.name,p.id,p.n_albums,p.instrument,r.a,r.b FROM c.person p
  LEFT JOIN (SELECT person,min(y) a,max(y) b FROM pc GROUP BY person) r ON r.person=p.id
  WHERE p.id NOT IN (SELECT gid FROM c.group_lead) ORDER BY p.n_albums DESC;
DROP TABLE al;
INSERT INTO fa(fa) VALUES('optimize'); INSERT INTO fp(fp) VALUES('optimize'); INSERT INTO ft(ft) VALUES('optimize');""")
    s.commit()
    s.close()
    os.replace(tmp, SEARCH_DB)
    if os.path.exists(OLD_SEARCH):
        os.remove(OLD_SEARCH)
    print("Indice di ricerca pronto.", flush=True)

def fts_query(s):
    words = re.findall(r"\w+", s.lower())
    return " ".join('"%s"*' % w for w in words[:8]) if words else None

def sdb():
    """L'indice di ricerca, o None se non e' ancora pronto."""
    if not hasattr(local, "s"):
        if not os.path.exists(SEARCH_DB):
            return None
        local.s = open_ro(SEARCH_DB)
        local.s.row_factory = sqlite3.Row
    return local.s

def fts(table, col, s, n):
    qs = fts_query(s)
    if not qs:
        return []
    try:
        if sdb():
            return [r[0] for r in sdb().execute("SELECT %s FROM %s WHERE %s MATCH ? ORDER BY rowid LIMIT %d" % (col, table, table, n), (qs,))]
        if not os.path.exists(OLD_SEARCH):
            return []   # primissimo avvio: meglio nessun risultato per qualche minuto che rileggere tutto il catalogo a ogni lettera
        c = open_ro(OLD_SEARCH)
        try:   # indice vecchio: si guardano al massimo 8000 corrispondenze
            return [r[0] for r in c.execute("SELECT x FROM (SELECT %s x, rk FROM %s WHERE %s MATCH ? LIMIT 8000) ORDER BY CAST(rk AS INTEGER) DESC LIMIT %d" % (col, table, table, n), (qs,))]
        finally:
            c.close()
    except sqlite3.Error:
        check_time()
        return []

class Late(Exception):
    pass
def check_time():
    if _late():
        raise Late("busy")

def people_named(s, n):
    """Musicisti per nome, gia' con numero di dischi e anni di attivita'."""
    qs = fts_query(s)
    if qs and sdb():
        try:
            return [dict(r) for r in sdb().execute("SELECT pid id, name, inst instrument, n n_albums, y0, y1 FROM fp WHERE fp MATCH ? ORDER BY rowid LIMIT %d" % n, (qs,))]
        except sqlite3.Error:
            check_time()
            return []
    return [x for x in (one("SELECT id,name,instrument,n_albums FROM person WHERE id=?", i) for i in fts("fp", "pid", s, n)) if x]

def build_pools():
    """Liste pronte per Home ed Esplora, salvate su disco: dopo un riavvio ci sono subito."""
    if is_fresh(POOLS_F):
        return
    P = {}
    big = [(r["versions"], r["id"], r["comp"]) for r in q("SELECT id, versions, comp FROM album WHERE cover IS NOT NULL AND versions>=8")]
    P["picks"] = [i for v, i, c in big if not c]
    if len(P["picks"]) > 20000:
        P["picks"] = random.sample(P["picks"], 20000)
    P["top"] = [i for v, i, c in sorted(big, reverse=True)[:12000] if v >= 25]
    P["stars"] = [dict(r, name=clean(r["name"])) for r in q("SELECT id, name, instrument FROM person WHERE n_albums >= 120 AND instrument <> ''")
                  if not re.search(r"orchestra|quartet|quintet|trio|band|ensemble|sextet|group|\bthe\b", r["name"], re.I)]
    P["labels"] = q("SELECT label n, count(*) k FROM album WHERE label<>'' GROUP BY label ORDER BY k DESC LIMIT 12")
    P["stats"] = one("SELECT (SELECT count(*) FROM album) albums, (SELECT count(*) FROM person) people")
    with open(POOLS_F + ".tmp", "w") as f:
        json.dump(P, f)
    os.replace(POOLS_F + ".tmp", POOLS_F)
    print("Home ed Esplora pronte.", flush=True)

def load_pools():
    try:
        with open(POOLS_F) as f:
            P = json.load(f)
        random.shuffle(P["picks"])
        POOLS.update(P)
    except (OSError, ValueError, KeyError):
        pass

# ---------------------------------------------------------------- lavori pesanti: in un processo a parte, che cede il passo a chi usa il sito
BUSY = {"n": 0, "t": 0.0}      # richieste in corso e ora dell'ultima
_busylock = threading.Lock()
BUILD = {"p": None, "hold": 0, "killed": False}
_buildlock = threading.Lock()

def in_use():
    return BUSY["n"] > 0 or time.time() - BUSY["t"] < 1.5

def wait_quiet(most=20):
    """Aspetta che nessuno stia usando il sito (ma non all'infinito)."""
    t = time.time()
    while in_use() and time.time() - t < most:
        time.sleep(0.3)

def todo_build():
    return [n for n, ok in (("liste", is_fresh(POOLS_F)), ("ricerca", is_fresh(SEARCH_DB)), ("importazioni", is_fresh(MATCH_DB)), ("autori", is_fresh(WORKS_DB)), ("persone", os.path.exists(PEOPLE_DB))) if not ok]

def build_main():
    """Processo a parte (server.py --indici)."""
    try:
        os.nice(19)
    except OSError:
        pass
    try:   # se il sito si ferma, anche questo processo finisce subito
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    except (OSError, AttributeError):
        pass
    lock = open(os.path.join(HERE, "indici.lock"), "w")
    try:   # uno alla volta: due insieme rovinerebbero i file
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        sys.exit("La preparazione e' gia' in corso.")
    bad = 0
    for f in (build_pools, build_search, build_match, build_works, get_people):
        try:
            f()
        except Exception as e:
            bad = 1
            print("Preparazione non riuscita (%s): %s" % (f.__name__, e), flush=True)
    sys.exit(bad)

def run_build():
    """Prepara cio' che manca. Mentre qualcuno usa il sito il processo sta fermo: al massimo 20 secondi, poi avanza per 4."""
    fails = 0
    while todo_build() and fails < 3:
        with _buildlock:
            p = None
            if not BUILD["hold"]:
                p = BUILD["p"] = subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), "--indici"])
        if p is None:
            time.sleep(0.5)
            continue
        stopped, since, until, lists = False, 0, 0, POOLS.get("picks")
        while p.poll() is None:
            now = time.time()
            want = in_use() and now >= until
            if stopped and want and now - since > 20:
                want, until = False, now + 4
            if want != stopped:
                try:
                    p.send_signal(signal.SIGSTOP if want else signal.SIGCONT)
                except OSError:
                    pass
                stopped, since = want, now
            if not lists and os.path.exists(POOLS_F):
                load_pools()
                lists = POOLS.get("picks")
            time.sleep(0.2)
        with _buildlock:
            BUILD["p"], ours = None, BUILD["killed"]
            BUILD["killed"] = False
        if not ours and todo_build():   # non riuscita: si riprova con calma, poi al prossimo avvio
            fails += 1
            time.sleep(30)
    load_pools()
    match_albums.cache_clear()
    _person_named.cache_clear()
    _person_near.cache_clear()
    title_works.cache_clear()

class no_build:
    """Mentre si scrive nel catalogo la preparazione si ferma e poi riparte: altrimenti lo terrebbe occupato e nessuno potrebbe leggerlo."""
    def __enter__(self):
        with _buildlock:
            BUILD["hold"] += 1
            p = BUILD["p"]
            if p and p.poll() is None:
                BUILD["killed"] = True
                p.kill()
                p.wait()
    def __exit__(self, *a):
        with _buildlock:
            BUILD["hold"] -= 1

def warmup():
    try:
        apply_patches()
    except Exception as e:
        print("Correzioni non applicate:", e, flush=True)
    run_build()
    prewarm()

def typed(p):
    """Il testo cercato. Le tastiere dei telefoni scrivono l'apostrofo curvo: va letto come quello dei titoli."""
    return re.sub("[\u2018\u2019\u201b\u0060\u00b4\u02bc]", "'", (p.get("q") or [""])[0]).strip()

def api_search(p):
    s = typed(p)
    if len(s) < 2:
        return {"albums": [], "people": []}
    al = [a for a in (one("SELECT * FROM album WHERE id=?", i) for i in fts("fa", "aid", s, 30)) if a]
    pe = people_named(s, 20)
    out = {"albums": [album_card(a) for a in al], "people": pe}
    try:
        smart_search(s, out)
        mono_search(s, out)
    except sqlite3.Error:
        pass
    return out

def _words(s):
    return re.findall(r"\w+", unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode())

STOPW = {"of", "the", "a", "an", "and", "in", "on", "at", "to", "for", "with", "di", "il", "la", "le", "lo", "del", "de", "el", "los", "las", "y", "e"}

@lru_cache(maxsize=4096)
def _person_named(key):
    ws = key.split()
    if not ws or ws[0] in STOPW or ws[-1] in STOPW or (len(ws) == 1 and len(ws[0]) < 4) or len(ws) > 4:
        return None
    best = None
    for x in people_named(key, 25):
        if (x["n_albums"] or 0) < 2:
            continue
        nw = _words(clean(x["name"]))
        if len(ws) == 1:
            ok = len(nw) >= 2 and nw[-1] == ws[0] and (x["n_albums"] or 0) >= 15   # solo cognome: 'chambers'
        else:
            ok = len(nw) == len(ws) and all(n == w or (k == len(ws) - 1 and len(w) >= 3 and n.startswith(w)) for k, (n, w) in enumerate(zip(nw, ws)))
        if ok and (not best or (x["n_albums"] or 0) > best[1]):
            best = ({"id": x["id"], "n": clean(x["name"])}, x["n_albums"] or 0)
    return best[0] if best else None

def person_named(ws):
    return _person_named(" ".join(ws))

def slip(a, b):
    """Una svista di battitura: una lettera sbagliata, in piu', in meno o scambiata con la vicina (due nelle parole lunghe)."""
    n = max(len(a), len(b))
    most = 0 if n < 4 else 1 if n < 8 else 2
    if abs(len(a) - len(b)) > most:
        return False
    old, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, old, row = old, row, [i]
        for j, y in enumerate(b, 1):
            d = min(old[j] + 1, row[-1] + 1, old[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                d = min(d, older[j - 2] + 1)
            row.append(d)
    return row[-1] <= most

@lru_cache(maxsize=4096)
def _person_near(key):
    ws = key.split()
    if not 2 <= len(ws) <= 4 or ws[0] in STOPW or ws[-1] in STOPW or not sdb():
        return None
    for start in (2, 0):   # prima chi ha le stesse due lettere iniziali ('gets' -> 'Getz'), poi gli altri ('jhon' -> 'John')
        best = None
        for i, w in enumerate(ws):
            rest = ws[:i] + ws[i + 1:]
            if len(w) < 3 or max(map(len, rest)) < 3:
                continue
            m = " ".join('"%s"' % x for x in rest) + (' "%s"*' % w[:start] if start else "")
            try:   # si leggono solo i nomi piu' diffusi che hanno le altre parole giuste
                rows = sdb().execute("SELECT pid, name, n FROM fp WHERE fp MATCH ? ORDER BY rowid LIMIT 150", (m,)).fetchall()
            except sqlite3.Error:
                check_time()
                return None
            for x in rows:
                if (x["n"] or 0) < 5 or best and x["n"] <= best[1]:
                    continue
                nw = _words(clean(x["name"]))
                if len(nw) == len(ws) and nw[:i] + nw[i + 1:] == rest and slip(w, nw[i]):
                    best = ({"id": x["pid"], "n": clean(x["name"])}, x["n"])
        if best:
            return best[0]
    return None

def person_near(ws):
    """Come person_named, ma accetta una parola scritta con una svista: 'stan gets' -> Stan Getz."""
    return person_named(ws) or _person_near(" ".join(ws))

def mono_search(s, out):
    """Artisti con un nome solo ('homogenic bjork', 'radiohead kid a'): titolo esatto in cima; titoli simili solo se non c'e' altro."""
    ws = _words(s)
    if len(ws) < 2 or out.get("pair") or out.get("by") or any(_words(a["t"]) == ws for a in out.get("albums", [])[:5]):
        return
    for who, tw in ((ws[-1], ws[:-1]), (ws[0], ws[1:])):
        if len(who) < 3 or who in STOPW:
            continue
        hits = list(_title_by(tw, who))
        exact = [a for a in hits if _words(atitle(a)) == tw]
        use = hits if exact or not out.get("albums") else []
        if use:
            use.sort(key=lambda a: (_words(atitle(a)) != tw, '"Unofficial Release"' in (a.get("formats") or ""), -(a["versions"] or 0)))
            top = [album_card(a) for a in use[:12]]
            seen = {a["id"] for a in top}
            out["albums"] = top + [a for a in out["albums"] if a["id"] not in seen]
            return

def _title_by(tw, who):
    for i in fts("fa", "aid", " ".join(tw), 60) or []:
        a = one("SELECT * FROM album WHERE id=?", i)
        if a and any(_words(clean(l["n"])) == [who] or _words(l["n"])[:2] == [who, "and"] for l in leaders_of(a["leaders"])):
            yield a

def by_rid(ids):
    """Schede complete dai numeri di riga dell'indice, nello stesso ordine."""
    out = []
    for i in ids:
        r = sdb().execute("SELECT aid FROM fa WHERE rowid=?", (i,)).fetchone()
        a = one("SELECT * FROM album WHERE id=?", r["aid"]) if r else None
        if a:
            out.append(a)
    return out

def artist_albums(pid, tw):
    """Dischi in cui suona questa persona e con queste parole nel titolo, dal piu' diffuso."""
    if sdb():
        mine = {r["rid"] for r in sdb().execute("SELECT rid FROM pc WHERE person=?", (pid,))}
        ids = []
        for r in sdb().execute("SELECT rowid i FROM fa WHERE fa MATCH ? ORDER BY rowid", (fts_query(" ".join(tw)),)) if mine else ():
            if r["i"] in mine:
                ids.append(r["i"])
                if len(ids) >= 40:
                    break
        return by_rid(ids)
    return q("""SELECT DISTINCT a.* FROM credit c JOIN album a ON a.id=c.album
                WHERE c.person=? AND c.kind IN ('leader','musician') ORDER BY a.versions DESC LIMIT 3000""", pid)

def smart_search(s, out):
    """'kind of blue miles davis' -> album di quell'artista; 'wynton kelly paul chambers' -> dischi insieme."""
    parts = [p for p in re.split(r"\s*(?:,|&|\+|/|\bcon\b|\bwith\b|\band\b|\by\b|\be\b)\s*", s, flags=re.I) if p.strip()]
    ws = _words(s)
    if len(ws) < 2:
        return
    splits = []
    if len(parts) == 2:
        splits.append((_words(parts[0]), _words(parts[1])))
    for i in range(1, len(ws)):
        splits.append((ws[:i], ws[i:]))
    whole = any(_words(a["t"]) == ws for a in out["albums"][:10])
    me = person_named(ws)
    def exact(w):   # 'miles davis' e' un nome intero: 'miles' da solo non e' Butch Miles
        x = person_named(w)
        return None if x and me and len(w) < 2 and x["id"] != me["id"] else x
    if find_pair(splits, out, exact):
        return
    # nessuna coppia con i nomi scritti cosi': si riprova ammettendo una svista ('stan gets oscar peterson')
    slips = not (me or whole or len(ws) > 8 or any(person_named(x) and person_named(y) for x, y in splits))
    if slips and find_pair(splits, out, person_near) or find_by(splits, out, exact, whole) or not slips:
        return
    if not any(_words(clean(x["name"])) == ws for x in out["people"]):
        pa = _person_near(" ".join(ws))
        if pa:
            out["people"] = person_row(pa["id"]) + [x for x in out["people"] if x["id"] != pa["id"]]
            return
    if not out["albums"]:
        find_by(splits, out, lambda w: None if person_named(w) else _person_near(" ".join(w)), whole)

def person_row(pid):
    """Come una riga di people_named, con gli anni di attivita'."""
    y = sdb().execute("SELECT min(y) y0, max(y) y1 FROM pc WHERE person=?", (pid,)).fetchone()
    return [dict(r, y0=y["y0"], y1=y["y1"]) for r in q("SELECT id, name, instrument, n_albums FROM person WHERE id=?", pid)]

def find_pair(splits, out, named):
    """Due musicisti: incrocio. named = come si riconosce un nome."""
    for x, y in splits:
        if len(x) + len(y) < 2:
            continue
        pa = named(x)
        pb = named(y) if pa else None
        if pa and pb and pa["id"] != pb["id"]:
            if sdb():
                ids = [r["rid"] for r in sdb().execute("""SELECT x.rid FROM pc x CROSS JOIN pc y ON y.person=? AND y.rid=x.rid
                       WHERE x.person=? AND x.comp=0 ORDER BY x.y IS NULL, x.y""", (pb["id"], pa["id"]))]
                if ids:
                    out["pair"] = {"a": pa, "b": pb, "albums": [album_card(a) for a in by_rid(ids[:30])], "n": len(ids)}
                    return True
                continue
            r = api_pair({"a": [str(pa["id"])], "b": [str(pb["id"])]})
            if r["albums"]:
                out["pair"] = {"a": pa, "b": pb, "albums": r["albums"][:30], "n": len(r["albums"])}
                return True
    return False

def find_by(splits, out, named, whole):
    """Artista + titolo ('giant steps' e' gia' un titolo: non cercare un signor Giant)."""
    for x, y in splits:
        for who, tw in ((x, y), (y, x)):
            if whole and len(who) < 2:
                continue
            pa = named(who)
            if not pa or not tw:
                continue
            hits = [a for a in artist_albums(pa["id"], tw) if all(any(t.startswith(w) for t in _words(atitle(a))) for w in tw)]
            if hits:
                hits.sort(key=lambda a: ('"Unofficial Release"' in (a.get("formats") or ""), -(a["versions"] or 0)))
                top = [album_card(a) for a in hits[:12]]
                ids = {a["id"] for a in top}
                out["albums"] = top + [a for a in out["albums"] if a["id"] not in ids]
                out["by"] = pa
                return True
    return False

def rec_info(a):
    """Registrazione e uscita, separate: sessioni datate (MusicBrainz) oppure date lette nelle note del disco (Discogs)."""
    cut = lambda d: re.sub(r"(-00)+$", "", d or "")
    y = a["year"]
    ss = [x for x in J(a.get("sessions"), []) if re.match(r"\d{4}", x.get("d") or "")]
    recs = []
    if ss:
        span = [(x["d"], x.get("e") or x["d"]) for x in ss if not y or int(x["d"][:4]) <= y] or [(x["d"], x.get("e") or x["d"]) for x in ss]
    else:
        recs = recordings(a.get("notes"), y)
        span = [(r["d"], r["e"]) for r in recs]
    rel = a.get("released") or ""
    return {"rec": {"d": cut(min(x[0] for x in span)), "e": cut(max(x[1] for x in span))} if span else None,
            "recs": [{"d": cut(r["d"]), "e": cut(r["e"]), "x": r["x"]} for r in recs],
            "rel": cut(rel) if y and rel.startswith(str(y)) else (str(y) if y else "")}

def api_album(p):
    aid = p["id"][0]
    a = one("SELECT * FROM album WHERE id=?", aid)
    if not a:
        return None
    cr = q("""SELECT c.person, c.kind, c.role, c.cat, c.tracks, p.name, p.instrument FROM credit c
              LEFT JOIN person p ON p.id=c.person WHERE c.album=?""", aid)
    tr = q("SELECT pos,title,dur,composers,norm FROM track WHERE album=? ORDER BY n", aid)
    lead = real_leaders(a["leaders"])
    for i, t in enumerate(tr):
        t["i"] = i
        t["composers"] = [clean(x) for x in J(t["composers"], [])]
        if lineup.spoken(t["title"]):     # presentazioni, applausi: non c'e' un brano da aprire
            t["norm"], t["v"] = "", 0
            t["sp"] = 2 if lineup.MUSIC.search(t["title"]) else 1     # 2 = si parla sopra la musica
        elif t.get("norm"):
            tu = one("SELECT composers, n FROM tune WHERE norm=?", t["norm"])
            t["v"] = tu["n"] if tu else 0
            T = None if lineup.generic(t["norm"], t["title"]) else title_works(t["norm"])
            if T:
                i_, sure = T.pick(t["composers"], lead)
                if i_ >= 0:
                    t["w"] = T.W[i_][0]
                    if not t["composers"]:
                        t["composers"] = T.W[i_][0]
                        if not sure:
                            t["mb"] = 1
                if i_ != 0 or T.level < 2:     # il numero di versioni riguarda il titolo, non per forza questo brano
                    t["many"] = 1
            elif not t["composers"] and tu and not lineup.generic(t["norm"], t["title"]):
                t["composers"] = J(tu["composers"], [])    # indice degli autori non ancora pronto
    lineup.headings(tr)
    lineup.head_dates(tr, a["year"])
    pertrack = lineup.assign([c for c in cr if c["kind"] == "musician"], tr, POSITIONS.get(aid))
    mus, staff = {}, []
    for c in cr:
        if c["kind"] in ("leader", "musician") and c["person"] not in glead():
            m = mus.setdefault(c["person"], {"id": c["person"], "n": clean(c["name"]), "r": [], "c": [], "cat": c["instrument"] or "", "lead": False})
            if c["kind"] == "leader":
                m["lead"] = True
            elif c["role"]:
                txt = c["role"] + (" (" + c["tracks"] + ")" if c["tracks"] else "")
                if txt not in m["r"]:
                    m["r"].append(txt)
                    m["c"].append({"r": c["role"], "k": c["k"], **({"u": c["u"]} if c["u"] else {}), **({"out": 1} if c["out"] else {})})
                if c["cat"]:
                    m["cat"] = c["cat"]
        elif c["kind"] in ("producer", "engineer", "arranger", "conductor"):
            staff.append({"id": c["person"], "n": clean(c["name"]), "r": c["role"], "k": c["kind"]})
    tr, extra = split_reissue(a, tr)
    return {"id": a["id"], "t": atitle(a), "y": a["year"], "ry": 1 if a.get("ed") else 0, "released": a["released"], "leaders": leaders_of(a["leaders"]),
            "label": a["label"], "catno": a["catno"], "country": a["country"], "styles": J(a["styles"], []),
            "versions": a["versions"], "studios": J(a["studios"], []), "recorded": J(a["recorded"], []),
            "sessions": J(a.get("sessions"), []), **rec_info(a), "notes": a["notes"], "cv": a.get("cover"), "covers": J(a.get("covers"), []),
            "partial": a["id"] in PARTIAL, "mbid": a.get("mbid"), "discogs": ("https://www.discogs.com/master/" + a["id"][1:]) if a["id"][0] == "m" else ("https://www.discogs.com/release/" + a["id"][1:]),
            "musicians": sorted(mus.values(), key=lambda m: (not m["lead"])), "staff": staff, "tracks": tr, "extra": extra, "pertrack": bool(pertrack),
            "single": is_single(a), "parent": parent_album(a) if is_single(a) else None}

def collabs(pid):
    return q("""SELECT c2.person id, p.name n, p.instrument cat, p.n_albums na, count(DISTINCT c2.album) k
               FROM credit c1 JOIN credit c2 ON c1.album=c2.album AND c2.person<>c1.person AND c2.kind IN ('leader','musician')
               JOIN person p ON p.id=c2.person
               WHERE c1.person=? AND c1.kind IN ('leader','musician') AND c1.comp=0
                 AND c2.person NOT IN (SELECT gid FROM group_lead)
               GROUP BY c2.person ORDER BY k DESC, na DESC LIMIT 5000""", pid)

def api_stars(p):
    st = POOLS.get("stars") or []   # la primissima volta la lista si sta ancora preparando
    return {"people": random.sample(st, min(14, len(st)))}

def api_artist(p):
    pid = int(p["id"][0])
    if not one("SELECT id FROM person WHERE id=?", pid) and pid not in glead():
        return None
    if pid in glead():
        return {"redirect": glead()[pid]}
    allc = (p.get("all") or ["0"])[0] == "1"
    pe = one("SELECT * FROM person WHERE id=?", pid)
    if not pe:
        return None
    rows = q("""SELECT DISTINCT a.*, c.kind FROM credit c JOIN album a ON a.id=c.album
                WHERE c.person=? AND c.kind IN ('leader','musician') AND (c.comp=0 OR ? OR a.year<=?) ORDER BY a.year IS NULL, a.year""", pid, 1 if allc else 0, LP_ERA)
    if not allc:
        rows = [r for r in rows if not r["comp"] or r["kind"] == "leader" and early_lp(r)]
    led, side, seen = [], [], set()
    boot = (p.get("boot") or ["0"])[0] == "1"
    nboot = 0
    lead_ids = {r["id"] for r in rows if r["kind"] == "leader"}
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        if '"Unofficial Release"' in (r.get("formats") or ""):   # bootleg
            nboot += 1
            if not boot:
                continue
        (led if r["id"] in lead_ids else side).append(album_card(r))
    prod = q("""SELECT DISTINCT a.* FROM credit c JOIN album a ON a.id=c.album WHERE c.person=? AND c.kind='producer' ORDER BY a.year IS NULL, a.year""", pid)
    comp = q("""SELECT w.title, count(DISTINCT w.album) n, min(a.year) y FROM work w JOIN album a ON a.id=w.album
                WHERE w.name=? GROUP BY lower(w.title) ORDER BY n DESC LIMIT 400""", clean(pe["name"]))
    for c in comp:
        c["norm"] = norm_title(c["title"])
    pe["name"] = clean(pe["name"])
    ex = pextra(pid)
    pe["links"] = {**((cache_get("web1|%d" % pid) or {}).get("links") or {}), **(J(ex.get("links"), {}) or {}), **ABOUT.get(pid, {}).get("links", {})}
    pe["wk"] = bool(pe.get("qid") or pe.get("wikiurl") or ex.get("qid") or ex.get("wikiurl") or (cache_get("web1|%d" % pid) or {}).get("qid"))
    return {"p": pe, "led": led, "side": side, "collabs": [dict(c, n=clean(c["n"])) for c in collabs(pid)],
            "prod": [album_card(a) for a in prod], "comp": comp, "nboot": nboot}

def api_pair(p):
    a, b = int(p["a"][0]), int(p["b"][0])
    al = q("""SELECT DISTINCT al.* FROM credit x JOIN credit y ON x.album=y.album JOIN album al ON al.id=x.album
              WHERE x.person=? AND y.person=? AND x.kind IN ('leader','musician') AND y.kind IN ('leader','musician') AND x.comp=0
              ORDER BY al.year IS NULL, al.year""", a, b)
    common = []
    if len(al) > 1:
        ids = [x["id"] for x in al]
        common = q("""SELECT p.id, p.name n, count(DISTINCT c.album) k FROM credit c JOIN person p ON p.id=c.person
                      WHERE c.album IN (%s) AND c.person NOT IN (?,?) AND c.kind IN ('leader','musician')
                      GROUP BY p.id HAVING k=? ORDER BY p.n_albums DESC LIMIT 20""" % ",".join("?" * len(ids)), *ids, a, b, len(ids))
    return {"albums": [album_card(x) for x in al], "common": [dict(c, n=clean(c["n"])) for c in common]}

def api_label(p):
    name = p["n"][0]
    al = q("SELECT * FROM album WHERE label=? ORDER BY year LIMIT 2000", name)
    return {"n": name, "albums": [album_card(a) for a in al]}

def api_home(p):
    rare = q("SELECT * FROM rare ORDER BY random() LIMIT 3") if one("SELECT name FROM sqlite_master WHERE name='rare'") else []
    if POOLS.get("picks"):
        c = random.sample(POOLS["picks"][:SHOWN], min(60, len(POOLS["picks"][:SHOWN])))
        c.sort(key=lambda i: not os.path.exists(_img_path(i)))   # prima i dischi con la copertina gia' pronta
        picks = [a for a in (one("SELECT * FROM album WHERE id=?", i) for i in c[:12]) if a]
    else:   # primissimo avvio: qualche disco a caso, senza rileggere tutto il catalogo
        n = (one("SELECT max(rowid) n FROM album") or {}).get("n") or 0
        rows = [one("SELECT * FROM album WHERE rowid=?", random.randint(1, n)) for _ in range(150)] if n else []
        picks = sorted((a for a in rows if a and a["cover"] and not a["comp"]), key=lambda a: -(a["versions"] or 0))[:12]
    return {"picks": [album_card(a) for a in picks], "labels": POOLS.get("labels") or [], "rare": rare, "stats": POOLS.get("stats")}

WCACHE = {}
CACHE_DB = os.path.join(HERE, "cache.sqlite")
def cache_get(k):
    try:
        c = sqlite3.connect(CACHE_DB); c.execute("CREATE TABLE IF NOT EXISTS wiki(k TEXT PRIMARY KEY, v TEXT)")
        r = c.execute("SELECT v FROM wiki WHERE k=?", (k,)).fetchone(); c.close()
        return json.loads(r[0]) if r else None
    except Exception:
        return None
def cache_put(k, v):
    try:
        c = sqlite3.connect(CACHE_DB); c.execute("CREATE TABLE IF NOT EXISTS wiki(k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT OR REPLACE INTO wiki VALUES (?,?)", (k, json.dumps(v))); c.commit(); c.close()
    except Exception:
        pass

def cache_del(keys):
    try:
        c = sqlite3.connect(CACHE_DB); c.executemany("DELETE FROM wiki WHERE k=?", [(k,) for k in keys]); c.commit(); c.close()
    except Exception:
        pass

def http_json(url, timeout=8):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as r:
        return json.load(r)

def wp_summary(lg, title):
    try:
        d = http_json("https://%s.wikipedia.org/api/rest_v1/page/summary/%s" % (lg, urllib.parse.quote(title.replace(" ", "_"), safe="")))
        if d.get("type") == "standard":
            return d
    except Exception as e:
        wiki_failed(e)
    return None

def wiki_failed(e):
    """Wikipedia non ha risposto (diverso da "la voce non c'e'"): il risultato non va tenuto per sempre."""
    if not (isinstance(e, urllib.error.HTTPError) and e.code == 404):
        local.wikibusy = True

def commons(file, width=800):
    return "https://commons.wikimedia.org/wiki/Special:FilePath/%s?width=%d" % (urllib.parse.quote(file.replace(" ", "_")), width)


import unicodedata
def nkey(x):
    x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower()
    x = re.sub(r"\(.*?\)|\[.*?\]", " ", x).replace("&", "and")
    x = re.sub(r"^the\s+", "", x.strip())
    return re.sub(r"[^a-z0-9]+", "", x)

def title_ok(ours, theirs):
    a, b = nkey(ours), nkey(theirs)
    return len(a) >= 3 and len(b) >= 3 and (a == b or b.startswith(a) or a.startswith(b))

def name_ok(ours, theirs):
    a, b = nkey(ours), nkey(theirs)
    return len(a) >= 3 and (a == b or a in b or b in a)

def deezer(path):
    """API pubblica di Deezer (senza chiave). Riprova se si supera il limite di richieste."""
    for i in range(3):
        d = http_json("https://api.deezer.com/" + path)
        if isinstance(d, dict) and d.get("error", {}).get("code") == 4:
            time.sleep(1.2 * (i + 1)); continue
        return d
    return {}

COVER_RETRY = 7 * 86400      # una copertina introvabile si ricerca dopo una settimana
_source_off = {}             # fonte -> fino a quando lasciarla stare (troppe richieste)
_ALTERED = re.compile(r"\b(remix(es|ed)?|instrumentals?|karaoke|tribute|8d)\b", re.I)
_CLASSICAL = {"Classical", "Romantic", "Baroque", "Opera", "Modern", "Contemporary", "Renaissance", "Medieval", "Impressionist", "Neo-Classical", "Post-Modern"}

class SourceBusy(Exception):
    """La fonte non ha risposto: non vuol dire che la copertina non esista."""

def source_json(src, url):
    if _source_off.get(src, 0) > time.time():
        raise SourceBusy(src)
    try:
        d = deezer(url) if src == "deezer" else http_json(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        _source_off[src] = time.time() + (600 if e.code in (403, 429) else 20)
        raise SourceBusy(src)
    except Exception:
        raise SourceBusy(src)
    if src == "deezer" and (not d or "error" in d):
        if (d or {}).get("error", {}).get("code") == 800:   # "no data"
            return {}
        raise SourceBusy(src)
    return d

def cover_title_ok(names, ours, theirs):
    """Stesso titolo, non solo simile: "Pres" non e' "Pres and Teddy", un disco dal vivo non e' quello in studio."""
    if bool(matching._LIVE.search(ours)) != bool(matching._LIVE.search(theirs)) or (_ALTERED.search(theirs) and not _ALTERED.search(ours)):
        return False
    nm = matching.artist_names(names)
    who = frozenset(w for n in nm for w in n)
    return matching.score(matching.reduce(matching.forms(ours), nm), matching.reduce(matching.forms(theirs), nm), who) >= 3

def cover_artist_ok(names, theirs):
    if names == ["Various Artists"]:
        return matching.is_various(theirs)
    k = set(matching.artist_keys(theirs))
    return any(k & set(matching.artist_keys(n)) for n in names)

def cover_tracks(a, b):
    """Quanto coincidono le scalette (0-1), anche se una scrive "Nutcracker Suite: March" e l'altra "March". None = non si puo' dire."""
    a, b = {x for x in a if x}, {x for x in b if x}
    same = matching.same_tracks(a, b)
    if same is None or same >= .5:
        return same
    hit = lambda x, ys: any(x == y or (min(len(x), len(y)) > 4 and (x in y or y in x)) for y in ys)
    return min(sum(hit(x, b) for x in a) / len(a), sum(hit(y, a) for y in b) / len(b))

def lead_forms(name):
    """"Lester Young And His Orchestra" si cerca anche come "Lester Young"."""
    return list(dict.fromkeys(x.strip() for x in (name, matching._GRPN.sub("", matching._HIS.sub("", name))) if len(x.strip()) > 2))

def performers_ok(al, theirs):
    """Musica classica: conta chi suona, non solo il compositore."""
    return not al["classical"] or bool(al["who"]) and sum(any(cover_artist_ok([p], x) for x in theirs) for p in al["who"]) >= (min(2, len(al["who"])) if al["all"] else 1)

def find_cover(al, title):
    """Copertina da Deezer o Apple Music. Devono corrispondere artista, titolo e scaletta. -> (copertina o None, ha risposto tutto)"""
    names, sure = al["names"], True
    lead = names[0]
    def check(cands, tracks_of, by=None):
        n = 0
        for t, artist, res, ref in cands:
            if not (cover_artist_ok(names, artist) and cover_title_ok(names, title, t)):
                continue
            n += 1
            if n > 3:
                break
            theirs, people = tracks_of(ref)
            if not performers_ok(al, people + [artist, t]):
                continue
            same = cover_tracks(al["tracks"], {matching.track_key(x) for x in theirs})
            if (same >= .5) if same is not None else not al["ambiguous"]:
                return res
    def dz(ref):
        d = source_json("deezer", "album/%s" % ref)
        return [x["title"] for x in (d.get("tracks") or {}).get("data", [])], [x["name"] for x in d.get("contributors") or []]
    def ap(ref):
        r = source_json("apple", "https://itunes.apple.com/lookup?entity=song&id=%s" % ref).get("results", [])
        return [x["trackName"] for x in r if x.get("trackName")], [x.get("artistName") or "" for x in r]
    try:
        tries = [title] if lead == "Various Artists" else ['artist:"%s" album:"%s"' % (lead, title)] + ["%s %s" % (x, title) for x in lead_forms(lead)]
        for t in tries:
            r = check([(x.get("title") or "", (x.get("artist") or {}).get("name") or "", {"u": x["cover_big"], "xl": x["cover_xl"], "src": "deezer"}, x["id"])
                       for x in source_json("deezer", "search/album?limit=25&q=" + urllib.parse.quote(t)).get("data") or [] if x.get("cover_xl") and "/cover//" not in x["cover_xl"]], dz)
            if r:
                return r, True
    except SourceBusy:
        sure = False
    try:
        d = source_json("apple", "https://itunes.apple.com/search?entity=album&limit=25&term=" + urllib.parse.quote(lead_forms(lead)[-1] + " " + title))
        r = check([(x.get("collectionName") or "", x.get("artistName") or "", {"u": x["artworkUrl100"].replace("100x100bb", "600x600bb"), "xl": x["artworkUrl100"].replace("100x100bb", "1200x1200bb"), "src": "apple"}, x["collectionId"])
                   for x in d.get("results", []) if x.get("artworkUrl100") and x.get("collectionId")], ap)
        if r:
            return r, True
    except SourceBusy:
        sure = False
    return None, sure

_mblock, _mblast = threading.Lock(), [0.0]
def mb_cover(al, title):
    """Copertina dall'archivio di MusicBrainz, anche per i dischi non collegati nel catalogo. Al massimo una richiesta al secondo."""
    esc = lambda x: re.sub(r'[^\w\s\'.-]', " ", x).strip()
    query = urllib.parse.quote('artist:"%s" AND releasegroup:"%s"' % (esc(lead_forms(al["names"][0])[-1]), esc(title)))
    for k in range(3):   # MusicBrainz e' spesso occupato: tre tentativi
        with _mblock:
            time.sleep(max(0, _mblast[0] + 1.1 - time.time()))
            _mblast[0] = time.time()
        try:
            d = http_json("https://musicbrainz.org/ws/2/release-group?fmt=json&limit=15&query=" + query)
            break
        except Exception:
            time.sleep(1.5 * (k + 1))
    else:
        return None, False
    n = 0
    for g in d.get("release-groups", []):
        who = [x.get("name") or "" for x in g.get("artist-credit") or []]
        y = (g.get("first-release-date") or "")[:4]
        if not any(cover_artist_ok(al["names"], w) for w in who) or not cover_title_ok(al["names"], title, g.get("title") or ""):
            continue
        if not performers_ok(al, who):
            continue
        if not (al["year"] and y.isdigit() and abs(int(y) - al["year"]) <= 2):   # senza scaletta da confrontare, decide l'anno
            continue
        n += 1
        if n > 3:
            break
        base = "https://coverartarchive.org/release-group/%s/front-" % g["id"]
        try:
            if _fetch_img(base + "250"):
                return {"u": base + "250", "xl": base + "500", "src": "mb"}, True
        except urllib.error.HTTPError as e:
            if e.code != 404:
                return None, False
        except Exception:
            return None, False
    return None, True

def small_url(c):
    return ((c or {}).get("u") or "").replace("600x600bb", "300x300bb").replace("500x500-", "250x250-")

def cover_state(aid, deep=False, child=False):
    """-> (copertina o None, risposta certa). deep: prova anche MusicBrainz, piu' lento.
    Se una fonte non risponde la risposta non e' certa e si riprova dopo un'ora, invece di darla per introvabile."""
    key = "cover4|" + aid
    hit = cache_get(key)
    if hit and hit.get("u"):
        return hit, True
    if hit and (hit.get("deep") or not deep) and time.time() - hit["no"] < (COVER_RETRY if hit["sure"] else 3600):
        return None, hit["sure"]
    a = one("SELECT * FROM album WHERE id=?", aid)
    if not a:
        return None, True
    L = leaders_of(a["leaders"])
    names = list(dict.fromkeys(n for n in [x["n"] for x in L] + [clean(x["n"]) for x in J(a["leaders"], [])] if n))
    va = not names or matching.is_various(names[0])
    if va:   # raccolte di artisti vari: solo con la scaletta che corrisponde
        names, L = ["Various Artists"], []
    title = atitle(a)
    first = re.split(r"\s+/\s+", title)[0].strip()
    single, res, sure = is_single(a), None, True
    # stesso titolo e stesso leader nel nostro catalogo
    twins = [x for x in q("SELECT a.id, a.cover, a.title, a.year FROM credit c JOIN album a ON a.id=c.album WHERE c.person=? AND c.kind='leader' AND a.id<>? ORDER BY a.versions DESC LIMIT 2000", L[0]["id"] if L else -1, aid)
             if nkey(x["title"]) and nkey(x["title"]) in (nkey(title), nkey(first))]
    al = {"names": names, "year": a["year"], "ambiguous": va or bool(twins), "classical": bool(_CLASSICAL & set(J(a["styles"], [])[:1])),
          "tracks": {matching.track_key(t["title"]) for t in q("SELECT title FROM track WHERE album=?", aid)}}
    al["all"] = len(L) > 1   # leader dopo il compositore, altrimenti i musicisti accreditati
    al["who"] = [x["n"] for x in L[1:]] or [clean(r["name"]) for r in (q("SELECT DISTINCT p.name FROM credit c JOIN person p ON p.id=c.person WHERE c.album=? AND c.kind IN ('musician','conductor') LIMIT 20", aid) if al["classical"] else [])]
    def ours(x, c):
        return {"u": c["u"], "xl": c["xl"], "src": "album", "from": {"id": x["id"], "t": atitle(x)}}
    if single and not child:   # un singolo prende la copertina dell'album da cui viene
        for x in parent_rows(a)[:3]:
            if x.get("cover"):
                res = ours(x, {"u": x["cover"].replace("front-500", "front-250"), "xl": x["cover"]})
            else:
                c, ok = cover_state(x["id"], deep, True)
                sure = sure and ok
                res = ours(x, c) if c else None
            if res:
                break
    if not res:
        for x in twins:
            if x["cover"] and x["year"] and a["year"] and abs(x["year"] - a["year"]) <= 2:
                res = ours(x, {"u": x["cover"].replace("front-500", "front-250"), "xl": x["cover"]})
                break
    for t in dict.fromkeys([title, first]):
        if not res:
            res, ok = find_cover(al, t)
            sure = sure and ok
    if not res and deep:
        for t in dict.fromkeys([title, first]):
            if not res:
                res, ok = mb_cover(al, t)
                sure = sure and ok
    cache_put(key, res or {"no": time.time(), "sure": sure, "deep": deep})
    return res, bool(res) or sure

def api_cover(p):
    aid = p["id"][0]
    if not re.match(r"^[a-z]\d{1,12}$", aid):
        return None
    c = cover_state(aid, bool(p.get("deep")))[0]
    if c:   # trovata adesso: anche negli elenchi non risulta piu' introvabile
        try:
            os.remove(_img_path(aid)[:-4] + ".no")
        except OSError:
            pass
    return c

def http_text(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15", "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(600000).decode("utf-8", "replace")

def our_titles(pid):
    return [r["title"] for r in q("""SELECT DISTINCT a.title FROM credit c JOIN album a ON a.id=c.album
                                     WHERE c.person=? AND c.kind IN ('leader','musician') AND a.comp=0 LIMIT 400""", pid)]

class NetBusy(Exception):
    pass

def apple_page_photo(apple_id, ours=None):
    """Foto ufficiale dalla pagina Apple Music: solo se è un ritratto dell'artista (AMCArtistImages), mai la copertina di un album."""
    try:
        h = http_text("https://music.apple.com/us/artist/%s" % apple_id)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 503):
            raise NetBusy()
        return None
    url = None
    try:  # il ritratto nell'intestazione della pagina artista
        sd = json.loads(re.search(r'<script[^>]+id="serialized-server-data"[^>]*>(.*?)</script>', h, re.S).group(1))["data"]
        sd = sd[0]["data"] if isinstance(sd, list) else sd
        head = sd["sections"][0]["items"][0]
        for k in ("artwork", "circleArtwork"):
            u = ((head.get(k) or {}).get("dictionary") or {}).get("url")
            if u and "AMCArtistImages" in u:
                url = u.replace("{w}x{h}{c}.{f}", "1000x1000cc.jpg"); break
    except Exception:
        pass
    if not url:
        m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', h) or re.search(r'<meta[^>]+content="([^"]+)"[^>]+property="og:image"', h)
        if m and "AMCArtistImages" in m.group(1):
            url = re.sub(r"/\d+x\d+[a-z]*(-\d+)?\.(jpg|jpeg|png|webp)$", "/1000x1000cc.jpg", m.group(1))
    if not url:
        return None
    if ours is not None:
        page = nkey(re.sub(r"<[^>]+>", " ", h))
        if not any(len(nkey(o)) >= 8 and nkey(o) in page for o in ours):
            return None
    return url

def apple_photo(pid, name):
    pe = person_full(pid) or {}
    ours = [t for t in our_titles(pid) if tkey(t) not in _COMMON_T and tkey(t) != tkey(name)]
    if pe.get("apple"):
        ph = apple_page_photo(pe["apple"], ours)
        if ph:
            return ph
    try:
        res = http_json("https://itunes.apple.com/search?entity=musicArtist&limit=10&term=" + urllib.parse.quote(name)).get("results", [])
    except urllib.error.HTTPError as e:
        if e.code in (403, 429, 503):
            raise NetBusy()
        return None
    for a in [x for x in res if nkey(x.get("artistName")) == nkey(name)][:3]:
        ph = apple_page_photo(a["artistId"], ours)
        if ph:
            return ph
    return None

def tkey(x):
    """Titolo ridotto a lettere e cifre, in qualunque alfabeto."""
    x = unicodedata.normalize("NFKD", re.sub(r"\(.*?\)|\[.*?\]", " ", x or "")).casefold()
    return "".join(c for c in x if c.isalnum())

_COMMON_T = {tkey(x) for x in ("Solo", "Live", "Reflections", "Greatest Hits", "The Best Of", "Best Of", "Christmas", "Christmas Songs", "Collection", "The Collection", "Anthology", "Duets", "Trio", "Quartet",
                               "Home", "Changes", "Dreams", "Together", "Untitled", "Singles", "Remixes", "Blue", "Love", "Unplugged", "The Album", "Portrait", "First Album", "Debut")}
def same_artist(name, ours, theirs):
    """Quanti dischi della loro pagina sono anche nostri: 0 se non bastano a dire che e' la stessa persona e non un omonimo."""
    skip = _COMMON_T | {tkey(name), ""}
    a, b = {tkey(x) for x in ours} - skip, {tkey(x) for x in theirs} - skip
    exact = a & b
    near = {y for y in b - exact if len(y) >= 8 and any(len(x) >= 8 and (x.startswith(y) or y.startswith(x)) for x in a)}
    n = len(exact) + len(near)
    if n == 1 and not (exact and (len(b) <= 10 or len(next(iter(exact))) >= 8)):   # un solo titolo corto in una pagina lunga puo' essere un caso
        return 0
    return n

def deezer_albums(i):
    out, path = [], "artist/%s/albums?limit=200" % i
    for _ in range(5):
        d = deezer(path)
        if "data" not in d:
            if (d.get("error") or {}).get("code") == 800:   # pagina che non esiste piu'
                break
            raise NetBusy()   # senza l'elenco dei dischi non si puo' escludere una copertina o un omonimo
        out += d["data"]
        if not d.get("next"):
            break
        path = d["next"].split("api.deezer.com/", 1)[-1]
    return out

def deezer_photo(pid, name):
    """Foto artista da Deezer, solo dalla pagina che ha i nostri stessi dischi. Neanche il collegamento di MusicBrainz basta:
    Deezer divide le pagine degli omonimi, e il vecchio indirizzo puo' essere rimasto all'altro (Barry Harris)."""
    pe, ours = person_full(pid) or {}, our_titles(pid)
    best, seen, linked = (0, None), set(), None
    def look(c):
        """Guarda i dischi di una pagina; restituisce la sua foto, se e' un ritratto."""
        nonlocal best
        if not c or not c.get("id") or c["id"] in seen:
            return
        seen.add(c["id"])
        albs = deezer_albums(c["id"])
        n = same_artist(name, ours, [x.get("title") for x in albs])
        u = c.get("picture_xl") or ""
        m = re.search(r"/artist/([0-9a-f]+)/", u)
        # chi non ha caricato un ritratto si ritrova la copertina di un suo disco: si scarta
        u = u if m and not any(x.get("md5_image") == m.group(1) for x in albs) else None
        if n > best[0]:
            best = (n, u)
        return u
    if pe.get("deezer"):
        linked = look(deezer("artist/%s" % pe["deezer"]))
    if best[0] < 2:
        same = [c for c in (deezer("search/artist?limit=25&q=" + urllib.parse.quote(name)).get("data") or []) if tkey(c.get("name")) == tkey(name)]
        for c in same[:3]:
            look(c)
        # nessun disco in comune (titoli scritti in un altro modo): la pagina collegata vale solo se di quel nome ce n'e' uno solo, su Deezer e nel catalogo
        if not best[0] and linked and not [c for c in same if str(c["id"]) != str(pe["deezer"])] and not namesakes(pid, name):
            return linked
    return best[1]

def namesakes(pid, name):
    """Altre persone del catalogo con lo stesso nome."""
    return [i for i in fts("fp", "pid", name, 80) if i != pid and i not in glead() and tkey(pname(i)) == tkey(name)]

def find_photo(pid, name):
    """Il ritratto dalle fonti musicali -> (indirizzo, qualcuno non ha risposto)."""
    busy = False
    for f in (apple_photo, deezer_photo):
        try:
            u = f(pid, name)
            if u:
                return u, False
        except NetBusy:
            busy = True
        except urllib.error.HTTPError as e:
            busy = busy or e.code in (403, 429) or e.code >= 500
        except (urllib.error.URLError, OSError):
            busy = True
        except Exception as e:
            print("Foto di %s (%s): %r" % (name, f.__name__, e), flush=True)
    return None, busy

# ---------------------------------------------------------------- copertine tenute sul server
IMG_DIR = os.path.join(HERE, "imgcache")
_imgsem, _imglock, _imgbusy = threading.Semaphore(16), threading.Lock(), {}
IMGQ = queue.PriorityQueue()

def _img_path(aid):
    return os.path.join(IMG_DIR, aid[-2:], aid + ".jpg")

def _fetch_img(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        b = r.read(3000001)
        return b if 200 < len(b) <= 3000000 and (r.headers.get("Content-Type") or "").startswith("image/") else None

def cover_bytes(aid):
    """Copertina piccola: dal disco del server; la prima volta la scarica (MusicBrainz, poi Deezer/Apple)."""
    if not re.match(r"^[a-z]\d{1,12}$", aid or ""):
        return None
    f = _img_path(aid)
    if os.path.exists(f):
        if os.path.getmtime(f) < rules_since():   # trovata con i vecchi controlli: si mostra subito e si ricontrolla con calma
            deep_want(aid)
        return open(f, "rb").read()
    no = f[:-4] + ".no"
    if os.path.exists(no) and os.path.getmtime(no) > max(rules_since(), time.time() - COVER_RETRY):
        return None
    with _imglock:
        lk = _imgbusy.setdefault(aid, threading.Lock())
    try:
        with lk:
            if os.path.exists(f):
                return open(f, "rb").read()
            a = one("SELECT id, cover FROM album WHERE id=?", aid)
            if not a:
                return None
            b, net = None, False
            with _imgsem:
                if a["cover"]:
                    try:
                        b = _fetch_img(a["cover"].replace("front-500", "front-250"))
                    except urllib.error.HTTPError as e:
                        net = e.code == 429 or e.code >= 500
                    except Exception:
                        net = True
                if not b:
                    try:
                        c, sure = cover_state(aid)
                        net = net or not sure
                        u = small_url(c)
                        if u and u != (a["cover"] or "").replace("front-500", "front-250"):
                            b = _fetch_img(u)
                    except Exception:
                        net = True
            os.makedirs(os.path.dirname(f), exist_ok=True)
            if b:
                with open(f + ".tmp", "wb") as o:
                    o.write(b)
                os.replace(f + ".tmp", f)
            elif not net:
                open(no, "w").close()
            if not b:
                deep_want(aid)
            return b
    finally:
        with _imglock:
            _imgbusy.pop(aid, None)

_RULES = []
def rules_since():
    """Da quando valgono i controlli attuali: le copertine cercate prima vanno ricontrollate."""
    if not _RULES:
        f = os.path.join(IMG_DIR, ".controlli4")
        os.makedirs(IMG_DIR, exist_ok=True)
        if not os.path.exists(f):
            open(f, "w").close()
        _RULES.append(os.path.getmtime(f))
    return _RULES[0]

def cover_checked(aid):
    """Falso se la copertina salvata e' in attesa di essere ricontrollata: il telefono non deve tenerla a lungo."""
    try:
        return os.path.getmtime(_img_path(aid)) >= rules_since()
    except OSError:
        return False

DEEPQ, _deepset = queue.Queue(400), set()
def deep_want(aid):
    """Mette in coda la ricerca piu' lenta. Solo dischi che qualcuno sta guardando, uno alla volta."""
    with _imglock:
        if aid in _deepset or DEEPQ.full():
            return
        if not _deepset:
            _deepset.add("")
            threading.Thread(target=deep_worker, daemon=True).start()
        _deepset.add(aid)
        DEEPQ.put_nowait(aid)

def deep_worker():
    while True:
        aid = DEEPQ.get()
        wait_quiet()
        try:
            deep_check(aid)
        except Exception as e:
            print("Copertina", aid, e, flush=True)
        with _imglock:
            _deepset.discard(aid)
        time.sleep(1.5)

def deep_check(aid):
    f, no = _img_path(aid), _img_path(aid)[:-4] + ".no"
    a = one("SELECT cover FROM album WHERE id=?", aid)
    if a and a["cover"] and os.path.exists(f):   # copertina propria del disco: gia' giusta
        os.utime(f)
        return
    c, sure = cover_state(aid, True)
    b = _fetch_img(small_url(c)) if c else None
    if b:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f + ".tmp", "wb") as o:
            o.write(b)
        os.replace(f + ".tmp", f)
        if os.path.exists(no):
            os.remove(no)
    elif sure and not c and os.path.exists(f):   # era di un altro disco: meglio nessuna copertina
        os.remove(f)
        open(no, "w").close()

def img_want(ids, prio=1):
    for i in ids:
        if not os.path.exists(_img_path(i)):
            IMGQ.put((prio, i))

def img_worker():
    while True:
        _, aid = IMGQ.get()
        wait_quiet(60)
        try:
            cover_bytes(aid)
        except Exception:
            pass
        time.sleep(1)

SHOWN = 800   # dischi tra cui sceglie la Home: cambiano a ogni avvio, cosi' le loro copertine fanno in tempo a essere pronte
def prewarm():
    """In sottofondo e con calma: copertine della Home, delle librerie degli utenti, poi dei dischi piu' diffusi."""
    for _ in range(2):
        threading.Thread(target=img_worker, daemon=True).start()
    try:
        img_want(POOLS.get("picks", [])[:SHOWN], 0)
        img_want(social.saved_ids(), 1)
        img_want(POOLS.get("top", []), 5)
    except Exception as e:
        print("Copertine in anticipo:", e, flush=True)

# ---------------------------------------------------------------- siti ufficiali, social e profili (people.sqlite)
PEOPLE_DB = os.path.join(HERE, "people_v1.sqlite")
PEOPLE_URL = "https://raw.githubusercontent.com/nutsguitar/discopedia/main/data/people_v1.sqlite.gz."
def get_people():
    """Scarica da GitHub, una volta sola, i collegamenti degli artisti."""
    if os.path.exists(PEOPLE_DB):
        return
    import gzip
    print("Scarico siti e social degli artisti...", flush=True)
    tmp = PEOPLE_DB + ".gz"
    with open(tmp, "wb") as o:
        for k in range(20):
            try:
                with urllib.request.urlopen(PEOPLE_URL + "%02d" % k, timeout=120) as r:
                    shutil.copyfileobj(r, o, 1 << 20)
            except urllib.error.HTTPError as e:
                if e.code == 404 and k:
                    break
                raise
    with gzip.open(tmp) as f, open(PEOPLE_DB + ".tmp", "wb") as o:
        shutil.copyfileobj(f, o, 1 << 20)
    os.remove(tmp)
    os.replace(PEOPLE_DB + ".tmp", PEOPLE_DB)
    print("Siti e social pronti.", flush=True)

def pextra(pid):
    if not os.path.exists(PEOPLE_DB):
        return {}
    if not hasattr(local, "pp"):
        local.pp = sqlite3.connect("file:%s?mode=ro" % PEOPLE_DB, uri=True, check_same_thread=False)
        local.pp.row_factory = sqlite3.Row
    r = local.pp.execute("SELECT * FROM p WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else {}

POSITIONS = {}   # da extra.json: dischi con i crediti numerati su un'altra edizione, corrispondenza controllata a mano
ABOUT, PARTIAL = {}, set()   # da extra.json: siti, social e foto controllati a mano; dischi di cui non si conosce tutta la formazione
def load_about():
    try:
        X = json.load(open(os.path.join(HERE, "extra.json"), encoding="utf-8"))
        ABOUT.update({int(k): v for k, v in X.get("about", {}).items()})
        POSITIONS.update({k: v["map"] for k, v in X.get("positions", {}).items()})
        PARTIAL.update(a["id"] for a in X["albums"] if a.get("partial"))
    except (OSError, ValueError, KeyError) as e:
        print("Siti e foto controllati a mano non caricati:", e, flush=True)

def person_full(pid):
    """Persona del catalogo, completata con profilo e collegamenti."""
    pe = one("SELECT * FROM person WHERE id=?", pid)
    if pe:
        web = cache_get("web1|%d" % pid) or {}
        for src in (pextra(pid), {k: web.get(k) for k in ("qid", "wikiurl")}):
            for k, v in src.items():
                if k != "id" and v and not pe.get(k):
                    pe[k] = v
        pe["links"] = {**(web.get("links") or {}), **(J(pe.get("links"), {}) or {}), **ABOUT.get(pid, {}).get("links", {})}
    return pe

WEB_AGAIN = 30 * 86400
_LINK_HOST = [("ig", r"(^|\.)instagram\.com$"), ("fb", r"(^|\.)facebook\.com$"), ("yt", r"(^|\.)youtube\.com$"), ("x", r"(^|\.)(twitter|x)\.com$"), ("tt", r"(^|\.)tiktok\.com$"),
              ("bs", r"(^|\.)bsky\.app$"), ("bc", r"(^|\.)bandcamp\.com$"), ("sc", r"(^|\.)soundcloud\.com$")]
def link_kind(u):
    host = (urllib.parse.urlsplit(u).hostname or "").lower()
    return next((k for k, rx in _LINK_HOST if re.search(rx, host)), None)

def mb_get(path):
    """MusicBrainz: al massimo una richiesta al secondo in tutto il server. None = non c'e'."""
    with _mblock:
        time.sleep(max(0, _mblast[0] + 1.1 - time.time()))
        _mblast[0] = time.time()
    try:
        return http_json("https://musicbrainz.org/ws/2/" + path)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise

def mb_links(pid):
    """Sito, social e voce Wikidata dalla scheda MusicBrainz collegata proprio a questa scheda Discogs: mai per nome."""
    d = mb_get("url?fmt=json&inc=artist-rels&resource=" + urllib.parse.quote("https://www.discogs.com/artist/%d" % pid, safe=""))
    ids = {r["artist"]["id"] for r in (d or {}).get("relations", []) if r.get("artist")}
    if len(ids) != 1:   # nessuna scheda, o piu' di una: meglio niente che il sito di un altro
        return {}, None
    links, qid = {}, None
    for r in (mb_get("artist/%s?fmt=json&inc=url-rels" % ids.pop()) or {}).get("relations", []):
        u = (r.get("url") or {}).get("resource") or ""
        if r.get("ended") or not re.match(r"https?://", u):
            continue
        if r["type"] == "official homepage":
            links.setdefault("site", u)
        elif r["type"] == "wikidata":
            qid = u.rsplit("/", 1)[-1]
        elif link_kind(u):
            links.setdefault(link_kind(u), u)
    return links, qid

WD_LINKS = (("P856", "site", "%s"), ("P2003", "ig", "https://www.instagram.com/%s"), ("P2013", "fb", "https://www.facebook.com/%s"), ("P2397", "yt", "https://www.youtube.com/channel/%s"),
            ("P2002", "x", "https://x.com/%s"), ("P7085", "tt", "https://www.tiktok.com/@%s"), ("P3040", "sc", "https://soundcloud.com/%s"))
def wd_links(claims):
    """Sito e social da Wikidata: solo quelli ancora validi, prima il preferito."""
    out = {}
    for prop, k, form in WD_LINKS:
        ok = [c for c in claims.get(prop) or [] if c.get("rank") != "deprecated" and "P582" not in (c.get("qualifiers") or {})]
        ok.sort(key=lambda c: c.get("rank") != "preferred")
        for c in ok:
            v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(v, str) and (k != "site" or re.match(r"https?://", v)):
                out[k] = form % (v if k == "site" else urllib.parse.quote(v, safe="/"))
                break
    return out

def api_web(p):
    """Sito, social e voce Wikidata di chi nel catalogo non li ha: MusicBrainz e Wikidata. Solo quando qualcuno apre la pagina."""
    pid = int((p.get("id") or ["0"])[0] or 0)
    pe = person_full(pid)
    if not pe:
        return None
    had = (pe.get("qid"), pe.get("wikiurl"))
    key = "web1|%d" % pid
    hit = cache_get(key)
    if (not pe["links"].get("site") or not any(had)) and (hit is None or time.time() - hit["ts"] > WEB_AGAIN):
        res, sure = {"ts": int(time.time()), "links": {}}, True
        qid = pe.get("qid")
        try:
            if pid < 800000000:   # da qui in su sono persone aggiunte a mano, senza scheda Discogs
                res["links"], q2 = mb_links(pid)
                qid = qid or q2
            if qid and re.fullmatch(r"Q\d+", qid):
                e = http_json("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=claims&ids=" + qid)["entities"][qid]
                res["links"] = {**wd_links(e.get("claims") or {}), **res["links"]}
                res["qid"] = qid
        except Exception:
            sure = False   # rete occupata: si riprova alla prossima visita
        if sure or res["links"]:
            if not sure:
                res["ts"] -= WEB_AGAIN - 86400
            cache_put(key, res)
        pe = person_full(pid)
        if (pe.get("qid"), pe.get("wikiurl")) != had:   # ora si sa quale voce leggere: foto e bio si rifanno
            for lg in ("it", "en", "es"):
                WCACHE.pop("v8|%d|%s" % (pid, lg), None)
            cache_del(["v8|%d|%s" % (pid, lg) for lg in ("it", "en", "es")])
    return {"links": pe["links"], "more": (pe.get("qid"), pe.get("wikiurl")) != had}

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def safe_url(u):
    """Solo pagine web pubbliche: mai indirizzi interni del server."""
    import ipaddress, socket
    x = urllib.parse.urlsplit(u)
    if x.scheme not in ("http", "https") or not x.hostname or x.port not in (None, 80, 443):
        raise ValueError("url")
    for i in socket.getaddrinfo(x.hostname, None):
        if not ipaddress.ip_address(i[4][0].split("%")[0]).is_global:
            raise ValueError("ip")

BIO_LINK = r"(full |short |official |my |the |la |mi )?(bio|bios|biography|biografia|biographie|biografie|about|about me|about us|about the artist|chi sono|la storia|sobre mi|acerca de|artist bio)"
_BIO_ID = r"(bio|biography|biografia|biographie|about|aboutme|about-me|chi-sono|sobre-mi)"
_BIO_NO = re.compile(r"cookie|privacy|copyright|©|all rights reserved|tutti i diritti|newsletter|subscribe|javascript|lorem ipsum|add to cart|password", re.I)

def site_page(u):
    """Una pagina del sito ufficiale: indirizzo finale e testo HTML."""
    safe_url(u)
    op = urllib.request.build_opener(_SafeRedirect())
    with op.open(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (compatible; %s)" % UA, "Accept": "text/html"}), timeout=8) as r:
        if "html" not in (r.headers.get("Content-Type") or "html"):
            raise ValueError("tipo")
        raw = r.read(500000)
        m = re.search(rb"charset=[\"']?([\w-]+)", raw[:3000])
        try:
            h = raw.decode((r.headers.get_content_charset() or (m.group(1).decode() if m else "utf-8")), "replace")
        except LookupError:
            h = raw.decode("utf-8", "replace")
        return r.geturl(), h

from html.parser import HTMLParser
class Page(HTMLParser):
    """Una pagina web letta una volta sola, dall'inizio alla fine: titolo, descrizioni, collegamenti, immagini e testo a blocchi."""
    SKIP = {"script", "style", "noscript", "svg", "form", "select", "template"}
    BLOCK = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "table", "tr", "td", "header", "footer", "main", "aside", "figure", "figcaption", "blockquote", "nav"}
    def __init__(self, h):
        super().__init__(convert_charrefs=True)
        self.meta, self.links, self.imgs, self.blocks, self.marks = {}, [], [], [], []
        self.title, self.buf, self.off, self.nav, self.a, self.br, self.intitle, self.tag = "", [], None, 0, None, 0, False, ""
        try:
            self.feed(h); self.close()
        except (AssertionError, ValueError):   # pagina scritta male: si tiene cio' che si e' letto
            pass
        self.cut()
    def cut(self):
        x = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        self.buf = []
        if x:
            self.blocks.append((self.tag, x))
    def handle_starttag(self, tag, attrs):
        if self.off:
            return
        if tag in self.SKIP:
            self.off = tag
            return
        d = {k: v or "" for k, v in attrs}
        if tag == "meta":
            n = (d.get("property") or d.get("name") or "").lower()
            if n and "content" in d:
                self.meta.setdefault(n, d["content"].strip())
        elif tag == "img":
            self.imgs.append((d.get("src") or "", d.get("alt") or ""))
        elif tag == "a" and d.get("href"):
            self.a = [d["href"].strip(), []]
        elif tag == "title":
            self.intitle = not self.title
        if tag == "br":
            self.br += 1
            self.buf.append(" ")
            if self.br > 1:
                self.cut()
        elif tag in self.BLOCK:
            self.cut()
            self.tag = tag
        if tag == "nav":
            self.nav += 1
        for k in ("id", "name"):
            if d.get(k) and tag != "meta":
                self.marks.append((d[k].lower(), len(self.blocks)))
    def handle_endtag(self, tag):
        if self.off:
            if tag == self.off:
                self.off = None
            return
        if tag == "a" and self.a:
            self.links.append((self.a[0], " ".join(_words("".join(self.a[1])[:200]))))
            self.a = None
        elif tag == "title":
            self.intitle = False
        elif tag in self.BLOCK:
            self.cut()
            self.tag = ""
        if tag == "nav":
            self.nav = max(0, self.nav - 1)
    def handle_data(self, x):
        if self.off:
            return
        if self.intitle:
            self.title += x
            return
        if self.a and len(self.a[1]) < 50:
            self.a[1].append(x)
        if x.strip():
            self.br = 0
        if not self.nav:
            self.buf.append(x)

def bio_text(pg, name, frag=None, whole=False):
    """Le prime frasi della biografia. Parte dalla sezione indicata (#bio) o dal titolo "Biografia"; whole = tutta la pagina e' la biografia."""
    at = next((i for m, i in pg.marks if frag and m == frag.lower()), None)
    if at is None and not whole:
        at = next((i for m, i in pg.marks if re.fullmatch(_BIO_ID, m)), None)
        if at is None:
            at = next((i for i, (tag, x) in enumerate(pg.blocks) if re.fullmatch("h[1-4]", tag) and len(x) < 60 and re.fullmatch(BIO_LINK, " ".join(_words(x)))), None)
        if at is None:
            return None
    last, out = set(_words(name)[-1:]), []
    for tag, x in pg.blocks[at or 0:]:
        if len(x) < 80 or _BIO_NO.search(x) or not re.search(r"[.!?…]", x):
            if out:
                break
            continue
        if not out and not (last & set(_words(x[:3000]))):   # la biografia comincia dove si parla dell'artista
            continue
        out.append(x[:3000])
        if sum(map(len, out)) > 450:
            break
    x = " ".join(out)
    if len(x) > 450:   # un estratto, non tutto il testo: e' dell'artista
        cut = [m.end() for m in re.finditer(r"[.!?…][\"”»)]*(?=\s+[A-ZÀ-Þ\"“«])", x[:450])]
        x = x[:cut[-1]] if cut and cut[-1] > 150 else x[:450].rsplit(" ", 1)[0] + "…"
    return x or None

def site_photo(pg, base, name):
    """Ritratto dal sito ufficiale: solo se il nome del file o la descrizione dicono che e' l'artista."""
    nm = "".join(_words(name))
    if len(nm) < 5:
        return None
    cands = [(pg.meta.get("og:image"), pg.meta.get("og:image:alt") or "")] + pg.imgs[:80]
    for u, alt in cands:
        u = urllib.parse.urljoin(base, (u or "").strip())
        x = urllib.parse.urlsplit(u)
        if x.scheme != "https" or not re.search(r"\.(jpe?g|png|webp)$", x.path, re.I):
            continue
        txt = alt + " " + urllib.parse.unquote(x.path.rsplit("/", 1)[-1])
        if nm in "".join(_words(txt)) and not re.search(r"logo|icon|cover|album|artwork|copertina|poster|flyer|banner|\bcd\b", txt, re.I):
            return u
    return None

def api_site(p):
    """Estratto e pagina della biografia dal sito ufficiale; solo se il sito parla davvero dell'artista."""
    pid = int((p.get("id") or ["0"])[0] or 0)
    pe = person_full(pid)
    site = ((pe or {}).get("links") or {}).get("site")
    if not site:
        return None
    key = "site2|%d" % pid
    hit = cache_get(key)
    if hit is not None and hit.get("site") == site and time.time() - hit.get("ts", 0) < (86400 if hit.get("err") else 30 * 86400):
        return hit
    name = clean(pe["name"])
    res = {"ts": int(time.time()), "site": site}
    try:
        base, h = site_page(site)
        pg = Page(h)
        title = re.sub(r"\s+", " ", pg.title).strip()
        body = " ".join(x for _, x in pg.blocks)
        d = re.sub(r"\s+", " ", pg.meta.get("description") or pg.meta.get("og:description") or "").strip()
        squash = lambda x: "".join(_words(x))
        nm = _words(name)
        about = squash(title + " " + d + " " + pg.meta.get("og:title", "") + " " + body[:60000])
        res["ok"] = bool(nm) and (squash(name) in about or (len(nm) > 1 and len(nm[-1]) > 3 and nm[-1] in about and nm[0] in about))
        if res["ok"]:
            if len(d) > 60 and not re.search(r"wix|squarespace|just another wordpress|coming soon|lorem", d, re.I):
                res["d"] = d if len(d) <= 220 else d[:220].rsplit(" ", 1)[0] + "…"
            ph = site_photo(pg, base, name)
            if ph:
                res["img"] = ph
            for href, tx in pg.links:
                if re.fullmatch(BIO_LINK, tx):
                    u = urllib.parse.urljoin(base, href)
                    if urllib.parse.urlsplit(u).scheme in ("http", "https"):
                        res["bio"] = u
                        break
            page, frag = urllib.parse.urldefrag(res.get("bio") or base)
            if page.rstrip("/") == urllib.parse.urldefrag(base)[0].rstrip("/"):   # sito di una pagina sola: la biografia e' una sezione
                x = bio_text(pg, name, frag)
            else:
                try:
                    x = bio_text(Page(site_page(page)[1]), name, frag or None, whole=True)
                except Exception:   # la pagina della biografia non si apre: resta la descrizione del sito
                    x = None
            if x:
                res["x"] = x
    except Exception as e:
        res["err"] = type(e).__name__
        if isinstance(e, (urllib.error.HTTPError,)) and e.code in (401, 403, 405, 406, 429, 503):
            res["ok"] = True   # il sito c'e', ma non si lascia leggere da un programma
    cache_put(key, res)
    return res

def api_wiki(p):
    """Foto e biografia di un artista."""
    pid = int((p.get("id") or ["0"])[0] or 0)
    res = _wiki(p)
    ph = ABOUT.get(pid, {}).get("photo")
    if not ph and not (res or {}).get("img"):   # nessun ritratto altrove: quello del sito ufficiale, se e' gia' stato letto
        ph = (cache_get("site2|%d" % pid) or {}).get("img")
    if not ph:
        return res
    res = {k: v for k, v in (res or {}).items() if k != "fit"}
    return dict(res, img=ph)

WAGAIN = {}
def _wiki(p):
    """Foto e biografia: Wikidata (collegato da MusicBrainz) e Wikipedia nella lingua scelta; ripiego sulla scheda Discogs."""
    lang = (p.get("lang") or ["it"])[0]
    pid = int((p.get("id") or ["0"])[0] or 0)
    pe = person_full(pid) if pid else None
    if not pe:
        return None
    key, old = "v8|%d|%s" % (pid, lang), "v7|%d|%s" % (pid, lang)
    if key in WCACHE and time.time() < WAGAIN.get(key, float("inf")):
        return WCACHE[key]
    local.wikibusy = False
    hit = cache_get(key)
    if hit is None:
        hit = cache_get(old)
        if hit and re.search(r"dzcdn\.net|scdn\.co|mzstatic\.com", hit.get("img") or ""):   # foto salvata senza il controllo sugli omonimi: si rifa' solo quella
            u, busy = find_photo(pid, clean(pe["name"]))
            hit = dict(hit, img=u) if u else None
            if u:
                cache_put(key, hit)
    if hit is not None:
        WCACHE[key] = hit or None
        return hit or None
    name = clean(pe["name"])
    qid, img, title, tl, summ = pe.get("qid"), None, None, None, None
    wurl = pe.get("wikiurl")
    if wurl:
        m = re.match(r"https?://(\w+)\.wikipedia\.org/wiki/(.+)$", wurl)
        if m:
            tl, title = m.group(1), urllib.parse.unquote(m.group(2)).replace("_", " ")
            if not qid:
                try:
                    d = http_json("https://%s.wikipedia.org/w/api.php?action=query&prop=pageprops&redirects=1&format=json&titles=%s" % (tl, urllib.parse.quote(title)))
                    for pg in d.get("query", {}).get("pages", {}).values():
                        qid = (pg.get("pageprops") or {}).get("wikibase_item") or qid
                except Exception as e:
                    wiki_failed(e)
    if qid:
        try:
            e = http_json("https://www.wikidata.org/w/api.php?action=wbgetentities&format=json&props=sitelinks%%7Cclaims&ids=%s" % qid)["entities"][qid]
            p18 = e.get("claims", {}).get("P18") or []
            if p18:
                img = commons(p18[0]["mainsnak"]["datavalue"]["value"])
            sl = e.get("sitelinks", {})
            for lg in (lang, "en", "it", "es"):
                if lg + "wiki" in sl:
                    tl, title = lg, sl[lg + "wiki"]["title"]
                    break
        except Exception as e:
            wiki_failed(e)
    if title and tl != lang and not qid:
        try:  # stessa voce nella lingua scelta
            d = http_json("https://%s.wikipedia.org/w/api.php?action=query&prop=langlinks&lllang=%s&redirects=1&format=json&titles=%s" % (tl, lang, urllib.parse.quote(title)))
            for pg in d.get("query", {}).get("pages", {}).values():
                for ll in pg.get("langlinks", []):
                    tl, title = lang, ll["*"]
        except Exception as e:
            wiki_failed(e)
    if title:
        summ = wp_summary(tl, title)
    if not summ and not qid and not wurl:  # ultimo tentativo per nome, solo se chiaramente un musicista jazz
        inst = {"pn": "pianist", "gt": "guitarist", "ts": "saxophonist", "as": "saxophonist", "tp": "trumpeter", "b": "bassist", "dr": "drummer", "vo": "singer", "tb": "trombonist", "vb": "vibraphonist", "og": "organist"}.get(pe.get("instrument") or "", "musician")
        for t in (name + " (" + inst + ")", name + " (jazz musician)", name + " (musician)", name):
            d = wp_summary("en", t)
            if d and re.search(r"jazz", (d.get("description") or "") + d.get("extract", "")[:400], re.I):
                summ, tl = d, "en"
                break
    res = {}
    if summ:
        res = {"x": summ.get("extract"), "u": summ["content_urls"]["desktop"]["page"], "src": "wikipedia", "lang": tl}
        if not img:
            img = (summ.get("originalimage") or summ.get("thumbnail") or {}).get("source")
    elif pe.get("profile"):
        res = {"x": pe["profile"], "u": "https://www.discogs.com/artist/%d" % pid, "src": "discogs", "lang": "en"}
    best, busy = find_photo(pid, name)
    busy = busy or local.wikibusy
    if best:
        img = best
    elif img:
        res["fit"] = "top"  # ritratto da Wikimedia: tieni il volto in alto
    if img:
        res["img"] = img
    res = res or None
    WCACHE[key] = res
    WAGAIN[key] = time.time() + 600 if busy else float("inf")   # qualcuno non ha risposto: si riprova tra dieci minuti
    if not busy and (summ or img or not (qid or wurl)):  # salva su disco solo se la rete ha risposto
        cache_put(key, res or {})
    return res


def api_constellation(p):
    """Artista al centro, i collaboratori principali e chi di loro ha suonato insieme."""
    pid = int(p["id"][0])
    cl = collabs(pid)[:28]
    ids = [c["id"] for c in cl]
    edges = []
    if ids:
        ph = ",".join("?" * len(ids))
        edges = q("""WITH al AS (SELECT DISTINCT album FROM credit WHERE person=? AND kind IN ('leader','musician') AND comp=0)
                     SELECT c1.person a, c2.person b, count(DISTINCT c1.album) k FROM al
                     JOIN credit c1 ON c1.album=al.album JOIN credit c2 ON c2.album=al.album
                     WHERE c1.person IN (%s) AND c2.person IN (%s) AND c1.person<c2.person
                       AND c1.kind IN ('leader','musician') AND c2.kind IN ('leader','musician')
                     GROUP BY c1.person, c2.person HAVING k>=2""" % (ph, ph), pid, *ids, *ids)
    return {"nodes": [dict(c, n=clean(c["n"])) for c in cl], "edges": edges}

def api_suggest(p):
    """Se ti piace questo: album con gli stessi musicisti degli album salvati; artisti vicini a quelli visitati."""
    saved = [x for x in (p.get("albums") or [""])[0].split(",") if x][:12]
    ck = ",".join(sorted(saved))
    if ck in _SUG and time.time() - _SUG[ck][0] < 6 * 3600:
        return _SUG[ck][1]
    out = _suggest(saved)
    if len(_SUG) > 500:
        _SUG.clear()
    _SUG[ck] = (time.time(), out)
    img_want([a["id"] for a in out["albums"]], 0)
    return out

_SUG = {}
def _suggest(saved):
    seen = []  # solo dai dischi salvati, non da quello che si cerca o si apre
    if saved:
        for r in q("SELECT c.person, count(*) k FROM credit c JOIN person p ON p.id=c.person WHERE c.album IN (%s) AND c.kind='leader' AND c.person NOT IN (SELECT gid FROM group_lead) GROUP BY c.person ORDER BY k DESC LIMIT 15" % ",".join("?" * len(saved)), *saved):
            seen.append(r["person"])
    out = {"albums": [], "people": []}
    if saved:
        ph = ",".join("?" * len(saved))
        mus = q("""SELECT DISTINCT c.person, p.name, c.album FROM credit c JOIN person p ON p.id=c.person
                   WHERE c.album IN (%s) AND c.kind IN ('leader','musician') AND p.n_albums < 3000""" % ph, *saved)
        saved_leads = {x["person"] for x in q("SELECT person FROM credit WHERE album IN (%s) AND kind='leader'" % ph, *saved)}
        pm = {}
        for m in mus:
            pm.setdefault(m["person"], (clean(m["name"]), m["album"]))
        if len(pm) > 40:
            size = {r["id"]: r["n_albums"] or 0 for r in q("SELECT id, n_albums FROM person WHERE id IN (%s)" % ",".join("?" * len(pm)), *pm)}
            freq = {}
            for m in mus:
                freq[m["person"]] = freq.get(m["person"], 0) + 1
            keep, tot = [], 0
            for i in sorted(pm, key=lambda i: (i not in saved_leads, -freq.get(i, 0), size.get(i, 0))):
                if len(keep) < 40 and (tot + size.get(i, 0) <= 6000 or len(keep) < 4):
                    keep.append(i)
                    tot += size.get(i, 0)
            pm = {i: pm[i] for i in keep}
        if pm:
            ph2 = ",".join("?" * len(pm))
            cand = q("""SELECT c.album, group_concat(DISTINCT c.person) ps, count(DISTINCT c.person) k FROM credit c
                        WHERE c.person IN (%s) AND c.kind IN ('leader','musician') AND c.comp=0 AND c.album NOT IN (%s)
                        GROUP BY c.album HAVING k>=2 ORDER BY k DESC LIMIT 300""" % (ph2, ph), *pm.keys(), *saved)
            per_lead = {}
            titles = {a["id"]: a["title"] for a in q("SELECT id,title FROM album WHERE id IN (%s)" % ph, *saved)}
            stitles = {t.lower() for t in titles.values()}
            for c in cand:
                a = one("SELECT * FROM album WHERE id=?", c["album"])
                if a and a["title"].lower() in stitles:
                    continue
                if not a or a["versions"] < 2 or is_single(a):
                    continue
                lead = (J(a["leaders"], [{}]) or [{}])[0].get("id")
                if per_lead.get(lead, 0) >= (1 if lead in saved_leads else 2):
                    continue
                per_lead[lead] = per_lead.get(lead, 0) + 1
                ps = [int(x) for x in c["ps"].split(",")][:3]
                card = album_card(a)
                card["why"] = {"from": titles.get(pm[ps[0]][1], ""), "with": [pm[x][0] for x in ps]}
                out["albums"].append(card)
                if len(out["albums"]) >= 8:
                    break
    if seen:
        tot = {}
        for pid in seen:
            for c in collabs(pid)[:30]:
                if c["id"] in seen or c["id"] in glead():
                    continue
                t = tot.setdefault(c["id"], {"id": c["id"], "n": clean(c["n"]), "cat": c["cat"], "k": 0, "via": clean(one("SELECT name FROM person WHERE id=?", pid)["name"])})
                t["k"] += c["k"]
        out["people"] = sorted(tot.values(), key=lambda x: -x["k"])[:10]
    return out


def norm_title(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)
    t = re.sub(r"\b(alt(ernate)?|take|version|mono|stereo|remaster(ed)?|live|edit|reprise)\b.*$", " ", t) if re.search(r"\s-\s", t) else t
    t = t.replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return re.sub(r"^(the|a|an) ", "", t)

WORKS_DB = os.path.join(HERE, "works1.sqlite")   # nome nuovo = indice rifatto da capo
NOBODY = {"various", "various artists", "unknown artist", "no artist", "traditional", "anonymous"}

def build_works():
    """Per ogni titolo, gli autori indicati nei dischi: serve a non confondere brani diversi che si chiamano uguale."""
    if is_fresh(WORKS_DB):
        return
    tmp = WORKS_DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    free = shutil.disk_usage(HERE).free / 1e9
    if free < 3:
        raise RuntimeError("servono 3 GB liberi sul disco, ce ne sono %.1f" % free)
    print("Preparo gli autori dei brani (qualche minuto, solo la prima volta)...", flush=True)
    group = glead()
    def who(raw):
        return json.dumps(sorted({group.get(x["id"], x["id"]) for x in J(raw, []) if clean(x["n"]).lower() not in NOBODY}))
    s = sqlite3.connect(tmp)
    s.create_function("who", 1, who, deterministic=True)
    s.execute("ATTACH ? AS c", (DB,))
    s.executescript("""
PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-48000;
CREATE TABLE a(id TEXT PRIMARY KEY, l TEXT) WITHOUT ROWID;
INSERT OR IGNORE INTO a SELECT id, who(leaders) FROM c.album;
CREATE TABLE e AS SELECT t.norm norm, t.composers co, a.l l FROM c.track t CROSS JOIN a ON a.id=t.album
  WHERE t.composers NOT IN ('', '[]') AND t.norm<>'';
DROP TABLE a;
CREATE TABLE w(norm TEXT PRIMARY KEY, total INTEGER, cl TEXT) WITHOUT ROWID;""")
    buf = []
    for norm, rows in itertools.groupby(s.execute("SELECT norm, co, l FROM e ORDER BY norm"), key=lambda r: r[0]):
        if lineup.generic(norm):
            continue
        W, total = works.cluster([([clean(x) for x in J(co, [])], tuple(json.loads(l))) for _, co, l in rows])
        if W:
            buf.append((norm, total, json.dumps(W, ensure_ascii=False, separators=(",", ":"))))
        if len(buf) > 5000:
            s.executemany("INSERT INTO w VALUES(?,?,?)", buf)
            buf.clear()
    s.executemany("INSERT INTO w VALUES(?,?,?)", buf)
    s.execute("DROP TABLE e")
    s.commit()
    s.execute("DETACH c")
    s.execute("VACUUM")
    s.close()
    os.replace(tmp, WORKS_DB)
    print("Autori dei brani pronti.", flush=True)

@lru_cache(maxsize=2000)
def title_works(norm):
    """Gli autori conosciuti per un titolo, o None se l'indice non e' ancora pronto."""
    if not os.path.exists(WORKS_DB):
        return None
    c = open_ro(WORKS_DB)
    try:
        r = c.execute("SELECT total, cl FROM w WHERE norm=?", (norm,)).fetchone()
    finally:
        c.close()
    return works.Title(json.loads(r[1]), r[0]) if r else works.Title([], 0)

def real_leaders(raw):
    return [(x["id"], x["n"]) for x in leaders_of(raw) if x["n"].lower() not in NOBODY]

def tune_authors(r):
    """Autori nell'elenco dei brani: uno solo se e' chiaro, altrimenti i piu' diffusi separati (alt)."""
    old, r["composers"] = J(r["composers"], []), []
    if lineup.generic(r["norm"], r["title"]):
        return r
    T = title_works(r["norm"])
    if T is None:
        r["composers"] = old
    elif T.level:
        r["composers"] = T.W[0][0]
        if T.level == 1:
            r["mb"] = 1
    elif T.W:
        if sum(w[1] for w in T.W[:2]) * 2 >= T.total:
            r["alt"] = [w[0] for w in T.W[:2]]
        r["many"] = 1
    return r

BYW = {"di", "by", "de", "da", "con", "with"}

def song_artists(ws):
    """Come dividere 'on the roof tom harrell' in artista e brano: -> (id, nome, parole del titolo, solo titolo esatto)."""
    out = []
    for k in range(min(4, len(ws) - 1), 0, -1):     # prima i nomi piu' lunghi
        for who, tw in ((ws[:k], ws[k:]), (ws[-k:], ws[:-k])):
            if len(tw) > 1 and tw[-1] in BYW:
                tw = tw[:-1]
            if all(w in STOPW or len(w) < 2 for w in tw):
                continue
            if len(who) > 1 and who[0] == "the":     # 'the adverts' = 'adverts'
                who = who[1:]
            solo = len(who) == 1
            found = [person_named(who)]
            if solo and len(who[0]) > 2 and who[0] not in STOPW:     # nome d'arte di una parola sola: Bjork, Radiohead
                found += [{"id": x["id"], "n": clean(x["name"])} for x in people_named(who[0], 25) if _words(clean(x["name"])) in (who, ["the"] + who) and (x["n_albums"] or 0) >= 2][:1]
            out += [(x["id"], x["n"], tw, solo) for x in found if x]
    if not out:                                     # nome scritto con una svista: 'tom harrel'
        for k in range(min(4, len(ws) - 1), 1, -1):
            for who, tw in ((ws[:k], ws[k:]), (ws[-k:], ws[:-k])):
                x = None if all(w in STOPW or len(w) < 2 for w in tw) else _person_near(" ".join(who))
                if x:
                    out.append((x["id"], x["n"], tw[:-1] if len(tw) > 1 and tw[-1] in BYW else tw, False))
    return list({(x[0], *x[2]): x for x in reversed(out)}.values())[::-1][:5]

def plays_on(pid, a, n):
    """Questa persona suona nel brano n del disco? True, False o None se la fonte non lo chiarisce."""
    aid = a["id"]
    tr = q("SELECT n,pos,title,dur FROM track WHERE album=? ORDER BY n", aid)
    cr = q("SELECT person,kind,tracks FROM credit WHERE album=? AND kind IN ('leader','musician')", aid)
    mus = [c for c in cr if c["kind"] == "musician"]
    lineup.assign(mus, tr, POSITIONS.get(aid))
    mine = [c for c in mus if c["person"] == pid]
    if a["comp"] and [x[0] for x in real_leaders(a["leaders"])] != [pid]:     # raccolta di piu' artisti: serve l'indicazione del brano
        if not mine or any(c["k"] is None for c in mine):
            return None
    elif not mine or any(c["person"] == pid and c["kind"] == "leader" for c in cr) or any(c["k"] is None for c in mine):
        return True
    if any(tr[i]["n"] == n for c in mine for i in c["k"]):
        return True
    return None if any(c["u"] for c in mine) else False

def songs_of(pid, tw, exact):
    """I brani con queste parole nel titolo nei dischi di una persona, ognuno con i suoi album."""
    want = norm_title(" ".join(tw))
    norms = list(dict.fromkeys(([want] if want else []) + ([] if exact else fts("ft", "norm", " ".join(tw), 300))))
    tot = {n: r["n"] or 0 for n in norms for r in [one("SELECT n FROM tune WHERE norm=?", n)] if r}
    if not tot:
        return []
    mine = {r["album"] for r in q("SELECT DISTINCT album FROM credit WHERE person=? AND kind IN ('leader','musician')", pid)}
    rows = []
    if len(norms) < 300 and sum(tot.values()) < 4 * len(mine) + 500:     # si parte da dove c'e' meno da leggere
        for n in tot:
            rows += [r for r in q("SELECT album,n,title,norm FROM track WHERE norm=?", n) if r["album"] in mine]
    else:
        for a in mine:
            rows += q("SELECT album,n,title,norm FROM track WHERE album=?", a)
    songs = {}
    for r in rows:
        if not r["norm"] or lineup.spoken(r["title"]):
            continue
        if r["norm"] != want:
            t = _words((r["title"] or "").replace("\u2019", "'"))
            if exact or not all(w in t for w in tw[:-1]) or not any(x.startswith(tw[-1]) for x in t):
                continue
        songs.setdefault(r["norm"], {}).setdefault(r["album"], r)
    out = []
    for norm, on in sorted(songs.items(), key=lambda x: (x[0] != want, -len(x[1]), x[0]))[:8]:
        al = [a for a in (one("SELECT * FROM album WHERE id=?", i) for i in list(on)[:400]) if a]
        # album e LP dei primi anni, poi raccolte recenti, singoli e raccolte di piu' artisti
        def shelf(a):
            alone = [x[0] for x in real_leaders(a["leaders"])] == [pid]
            return 4 if '"Unofficial Release"' in (a.get("formats") or "") else 2 if is_single(a) else 0 if not a["comp"] or early_lp(a) else 1 if alone else 3
        al.sort(key=lambda a: (shelf(a), a["year"] is None, a["year"] or 0, -(a["versions"] or 0)))
        cards, seen, more = [], set(), 0
        for k, a in enumerate(al):
            twin = (norm_title(atitle(a)), a["year"], a["leaders"])
            if twin in seen:     # lo stesso disco schedato due volte
                continue
            seen.add(twin)
            if k >= (80 if norm == want else 30):         # abbastanza: il resto non si controlla e il totale si dice "piu' di"
                more = 1
                break
            ok = plays_on(pid, a, on[a["id"]]["n"])
            if ok is False or ok is None and a["comp"]:     # e' sul disco, ma questo brano lo suonano altri (o in una raccolta non si sa)
                continue
            cards.append(dict(album_card(a), **({} if ok else {"u": 1}), **({"k": 1} if a["comp"] and not early_lp(a) else {})))
        if cards:
            cards.sort(key=lambda c: "u" in c)
            out.append({"norm": norm, "title": on[al[0]["id"]]["title"], "n": len(cards), "albums": cards[:40], **({"more": 1} if more or len(on) > 400 else {})})
    return out

def find_songs(s):
    """'on the roof tom harrell' -> il brano e gli album di quell'artista in cui si trova."""
    ws = _words(s)
    if not 2 <= len(ws) <= 14 or person_named(ws):
        return {}
    r = one("SELECT n FROM tune WHERE norm=?", norm_title(s))
    whole = (r["n"] or 0) if r else 0
    for pid, name, tw, exact in song_artists(ws):
        if exact and whole >= 10:     # 'blue monk' e' gia' un titolo: non cercare "blue" di Monk
            continue
        hits = songs_of(pid, tw, exact)
        if hits and (not whole or whole < (one("SELECT n FROM tune WHERE norm=?", hits[0]["norm"]) or {"n": 0})["n"]):
            return {"by": {"id": pid, "n": name}, "songs": hits, "exact": int(hits[0]["norm"] == norm_title(" ".join(tw)))}
    return {}

def api_tunes(p):
    raw = typed(p)
    s = norm_title(raw)
    if len(s) < 2:
        res = [r for r in q("SELECT * FROM tune ORDER BY n DESC LIMIT 120") if not lineup.generic(r["norm"])][:60]
        return {"tunes": [tune_authors(r) for r in res]}
    # il titolo esatto va sempre per primo, anche se e' raro; "water's edge" su qualche disco e' scritto "waters edge"
    joined = norm_title(raw.replace("'", ""))
    names = [s, joined] + fts("ft", "norm", s, 40) + (fts("ft", "norm", joined, 10) if joined != s else [])
    res = [r for r in (one("SELECT * FROM tune WHERE norm=?", i) for i in list(dict.fromkeys(names))) if r and not lineup.spoken(r["title"])]
    out = {"tunes": [tune_authors(r) for r in res[:40]]}
    if res and res[0]["norm"] in (s, joined):     # il primo e' proprio il titolo cercato, e non un musicista piu' noto del brano
        who = person_named(_words(raw))
        if not who or (one("SELECT n_albums n FROM person WHERE id=?", who["id"])["n"] or 0) < (res[0]["n"] or 0):
            out["top"] = 1
    try:
        out.update(find_songs(raw))
    except sqlite3.Error:
        check_time()
    return out

def api_tune(p):
    n = p["n"][0]
    tu = one("SELECT * FROM tune WHERE norm=?", n)
    if not tu:
        return None
    tune_authors(tu)
    T = None if lineup.generic(n, tu["title"]) else title_works(n)
    sql = """SELECT DISTINCT a.*, t.title tt, t.dur, t.composers co FROM track t JOIN album a ON a.id=t.album
             WHERE t.norm=? AND %s ORDER BY a.year IS NULL, a.year, a.versions DESC LIMIT 4000"""
    allc = (p.get("all") or ["0"])[0] == "1"
    rows = q(sql % "1", n) if allc else [r for r in q(sql % ("(a.comp=0 OR a.year<=%d)" % LP_ERA), n) if not r["comp"] or early_lp(r)]
    comps = one("SELECT count(DISTINCT a.id) n FROM track t JOIN album a ON a.id=t.album WHERE t.norm=? AND a.comp<>0", n)["n"]
    if not allc:
        if not rows:     # brani usciti solo su raccolte: si mostrano quelle
            rows = q(sql % "1", n)
        comps -= len({r["id"] for r in rows if r["comp"]})
    seen, out = set(), []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        c = album_card(r)
        if r["comp"] and not early_lp(r):
            c["k"] = 1
        c["tt"] = r["tt"]; c["dur"] = r["dur"]
        if T:
            c["w"], sure = T.pick([clean(x) for x in J(r["co"], [])], real_leaders(r["leaders"]))
            if c["w"] >= 0 and not sure:
                c["mb"] = 1
        out.append(c)
    if not T:
        return {"tune": tu, "versions": out, "works": [], "comps": comps}
    n_of = {}
    for c in out:
        n_of[c["w"]] = n_of.get(c["w"], 0) + 1
    top = sorted((i for i in n_of if i >= 0), key=lambda i: (-n_of[i], i))
    main = [i for k, i in enumerate(top) if k < 8 and (k == 0 or n_of[i] >= (max(2, len(out) // 100) if T.level else min(3, 2 + len(out) // 200)))]
    ws = [{"w": i, "c": T.W[i][0], "n": n_of[i]} for i in main]
    rest = set(top) - set(main)
    for c in out:      # -1 = autore non indicato, -2 = altri autori
        if c["w"] in rest:
            c["w"] = -2
    if rest:
        ws.append({"w": -2, "c": [], "n": sum(n_of[i] for i in rest)})
    if -1 in n_of:
        ws.append({"w": -1, "c": [], "n": n_of[-1]})
    return {"tune": tu, "versions": out, "works": ws, "comps": comps}

def api_who(p):
    name = p["n"][0]
    r = one("SELECT id FROM person WHERE name=? OR name LIKE ? ORDER BY n_albums DESC LIMIT 1", name, name + " (%)")
    return r

def api_links(p):
    """Un link per tutte le piattaforme: cerca l'album su Apple Music, poi chiede a song.link gli equivalenti."""
    aid = p["id"][0]
    key = "links|" + aid
    hit = cache_get(key)
    if hit:
        return hit
    a = one("SELECT title, leaders FROM album WHERE id=?", aid)
    if not a:
        return None
    lead = (leaders_of(a["leaders"]) or [{"n": ""}])[0]["n"]
    res = {"page": None, "links": {}}
    try:
        it = http_json("https://itunes.apple.com/search?entity=album&limit=10&term=" + urllib.parse.quote(a["title"] + " " + lead))
        norm = lambda x: re.sub(r"[^a-z0-9]+", "", (x or "").lower())
        cand = [r for r in it.get("results", []) if norm(lead) and norm(lead) in norm(r.get("artistName"))]
        cand.sort(key=lambda r: (norm(r.get("collectionName")) != norm(a["title"]), not norm(r.get("collectionName")).startswith(norm(a["title"]))))
        if cand:
            url = cand[0]["collectionViewUrl"]
            res["links"]["Apple Music"] = url
            od = http_json("https://api.song.link/v1-alpha.1/links?userCountry=IT&url=" + urllib.parse.quote(url, safe=""), timeout=12)
            res["page"] = od.get("pageUrl")
            names = {"spotify": "Spotify", "appleMusic": "Apple Music", "youtubeMusic": "YouTube Music", "youtube": "YouTube", "tidal": "Tidal", "deezer": "Deezer", "amazonMusic": "Amazon Music", "soundcloud": "SoundCloud", "pandora": "Pandora", "napster": "Napster", "anghami": "Anghami", "boomplay": "Boomplay", "audiomack": "Audiomack", "qobuz": "Qobuz"}
            for k, v in (od.get("linksByPlatform") or {}).items():
                if k in names and v.get("url"):
                    res["links"][names[k]] = v["url"]
    except Exception as e:
        res["err"] = str(e)[:120]
    q_ = urllib.parse.quote((a["title"] + " " + lead).strip())
    res["links"].setdefault("Spotify", "https://open.spotify.com/search/" + q_)
    res["links"].setdefault("Apple Music", "https://music.apple.com/search?term=" + q_)
    res["links"].setdefault("YouTube Music", "https://music.youtube.com/search?q=" + q_)
    if res["page"]:
        cache_put(key, res)   # risultato completo: si tiene; altrimenti si riprova la prossima volta
    return res

@lru_cache(maxsize=200000)
def album_leaders(aid):
    a = one("SELECT leaders FROM album WHERE id=?", aid)
    return tuple((x["id"], x["n"]) for x in leaders_of(a["leaders"])) if a else ()
social.LEADERS = album_leaders

def api_config(p):
    try:
        sp = json.load(open(os.path.join(HERE, "spotify.json"))).get("client_id", "")
    except Exception:
        sp = "48a5df286ee24df684bbaedcf7e1a302"   # Client ID pubblico dell'app Spotify "Discopedia"
    return {"spotify": sp}

def api_libmeta(p):
    """Generi, studi e artisti dei dischi salvati (per filtri e ordinamento della Libreria)."""
    ids = [x for x in (p.get("ids") or [""])[0].split(",") if x][:2000]
    out = {}
    for i in range(0, len(ids), 400):
        ch = ids[i:i + 400]
        for a in q("SELECT * FROM album WHERE id IN (%s)" % ",".join("?" * len(ch)), *ch):
            out[a["id"]] = {"s": J(a["styles"], [])[:3], "st": J(a["studios"], [])[:3], "a": [x["n"] for x in leaders_of(a["leaders"])][:2], "y": a["year"], "t": atitle(a), "ry": 1 if a.get("ed") else 0}
    return out

# ---------------------------------------------------------------- importazione di librerie intere
MATCH_DB = os.path.join(HERE, "match3.sqlite")   # nome nuovo = indice rifatto da capo

def match_rows(a, memo={}):
    """Righe dell'indice per un disco: una per ogni nome con cui il leader puo' essere scritto."""
    fm = a["formats"] or ""
    w = min(a["versions"] or 0, 99999) + (0 if '"Unofficial Release"' in fm else 200000) + (0 if is_single(a) else 100000)
    names = {clean(l["n"]) for l in leaders_of(a["leaders"])} | {clean(l.get("n")) for l in J(a["leaders"], [])}
    keys = set()
    for n in names:
        if n not in memo:
            if len(memo) > 200000:
                memo.clear()
            memo[n] = [matching.akey(k) for k in dict.fromkeys(matching.artist_keys(n) + matching.loose_keys(n))]
        keys.update(memo[n])
    if not keys:
        return []
    full, light, segs = matching.forms(atitle(a))
    f = "\t".join((full, "" if light == full else light, "" if segs == (light,) else "|".join(segs)))
    return [(k, a["id"], w, a["year"], f) for k in keys] if full else []

MATCH_SQL = "CREATE TABLE %s(k INTEGER, aid TEXT, w INTEGER, y INTEGER, f TEXT%s"

def build_match():
    """Indice per importare librerie intere in pochi secondi. Si costruisce una volta, in sottofondo."""
    if is_fresh(MATCH_DB):
        return
    tmp = MATCH_DB + ".tmp"
    for x in (tmp, os.path.join(HERE, "match.sqlite"), os.path.join(HERE, "match2.sqlite")):   # gli indici delle versioni vecchie
        if os.path.exists(x):
            os.remove(x)
    print("Preparo l'indice per le importazioni (qualche minuto, solo la prima volta)...", flush=True)
    src = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    src.row_factory = sqlite3.Row
    m = sqlite3.connect(tmp)
    m.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; " + MATCH_SQL % ("raw", ")"))
    buf = []
    for r in src.execute("SELECT id, title, leaders, versions, formats, year FROM album"):
        buf.extend(match_rows(dict(r)))
        if len(buf) > 20000:
            m.executemany("INSERT INTO raw VALUES(?,?,?,?,?)", buf)
            buf.clear()
    m.executemany("INSERT INTO raw VALUES(?,?,?,?,?)", buf)
    m.executescript(MATCH_SQL % ("mt", ", PRIMARY KEY(k, aid)) WITHOUT ROWID") + "; INSERT OR IGNORE INTO mt SELECT * FROM raw ORDER BY k, aid; DROP TABLE raw;")
    m.commit()
    m.execute("VACUUM")
    m.close()
    src.close()
    os.replace(tmp, MATCH_DB)
    print("Indice per le importazioni pronto.", flush=True)

@lru_cache(maxsize=300)
def match_albums(key):
    """Tutti i dischi di un artista, con i titoli gia' in forma confrontabile."""
    c = sqlite3.connect("file:%s?mode=ro" % MATCH_DB, uri=True)
    try:
        out = []
        for aid, w, y, f in c.execute("SELECT aid, w, y, f FROM mt WHERE k=?", (matching.akey(key),)):
            full, light, segs = f.split("\t")
            light = light or full
            out.append((aid, w, (full, light, tuple(segs.split("|")) if segs else (light,)), y))
        return out
    finally:
        c.close()

def match_played(artists, title):
    """Il titolo c'e' ma l'artista non e' tra i leader: vale solo se ci suona."""
    names = matching.artist_names(artists)
    who = frozenset(w for n in names for w in n)
    q_ = matching.reduce(matching.forms(title), names)
    ws = [w for w in q_[1].split() if w not in matching.LINK and not w.isdigit()]
    if len([w for w in ws if w not in matching.WEAK and w not in who]) < 2:
        return None
    keys = {k for a in artists for k in matching.artist_keys(a)}
    top = None
    for i in fts("fa", "aid", " ".join(ws), 40) or []:
        a = one("SELECT * FROM album WHERE id=?", i)
        if not a or matching.score(q_, matching.reduce(matching.forms(atitle(a)), names), who) < 3:
            continue
        if any(keys & set(matching.artist_keys(r["name"])) for r in q("SELECT DISTINCT p.name FROM credit c JOIN person p ON p.id=c.person WHERE c.album=? AND c.kind IN ('leader','musician')", i)):
            if not top or (a["versions"] or 0) > (top["versions"] or 0):
                top = a
    return top

def album_tracks(aid):
    return {matching.track_key(r["title"]) for r in q("SELECT title FROM track WHERE album=? LIMIT 400", aid)} - {""}

def album_names(a):
    """Nomi di chi firma il disco e di chi ci suona."""
    return [clean(l["n"]) for l in leaders_of(a["leaders"])] + [r["name"] for r in q("SELECT DISTINCT p.name FROM credit c JOIN person p ON p.id=c.person WHERE c.album=? AND c.kind IN ('leader','musician')", a["id"])]

def match_by_tracks(artists, title, tr, various):
    """Quando titolo e artista non bastano: dischi con gli stessi brani. Un brano molto inciso non aiuta e si salta."""
    keys = {k for a in artists for k in matching.artist_keys(a) + matching.loose_keys(a)}
    names = matching.artist_names(artists)
    who = frozenset(w for n in names for w in n)
    q_ = matching.reduce(matching.forms(title), names)
    ids = {}
    for i in fts("fa", "aid", " ".join(w for w in q_[1].split() if w not in matching.LINK)[:200], 25) or []:
        ids[i] = 2
    norms = [n for n in dict.fromkeys(norm_title(matching.track_title(t)) for t in tr) if len(n) > 2]
    # la discografia di chi suona: trova il disco anche quando e' uscito con un altro titolo
    mine = {}
    for k in list(dict.fromkeys(k for a in artists[:5] if not matching.is_various(a) for k in matching.artist_keys(a) + matching.loose_keys(a)))[:12]:
        mine.update((aid, w) for aid, w, f, y in match_albums(k))
    mine = sorted(mine, key=lambda i: -mine[i])[:250]
    if mine and len(norms) > 1:
        ph = lambda v: ",".join("?" * len(v))
        for h in q("SELECT album, count(DISTINCT norm) n FROM track WHERE album IN (%s) AND norm IN (%s) GROUP BY album" % (ph(mine), ph(norms[:60])), *mine, *norms[:60]):
            if h["n"] > 1:
                ids[h["album"]] = ids.get(h["album"], 0) + h["n"]
    for n in norms[:14]:
        hit = q("SELECT album FROM track WHERE norm=? LIMIT 80", n)
        if len(hit) < 80:
            for i in {h["album"] for h in hit}:
                ids[i] = ids.get(i, 0) + 1
    qt, top = {matching.track_key(t) for t in tr}, None
    for i in sorted(ids, key=lambda x: -ids[x])[:40]:
        if ids[i] < 2:
            break
        a = one("SELECT * FROM album WHERE id=?", i)
        same = matching.same_tracks(qt, album_tracks(i)) if a else None
        if not same or same < .7:
            continue
        s = matching.score(q_, matching.reduce(matching.forms(atitle(a)), names), who)
        if not any(keys & set(matching.artist_keys(n) + matching.loose_keys(n)) for n in album_names(a)):
            if s < 3 or not (various or same > .85):
                continue
        r = (s >= 2, min(s, 3), min(a["versions"] or 0, 99999), a["id"])
        if not top or r > top[0]:
            top = (r, a)
    return (top[1], 3 if top[0][0] else 2) if top else (None, 0)

def match_one(artist, title, year=0, tr=(), perf=()):
    """Il disco del catalogo, o None. near=1: si somiglia ma e' meglio che l'utente controlli.
    tr = titoli dei brani, perf = chi suona nei brani (per i dischi che lo streaming chiama "Artisti Vari")."""
    artists = [x.strip() for x in (artist or "").split("\x1f") if x.strip()][:12]
    if not artists or not (title or "").strip():
        return None
    title = title[:300]
    real = [x for x in artists if not matching.is_various(x)]
    various = not real
    if various:   # i veri artisti sono scritti nei brani
        real = [x for x in perf if not matching.is_various(x)][:12]
        artists = real + ["Various"]
    a, s, qt = None, 0, {matching.track_key(t) for t in tr} - {""}
    top = matching.ranked(artists, title, match_albums, year, wide=len(qt) > 1)
    if len(qt) > 1:   # si confrontano i brani dei candidati: cosi' due dischi con titoli simili non si scambiano
        ok, unknown = [], []
        for sc, w, aid in top[:14]:
            same = matching.same_tracks(qt, album_tracks(aid))
            if same is None or .3 <= same < .5:
                unknown.append((sc, w, aid))
            elif same >= .5:
                ok.append((sc >= 3, min(same, .75), w, aid))
            elif sc >= 3:   # stesso titolo ma brani diversi: forse scritti in un'altra lingua, da controllare
                unknown.append((1, w, aid))
        if ok:
            sure, full, w, aid = max(ok)
            s = 4 if sure or full >= .75 else 2
        elif unknown:
            s, w, aid = max(unknown)
        if (ok or unknown) and s:
            a = one("SELECT * FROM album WHERE id=?", aid)
        if s < 3:
            b, sb = match_by_tracks(artists, title, tr, various)
            if b and (sb > s or not a):
                a, s = b, sb
    elif top and top[0][0] and not (various and top[0][0] < 3):
        s = 2 if various else top[0][0]
        a = one("SELECT * FROM album WHERE id=?", top[0][2])
    if not a:
        a, s = match_played(artists, title), 2
    if not a:
        return None
    c = album_card(a)
    if s < 3:
        c["near"] = 1
    return c

def api_match(p):
    """Abbina dischi importati (Spotify, Apple Music, file) al catalogo. items = 'artista\talbum\tanno' per riga;
    piu' artisti sono separati dal carattere 0x1f."""
    if not os.path.exists(MATCH_DB):
        return {"wait": 1}
    rows = [r.split("\t") for r in (p.get("items") or [""])[0].split("\n") if "\t" in r][:80]
    return {"res": [match_one(r[0], r[1], int(r[2]) if len(r) > 2 and r[2].isdigit() else 0) for r in rows]}

MATCH_LOCK = threading.Lock()   # un disco alla volta: piu' importazioni insieme non rallentano il sito

def post_match(b):
    """Come api_match, ma con i brani: items = [{a: artisti, t: titolo, y: anno, tr: [brani], p: [chi suona]}]."""
    if not os.path.exists(MATCH_DB):
        return {"wait": 1}
    txt = lambda v, n: [str(x)[:300] for x in (v if isinstance(v, list) else [])[:n]]
    out = []
    for x in (b.get("items") or [])[:80]:
        y = str(x.get("y") or "")
        with MATCH_LOCK:
            out.append(match_one("\x1f".join(txt(x.get("a"), 12)), str(x.get("t") or ""), int(y) if re.fullmatch(r"\d{4}", y) else 0, txt(x.get("tr"), 60), txt(x.get("p"), 12)))
    return {"res": out}

def post_same(b):
    """Dischi doppi in una libreria: {doppione: disco da tenere}. Due schede sono lo stesso disco se hanno
    un artista in comune, lo stesso titolo e gli stessi brani (o, senza brani, lo stesso anno)."""
    ids = list(dict.fromkeys(str(x)[:20] for x in (b.get("ids") or [])[:3000]))
    groups, A = {}, {}
    for i in range(0, len(ids), 400):
        ch = ids[i:i + 400]
        for a in q("SELECT id, title, leaders, versions, formats, year FROM album WHERE id IN (%s)" % ",".join("?" * len(ch)), *ch):
            names = [clean(l["n"]) for l in leaders_of(a["leaders"])]
            rows = match_rows(a)
            if not rows:
                continue
            a["f"], a["w"], a["names"] = matching.forms(atitle(a)), rows[0][2], names
            A[a["id"]] = a
            for k in {k for n in names for k in matching.artist_keys(n)}:
                groups.setdefault(k, []).append(a["id"])
    to, tr = {}, {}
    def tracks(i):
        if i not in tr:
            tr[i] = album_tracks(i)
        return tr[i]
    for g in groups.values():
        g.sort(key=lambda i: (-A[i]["w"], i))
        for n, i in enumerate(g):
            for k in g[n + 1:]:
                if i in to or k in to:
                    continue
                a, d = A[i], A[k]
                names = matching.artist_names(a["names"] + d["names"])
                if matching.score(matching.reduce(a["f"], names), matching.reduce(d["f"], names), frozenset(w for x in names for w in x)) < 3:
                    continue
                same = matching.same_tracks(tracks(i), tracks(k))
                if not (same is None and a["year"] and a["year"] == d["year"] or (same or 0) >= .75):
                    continue
                if d["year"] and (a["year"] or 9999) > d["year"] and (d["versions"] or 0) * 3 >= (a["versions"] or 0):   # si tiene l'originale
                    to[i] = k
                    break
                to[k] = i
    for k in to:   # se anche il disco tenuto era un doppione, si va a quello finale
        while to[k] in to:
            to[k] = to[to[k]]
    return {"same": to}

def known_name(n):
    """C'e' un musicista del catalogo che si chiama proprio cosi'? Un nome che non si puo' confrontare vale come si'."""
    k = nkey(n)
    return not k or any(nkey(clean(x["name"])) == k for x in people_named(n, 40))

def post_ai(b):
    return aicheck.post_ai(b, known_name)

POSTS = {"match": post_match, "same": post_same, "ai": post_ai}

ROUTES = {"search": api_search, "album": api_album, "artist": api_artist, "pair": api_pair, "label": api_label, "home": api_home, "wiki": api_wiki, "constellation": api_constellation, "suggest": api_suggest, "tunes": api_tunes, "tune": api_tune, "who": api_who, "stars": api_stars, "links": api_links, "cover": api_cover, "libmeta": api_libmeta, "match": api_match, "config": api_config, "site": api_site, "web": api_web}

class H(BaseHTTPRequestHandler):
    timeout = 60   # una connessione aperta e muta non resta appesa per sempre
    def log_message(self, *a):
        pass
    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):   # chi aspettava ha chiuso la pagina
            self.close_connection = True
    def busy(self, name, fn, *a, limit=LIMIT):
        """Esegue una richiesta: segna che il sito e' in uso, la interrompe se dura troppo, annota quelle lente."""
        t = time.time()
        local.until = t + limit
        with _busylock:
            BUSY["n"] += 1
        try:
            return fn(*a)
        finally:
            with _busylock:
                BUSY["n"] -= 1
                BUSY["t"] = time.time()
            if time.time() - t > 3:
                print("Lento: %s %.1f s" % (name, time.time() - t), flush=True)
    def fail(self, e):
        late = isinstance(e, Late) or isinstance(e, sqlite3.OperationalError) and re.search("interrupt|locked", str(e))
        return self.send(503 if late else 500, json.dumps({"error": "busy" if late else str(e)}).encode(), "application/json")
    def send(self, code, body, ctype, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
    def token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sa_tok":
                return v
        return None
    def social(self, name, method, params, body):
        tok = self.token()
        me = social.who(tok)
        extra = []
        try:
            if name == "photo" and method == "GET":
                ph = social.photo(int(social.arg(params, "id", "0") or 0))
                if not ph:
                    return self.send(404, b"", "text/plain")
                return self.send(200, ph, "image/jpeg", [("Cache-Control", "max-age=300")])
            if method == "GET":
                f = social.GET.get(name)
                data = f(me, params) if f else None
            else:
                f = social.POST.get(name)
                if not f:
                    data = None
                elif name in ("sendcode", "fb"):
                    body["_ip"] = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
                    data = f(me, body)
                elif name == "logout":
                    data = f(me, body, tok)
                else:
                    data = f(me, body)
            if isinstance(data, dict) and "_login" in data:
                t = social.new_session(data.pop("_login"))
                extra.append(("Set-Cookie", "sa_tok=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax%s" % (t, "; Secure" if os.environ.get("HTTPS") else "")))
                me = social.who(t)
                data = social.api_me(me, {})
            if isinstance(data, dict) and data.pop("_logout", None):
                extra.append(("Set-Cookie", "sa_tok=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"))
        except social.Err as e:
            return self.send(e.status, json.dumps({"error": e.code}).encode(), "application/json")
        except Exception as e:
            return self.send(500, json.dumps({"error": str(e)[:200]}).encode(), "application/json")
        extra.append(("Cache-Control", "no-store"))
        return self.send(200 if data is not None else 404, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", extra)
    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        fn = POSTS.get(u.path[5:]) if u.path.startswith("/api/") else None
        if not fn and not u.path.startswith("/api/s/"):
            return self.send(404, b"", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            return self.send(413, b"", "text/plain")
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if fn:
            try:
                data = self.busy(u.path[5:], fn, body if isinstance(body, dict) else {}, limit=120)
            except Exception as e:
                return self.fail(e)
            return self.send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        return self.social(u.path[7:], "POST", {}, body if isinstance(body, dict) else {})
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/api/s/"):
            return self.social(u.path[7:], "GET", urllib.parse.parse_qs(u.query), {})
        if u.path.startswith("/api/"):
            f = ROUTES.get(u.path[5:])
            try:
                data = self.busy(u.path[5:], f, urllib.parse.parse_qs(u.query)) if f else None
            except Exception as e:
                return self.fail(e)
            return self.send(200 if data is not None else 404, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if u.path.startswith("/img/"):
            b = cover_bytes(u.path[5:])
            return self.send(200 if b else 404, b or b"", "image/png" if b and b[:4] == b"\x89PNG" else "image/jpeg", [("Cache-Control", "public, max-age=2592000" if b and cover_checked(u.path[5:]) else "public, max-age=3600"), ("X-Content-Type-Options", "nosniff")])
        # solo i file dell'app: tutto il resto della cartella (account, email, catalogo) non si puo' scaricare
        path = "index.html" if u.path == "/" else u.path[1:]
        if path not in PUBLIC or not os.path.isfile(os.path.join(HERE, path)):
            return self.send(404, b"not found", "text/plain")
        with open(os.path.join(HERE, path), "rb") as fh:
            self.send(200, fh.read(), PUBLIC[path])

PUBLIC = {"index.html": "text/html; charset=utf-8", "manifest.json": "application/json", "icon-180.png": "image/png", "icon-512.png": "image/png"}

class Server(ThreadingHTTPServer):
    request_queue_size = 256   # di base sono 5: con molte copertine insieme le altre richieste restavano fuori
    daemon_threads = True

def assemble():
    """Alla prima apertura ricompone catalog.sqlite dai pezzi compressi (catalog.part01.gz, ...)."""
    import glob, gzip
    man = os.path.join(HERE, "catalog.parts.txt")
    if os.path.exists(man):
        parts = [os.path.join(HERE, x.strip()) for x in open(man) if x.strip()]
        parts += [man]
    else:
        parts = sorted(glob.glob(os.path.join(HERE, "catalog.part*.gz")))
    if not parts:
        return False
    if os.path.exists(DB) and os.path.getmtime(DB) >= max(os.path.getmtime(p) for p in parts):
        return True
    print("Prima apertura: preparo il catalogo (qualche minuto)...", flush=True)
    tmp = DB + ".tmp"
    class Joined:  # i pezzi sono un unico file compresso tagliato in parti
        def __init__(self, files):
            self.files, self.f = list(files), None
        def read(self, n=-1):
            while True:
                if self.f is None:
                    if not self.files:
                        return b""
                    self.f = open(self.files.pop(0), "rb")
                data = self.f.read(n)
                if data:
                    return data
                self.f.close(); self.f = None
    data_parts = [p for p in parts if not p.endswith(".txt")]
    with open(tmp, "wb") as out, gzip.GzipFile(fileobj=Joined(data_parts)) as g:
        shutil.copyfileobj(g, out, 1 << 22)
    os.replace(tmp, DB)
    print("Catalogo pronto.", flush=True)
    return True

def apply_patches():
    """Correzioni del catalogo (patch_*.tsv.gz): una volta sola, a piccoli gruppi e in sottofondo, col sito acceso."""
    import glob, gzip
    files = sorted(glob.glob(os.path.join(HERE, "patch_*.tsv.gz")))
    if not files or not os.path.exists(DB):
        return
    c = sqlite3.connect(DB, timeout=120)
    c.execute("CREATE TABLE IF NOT EXISTS _patch(name TEXT PRIMARY KEY)")
    done = {r[0] for r in c.execute("SELECT name FROM _patch")}
    for f in files:
        nm = os.path.basename(f)
        if nm in done:
            continue
        print("Correggo il catalogo (%s)..." % nm, flush=True)
        with gzip.open(f, "rt", encoding="utf-8") as g:
            head = g.readline().rstrip("\n").split("\t")
            table, key, cols = head[0], head[1], head[2:]
            have = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table)}
            for col in cols:
                if col not in have:
                    c.execute("ALTER TABLE %s ADD COLUMN %s TEXT" % (table, col))
            sql = "UPDATE %s SET %s WHERE %s=?" % (table, ",".join("%s=?" % x for x in cols), key)
            rows = []
            def flush():
                with _wlock:
                    c.executemany(sql, rows)
                    c.commit()
                rows.clear()
                time.sleep(0.05)
            for line in g:
                v = line.rstrip("\n").split("\t")
                rows.append([x or None for x in v[1:]] + [int(v[0]) if table == "person" else v[0]])
                if len(rows) >= 1000:
                    flush()
            flush()
        c.execute("INSERT INTO _patch VALUES(?)", (nm,))
        c.commit()
        print("Fatto: %s" % nm, flush=True)
    c.close()

_wlock = threading.Lock()
def add_albums(people, albums):
    with no_build():
        return _add_albums(people, albums)

def _add_albums(people, albums):
    """Inserisce (o sostituisce) dischi aggiunti a mano, tenendo aggiornato l'indice di ricerca."""
    with _wlock:
        c = sqlite3.connect(DB, timeout=60)
        try:
            c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            rev = lambda a: str(a.get("rev", 1))
            todo = [a for a in albums if (c.execute("SELECT v FROM meta WHERE k=?", ("extra:" + a["id"],)).fetchone() or [None])[0] != rev(a)]
            if not todo:
                return []
            mfresh, pfresh, wfresh = is_fresh(MATCH_DB), is_fresh(POOLS_F), is_fresh(WORKS_DB)
            fresh = is_fresh(SEARCH_DB)
            dumps = lambda v: json.dumps(v, ensure_ascii=False)
            newp, tunes, old, was = [], [], {}, {}
            for p in people:
                if not c.execute("SELECT 1 FROM person WHERE id=?", (p["id"],)).fetchone():
                    c.execute("INSERT INTO person(id,name,instrument,n_albums) VALUES(?,?,?,0)", (p["id"], p["name"], p["instrument"]))
                    newp.append(p["id"])
            for a in todo:
                aid = a["id"]
                again = c.execute("SELECT title FROM album WHERE id=?", (aid,)).fetchone()
                if again:   # versione corretta dello stesso disco
                    old[aid] = again[0] or ""
                    was[aid] = [i for (i,) in c.execute("SELECT DISTINCT person FROM credit WHERE album=? AND kind IN ('leader','musician')", (aid,))]
                    for i in was[aid]:
                        c.execute("UPDATE person SET n_albums=max(coalesce(n_albums,0)-1,0) WHERE id=?", (i,))
                    for (nm,) in c.execute("SELECT norm FROM track WHERE album=?", (aid,)).fetchall():
                        c.execute("UPDATE tune SET n=max(n-1,0) WHERE norm=?", (nm,))
                    for (cs,) in c.execute("SELECT composers FROM track WHERE album=?", (aid,)).fetchall():
                        for w in json.loads(cs or "[]"):
                            c.execute("DELETE FROM work WHERE name=? AND album=?", (w, aid))
                    for t in ("credit", "track"):
                        c.execute("DELETE FROM %s WHERE album=?" % t, (aid,))
                    c.execute("DELETE FROM album WHERE id=?", (aid,))
                L = [{"id": i, "n": c.execute("SELECT name FROM person WHERE id=?", (i,)).fetchone()[0]} for i in a["leaders"]]
                row = dict(id=aid, title=a["title"], year=a["year"], released=a["released"], leaders=dumps(L), label=a["label"], catno=a["catno"], label_id=a["label_id"],
                           styles=dumps(a["styles"]), formats=dumps(a["formats"]), versions=1, studios=dumps(a["studios"]), recorded="[]", notes=a["notes"], covers="[]", sessions="[]", comp=0)
                c.execute("INSERT INTO album(%s) VALUES(%s)" % (",".join(row), ",".join("?" * len(row))), list(row.values()))
                for i in a["leaders"]:
                    c.execute("INSERT INTO credit VALUES(?,?,'leader','','','',0)", (aid, i))
                for i, role, cat, trk in a["musicians"]:
                    c.execute("INSERT INTO credit VALUES(?,?,'musician',?,?,?,0)", (aid, i, role, cat, trk))
                for i, kind, role in a.get("staff", []):
                    c.execute("INSERT INTO credit VALUES(?,?,?,?,'','',0)", (aid, i, kind, role))
                for i in {m[0] for m in a["musicians"]} | set(a["leaders"]):
                    c.execute("UPDATE person SET n_albums=coalesce(n_albums,0)+1 WHERE id=?", (i,))
                for n, (t, d, comps) in enumerate(a["tracks"], 1):
                    nm = norm_title(t)
                    c.execute("INSERT INTO track VALUES(?,?,?,?,?,?,NULL,?)", (aid, n, str(n), t, d, dumps(comps), nm))
                    for w in comps:
                        c.execute("INSERT INTO work VALUES(?,?,?)", (w, t, aid))
                    if c.execute("SELECT 1 FROM tune WHERE norm=?", (nm,)).fetchone():
                        c.execute("UPDATE tune SET n=n+1 WHERE norm=?", (nm,))
                    elif nm:
                        c.execute("INSERT INTO tune VALUES(?,?,?,1,?)", (nm, t, dumps(comps), a["year"]))
                        tunes.append((t, nm))
                c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("extra:" + aid, rev(a)))
            c.commit()
            who = {i for a in todo for i in [m[0] for m in a["musicians"]] + a["leaders"] + was.get(a["id"], [])} | set(newp)
            pp = [c.execute("SELECT name,id,n_albums,instrument FROM person WHERE id=?", (i,)).fetchone() for i in who]
        finally:
            c.close()
        if fresh:   # indice di ricerca aggiornato al volo, senza rifarlo da capo
            s = sqlite3.connect(SEARCH_DB, timeout=60)
            for a in todo:
                rid = None
                if a["id"] in old:   # disco corretto: stessa riga, titolo e musicisti aggiornati
                    qs = fts_query(old[a["id"]])
                    rid = next((r[0] for r in s.execute("SELECT rowid, aid FROM fa WHERE fa MATCH ?", (qs,)) if r[1] == a["id"]), None) if qs else None
                if rid:
                    s.execute("UPDATE fa SET title=?, y=? WHERE rowid=?", (a["title"], a["year"], rid))
                    s.executemany("DELETE FROM pc WHERE person=? AND rid=?", [(i, rid) for i in was[a["id"]]])
                else:
                    rid = s.execute("INSERT INTO fa(title,aid,y) VALUES(?,?,?)", (a["title"], a["id"], a["year"])).lastrowid
                s.executemany("INSERT OR IGNORE INTO pc VALUES(?,?,0,?)", [(i, rid, a["year"]) for i in {m[0] for m in a["musicians"]} | set(a["leaders"])])
            for nm, i, n, ins_ in filter(None, pp):   # numero di dischi e anni di chi ci suona
                y = s.execute("SELECT min(y), max(y) FROM pc WHERE person=?", (i,)).fetchone()
                qs = fts_query(nm)
                row = next((r[0] for r in s.execute("SELECT rowid, pid FROM fp WHERE fp MATCH ?", (qs,)) if r[1] == i), None) if qs else None
                if row:
                    s.execute("UPDATE fp SET n=?, y0=?, y1=? WHERE rowid=?", (n, *y, row))
                elif i in newp:
                    s.execute("INSERT INTO fp(name,pid,n,inst,y0,y1) VALUES(?,?,?,?,?,?)", (nm, i, n, ins_, *y))
            s.executemany("INSERT INTO ft(title,norm) VALUES(?,?)", tunes)
            s.commit()
            s.close()
            os.utime(SEARCH_DB)
        if pfresh:
            os.utime(POOLS_F)
        if wfresh:   # pochi dischi in piu': i loro autori sono gia' scritti nei brani
            os.utime(WORKS_DB)
        if mfresh:
            m = sqlite3.connect(MATCH_DB, timeout=60)
            for a in todo:
                r = one("SELECT id, title, leaders, versions, formats, year FROM album WHERE id=?", a["id"])
                m.execute("DELETE FROM mt WHERE aid=?", (a["id"],))
                m.executemany("INSERT OR REPLACE INTO mt VALUES(?,?,?,?,?)", match_rows(r))
            m.commit()
            m.close()
            os.utime(MATCH_DB)
            match_albums.cache_clear()
        _person_named.cache_clear()
        _person_near.cache_clear()
        return [a["title"] for a in todo]

def apply_extra():
    """All'avvio: dischi di extra.json e proposte degli utenti gia' approvate."""
    path = os.path.join(HERE, "extra.json")
    done = []
    if os.path.exists(path) and os.path.exists(DB):
        X = json.load(open(path, encoding="utf-8"))
        done += add_albums(X["people"], X["albums"])
    for r in social.fb_approved():
        done += add_albums(r["people"], r["albums"])
    if done:
        print("Dischi aggiunti: %s" % ", ".join(done), flush=True)

# ---------------------------------------------------------------- "Manca un disco?": dal modulo al catalogo
INSTR = [("ts", "Tenor Saxophone", "tenor sax|sax tenore|saxo tenor|sassofono tenore|tenor$"), ("as", "Alto Saxophone", "alto sax|sax alto|sax contralto|saxo alto|sassofono contralto"),
         ("ss", "Soprano Saxophone", "soprano sax|sax soprano|saxo soprano|sassofono soprano"), ("bs", "Baritone Saxophone", "baritone sax|sax baritono|saxo bar"), ("sx", "Saxophone", "sax|sassofono"),
         ("b", "Double Bass", "double bass|contrabbasso|contrabajo|upright"), ("b", "Electric Bass", "electric bass|basso elettrico|bajo el"), ("b", "Bass", r"bass$|basso|bajo"),
         ("gt", "Guitar", "guit|chitarr"), ("og", "Organ", "organ|hammond|b3"), ("kb", "Keyboards", "keyb|tastier|teclad|synth|rhodes|piano elettrico|electric piano"), ("pn", "Piano", "pian"),
         ("pc", "Percussion", "perc|conga|bongo"), ("dr", "Drums", "drum|batteri|bater"), ("tp", "Trumpet", "trumpet|tromba|trompeta|flugel|flicorno|fliscorno"), ("tb", "Trombone", "tromb"),
         ("vo", "Vocals", "voc|voice|voz|canto|cant|sing"), ("fl", "Flute", "flut|flaut"), ("cl", "Clarinet", "clar"), ("vb", "Vibraphone", "vib"), ("vn", "Violin", "viol"), ("hm", "Harmonica", "harmonica|armonica"),
         ("ac", "Accordion", "accord|fisarm|acorde"), ("hp", "Harp", "harp|arpa")]
FAMILY = [{"ts", "as", "ss", "bs", "sx"}, {"pn", "kb", "og"}, {"dr", "pc"}]

def instr(txt):
    x = (txt or "").strip().lower()
    for cat, role, rx in INSTR:
        if x and re.search(rx, x):
            return cat, role
    return "", (txt or "").strip()[:40].title()

def resolve_person(name, cat):
    """La persona giusta tra gli omonimi: stesso nome e stesso strumento (o famiglia). None = persona nuova."""
    ids = fts("fp", "pid", name, 80)
    rows = [one("SELECT id,name,instrument,n_albums FROM person WHERE id=?", i) for i in ids]
    k = _words(name)
    rows = [r for r in rows if r and _words(clean(r["name"])) == k]
    rows.sort(key=lambda r: -(r["n_albums"] or 0))
    if not cat:
        return rows[0] if rows else None
    fam = next((f for f in FAMILY if cat in f), {cat})
    for ok in (lambda r: r["instrument"] == cat, lambda r: r["instrument"] in fam, lambda r: not r["instrument"]):
        for r in rows:
            if ok(r):
                return r
    return None

def build_disc(d, fid):
    """Dal modulo compilato a mano a un disco del catalogo; dice anche chi e' stato riconosciuto."""
    lines = lambda k: [x.strip() for x in str(d.get(k) or "").splitlines() if x.strip()]
    people, who, seen = [], [], {}
    base = (one("SELECT max(id) m FROM person") or {}).get("m") or 0
    base = max(base, 900000000)
    def person(name, cat):
        key = " ".join(_words(name)) or name.lower()
        if key in seen:
            return seen[key]
        r = resolve_person(name, cat)
        if r:
            pid = r["id"]
        else:
            pid = base + len(people) + 1
            people.append({"id": pid, "name": name, "instrument": cat})
        who.append({"n": name, "new": not r, "id": pid, "inst": (r or {}).get("instrument") or cat, "k": (r or {}).get("n_albums") or 0})
        seen[key] = pid
        return pid
    mus = []
    for x in lines("mus")[:60]:
        nm, _, ins_ = re.sub(r"\s+[-–—]\s+|\s*:\s*", "\t", x, count=1).partition("\t")
        cat, role = instr(ins_)
        if nm.strip():
            mus.append([person(nm.strip()[:80], cat), role, cat, ""])
    art = str(d.get("artist") or "").strip()
    whole = " ".join(_words(art)) in seen or resolve_person(art, "")
    names = [art] if whole else [x.strip() for x in re.split(r"\s*[,&]\s*", art) if x.strip()]
    leaders = []
    for nm in names[:6]:
        i = person(nm[:80], "")
        if i not in leaders:
            leaders.append(i)
    tracks = []
    for x in lines("tracks")[:80]:
        x = re.sub(r"^\d{1,2}[.)]\s*", "", x)
        m = re.search(r"\s*[-–(]?\s*(\d{1,2}:\d{2})\)?$", x)
        dur = m.group(1) if m else ""
        x = x[:m.start()] if m else x
        t, _, co = re.sub(r"\s+[-–—]\s+", "\t", x, count=1).partition("\t")
        if t.strip():
            tracks.append([t.strip()[:200], dur, [z.strip()[:80] for z in re.split(r"\s*[,/&]\s*", co) if z.strip()][:4]])
    y = re.search(r"\d{4}", str(d.get("year") or ""))
    lab = str(d.get("label") or "").strip()[:80]
    lr = one("SELECT label, label_id FROM album WHERE label=? LIMIT 1", lab) if lab else None
    a = {"id": "u%d" % fid, "rev": 1, "title": str(d.get("title") or "").strip()[:200], "year": int(y.group(0)) if y else None, "released": y.group(0) if y else "", "leaders": leaders,
         "label": (lr or {}).get("label") or lab or None, "label_id": (lr or {}).get("label_id"), "catno": "", "styles": [x.strip() for x in str(d.get("genre") or "").split(",") if x.strip()][:3], "formats": [],
         "studios": [], "notes": "", "musicians": mus, "staff": [], "tracks": tracks}
    return {"people": people, "albums": [a], "who": who}

def approve_disc(d, fid):
    r = build_disc(d, fid)
    add_albums(r["people"], r["albums"])
    return r

def exists_disc(d):
    a = match_one(d.get("artist"), d.get("title"))
    return a if a and _words(a["t"]) == _words(str(d.get("title") or "")) else None

social.BUILD, social.APPROVE, social.EXISTS = build_disc, approve_disc, exists_disc

if __name__ == "__main__":
    if "--indici" in sys.argv:
        build_main()
    if not assemble() and not os.path.exists(DB):
        sys.exit("Manca catalog.sqlite nella stessa cartella di server.py")
    load_about()
    try:
        apply_extra()
    except Exception as e:
        print("Dischi aggiunti a mano non caricati:", e, flush=True)
    load_pools()
    threading.Thread(target=warmup, daemon=True).start()
    threading.Thread(target=aicheck.worker, daemon=True).start()
    print("Discopedia: apri http://localhost:%d  (Ctrl+C per fermare)" % PORT)
    threading.Timer(1.0, lambda: webbrowser.open("http://localhost:%d" % PORT)).start()
    Server(("127.0.0.1", PORT), H).serve_forever()
