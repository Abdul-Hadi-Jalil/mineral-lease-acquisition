"""Owner name and mailing-address normalisation for county tax-roll records.

parse_parcel_names(name1, name2, addr1, addr2, city, state, zip) returns a list of
owner dicts, each with: owner_type, name_raw, name_norm, first/middle/last/suffix,
entity_name, capacity (owner / co_owner / trustee / c_o), name_position, and the
normalised mailing address. Pure Python, no external libraries (libpostal cannot
run on RDS; the USPS abbreviations below cover rural Nebraska addresses well).
"""
import re

# ------------------------------------------------------------------ entity keywords
GOV = re.compile(r"\b(STATE OF|CITY OF|COUNTY OF|VILLAGE OF|UNITED STATES|USA|U S A|SCHOOL DIST|"
                 r"PUBLIC SCHOOLS?|NATURAL RESOURCES?|NRD|IRRIGATION DIST|PUBLIC POWER|DEPT OF|"
                 r"DEPARTMENT OF|BOARD OF|GAME & PARKS|GAME AND PARKS|BUREAU OF|COUNTY|CITY|VILLAGE|"
                 r"STATE)\b")
GOV_STRONG = re.compile(r"\b(STATE OF|CITY OF|COUNTY OF|VILLAGE OF|UNITED STATES|USA|SCHOOL DIST\w*|"
                        r"PUBLIC SCHOOLS?|NATURAL RESOURCES|NRD|IRRIGATION DIST\w*|PUBLIC POWER|"
                        r"DEPT OF|DEPARTMENT OF|BOARD OF|GAME (&|AND) PARKS|BUREAU OF|RAILROAD|RAILWAY|"
                        r"DISTRICT|DIST|PPD|IRR|PUBLIC POWER DIST\w*|POWER DISTRICT|AUTHORITY)\b")
CHURCH = re.compile(r"\b(CHURCH|PARISH|DIOCESE|CONGREGATION|LUTHERAN|CATHOLIC|METHODIST|BAPTIST|CEMETERY)\b")
TRUST = re.compile(r"\b(TRUST|TRST|REV TR|LIV TR|FAMILY TR|TRUST AGREEMENT)\b")
TRUSTEE = re.compile(r"\b(CO-?TRUSTEES?|TRUSTEES?|TRS|TTEES?|TTE)\b")
LLC = re.compile(r"\b(L ?L ?C|L\.L\.C\.?)\b")
CORP = re.compile(r"\b(INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY|BANK|ASSOCIATION|ASSN|ASSOC|"
                  r"COOP|CO-OP|COOPERATIVE|ENTERPRISES?|HOLDINGS?|PROPERTIES|INVESTMENTS?|GROUP)\b")
PARTNER = re.compile(r"\b(LP|LLP|LTD|LIMITED|PARTNERSHIP|PTSHP|PARTNERS|JOINT VENTURE)\b")
ESTATE = re.compile(r"\b(ESTATE OF|EST OF|ESTATE)\b")
FARMISH = re.compile(r"\b(RANCH|RANCHES|FARM|FARMS|LAND|LANDS|CATTLE|LIVESTOCK|FEEDERS?|DAIRY|ACRES)\b")

# words removed to compare entity names ("SMITH FAMILY TRUST" vs "SMITH TRUST")
NOISE = set("THE A OF AND & TRUST TRST TR REV REVOCABLE IRREVOCABLE LIVING FAMILY LLC L L C INC CORP "
            "CORPORATION CO COMPANY LP LLP LTD LIMITED PARTNERSHIP PTSHP DATED DTD DECLARATION AGREEMENT "
            "UTA UAD U/A ETAL ET AL ESTATE EST".split())
SUFFIXES = {"JR", "SR", "II", "III", "IV", "V"}
DROP_TOKENS = {"ETAL", "ET", "AL", "ETUX", "UX", "ETVIR", "VIR", "MRS", "MR", "DR", "MS", "H/W", "HW",
               "JT", "JTWROS", "JTROS", "TIC", "LE", "LIFE", "ESTATE", "INT", "INTEREST", "UND",
               "IRR", "REV", "REVOCABLE", "IRREVOCABLE", "LIVING", "FAMILY", "TRUST", "TR", "TRST"}

CO_PREFIX = re.compile(r"^\s*(C/O|C\\O|CO:|% |%|ATTN:?|ATTN )\s*", re.I)


def clean(s):
    s = (s or "").upper().replace("\t", " ")
    s = re.sub(r"[^A-Z0-9&%/,.' -]", " ", s)
    s = s.replace(".", " ").replace("'", "")
    return re.sub(r"\s+", " ", s).strip(" ,")


