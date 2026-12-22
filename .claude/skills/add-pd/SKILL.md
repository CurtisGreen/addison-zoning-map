---
name: add-pd
description: Add one Addison Planned Development (PD) to the zoning site. Use when the user says "add PD 461", "/add-pd PD 93-018", "populate the next PD", or asks to fill in data for a PD. Downloads the PD's ordinances, reads them, fills in the PD file in docs/data/pd with an ordinance, page, and verbatim quote for every value, then runs the checker. Never commits.
---

# Add a Planned Development

**Before anything else, check the tools.** Required: `pdftotext`, `pdftoppm` (poppler) and `tesseract`. The scripts, and the Read tool's PDF page rendering that step 3 depends on, all need them. Run `pdftoppm -v` and `tesseract --version`; if either fails, stop and give the user the install command. Do not work around a missing tool, and do not read values from extracted text alone.

Install: macOS `brew install poppler tesseract`; Windows `scoop install poppler tesseract` (or `choco install ...`), then reopen the terminal.

Goal: fill in the PD's file in `docs/data/pd/` (the `file` field of its `zones.json` entry; it already lists the PD's ordinances) so the user can check against the PDFs quickly. Accuracy beats completeness: leave a value out and say so in the report rather than guess.

## 1. Pick the PD

- The id must match a PD key in `docs/data/zones.json` exactly (for example `PD 461`, `PD O16-040`, `PD 007-034`).
- If the user gives only a number, find the matching key. If several match or none do, list them and ask.
- "Next PD" means the largest PD (by `acres`) with `done: false`.

## Town GIS lookups (use `scripts/gis_api.py`, do not write ad-hoc queries)

Every town ArcGIS endpoint has a function in `scripts/gis_api.py` (JSON, paging handled). Call it from the shell or import it; never hand-write curl or urllib code for the town GIS.

```bash
python scripts/gis_api.py udc_zoning "ZONE_CODE = '23-03'" --fields ZONE_CODE,ZCODE_TOT,ZONE_HIST   # ordinance chain
python scripts/gis_api.py ordinances "ORD_ID LIKE '%23-03%'"                              # id, date, description, PDF url
python scripts/gis_api.py                                                                 # list endpoints
```

- `ZCODE_TOT` is the polygon's ordinance chain but is cut off at 36 characters. `ZONE_HIST` is the full chain only where the town filled it in (PD 23-03 does; most PDs have blank, `*` or free text). Fetch both. If either names an ordinance that `zones.json` lacks for the PD, tell the user and look it up with `ordinances`. Ids are zero-padded or prefixed with `O` ('096-003', 'O26-022'): search with `LIKE '%23-03%'`.
- An ordinance in `ZONE_HIST` or cited by another ordinance with no `ordinances` row (for example `O20-08`, or 446, which 091-066 amends) may still have a PDF on the town server, because the layer is incomplete. Search the layer by id, description and link first. As a last resort, guess the URL: `https://gis.addisontx.gov/GIS_Documents/Ordinances/<year>/<number> - <year>.pdf`, with the spaces as `%20` (`1978/446%20-%201978.pdf`). Use the bare number for old ordinances (446, not 078-446) and the full id for newer ones (`O22-48`); take the year from the ordinance's date or its id prefix (`078` is 1978). Test each guess with `curl -sI` and a 200 status, and try both id spellings. If a guess works, download it into `pdfs/<id>/`, check that its number and date match, and tell the user the URL came from a guess and not from the town map. If none work, say so in the report and add it to `missing-ordinances.md`. Never guess a year or number that no document cites.
- A row with no `HYPERLINK` or `DESCRIPTIO` is new and unpublished. Do not add it to the chain.
- `O25-015` is the 2025 UDC zoning map adoption, a town-wide rezoning with no PDF. When `ZCODE_TOT` or `ZONE_HIST` names it, leave it out of the PD's `ordinances` and do not report it.

## 2. Fetch

```bash
python scripts/pd.py fetch "PD 461"
```

