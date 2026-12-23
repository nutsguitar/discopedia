"""Date di registrazione lette dalle note dei dischi ('Recorded at Van Gelder Studio on September 15, 1957')."""
import re
_M = {}
for i, names in enumerate(["january jan gennaio januar janvier enero janeiro", "february feb febbraio februar février fevrier febrero fevereiro", "march mar marzo märz maerz mars março", "april apr aprile avril abril",
    "may maggio mai mayo maio", "june jun giugno juni juin junio junho", "july jul luglio juli juillet julio julho", "august aug agosto août aout", "september sept sep settembre septembre septiembre setembro",
    "october oct ottobre oktober octobre octubre outubro", "november nov novembre noviembre novembro", "december dec dicembre dezember décembre decembre diciembre dezembro"], 1):
    for n in names.split():
        _M[n] = i
_MO = r"(?P<m>%s)\.?" % "|".join(sorted(_M, key=len, reverse=True))
_MO2 = _MO.replace("?P<m>", "")
_Y = r"(?P<y>1[89]\d\d|20[0-2]\d)"
_D = r"\d{1,2}(?:st|nd|rd|th|\.)?"
_DS = r"(?P<ds>%s(?:\s*(?:,|&|and|to|-|–|—|/|\+)\s*(?:%s))*)" % (_D, _D)
_RX = [re.compile(p, re.I) for p in (
    r"\b(?P<iso>(?:19|20)\d\d-[01]\d-[0-3]\d)\b",
    r"\b%s\s*%s\s*,?\s*(?:of\s+)?(?P<y>1[89]\d\d|20[0-2]\d)\b" % (_MO, _DS),                              # September 15 & 16, 1957
    r"(?<![\d.])%s\s*(?:of\s+)?%s\s*,?\s*(?:of\s+)?(?P<y>1[89]\d\d|20[0-2]\d)\b" % (_DS, _MO),             # 15-16 September 1957
    r"\b(?P<m1>%s)\.?\s*(?:-|–|&|and|to|through|/|,)\s*%s\s*,?\s*(?:of\s+)?(?P<y>1[89]\d\d|20[0-2]\d)\b" % ("|".join(sorted(_M, key=len, reverse=True)), _MO),   # July and August 1976
    r"\b%s\s*,?\s*(?:of\s+)?(?P<y>1[89]\d\d|20[0-2]\d)\b" % _MO,                                           # March 1970
    r"\b(?P<y0>1[89]\d\d|20[0-2]\d)\s*(?:-|–|to|and|&|/)\s*(?P<y>1[89]\d\d|20[0-2]\d)\b",                  # 1957-1958
    r"(?<![\d/#-])%s(?![\d/-])" % _Y,
)]
# "March 2 & April 22, 1959": il primo mese prende l'anno del secondo
_MN = "|".join(sorted(_M, key=len, reverse=True))
_CARRY = re.compile(r"\b(%s)\.?\s*(%s(?:\s*(?:,|&|and|-|–)\s*%s)*)(?=\s*(?:,|&|and|to|-|–|through)\s*(?:%s)\.?\s*\d{1,2}(?:st|nd|rd|th)?[^.;\n]{0,40}?\b((?:1[89]\d\d|20[0-2]\d))\b)" % (_MN, _D, _D, _MN), re.I)
_START = re.compile(r"\b(recorded|recording dates?|recording(?:s)? (?:made|took place)|registrato|registrazione|enregistr\w+|aufgenommen|aufnahme\w*|grabado|gravado)\b", re.I)
_CUT = re.compile(r"\b(released|re-?issued?|issued|published|transferred|digital(?:ly)? remaster\w*)\b|℗|©|\(p\)|\(c\)|copyright", re.I)
_CUT2 = re.compile(r"\b(re-?mastered|mastered|mastering|remixed|re-?mixed|mixed|mixing|overdub\w*|edited)\b", re.I)   # solo se dopo la prima data

def _iso(y, m=0, d=0):
    return "%04d-%02d-%02d" % (y, m, d)

def dates_in(txt):
    out, used = [], []
    free = lambda a, b: all(b <= x or a >= y for x, y in used)
    for m in _CARRY.finditer(txt):
        mo, y = _M[m.group(1).lower()], int(m.group(3))
        ds = [int(x) for x in re.findall(r"\d{1,2}", m.group(2)) if 1 <= int(x) <= 31]
        if ds:
            out.append((_iso(y, mo, ds[0]), _iso(y, mo, ds[-1])))
            used.append(m.span())
    for rx in _RX:
        for m in rx.finditer(txt):
            if not free(*m.span()):
                continue
            g = m.groupdict()
            if g.get("iso"):
                a = b = g["iso"]
            else:
                y = int(g["y"])
                mo = _M.get((g.get("m") or "").lower(), 0)
                ds = [int(x) for x in re.findall(r"\d{1,2}", g.get("ds") or "") if 1 <= int(x) <= 31]
                if g.get("y0"):
                    if int(g["y0"]) > y:
                        continue
                    a, b = _iso(int(g["y0"])), _iso(y)
                elif g.get("m1"):
                    a, b = _iso(y, _M[g["m1"].lower()]), _iso(y, mo)
                elif ds:
                    a, b = _iso(y, mo, ds[0]), _iso(y, mo, max(ds[-1], ds[0]))
                else:
                    a = b = _iso(y, mo)
            out.append((a, b))
            used.append(m.span())
    return sorted(set(out))

def recordings(notes, maxyear=None):
    """[{d, e, x}]: inizio, fine e la frase originale. Niente date successive all'uscita."""
    res, seen = [], set()
    for line in re.split(r"[\r\n]+", (notes or "")[:4000]):
        for part in re.split(r"(?<=[a-z\d\)])[.;]\s+(?=[A-Z])", line):
            s = _START.search(part)
            if not s or len(part) > 700:
                continue
            head = part[s.start():]
            cut = _CUT.search(head, 9)
            y1 = re.search(r"\b(1[89]\d\d|20[0-2]\d)\b", head)
            cut2 = _CUT2.search(head, y1.end()) if y1 else None
            if cut2 and (not cut or cut2.start() < cut.start()):
                cut = cut2
            ds = [(a, b) for a, b in dates_in(head[:cut.start()] if cut else head) if not maxyear or int(b[:4]) <= maxyear]
            if not ds:
                continue
            txt = re.sub(r"\s+", " ", re.sub(r"\[/?\w+(?:=[^\]]*)?\]", "", part)).strip(" -•*")
            k = (ds[0][0], ds[-1][1], txt.lower())
            if k in seen:
                continue
            seen.add(k)
            res.append({"d": ds[0][0], "e": max(b for a, b in ds), "x": txt[:400], "all": ds[:12]})
    res.sort(key=lambda r: r["d"])
    return res[:20]
