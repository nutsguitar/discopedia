"""Riconosce lo stesso disco anche se un servizio di streaming lo scrive in modo diverso dal catalogo.

Spotify: "Moving Out (feat. Kenny Dorham & Thelonious Monk)"   catalogo: "Moving Out"
Spotify: "Songs: The Art of the Trio, Vol. 3"                  catalogo: "The Art Of The Trio - Volume Three - Songs"
"""
import difflib, hashlib, re, unicodedata

NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
       "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
WORDN = {"first": "1st", "second": "2nd", "third": "3rd", "fourth": "4th", "fifth": "5th", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}
_N = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten|viii|vii|vi|iv|ix|iii|ii|i|v|x)"
_VOL = re.compile(r"(?:\b(?:volumes?|vols?|parts?|pts?|nos?|numbers?|edition)\b\.?\s*|#\s*)" + _N + r"\b(?:\s*(?:and|&|-|\+|,)\s*" + _N + r"\b)?", re.I)
# parole che parlano dell'edizione, non del disco
_ED = re.compile(r"remaster|re-master|deluxe|edition|expanded|anniversary|version|\bmono\b|\bstereo\b|bonus|reissue|re-issue|\brvg\b|van gelder"
                 r"|\bfeat\b|\bft\b|featuring|\bcollection\b|\bseries\b|-fer\b|soundtrack|\bscore\b|instrumental|digital|\bmix\b|\bremix"
                 r"|unreleased|restaura|motion picture|bande originale|colonna sonora|banda sonora|\bmaster\b|\blp\b|\bcd\b|\bep\b", re.I)
_EDN = re.compile(r"\bedition\s+" + _N + r"\b", re.I)
_MUS = re.compile(r"\b(?:original )?(?:music|songs?) from (?:and inspired by )?the (?:original )?(?:score|motion picture|film|movie|soundtrack)(?: of)?:?", re.I)
_WITH = re.compile(r"^\s*(with|con|avec|and|&)\b", re.I)
_LIVE = re.compile(r"\blive\b|\brecorded\b|dal vivo|en vivo|en directo", re.I)
_BR = re.compile(r"[\(\[]([^()\[\]]*)[\)\]]")
_TAIL = re.compile(r"\s+[-–—/]\s+[^-–—/]*(remaster|deluxe|edition|bonus|anniversary|expanded)[^-–—/]*$", re.I)
_SEG = re.compile(r"\s*:\s+|\s+[-–—/~]+\s+|\s*[\|…•·]\s*|\.\.\.\s*|\s*/\s*")
GROUP = {"trio", "quartet", "quartets", "quintet", "sextet", "septet", "octet", "orchestra", "band", "group", "ensemble", "bigband"}
LINK = {"live", "at", "in", "and", "of", "on", "from", "by", "with", "to", "for", "recorded"}
NICK = {"tony": "anthony", "mike": "michael", "bill": "william", "bob": "robert", "jim": "james", "jimmy": "james", "joe": "joseph",
        "dave": "david", "steve": "steven", "tom": "thomas", "ben": "benjamin", "ed": "edward", "eddie": "edward", "dan": "daniel",
        "danny": "daniel", "nick": "nicholas", "chris": "christopher", "matt": "matthew", "fred": "frederick", "freddie": "frederick",
        "ron": "ronald", "ken": "kenneth", "kenny": "kenneth", "sam": "samuel", "charlie": "charles", "johnny": "john"}
GENERIC = {"and", "his", "her", "of", "with", "jazz", "all", "star", "stars", "feat", "big", "les", "los", "las", "di", "de", "da", "del", "el", "la", "le",
           "new", "original", "various", "orquesta", "club", "friends", "company", "cast"}
VARIOUS = {"various", "variousartists", "variousartist", "variousinterpret", "artistivari", "variosartistas", "vvaa", "varios", "variosinterpretes", "diversosartistas", "vari", "autorivari", "interpretivari"}
STOP = {"the", "a", "an"}
WEAK = {"live", "at", "in", "and", "of", "on", "with", "for", "to", "from", "by", "plays", "play", "his", "her", "complete", "recordings", "recording",
        "sessions", "session", "song", "songs", "sings", "concert", "album", "best", "essential", "collection", "greatest", "hits", "very", "jazz", "ballads", "standards",
        "volume", "music", "new", "ep", "record", "records", "great", "performances", "years", "singles", "studio", "masters", "original", "classic", "classics", "anthology", "retrospective"}
