"""Build the "Changes from base" table data for a PD from its uses and dimensions.

  python scripts/changes_from_base.py "PD 461"          print the table data as JSON
  python scripts/changes_from_base.py --write "PD 461"  add it to the PD's file as `changesFromBase`, unless it has one
  python scripts/changes_from_base.py --write --all     the same for every finished PD

The site shows `changesFromBase` as written, so it can be edited by hand. This only fills it in the first time.
Nothing else in the PD's file changes. Run `npm run format` afterwards. Stdlib only.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
# Dimension fields that measure the same thing in different units, as in docs/data.js
SAME_QUANTITY = {"heightMax": "heightMaxStories", "heightMaxStories": "heightMax"}
# Where the new field goes: before the first of these the PD's file has
ANCHORS = ("parking", "otherRequirements", "sectionNotes", "history", "curtisNotes")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def number_text(number):
    if isinstance(number, float) and number.is_integer():
        number = int(number)
    if isinstance(number, int):
        return f"{number:,}"
    return f"{number:,.3f}".rstrip("0").rstrip(".")


def format_value(value, unit):
    """The same text as formatValue in docs/data.js."""
    suffix = "" if not unit else "%" if unit == "%" else f" {unit}"
    if value == "none":
        return "None"
    if isinstance(value, (int, float)):
        return number_text(value) + suffix
    if "min" in value:
        return f"{number_text(value['min'])}–{number_text(value['max'])}{suffix}"
    if "options" in value:
        return " or ".join(number_text(n) for n in value["options"]) + suffix
    return ", ".join(f"{part} {format_value(part_value, unit)}" for part, part_value in value.items())


def parts_of(value):
    """A value split by area or type is a dict of parts; a number, "none", range or either-or is one value."""
    if isinstance(value, dict) and "min" not in value and "options" not in value:
        return list(value)
    return []


def change(base_value, new_value, unit, base_unit):
    """{"before": "16,000", "after": "5,750 sq ft"}: the base value (unit only when it differs) and the new one."""
    plain_number = isinstance(base_value, (int, float)) and not isinstance(base_value, bool) and base_unit == unit
    return {
        "before": format_value(base_value, "" if plain_number else base_unit),
        "after": format_value(new_value, unit),
    }


def evidence(entry):
    return {key: entry[key] for key in ("ordinance", "page") if key in entry}


def use_rows(pd, base):
    if pd.get("pdUsesOnly") or pd.get("mustFollowPlan"):  # shown once, under Allowed uses
        return []
    rows, seen = [], set()
    for use in pd.get("uses", []):
        permission = use.get("permission", "P")
        key = (use.get("text") or use["name"], permission)
        if key in seen:
            continue
        seen.add(key)
        after = permission
        states = {"after": after}
        if pd.get("base"):
            before = base["districts"][pd["base"]]["uses"].get(use.get("name"), "none")
            states = {"before": before, "after": after}
        rows.append({"item": key[0], "permission": states, **evidence(use)})
    return rows


def changes_from_base(pd, base):
    """The table data for one PD, or None when the PD has nothing to show."""
    rows = use_rows(pd, base)
    split_tables = []
    if pd.get("base"):
        fields = base["dimensionFields"]
        base_dimensions = base["districts"][pd["base"]].get("dimensions", {})
        groups = {}
        for field, dimension in pd.get("dimensions", {}).items():
            groups.setdefault("|".join(parts_of(dimension["value"])), []).append((field, dimension))
        for group in groups.values():
            parts = parts_of(group[0][1]["value"])
            table = []
            for field, dimension in group:
                base_field = field if field in base_dimensions else SAME_QUANTITY.get(field)
                base_value = base_dimensions.get(base_field, {}).get("value", "none")
                unit, base_unit = fields[field]["unit"], fields.get(base_field, {}).get("unit")
                row = {"item": fields[field]["label"]}
                if parts:
                    row["changes"] = [change(base_value, dimension["value"][part], unit, base_unit) for part in parts]
                else:
                    row["change"] = change(base_value, dimension["value"], unit, base_unit)
                table.append({**row, **evidence(dimension)})
            if parts:
                split_tables.append({"columns": parts, "rows": table})
            else:
                rows.extend(table)
    if not rows and not split_tables:
        return None
    result = {"rows": rows} if rows else {}
    if split_tables:
        result["splitTables"] = split_tables
    return result


def with_field(text, field):
    """The PD file's text with the new field added before the first later key it has (else at the end)."""
    block = json.dumps({"changesFromBase": field}, indent=2, ensure_ascii=False)[2:-2]  # the pair, already indented
    anchor = re.search(r'^  "(?:%s)":' % "|".join(ANCHORS), text, re.MULTILINE)
    if anchor:
        return text[: anchor.start()] + block + ",\n" + text[anchor.start():]
    end = text.rstrip().rfind("}")
    return text[:end].rstrip() + ",\n" + block + "\n}\n"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    arguments = sys.argv[1:]
    write = "--write" in arguments
    everyone = "--all" in arguments
    ids = [argument for argument in arguments if not argument.startswith("--")]
    if not ids and not everyone:
        sys.exit(__doc__)
    base = read_json(DATA / "base.json")
    zones = read_json(DATA / "zones.json")
    if everyone:
        ids = [zone_id for zone_id, zone in zones.items() if zone.get("kind") == "pd" and zone.get("done")]
    for pd_id in ids:
        zone = zones.get(pd_id)
        if not zone or zone.get("kind") != "pd":
            sys.exit(f"{pd_id!r} is not a PD in zones.json")
        path = DATA / "pd" / zone["file"]
        pd = read_json(path)
        table = changes_from_base(pd, base)
        if not write:
            print(json.dumps(table, indent=2, ensure_ascii=False))
        elif "changesFromBase" in pd:
            print(f"{pd_id}: already has changesFromBase, left as it is")
        elif table is None:
            print(f"{pd_id}: nothing to show, no changesFromBase added")
        else:
            path.write_text(with_field(path.read_text(encoding="utf-8"), table), encoding="utf-8")
            print(f"{pd_id}: added changesFromBase ({len(table.get('rows', []))} rows, {len(table.get('splitTables', []))} split tables)")


if __name__ == "__main__":
    main()
