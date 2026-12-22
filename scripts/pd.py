"""Helper for adding one Planned Development (PD). Used by the add-pd skill.

  python scripts/pd.py fetch "PD 461"   download ordinances, extract page text (OCR if scanned) and 300 dpi page images
                                        into pdfs/; also reads the town-map ordinances inside the PD that are not in its chain
  python scripts/pd.py view "PD 461" 078-461 3 70 35
                                        300 dpi crops around the numbers 70 and 35 on page 3, to read digits by eye
  python scripts/pd.py check "PD 461"   validate docs/data/pd/<id>.json and say what zones.json should hold
  python scripts/pd.py apply "PD 461"   after a clean check: update the PD's zones.json entry, rename its file, add its
                                        popup, set the footer date and run Prettier

Needs pdftotext, pdftoppm (poppler) and tesseract, checked on startup. Stdlib only otherwise.
"""
import datetime
import difflib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changes_from_base
import gis_api

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
PDFS = ROOT / "pdfs"
# by right, special use permit, development plan approval (PDs only), accessory, temporary
PERMISSIONS = {"P", "S", "D", "A", "T"}
GARBLED_CHARACTERS = "~=^"
GARBLED_THRESHOLD = 8
# An acreage whose decimal point was lost, such as "4 5 611 acres" or "21 8 acres"
SPLIT_ACREAGE = re.compile(r"\d[ \t]*\n?[ \t]*\d[\d \t\n]*[ \t\n]acres?\b", re.IGNORECASE)
MIN_QUOTE_LENGTH = 12
QUOTE_MATCH_RATIO = 0.85
HISTORY_ALIKE_RATIO = 0.8


def read_text(path):
    """Always UTF-8; Windows would otherwise use its code page and garble section signs and quotes."""
    return path.read_text(encoding="utf-8")


def write_text(path, text):
    """UTF-8 with LF line endings on every platform."""
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)


def read_json(path):
    return json.loads(read_text(path))


INSTALL_HINT = ("install poppler (macOS: brew install poppler tesseract; "
                "Windows: scoop install poppler tesseract, or choco install poppler tesseract) and reopen the terminal")


REQUIRED_TOOLS = ("pdftotext", "pdftoppm", "tesseract")


def require(tool):
    """Fail with an install hint instead of a stack trace when a command-line tool is missing."""
    if not shutil.which(tool):
        sys.exit(f"Missing command-line tool: {tool}. {INSTALL_HINT}.")


def run(*command):
    require(command[0])
    result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    return result.stdout


def page_count(pdf):
    """Number of pages. pdfinfo when present, else the form feeds in pdftotext's output (Xpdf has no pdfinfo)."""
    if shutil.which("pdfinfo"):
        return int(re.search(r"Pages:\s+(\d+)", run("pdfinfo", str(pdf)))[1])
    return run("pdftotext", "-enc", "UTF-8", "-layout", str(pdf), "-").count("\f")


def file_slug(pd_id):
    """'PD 461' -> 'PD-461'"""
    return pd_id.replace("?", "").replace(" ", "-")


def pd_file_name(pd_id, name):
    """'PD 461' + 'Midway Meadows' -> PD-461-Midway-Meadows.json; a PD with no name uses just the id"""
    label = re.sub(r"[^A-Za-z0-9]+", "-", name or "").strip("-")
    slug = file_slug(pd_id)
    return f"{slug}-{label}.json" if label else f"{slug}.json"


def has_split_acreage(text):
    return bool(SPLIT_ACREAGE.search(text)) and not re.search(r"\d\.\d+\s+acres?\b", text, re.IGNORECASE)


def page_image(pdf, number, folder):
    """300 dpi image of one page, kept next to its text: the resolution the skill requires to read digits by eye."""
    image = folder / f"p{number:03d}.png"
    if not image.exists():
        run("pdftoppm", "-r", "300", "-gray", "-png", "-singlefile", "-f", str(number), "-l", str(number),
            str(pdf), str(image.with_suffix("")))
    return image


