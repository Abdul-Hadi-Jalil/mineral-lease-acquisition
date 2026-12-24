"""Layout of the county RealTaxesExport .txt (fixed width, 506 chars per line).

No official layout was supplied. These positions were worked out on 2026-12-08 by
matching Keith and Arthur lines against the same parcels in the GISExport Excel
files (owner, address, legal, section/township/range) and by checking the amount
against value x district levy. Ask the county / vendor to confirm.

Positions below are 0-based Python slices; "chars" in comments are 1-based.
"""
import decimal
import json
import re

LINE_LENGTH = 506

FIELDS = {                         # name: (start, end)   confidence
    "tax_year":            (0, 4),     # chars 1-4      confirmed (2026 on every line)
    "statement_no":        (4, 10),    # chars 5-10     likely (unique per line)
    "parcel_id":           (10, 19),   # chars 11-19    confirmed (100% match with Excel)
    "other_id":            (19, 28),   # chars 20-28    unknown meaning
    "owner_name_1":        (28, 63),   # chars 29-63    confirmed
    "owner_name_2":        (63, 98),   # chars 64-98    confirmed
    "mail_addr_1":         (98, 133),  # chars 99-133   confirmed
    "mail_addr_2":         (133, 168), # chars 134-168  confirmed
    "mail_city_state_zip": (168, 203), # chars 169-203  confirmed ("CITY, ST 99999")
    "legal_description":   (203, 363), # chars 204-363  confirmed start; end assumed at situs
    "situs":               (363, 403), # chars 364-403  confirmed
    "plss_prefix":         (403, 405), # chars 404-405  unknown (usually 00)
    "section":             (405, 407), # chars 406-407  confirmed vs Excel
    "township":            (407, 410), # chars 408-410  confirmed vs Excel
    "range":               (410, 412), # chars 411-412  confirmed vs Excel
    "code_413":            (412, 416), # chars 413-416  unknown
    "tax_amount_cents":    (416, 425), # chars 417-425  an amount in cents that is an exact, fixed % of
                                       #   value within each tax district (e.g. 0.5227% in district 1), but only
                                       #   ~35-40% of value x the district levy. Probably tax after the state
                                       #   property-tax credits, or one half-year installment. CONFIRM with county.
    "flag_426":            (425, 426), # Y/N            unknown
    "amount_435_cents":    (434, 443), # chars 435-443  equals tax amount on most lines
    "flag_444":            (443, 444),
    "flag_453":            (452, 453),
    "amount_454_cents":    (453, 468), # chars 454-468  mostly zero
    "flag_469":            (468, 469),
    "amount_470_cents":    (469, 478),
    "flag_479":            (478, 479),
    "amount_480_cents":    (479, 488),
    "flag_489":            (488, 489),
    "amount_490_cents":    (489, 498),
    "flag_499":            (498, 499),
}

CSZ = re.compile(r"^(?P<city>.*?)[,\s]+(?P<state>[A-Z]{2})\s+(?P<zip>\d{5}(?:-?\d{4})?)\s*$")
LEGAL_STR = re.compile(r"\b(\d{1,2})-(\d{1,3})-(\d{1,2})\b")
LEGAL_AC = re.compile(r"(\d+(?:\.\d+)?)\s*(?:AC|ACS|ACRES)\b")


def _cut(line, name):
    a, b = FIELDS[name]
    s = line[a:b].strip()
    return s or None


def _cents(s):
    return (decimal.Decimal(int(s)) / 100) if s and s.isdigit() else None


def _int(s):
    return int(s) if s and s.isdigit() else None


# Lincoln (FIPS 111): the tax file writes parcel 0000010.00 as 000001000 (no dot). The state parcel
# layer and our core.parcel rows use the dotted form, so the tax-roll id is converted to it.
DOTTED_ID_COUNTIES = {"111"}


def shape_parcel_id(county_fips, parcel_id):
    """Return the parcel id in the form the state parcel layer uses for this county."""
    if parcel_id and str(county_fips).zfill(3) in DOTTED_ID_COUNTIES and parcel_id.isdigit() and len(parcel_id) == 9:
        return parcel_id[:7] + "." + parcel_id[7:]
    return parcel_id


def parse(line):
    """Return the staging.tax_roll columns for one line."""
    f = {k: _cut(line, k) for k in FIELDS}
    out = dict(
        tax_year=_int(f["tax_year"]), statement_no=f["statement_no"], parcel_id=f["parcel_id"],
        other_id=f["other_id"], owner_name_1=f["owner_name_1"], owner_name_2=f["owner_name_2"],
        mail_addr_1=f["mail_addr_1"], mail_addr_2=f["mail_addr_2"],
        mail_city_state_zip=f["mail_city_state_zip"], mail_city=None, mail_state=None, mail_zip=None,
        legal_description=re.sub(r"\s{2,}", " ", f["legal_description"]) if f["legal_description"] else None,
        situs=f["situs"], section=_int(f["section"]), township=_int(f["township"]),
        range=_int(f["range"]), tax_amount=_cents(f["tax_amount_cents"]),
    )
    m = CSZ.match(f["mail_city_state_zip"] or "")
    if m:
        out.update(mail_city=m["city"].strip(" ,"), mail_state=m["state"], mail_zip=m["zip"])
    else:
        out["mail_city"] = f["mail_city_state_zip"]
    extra = {k: f[k] for k in ("plss_prefix", "code_413", "flag_426", "flag_444", "flag_453",
                               "flag_469", "flag_479", "flag_489", "flag_499")}
    for k in ("amount_435_cents", "amount_454_cents", "amount_470_cents", "amount_480_cents", "amount_490_cents"):
        v = _cents(f[k])
        extra[k.replace("_cents", "")] = float(v) if v is not None else None
    # section-township-range and acres pulled from the legal description (the client's ask),
    # kept next to the fixed-position values so they can be compared
    legal = out["legal_description"] or ""
    m = LEGAL_STR.search(legal)
    if m:
        extra["legal_str"] = {"section": int(m[1]), "township": int(m[2]), "range": int(m[3])}
    m = LEGAL_AC.search(legal)
    if m:
        extra["legal_acres"] = float(m[1])
    out["extra"] = json.dumps(extra)
    return out
