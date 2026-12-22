---
name: add-pd-batch
description: Process a batch of Municode ordinance links (usually one year's) into the Addison zoning site. Use when the user supplies several links to ordinance PDFs and says "same as before", "process these", or "run add-pd on these". Downloads each link, skips ordinances already processed or not zoning, matches each zoning ordinance to its PDs, runs the full add-pd skill on every PD touched (new or already done), and uses a Municode link as an ordinance's `url` only when the town GIS lacks it. Never commits.
---

# Add a batch of ordinances from Municode links

For each link the user supplies: download it, skip the ordinance if it is already in the repo or is not zoning; otherwise run the full `add-pd` skill on every PD it touches. The town GIS is the source for ordinance links and chains: use the Municode link as an ordinance's `url` only when the GIS has no row or no link for it. Read `.claude/skills/add-pd/SKILL.md` first and follow its current rules; do not copy them into briefs, point to the file.

## 1. Download and triage

- **Years instead of links:** when the user names years rather than links, use `municode/ordinances.json`, written by `python scripts/municode.py sync <years>` (see its help; run it only if the user asks). Take the entries for those years with `status` "zoning": `path` is the PDF, already downloaded, and `url` is its Municode link. Then continue from "Identify" below.
- **Download:** a link the user supplies is permission to download that one URL, once, into `tmp/<year>/<n>.pdf`. Download nothing else. The server ignores range and header requests, so use a plain GET. Two links to the same ordinance count as one.
- **Identify:** extract each PDF with `pdftotext -layout` and read the id from the first page (`ORDINANCE NO. O24-032`). If the text layer is garbled, read the page image. PD files write ids with a leading zero (`024-032`); search both forms. Keep the link with its ordinance id.
- **Already processed?** Search the id in `docs/data`, `scripts/` and `missing-ordinances.md`. In the PD files: note it as old and skip only when every PD that lists it has `done: true` in `zones.json`; an unfinished PD's file lists its ordinances before anyone has read them, so continue. Only in `missing-ordinances.md`: it is now found, so continue.
- **Zoning?** Read the title. Skip special use permits, merit exceptions, alternative sign designs and similar. A plain UDC-district rezoning with no PD (for example PD to CL) is zoning but has no PD to fill: skip and list it.
- **Adoption date:** the signature page often has no text layer. Read the page image (find it with `pdftotext -f N -l N`; pages with under about 60 characters).

## 2. Check the town GIS first

For each zoning ordinance, search `scripts/gis_api.py ordinances` by id in both forms (`LIKE '%024-032%'` and `LIKE '%O24-032%'`), and by address or date if the id fails. The GIS wins:

- **GIS row with a link:** the PD file's `url` is the GIS link. Still read the downloaded PDF, but do not store the Municode link.
- **No row, or no link:** the PD file's `url` is the Municode link the user supplied.

Record which source each ordinance used, for `missing-ordinances.md` in step 4.

## 3. Match to PDs

For each zoning ordinance find every PD it touches: the title and recitals (what it amends, restates or replaces), `scripts/gis_api.py` (`udc_zoning` chain, `ordinances` rows), and `zones.json`. Include earlier ordinances its recitals name; they become history entries (fetch those through the GIS as `add-pd` does). One ordinance can touch several PDs.

- **The town's chain can be wrong** (PD 96-002 listed 097-018 instead of 097-017). If the ordinance in the chain does not match the site, say so and use the right one.
- **No polygon for a new PD:** stop and ask before touching geometry. If approved, use `REZONED_BY` and `PARCEL_PDS` in `scripts/fetch_gis.py`, run `python scripts/fetch_gis.py --out tmp/fetch_gis`, and copy into `docs/data/zones.geojson` only the polygons of the zones that change. Compare every other zone with `git show HEAD:docs/data/zones.geojson` and confirm they are identical. Slivers or edits to other zones need the user's say.

## 4. Stage

- Copy each PDF to `pdfs/<PD file slug>/<id>.pdf` (slug as in `scripts/pd.py`).
- Add the ordinance to the PD file's `ordinances` in date order with the `url` chosen in step 2, the date from the signature page and a description from the title (the GIS description when it has one). Add a short `history` line.
- In `missing-ordinances.md`, if it was listed as missing, remove it from the missing tables and add it to the "Found" list in id order, as `- <id>: <PD names>`, with a note only if its PDF is not from Municode. If it was never listed, add nothing.

## 5. Run add-pd on every PD touched

Run add-pd steps 1 to 5 in full on each PD, even one already `done`: the GIS chain check, `pd.py fetch` and its list of ordinances inside the polygon, reading every ordinance with page-image checks, filling or updating the file, and the checker. For a done PD, update only what the new ordinance changes, and keep existing `curtisNotes`.

Use one fork per PD, in parallel. A fork's brief names the PD, the ordinance id and PDF path, what the ordinance does, the file it may edit, and these limits:

- Edit only its own PD file, `pdfs/` and `tmp/`. Never touch `zones.json`, `docs/index.html`, `missing-ordinances.md`, `scripts/`, skills, popups or git, and never run prettier.
- Never write `curtisNotes`.
- Read every polygon ordinance in full; report one only when unsure whether it belongs.
- Report in short: the checker's `zones.json` UPDATE lines, popup values, the name, and the add-pd step 6 items.

An ordinance that only adds history to a PD (no new rules) needs no fork.

## 6. Apply the results

For every PD touched, run `python scripts/pd.py apply "<PD>"` (`zones.json`, file rename, popup, footer date, Prettier), then hand-fix the popup where needed. Open each new or changed page in the preview and check the console.

## 7. Report

Lead with one line naming the PDs added or updated. Then report only what the user must verify by hand, one short line each, within the reply limit in `CLAUDE.md`:

- an ordinance you are unsure is zoning, or unsure which PD it belongs to
- a wrong or doubtful chain id
- per PD, the items add-pd step 6 lists (unreadable, unsure, missing, different from other PDs)

Report nothing else. Then ask one question per new PD name.

Do not commit or push.

## Shell notes

Keep Python out of bash heredocs when it contains backticks or apostrophes; write it to a file in `tmp/` and run it, or use the Edit tool. Use `chr()` for non-ASCII characters in one-line commands. When writing JSON, geojson or other repo files from Python, open them with `newline="\n"` so they stay LF on Windows, and tell each fork the same.
