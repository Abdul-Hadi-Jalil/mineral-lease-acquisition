"""Load prospect buy outlines (shapefiles from the operator) into gis.area_of_interest.

Usage (from the project folder, tunnel open):
    uv run --no-project --python 3.12 --with "psycopg[binary]" --with pyshp --with pyproj --with shapely \
        python db/loader/load_prospects.py            # load everything in db/prospects_manifest.json
    ... load_prospects.py --dry-run                   # read + convert + check only, no database

What it does, per entry listed in the manifest:
  1. Fingerprint (SHA-256 of .shp + .shx + .dbf + .prj, plus the shapes selected when the entry
     takes only some of them). Already loaded -> skipped.
  2. Keep the original in raw.prospect_shape (original coordinates, attributes, .prj text).
  3. Convert to WGS84 lat/long (EPSG:4326). NAD27 -> WGS84 needs the NADCON grid for
     accuracy; PROJ network grids are switched on and the transform used is printed.
  4. Fix invalid / reversed outlines, union the selected records into one MultiPolygon.
     A file (or selection) with no shapes is refused.
  5. Upsert gis.area_of_interest by name; a changed file replaces the old shape and its old
     batch is marked 'superseded'.

Manifest entry keys: prospect, tier, shp; optional records (1-based shape numbers to take, e.g.
the Prospect C Tier Three file holds the buy area as shape 1 and an old leased circle as shape 2),
kind ('prospect' default, or 'lease_boundary' for land the operator already holds), name, notes.
"""
import argparse
import hashlib
import json
import pathlib
import sys

import numpy as np
import pyproj
import shapefile
from pyproj import CRS, Transformer
from pyproj.transformer import TransformerGroup
from shapely import transform as shp_transform, wkb
from shapely.geometry import MultiPolygon, mapping, shape
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from shapely.validation import make_valid

ROOT = pathlib.Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "db" / "prospects_manifest.json"
DATA_ROOT = ROOT.parent   # client files live outside the code folder; manifest paths are relative to it
EQUAL_AREA = 5070          # NAD83 / Conus Albers, for acres
SQM_PER_ACRE = 4046.8564224
NEBRASKA = pyproj.aoi.AreaOfInterest(-104.06, 39.99, -95.30, 43.01)   # picks the right datum grid

pyproj.network.set_network_enabled(True)   # fetch NADCON grids from the PROJ CDN when needed


def fingerprint(shp, records=None):
    h = hashlib.sha256()
    for ext in (".shp", ".shx", ".dbf", ".prj"):
        h.update(shp.with_suffix(ext).read_bytes())
    if records:   # same file, different shapes -> different load (unchanged for whole-file entries)
        h.update(("records=" + ",".join(map(str, sorted(records)))).encode())
    return h.hexdigest()


def to_multipolygon(g):
    g = make_valid(g)
    polys = [p for p in getattr(g, "geoms", [g]) if p.geom_type == "Polygon"]
    for p in getattr(g, "geoms", []):
        if p.geom_type == "MultiPolygon":
            polys.extend(p.geoms)
    if not polys:
        raise ValueError("no polygon area in shape")
    u = unary_union(polys)
    parts = list(getattr(u, "geoms", [u]))
    return MultiPolygon([orient(p, sign=1.0) for p in parts])   # outer ring counter-clockwise


def read_shapefile(shp, records=None):
    prj = shp.with_suffix(".prj").read_text()
    src = CRS.from_wkt(prj)
    # most accurate operation available (NAD27 -> WGS84 via the NADCON grid, ~5 m)
    tr = Transformer.from_crs(src, 4326, always_xy=True, area_of_interest=NEBRASKA)
    if not TransformerGroup(src, 4326, always_xy=True, area_of_interest=NEBRASKA).best_available:
        raise RuntimeError("accurate datum grid not available; check internet / PROJ network")
    to_ll = lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1]))
    to_ea = Transformer.from_crs(4326, EQUAL_AREA, always_xy=True)
    ea = lambda xy: np.column_stack(to_ea.transform(xy[:, 0], xy[:, 1]))

    r = shapefile.Reader(str(shp))
    raw, geoms = [], []
    total = len(r)
    if records and not set(records) <= set(range(1, total + 1)):
        raise ValueError(f"{shp.name}: asked for shapes {records}, file has {total}")
    for i, sr in enumerate(r.shapeRecords()):
        if records and i + 1 not in records:
            continue
        gj = sr.shape.__geo_interface__
        raw.append((i + 1, sr.record.as_dict(), gj))
        geoms.append(make_valid(shape(gj)))
    if not geoms:
        raise ValueError(f"{shp}: no shapes in this file (empty export?)")
    native = to_multipolygon(unary_union(geoms))
    ll = to_multipolygon(shp_transform(native, to_ll))
    acres = shp_transform(ll, ea).area / SQM_PER_ACRE
    epsg = src.to_epsg()
    crs_label = f"EPSG:{epsg} {src.name}" if epsg else src.name
    return dict(prj=prj, raw=raw, total=total, geom=ll, acres=round(acres, 1), crs=crs_label,
                transform=tr.description, accuracy=tr.accuracy)


