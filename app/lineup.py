"""Chi suona in ogni brano: traduce le posizioni dei crediti Discogs ("A1 to A3, 2-5") nei brani della scaletta.
Regola: una posizione che non esiste nella scaletta non si indovina. Il credito resta segnato come incerto."""
import re

# lettere greche e cirilliche scritte al posto di quelle latine
LOOKALIKE = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΧАВЕКМНОРСТХ", "ABEZHIKMNOPTXABEKMHOPCTX")
DASHES = re.compile(r"[\u2010-\u2015\u2212]")
SPOKEN = re.compile(r"^(radio |stage |opening |closing |spoken |band )?(announc(er|e?ment|ing)s?|applause|interviews?|commercial break|station id)\b"
                    r"|\btalking over\b|^(band |spoken |stage )?introductions?( by\b.*)?$|^(talk|talking|speech|dialogue|silence|tuning( up)?|crowd noise)( ?#?\d+)?$", re.I)
MUSIC = re.compile(r"\b(theme|over music|jingle)\b", re.I)
# titoli comuni a brani che non c'entrano niente tra loro: dal solo titolo non si ricava l'autore
GENERIC = {"untitled", "intro", "outro", "introduction", "interlude", "medley", "blues", "theme", "unknown", "untitled track", "closing theme", "opening theme",
           "announcement", "talk", "improvisation", "prelude", "finale", "coda", "jam", "bonus track", "hidden track", "silence"}

def spoken(title):
    """Presentazioni, applausi, interviste: non sono composizioni."""
    return bool(SPOKEN.search((title or "").strip()))

def generic(norm, title=""):
    return norm in GENERIC or spoken(title or norm)

def key(p):
    """'cd1.03' -> '1-3', 'А2' (cirillico) -> 'A2'"""
    p = DASHES.sub("-", (p or "").strip().upper()).translate(LOOKALIKE)
    p = re.sub(r"^(?:CD|LP|SACD|DISC|DISK)[ -]?(?=\d+[-.:])", "", p)
    p = re.sub(r"[.:]", "-", p.rstrip(".:")).replace(" ", "")
    return re.sub(r"(?<!\d)0+(?=\d)", "", p)

def is_head(t):
    return not (t.get("pos") or "").strip() and not (t.get("dur") or "").strip()

class Positions:
    def __init__(self, tracks):
        self.at, self.n = {}, len(tracks)
        self.real = [i for i, t in enumerate(tracks) if (t.get("pos") or "").strip()]
        same = {}
        for i in self.real:
            same.setdefault(key(tracks[i]["pos"]), []).append(i)
        for k, v in same.items():
            if len(v) > 1:         # "A2" e "A02" nella stessa scaletta: vale quello scritto uguale
                v = [i for i in v if tracks[i]["pos"].strip().upper() == k]
            if len(v) == 1:        # due brani con la stessa posizione: non si sa quale dei due
                self.at[k] = v[0]
        self.keys = {i: key(tracks[i]["pos"]) for i in self.real}

    def single(self, k):
        """Un brano, un brano diviso in parti (A2 = A2a + A2b), un lato (B) o un disco (CD2)."""
        if k in self.at:
            return {self.at[k]}
        if re.fullmatch(r"[A-Z]{0,2}\d+(-\d+)?", k) and not k.startswith(("CD", "LP", "DVD")):
            return {i for i, x in self.keys.items() if re.fullmatch(re.escape(k) + r"-?([A-Z]|[IVX]+)", x)}
        if re.fullmatch(r"[A-Z]", k):
            return {i for i, x in self.keys.items() if re.fullmatch(k + r"\d+[A-Z]?", x)}
        m = re.fullmatch(r"(?:CD|LP|DISC|DISK)-?(\d+)", k)
        if m:
            return {i for i, x in self.keys.items() if x.startswith(m.group(1) + "-")}
        return set()

    def span(self, a, b):
        x, y = self.single(a), self.single(b)
        if not x or not y or min(x) > max(y):
            return set()
        return {i for i in self.real if min(x) <= i <= max(y)}

    def resolve(self, s):
        """-> (brani, tutto chiaro)"""
        out, ok = set(), True
        s = DASHES.sub("-", s or "")
        for part in re.split(r"\s*[,;&+]\s*|\s+and\s+", s, flags=re.I):
            part = re.sub(r"^(tracks?|side|tk\.?)[: ]+", "", part.strip(), flags=re.I)
            if not part:
                continue
            m = re.split(r"\s+(?:to|thru|through|-)\s+|\s*(?:->|~)\s*", part, flags=re.I)
            if len(m) == 2:
                got = self.span(key(m[0]), key(m[1]))
            elif len(m) == 1:
                got = self.single(key(part))
                if not got and part.count("-") == 1:      # "A1-A4": intervallo, se non e' una posizione
                    a, b = part.split("-")
                    if b.strip().isdigit() and re.match(r"\s*[A-Za-z]+\d", a):   # "A3-5" = da A3 a A5
                        b = re.match(r"\s*([A-Za-z]+)", a).group(1) + b.strip()
                    got = self.span(key(a), key(b))
            else:
                got = set()
            ok = ok and bool(got)
            out |= got
        return sorted(out), ok and bool(out)