_GRPN = re.compile(r"\s+(trio|quartet|quintet|sextet|septet|octet|orchestra|big band|band|group|ensemble)s?$", re.I)
_SPLIT = re.compile(r"\s*(?:;|,|/|\s[-–]\s|\s&\s|\s\+\s|\sand\s|\swith\s|\sfeat(?:uring|\.)?\s|\se\s|\sy\s)\s*", re.I)
_HIS = re.compile(r"\s(?:and|&|with)\s(?:his|her|the|their|orchestra)\b.*$", re.I)

def plain(s):
    s = unicodedata.normalize("NFKD", (s or "").lower().replace("ß", "ss"))
    return "".join(ch for ch in s if not unicodedata.combining(ch)).replace("’", "'").replace("‘", "'").replace("`", "'")

def tokens(s):
    """Parole confrontabili: senza accenti, apostrofi e articoli; "Movin'" = "Moving"."""
    s = plain(s).replace("&", " and ")
    s = re.sub(r"\bn'\s|\s'n'?\s", " and ", s).replace("'", "")
    ws = re.findall(r"[^\W_]+", s)
    out = []
    for w in [w for w in ws if w not in STOP] or ws:
        w = WORDN.get(w, w)
        out.append(w[:-1] if w.endswith("ing") and len(w) > 4 else w)
    return out

def artist_keys(name):
    """Tutti i modi in cui un nome puo' comparire: gruppo intero, leader, singoli componenti."""
    name = re.sub(r"\s\(\d+\)$", "", name or "").strip().replace("ø", "o").replace("Ø", "O").replace("æ", "ae")
    out = []
    def add(x):
        for y in (x, _GRPN.sub("", x)):
            k = "".join(tokens(y))
            if len(k) > 1 and k not in out:
                out.append(k)
    add(name)
    add(_HIS.sub("", name))
    add(re.sub(r",?\s(?:jr|sr)\b\.?", "", name, flags=re.I))
    for part in _SPLIT.split(name):
        part = part.strip()
        if len(part) > 3 and " " in part:
            add(part)
    return out

def loose_keys(name):
    """Chiavi piu' larghe: soprannomi, secondi nomi, gruppi ("Ivan 'Boogaloo' Joe Jones" = "Boogaloo Joe Jones",
    "Chris Potter Underground" = "Chris Potter"). Chi si trova solo cosi' va confermato (vedi best)."""
    name = re.sub(r"\s\(\d+\)$", "", name or "").replace("ø", "o").replace("Ø", "O").replace("æ", "ae")
    name = re.sub(r"(\w\w)['’]s\b", r"\1", name)   # "Art Blakey's Big Band"
    out = []
    for part in dict.fromkeys([name] + _SPLIT.split(name)):
        n = tokens(re.sub(r"[\"“”„][^\"“”„]*[\"“”„]|\s'[^']+'\s", " ", re.sub(r",?\s(?:jr|sr)\b\.?", "", part, flags=re.I)))
        while len(n) > 2 and n[-1] in GROUP | {"big"}:
            n.pop()
        if not 2 <= len(n) <= 6:
            continue
        n[0] = NICK.get(n[0], n[0])
        v = [n]
        if len(n) > 2:
            v += [n[:2], n[-2:], [n[0], n[-1]], [NICK.get(n[-2], n[-2]), n[-1]]]
        for x in v:
            if not set(x) & (GROUP | GENERIC) and all(len(w) > 1 for w in x):
                k = "".join(x)
                if len(k) > 5 and k not in out:
                    out.append(k)
    return out

def akey(k):
    return int.from_bytes(hashlib.blake2b(k.encode(), digest_size=8).digest(), "big") >> 1

def _drop(toks, names):
    """Toglie il nome dell'artista dal titolo ("Miles Davis - In Person"), se resta qualcosa di significativo."""
    for nm in names:
        n = len(nm)
        for i in range(len(toks) - n + 1):
            if toks[i:i + n] == nm or (toks[i:i + n - 1] == nm[:-1] and toks[i + n - 1] == nm[-1] + "s"):
                a, b = toks[:i], toks[i + n:]
                while b and b[0] in GROUP:
                    b = b[1:]
                if set(a + b) - LINK - {"complete", "essential", "best", "album"}:
                    toks = a + b
                break
    return toks

_RICH = re.compile(r"[^\w\s'’!?,\"]|\b(?:vol|part|pt|no|number|edition|feat|ft|featuring|from)", re.I)