def entity_type(s):
    if TRUST.search(s):
        return "trust"
    if LLC.search(s):
        return "llc"
    if ESTATE.search(s) and not re.search(r"\bLIFE ESTATE\b", s):
        return "estate"
    if GOV_STRONG.search(s):
        return "government"
    if CHURCH.search(s):
        return "church"
    if PARTNER.search(s):
        return "partnership"
    if CORP.search(s):
        return "corporation"
    if FARMISH.search(s):
        return "other"
    return None


def entity_key(s):
    toks = [t for t in re.split(r"[\s,&/-]+", s) if t and t not in NOISE and not t.isdigit()]
    return " ".join(toks) or s


# ------------------------------------------------------------------ people
def _person(last, rest, comma_style=True):
    """rest = 'FIRST M SUFFIX' tokens. returns dict or None."""
    toks = [t for t in re.split(r"[\s,]+", rest) if t and t not in DROP_TOKENS]
    suffix = None
    for t in list(toks):
        if t in SUFFIXES:
            suffix = t
            toks.remove(t)
    last = " ".join(t for t in re.split(r"\s+", last) if t and t not in DROP_TOKENS)
    if last.split() and last.split()[-1] in SUFFIXES:
        suffix = suffix or last.split()[-1]
        last = " ".join(last.split()[:-1])
    if not last:
        return None
    first = toks[0] if toks else None
    middle = " ".join(toks[1:]) or None
    norm = " ".join(x for x in (last, first, middle, suffix) if x)
    return dict(owner_type="person", last_name=last, first_name=first, middle_name=middle,
                suffix=suffix, name_norm=norm, entity_name=None)


def parse_people(s):
    """'SMITH, JOHN A & MARY B' / 'SMITH, JOHN & JONES, MARY' / 'JOHN A SMITH' -> [person]"""
    s = re.sub(r"\bAND\b", "&", s)
    parts = [p.strip(" ,") for p in s.split("&") if p.strip(" ,")]
    out, last = [], None
    for p in parts:
        if "," in p:
            l, r = p.split(",", 1)
            last = l.strip()
            per = _person(last, r)
        elif last and len(p.split()) <= 3:
            per = _person(last, p)              # "& MARY B" shares the last name before it
        else:
            toks = [t for t in p.split() if t not in DROP_TOKENS]
            if len(toks) >= 2 and toks[-1] in SUFFIXES:
                toks = toks[:-1] + []
            per = _person(toks[-1], " ".join(toks[:-1])) if len(toks) >= 2 else _person(p, "")
            if per:
                last = per["last_name"]
        if per:
            out.append(per)
    return out


def parse_name_first_last(s):
    """C/O lines are usually 'JOHN A SMITH' (first name first)."""
    s = clean(s)
    if "," in s:
        return parse_people(s)
    t = entity_type(s)
    if t:
        return [dict(owner_type=t, name_norm=re.sub(r"\s+", " ", s.replace(",", " ")).strip(),
                     entity_name=entity_key(s), first_name=None,
                     middle_name=None, last_name=None, suffix=None)]
    s = re.sub(r"\bAND\b", "&", s)
    out = []
    parts = [p.strip() for p in s.split("&") if p.strip()]
    shared_last = parts[-1].split()[-1] if parts and len(parts[-1].split()) >= 2 else None
    for p in parts:
        toks = [x for x in p.split() if x not in DROP_TOKENS]
        if not toks:
            continue
        if len(toks) == 1 and shared_last:
            per = _person(shared_last, toks[0])
        elif toks[-1] in SUFFIXES and len(toks) >= 3:
            per = _person(toks[-2], " ".join(toks[:-2] + [toks[-1]]))
        else:
            per = _person(toks[-1], " ".join(toks[:-1]))
        if per:
            out.append(per)
    return out


# ------------------------------------------------------------------ addresses
ABBR = {"STREET": "ST", "STR": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "DRIVE": "DR",
        "LANE": "LN", "BOULEVARD": "BLVD", "COURT": "CT", "PLACE": "PL", "HIGHWAY": "HWY",
        "PARKWAY": "PKWY", "CIRCLE": "CIR", "TERRACE": "TER", "TRAIL": "TRL", "NORTH": "N",
        "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHEAST": "NE", "NORTHWEST": "NW",
        "SOUTHEAST": "SE", "SOUTHWEST": "SW", "APARTMENT": "APT", "SUITE": "STE", "UNIT": "UNIT",
        "FIRST": "1ST", "SECOND": "2ND", "THIRD": "3RD", "FOURTH": "4TH", "FIFTH": "5TH",
        "RURAL": "RR", "ROUTE": "RTE", "COUNTY": "CO", "SPUR": "SPUR", "BOX": "BOX"}


