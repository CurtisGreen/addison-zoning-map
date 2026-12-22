"""Find Addison's zoning ordinances on Municode MuniDocs for a range of years. Runs without an LLM.

  python scripts/municode.py export-js        print the browser snippet that exports the ordinance list
  python scripts/municode.py years            years in the exported list, with ordinance counts
  python scripts/municode.py sync 1985-1990   download, sort and record every ordinance in those years
  python scripts/municode.py sync 2019 2024   single years work too
  python scripts/municode.py status           counts per year from municode/ordinances.json

Step 1, in a browser, once and again whenever Municode adds ordinances: open any page under
https://library.municode.com/tx/addison/munidocs/ , open the developer console (F12), paste the output
of `export-js` and press Enter. It saves municode-index.json to your Downloads folder (about a minute).
The list has to come from a browser: Municode's list API answers scripts with a Cloudflare bot check.

Step 2, `sync`: for each ordinance in the years asked for, skips it if it is already in the file of a
finished PD (`done` in zones.json), already downloaded under pdfs/, or already in municode/ordinances.json.
Otherwise downloads it, reads page 1 (OCR when scanned) and checks the caption. A zoning ordinance goes to
pdfs/municode/<year>/<id>.pdf. A special use permit that changes no zoning, and any other ordinance, is
deleted and recorded ("special use permit" or "not zoning") so later runs skip it; an SUP that also rezones
or amends a PD is zoning. A page 1 whose text layer is garbled or lacks the title is read again with OCR, also
when an earlier run recorded it; "unreadable" means OCR failed too, and the PDF is kept for a person to check.
When the rule here changes, the next run re-sorts saved captions: it deletes PDFs that no longer count and
downloads again any that now do.

municode/ordinances.json lists every ordinance seen, with its status, local path, Municode URL and
caption. The add-pd-batch skill reads it. Needs pdftotext, pdftoppm and tesseract (see pd.py).
"""
import argparse
import datetime
import json
import re
import shutil
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pd import GARBLED_CHARACTERS, GARBLED_THRESHOLD, REQUIRED_TOOLS, require, run, write_text

ROOT = Path(__file__).resolve().parent.parent
MUNICODE = ROOT / "municode"
INDEX = MUNICODE / "index.json"
MANIFEST = MUNICODE / "ordinances.json"
PDFS = ROOT / "pdfs"
DEST = PDFS / "municode"
INCOMING = DEST / "_incoming"
DOWNLOADS = Path.home() / "Downloads"

PRODUCT_ID = "31101"
DOWNLOAD_URL = "https://mcclibraryfunctions.azurewebsites.us/api/munidocDownload/" + PRODUCT_ID + "/{node}/pdf"
WORKERS = 4
SAVE_EVERY = 10

# Statuses that end an ordinance's processing; "failed" and missing files are retried on the next run
FINAL = {"zoning", "not zoning", "special use permit", "missing", "processed", "unreadable", "skipped"}
CAPTION_KEPT = 2000  # enough of the caption to re-check it when the zoning rule changes

EXPORT_JS = r"""(async () => {
  if (location.hostname !== 'library.municode.com') return console.error('Open a library.municode.com page first');
  const get = id => fetch(`/api/munidocsToc/children?nodeId=${id}&productId=31101`,
    {headers: {'X-CSRF': '1', Accept: 'application/json'}})
    .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status} for ${id}`); return r.json(); });
  const entries = [];
  async function walk(id, year, path) {
    for (const d of await get(id)) {
      if (d.Data.IsFolder) await walk(d.Id, year, path.concat(d.Heading));
      else entries.push({year: Number(year), folder: path.join('/'), heading: d.Heading, node: d.Id});
    }
    await new Promise(r => setTimeout(r, 150));
  }
  for (const y of await get('ordinances')) { await walk(y.Id, y.Heading, []); console.log('Municode export:', y.Heading); }
  const blob = new Blob([JSON.stringify({exported: new Date().toISOString(), productId: '31101', entries})],
    {type: 'application/json'});
  const a = Object.assign(document.createElement('a'), {href: URL.createObjectURL(blob), download: 'municode-index.json'});
  document.body.append(a); a.click(); a.remove();
  console.log(`Municode export: saved ${entries.length} ordinances to municode-index.json`);
})();"""

