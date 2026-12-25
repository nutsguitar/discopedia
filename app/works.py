"""Brani diversi con lo stesso titolo: raggruppa gli autori indicati nei dischi e dice di quale brano si tratta.
Dal solo titolo si ricava l'autore soltanto quando quasi tutti i dischi concordano (Body And Soul, non Home o Ko Ko)."""
import collections, re, unicodedata

SURE = 0.9      # quota di artisti concordi per dare l'autore per certo
LIKELY = 0.7    # sotto questa quota non si dice niente

def name_key(n):
    """-> [(cognome, iniziale del nome o '')]: 'M. Davis' e 'Miles Davis (2)' sono la stessa persona."""
    n = re.sub(r"\s*\(\d+\)", "", n or "").strip()
    s = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode().lower()
    if len(s) * 2 < len(n):
        return [(n.lower(), "")] if n else []      # alfabeti non latini
    out = []       # "Rodgers & Hart", "Lennon-McCartney", "Cahn/Styne" sono due persone
    for x in re.split(r"\s*[,/&;+]\s*|\s+(?:and|y|et|und|e)\s+|\s+-\s*|(?<=[a-z]{3})-(?=[a-z]\. ?[a-z])" + ("" if " " in s else r"|(?<=[a-z]{3})-(?=[a-z]{3})"), s):
        x = re.sub(r"\b(mc|mac|de|di|van|von|le|la) (?=\w)", r"\1", x)
        if re.fullmatch(r"(trad(ition\w*|itional .*|izionale)?|public domain|folk song|p\.? ?d)\.?( .*)?", x):
            out.append(("traditional", ""))
            continue
        w = [y for y in re.findall(r"[a-z0-9']+", x) if y not in ("jr", "sr", "ii", "iii")]
        if w and len(w[-1]) > 1:
            out.append((w[-1], w[0][0] if len(w) > 1 else ""))
    return out

def keys(names):
    return {k for n in names for k in name_key(n)}

def slip(a, b):
    """Una lettera sbagliata, in piu' o in meno nei cognomi lunghi: Berling = Berlin, Ritchie = Richie."""
    if a[0] != b[0] or min(len(a), len(b)) < 6 or abs(len(a) - len(b)) > 1:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[i + (len(a) >= len(b)):] == b[i + (len(b) >= len(a)):]

def alike(a, b):
    return (a[0] == b[0] or slip(a[0], b[0])) and (not a[1] or not b[1] or a[1] == b[1])

def common(A, B):
    return any(alike(a, b) for a in A for b in B)

def full(names):
    """Nomi per esteso ('Duke Ellington', non 'D. Ellington' o 'Ellington')."""
    return all(len(name_key(n)) == 1 and re.match(r"\S{2,}[^.\s]? \S", n) and "." not in n.split()[0] for n in names)

def cluster(rows):
    """rows: [(autori, id dei leader)] di un titolo -> ([[autori, quanti artisti, id dei leader], ...] dal piu' diffuso, totale)."""
    who = collections.defaultdict(set)
    for names, lead in rows:
        who[tuple(names)].add(lead)
    sets = sorted(((names, keys(names), L) for names, L in who.items()), key=lambda x: (-len(x[2]), -len(x[0]), x[0]))
    sets = [x for x in sets if x[1]]
    out = []
    left = sets
    while left and len(out) < 200:
        core, group = set(left[0][1]), [left[0]]
        rest = left[1:]
        while True:
            hit = [x for x in rest if common(core, x[1])]
            if not hit:
                break
            rest = [x for x in rest if not common(core, x[1])]
            group += hit
            new = collections.Counter()
            for _, K, L in hit:
                for k in K:
                    if not common(core, [k]):
                        new[k] += len(L)
            # un altro autore entra nel gruppo solo se di solito firma insieme a questi (Green e Heyman), non se ha
            # un brano suo con lo stesso titolo e i due compaiono insieme per sbaglio (Ellington e Parker)
            grown = {k for k, n in new.items() if n >= sum(len(L) for _, K, L in rest if common([k], K))}
            if not grown:
                break
            core |= grown
        out.append((group, core))
        left = rest
    res, lead = [], collections.defaultdict(collections.Counter)
    for i, (group, core) in enumerate(out):
        votes = collections.Counter()
        for names, _, L in group:
            for x in L:
                for p in x:
                    lead[p][i] += 1
        for names, K, L in group:
            if all(common(core, [k]) for k in K):
                votes[names] += len(L)
        good = [n for n in votes if full(n)] or list(votes)
        best = max(good, key=lambda n: (votes[n], len(n), n))
        res.append([list(best), len(set().union(*(L for _, _, L in group))), []])
    for p, c in lead.items():
        top = c.most_common(2)
        if len(top) == 1 or top[0][1] > top[1][1]:
            res[top[0][0]][2].append(p)
    order = sorted(range(len(res)), key=lambda i: -res[i][1])
    return [res[i] for i in order], sum(r[1] for r in res) + sum(len(x[2]) for x in left)

def level(W, total):
    """2 = quasi tutti concordano su un autore, 1 = probabile, 0 = titolo di piu' brani o prove insufficienti.
    Provato nascondendo l'autore di 48 mila brani: a 2 e' giusto circa 95 volte su 100, a 1 circa 84."""
    if not W or W[0][1] < 2:
        return 0
    s = W[0][1] / total
    return 2 if s >= SURE and W[0][1] >= 3 else 1 if s >= LIKELY else 0

class Title:
    """Gli autori conosciuti per un titolo."""
    def __init__(self, W, total):
        self.W, self.total, self.level = W, total, level(W, total)
        self.names, self.lead = {}, {}
        for i, w in enumerate(W):
            for s, k in keys(w[0]):
                self.names.setdefault(s, []).append((k, i))
            for p in w[2]:
                self.lead.setdefault(p, i)

    def pick(self, own, leaders):
        """Di quale brano si tratta. own: autori scritti sul disco; leaders: [(id, nome)] -> (indice o -1, certo)"""
        if own:
            hit = [i for s, k in keys(own) for k2, i in self.names.get(s, []) if not k or not k2 or k == k2]
            hit = hit or [i for a in keys(own) for s, v in self.names.items() for k2, i in v if alike(a, (s, k2))]
            return (min(hit) if hit else -1), True
        for _, n in leaders:       # l'artista e' l'autore di uno di questi brani
            for s, k in name_key(n):
                hit = [i for k2, i in self.names.get(s, []) if k and k == k2]
                if hit:
                    return min(hit), True
        for p, _ in leaders:       # lo stesso artista, su un altro disco, indica l'autore
            if p in self.lead:
                return self.lead[p], True
        return (0, self.level == 2) if self.level else (-1, False)