It downloads each ordinance in the PD's chain to `pdfs/<id>/`, writes page text to `pdfs/<id>/<ordinance>/pNNN.txt` (OCR for scanned pages, marked `[OCR]`), into the ignored `pdfs/` folder. A dead town link is retried one year either side; when that works, `fetch` prints the working URL, so put it in the PD file. If an ordinance has no URL, tell the user; do not search the web for it unless they ask. Add every ordinance or attachment you need but cannot get (no PDF, an exhibit missing from the PDF, a document the ordinance relies on) to `missing-ordinances.md`, with the PD and where it is cited; move it to "Found" when the user supplies it.

### Review the polygon ordinances

After the chain, `fetch` lists the town-map ordinances whose point lies inside the PD's polygon but that the chain lacks. They are the only link to the land, and the chain is often incomplete. `fetch` downloads each one and flags `NAMES THIS PD`.

- Read the full text of every one. The printed Section 1 and the title are not enough: 011-062, titled a beer and wine permit, restates PD 626's use list.
- It belongs if it amends or restates the PD, is a site plan for it, or changes how a use is treated on the PD's land (not allowed to special use permit, or allowed to permit required). A permit, sign exception or other approval for one tenant that changes nothing for the PD does not.
- It also belongs if it once zoned the PD's land and no longer applies: an earlier PD, an amendment to that PD, or a rezoning between other districts. Include it whether you find it here or cited in another ordinance. Give it a `history` line, and take no uses, dimensions or other rules from it.
- Add the ones that belong to the PD's `ordinances` (id, url, date and description from `gis_api.py ordinances`) and read them with the rest. Say if the PD is made of separate ordinances for different lots.
- Mention a polygon ordinance in the step 6 report only when you are unsure whether it belongs.
- `fetch` then lists ordinances whose town-map description names this PD but that lie outside its polygon. Read each in full. One that took land out of the PD (rezoned part of it to another district or a new PD) goes in the PD's `ordinances` with a `history` line such as "Rezoned 10.1 acres out of the PD into the Belt Line district (Trammell Crow)", and changes nothing else. One that amends the PD itself belongs as a polygon ordinance would.

## 3. Read

- Read every ordinance, oldest first. A later ordinance amends earlier ones; the latest wording wins.
- Some ordinances in the chain are the zoning before the PD existed (for example, an old apartment rezoning). Ignore their standards.
- Read the page text files. OCR drops lines silently (tables, page bottoms) and misreads digits, so for every page you take a value from, compare the text with the PDF page itself (Read tool on the PDF with `pages`).
- Verify every number you take. `fetch` reads each page's numbers three ways (text layer, OCR at 200 and 300 dpi) and lists the ones that differ in `pdfs/<id>/<ordinance>/numbers.txt`. View each listed number, and every number you put in the PD file, at 300 dpi: `fetch` saves each page as `pNNN.png` (Read it), and `pd.py view "PD 461" <ordinance> <page> <number>...` crops around each number. Do not render pages at any other resolution. 1/7/2, 0/O, 3/8 and 5/6 are easy to confuse. If you cannot read a number with certainty, leave it out and list it in the report under "Numbers to check" (ordinance, page, each reading). Never call a number clear from the text alone.
- Exhibits (site plans, development standards tables) are often at the end. Read them.

## 4. Fill in the PD's file in `docs/data/pd/`

Every PD already has a file named in the `file` field of its `zones.json` entry (such as `PD-461-Midway-Meadows.json`). Keep its `id` and `ordinances` and add the rest below. The file is named `<id>-<name>.json`: the id with spaces as `-` and `?` removed, then `-`, then the name with each run of other characters as `-` (`PD 461`, "Midway Meadows" -> `PD-461-Midway-Meadows.json`). When the PD gets a `name` (see `name` below), rename the file to that with `git mv` and update `file` in `zones.json`. With no name, keep the file name as it is.

