---
name: add-pd-batch
description: Process a batch of ordinance PDFs (usually one year's) into the Addison zoning site. Use when the user supplies several ordinance PDFs and says "same as before", "process these", or "run add-pd on these". Skips ordinances already processed or not zoning, matches each zoning ordinance to its PDs, runs the full add-pd skill on every PD touched (new or already done), then lists the ordinances that need Municode links. Never commits.
---

# Add a batch of ordinance PDFs

For each PDF the user supplies: skip it if it is already in the repo or is not zoning; otherwise run the full `add-pd` skill on every PD it touches, using the GIS for the chain and the PDF only where the GIS lacks the ordinance. Read `.claude/skills/add-pd/SKILL.md` first and follow its current rules; do not copy them into briefs, point to the file.

## 1. Extract and triage

- Extract each PDF with `pdftotext -layout` into `tmp/<year>/<id>.txt`. The id comes from the file name (`Ordinance O24-032 ...pdf`). PD files write ids with a leading zero (`024-032`); search both forms.
- **Already processed?** Search the id in `docs/data`, `scripts/` and `missing-ordinances.md`. In the PD files: note it as old and skip. Only in `missing-ordinances.md`: it is now found, so continue.
- **Zoning?** Read the title. Skip special use permits, merit exceptions, alternative sign designs and similar. A plain UDC-district rezoning with no PD (for example PD to CL) is zoning but has no PD to fill: skip and list it.
- **Adoption date:** the signature page often has no text layer. Read the page image (find it with `pdftotext -f N -l N`; pages with under about 60 characters).

## 2. Match to PDs

For each zoning ordinance find every PD it touches: the title and recitals (what it amends, restates or replaces), `scripts/gis_api.py` (`udc_zoning` chain, `ordinances` rows), and `zones.json`. Include earlier ordinances its recitals name; they become history entries. One ordinance can touch several PDs.

- **The town's chain can be wrong** (PD 96-002 listed 097-018 instead of 097-017). If the ordinance in the chain does not match the site, say so and use the right one.
- **No polygon for a new PD:** stop and ask before touching geometry. If approved, use `REZONED_BY` and `PARCEL_PDS` in `scripts/fetch_gis.py`, run `python scripts/fetch_gis.py --out tmp/fetch_gis`, and copy into `docs/data/zones.geojson` only the polygons of the zones that change. Compare every other zone with `git show HEAD:docs/data/zones.geojson` and confirm they are identical. Slivers or edits to other zones need the user's say.

## 3. Stage

- Copy each PDF to `pdfs/<PD file slug>/<id>.pdf` (slug as in `scripts/pd.py`).
- Add the ordinance to the PD file's `ordinances` in date order with `url` `""` (the user supplies a Municode permalink), the date from the signature page and a description from the title. Add a short `history` line.
- In `missing-ordinances.md`, remove it from the missing tables and add a row to "Found" ("Municode (downloaded by hand); permalink still to come").

## 4. Run add-pd on every PD touched

Run add-pd steps 1 to 5 in full on each PD, even one already `done`: the GIS chain check, `pd.py fetch` and its list of ordinances inside the polygon, reading every ordinance with page-image checks, filling or updating the file, and the checker. For a done PD, update only what the new ordinance changes, and keep existing `curtisNotes`.

Use one fork per PD, in parallel. A fork's brief names the PD, the ordinance id and PDF path, what the ordinance does, the file it may edit, and these limits:

- Edit only its own PD file, `pdfs/` and `tmp/`. Never touch `zones.json`, `docs/index.html`, `missing-ordinances.md`, `scripts/`, skills, popups or git, and never run prettier.
- Never write `curtisNotes`.
- Report in short: base, counts, every note, acreage (map against ordinance), the checker's `zones.json` UPDATE lines, popup values, the name and its source, and anything unverified.

An ordinance that only adds history to a PD (no new rules) needs no fork.

## 5. Apply the results

For every PD touched, apply what the forks reported: `zones.json` (`done`, `name`, `base`, `family`, `file`), the rename (`git mv` if tracked, `mv` if not), the popup (`python scripts/build_popups.py`, then hand-fix), the footer date in `docs/index.html`, and `npm run format`. Rerun `python scripts/pd.py check` on each PD. Open each new or changed page in the preview and check the console.

## 6. Report

Lead with what was done. Then, in order:

- Per ordinance: skipped (and why), or the PD it went to.
- Per PD: the add-pd report, short.
- Problems found: wrong chain ids, acreage differences, anything unverified.
- **Ordinances needing Municode links**, as a table of ordinance, PDF and PD, and whether it is on the town GIS (search both `024-` and `O24-` forms).
- One question per new PD name.

When the user sends links: put each in its PD file as `url`, update `missing-ordinances.md` ("permalink in the PD file") and recheck.

Do not commit or push.

## Shell notes

Keep Python out of bash heredocs when it contains backticks or apostrophes; write it to a file in `tmp/` and run it, or use the Edit tool. Use `chr()` for non-ASCII characters in one-line commands.
