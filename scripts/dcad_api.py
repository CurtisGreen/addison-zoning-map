"""Dallas Central Appraisal District (DCAD) public parcel layer. Stdlib only, no key needed.

Import:  from dcad_api import parcels, owners   (scripts/ on sys.path)
CLI:     python scripts/dcad_api.py parcels "PARCELID = '10005990040210000'" --fields PARCELID,OWNERNME1
         python scripts/dcad_api.py owners 10005990040210000 10005990040220000
         python scripts/dcad_api.py fields

One layer: Property/ParcelQuery/MapServer/4, one row per parcel with owner, site address, class code
and certified values. The town's own parcel layer (gis_api.parcels) carries copies of the same fields, so
comparing the two shows whether the town copy is current.

Every query function takes `where` (SQL, default all rows), `fields` ("*" or a comma list) and `geometry`
(False = attributes only; True adds shapes in lat/lon), and returns a list of attribute dicts (with a
"geometry" key when geometry=True). Paging is handled here. Requests are POSTs because a polygon filter
is too long for a URL.

Business personal property accounts (class codes in BPP_CLASSES) share a parcel's id; they are left out
unless `exclude_bpp=False`.
"""
import json
import sys
import urllib.parse
import urllib.request

LAYER = "https://maps.dcad.org/prdwa/rest/services/Property/ParcelQuery/MapServer/4"
PAGE_SIZE = 1000
ID_CHUNK = 100
BPP_CLASSES = ("31", "32", "33", "34", "46")
OWNER_FIELDS = "PARCELID,SITEADDRESS,OWNERNME1,OWNERNME2,PSTLADDRESS,PSTLCITY,PSTLSTATE,PSTLZIP5,CLASSCD,LASTUPDATE,REVALYR"


def post(path="", **params):
    """POST a path under LAYER as JSON. Raises if the server reports an error."""
    params["f"] = "json"
    body = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(LAYER + path, data=body), timeout=60) as response:
        data = json.load(response)
    if "error" in data:
        raise RuntimeError(f"{path or 'layer'}: {data['error']}")
    return data


def query(where="1=1", fields="*", geometry=False, within=None):
    """Rows of the parcel layer, all pages. `within` is an Esri envelope or polygon in lat/lon
    ({"xmin", "ymin", "xmax", "ymax"} or {"rings": [...]}); rows touching it are returned."""
    params = {"where": where, "outFields": fields, "returnGeometry": str(geometry).lower(),
              "resultRecordCount": PAGE_SIZE}
    if geometry:
        params["outSR"] = 4326
    if within:
        params.update(geometry=json.dumps({**within, "spatialReference": {"wkid": 4326}}),
                      geometryType="esriGeometryPolygon" if "rings" in within else "esriGeometryEnvelope",
                      inSR=4326, spatialRel="esriSpatialRelIntersects")
    rows, offset = [], 0
    while True:
        page = post("/query", resultOffset=offset, **params)
        for feature in page["features"]:
            row = dict(feature["attributes"])
            if geometry:
                row["geometry"] = feature.get("geometry")
            rows.append(row)
        if not page.get("exceededTransferLimit") or not page["features"]:
            return rows
        offset += len(page["features"])


def fields():
    """(name, type) for every field of the layer."""
    return [(f["name"], f["type"]) for f in post()["fields"]]


def parcels(where="1=1", fields="*", geometry=False, within=None, exclude_bpp=True):
    """Parcels matching `where`. Fields include PARCELID, SITEADDRESS, OWNERNME1/2, PSTL* (owner mailing
    address), CLASSCD, LNDVALUE, IMPVALUE, CNTASSDVAL (values), LASTUPDATE (epoch ms) and REVALYR."""
    if exclude_bpp:
        where = f"({where}) AND CLASSCD NOT IN ({','.join(repr(c) for c in BPP_CLASSES)})"
    return query(where, fields, geometry, within)


def owners(parcel_ids, fields=OWNER_FIELDS, exclude_bpp=True):
    """DCAD rows for the given PARCELIDs (owner by default), keyed by PARCELID. An id DCAD does not have is missing."""
    ids = sorted({str(i).strip() for i in parcel_ids})
    found = {}
    for start in range(0, len(ids), ID_CHUNK):
        quoted = ",".join(f"'{i}'" for i in ids[start:start + ID_CHUNK])
        for row in parcels(f"PARCELID IN ({quoted})", fields, exclude_bpp=exclude_bpp):
            found.setdefault(row["PARCELID"], []).append(row)
    return found


def _main(argv):
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to a legacy code page
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not argv:
        print(__doc__)
        return
    name, args = argv[0], argv[1:]
    if name == "fields":
        print(json.dumps(fields(), indent=1))
    elif name == "owners":
        print(json.dumps(owners(args), indent=1, default=str))
    elif name == "parcels":
        selected, positional = "*", []
        i = 0
        while i < len(args):
            if args[i] == "--fields":
                selected, i = args[i + 1], i + 2
            else:
                positional.append(args[i])
                i += 1
        print(json.dumps(parcels(positional[0] if positional else "1=1", selected), indent=1, default=str))
    else:
        sys.exit(f"unknown command {name!r}; see: python scripts/dcad_api.py")


if __name__ == "__main__":
    _main(sys.argv[1:])
