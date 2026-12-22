"""Check the UDC reference files in docs/data/udc against the UDC PDF.

  python scripts/check_udc_data.py                                  structure only
  python scripts/check_udc_data.py pdfs/udc-amendment/udc.pdf       also find every text on its cited page

Every file needs source, section, title and pages. Each row, rule and note text must appear on a
cited page of the PDF. It does not check which use a requirement belongs to, or the check marks in
the materials tables (they are not in the PDF text), so compare those with the page image by eye.
Needs pdftotext (poppler). Nothing is changed.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "docs" / "data"
UDC = DATA / "udc"
REQUIRED = ("source", "section", "title", "pages")


def normalize(text):
    text = text.lower().replace("§", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w%]+", " ", text)).strip()


def page_text(pdf, page, cache):
    if page not in cache:
        command = ["pdftotext", "-enc", "UTF-8", "-f", str(page), "-l", str(page), str(pdf), "-"]
        output = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace").stdout
        cache[page] = normalize(output)
    return cache[page]


SQ_FT_RATIO = re.compile(r"^(\d+(?:\.\d+)?) (?:spaces? )?per ([\d,]+) sq\. ft\.(?: [^;:]*)?$")


def per_thousand(requirement):
    """Spaces per 1,000 sq. ft. when the whole requirement is one square-foot ratio, else None."""
    if "plus" in requirement:
        return None
    match = SQ_FT_RATIO.match(requirement)
    if not match:
        return None
    return round(float(match.group(1)) / int(match.group(2).replace(",", "")) * 1000, 1)


def texts(data):
    """Yield (label, text, page or None) for every string the PDF text should contain."""
    for rule in data.get("rules", []):
        yield f"rule {rule.get('label')}", rule["text"], rule.get("page")
    for note in data.get("notes", []):
        yield "note", re.sub(r"^\[\d+\]\s*", "", note), None
    for index, row in enumerate(data.get("rows", [])):
        where = f"row {index}"
        if "material" in row:
            yield where, row["material"], None
        for key in ("use", "useCategory", "angle", "berths", "stackingSpaces", "unitType", "standard", "requirement"):
            if isinstance(row.get(key), str):
                for line in row[key].split("\n"):
                    yield f"{where} {key}", line, row.get("page")
        for value in row.get("cells", {}).values():
            if value.endswith("%"):
                yield f"{where} cell", value, None


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    pdf = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if pdf and not shutil.which("pdftotext"):
        sys.exit("Missing command-line tool: pdftotext (poppler). Install it to check text.")
    sources = json.loads((DATA / "base.json").read_text(encoding="utf-8"))["sources"]
    errors, checked, cache = [], 0, {}
    for path in sorted(UDC.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for field in REQUIRED:
            if field not in data:
                errors.append(f"{path.name}: missing {field}")
        if data.get("source") not in sources:
            errors.append(f"{path.name}: source {data.get('source')!r} is not in base.json sources")
        pages = data.get("pages", [])
        if not pages or not all(isinstance(page, int) and page > 0 for page in pages):
            errors.append(f"{path.name}: pages must be positive numbers")
            continue
        for index, row in enumerate(data.get("rows", [])):
            if isinstance(row.get("requirement"), str):
                expected = per_thousand(row["requirement"])
                if row.get("perThousandSqFt") != expected:
                    errors.append(f"{path.name}: row {index} ({row.get('use')}): perThousandSqFt is {row.get('perThousandSqFt')}, expected {expected}")
        if not pdf:
            continue
        for label, text, page in texts(data):
            if page is not None and page not in pages:
                errors.append(f"{path.name}: {label} cites page {page}, not in pages {pages}")
                continue
            wanted = normalize(text)
            if not wanted:
                continue
            checked += 1
            # pdftotext joins a word hyphenated at a line end, so ignore spaces
            found = any(wanted.replace(" ", "") in page_text(pdf, p, cache).replace(" ", "") for p in ([page] if page else pages))
            if not found:
                errors.append(f"{path.name}: {label}: not found on page(s) {[page] if page else pages}: {text[:80]}")
    for error in errors:
        print("ERROR", error)
    print(f"{len(list(UDC.glob('*.json')))} files, {checked} texts checked, {len(errors)} errors")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
