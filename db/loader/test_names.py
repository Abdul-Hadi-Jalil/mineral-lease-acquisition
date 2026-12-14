"""Tests for names.py using made-up names (no real owner data)."""
from names import parse_parcel_names as P


def show(*a):
    r = P(*a)
    return [(o["owner_type"], o["name_norm"], o["capacity"]) for o in r]


CASES = [
    (("DOE, JOHN A & JANE B", None, "123 MAIN STREET", None, "PLAINVIEW", "NE", "69153"),
     [("person", "DOE JOHN A", "co_owner"), ("person", "DOE JANE B", "co_owner")]),
    (("DOE, JOHN A", None, "PO BOX 12", None, "PLAINVIEW", "NE", "69153"),
     [("person", "DOE JOHN A", "owner")]),
    (("ACME RANCH, LLC", "C/O JOHN Q PUBLIC", "1 ELM AVENUE", None, "DENVER", "CO", "80202-1234"),
     [("llc", "ACME RANCH LLC", "owner"), ("person", "PUBLIC JOHN Q", "c_o")]),
    (("DOE, JOHN A TRUST", None, "RR 1 BOX 5", None, "ARTHUR", "NE", "69121"),
     [("trust", "DOE JOHN A TRUST", "owner"), ("person", "DOE JOHN A", "other")]),
    (("DOE, JOHN A & JANE B, TRUSTEES", "DOE LIVING TRUST", "5 OAK DR", None, "PAXTON", "NE", "69155"),
     [("person", "DOE JOHN A", "trustee"), ("person", "DOE JANE B", "trustee"),
      ("trust", "DOE LIVING TRUST", "owner")]),
    (("DOE, JANE B TRUSTEE", "DOE FAMILY TRUST", "5 OAK DR", None, "PAXTON", "NE", "69155"),
     [("person", "DOE JANE B", "trustee"), ("trust", "DOE FAMILY TRUST", "owner")]),
    (("DOE, JOHN & ROE, MARY", None, "5 OAK DR", None, "PAXTON", "NE", "69155"),
     [("person", "DOE JOHN", "co_owner"), ("person", "ROE MARY", "co_owner")]),
    (("DOE, JOHN A &", "JANE B", "5 OAK DR", None, "PAXTON", "NE", "69155"),
     [("person", "DOE JOHN A", "co_owner"), ("person", "DOE JANE B", "co_owner")]),
    (("NEBRASKA, STATE OF", None, "PO BOX 1", None, "LINCOLN", "NE", "68509"),
     [("government", "NEBRASKA STATE OF", "owner")]),
    (("DOE, JOHN SR", None, "C/O ACME BANK", "PO BOX 9", "NORTH PLATTE", "NE", "69101"),
     [("person", "DOE JOHN SR", "owner"), ("corporation", "ACME BANK", "c_o")]),
]

fails = 0
for args, want in CASES:
    got = show(*args)
    ok = sorted(got) == sorted(want)
    fails += not ok
    print("OK  " if ok else "FAIL", args[0], "|", args[1], "->", got)
addr = P("DOE, JOHN", None, "123 North Main Street", None, "Plainview", "NE", "69153-1234")[0]
print("address key:", addr["address_key"])
assert addr["address_key"] == "123 N MAIN ST | 69153", addr["address_key"]
print("failures:", fails)