def page_texts(pdf):
    """Text of each page, cached in pdfs/<pd>/<ordinance>/pNNN.txt. Pages with no text layer, or a garbled one,
    are OCR'd.
    A text layer with an acreage that lost its decimal point counts as poor too.
    Returns (texts, list of OCR'd page numbers, text folder)."""
    folder = pdf.with_suffix("")
    folder.mkdir(exist_ok=True)
    page_total = page_count(pdf)
    texts, ocr_pages = [], []
    for number in range(1, page_total + 1):
        text_file = folder / f"p{number:03d}.txt"
        if text_file.exists() and not read_text(text_file).startswith("[OCR]") and has_split_acreage(read_text(text_file)):
            text_file.unlink()
        if not text_file.exists():
            text = run("pdftotext", "-enc", "UTF-8", "-layout", "-f", str(number), "-l", str(number), str(pdf), "-")
            garbled = sum(text.count(character) for character in GARBLED_CHARACTERS) >= GARBLED_THRESHOLD
            if len(text.strip()) < 40 or garbled or has_split_acreage(text):  # scanned page, or a poor text layer
                text = "[OCR]\n" + run("tesseract", str(page_image(pdf, number, folder)), "-")
            write_text(text_file, text)
        text = read_text(text_file)
        texts.append(text)
        if text.startswith("[OCR]"):
            ocr_pages.append(number)
    return texts, ocr_pages, folder


NUMBER = re.compile(r"\d(?:[\d,.]*\d)?")
CHECK_DPIS = ("200", "300")  # tesseract reads some damaged digits differently at different resolutions


def ocr_page(pdf, number, dpi, folder):
    image = folder / f"n{number:03d}"
    run("pdftoppm", "-r", dpi, "-gray", "-png", "-singlefile", "-f", str(number), "-l", str(number), str(pdf), str(image))
    text = run("tesseract", f"{image}.png", "-")
    Path(f"{image}.png").unlink(missing_ok=True)
    return text


def number_readings(text):
    flat = " ".join(text.split())
    return {m.group(): flat[max(0, m.start() - 30): m.end() + 10] for m in NUMBER.finditer(flat)
            if not (len(m.group()) < 3 and re.match(r"\.\s+[A-Za-z0-9]", flat[m.end(): m.end() + 3]))}  # skip list markers


def flag_numbers(pdf, texts, folder):
    """Numbers the text layer and two OCR runs do not all read the same way, written to numbers.txt."""
    report = folder / "numbers.txt"
    if not report.exists():
        lines = []
        for number, layer in enumerate(texts, 1):
            sources = {"text": number_readings(layer)}
            sources.update({dpi: number_readings(ocr_page(pdf, number, dpi, folder)) for dpi in CHECK_DPIS})
            for token in sorted({t for found in sources.values() for t in found}):
                if sum(token in found for found in sources.values()) < len(sources):
                    seen = [name for name, found in sources.items() if token in found]
                    context = next(found[token] for found in sources.values() if token in found)
                    lines.append(f"p{number:03d}  {token}  read by {'+'.join(seen)} only  ...{context}")
        write_text(report, "\n".join(lines) + "\n" if lines else "none\n")
    return len(read_text(report).splitlines()) if read_text(report) != "none\n" else 0


MAP_TOLERANCE = 0.00005  # degrees (~5 m): a point on or just outside the polygon edge still counts


def polygons_of(geometry):
    return geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]