def norm_address(a1, a2, city, state, zip_):
    """returns (addr1, addr2, city, state, zip5, address_key)"""
    lines = [clean(x).replace(",", " ") for x in (a1, a2) if x and clean(x)]
    out = []
    for ln in lines:
        ln = re.sub(r"\b(P\s?O\s?BOX|POST OFFICE BOX|POBOX|PO BX|P O B|BOX)\s*#?\s*", "PO BOX ", ln)
        ln = re.sub(r"\b(RURAL ROUTE|RURAL RTE|R R|RFD|RT)\b", "RR", ln)
        ln = re.sub(r"#\s*", "APT ", ln)
        ln = " ".join(ABBR.get(t, t) for t in ln.split())
        out.append(re.sub(r"\s+", " ", ln).strip())
    z = re.sub(r"\D", "", zip_ or "")[:5] or None
    c = clean(city).replace(",", "") or None
    st = clean(state)[:2] or None
    # key: the street / PO box line(s) + ZIP (city spellings vary, ZIP doesn't)
    key = " | ".join([" ".join(out) or "-", z or (c or "-")])
    return (out[0] if out else None, out[1] if len(out) > 1 else None, c, st, z, key)


# ------------------------------------------------------------------ one parcel
def parse_parcel_names(name1, name2, addr1, addr2, city, state, zip_):
    n1, n2 = clean(name1), clean(name2)
    a1, a2 = addr1, addr2
    co_names = []
    if a1 and CO_PREFIX.match(a1.upper()):
        co_names.append(CO_PREFIX.sub("", a1.upper()))
        a1, a2 = a2, None
    if n2 and CO_PREFIX.match(n2):
        co_names.append(CO_PREFIX.sub("", n2))
        n2 = ""
    # line 1 cut at 35 chars and continued on line 2
    if n2 and (re.search(r"(&|\bAND)$", n1) or re.match(r"^(&|AND\b)", n2)
               or (TRUSTEE.fullmatch(n2.strip()) is not None)):
        n1, n2 = f"{n1} {n2}".strip(), ""
    # a government owner's second line describes the land ("LEASED PROPERTIES"), it is not another owner
    if n2 and entity_type(n1) == "government":
        n2 = ""
    addr = norm_address(a1, a2, city, state, zip_)

    owners = []

    def add(rec, capacity, pos, raw):
        rec = dict(rec, capacity=capacity, name_position=pos, name_raw=raw)
        rec.update(zip(("mail_addr_1", "mail_addr_2", "mail_city", "mail_state", "mail_zip5", "address_key"), addr))
        owners.append(rec)

    def handle_line(s, pos):
        if not s:
            return
        t = entity_type(s)
        trustee = TRUSTEE.search(s)
        in_trust_name = False
        if t and t != "other" or (t == "other" and "," not in s):
            add(dict(owner_type=t, name_norm=re.sub(r"\s+", " ", s.replace(",", " ")).strip(),
                     entity_name=entity_key(s), first_name=None, middle_name=None, last_name=None,
                     suffix=None), "owner", pos, s)
            if t != "trust":
                return
            # "DOE, JOHN A TRUST" / "DOE, JOHN A & JANE B, TRUSTEES": keep the people named too
            before = s[: TRUST.search(s).start()] if TRUST.search(s) else s
            if "," not in before and not trustee:
                return
            s = before if "," in before else s
            in_trust_name = True
        people_part = TRUSTEE.sub(" ", s)
        people_part = re.sub(r"\b(OF THE|OF|UNDER|U/A|UTA|DTD|DATED)\b.*$", "", people_part).strip(" ,")
        ppl = parse_people(people_part)
        cap = ("trustee" if trustee else "other" if in_trust_name
               else "co_owner" if len(ppl) > 1 else "owner")
        for p in ppl:
            add(p, cap, pos, s)

    handle_line(n1, 1)
    handle_line(n2, 2)
    for c in co_names:
        for p in parse_name_first_last(c):
            add(p, "c_o", 3, c)
    # de-duplicate same owner on one parcel (keep strongest capacity)
    rank = {"owner": 0, "co_owner": 1, "trustee": 2, "other": 3, "c_o": 4}
    seen = {}
    for o in owners:
        k = (o["name_norm"], o["address_key"])
        if k not in seen or rank[o["capacity"]] < rank[seen[k]["capacity"]]:
            seen[k] = o
    return list(seen.values())
