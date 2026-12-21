"""Compare the Town GIS (zoning, place types, PD ordinance links) with docs/data and print what differs.

Writes nothing under docs/data. Edits to the data files are made by hand or by Claude on request.
  python scripts/fetch_gis.py              print the differences
  python scripts/fetch_gis.py --out tmp/fetch_gis   also write fresh zones.geojson and zones.json there (never into docs/data), to diff or copy from
Polygons that are all park (Town parks layer), railroad, or excluded parcels are left out; MERGED_ZONES and EXTRA_ORDINANCES list
the other known differences from the town map.

Needs: shapely (python -m pip install shapely)
Run:   python scripts/fetch_gis.py
"""
import datetime
import sys
import json
import re
import urllib.parse
from pathlib import Path

from shapely.geometry import LineString, Polygon, mapping, shape
from shapely.ops import split, unary_union

import gis_api

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"

TOWN_WIDE_ORDINANCES = {"025-015"}  # O25-015 rezoned the whole town to UDC districts; not PD-specific
NOT_PD_ORDINANCES = {"092-075"}  # sign exceptions the town map uses as a PD polygon's code
NOT_PARKS = ("Elmntry",)  # school grounds in the parks layer stay zoned
# Zones that stay on the map even where the parks layer covers them
# Ordinances that amend a PD but are missing from the town map's ordinance list for it
EXTRA_ORDINANCES = {
    "PD O20-47": ["008-054"],
    "PD 007-034": [
        "068-084",
        "083-074",
        "009-002",
        "008-022",
        "009-036",
        "010-005",
        "011-032",
        "013-026",
        "016-017",
        "016-019",
        "018-041",
        "021-045",
    ],
}
# Zones the town map draws separately that belong to another PD
MERGED_ZONES = {
    "PD O16-018": "PD 007-034",
    # Ordinance 012-039 made Tract III part of the PD created by 009-004; the town map codes it separately
    "PD 12-039": "PD 011-002",
    # Ordinance O26-007 (2026) replaced PD 23-08 with the Addison Junction PD; the town map has not caught up
    "PD 23-08": "PD O26-007",
    # 086-023 zoned one 3.5-acre tract; the town map codes its south part (15209 and 15215 Addison Road) with 92-075, a
    # sign exception on Dallas Parkway
    "PD 92-075": "PD 86-023",
    # 084-007 and 091-021 rewrote the conditions of ordinance 623 for all 40 acres it zoned; the town map codes part as 84-007
    "PD 84-007": "PD 623",
}
# Town polygons, by OBJECTID, that the ordinances treat as separate PDs although the town map gives them one ordinance chain
# (and, for 92 and 198, one code, 96-006; 199 has none). 095-054 and 099-025 each rezoned a piece of the same earlier PD to a
# revised PD, and no later amendment crosses between them. 023-32 and 023-53 carved the Addison Road tract (92) out of
# 095-054 and 096-006 as "PD 023-032". `chain` replaces the town's chain for that polygon.
SEPARATE_PDS = {
    199: {"code": "95-054", "chain": ["95-054", "96-006", "007-007", "018-043", "022-50"]},  # 4550 Excel Parkway
    198: {"code": "99-025", "chain": ["99-025", "022-42"]},  # 16650 Westgrove Drive
    92: {"code": "23-32", "chain": ["95-054", "96-006", "23-32", "23-53"]},  # 16675 Addison Road
    # 106: its west half, split off by SPLIT_POLYGONS. The town codes the half 094-043, which is the Pappadeaux permit on
    # Belt Line Road; the lot is 4595 Excel Parkway, rezoned by O19-23 (Municode only, so it is not in the chain)
    106: {"code": "O19-23", "chain": ["80-595", "004-043"]},
}
# Polygons whose chain lists one of these ordinances belong to the PD it created; the town map still codes them by their old PD
REZONED_BY = {
    "O26-034": "PD O26-034",
}
# Town polygons cut by a line, by OBJECTID. The half on the left of the line (looking from its start to its end)
# belongs to the PD whose ordinance code is `left_zone`; the other half keeps its town zone. With `join_to`, the PD half
# is merged into the town polygon with that OBJECTID instead of standing alone.
# 286: the CG polygon at the Addison Transit Center. Ordinance O26-007 rezoned its north-east half. The line starts at
# the south-west corner of the third 23-08 polygon (counting west to east), runs perpendicular to the polygon's long
# axis and is long enough to cross it.
# 240: PD 83-033, south of the first 23-08 polygon (252). O26-007 took its east strip, cut 25 m west of its east edge,
# and the strip joins polygon 252.
# 106: the town's 094-043 polygon is two 138.5 ft lots. The west lot is the .98 acre of O19-23; the east lot is part of
# The Atrium lot, whose northwest corner O19-23's Exhibit A puts 591.50 ft west of Addison Road. It stays in PD 595 (polygon
# 52). The line is 138.5 ft east of the polygon's west edge, runs north to south, and the east half joins polygon 52.
SPLIT_POLYGONS = {
    286: {
        "line": [(-96.82780568, 32.95975044), (-96.82502825, 32.95436050)],
        "left_zone": "O26-007",
    },
    240: {
        "line": [(-96.8287003, 32.9596), (-96.8287003, 32.9582)],
        "left_zone": "O26-007",
        "join_to": 252,
    },
    106: {
        "line": [(-96.8323296, 32.9812), (-96.8323296, 32.979)],
        "left_zone": "595",
        "join_to": 52,
    },
}
# Polygons the town labels PD but that are really a UDC district. PD 84?: the Brooktown Townhouse condos, built
# 1971-72 on land zoned Apartment (A) by ordinance 068-084; no PD ordinance covers them.
RECLASSIFIED_ZONES = {
    "PD 84?": "A",
}
# PDs the town map has not drawn yet. Each is carved out of the polygon of the PD it replaced, along the lines of the
# parcels that match `parcels` (parcel layer query), with gaps between parcels closed up to PARCEL_GAP degrees (~4 m).
# O26-001 restated AMLI Treehouse Phase II (8.02 acres), which the map still draws inside PD 83-039. O25-025 restated Phase I
# (13.78 acres), which it draws inside PD 387 and PD 83-039. O16-45 made Lots 2R and 3, Block A, Westgrove and Airborn
# Addition (2.011 acres, 4200 Sojourn Dr) a PD of their own; the map still draws them inside PD 93-057.
PARCEL_PDS = {
    "O16-45": {"from_zones": ["93-057"],
               "parcels": "CNVYNAME LIKE '%WESTGROVE & AIRBORN%' AND (PRPRTYDSCRP LIKE '%LT 2R %' OR PRPRTYDSCRP LIKE '%LT 3 %')"},
    "O26-001": {"from_zones": ["83-039"], "parcels": "CNVYNAME LIKE '%AMLI TREEHOUSE 2%'"},
    "O25-025": {"from_zones": ["387", "83-039"], "parcels": "CNVYNAME = 'AMLI TREEHOUSE'"},
}
PARCEL_GAP = 0.00004
KEEP_ZONES = {
    "PD O26-007": "Development site between Addison Circle Park and the DART Addison Transit Center; the parks layer's Addison Circle Park shape overlaps it",
}
# Parcels (DCAD account ids) whose zoning polygons are left off the map, like parks
# Parcel classes whose zoning polygons are left off the map (DART and Union Pacific rail corridors)
EXCLUDED_PARCEL_CLASSES = ("RAILROAD CORRIDOR",)
EXCLUDED_PARCELS = {
    "10000906498000000": "3899 Belt Line Rd, electric utility tract",
    "65027309610040000": "3800 Belt Line Rd, electric utility tract",
    "65027309610040100": "3800 Belt Line Rd, electric utility tract 4.1",
    "65027309610040200": "3800 Beltway Dr, electric utility tract",
    "65027309658000000": "14661 Midway Rd, electric utility tract",
    "10002000000020000": "15150 Surveyor Blvd",
    "10002000000010000": "15100 Surveyor Blvd",
}
MIN_PIECE = 2e-7  # square degrees (~2,000 sq m); a polygon with no non-park piece this big counts as all park
SQ_FT_PER_ACRE = 43560