def segment_distance(point, start, end):
    (x, y), (x1, y1), (x2, y2) = point, start, end
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy
    t = 0 if not length else max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / length))
    return ((x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2) ** 0.5


def point_in_polygon(point, rings):
    """Even-odd test over all rings (holes included), or within MAP_TOLERANCE of an edge."""
    x, y = point
    inside = False
    for ring in rings:
        for start, end in zip(ring, ring[1:]):
            if segment_distance(point, start, end) <= MAP_TOLERANCE:
                return True
            if (start[1] > y) != (end[1] > y) and x < (end[0] - start[0]) * (y - start[1]) / (end[1] - start[1]) + start[0]:
                inside = not inside
    return inside


def ordinances_on_map(pd_id, ordinances):
    """Ordinances the town map places inside the PD's polygon that the PD's chain lacks.

    The chain in the zoning layer is often incomplete, and an ordinance's point on the map is the only link to the land.
    A point has no area, so this tests whether each point lies inside the polygon.
    """
    geojson = read_json(DATA / "zones.geojson")
    shapes = [polygons_of(f["geometry"]) for f in geojson["features"] if f["properties"]["zone"] == pd_id]
    in_chain = {o["id"] for o in ordinances}
    found = []
    for feature in gis_api.ordinances(geometry=True, geojson=True):
        geometry, row = feature["geometry"], feature["properties"]
        if not geometry or geometry["type"] != "Point" or row["ORD_ID"].strip() in in_chain:
            continue
        if any(point_in_polygon(geometry["coordinates"], rings) for polygons in shapes for rings in polygons):
            found.append(row)
    return found


def id_forms(ordinance_id):
    """Spellings a town-map description may use for an ordinance: '080-626' -> 080-626, 80-626, O80-626 and 626.
    The bare number is only for numbers of three or more digits that don't start with 0 (old ordinances are cited
    by it, 'ORD 626'); '018' alone would match too much."""
    m = re.fullmatch(r"O?0?(\d{2})-(\d+)(?:-\d+)?", ordinance_id.strip(), re.IGNORECASE)
    if not m:
        return {ordinance_id.strip()}
    year, number = m.groups()
    forms = {f"0{year}-{number}", f"{year}-{number}", f"O{year}-{number}"}
    if len(number) >= 3 and not number.startswith("0"):
        forms.add(number)
    return forms


def ordinances_naming_pd(pd_id, main_id, skip_ids):
    """Town-map ordinances whose description cites this PD's ordinance, other than skip_ids. They are not inside
    the PD's polygon when they took land out of the PD (006-026-1 rezoned part of PDs 626 and 093-018 to Belt
    Line), so ordinances_on_map cannot find them."""
    forms = id_forms(main_id) | id_forms(pd_id.removeprefix("PD ").removesuffix("?"))
    cites = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + r")(?![\w-])",
                       re.IGNORECASE)
    rows = gis_api.ordinances(" OR ".join(f"DESCRIPTIO LIKE '%{f}%'" for f in sorted(forms)))
    found = {row["ORD_ID"].strip(): row for row in rows
             if row["ORD_ID"].strip() not in skip_ids and cites.search(row["DESCRIPTIO"] or "")}
    return sorted(found.values(), key=lambda row: row["DATE_"] or 0)