def area_name(item):
    return item.get("name") or f"{item['prospect']} Tier {item['tier']}"


def load(conn, item, info, sha, dry):
    name = area_name(item)
    kind = item.get("kind", "prospect")
    if dry:
        return "dry-run"
    with conn.transaction(), conn.cursor() as cur:
        if cur.execute("SELECT 1 FROM meta.load_batch WHERE file_sha256=%s", (sha,)).fetchone():
            return "skipped (already loaded)"
        batch = cur.execute(
            """INSERT INTO meta.load_batch (county_fips, source_kind, file_name, file_sha256, file_bytes, row_count, notes)
               VALUES (NULL, 'prospect_shape', %s, %s, %s, %s, %s) RETURNING batch_id""",
            (item["shp"], sha, pathlib.Path(DATA_ROOT / item["shp"]).stat().st_size, len(info["raw"]),
             name + (f" (shapes {item['records']} of {info['total']})" if item.get("records") else "")),
        ).fetchone()[0]
        for row_no, attrs, gj in info["raw"]:
            cur.execute(
                "INSERT INTO raw.prospect_shape (batch_id, row_no, prj_wkt, attributes, geometry) VALUES (%s,%s,%s,%s,%s)",
                (batch, row_no, info["prj"], json.dumps(attrs, default=str), json.dumps(gj)),
            )
        old = cur.execute("SELECT batch_id FROM gis.area_of_interest WHERE name=%s", (name,)).fetchone()
        cur.execute(
            """INSERT INTO gis.area_of_interest (name, kind, geom, source, prospect, tier, acres, source_crs, batch_id, notes)
               VALUES (%s, %s, ST_SetSRID(ST_GeomFromWKB(%s), 4326), %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (name) DO UPDATE SET kind=EXCLUDED.kind, geom=EXCLUDED.geom, source=EXCLUDED.source,
                   prospect=EXCLUDED.prospect, tier=EXCLUDED.tier, acres=EXCLUDED.acres,
                   source_crs=EXCLUDED.source_crs, batch_id=EXCLUDED.batch_id, notes=EXCLUDED.notes, loaded_at=now()""",
            (name, kind, wkb.dumps(info["geom"]), item["shp"], item["prospect"],
             item.get("tier") if kind == "prospect" else None, info["acres"], info["crs"], batch, item.get("notes")),
        )
        if old and old[0]:
            cur.execute("UPDATE meta.load_batch SET status='superseded' WHERE batch_id=%s", (old[0],))
        cur.execute("UPDATE meta.load_batch SET status='parsed' WHERE batch_id=%s", (batch,))
        return f"loaded (batch {batch})" + (f", replaced batch {old[0]}" if old and old[0] else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="read and check only, no database")
    args = ap.parse_args()
    items = json.loads(MANIFEST.read_text())["prospects"]

    conn = None
    if not args.dry_run:
        sys.path.insert(0, str(pathlib.Path(__file__).parent))
        import dbconn
        conn = dbconn.connect("landco_loader")
    try:
        for item in items:
            shp = DATA_ROOT / item["shp"]
            info = read_shapefile(shp, item.get("records"))
            sha = fingerprint(shp, item.get("records"))
            b = info["geom"].bounds
            sel = f" [shapes {item['records']} of {info['total']}]" if item.get("records") else ""
            print(f"{area_name(item)} ({item.get('kind', 'prospect')}){sel}: {info['acres']:,.0f} acres, parts={len(info['geom'].geoms)}, "
                  f"valid={info['geom'].is_valid}, lon {b[0]:.4f}..{b[2]:.4f} lat {b[1]:.4f}..{b[3]:.4f}")
            print(f"    from {info['crs']} | transform: {info['transform']} | accuracy: {info['accuracy']} m")
            print("    ->", load(conn, item, info, sha, args.dry_run))
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