ID_CHAIN = re.compile(r"(PD )?O?\d{1,3}-\d{1,3}(/(PD )?O?\d{1,3}-\d{1,3})*")


def zone_chain(record):
    """Slash-separated ordinance chain for a zoning polygon.

    ZCODE_TOT is the standard field but is cut off at 36 characters. ZONE_HIST is the full chain when the
    town filled it in, but for most polygons it is blank, '*' or free text, so it is used only when it is a
    clean list of ordinance ids.
    """
    history = (record["ZONE_HIST"] or "").strip()
    return history if ID_CHAIN.fullmatch(history) else record["ZCODE_TOT"]


def ordinance_id_options(code):
    """Zoning-layer ordinance code -> possible ordinance-layer ids (O17-007 -> 017-007; O23-08 -> 023-008 or 023-08)."""
    code = code.strip().upper().removeprefix("PD ").lstrip("O")
    match = re.fullmatch(r"(\d{1,3})-(\d{1,3})", code)
    if not match:
        return [code]
    year, number = f"{int(match[1]):03d}", match[2]
    return [f"{year}-{int(number):03d}", f"{year}-{number}", f"{year}-{int(number):02d}"]


def round_coordinates(coords):
    """Round to 5 decimals (~1 m). Shared vertices round the same way, so neighbors still meet."""
    if isinstance(coords[0], (list, tuple)):
        return [round_coordinates(c) for c in coords]
    return [round(coords[0], 5), round(coords[1], 5)]