def download(url, pdf):
    """Save a town PDF and return the url that worked, or None. The town map's year folder is sometimes off by one,
    so a 404 is retried with the year one later and one earlier."""
    year = re.search(r"/Ordinances/(\d{4})/", url)
    neighbours = [url.replace(year[1], str(int(year[1]) + step)) for step in (1, -1)] if year else []
    for candidate in [url] + neighbours:
        request = urllib.request.Request(urllib.parse.quote(candidate, safe=":/,%"), headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                pdf.write_bytes(response.read())
            return candidate
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
    return None


def fetch(pd_id, pd):
    pd_file = DATA / "pd" / pd["file"]
    ordinances = read_json(pd_file)["ordinances"]
    folder = PDFS / file_slug(pd_id)
    folder.mkdir(parents=True, exist_ok=True)
    print(f"{pd_id}  {pd['acres']} acres  ({len(ordinances)} ordinances, oldest first; later ones amend earlier)")
    for ordinance in ordinances:
        pdf = folder / f"{ordinance['id']}.pdf"
        if not pdf.exists():
            if not ordinance.get("url"):
                print(f"  {ordinance['id']}: NO URL - add one in the PD file or find it on agendas.addisontx.gov")
                continue
            working_url = download(ordinance["url"], pdf)
            if not working_url:
                print(f"  {ordinance['id']}: NOT FOUND at {ordinance['url']} or in the neighbouring year folders")
                continue
            if working_url != ordinance["url"]:
                print(f"  {ordinance['id']}: the town link is dead; the PDF is at {working_url} - put that url in the PD file")
        texts, ocr_pages, text_folder = page_texts(pdf)
        for number in range(1, len(texts) + 1):
            page_image(pdf, number, text_folder)
        ocr_note = f"  OCR pages {ocr_pages}" if ocr_pages else ""
        flagged = flag_numbers(pdf, texts, text_folder)
        ocr_note += f"  {flagged} numbers to check (numbers.txt)" if flagged else ""
        print(f"  {ordinance['id']}  {ordinance['date']}  {len(texts)} pages{ocr_note}\n"
              f"     {ordinance['description'][:140]}\n"
              f"     text: {text_folder.relative_to(ROOT)}/pNNN.txt   pdf: {pdf.relative_to(ROOT)}")
    # The town map gives some PDs no code (mainOrdinance null). The oldest ordinance may be zoning the PD replaced
    number = re.sub(r"^\D+", "", pd_id)
    main_id = pd.get("mainOrdinance") or next(
        (o["id"] for o in ordinances if o["id"].endswith(number)), ordinances[0]["id"])
    names = {main_id, main_id.split("-")[-1].lstrip("0")}  # "078-459" and "459"
    names_this_pd = re.compile(r"\b(?:" + "|".join(re.escape(name) for name in names if len(name) >= 3) + r")\b")

    def show(row):
        ordinance_id, link = row["ORD_ID"].strip(), row["HYPERLINK"]
        print(f"  {ordinance_id}  {(row['DESCRIPTIO'] or '').strip()[:110]}  [{(row['ADDRESS'] or '').strip()}]  {link or 'no link'}")
        pdf = folder / f"{ordinance_id}.pdf"
        if link and not pdf.exists() and not download(link, pdf):
            print("     not downloadable: open the link by hand")
            return
        text = " ".join(run("pdftotext", "-layout", str(pdf), "-").split()) if pdf.exists() else ""
        section = re.search(r"SECTION\s*1\b.{0,300}", text, re.IGNORECASE)
        print(f"     Section 1: {section[0] if section else text[:300] or '(no text layer: open the PDF)'}")
        if names_this_pd.search(text):
            print(f"     NAMES THIS PD ({main_id}): read it, it may amend the PD")

    extra = ordinances_on_map(pd_id, ordinances)
    if extra:
        print("\nOrdinances the town map places inside this PD that are not in its chain (read them; some may be per-tenant permits):")
        for row in extra:
            show(row)
    skip = {o["id"] for o in ordinances} | {row["ORD_ID"].strip() for row in extra}
    named = ordinances_naming_pd(pd_id, main_id, skip)
    if named:
        print("\nOrdinances whose town-map description names this PD but that lie outside it (read them; one that took "
              "land out of the PD goes in its History):")
        for row in named:
            show(row)
    print(f"\nData file {pd_file.relative_to(ROOT)}: add the rules to it from the schema in the add-pd skill. Nothing under docs/data was changed.")


def normalize(text):
    text = re.sub(r"\bi(?=\d)", "1", text.lower())  # typewritten page text reads "10" as "i0"
    return re.sub(r"\s+", " ", re.sub(r"[^\w%.]+", " ", text)).strip()


def quote_on_page(quote, page_text):
    """True if the quote appears on the page, allowing small OCR differences."""
    quote, page_text = normalize(quote), normalize(page_text)
    if quote in page_text:
        return True
    match = difflib.SequenceMatcher(None, page_text, quote, autojunk=False).find_longest_match(
        0, len(page_text), 0, len(quote))
    start = match.a - match.b  # where the quote would begin on the page
    # Compare same-length stretches of page text near that spot, allowing a few dropped or extra characters
    ratio, offset = max((difflib.SequenceMatcher(None, page_text[max(0, s): max(0, s) + len(quote)], quote).ratio(), s)
                        for s in range(start - 5, start + 6))
    if ratio < QUOTE_MATCH_RATIO:
        return False
    # Letters may differ a little (OCR noise), but numbers must match exactly
    quote_numbers = re.findall(r"\d+", quote)
    nearby_numbers = re.findall(r"\d+", page_text[max(0, offset - 5): max(0, offset) + len(quote) + 5])
    return any(nearby_numbers[i: i + len(quote_numbers)] == quote_numbers for i in range(len(nearby_numbers) + 1))


def valid_value(value, split_allowed=True):
    """A dimension value: a number, "none", {min, max}, {options: [numbers]}, or (split) a dict of those by area or type."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)) or value == "none":
        return True
    if isinstance(value, dict) and set(value) == {"min", "max"}:
        return all(isinstance(value[k], (int, float)) for k in value)
    if isinstance(value, dict) and set(value) == {"options"}:
        return isinstance(value["options"], list) and all(isinstance(o, (int, float)) for o in value["options"])
    if isinstance(value, dict) and split_allowed and value:
        return all(valid_value(part, False) for part in value.values())
    return False


def check_changes_table(pd_data, base, ordinance_ids, pages_by_ordinance, errors, warnings):
    """`changesFromBase` is what the site shows under "Changes from base". It may be edited by hand, so a difference
    from what the PD's uses and dimensions give is only a warning; a missing or malformed table is an error."""
    expected = changes_from_base.changes_from_base(pd_data, base)
    table = pd_data.get("changesFromBase")
    if table is None:
        if expected is not None:
            errors.append(f"changesFromBase is missing: run python scripts/changes_from_base.py --write \"{pd_data['id']}\"")
        return
    if not pd_data.get("base"):
        errors.append("changesFromBase needs a base district: delete it")
        return

    def check_source(label, row):
        ordinance_id, page = row.get("ordinance"), row.get("page")
        if (ordinance_id is None) != (page is None):
            errors.append(f"{label}: give both ordinance and page, or neither")
        elif ordinance_id is not None:
            pages = pages_by_ordinance.get(ordinance_id)
            if ordinance_id not in ordinance_ids:
                errors.append(f"{label}: ordinance '{ordinance_id}' is not one of {ordinance_ids}")
            elif pages is not None and not (isinstance(page, int) and 1 <= page <= len(pages)):
                errors.append(f"{label}: page {page} is outside 1-{len(pages)}")

    def check_change(label, entry):
        if not isinstance(entry, dict) or not isinstance(entry.get("after"), str) or not isinstance(entry.get("before"), str):
            errors.append(f"{label}: needs text `before` and `after`")

    for i, row in enumerate(table.get("rows", [])):
        label = f"changesFromBase.rows[{i}] {row.get('item')!r}"
        if not row.get("item"):
            errors.append(f"{label}: needs an item")
        if ("permission" in row) == ("change" in row):
            errors.append(f"{label}: needs exactly one of `permission` (a use) or `change` (text)")
        elif "permission" in row:
            codes = PERMISSIONS | {"none", "P*"}
            if set(row["permission"]) != {"before", "after"} or row["permission"]["after"] not in codes \
                    or row["permission"]["before"] not in codes:
                errors.append(f"{label}: permission needs `before` and `after`, each one of {sorted(codes)}")
        else:
            check_change(label, row["change"])
        check_source(label, row)
    for t, split in enumerate(table.get("splitTables", [])):
        columns = split.get("columns", [])
        if not columns:
            errors.append(f"changesFromBase.splitTables[{t}]: needs columns")
        for i, row in enumerate(split.get("rows", [])):
            label = f"changesFromBase.splitTables[{t}].rows[{i}] {row.get('item')!r}"
            changes = row.get("changes", [])
            if len(changes) != len(columns):
                errors.append(f"{label}: needs one change per column ({len(columns)})")
            for change in changes:
                check_change(label, change)
            check_source(label, row)
    if table != expected:
        warnings.append("changesFromBase differs from what the uses and dimensions give (fine if you edited it by hand; "
                        "`python scripts/changes_from_base.py \"<id>\"` prints the generated one)")


NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen".split())}
NUMBER_WORDS.update({w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)})