Scripts may create new files in `docs/data` but must not overwrite or modify existing ones without the user's permission. Running `/add-pd` is that permission for `pd.py apply` only (the PD's `zones.json` entry, its file rename, popup and footer date). If you generate the JSON with a script, write it to `tmp/<id>/` (ignored by git), then write the PD's file in `docs/data/pd/` yourself using that as the reference. Temporary files go in `tmp/` or `pdfs/` inside the repo, never the system scratchpad.

```json
{
  "id": "PD 461",
  "originalName": "Brookhaven Club",
  "name": "Brookhaven Club",
  "base": "CL",
  "uses": [
    {
      "name": "Hotel, Full Service",
      "permission": "P",
      "ordinance": "078-461",
      "page": 3,
      "quote": "hotels shall be permitted"
    },
    {
      "text": "Health club",
      "ordinance": "078-461",
      "page": 3,
      "quote": "a health club or spa"
    }
  ],
  "dimensions": {
    "heightMax": {
      "value": 70,
      "note": "Exhibit B shows 6 stories; text says 70 ft",
      "ordinance": "078-461",
      "page": 4,
      "quote": "shall not exceed seventy (70) feet"
    }
  },
  "otherRequirements": ["Building locations follow the approved site plan."]
}
```

Rules:

- **Evidence on every entry.** `ordinance` = ordinance id from the PD file's own `ordinances`; `page` = page number within that ordinance PDF (1-based, as in `pNNN.txt`); `quote` = exact text copied from that page, 12 to 200 characters, specific enough to prove the value (include the number or the use wording, not just "Bank"). The checker rejects quotes it cannot find or that are too short, and warns when a dimension or parking quote does not state its number.
- **`base`** = the UDC district the PD explicitly builds on ("uses permitted in the LR district", "C-1 standards apply"). Old ordinances name pre-UDC districts: map them with the table below and set `legacyBase` to the old district's name and code as the ordinance gives it (for example `"Local Retail (LR)"`); the History table then adds the row "UDC replaces legacy Local Retail (LR) with Commercial Limited (CL)". Do not say this in a note. When the ordinance names an old district only for something like parking and does not build on it, keep `base` null, still set `legacyBase`, and add `legacyUdc` (the UDC district from the table below) so the History row shows. When the ordinance names no district, say nothing about a base.
  - The zoning _before_ the PD (earlier ordinances in the chain) is not a base.
  - The base's uses, dimensions, and notes all show on the PD's page, so a wrong base shows wrong limits. When unsure, use `null` and say why in the report.