def forms(title):
    """Titolo in forma confrontabile: (intero, senza note di edizione, pezzi divisi da due punti o trattini)."""
    title = re.sub(r"(\w.*?)\s=\s.*$", r"\1", title or "")   # "Dedication = デディケーション"
    full = " ".join(tokens(title))
    if not full:
        return "", "", ()
    if not _RICH.search(title):   # titolo semplice, cioe' quasi tutti
        return full, full, (full,)
    s = title
    def br(m):
        c = m.group(1)
        v = _EDN.search(c) or _VOL.search(c)
        if _ED.search(c) or _WITH.search(c) or re.fullmatch(r"[\s\d,\-–/]*", c) or _LIVE.search(c):
            return " %s " % v.group(0) if v and (_EDN.search(c) or not _ED.search(c)) else " "
        return " \x01%s\x02 " % c   # nota che puo' far parte del titolo
    for _ in range(3):   # parentesi anche una dentro l'altra
        s2 = _BR.sub(br, s)
        if s2 == s:
            break
        s = s2
    s = _MUS.sub(" ", s)
    if not tokens(s):
        s = title
    s = _TAIL.sub("", s)
    s = re.sub(r"\s(?:feat\.|ft\.|featuring)\s.*$", "", s, flags=re.I)
    s = _VOL.sub(lambda m: " " + " ".join(str(NUM.get(x.lower(), x)) for x in m.groups() if x) + " ", s)
    main = re.sub("\x01[^\x02]*\x02", " ", s)
    segs = []
    for p in _SEG.split(main):
        t = " ".join(tokens(p))
        if t and t not in segs:
            segs.append(t)
    return full, " ".join(tokens(s)), tuple(segs)

def artist_names(artists):
    """Nomi (in parole) da ignorare quando compaiono dentro il titolo."""
    out = set()
    for x in artists:
        for p in [x] + _SPLIT.split(x or ""):
            n = tokens(re.sub(r"\s\(\d+\)$", "", p or ""))
            while len(n) > 2 and n[-1] in GROUP:
                n.pop()
            if len(n) > 1:
                out.add(tuple(n))
    return [list(n) for n in sorted(out, key=lambda n: (-len(n), n))]

def reduce(f, names):
    """Toglie i nomi degli artisti cercati da un titolo gia' in forma confrontabile."""
    full, l, segs = f
    if not set(l.split()) - {w for n in names for w in n} - LINK - GROUP:   # "Thelonious Monk / Sonny Rollins"
        return full, l, ()
    l2 = " ".join(_drop(l.split(), names))
    s2 = [" ".join(_drop(g.split(), names)) for g in segs]
    if len(s2) > 1:   # un pezzo che e' solo il nome dell'artista non conta
        nm = {" ".join(n) for n in names}
        s2 = [g for g in s2 if g not in nm] or s2
    return full, l2, tuple(s2)

def nums(t):
    return {w for w in t if w.isdigit()}

def score(q, c, who=frozenset()):
    """Quanto due titoli sono lo stesso disco: 5-3 = sicuro, 2-1 = simile (da controllare), 0 = no.
    who = parole dei nomi degli artisti, che da sole non bastano a riconoscere un disco."""
    qf, ql, qs = q
    cf, cl, cs = c
    if qf == cf:
        return 5
    if ql.replace(" ", "") == cl.replace(" ", ""):
        ost = "soundtrack" in qf or "motion picture" in qf
        return 2 if len(ql.split()) == 1 and ost and "soundtrack" not in cf else 4
    a, b = ql.split(), cl.split()
    na, nb, top = nums(a), nums(b), 4
    if na != nb:
        # volumi diversi: non e' lo stesso disco. Un "Vol. 1" o un anno scritto da una parte sola resta possibile.
        d = na ^ nb
        if (na and nb and not (na < nb or nb < na)) or not all(x == "1" or len(x) == 4 for x in d):
            return 0
        a, b, top = [w for w in a if w not in d], [w for w in b if w not in d], 2
        only_year = "1" not in d
    link = lambda t: [w for w in t if w not in LINK]
    strong = lambda t: {w for w in t if w not in WEAK and not w.isdigit()} - who
    la, lb, sa = link(a), link(b), strong(a)
    A, B = set(la), set(lb)
    qw, cw = who & set(qf.split()), who & set(cf.split())
    if not A - who - GROUP or not B - who - GROUP:   # il titolo sono solo i nomi: devono esserci tutti
        if not na and not nb:
            return 4 if A == B and ("live" in a) == ("live" in b) else 0
    if la == lb and A - who:
        return min(top, 3 if len(la) > 1 else 2) if top > 2 or sa else 0
    if A == B and sa:
        return min(top, 3 if len(A) > 3 else 2)
    yr = lambda f: {w for w in f.split() if w not in LINK and not (w.isdigit() and len(w) == 4)}
    if yr(qf) == yr(cf) and yr(qf) - who:   # stesso titolo, con le parentesi scritte da una parte sola
        return min(top, 3)
    if top == 2 and not only_year:
        return 0
    if na and top > 2 and A - who - GROUP == B - who - GROUP and (qw <= cw or cw <= qw):   # "Peterson-Grappelli Quartet Vol. 1"
        return 2
    for x, l, y in ((qs, ql, B), (cs, cl, A)):   # un titolo e' un pezzo intero dell'altro (sottotitolo in piu')
        for g in x:
            t = set(link(g.split()))
            if g != l and t | nums(y) == y and strong(t) and (len(g.split()) > 1 or len(g) > 4):
                return 2
    if sa and sa == strong(b) and (len(sa) > 1 or A ^ B <= {"complete", "recordings", "sessions", "ep", "record", "records"}):
        return 2
    if top > 2 and sa and len(a) > 1 and len(b) > 1:
        for x, y, lim in ((ql, cl, .9), (qf, cf, .94)):
            m = difflib.SequenceMatcher(None, x, y)
            if m.real_quick_ratio() >= lim and m.quick_ratio() >= lim and m.ratio() >= lim:
                return 1
    return 0