def numbers_in(text):
    """Every number a quote states, as digits or as a word ("twenty-five", "four")."""
    found = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    words = re.findall(r"[a-z]+", text.lower())
    if "half" in words:
        found |= {n + 0.5 for n in found}
    for i, word in enumerate(words):
        if word in NUMBER_WORDS:
            found.add(float(NUMBER_WORDS[word]))
            if NUMBER_WORDS[word] >= 20 and i + 1 < len(words) and 0 < NUMBER_WORDS.get(words[i + 1], 0) < 10:
                found.add(float(NUMBER_WORDS[word] + NUMBER_WORDS[words[i + 1]]))
        if word == "hundred" and i and 0 < NUMBER_WORDS.get(words[i - 1], 0) < 10:
            found.add(100.0 * NUMBER_WORDS[words[i - 1]])
    return found


def number_leaves(value):
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [value]
    if isinstance(value, dict):
        return [n for part in value.values() for n in number_leaves(part)]
    if isinstance(value, list):
        return [n for part in value for n in number_leaves(part)]
    return []


def strings_in(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for part in value.values() for s in strings_in(part)]
    if isinstance(value, list):
        return [s for part in value for s in strings_in(part)]
    return []


def check_content(pd_data):
    """Warnings for text that compares against the wrong standard or does not back its value."""
    warnings = []

    def quote_lacks(label, entry, numbers):
        if numbers and entry.get("quote") and not any(float(n) in numbers_in(entry["quote"]) for n in numbers):
            shown = ", ".join(f"{n:g}" for n in numbers)
            warnings.append(f"{label}: the quote does not state {shown}, so it does not prove the value "
                            f"(fine for a calculated value whose note shows the math)")

    for field, dimension in pd_data.get("dimensions", {}).items():
        if isinstance(dimension, dict):
            quote_lacks(f"dimensions.{field}", dimension, number_leaves(dimension.get("value")))
    for i, row in enumerate(pd_data.get("parking", [])):
        rates = [n for rate in row.get("rates", []) for n in (rate.get("spaces"), rate.get("per")) if isinstance(n, (int, float))]
        shown = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", row.get("requirement", ""))]
        quote_lacks(f"parking[{i}]", row, rates + shown)

    # The page shows the current base, so a legacy district's standards are never the thing to compare with
    legacy = pd_data.get("legacyBase") or ""
    named = re.search(r"([^()]*)\(([^)]+)\)", legacy)
    terms = [(named[1].strip(), re.IGNORECASE), (named[2].strip(), 0)] if named else [(legacy.strip(), re.IGNORECASE)]
    where = {"changesFromBase": pd_data.get("changesFromBase"), "otherRequirements": pd_data.get("otherRequirements")}
    for field, dimension in pd_data.get("dimensions", {}).items():
        where[f"dimensions.{field}"] = [dimension.get("note"), dimension.get("partNotes")] if isinstance(dimension, dict) else None
    for place, value in where.items():
        for text in strings_in(value):
            for term, flags in terms:
                if term and re.search(rf"\b{re.escape(term)}\b", text, flags):
                    current = f"the current base ({pd_data['base']})" if pd_data.get("base") else "the current UDC"
                    warnings.append(f"{place}: mentions the legacy district {term!r}: {text[:70]!r}. Compare with {current}, "
                                    f"not the legacy one (History already shows the swap)")
                    break

    for i, item in enumerate(pd_data.get("otherRequirements", [])):
        for text in strings_in(item):
            if re.search(r"\bexhibit\b", text, re.IGNORECASE):
                warnings.append(f"otherRequirements[{i}] cites a plan or exhibit: keep it only if the ordinance requires "
                                f"it, not if it describes the plan or grants relief: {text[:70]!r}")

    history = list(pd_data.get("history", {}).items())
    for i, (first_id, first) in enumerate(history):
        for second_id, second in history[i + 1:]:
            if difflib.SequenceMatcher(None, first.lower(), second.lower()).ratio() >= HISTORY_ALIKE_RATIO:
                warnings.append(f"history: {first_id} and {second_id} read almost the same; say what changed between them")
    return warnings