def headings(tracks):
    """Segna (h) i titoli di sezione, per esempio la data di una session: non sono brani."""
    if sum(1 for t in tracks if (t.get("pos") or "").strip()) * 2 < len(tracks):
        return     # scaletta senza posizioni: non si distinguono
    for t in tracks:
        if is_head(t) and not t.get("composers") and (t.get("v") or 0) <= 1:
            t["h"] = 1

DATE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b\s*[-:,]*\s*(.*)$")
def head_dates(tracks, year):
    """'12/25/48 - The Christmas Broadcast' -> data vera, solo se nel disco e' chiaro se viene prima il mese o il giorno."""
    found = [(t, m) for t in tracks if t.get("h") for m in [DATE.match(DASHES.sub("-", t["title"] or "").strip())] if m]
    us = any(int(m.group(2)) > 12 for _, m in found)
    eu = any(int(m.group(1)) > 12 for _, m in found)
    if us == eu:
        return
    for t, m in found:
        mo, d = (int(m.group(1)), int(m.group(2))) if us else (int(m.group(2)), int(m.group(1)))
        y = int(m.group(3))
        if y < 100:
            y += 2000 if year and 2000 + y <= year else 1900
        if 1 <= mo <= 12 and 1 <= d <= 31 and (not year or y <= year):
            t["hd"], t["hx"] = "%04d-%02d-%02d" % (y, mo, d), m.group(4)

def assign(credits, tracks, table=None):
    """Completa ogni credito {tracks: posizioni} con k = indici dei brani (None = tutto il disco),
    u = posizioni che non si riescono a collegare, out = suona solo in brani che qui non ci sono.
    table: corrispondenza controllata a mano tra i numeri dei crediti e quelli della scaletta ('' = brano assente)."""
    P = Positions(tracks)
    if table:      # stessa lettura degli intervalli, ma sulla numerazione usata nei crediti
        names = list(table)
        T, real = Positions([{"pos": x} for x in names]), [P.single(key(table[x])) if table[x] else set() for x in names]
    some = bad = 0
    for c in credits:
        c["k"], c["u"], c["out"] = None, "", False
        s = (c.get("tracks") or "").strip()
        if not s:
            continue
        got, ok = T.resolve(s) if table else P.resolve(s)
        if table and not ok:       # qualche credito usa gia' i numeri della scaletta
            got, ok = P.resolve(s)
        elif table:
            c["out"] = ok and not any(real[i] for i in got)
            got = sorted(set().union(*(real[i] for i in got)) if got else set())
        c["k"], c["u"] = got, "" if ok else s
        some += 1
        bad += not ok
    if bad * 3 > some:     # numeri di un'altra edizione: anche quelli che sembrano combaciare non sono affidabili
        for c in credits:
            if (c.get("tracks") or "").strip():
                c["k"], c["u"], c["out"] = [], c["tracks"].strip(), False
    return some