def is_all_excluded(geom, excluded):
    """True when nothing meaningful is left of the zoning polygon after removing parks and excluded parcels."""
    if not geom.intersects(excluded):
        return False
    rest = geom.difference(excluded)
    pieces = [g for g in getattr(rest, "geoms", [rest]) if g.geom_type == "Polygon" and g.area >= MIN_PIECE]
    return not pieces


def split_polygons(features):
    """Yield the town's zoning polygons, with each polygon in SPLIT_POLYGONS cut in two (see there)."""
    kept, joins = [], {}
    for feature in features:
        rule = SPLIT_POLYGONS.get(feature["properties"].get("OBJECTID"))
        if not rule:
            kept.append(feature)
            continue
        geom = shape(feature["geometry"]).buffer(0)
        (x0, y0), (x1, y1) = rule["line"]
        pieces = list(split(geom, LineString(rule["line"])).geoms)
        if len(pieces) != 2:
            sys.exit(f"SPLIT_POLYGONS: the line cuts polygon {feature['properties']['OBJECTID']} into {len(pieces)} pieces, not 2")
        for piece in pieces:
            point = piece.representative_point()
            on_left = (x1 - x0) * (point.y - y0) - (y1 - y0) * (point.x - x0) > 0
            properties = dict(feature["properties"])
            properties["Shape.STArea()"] = properties["Shape.STArea()"] * piece.area / geom.area
            if on_left and rule.get("join_to"):
                joins.setdefault(rule["join_to"], []).append((piece, properties["Shape.STArea()"]))
                continue
            if on_left:  # becomes part of the PD
                properties.update({"ZONE_UDC": "PD", "ZONE_CODE": rule["left_zone"], "ZCODE_TOT": "O25-015", "ZONE_HIST": " "})
            kept.append({"type": "Feature", "properties": properties, "geometry": mapping(piece)})
    for feature in kept:
        extra = joins.pop(feature["properties"].get("OBJECTID"), [])
        if extra:
            merged = unary_union([shape(feature["geometry"]).buffer(0)] + [piece for piece, _ in extra]).buffer(0)
            if merged.geom_type == "Polygon":  # town edges that miss by a meter leave a sliver hole between the pieces
                merged = Polygon(merged.exterior, [ring for ring in merged.interiors if Polygon(ring).area >= MIN_PIECE])
            properties = dict(feature["properties"])
            properties["Shape.STArea()"] += sum(area for _, area in extra)
            feature = {"type": "Feature", "properties": properties, "geometry": mapping(merged)}
        yield feature
    if joins:
        sys.exit(f"SPLIT_POLYGONS: no polygon with OBJECTID {sorted(joins)} to join to")