def check(pd_id, pd):
    base = read_json(DATA / "base.json")
    pd_data = read_json(DATA / "pd" / pd["file"])
    use_names = {use["name"] for use in base["uses"]}
    ordinance_ids = [o["id"] for o in pd_data["ordinances"]]
    pages_by_ordinance = {}
    for ordinance_id in ordinance_ids:
        pdf = PDFS / file_slug(pd_id) / f"{ordinance_id}.pdf"
        if pdf.exists():
            pages_by_ordinance[ordinance_id] = page_texts(pdf)[0]
    errors, warnings = [], []
    flagged_numbers = set()  # (ordinance, page, number) that the text layer and OCR read differently
    for ordinance_id in pages_by_ordinance:
        report = PDFS / file_slug(pd_id) / ordinance_id / "numbers.txt"
        for line in read_text(report).splitlines() if report.exists() else []:
            match = re.match(r"p(\d+)\s+(\S+)\s+read by", line)
            if match:
                flagged_numbers.add((ordinance_id, int(match[1]), match[2]))

    def check_evidence(label, entry):
        """Every value needs an ordinance, a page in it, and a quote found on that page."""
        ordinance_id = entry.get("ordinance")
        if ordinance_id not in ordinance_ids:
            return errors.append(f"{label}: ordinance '{ordinance_id}' is not one of {ordinance_ids}")
        pages = pages_by_ordinance.get(ordinance_id)
        if pages is None:
            return errors.append(f"{label}: ordinance {ordinance_id} not downloaded (run fetch)")
        page = entry.get("page")
        if not isinstance(page, int) or not 1 <= page <= len(pages):
            return errors.append(f"{label}: page {page} is outside 1-{len(pages)}")
        quote = entry.get("quote", "")
        if len(normalize(quote)) < MIN_QUOTE_LENGTH:
            return errors.append(f"{label}: quote too short ({quote!r}); use at least {MIN_QUOTE_LENGTH} characters")
        if not quote_on_page(quote, pages[page - 1]):
            page_text, quote_text = normalize(pages[page - 1]), normalize(quote)
            match = difflib.SequenceMatcher(None, page_text, quote_text, autojunk=False).find_longest_match(
                0, len(page_text), 0, len(quote_text))
            nearest = page_text[max(0, match.a - match.b): match.a - match.b + len(quote_text) + 20]
            return errors.append(f"{label}: quote not found on {ordinance_id} p.{page}: {quote[:80]!r}\n"
                                 f"       the page text nearest to it reads: {nearest!r}")
        for number in NUMBER.findall(quote):
            if (ordinance_id, page, number) in flagged_numbers:
                warnings.append(f"VERIFY {label}: {number} on {ordinance_id} p.{page} is read differently by the text layer "
                                f"and OCR; look at it with pd.py view")

    if pd_data.get("purpose"):
        errors.append("purpose: PDs have no purpose statement (only base districts do); remove the field")
    if pd_data.get("id") != pd_id:
        errors.append(f"id should be {pd_id!r}")
    if pd_data.get("base") is None:
        warnings.append("base is null: the site shows only this PD's own uses and dimensions")
        if "pdUsesOnly" in pd_data:
            warnings.append("pdUsesOnly: a PD with no base lists only its own uses already; remove the flag")
    elif pd_data["base"] not in base["districts"]:
        errors.append(f"base {pd_data['base']!r} is not a district in base.json")
    # An entry with a UDC `name` changes the base; one with only `text` is a use with no UDC match
    for i, use in enumerate(pd_data.get("uses", [])):
        label = f"uses[{i}] {use.get('name') or use.get('text', '')[:40]}"
        if use.get("name") and use["name"] not in use_names:
            errors.append(f"{label}: not a UDC use name (leave `name` out and give `text` instead)")
        if not use.get("name") and not use.get("text"):
            errors.append(f"{label}: needs a UDC `name` or its own `text`")
        allowed = PERMISSIONS | {"none"} if use.get("name") else PERMISSIONS
        if use.get("permission", "P") not in allowed:
            errors.append(f"{label}: permission must be one of {sorted(allowed)} (P is the default)")
        check_evidence(label, use)
    for i, row in enumerate(pd_data.get("parking", [])):
        if not row.get("use") or not row.get("requirement"):
            errors.append(f"parking[{i}]: needs use and requirement")
        for rate in row.get("rates", []):
            if not all(isinstance(rate.get(k), (int, float)) for k in ("spaces", "per")) or not rate.get("unit"):
                errors.append(f"parking[{i}]: each rate needs numbers spaces and per, and a unit")
                continue
            if rate["unit"].startswith("sq ft"):  # floor-area ratios read "X per 1,000 sq ft ..."
                per_thousand = f"{1000 * rate['spaces'] / rate['per']:.1f}".rstrip("0").rstrip(".")
                if f"{per_thousand} per 1,000 sq ft" not in row.get("requirement", ""):
                    errors.append(f"parking[{i}]: requirement must say '{per_thousand} per 1,000 sq ft ...' "
                                  f"for the rate 1 per {rate['per']}: {row.get('requirement')!r}")
        check_evidence(f"parking[{i}]", row)
    for field, dimension in pd_data.get("dimensions", {}).items():
        if field not in base["dimensionFields"]:
            errors.append(f"dimensions.{field}: unknown field (allowed: {', '.join(base['dimensionFields'])})")
        if not isinstance(dimension, dict) or "value" not in dimension:
            errors.append(f"dimensions.{field}: must be {{value, ordinance, page, quote}}")
            continue
        if not valid_value(dimension["value"]):
            errors.append(f"dimensions.{field}: value must be a number, \"none\", {{min, max}}, {{options: [...]}}, or those split by type")
        check_evidence(f"dimensions.{field}", dimension)
        base_dimensions = base["districts"].get(pd_data.get("base"), {}).get("dimensions", {})
        if field in base_dimensions and base_dimensions[field]["value"] == dimension["value"]:
            errors.append(f"dimensions.{field}: same as the {pd_data['base']} base ({dimension['value']!r}), so it is not a change: remove it")

    check_changes_table(pd_data, base, ordinance_ids, pages_by_ordinance, errors, warnings)
    warnings.extend(check_content(pd_data))

    if "mustFollowPlan" in pd_data and not isinstance(pd_data["mustFollowPlan"], bool):
        errors.append("mustFollowPlan must be true or false")

    if "customTitle" in pd_data and not (isinstance(pd_data["customTitle"], str) and pd_data["customTitle"].strip()):
        errors.append("customTitle must be a non-empty string")

    for warning in warnings:
        print("WARN  ", warning)
    for error in errors:
        print("ERROR ", error)
    notes = dict(pd_data.get("sectionNotes", {}))
    for field, dimension in pd_data.get("dimensions", {}).items():
        if dimension.get("note"):
            notes[field] = dimension["note"]
        for part, text in dimension.get("partNotes", {}).items():
            notes[f"{field} ({part})"] = text
    for key, text in notes.items():
        print("REVIEW", key, "-", text)
    if errors:
        sys.exit(1)
    families = {"residential", "mixed", "commercial", "industrial", "airport", "planned"}
    if pd_data.get("family") not in families | {None}:
        print(f"ERROR family must be one of {sorted(families)}")
        sys.exit(1)
    for key, value in zone_updates(pd, pd_data).items():
        print(f"UPDATE zones.json entry for {pd_id}: set {key} to {value!r} (now {pd.get(key)!r})")
    print(f"OK - {pd_id} has no errors. Nothing under docs/data was changed; `apply` makes the updates above.")