# Caption wording, allowing OCR misreads such as Z0NING and SPECTAL USE. An SUP caption also says
# "amending the comprehensive zoning ordinance", and "development plan" can be the SUP's own plan, so only
# CHANGE wording makes an SUP ordinance count as zoning (O19-28 amends a PD and grants an SUP). A text layer can
# lose DEVELOPMENT alone (O11-018: "AMENDING PLANNED ORDINANCE")
ZONING_CHANGE = re.compile(
    r"PLANN[E3]D\W*(?:D[E3]V[E3]L[O0]P|[O0]RD)|\bP\.?\s?D\.?\b|R[E3]Z[O0]N|CHANG\w*\s+(?:OF\s+|IN\s+)?(?:THE\s+)?Z[O0]N"
    r"|ZONES\s+AS|Z[O0]N[IL1]NG\s+DISTRICT\s+CLASSIFICATION|UNIFIED\s+DEVELOPMENT\s+CODE",
    re.I,
)
SUP = re.compile(r"SP[E3]C[IT1L!]{1,2}A[IL1]?\.?\s*US[E3]|US[E3]\s*P[E3]RM[I1T]T", re.I)
# Any other zoning ordinance (text amendments, a rezoning whose change wording OCR lost). A bare "zoning"
# also appears in penalty and fee ordinances, so it needs ORDINANCE, MAP, DISTRICT, REGULATIONS or CODE after
# it. MPREHE catches COMPREHENSIVE (ZONING ORDINANCE) when OCR loses ZONING, but not the Comprehensive Code
# or the Comprehensive Plan (O23-25, a budget amendment, funds plan updates)
ZONING = re.compile(
    r"Z[O0Q]N[IL1|T!]NG\W{0,3}(?:[O0]RD|MAP|D[I1]STR|R[E3]GUL|C[O0]D)"
    r"|MPR[E3]H[E3]\w*\b(?!\W{0,3}(?:C[O0]D[E3]|PLAN))",
    re.I,
)
KEEP = {"zoning", "unreadable"}
DROP = {"not zoning", "special use permit", "missing"}
OCR_DPIS = ("300", "200", "150", "100")  # dot-matrix scans read better at low resolution, clean ones at high
LAST_RESORT_DPIS = ("90", "80", "70")  # only the faintest dot-matrix pages need these (086-075)
# The title's opening words. Lowercase "an ordinance" is body text, such as "an ordinance authorizing such uses"
TITLE = re.compile(r"\bA[Nn]\s*(?:[O0]RD[I1L]NANC[E3]|[Oo]rdinance)|[O0]RD[I1L]NANC[E3]\s*[O0]F\s*TH[E3]\b")
ODD_CHARACTER = re.compile(r"[^A-Za-z0-9/&.,'()\u2019-]")
GARBLED_SHARE = 0.025  # clean captions stay below it (a district such as "C- 1" counts as one bad word)
# A readable page 1 names the ordinance or the town; garbage OCR (a rotated or faint scan) does not
READABLE = re.compile(r"[O0]RD[I1L]NANC[E3]|ADD[I1L]S[O0]N", re.I)
PLACEHOLDER = re.compile(r"\bIS\s+MISSING\b", re.I)
CAPTION_END = re.compile(r"WHEREAS|BE\s+IT\s+(?:HEREBY\s+)?ORDAINED|NOW,?\s+THEREFORE", re.I)
MIN_LETTERS = 40


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


# --- Ordinance ids ----------------------------------------------------------------------------

def ordinance_key(ordinance_id):
    """(two-digit year, number), so 'O24-022', '024-022', '24-22' and '1956-10' compare. None for other shapes."""
    m = re.fullmatch(r"[A-Z]?(\d{2,4})-(\d{1,4})", ordinance_id.strip(), re.I)
    return (int(m.group(1)) % 100, int(m.group(2))) if m else None