def carve_parcel_pds(features):
    """Yield the polygons, with each PARCEL_PDS site cut out of the polygon it replaced (see there)."""
    features = list(features)
    for code, rule in PARCEL_PDS.items():
        parcels = gis_api.parcels(rule["parcels"], geometry=True, geojson=True)
        if not parcels:
            sys.exit(f"PARCEL_PDS: no parcels match {rule['parcels']}")
        site = unary_union([shape(p["geometry"]).buffer(0) for p in parcels]).buffer(PARCEL_GAP).buffer(-PARCEL_GAP)
        carved, found = [], False
        for feature in features:
            if feature["properties"].get("ZONE_CODE", "").strip() not in rule["from_zones"]:
                carved.append(feature)
                continue
            geom = shape(feature["geometry"]).buffer(0)
            inside, rest = geom.intersection(site), geom.difference(site)
            if inside.area < MIN_PIECE:
                carved.append(feature)
                continue
            found = True
            for piece, new_properties in ((rest, {}), (inside, {"ZONE_CODE": code, "ZCODE_TOT": code, "ZONE_HIST": " "})):
                if piece.area < MIN_PIECE:
                    continue
                properties = {**feature["properties"], **new_properties}
                properties["Shape.STArea()"] = feature["properties"]["Shape.STArea()"] * piece.area / geom.area
                carved.append({"type": "Feature", "properties": properties, "geometry": mapping(piece)})
        if not found:
            sys.exit(f"PARCEL_PDS: no polygon of PD {rule['from_zones']} overlaps the {code} parcels")
        features = carved
    return features


def place_type_areas(geom, place_types):
    areas = {}
    for name, polygon in place_types:
        if polygon.intersects(geom):
            areas[name] = areas.get(name, 0) + polygon.intersection(geom).area
    return areas


def load_ordinances():
    """Ordinance id -> {id, url, date, description}, keeping the first record that has a link."""
    ordinances = {}
    for record in gis_api.ordinances():
        ordinance_id = (record["ORD_ID"] or "").strip()
        if not ordinance_id or (ordinance_id in ordinances and ordinances[ordinance_id]["url"]):
            continue
        date = datetime.date(1970, 1, 1) + datetime.timedelta(milliseconds=record["DATE_"]) if record["DATE_"] else None
        ordinances[ordinance_id] = {
            "id": ordinance_id,
            "url": urllib.parse.quote(record["HYPERLINK"], safe=":/") if record["HYPERLINK"] else None,
            "date": date.isoformat() if date else None,
            "description": (record["DESCRIPTIO"] or "").strip(),
        }
    return ordinances