def zone_updates(pd, pd_data):
    """The zones.json fields that change now that the PD's file is filled in."""
    wanted = {"done": True, "name": pd_data.get("name", ""), "base": pd_data.get("base")}
    if pd_data.get("family"):
        wanted["family"] = pd_data["family"]
    if pd_data.get("name"):
        wanted["file"] = pd_file_name(pd_data["id"], pd_data["name"])
    return {key: value for key, value in wanted.items() if pd.get(key) != value}


def apply(pd_id, pd, zones):
    """Do what `check` lists: update the zones.json entry, rename the PD's file to match its name, add its popup,
    set the footer date and format. Running /add-pd is the user's permission for exactly these edits."""
    check(pd_id, pd)  # stops on any error
    updates = zone_updates(pd, read_json(DATA / "pd" / pd["file"]))
    if "file" in updates:
        (DATA / "pd" / pd["file"]).rename(DATA / "pd" / updates["file"])
    pd.update(updates)
    write_text(DATA / "zones.json", json.dumps(zones, indent=2, ensure_ascii=False) + "\n")
    index = ROOT / "docs" / "index.html"
    write_text(index, re.sub(r"Data as of \d{4}-\d{2}-\d{2}", f"Data as of {datetime.date.today()}", read_text(index)))
    subprocess.run([sys.executable, str(ROOT / "scripts" / "build_popups.py")], check=True)
    npm = shutil.which("npm")
    if npm:
        subprocess.run([npm, "run", "format"], cwd=ROOT, check=True, capture_output=True)
    print(f"Applied: {updates or 'zones.json already up to date'}. Popup added, footer date set"
          f"{'' if npm else '; npm not found, run `npm run format` yourself'}.")