def parse_heading(heading, folder_year):
    """Ordinance id and year from a MuniDocs heading. Municode uses many forms:
    '1953-5', 'Ordinance 1956-10', '517 - 1979', 'R240 - 1976', '464 - 1979 (index)', '085-001 - 1985.tif',
    'Ordinance O92-001', 'Ordinance 012-001', 'Ordinance O16-01', 'Ordinance O06-057(P)',
    'Ordinance O25-002 (E) - May 2025 General Election Order'. Returns (id, year, title); id None for an index
    document such as 'INDEX 086-019 THRU 086-037 - 1986'."""
    text = re.sub(r"\.tif\b", "", heading.strip(), flags=re.I)
    if re.match(r"INDEX\b", text, re.I):
        return None, folder_year, text
    text = re.sub(r"^Ordinance\s+", "", text, flags=re.I)
    if m := re.match(r"(?P<year>19\d\d|20\d\d)-(?P<n>\d+)\b(?P<rest>.*)", text):
        year = int(m["year"])
        return f"{year}-{int(m['n'])}", year, m["rest"]
    if m := re.match(r"(?P<id>O?\d{2,3}-\d{1,3})\b(?:\s*-\s*(?P<year>(?:19|20)\d\d)\b)?(?P<rest>.*)", text, re.I):
        ordinance_id = m["id"].upper()
        two_digit = ordinance_key(ordinance_id)[0]
        year = int(m["year"]) if m["year"] else (2000 if two_digit < 50 else 1900) + two_digit
        return ordinance_id, year, m["rest"]
    if m := re.match(r"(?P<r>R?)(?P<n>\d{1,4})\s*-\s*(?P<year>(?:19|20)\d\d)\b(?P<rest>.*)", text, re.I):
        year = int(m["year"])
        prefix = "R" if m["r"] else ""
        return f"{year % 100:03d}-{prefix}{int(m['n']):03d}", year, m["rest"]
    return None, folder_year, text


def title_of(rest):
    """' - TOD Phase I Rezoning - 1910-Z' -> 'TOD Phase I Rezoning - 1910-Z'"""
    return re.sub(r"^\s*[-–:]?\s*", "", rest).strip()


# --- Files ------------------------------------------------------------------------------------