def write_text(path, text):
    """UTF-8 with LF line endings on every platform."""
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to a legacy code page
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ordinances = load_ordinances()
    ids_by_number = {}  # old ordinances are often cited by number only ("461")
    for ordinance_id in ordinances:
        ids_by_number.setdefault(ordinance_id.split("-")[-1].lstrip("0"), []).append(ordinance_id)

    def find_ordinance(code):
        for option in ordinance_id_options(code):
            if option in ordinances:
                return ordinances[option]
        matches = ids_by_number.get(code.strip().lstrip("0"), []) if code.strip().isdigit() else []
        return ordinances[matches[0]] if len(matches) == 1 else None

    place_types = [(f["properties"]["PlaceType"], shape(f["geometry"])) for f in gis_api.place_types(geometry=True, geojson=True)]
    parks = [shape(f["geometry"]).buffer(0) for f in gis_api.parks(geometry=True, geojson=True)
             if not any(word in (f["properties"]["Name"] or "") for word in NOT_PARKS)]
    parcel_ids = ", ".join(repr(i) for i in EXCLUDED_PARCELS)
    parcel_classes = ", ".join(repr(c) for c in EXCLUDED_PARCEL_CLASSES)
    parcels = gis_api.parcels(f"PARCELID IN ({parcel_ids}) OR CLASSDSCRP IN ({parcel_classes})", geometry=True, geojson=True)
    missing = set(EXCLUDED_PARCELS) - {f["properties"]["PARCELID"] for f in parcels}
    if missing:
        print("Excluded parcels not found in the parcel layer:", ", ".join(sorted(missing)))
    excluded = unary_union(parks + [shape(f["geometry"]).buffer(0) for f in parcels])
    index_file = DATA / "zones.json"
    previous = json.loads(index_file.read_text(encoding="utf-8")) if index_file.exists() else {}
    previous_ordinances = {
        zone_id: json.loads((DATA / "pd" / zone["file"]).read_text(encoding="utf-8"))["ordinances"]
        for zone_id, zone in previous.items()
        if zone.get("file") and (DATA / "pd" / zone["file"]).exists()
    }

    features, zones, place_type_totals, unmatched = [], {}, {}, set()
    global unmatched_codes
    unmatched_codes = unmatched
    for feature in carve_parcel_pds(split_polygons(gis_api.udc_zoning(geometry=True, geojson=True))):
        record = feature["properties"]
        district = record["ZONE_UDC"].strip()
        chain = [c.strip() for c in zone_chain(record).split("/")
                 if c.strip() and ordinance_id_options(c)[0] not in TOWN_WIDE_ORDINANCES | NOT_PD_ORDINANCES]
        pd_code = record["ZONE_CODE"].strip().removeprefix("PD ")
        separate = SEPARATE_PDS.get(record.get("OBJECTID"))
        if separate:
            chain, pd_code = separate["chain"], separate["code"]
        # '?' = GIS has no ZONE_CODE for this PD polygon; the id is guessed from its ordinance chain
        zone_id = district if district != "PD" else f"PD {pd_code or chain[0] + '?'}"
        merged = zone_id in MERGED_ZONES
        zone_id = MERGED_ZONES.get(zone_id, zone_id)
        for ordinance_code, new_zone_id in REZONED_BY.items():
            if ordinance_code in chain:
                zone_id, merged = new_zone_id, True
        if zone_id in RECLASSIFIED_ZONES:
            zone_id = district = RECLASSIFIED_ZONES[zone_id]

        if district == "PD":
            kept = previous.get(zone_id, {})
            zone = zones.setdefault(zone_id, {"kind": "pd", "name": kept.get("name", ""), "base": kept.get("base"),
                                              "done": kept.get("done", False), "acres": 0, "mainOrdinance": None,
                                              "ordinances": {}, "placeTypes": []})
            if kept.get("file"):
                zone["file"] = kept["file"]
            main_ordinance = find_ordinance(pd_code) if pd_code else None
            if main_ordinance and not merged:
                zone["mainOrdinance"] = main_ordinance["id"]
            for code in chain:
                ordinance = find_ordinance(code)
                if ordinance:
                    zone["ordinances"][ordinance["id"]] = ordinance
                else:
                    unmatched.add(f"{zone_id}: {code}")
            for ordinance_id in EXTRA_ORDINANCES.get(zone_id, []):
                zone["ordinances"][ordinance_id] = ordinances[ordinance_id]
        else:
            zone = zones.setdefault(zone_id, {"kind": "district", "acres": 0, "placeTypes": []})
        zone["acres"] += record["Shape.STArea()"] / SQ_FT_PER_ACRE

        geom = shape(feature["geometry"]).buffer(0)
        if zone_id not in KEEP_ZONES and is_all_excluded(geom, excluded):  # partly-excluded polygons stay whole
            continue
        areas = place_type_areas(geom, place_types)
        props = {"zone": zone_id}
        if areas:
            props["placeType"] = max(areas, key=areas.get)
        for name, area in areas.items():
            totals = place_type_totals.setdefault(zone_id, {})
            totals[name] = totals.get(name, 0) + area
        geometry = mapping(geom)
        features.append({"type": "Feature", "properties": props,
                         "geometry": {"type": geometry["type"], "coordinates": round_coordinates(geometry["coordinates"])}})

    for zone_id, zone in zones.items():
        zone["acres"] = round(zone["acres"], 1)
        totals = place_type_totals.get(zone_id, {})
        zone["placeTypes"] = sorted(totals, key=totals.get, reverse=True)  # largest share first
        if zone["kind"] == "pd":
            zone["ordinances"] = sorted(zone["ordinances"].values(), key=lambda o: o["date"] or "")
    districts = sorted((z for z in zones.items() if z[1]["kind"] == "district"), key=lambda z: -z[1]["acres"])
    pds = sorted((z for z in zones.items() if z[1]["kind"] == "pd"), key=lambda z: -z[1]["acres"])

    new_zones = dict(districts + pds)
    # a PD's ordinances live in its own file, so zones.json holds only the file name
    new_ordinances = {zone_id: zone.pop("ordinances") for zone_id, zone in new_zones.items() if zone["kind"] == "pd"}
    stubs = {}
    for zone_id, zone in new_zones.items():
        if zone["kind"] == "pd" and not zone.get("file"):
            zone["file"] = zone_id.replace("?", "").replace(" ", "-") + ".json"
            stubs[zone["file"]] = {"id": zone_id, "ordinances": new_ordinances[zone_id]}
    new_geojson = {"type": "FeatureCollection", "features": features}
    if "--out" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--out") + 1]).resolve()
        if out == DATA.resolve():
            sys.exit("--out must not be docs/data")
        out.mkdir(parents=True, exist_ok=True)
        write_text(out / "zones.geojson", json.dumps(new_geojson, separators=(",", ":")))
        write_text(out / "zones.json", json.dumps(new_zones, indent=2))
        write_text(out / "pd-ordinances.json", json.dumps(new_ordinances, indent=2))
        (out / "pd").mkdir(exist_ok=True)
        for file_name, stub in stubs.items():
            write_text(out / "pd" / file_name, json.dumps(stub, indent=2))
        print(f"Fresh files written to {out}: new PDs get a stub file in pd/, other PDs' ordinances are in pd-ordinances.json")
    report_differences(previous, previous_ordinances, new_zones, new_ordinances, features)
    print(f"If you copy these in, set \"Data as of\" in docs/index.html to {datetime.date.today().isoformat()}")
    return


