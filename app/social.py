"""Discopedia: parte social (account, amici, libreria condivisa, attività, messaggi).
Tutto in social.sqlite, accanto al catalogo. Le password sono salvate solo come hash (PBKDF2)."""
import base64, hashlib, hmac, json, os, re, secrets, smtplib, sqlite3, threading, time
from email.message import EmailMessage
from email.utils import formataddr

HERE = os.path.dirname(os.path.abspath(__file__))
SDB = os.path.join(HERE, "social.sqlite")
_lock = threading.Lock()
_local = threading.local()
LEADERS = None  # funzione del catalogo: album id -> [(id, nome)], impostata da server.py
FAILS = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS user(id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE, name TEXT, email TEXT,
  ph TEXT, salt TEXT, inst TEXT, bio TEXT, photo BLOB, private INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS sess(tok TEXT PRIMARY KEY, uid INTEGER, created INTEGER);
CREATE TABLE IF NOT EXISTS follow(a INTEGER, b INTEGER, status TEXT, ts INTEGER, seen INTEGER DEFAULT 0, PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS lib(uid INTEGER, album TEXT, card TEXT, ts INTEGER, PRIMARY KEY(uid,album));
CREATE TABLE IF NOT EXISTS pl(uid INTEGER PRIMARY KEY, data TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS art(uid INTEGER PRIMARY KEY, data TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS msg(id INTEGER PRIMARY KEY, a INTEGER, b INTEGER, text TEXT, ts INTEGER, read INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS fb(id INTEGER PRIMARY KEY, uid INTEGER, kind TEXT, data TEXT, status TEXT DEFAULT 'new', res TEXT, ip TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS block(a INTEGER, b INTEGER, PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS report(id INTEGER PRIMARY KEY, a INTEGER, target INTEGER, reason TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS event(id INTEGER PRIMARY KEY, uid INTEGER, kind TEXT, ref TEXT, card TEXT, ts INTEGER);
CREATE INDEX IF NOT EXISTS ev_u ON event(uid, ts);
CREATE INDEX IF NOT EXISTS fo_b ON follow(b);
CREATE INDEX IF NOT EXISTS msg_ab ON msg(a, b, ts);
CREATE TABLE IF NOT EXISTS code(email TEXT PRIMARY KEY, h TEXT, exp INTEGER, tries INTEGER, sent INTEGER, nhour INTEGER, hour INTEGER);
CREATE TABLE IF NOT EXISTS ticket(tok TEXT PRIMARY KEY, email TEXT, exp INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS user_email ON user(email COLLATE NOCASE) WHERE email IS NOT NULL AND email<>'';
"""
MAILCONF = os.path.join(HERE, "mail.json")

def mailconf():
    try:
        with open(MAILCONF) as f:
            return json.load(f)
    except Exception:
        return None

def app_name():
    return (mailconf() or {}).get("app") or "Discopedia"

MAILTXT = {
    "it": ("{code} è il tuo codice per {app}", "Ciao,\n\nil tuo codice per entrare in {app} è:\n\n    {code}\n\nVale 10 minuti. Se non l’hai chiesto tu, ignora questa email: senza il codice nessuno può entrare.\n"),
    "en": ("{code} is your {app} code", "Hi,\n\nyour code to sign in to {app} is:\n\n    {code}\n\nIt works for 10 minutes. If you didn’t ask for it, ignore this email: nobody can get in without the code.\n"),
    "es": ("{code} es tu código de {app}", "Hola:\n\ntu código para entrar en {app} es:\n\n    {code}\n\nSirve durante 10 minutos. Si no lo has pedido tú, ignora este email: sin el código nadie puede entrar.\n"),
}

def send_mail(to, code, lang):
    """Invia il codice. Senza mail.json (prove sul Mac) il codice compare nel Terminale."""
    conf = mailconf()
    subj, body = MAILTXT.get(lang, MAILTXT["en"])
    app = app_name()
    subj, body = subj.format(code=code, app=app), body.format(code=code, app=app)
    if not conf:
        print("\n>>> Codice per %s: %s  (email non configurata: vedi LEGGIMI.txt)\n" % (to, code), flush=True)
        return True
    m = EmailMessage()
    m["Subject"], m["To"] = subj, to
    m["From"] = conf.get("from") or formataddr((app, conf["user"]))
    m.set_content(body)
    port = int(conf.get("port", 587))
    if port == 465:
        srv = smtplib.SMTP_SSL(conf["host"], port, timeout=20)
    else:
        srv = smtplib.SMTP(conf["host"], port, timeout=20)
        srv.starttls()
    try:
        srv.login(conf["user"], conf["password"])
        srv.send_message(m)
    finally:
        srv.quit()
    return True

class Err(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status

_ready, _readylock = [], threading.Lock()
def _setup(c):
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(user)")}
    for col in ("ig", "fb", "web"):
        if col not in have:
            c.execute("ALTER TABLE user ADD COLUMN %s TEXT" % col)
    c.execute("UPDATE user SET inst='' WHERE inst IS NOT NULL AND inst<>''")  # campo strumento tolto
    c.commit()

def c():
    if not hasattr(_local, "c"):
        _local.c = sqlite3.connect(SDB, check_same_thread=False, timeout=15)
        _local.c.row_factory = sqlite3.Row
        _local.c.execute("PRAGMA journal_mode=WAL")
        with _readylock:   # diverso da _lock: run() lo tiene gia' quando arriva qui
            if not _ready:   # una volta sola per avvio: prima si rifaceva (scrivendo) a ogni richiesta
                _setup(_local.c)
                _ready.append(1)
    return _local.c

def q(sql, *a):
    return [dict(r) for r in c().execute(sql, a)]

def one(sql, *a):
    r = c().execute(sql, a).fetchone()
    return dict(r) if r else None

def run(sql, *a):
    with _lock:
        cur = c().execute(sql, a)
        c().commit()
        return cur

def now():
    return int(time.time())

def hpw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()

# ---------------------------------------------------------------- utenti
def pub(u, me=None, full=False):
    """Scheda pubblica di un utente (mai email o password)."""
    d = {"id": u["id"], "u": u["username"], "n": u["name"] or u["username"], "inst": "",
         "ph": bool(u.get("photo")), "priv": bool(u.get("private"))}
    if full:
        d["bio"] = u.get("bio") or ""
        d["links"] = {k: u.get(k) or "" for k in ("ig", "fb", "web")}
    return d

def user_by_name(name):
    u = one("SELECT * FROM user WHERE username=?", (name or "").lstrip("@"))
    if not u:
        raise Err("nouser", 404)
    return u

def rel(me, other):
    """Rapporto tra me e l'altro: io lo seguo? lui segue me? amici = entrambi."""
    if not me:
        return {"out": None, "inn": None, "friends": False, "blocked": False}
    o = one("SELECT status FROM follow WHERE a=? AND b=?", me, other)
    i = one("SELECT status FROM follow WHERE a=? AND b=?", other, me)
    out, inn = o and o["status"], i and i["status"]
    bl = bool(one("SELECT 1 x FROM block WHERE (a=? AND b=?) OR (a=? AND b=?)", me, other, other, me))
    return {"out": out, "inn": inn, "friends": out == "ok" and inn == "ok", "blocked": bl}

def can_see(me, u):
    """La libreria e l'attività si vedono se il profilo è pubblico o se lo segui (accettato)."""
    if me == u["id"]:
        return True
    if not me or rel(me, u["id"])["blocked"]:
        return False
    if not u["private"]:
        return True
    return bool(one("SELECT 1 x FROM follow WHERE a=? AND b=? AND status='ok'", me, u["id"]))

def lib_of(uid):
    return {r["album"]: json.loads(r["card"]) for r in q("SELECT album, card FROM lib WHERE uid=? ORDER BY ts DESC", uid)}

def artists_of(albums):
    out = {}
    for aid in albums:
        for pid, n in (LEADERS(aid) if LEADERS else []):
            out.setdefault(pid, [n, 0])[1] += 1
    return out

def in_common(a, b):
    la, lb = set(lib_of(a)), set(lib_of(b))
    aa, ab = artists_of(la), artists_of(lb)
    return {"albums": len(la & lb), "artists": len(set(aa) & set(ab)), "total": len(lb)}

def counts(uid):
    return {"followers": one("SELECT count(*) n FROM follow WHERE b=? AND status='ok'", uid)["n"],
            "following": one("SELECT count(*) n FROM follow WHERE a=? AND status='ok'", uid)["n"],
            "albums": one("SELECT count(*) n FROM lib WHERE uid=?", uid)["n"]}

def badges(uid):
    return {"req": one("SELECT count(*) n FROM follow WHERE b=? AND status='req'", uid)["n"],
            "newf": one("SELECT count(*) n FROM follow WHERE b=? AND status='ok' AND seen=0", uid)["n"],
            "msgs": one("SELECT count(*) n FROM msg WHERE b=? AND read=0", uid)["n"]}

# ---------------------------------------------------------------- azioni
EMAIL_RX = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")

def hcode(email, code):
    return hashlib.sha256(("%s|%s" % (email, code)).encode()).hexdigest()

def sendcode(me, b):
    """Primo passo: l'email. Arriva un codice di 6 cifre, valido 10 minuti. Niente password."""
    email = (b.get("email") or "").strip().lower()
    if not EMAIL_RX.match(email) or len(email) > 120:
        raise Err("bademail")
    r = one("SELECT * FROM code WHERE email=?", email)
    t, hr = now(), now() // 3600
    if r and t - (r["sent"] or 0) < 40:
        raise Err("wait", 429)
    nh = (r["nhour"] + 1) if r and r["hour"] == hr else 1
    if nh > 6:
        raise Err("slow", 429)
    ip = b.get("_ip") or "?"
    hits = [x for x in FAILS.get(ip, []) if t - x < 3600]
    if len(hits) >= 20:
        raise Err("slow", 429)
    FAILS[ip] = hits + [t]
    code = "%06d" % secrets.randbelow(1000000)
    run("INSERT OR REPLACE INTO code VALUES(?,?,?,?,?,?,?)", email, hcode(email, code), t + 600, 0, t, nh, hr)
    try:
        send_mail(email, code, (b.get("lang") or "it")[:2])
    except Exception as e:
        print("Invio email fallito:", e, flush=True)
        raise Err("mailfail", 502)
    return {"ok": True, "dev": mailconf() is None}

def verify(me, b):
    email = (b.get("email") or "").strip().lower()
    code = re.sub(r"\D", "", b.get("code") or "")
    r = one("SELECT * FROM code WHERE email=?", email)
    if not r or r["exp"] < now():
        raise Err("expired")
    if r["tries"] >= 5:
        raise Err("toomany", 429)
    if not hmac.compare_digest(r["h"], hcode(email, code)):
        run("UPDATE code SET tries=tries+1 WHERE email=?", email)
        raise Err("badcode")
    run("DELETE FROM code WHERE email=?", email)
    u = one("SELECT id FROM user WHERE email=?", email)
    if u:
        return {"_login": u["id"]}
    tok = secrets.token_urlsafe(24)
    run("INSERT INTO ticket VALUES(?,?,?)", tok, email, now() + 1800)
    return {"new": True, "ticket": tok, "email": email}

def signup(me, b):
    """Email già verificata con il codice: si sceglie solo il nome utente."""
    tk = one("SELECT * FROM ticket WHERE tok=?", b.get("ticket") or "")
    if not tk or tk["exp"] < now():
        raise Err("expired")
    un = (b.get("username") or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]{3,24}", un):
        raise Err("baduser")
    if one("SELECT 1 x FROM user WHERE username=?", un):
        raise Err("taken")
    old = one("SELECT id FROM user WHERE email=?", tk["email"])
    if old:
        return {"_login": old["id"]}
    cur = run("INSERT INTO user(username,name,email,inst,bio,private,created) VALUES(?,?,?,?,?,?,?)",
              un, (b.get("name") or un).strip()[:60], tk["email"], (b.get("inst") or "")[:60], "", 0, now())
    run("DELETE FROM ticket WHERE tok=?", tk["tok"])
    return {"_login": cur.lastrowid}

def checkname(me, p):
    un = (arg(p, "u") or "").strip().lstrip("@")
    return {"ok": bool(re.fullmatch(r"[A-Za-z0-9_.]{3,24}", un)) and not one("SELECT 1 x FROM user WHERE username=?", un)}

def new_session(uid):
    tok = secrets.token_urlsafe(32)
    run("INSERT INTO sess VALUES(?,?,?)", tok, uid, now())
    return tok

def who(tok):
    if not tok:
        return None
    r = one("SELECT uid FROM sess WHERE tok=?", tok)
    return r and r["uid"]

def logout(me, b, tok=None):
    run("DELETE FROM sess WHERE tok=?", tok)
    return {"ok": True, "_logout": True}

def need(me):
    if not me:
        raise Err("login", 401)

def api_me(me, p):
    if not me:
        return {"user": None}
    u = one("SELECT * FROM user WHERE id=?", me)
    if not u:
        return {"user": None}
    d = pub(u, me, True)
    d["email"] = u["email"] or ""
    if is_admin(me):
        d["admin"], d["fbn"] = True, fb_new()
    return {"user": d, "counts": counts(me), "badges": badges(me)}

def profile(me, b):
    need(me)
    u = one("SELECT * FROM user WHERE id=?", me)
    photo = u["photo"]
    if "photo" in b:
        if b["photo"]:
            m = re.match(r"data:image/(jpeg|png|webp);base64,(.+)$", b["photo"])
            if not m:
                raise Err("badphoto")
            photo = base64.b64decode(m.group(2))
            if len(photo) > 400_000:
                raise Err("bigphoto")
        else:
            photo = None
    def clink(k, v):
        v = (v or "").strip()[:200]
        if k == "ig":
            v = re.sub(r"^(https?://)?(www\.)?instagram\.com/", "", v).strip("/@ ")
        if k == "web" and v and not v.startswith("http"):
            v = "https://" + v
        return v
    if "links" in b and isinstance(b["links"], dict):
        run("UPDATE user SET ig=?, fb=?, web=? WHERE id=?", *[clink(k, b["links"].get(k)) for k in ("ig", "fb", "web")], me)
    run("UPDATE user SET name=?, inst=?, bio=?, private=?, photo=? WHERE id=?",
        (b.get("name") or u["name"] or "").strip()[:60], (b.get("inst", u["inst"]) or "")[:60], (b.get("bio", u["bio"]) or "")[:400],
        1 if b.get("private", u["private"]) else 0, photo, me)
    if u["private"] and not b.get("private", u["private"]):  # profilo tornato pubblico: accetta le richieste
        run("UPDATE follow SET status='ok' WHERE b=? AND status='req'", me)
    return api_me(me, {})

def delete_account(me, b):
    need(me)
    u = one("SELECT * FROM user WHERE id=?", me)
    if (b.get("confirm") or "").strip().lstrip("@").lower() != u["username"].lower():
        raise Err("badconfirm", 403)
    for sql in ("DELETE FROM follow WHERE a=? OR b=?", "DELETE FROM msg WHERE a=? OR b=?", "DELETE FROM block WHERE a=? OR b=?"):
        run(sql, me, me)
    for sql in ("DELETE FROM lib WHERE uid=?", "DELETE FROM pl WHERE uid=?", "DELETE FROM art WHERE uid=?", "DELETE FROM event WHERE uid=?", "DELETE FROM sess WHERE uid=?", "UPDATE fb SET uid=NULL WHERE uid=?", "DELETE FROM user WHERE id=?"):
        run(sql, me)
    return {"ok": True, "_logout": True}

def follow(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    if u["id"] == me:
        raise Err("self")
    if rel(me, u["id"])["blocked"]:
        raise Err("blocked", 403)
    st = "req" if u["private"] else "ok"
    run("INSERT OR IGNORE INTO follow(a,b,status,ts,seen) VALUES(?,?,?,?,0)", me, u["id"], st, now())
    if st == "ok":
        run("INSERT INTO event(uid,kind,ref,card,ts) VALUES(?,?,?,?,?)", me, "follow", str(u["id"]), json.dumps(pub(u)), now())
    return user(me, {"u": [u["username"]]})

def unfollow(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("DELETE FROM follow WHERE a=? AND b=?", me, u["id"])
    return user(me, {"u": [u["username"]]})

def accept(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("UPDATE follow SET status='ok', seen=1 WHERE a=? AND b=?", u["id"], me)
    return {"ok": True}

def decline(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("DELETE FROM follow WHERE a=? AND b=?", u["id"], me)
    return {"ok": True}

def block(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("INSERT OR IGNORE INTO block VALUES(?,?)", me, u["id"])
    run("DELETE FROM follow WHERE (a=? AND b=?) OR (a=? AND b=?)", me, u["id"], u["id"], me)
    return {"ok": True}

def unblock(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("DELETE FROM block WHERE a=? AND b=?", me, u["id"])
    return {"ok": True}

def report(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    run("INSERT INTO report(a,target,reason,ts) VALUES(?,?,?,?)", me, u["id"], (b.get("reason") or "")[:500], now())
    return {"ok": True}

def saved_ids():
    return [r["album"] for r in q("SELECT album FROM lib GROUP BY album ORDER BY max(ts) DESC LIMIT 20000")]

def lib_sync(me, b):
    """La libreria del telefono si unisce a quella dell'account (niente va perso)."""
    need(me)
    for card in (b.get("add") or [])[:2000]:
        if not isinstance(card, dict) or not card.get("id"):
            continue
        aid = str(card["id"])[:40]
        old = one("SELECT card FROM lib WHERE uid=? AND album=?", me, aid)
        if old:   # gia' in libreria: aggiorna solo il formato (streaming/file/fisico), vince il piu' recente
            try:
                o, fu = json.loads(old["card"]), int(card.get("fu") or 0)
            except (ValueError, TypeError):
                continue
            if fu > int(o.get("fu") or 0):
                o["f"] = [x for x in ("s", "m", "p") if x in (card.get("f") or [])]
                o["fu"] = fu
                run("UPDATE lib SET card=? WHERE uid=? AND album=?", json.dumps(o), me, aid)
            continue
        cur = run("INSERT OR IGNORE INTO lib VALUES(?,?,?,?)", me, aid, json.dumps(card)[:4000], now())
        if cur.rowcount and b.get("live"):
            run("INSERT INTO event(uid,kind,ref,card,ts) VALUES(?,?,?,?,?)", me, "save", aid, json.dumps(card)[:4000], now())
    for aid in (b.get("del") or [])[:2000]:
        run("DELETE FROM lib WHERE uid=? AND album=?", me, str(aid))
        run("DELETE FROM event WHERE uid=? AND kind='save' AND ref=?", me, str(aid))
    return {"lib": list(lib_of(me).values())}

def send(me, b):
    need(me)
    u = user_by_name(b.get("u"))
    r = rel(me, u["id"])
    if r["blocked"] or not r["friends"]:
        raise Err("onlyfriends", 403)
    text = (b.get("text") or "").strip()[:2000]
    if text:
        run("INSERT INTO msg(a,b,text,ts) VALUES(?,?,?,?)", me, u["id"], text, now())
    return thread(me, {"u": [u["username"]]})

# ---------------------------------------------------------------- "Manca un disco?" e segnalazioni
BUILD = APPROVE = EXISTS = None   # impostate da server.py
ADMIN = {"f848c4fffa31c303bd0288e5e29034c0b74ba5e0daca969ade35fe0f6f0d7220"}   # impronta dell'email di chi gestisce il sito

def is_admin(me):
    u = one("SELECT email FROM user WHERE id=?", me) if me else None
    return bool(u and u["email"] and hashlib.sha256(("discopedia-admin:" + u["email"].strip().lower()).encode()).hexdigest() in ADMIN)

def fb_new():
    return one("SELECT count(*) n FROM fb WHERE status='new'")["n"]

def fb_clean(b):
    d = {k: str(b.get(k) or "")[:n] for k, n in (("title", 200), ("artist", 200), ("year", 20), ("label", 80), ("genre", 80), ("mus", 4000), ("tracks", 8000), ("link", 400), ("text", 3000), ("page", 200), ("ptitle", 200))}
    return {k: v.strip() for k, v in d.items() if v.strip()}

def fb(me, b):
    """Chiunque puo' scrivere, anche senza account; al massimo 15 invii l'ora per indirizzo."""
    ip = hashlib.sha256((b.get("_ip") or "").encode()).hexdigest()[:16]
    if one("SELECT count(*) n FROM fb WHERE ip=? AND ts>?", ip, now() - 3600)["n"] >= 15:
        raise Err("slow", 429)
    kind = "disc" if b.get("kind") == "disc" else "bug"
    d = fb_clean(b)
    if kind == "disc":
        if not d.get("title") or not d.get("artist"):
            raise Err("fbneed")
        dup = None if b.get("force") else EXISTS(d)
        if dup:
            return {"dup": dup}
    elif not d.get("text"):
        raise Err("fbempty")
    run("INSERT INTO fb(uid,kind,data,ip,ts) VALUES(?,?,?,?,?)", me, kind, json.dumps(d), ip, now())
    return {"ok": True}

def need_admin(me):
    if not is_admin(me):
        raise Err("forbidden", 403)

def fblist(me, p):
    need_admin(me)
    out = []
    for r in q("SELECT * FROM fb WHERE status='new' ORDER BY ts LIMIT 100"):
        u = one("SELECT * FROM user WHERE id=?", r["uid"]) if r["uid"] else None
        x = {"id": r["id"], "kind": r["kind"], "d": json.loads(r["data"]), "ts": r["ts"], "by": pub(u) if u else None}
        if r["kind"] == "disc":
            x["who"] = BUILD(x["d"], r["id"])["who"]
        out.append(x)
    return {"list": out}

def fbdo(me, b):
    need_admin(me)
    r = one("SELECT * FROM fb WHERE id=? AND status='new'", int(b.get("id") or 0))
    if not r:
        raise Err("notfound", 404)
    do = b.get("do")
    if do == "edit":
        run("UPDATE fb SET data=? WHERE id=?", json.dumps(fb_clean(b)), r["id"])
    elif do == "ok" and r["kind"] == "disc":
        res = APPROVE(json.loads(r["data"]), r["id"])
        run("UPDATE fb SET status='ok', res=? WHERE id=?", json.dumps({"people": res["people"], "albums": res["albums"]}), r["id"])
        return {"ok": True, "album": res["albums"][0]["id"]}
    else:
        run("UPDATE fb SET status=? WHERE id=?", "done" if r["kind"] == "bug" else "no", r["id"])
    return {"ok": True}

def fb_approved():
    return [json.loads(r["res"]) for r in q("SELECT res FROM fb WHERE status='ok' AND res IS NOT NULL ORDER BY id")]

# ---------------------------------------------------------------- letture
def arg(p, k, d=""):
    return (p.get(k) or [d])[0]

def user(me, p):
    u = user_by_name(arg(p, "u"))
    r = rel(me, u["id"])
    if r["blocked"] and me != u["id"]:
        return {"user": pub(u), "rel": r, "hidden": True}
    d = {"user": pub(u, me, True), "rel": r, "counts": counts(u["id"]), "me": me == u["id"]}
    if can_see(me, u):
        L = lib_of(u["id"])
        d["lib"] = list(L.values())[:300]
        d["feed"] = feed_rows([u["id"]], 20)
        ar = artists_of(L)
        d["artists"] = [{"id": k, "n": v[0], "k": v[1]} for k, v in sorted(ar.items(), key=lambda x: -x[1][1])[:24]]
    else:
        d["locked"] = True
    if me and me != u["id"] and r["friends"]:
        mine, theirs = lib_of(me), lib_of(u["id"])
        both = [theirs[a] for a in theirs if a in mine]
        am, at = artists_of(mine), artists_of(theirs)
        common = sorted(set(am) & set(at), key=lambda k: -(am[k][1] + at[k][1]))
        d["common"] = {"albums": both[:60], "artists": [{"id": k, "n": am[k][0]} for k in common[:30]],
                       "na": len(both), "nr": len(common),
                       "tip": [theirs[a] for a in theirs if a not in mine][:12]}
    if me == u["id"]:
        d["badges"] = badges(me)
    return d

def people(me, p):
    """Amici (si seguono a vicenda), chi segui, chi ti segue, richieste in attesa."""
    need(me)
    tab = arg(p, "tab", "friends")
    if tab == "following":
        ids = [r["b"] for r in q("SELECT b FROM follow WHERE a=? AND status='ok' ORDER BY ts DESC", me)]
    elif tab == "followers":
        ids = [r["a"] for r in q("SELECT a FROM follow WHERE b=? AND status='ok' ORDER BY ts DESC", me)]
        run("UPDATE follow SET seen=1 WHERE b=? AND status='ok'", me)
    elif tab == "requests":
        ids = [r["a"] for r in q("SELECT a FROM follow WHERE b=? AND status='req' ORDER BY ts DESC", me)]
    else:
        ids = [r["b"] for r in q("""SELECT f.b FROM follow f JOIN follow g ON g.a=f.b AND g.b=f.a AND g.status='ok'
                                    WHERE f.a=? AND f.status='ok' ORDER BY f.ts DESC""", me)]
    out = []
    for i in ids:
        u = one("SELECT * FROM user WHERE id=?", i)
        if not u:
            continue
        d = pub(u)
        r = rel(me, i)
        d["rel"] = r
        if r["friends"]:
            d["common"] = in_common(me, i)
            last = one("SELECT ts FROM event WHERE uid=? ORDER BY ts DESC LIMIT 1", i)
            d["last"] = last and last["ts"]
        out.append(d)
    new = [r["a"] for r in q("SELECT a FROM follow WHERE b=? AND status='ok' AND seen=0", me)]
    return {"tab": tab, "people": out, "counts": counts(me), "badges": badges(me), "new": new}

def find(me, p):
    s = arg(p, "q").strip().lstrip("@")
    if len(s) < 2:
        return {"people": []}
    like = "%" + s.replace("%", "") + "%"
    rows = q("SELECT * FROM user WHERE username LIKE ? OR name LIKE ? ORDER BY length(username) LIMIT 40", like, like)
    return {"people": [dict(pub(u), rel=rel(me, u["id"])) for u in rows if u["id"] != me and not rel(me, u["id"])["blocked"]]}

def suggest(me, p):
    """Persone che potresti conoscere: seguite dai tuoi amici, poi chi ha gusti vicini ai tuoi."""
    need(me)
    mine = set(r["b"] for r in q("SELECT b FROM follow WHERE a=?", me)) | {me}
    blocked = set(r["b"] for r in q("SELECT b FROM block WHERE a=?", me)) | set(r["a"] for r in q("SELECT a FROM block WHERE b=?", me))
    via = {}
    for r in q("""SELECT f2.b cand, u.name via FROM follow f1 JOIN follow f2 ON f2.a=f1.b AND f2.status='ok'
                  JOIN user u ON u.id=f1.b WHERE f1.a=? AND f1.status='ok'""", me):
        if r["cand"] not in mine and r["cand"] not in blocked:
            via.setdefault(r["cand"], []).append(r["via"])
    for r in q("SELECT a FROM follow WHERE b=? AND status='ok'", me):  # ti segue, tu no
        if r["a"] not in mine and r["a"] not in blocked:
            via.setdefault(r["a"], [])
    out = []
    for i, names in sorted(via.items(), key=lambda x: -len(x[1]))[:20]:
        u = one("SELECT * FROM user WHERE id=?", i)
        if u:
            d = pub(u)
            d["via"] = names[:2]
            d["nvia"] = len(names)
            d["follows_me"] = bool(one("SELECT 1 x FROM follow WHERE a=? AND b=? AND status='ok'", i, me))
            out.append(d)
    if len(out) < 8:  # gusti vicini: artisti in comune con profili pubblici
        am = artists_of(lib_of(me))
        if am:
            seen = {d["id"] for d in out} | mine | blocked
            cand = []
            for u in q("SELECT * FROM user WHERE private=0 ORDER BY created DESC LIMIT 400"):
                if u["id"] in seen:
                    continue
                k = len(set(am) & set(artists_of(lib_of(u["id"]))))
                if k:
                    cand.append((k, u))
            for k, u in sorted(cand, key=lambda x: -x[0])[:8 - len(out)]:
                d = pub(u)
                d["taste"] = k
                out.append(d)
    if len(out) < 8:  # pochi iscritti: mostra anche chi e' appena arrivato
        seen = {d["id"] for d in out} | mine | blocked
        for u in q("SELECT * FROM user WHERE private=0 ORDER BY created DESC LIMIT 30"):
            if u["id"] not in seen and len(out) < 12:
                d = pub(u)
                d["new"] = True
                out.append(d)
    return {"people": out}

def pls_sync(me, b):
    """Playlist: quelle del telefono si uniscono a quelle dell'account (vince la modifica piu' recente)."""
    need(me)
    r = one("SELECT data FROM pl WHERE uid=?", me)
    have = {p["id"]: p for p in json.loads(r["data"]) if isinstance(p, dict) and p.get("id")} if r else {}
    for p in (b.get("pls") or [])[:200]:
        if isinstance(p, dict) and p.get("id"):
            p = {"id": str(p["id"])[:40], "n": str(p.get("n") or "")[:80], "u": int(p.get("u") or 0), "del": bool(p.get("del")),
                 "items": [x for x in (p.get("items") or [])[:500] if isinstance(x, dict)]}
            if p["id"] not in have or p["u"] >= have[p["id"]].get("u", 0):
                have[p["id"]] = p
    data = json.dumps(list(have.values()))[:3000000]
    run("INSERT OR REPLACE INTO pl VALUES(?,?,?)", me, data, now())
    return {"pls": list(have.values())}

def feed_rows(uids, n=60):
    if not uids:
        return []
    ph = ",".join("?" * len(uids))
    rows = q("SELECT * FROM event WHERE uid IN (%s) ORDER BY ts DESC LIMIT %d" % (ph, n), *uids)
    users = {}
    out = []
    for r in rows:
        if r["uid"] not in users:
            u = one("SELECT * FROM user WHERE id=?", r["uid"])
            users[r["uid"]] = u and pub(u)
        if users[r["uid"]]:
            out.append({"who": users[r["uid"]], "kind": r["kind"], "card": json.loads(r["card"] or "{}"), "ts": r["ts"]})
    return out

def feed(me, p):
    need(me)
    ids = [r["b"] for r in q("SELECT b FROM follow WHERE a=? AND status='ok'", me)]
    return {"feed": feed_rows(ids)}

def common(me, p):
    """Cosa abbiamo in comune: io e gli amici scelti. Prima ciò che piace a tutti, poi alla maggioranza."""
    need(me)
    ids = [me]
    for x in arg(p, "u").split(","):
        if x.strip():
            u = user_by_name(x.strip())
            if not rel(me, u["id"])["friends"]:
                raise Err("onlyfriends", 403)
            ids.append(u["id"])
    libs = {i: lib_of(i) for i in ids}
    n = len(ids)
    cnt, cards = {}, {}
    for i, L in libs.items():
        for a, card in L.items():
            cnt[a] = cnt.get(a, 0) + 1
            cards[a] = card
    arts = {}
    for i, L in libs.items():
        for pid, (nm, k) in artists_of(L).items():
            arts.setdefault(pid, [nm, set()])[1].add(i)
    albums = sorted(((k, cards[a]) for a, k in cnt.items() if k >= 2), key=lambda x: -x[0])
    artists = sorted(((len(s), pid, nm) for pid, (nm, s) in arts.items() if len(s) >= 2), key=lambda x: -x[0])
    return {"n": n,
            "all": [c for k, c in albums if k == n][:60],
            "most": [dict(c, k=k) for k, c in albums if k < n][:60],
            "artists": [{"id": pid, "n": nm, "k": k} for k, pid, nm in artists[:40]]}

def convos(me, p):
    need(me)
    rows = q("""SELECT CASE WHEN a=? THEN b ELSE a END other, max(ts) ts FROM msg WHERE a=? OR b=? GROUP BY other ORDER BY ts DESC""", me, me, me)
    out = []
    for r in rows:
        u = one("SELECT * FROM user WHERE id=?", r["other"])
        if not u:
            continue
        last = one("SELECT a, text FROM msg WHERE (a=? AND b=?) OR (a=? AND b=?) ORDER BY id DESC LIMIT 1", me, u["id"], u["id"], me)
        unread = one("SELECT count(*) n FROM msg WHERE a=? AND b=? AND read=0", u["id"], me)["n"]
        out.append({"who": pub(u), "last": last["text"][:80], "mine": last["a"] == me, "ts": r["ts"], "unread": unread})
    return {"convos": out}

def thread(me, p):
    need(me)
    u = user_by_name(arg(p, "u"))
    run("UPDATE msg SET read=1 WHERE a=? AND b=?", u["id"], me)
    rows = q("SELECT id, a, text, ts FROM msg WHERE (a=? AND b=?) OR (a=? AND b=?) ORDER BY id DESC LIMIT 200", me, u["id"], u["id"], me)
    return {"who": pub(u), "rel": rel(me, u["id"]), "msgs": [{"id": r["id"], "mine": r["a"] == me, "text": r["text"], "ts": r["ts"]} for r in reversed(rows)]}

def photo(uid):
    r = one("SELECT photo FROM user WHERE id=?", uid)
    return r and r["photo"]

def arts_sync(me, b):
    """Artisti salvati: privati, uniti fra i dispositivi come le playlist (vince la modifica piu' recente)."""
    need(me)
    def clean(a):
        try:
            return {"id": int(a["id"]), "n": str(a.get("n") or "")[:120], "i": str(a.get("i") or "")[:8], "u": int(a.get("u") or 0), "del": bool(a.get("del"))}
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
    r = one("SELECT data FROM art WHERE uid=?", me)
    old = json.loads(r["data"]) if r else []
    have = {a["id"]: a for a in old}
    for a in filter(None, map(clean, (b.get("arts") or [])[:5000])):
        if a["id"] not in have or a["u"] > have[a["id"]]["u"]:
            have[a["id"]] = a
    out = sorted(have.values(), key=lambda a: -a["u"])[:5000]
    if out != old:
        run("INSERT OR REPLACE INTO art VALUES(?,?,?)", me, json.dumps(out, ensure_ascii=False), now())
    return {"arts": out}

GET = {"checkname": checkname, "me": api_me, "user": user, "people": people, "find": find, "suggest": suggest, "feed": feed,
       "fblist": fblist, "common": common, "convos": convos, "thread": thread}
POST = {"sendcode": sendcode, "verify": verify, "signup": signup, "logout": logout, "profile": profile, "delete": delete_account,
        "follow": follow, "unfollow": unfollow, "accept": accept, "decline": decline, "block": block,
        "unblock": unblock, "report": report, "lib": lib_sync, "send": send, "pls": pls_sync, "arts": arts_sync, "fb": fb, "fbdo": fbdo}