def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def latest_index():
    """The newest of municode/index.json and Downloads/municode-index*.json; a newer download is copied in."""
    downloads = sorted(DOWNLOADS.glob("municode-index*.json"), key=lambda p: p.stat().st_mtime)
    if downloads and (not INDEX.exists() or downloads[-1].stat().st_mtime > INDEX.stat().st_mtime):
        data = json.loads(downloads[-1].read_text(encoding="utf-8"))
        if not data.get("entries"):
            sys.exit(f"{downloads[-1]}: no entries; export again")
        MUNICODE.mkdir(exist_ok=True)
        write_text(INDEX, json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        print(f"Using the new export {downloads[-1].name} ({len(data['entries'])} ordinances)")
    if not INDEX.exists():
        sys.exit("No ordinance list yet. Run `python scripts/municode.py export-js` and follow step 1 in its help.")
    return read_json(INDEX, {})


def keys_in_finished_pds():
    """Ordinances whose every PD is `done`. An unfinished PD's file lists its ordinances before anyone reads them."""
    data = ROOT / "docs" / "data"
    zones = read_json(data / "zones.json", {})
    finished, unfinished = set(), set()
    for path in (data / "pd").glob("*.json"):
        pd = read_json(path, {})
        keys = finished if zones.get(pd["id"], {}).get("done") else unfinished
        keys.update(key for o in pd.get("ordinances", []) if (key := ordinance_key(o["id"])))
    return finished - unfinished


def local_pdfs():
    """Ordinance key -> a PDF already under pdfs/ (pd.py names them by ordinance id), outside pdfs/municode."""
    found = {}
    for path in PDFS.rglob("*.pdf"):
        if DEST in path.parents:
            continue
        if key := ordinance_key(path.stem):
            found.setdefault(key, path)
    return found


def relative(path):
    return path.relative_to(ROOT).as_posix() if path else None


# --- Page 1 -----------------------------------------------------------------------------------

def ocr_page_one(pdf, dpi):
    image = pdf.with_name(f"{pdf.stem}-p1-{dpi}")
    run("pdftoppm", "-r", dpi, "-gray", "-png", "-singlefile", "-f", "1", "-l", "1", str(pdf), str(image))
    png = image.with_suffix(".png")
    text = run("tesseract", str(png), "-") if png.exists() else ""
    png.unlink(missing_ok=True)
    return text


def shaky(caption):
    """True when a text-layer caption cannot be trusted: no title before the body text starts, or too many garbled
    words. The scans' own text layers often lose the title, or the words that name a PD, and still read as text."""
    title, body = TITLE.search(caption), CAPTION_END.search(caption)
    if not title or (body and body.start() < title.start()):
        return True
    words = [w for w in (w.strip(".,;:()'\"$\u201c\u201d\u2019-") for w in caption.split())
             if w and not re.fullmatch(r"[\d.,/-]+", w)]
    bad = [w for w in words if (len(w) == 1 and w not in "AaIi&") or ODD_CHARACTER.search(w)]
    return len(bad) > GARBLED_SHARE * len(words)


def needs_ocr(entry):
    """True for an entry recorded as unreadable, or from a text layer that `shaky` rejects: read it again."""
    if entry.get("status") == "unreadable":
        return True
    caption = entry.get("caption")
    return bool(caption and entry.get("read") in ("text", "saved text")
                and not ZONING_CHANGE.search(caption) and shaky(caption))


def read_page_one(pdf):
    """(status, caption, method). A clean text layer decides alone. A missing, garbled or shaky layer gets
    OCR at several resolutions, stopping early only at zoning change wording, since an SUP's own wording can
    hide in one reading and show in another. The captions of every reading are kept for later re-checks, the
    text layer's last, so that cutting them to CAPTION_KEPT drops the worst one."""
    text = run("pdftotext", "-enc", "UTF-8", "-layout", "-f", "1", "-l", "1", str(pdf), "-")
    letters = len(re.findall(r"[A-Za-z]", text))
    garbled = sum(text.count(c) for c in GARBLED_CHARACTERS) >= GARBLED_THRESHOLD
    text_captions, captions = [], []
    if letters >= MIN_LETTERS:
        caption = caption_of(text)
        status = classify(caption)
        # Judge the caption, not the page: some scans carry a text layer that is garbage only in the caption
        # area while the body below reads cleanly (O11-020, O11-030)
        if ZONING_CHANGE.search(caption) or not (garbled or status == "unreadable" or shaky(caption)):
            return status, caption, "text"
        text_captions.append(caption)
    for dpi in OCR_DPIS:
        captions.append(caption_of(ocr_page_one(pdf, dpi)))
        if ZONING_CHANGE.search(captions[-1]):
            return "zoning", " | ".join(captions[::-1] + text_captions), f"ocr {dpi} dpi"
    joined = " | ".join(captions + text_captions)
    if classify(joined) == "unreadable":
        captions += [caption_of(ocr_page_one(pdf, dpi)) for dpi in LAST_RESORT_DPIS]
        joined = " | ".join(captions[::-1] + text_captions)
    return classify(joined), joined, "ocr"


def classify(caption):
    """'zoning', 'special use permit' (an SUP that changes no zoning), 'not zoning', 'missing' (Municode's
    placeholder page) or 'unreadable' (kept for a person). Works on one caption or several readings joined."""
    if PLACEHOLDER.search(caption) and len(caption) < 200:
        return "missing"
    if ZONING_CHANGE.search(caption):
        return "zoning"
    if SUP.search(caption):
        return "special use permit"
    if ZONING.search(caption):
        return "zoning"
    if len(re.findall(r"[A-Za-z]", caption)) < MIN_LETTERS or not READABLE.search(caption):
        return "unreadable"
    return "not zoning"


def caption_of(text):
    """The caption: from 'AN ORDINANCE' to the first WHEREAS / BE IT ORDAINED, or the whole page without one."""
    flat = " ".join(text.split())
    start = flat.upper().find("AN ORDINANCE")
    start = start if start >= 0 else 0
    end = CAPTION_END.search(flat, start)
    caption = flat[start:end.start()] if end and end.start() - start > MIN_LETTERS else flat[start:]
    return caption[:1500].strip()


# --- Sync -------------------------------------------------------------------------------------

def parse_years(values):
    years = set()
    for value in values:
        if m := re.fullmatch(r"(\d{4})(?:-(\d{4}))?", value):
            low, high = int(m[1]), int(m[2] or m[1])
            years.update(range(min(low, high), max(low, high) + 1))
        else:
            sys.exit(f"Not a year or range: {value!r} (use 1985 or 1985-1990)")
    return years


def reread(entry, pdf):
    """Read page 1 of a PDF an earlier run kept, now with OCR, and delete it when it no longer counts. Only files
    this script put there are deleted, never a PD folder's."""
    log(f"  {entry['id']}: reading {relative(pdf)} again")
    try:
        status, caption, method = read_page_one(pdf)
    except Exception as error:  # one odd PDF must not stop the run
        return {**entry, "status": "failed", "path": relative(pdf), "error": f"could not read page 1: {error}"}
    kept = pdf
    if status in DROP and DEST in pdf.parents:
        pdf.unlink()
        kept = None
    return {**entry, "status": status, "path": relative(kept),
            "checked": datetime.date.today().isoformat(), "read": method, "caption": caption[:CAPTION_KEPT]}


def process(entry):
    """Download one ordinance, read page 1 and file it. Returns the updated entry."""
    if kept := entry.pop("kept", None):
        return reread(entry, kept)
    INCOMING.mkdir(parents=True, exist_ok=True)
    temp = INCOMING / f"{entry['node']}.pdf"
    label = entry["id"]
    log(f"  {label}: downloading")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(entry["url"], timeout=180) as response:
            data = response.read()
    except OSError as error:
        log(f"  {label}: download failed after {time.monotonic() - started:.1f}s: {error}")
        return {**entry, "status": "failed", "error": str(error)}
    log(f"  {label}: downloaded {len(data) // 1024} KB in {time.monotonic() - started:.1f}s")
    if data[:4] != b"%PDF":
        return {**entry, "status": "failed", "error": f"not a PDF ({len(data)} bytes)"}
    temp.write_bytes(data)
    try:
        status, caption, method = read_page_one(temp)
    except Exception as error:  # one odd PDF must not stop the run
        temp.unlink(missing_ok=True)
        return {**entry, "status": "failed", "error": f"could not read page 1: {error}"}
    checked = {"checked": datetime.date.today().isoformat(), "read": method, "caption": caption[:CAPTION_KEPT]}
    if status in DROP:
        temp.unlink()
        return {**entry, **checked, "status": status, "path": None}
    dest = DEST / str(entry["year"]) / entry["file"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(temp), dest)
    return {**entry, **checked, "status": status, "path": relative(dest)}


def read_saved_page_one(pdf):
    """(status, caption, method) from the page 1 text pd.py fetch saved next to the PDF (<id>/p001.txt), or None
    when there is none or it cannot be read, so the caller reads the PDF itself."""
    saved = pdf.with_suffix("") / "p001.txt"
    if not saved.is_file():
        return None
    caption = caption_of(saved.read_text(encoding="utf-8").removeprefix("[OCR]"))
    status = classify(caption)
    if status == "unreadable" or shaky(caption):
        return None
    return status, caption, "saved text"


def classify_local(entry, path):
    """An ordinance already downloaded elsewhere under pdfs/ and not in a PD file: read it where it is."""
    log(f"  {entry['id']}: reading the copy already at {relative(path)}")
    status, caption, method = read_saved_page_one(path) or read_page_one(path)
    return {**entry, "status": status, "path": relative(path),
            "checked": datetime.date.today().isoformat(), "read": method, "caption": caption[:CAPTION_KEPT]}


def save(manifest):
    manifest["updated"] = datetime.date.today().isoformat()
    ordered = sorted(manifest["ordinances"].values(), key=lambda e: (e["year"], e["id"] or "", e["node"]))
    MUNICODE.mkdir(exist_ok=True)
    write_text(MANIFEST, json.dumps({"updated": manifest["updated"], "about": manifest["about"],
                                     "ordinances": ordered}, indent=1, ensure_ascii=False) + "\n")


def load_manifest():
    data = read_json(MANIFEST, {"ordinances": []})
    return {"about": ("Every Municode ordinance scripts/municode.py has seen. status: zoning (PDF at path), "
                      "not zoning (deleted, skipped from now on), special use permit (an SUP that changes "
                      "no zoning; deleted, skipped from now on), processed (already in a finished PD's file), "
                      "unreadable (page 1 could not be read; PDF kept at path for a person to check), "
                      "missing (Municode has only a placeholder page), skipped (an index, not an ordinance), "
                      "failed (retried next run). url is the Municode download link."),
            "ordinances": {e["node"]: e for e in data["ordinances"]}}


def sync(years, workers):
    log("Checking pdftotext, pdftoppm and tesseract")
    for tool in REQUIRED_TOOLS:
        require(tool)
    log("Loading the exported ordinance list")
    index = latest_index()
    available = {e["year"] for e in index["entries"]}
    missing = sorted(years - available)
    if missing:
        print(f"Not in the exported list: {missing}. Export again if Municode has added them.")
    manifest = load_manifest()
    log(f"{len(manifest['ordinances'])} ordinances already recorded; scanning PD files and pdfs/")
    in_pd = keys_in_finished_pds()
    local = local_pdfs()
    log(f"{len(in_pd)} ordinances in finished PDs, {len(local)} PDFs under pdfs/; sorting the list")

    todo, counts, used_files = [], {}, {}
    for raw in sorted((e for e in index["entries"] if e["year"] in years), key=lambda e: (e["year"], e["heading"])):
        ordinance_id, year, rest = parse_heading(raw["heading"], raw["year"])
        base = {"id": ordinance_id, "year": year, "heading": raw["heading"], "title": title_of(rest),
                "node": raw["node"], "url": DOWNLOAD_URL.format(node=raw["node"])}
        old = manifest["ordinances"].get(raw["node"], {})
        status = old.get("status")
        if status in KEEP | DROP and needs_ocr(old):
            counts["to read again with OCR"] = counts.get("to read again with OCR", 0) + 1
            if old.get("path") and (ROOT / old["path"]).is_file():
                todo.append({**base, "kept": ROOT / old["path"]})
                continue
            status = None  # its PDF was deleted: download it again
        elif status in KEEP | DROP and old.get("caption"):
            new = classify(old["caption"])  # the rule may have changed since this caption was read
            if new != status and not (new in KEEP and status in DROP):
                path = ROOT / old["path"] if old.get("path") else None
                if new in DROP and path and DEST in path.parents:
                    path.unlink(missing_ok=True)  # only files this script put there; never a PD folder's
                    path = None
                manifest["ordinances"][raw["node"]] = {**old, "status": new, "path": relative(path)}
                counts["re-sorted"] = counts.get("re-sorted", 0) + 1
                continue
            if new in KEEP and status in DROP:
                status = None  # deleted under an older rule that the current one disagrees with: download again
        key = ordinance_key(ordinance_id) if ordinance_id else None
        final = status in FINAL and not (status == "processed" and key not in in_pd)
        if status in KEEP and old.get("path") and not (ROOT / old["path"]).is_file():
            final = False  # the PDF was deleted by hand: download it again
        if final:
            counts["already recorded"] = counts.get("already recorded", 0) + 1
            continue
        if ordinance_id is None:
            manifest["ordinances"][raw["node"]] = {**base, "status": "skipped", "path": None}
            counts["index documents"] = counts.get("index documents", 0) + 1
            continue
        if key in in_pd:
            manifest["ordinances"][raw["node"]] = {**base, "status": "processed", "path": relative(local.get(key))}
            counts["in a finished PD"] = counts.get("in a finished PD", 0) + 1
            continue
        if key in local:
            manifest["ordinances"][raw["node"]] = classify_local(base, local[key])
            counts["already downloaded"] = counts.get("already downloaded", 0) + 1
            continue
        stem = re.sub(r"[^A-Za-z0-9-]+", "_", ordinance_id)
        number = used_files.get((year, stem), 0) + 1  # the same id twice, e.g. English and Spanish copies
        used_files[(year, stem)] = number
        todo.append({**base, "file": f"{stem}.pdf" if number == 1 else f"{stem}-{number}.pdf"})

    print(f"Years {', '.join(str(y) for y in sorted(years))}: {len(todo)} to download; skipped " +
          (", ".join(f"{n} {why}" for why, n in counts.items()) or "none"))
    save(manifest)
    if todo:
        log(f"Downloading and reading {len(todo)} with {workers} workers")
    done, lock = 0, threading.Lock()
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for future in as_completed(pool.submit(process, entry) for entry in todo):
                entry = future.result()
                entry.pop("file", None)
                with lock:
                    manifest["ordinances"][entry["node"]] = entry
                    done += 1
                    shown = entry.get("path") or entry.get("error") or ""
                    print(f"  {done:>4}/{len(todo)}  {entry['status']:<11} {entry['id']:<10} {shown}")
                    if done % SAVE_EVERY == 0:
                        save(manifest)
    except KeyboardInterrupt:
        print("Stopped; progress so far is saved. Run the same command to continue.")
    finally:
        save(manifest)
    tally = {}
    for e in manifest["ordinances"].values():
        if e["year"] in years:
            tally[e["status"]] = tally.get(e["status"], 0) + 1
    print("Now recorded for these years: " + ", ".join(f"{n} {s}" for s, n in sorted(tally.items())))
    print(f"List: {relative(MANIFEST)}   zoning PDFs: {relative(DEST)}/<year>/")
    return 1 if tally.get("failed") else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export-js", help="print the browser snippet that exports the ordinance list")
    sub.add_parser("years", help="years in the exported list, with ordinance counts")
    p_sync = sub.add_parser("sync", help="download, sort and record the ordinances of some years")
    p_sync.add_argument("years", nargs="+", help="years or ranges: 1985 or 1985-1990")
    p_sync.add_argument("--workers", type=int, default=WORKERS, help=f"downloads at once (default {WORKERS})")
    sub.add_parser("status", help="counts per year from municode/ordinances.json")
    args = parser.parse_args()

    if args.command == "export-js":
        print(EXPORT_JS)
        return 0
    if args.command == "years":
        index = latest_index()
        per_year = {}
        for e in index["entries"]:
            per_year[e["year"]] = per_year.get(e["year"], 0) + 1
        print(f"Exported {index.get('exported', '?')[:10]}: {len(index['entries'])} ordinances")
        for year in sorted(per_year):
            print(f"  {year}  {per_year[year]}")
        return 0
    if args.command == "status":
        per_year = {}
        for e in load_manifest()["ordinances"].values():
            per_year.setdefault(e["year"], {}).setdefault(e["status"], 0)
            per_year[e["year"]][e["status"]] += 1
        for year in sorted(per_year):
            print(f"  {year}  " + ", ".join(f"{n} {s}" for s, n in sorted(per_year[year].items())))
        return 0
    return sync(parse_years(args.years), args.workers)


if __name__ == "__main__":
    sys.exit(main())