def report_differences(previous, previous_ordinances, current, current_ordinances, features):
    """Print how the town's data differs from docs/data. Changes nothing."""
    geojson_file = DATA / "zones.geojson"
    old_count = len(json.loads(geojson_file.read_text(encoding="utf-8"))["features"]) if geojson_file.exists() else 0
    print(f"Polygons: {len(features)} from the town, {old_count} in zones.geojson")
    added = sorted(set(current) - set(previous))
    removed = sorted(set(previous) - set(current))
    print("Zones only in the town data:", ", ".join(added) or "none")
    print("Zones only in zones.json:   ", ", ".join(removed) or "none")
    for zone_id in sorted(set(current) & set(previous)):
        town, ours = current[zone_id], previous[zone_id]
        lines = []
        if abs(town["acres"] - ours["acres"]) >= 0.5:
            lines.append(f"acres {ours['acres']} -> {town['acres']}")
        if town["placeTypes"] != ours["placeTypes"]:
            lines.append(f"place types {ours['placeTypes']} -> {town['placeTypes']}")
        if town["kind"] == "pd":
            town_ids = {o["id"] for o in current_ordinances[zone_id]}
            our_ids = {o["id"] for o in previous_ordinances.get(zone_id, [])}
            if town_ids - our_ids:
                lines.append("ordinances only in the town data: " + ", ".join(sorted(town_ids - our_ids)))
            if our_ids - town_ids:
                lines.append("ordinances only in zones.json: " + ", ".join(sorted(our_ids - town_ids)))
        if lines:
            print(f"  {zone_id}: " + "; ".join(lines))
    if unmatched_codes:
        print("Ordinance codes in the town data that match no ordinance:")
        for item in sorted(unmatched_codes):
            print("  " + item)
    print("\nNothing under docs/data was changed.")


if __name__ == "__main__":
    main()