- **`uses`** = one list. An entry with a UDC `name` is a change from the base: added or changed (`permission` = `P` by right, `S` special use permit, `D` development plan approval, `A` accessory, `T` temporary) or removed (`permission` = `"none"`). `name` must be an exact use name from `docs/data/base.json` → `uses[].name`. Before adding one, look the use up in the base district's `uses` in `docs/data/base.json` and skip it when the base already gives the same permission. When the ordinance says the base district's uses apply, list only the differences. An entry with no `name` and its own `text` is a use with no UDC match (see below). Add `text` (the ordinance's own wording) to show that wording in the "Changes from base" table instead of the UDC name; entries with the same `text` show as one row. Add `note` to a use for a limit or condition that belongs with it (for example a share of floor area); it shows as a footnote on that use in Allowed uses, so keep the use's `text` short. A `note` does not show in the "Changes from base" table. Never note the terms of a special use permit the ordinance grants (its floor area, revenue share, signs, records or expiry): the `S` code says enough.
  - One ordinance use that spans UDC size or type classes (retail by floor area, hotel types): add each class the wording covers, and note the mapping in `sectionNotes.uses`.
  - Several ordinance items that fit one UDC use: one entry with the clearest quote; put the rest in their own `text` entries only if they add meaning.
  - Leave out list items that only serve the listed uses: parking built to meet the parking requirement (surface lots, garages) and access, utility or drainage easements.
- **`family`** (optional): `residential`, `mixed`, `commercial`, `industrial`, `airport`, or `planned`. Sets the PD's map color when the PD has no base district. Copy it to the PD's entry in `zones.json`.
- **`mustFollowPlan: true`** (optional) when the ordinance requires the development to be built as shown on its development plan, so a use the PD would allow by right is really only allowed as the plan shows it. It implies `pdUsesOnly`: the page and popup show only the uses the PD itself lists (the ones its plan shows), as a check mark with an asterisk (code `P*`, explained by the line `*Must follow development plan exactly`), and not the base district's uses. List only uses the plan shows. D keeps its meaning: a use that needs a change to the plan. `build_popups.py` writes `P*` into the popup. Set it only when the user says the PD must follow its plan; the plan wording ("improved in accordance with the development plans") appears in almost every PD, so it does not decide this by itself. A popup already in `zones.json` is not rewritten: after setting the flag on a PD that has one, edit its `popup` by hand (`residentialCode` and each `P` to `P*`).
- **`changesFromBase`** (optional): the rows of the "Changes from base" table, shown as written. Step 5 fills it in; after that it is yours to edit. Leave it out when the PD changes nothing from its base or has no base. `rows` holds `{item, permission: {before, after}, ordinance, page}` for a use (codes `P`, `S`, `D`, `A`, `T`, `none`) or `{item, change: {before, after}, ordinance, page}` for text such as `"35 ft"` → `"2 stories"`. `splitTables` holds `{columns, rows: [{item, changes: [{before, after}, one per column], ordinance, page}]}` for dimensions split by area.
- **`customTitle`** (optional string): replaces the "Changes from base" heading completely (for example `"Changes from base (Tract 1 only)"`). Use it when every change in the table is limited to part of the PD; do not repeat the area in each use's `text`.
- **`pdUsesOnly: true`** when the ordinance lists every use the PD allows and excludes all others, even if it also builds on a base district for dimensions and other standards. The page then shows only the PD's own uses and not the base district's. List every allowed use. Leave it out when the PD allows the base district's uses plus changes. A PD with no base is always list-only, so leave the flag out; when its ordinance lists no uses, list the uses its title or plans name.
- **`parking`**: the PD's own parking ratios, one row per use: `{use, requirement, rates, ordinance, page, quote}`. `requirement` is the display text. Floor-area ratios are always written "X per 1,000 sq ft ...", with X rounded to one decimal (1 per 300 sq ft -> "3.3 per 1,000 sq ft"); the rest of the wording follows the ordinance (`"5 per 1,000 sq ft floor area"`, `"3.3 per 1,000 sq ft GFA"`). Ratios on other units keep the ordinance's form (`"1 per 4 seats"`, `"1 per room"`). `rates` is the exact ratio as numbers, `[{spaces: 1, per: 250, unit: "sq ft GFA"}]`, with a unit that starts "sq ft" for floor areas; `pd.py check` verifies X against `rates`; add `maxPerUnit` or `basis` (for example `"parking demand study"`) when the ordinance says so. Shown as a Parking table.
- **Use conditions** on a `uses` entry: `onlyBlocks: ["211"]` when allowed only in named blocks, `requires: "mixed use"` with `exceptBlocks` when it needs another use. Data only; say it in a note too.
- **`otherRequirements`** items may be a string or `{heading, items: [strings]}` to group related items (for example everything specific to one block). Write only what the PD requires or prohibits, one short sentence per item, shown under an "Other requirements" heading; standards with no dimension field (sidewalks, shared parking, bicycle parking) go here. Leave out absences (no height limit, no setbacks), the obvious (listed uses are the only ones allowed), town-wide rules that apply to every PD (landscaping fees, standard plan approval), and clauses that only grant relief, deem something compliant, or make something eligible for consideration, even when the ordinance repeats them ("height, setbacks and facade are modified as shown on Exhibit B" is relief). Never write an item as a difference from the legacy district ("instead of UC's 10 ft").
- **Uses with no UDC match** are `uses` entries with `text` and no `name`: `{text, permission?, group?, ordinance, page, quote}`. `permission` is optional (`P` default, or `S`, `D`, `A`, `T`). Do not force a match. Give each one its `permission` (`S` or `A` when the ordinance says so) and keep it out of `text`. Use `D` for a use that is allowed in the PD but needs development plan approval (a site-plan review by the Planning and Zoning Commission or City Council) and keep that wording out of `text`; use `S` only when the use needs a special use permit. Explain who approves it in a note. For a list-only PD (`pdUsesOnly`, or no base) they show under Allowed uses, in groups named by `group` (default "Other uses"). When a PD has no base district, do not map its uses to UDC names: give every use a `text` only, in the ordinance's own wording, with `group` set to the ordinance's own heading (for example "Retail", "Office", "Special uses"). When the ordinance has only one heading over the whole list, leave `group` out of every use; a single group is not shown.
- **`dimensions`**: keys must be one of `base.json` → `dimensionFields` (for example `heightMax`, `frontSetbackMin`, `buildTo`, `lotCoverageMax`, `unitSizeMin`, `floorAreaMax`); each field there has its label and unit. `value` is a number, `"none"`, a range `{"min": 5, "max": 15}`, a choice `{"options": [10, 20]}`, or an object of those for values that vary by area, use, or building type (`{"Tract A": 70, "Tract B": 45}`). Values are always stored as numbers so they can drive calculations later; the page builds the display text from them. Add `"except": ["Block 211"]` when named areas are exempt. Use `masonryMin` only when the ordinance limits the masonry rule to walls facing or visible from a street; when it applies to all exterior walls, use `masonryAllWallsMin`. Include only values the PD itself sets, and leave out a value equal to the base district's (the checker rejects it). Compare with the current base in `base.json` and `docs/data/udc/`, never with the legacy district the UDC replaced: a standard only the legacy district had (UC's 40 ft minimum height, which M-4 does not have) is not a change, so say in `sectionNotes.dimensions` that the base already covers it. A clause that modifies standards "as shown on Exhibit B" grants relief and sets no limit by itself. A value you calculate (e.g. 70% from "no more than 30% may vary") needs a `note` on the dimension showing the math.
- **Notes on a value** are for readers of the site, shown as a footnote on what they are about. Put each on the thing it explains: `note` on a dimension (one text for the row), `partNotes` on a dimension split by area (`{"North side": "text"}`, marking that column), or `sectionNotes` for a whole section (keys `uses`, `dimensions`, `parking`). A note must add something the table cannot show: a condition, an exception, a conflict in the ordinance, or a calculation. Do not restate a value, or a split by zone or area, that the table already displays. Do not define a term the table already uses (net or gross floor area). Do not describe how you got the data (OCR, text quality, reading page images, the ordinance's history, or how the base district was chosen). Put anything the user should verify in your report instead: amendments that cover only part of the PD, unreadable pages, values only shown on a site plan, guessed mappings.
- **`acresWithRoads`** = the acreage the ordinance states, only when its boundary encloses the roads inside the PD (the map's acreage leaves roads out). The site shows it as "46.4 acres (59.6 including roads)". Leave it out otherwise.
- **`acres` in `zones.json`** = the area of the PD's polygon on the town map, which is the value already there; leave it unchanged. Do not change `acres` to match the ordinance, and add no note for it.
- **`curtisNotes`** = the user's own commentary, shown above Allowed uses. Never write or change one, even to flag a missing exhibit or an undecided base: put that in the report, and log missing documents in `missing-ordinances.md`. Only the user, in so many words, may ask for one.
- **District names** in any text you write (`history`, `description`, notes, requirements): "District Name (District Code)", for example "Commercial Limited (CL)" or, for an old district, "Local Retail (LR)" and "Industrial (I-1)". Quotes keep the ordinance's own wording.
- **`history`** (optional) = a short description per ordinance, keyed by ordinance id, for the "History" list at the bottom of the page. Without it the page shows the town map's own description of the ordinance. Write what the ordinance did, in under 15 words, leading with its most substantive change (height or parking only when that was the change). No trailing period on a single sentence. Do not count conditions or items (not "three conditions"); say "extra requirements" and use a comma before the last item of a list of three or more. Read each ordinance's exhibit pages and say what changed from the ordinance before it (size, stories, parking, conditions); two lines in one PD must not read alike.
- **`originalName`** = the development name the PD's own ordinance uses, if any. If it uses none, pick the name the development was known by when the PD was created, looking only in the ordinances themselves (plan and exhibit titles, the applicant's business name, the town map's descriptions and addresses); do not search the web for it unless the user asks. If you find none, use `""`. The site shows it as "Originally ..." under the title when it differs from `name`.
- **`name`** = the development's current name. Only the user knows it: when they have not given one, set it to `originalName`. Never replace a `name` the user set. The PD's file is named from `name`.
- **No `purpose`.** Purpose statements are only for base districts. Leave the field out of a PD file, even when the ordinance states one; the checker rejects it.
- Plain short text in neutral terms (house, townhouse, apartment, condominium), except inside quotes. No marketing words.

### Old district → UDC district (typical, from the current GIS map; not an official table)

| Old       | UDC   |     | Old         | UDC                      |
| --------- | ----- | --- | ----------- | ------------------------ |
| R-16, R-1 | R-1   |     | C-1         | CG                       |
| MXR       | R-2   |     | C-2         | CG (sometimes LI)        |
| A         | A     |     | I-1, I-2    | LI                       |
| LR        | CL    |     | I-3         | AA                       |
| BL        | M-2   |     | UC          | M-4                      |
| PD-TH     | PD-TH |     | P (parking) | varies: say so in a note |

UDC lookups (does a PD item repeat a UDC rule, what does the base district allow) start in `docs/data/udc/`, not the PDF. If a zoning requirement you need is missing, read it from the PDF and add it there as `CLAUDE.md` describes, then continue. Save only zoning requirements, never procedures or other administration.

Before writing the file, list every `note`, `partNotes` entry, `sectionNotes` entry and `otherRequirements` item, and next to each write one line saying what a reader would get wrong without it. Delete every one you cannot fill in.

## 5. Check

First add the "Changes from base" table, which the site shows as written (it never computes it):

```bash
python scripts/changes_from_base.py --write "PD 461"
```

It builds `changesFromBase` from the PD's `uses` and `dimensions`, adds it to the PD's file, and leaves a file that already has one alone. Read the result: each row says what changed, its before and after, and the ordinance page. Edit it by hand where the wording needs it, since later runs never overwrite it. When you change `uses` or `dimensions` afterwards, delete the field and run the command again, or edit the table by hand.

```bash
python scripts/pd.py check "PD 461"
```

Fix every `ERROR` and run again. `check` changes nothing. Handle every `WARN` too: a Changes row, dimension note or requirement that names the legacy district, a requirement that cites an exhibit, a dimension or parking quote without its number, two History lines that read alike. Fix each, or say in the report why it stays. Handle every `VERIFY` line: view the number with `python scripts/pd.py view "PD 461" <ordinance> <page> <number>` (300 dpi crops next to the page image) and fix the quote or value. A quote that is not found prints the nearest page text; copy from it.

On a clean run, apply the updates it lists:

```bash
python scripts/pd.py apply "PD 461"
```

It sets `done`, `name`, `base`, `family` and `file` in `zones.json`, renames the PD file to match the name, adds the popup (`build_popups.py`, only for zones with none), sets the footer date in `docs/index.html` and runs Prettier. Check the popup against the ordinance and hand-edit it in `zones.json` where the uses don't map cleanly to UDC names.

## 6. Report

Report only what the user must verify by hand, one short line each, within the reply limit in `CLAUDE.md`:

- unreadable: numbers or pages you could not read with certainty (ordinance, page, each reading)
- unsure: judgment calls, such as a `null` or doubtful base, an ambiguous clause, a polygon ordinance that may or may not belong, or a checker `WARN` left in place
- missing: ordinances, exhibits or documents you could not get
- different from other PDs: anything handled unlike the existing PD files

Report nothing else. With nothing to report, say the checker passes. Do not commit or push.

Then ask once, as the last thing you say: keep the name "X" (file `PD-<id>-X.json`) or rename it? If none, ask whether they want to give one. On a new name, update `name` in the PD file and run `apply` again; it renames the file.