def view(pd_id, ordinance_id, page, numbers):
    """Print the path of the page's 300 dpi image and of a crop around each place where OCR finds one of the numbers."""
    pdf = PDFS / file_slug(pd_id) / f"{ordinance_id}.pdf"
    folder = pdf.with_suffix("")
    image = page_image(pdf, page, folder)
    print(image)
    words = [row.split("\t") for row in run("tesseract", str(image), "-", "tsv").splitlines()[1:]]
    for number in numbers:
        hits = [w for w in words if len(w) == 12 and number in w[11]]
        for count, word in enumerate(hits, 1):
            left, top = int(word[6]), int(word[7])
            crop = folder / f"p{page:03d}-{number}-{count}.png"
            run("pdftoppm", "-r", "300", "-gray", "-png", "-singlefile", "-f", str(page), "-l", str(page),
                "-x", str(max(0, left - 500)), "-y", str(max(0, top - 100)), "-W", "1100", "-H", "250",
                str(pdf), str(crop.with_suffix("")))
            print(f"{number}: {crop}")
        if not hits:
            print(f"{number}: OCR does not find it on this page; read the full image")


def main():
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to a legacy code page
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    command, pd_id, *view_arguments = sys.argv[1:]
    if not ((command in ("fetch", "check", "apply") and not view_arguments) or (command == "view" and len(view_arguments) >= 3)):
        sys.exit(__doc__)
    for tool in REQUIRED_TOOLS:  # checked first: a missing tool would otherwise fail partway through
        require(tool)
    zones = read_json(DATA / "zones.json")
    pd = zones.get(pd_id)
    if not pd or pd["kind"] != "pd":
        number = pd_id.replace("PD", "").strip()
        close = [zone_id for zone_id, zone in zones.items() if zone["kind"] == "pd" and number in zone_id]
        sys.exit(f"{pd_id!r} is not a PD in zones.json. Close matches: {close or 'none'}")
    if command == "fetch":
        fetch(pd_id, pd)
    elif command == "view":
        ordinance_id, page, *numbers = view_arguments
        view(pd_id, ordinance_id, int(page), numbers)
    elif command == "apply":
        apply(pd_id, pd, zones)
    else:
        check(pd_id, pd)


if __name__ == "__main__":
    main()