def ranked(artists, title, rows, year=0, wide=False):
    """I dischi degli artisti dati che somigliano al titolo, dal migliore: [(punteggio, peso, id)].
    rows(chiave) -> [(id, peso, forme, anno)]. wide: anche titoli che hanno solo una parte in comune (punteggio 0)."""
    names = artist_names(artists)
    who = frozenset(w for n in names for w in n)
    q = reduce(forms(title), names)
    if not q[0]:
        return []
    need = set(q[1].split()) - LINK
    first = set(artist_keys(artists[0]))
    if len(artists) == 1:   # "A, B & C" scritto in un solo testo: il primo nome e' il principale
        first = set(artist_keys(_SPLIT.split(artists[0])[0])) | {"".join(tokens(artists[0]))}
    out = {}
    # nome dell'artista scritto attaccato o titolo di una sola parola di servizio: si confronta con tutto
    need = need or set(q[1].split())
    for k in dict.fromkeys([k for a in artists for k in artist_keys(a)] + [k for a in artists for k in loose_keys(a)]):
        for aid, w, f, y in rows(k):
            if need.isdisjoint(f[1].split()) and q[1].replace(" ", "") != f[1].replace(" ", ""):
                continue
            s = score(q, reduce(f, names) if names else f, who)
            if not s and not (wide and _close(q, reduce(f, names))):
                continue
            if k not in first:   # trovato solo tramite un artista secondario
                s = min(s, 2)
            # a parita' di titolo vince il disco con piu' edizioni, con un aiuto a chi ha lo stesso anno o titolo identico
            r = (min(s, 4), w + (5 if s == 5 else 0) + (60 if year and y and abs(year - y) < 2 else 0))
            if r > out.get(aid, (-1,)):
                out[aid] = r
    return sorted(((a, b, aid) for aid, (a, b) in out.items()), reverse=True)

def best(artists, title, rows, year=0):
    """Il disco giusto (id, punteggio) o (None, 0)."""
    top = ranked(artists, title, rows, year)
    return (top[0][2], top[0][0]) if top else (None, 0)

def is_various(name):
    return "".join(tokens(name)) in VARIOUS

def _close(q, c):
    """I due titoli hanno abbastanza parole in comune da valere un confronto dei brani?"""
    a, b = set(q[1].split()) - LINK, set(c[1].split()) - LINK
    n = len(a & b)
    return bool(n) and n >= .5 * min(len(a), len(b))

_TKJ = re.compile(r"\s[-–—]\s.*(remaster|live|mono|stereo|version|take|edition|instrumental|bonus|record|digital|edit|\bmix|\d{4}).*$", re.I)
def track_title(t):
    return _TKJ.sub("", (t or "").replace("’", "'").replace("‘", "'"))

def track_key(t):
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", track_title(t)) if not re.match(r"\s*[(\[]", t or "") else track_title(t)
    return "".join(tokens(t))

def same_tracks(a, b):
    """Quanto due scalette coincidono (0-1), anche se una ha brani aggiunti dalle ristampe. None = non si puo' dire."""
    a, b = {x for x in a if x}, {x for x in b if x}
    if len(a) < 2 or len(b) < 2:
        return None
    if len(a) > len(b):
        a, b = b, a
    n = len(a & b)
    rest = b - a
    n += sum(1 for x in a - b if len(x) > 7 and any(y.startswith(x) or (len(y) > 7 and x.startswith(y)) or difflib.SequenceMatcher(None, x, y).ratio() > .85 for y in rest))
    n = min(n, len(a))
    cover = n / len(a)
    return cover if n / len(b) >= .4 or cover < .5 else cover * .5   # un brano di un cofanetto enorme non basta
