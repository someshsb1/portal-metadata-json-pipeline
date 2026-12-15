#!/usr/bin/env python3
"""Generate validated BrainViewer *_datacard.json files from all portal CSV tables and seriessetJSONs."""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Tuple


REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = REPO_ROOT / "seriesset-dashboard"
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import pipeline_adapter as adapter  # noqa: E402
import seriesset_pipeline as pipeline  # noqa: E402


DEFAULT_CSV_DIR = REPO_ROOT / "input_csv"
DEFAULT_SERIESSET_DIR = DEFAULT_CSV_DIR / "seriessetJSON"
DEFAULT_OUTPUT_DIR = DASHBOARD_DIR / "outputs"

PLACEHOLDERS = {"", "-", "[]", "NA", "N/A", "NaN", "nan", "null", "None"}

# Authoritative precedence for injection tables (newest/most complete first).
INJECTION_CSV_PRIORITY = [
    "OverallMarmosetInjTable.csv",
    "OverallMouseInjTable.csv",
    "OverallMouseInjTable_old.csv",
    "OverallMouseInjTable_.csv",
    "PMDInjectionTable.csv",
    "STPInjectionList.csv",
    "RIKENInjectionTable.csv",
    "UM1InjTable.csv",
    "OverallMarmosetInjTable_.csv",
    "testPMDInjectionTable.csv",
]

# Authoritative precedence for genetic/distribution metadata tables.
DIST_CSV_PRIORITY = [
    "OverallMouseDistTable.csv",
    "OverallMouseDistTable_new.csv",
    "mouseDist.csv",
    "STPDistTable.csv",
    "HuaDistTable.csv",
    "OverallMouseDistTable_.csv",
]

SPECIES_HINTS_BY_CSV = {
    "catTable.csv": "cat",
    "fascicularisTable.csv": "fascicularis",
    "marmosetAtlasTable.csv": "marmoset",
    "marmoset_auxTable.csv": "marmoset",
    "octopusTable.csv": "octopus",
    "ratTable.csv": "rat",
    "turtleTable.csv": "turtle",
    "ZebraFinchTable.csv": "zebra finch",
    "humanAtlasTable.csv": "human",
    "humanDevelopingAtlas.csv": "human",
    "mouseAuxTable.csv": "mouse",
    "testMouseAtlasTable.csv": "mouse",
}


def _clean_text(raw: Any) -> Optional[str]:
    """Return stripped text or None if blank / placeholder."""
    text = str(raw if raw is not None else "").strip()
    if text in PLACEHOLDERS:
        return None
    return text


def _parse_coord(raw: Any) -> Tuple[Optional[float], bool]:
    """Parse a CSV coordinate cell; return (value, is_missing)."""
    text = _clean_text(raw)
    if text is None:
        return None, True
    val = float(text)
    if not math.isfinite(val):
        return None, True
    return val, False


def _parse_age(raw: Any, notes: Optional[str] = None) -> Optional[Any]:
    """Parse numeric or gestational age (e.g. '25' -> 25, 'GW21' -> 'GW21')."""
    text = _clean_text(raw)
    if text is None:
        return None
    try:
        val = float(text)
        if not math.isfinite(val) or val < 0:
            return None
        if val == 0 and notes and re.search(r"\bage\s*:\s*N/?A\b", notes, re.IGNORECASE):
            return None
        return int(val) if val.is_integer() else val
    except ValueError:
        return text


def _parse_numeric_prefix(raw: Any) -> Optional[str]:
    """Extract clean numeric string from values like '0.5 micron' or '10um'."""
    text = _clean_text(raw)
    if text is None:
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:um|micron|microns)?$", text, re.IGNORECASE)
    if m:
        num = float(m.group(1))
        return f"{num:.1f}" if num.is_integer() else m.group(1)
    return text


def _load_series_list(seriesset_path: Path) -> List[Dict[str, Any]]:
    """Load seriesset JSON (array or single-dict) as a list of series dicts."""
    if not seriesset_path.is_file():
        return []
    raw = json.loads(seriesset_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _infer_id_from_series(seriesset_id: str, series_list: List[Dict[str, Any]]) -> str:
    """Infer brain name from postfilepath when no CSV row exists."""
    for ser in series_list:
        pf = str(ser.get("postfilepath") or "").strip("/")
        if pf:
            parts = [p for p in pf.split("/") if p]
            if parts:
                return parts[-1]
    return seriesset_id


def _normalize_row(csv_name: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize CSV quirks such as shifted cell_line/posted columns in OverallMouseInjTable.csv."""
    cleaned = {k: v for k, v in row.items() if k is not None}
    if csv_name == "OverallMouseInjTable.csv":
        extra = _clean_text(cleaned.pop("", None))
        posted = _clean_text(cleaned.get("posted"))
        if extra is not None and posted and posted != "1":
            cl = _clean_text(cleaned.get("cell_line"))
            cleaned["cell_line"] = f"{cl};{posted}" if cl else posted
            cleaned["posted"] = extra
    return cleaned


def _csv_sort_key(csv_name: str) -> Tuple[int, int, str]:
    """Order CSV files cleanly so authoritative tables supply primary values first."""
    if csv_name in INJECTION_CSV_PRIORITY:
        return (0, INJECTION_CSV_PRIORITY.index(csv_name), csv_name)
    if csv_name in DIST_CSV_PRIORITY:
        return (1, DIST_CSV_PRIORITY.index(csv_name), csv_name)
    return (2, 0, csv_name)


def _extract_injections(
    sid: str,
    internal_id: str,
    inj_rows: List[Dict[str, Any]],
    warnings: List[str],
) -> List[Dict[str, Any]]:
    """Convert and deduplicate CSV injection rows for one brain."""
    injections: List[Dict[str, Any]] = []
    seen = set()
    for row in inj_rows:
        construct = _clean_text(row.get("tracer")) or ""
        region = _clean_text(row.get("region_name")) or ""
        ap, ap_miss = _parse_coord(row.get("AP_coordinate"))
        ml, ml_miss = _parse_coord(row.get("ML_coordinate"))
        si, si_miss = _parse_coord(row.get("SI_coordinate"))
        if ap_miss or ml_miss or si_miss:
            warnings.append(
                f"{sid} ({internal_id}): non-numeric coordinate(s) "
                f"[{row.get('AP_coordinate')}, {row.get('ML_coordinate')}, {row.get('SI_coordinate')}] defaulted to 0.0"
            )
        coords = [0.0 if ap is None else ap, 0.0 if ml is None else ml, 0.0 if si is None else si]
        sig = (construct, coords[0], coords[1], coords[2], region)
        if sig in seen:
            continue
        seen.add(sig)
        enh = _clean_text(row.get("enhancertracer"))
        if enh == "0":
            enh = None
        injections.append({
            "construct": construct,
            "tracer_group": _clean_text(row.get("tracer_group")),
            "enhancer_tracer": enh,
            "AP_ML_SI": coords,
            "region": region,
        })
    return injections


def _build_datacard_entry(
    sid: str,
    rows_by_csv: Dict[str, List[Dict[str, Any]]],
    series_list: List[Dict[str, Any]],
    warnings: List[str],
) -> Dict[str, Any]:
    """Merge CSV rows across brain tables + seriessetJSON into one validated datacard dict."""
    ordered_csvs = sorted(rows_by_csv.keys(), key=_csv_sort_key)

    internal_id = ""
    for cname in ordered_csvs:
        for row in rows_by_csv[cname]:
            nm = _clean_text(row.get("name"))
            if nm:
                internal_id = nm
                break
        if internal_id:
            break
    if not internal_id:
        internal_id = _infer_id_from_series(sid, series_list)

    # Pick injection rows from highest-priority injection table containing this brain
    inj_rows: List[Dict[str, Any]] = []
    for cname in ordered_csvs:
        rows = rows_by_csv[cname]
        if rows and any(k in rows[0] for k in ("tracer", "region_name", "AP_coordinate", "ML_coordinate", "SI_coordinate")):
            inj_rows = rows
            break
    injections = _extract_injections(sid, internal_id, inj_rows, warnings) if inj_rows else []

    if series_list:
        card = adapter.build_datacard_from_series(series_list, brain=internal_id, injections=injections)
        first_series = series_list[0]
        for key in ("species", "orientation"):
            val = _clean_text(first_series.get(key))
            if val is not None:
                card[key] = val.lower() if key == "orientation" else val
    else:
        warnings.append(f"{sid} ({internal_id}): missing or empty seriesset{sid}.json")
        # Fall back to CSV imaging summary columns if available (e.g. atlas / brainsPostedXDB)
        csv_num_sec = None
        csv_thick = None
        csv_series = None
        csv_res = None
        for cname in ordered_csvs:
            r0 = rows_by_csv[cname][0]
            if csv_num_sec is None:
                ns = _clean_text(r0.get("nSections"))
                if ns and ns.isdigit():
                    csv_num_sec = int(ns)
            if csv_thick is None:
                csv_thick = _parse_numeric_prefix(r0.get("section_thickness") or r0.get("sectionthickness"))
            if csv_series is None:
                csv_series = _clean_text(r0.get("series") or r0.get("seriesTypes"))
            if csv_res is None:
                csv_res = _parse_numeric_prefix(r0.get("resolution"))
                if csv_res and not any(ch.isdigit() for ch in csv_res):
                    csv_res = None
        card = {
            "internal_id": internal_id,
            "num_sections": csv_num_sec,
            "thickness": csv_thick,
            "series_types": csv_series,
            "resolution": csv_res,
        }
        for idx, inj in enumerate(injections, 1):
            card[f"construct_{idx}"] = inj["construct"]
            card[f"AP_ML_SI_{idx}"] = inj["AP_ML_SI"]
            card[f"region_{idx}"] = inj["region"]

    # Merge top-level metadata across ordered CSVs (highest priority wins)
    field_mappings = [
        ("species", ("species",)),
        ("orientation", ("section_plane", "sectioningplane", "Plane")),
        ("project", ("project",)),
        ("collab_id", ("CollabID",)),
        ("driver", ("driver",)),
        ("reporter", ("reporter",)),
        ("cell_line", ("cell_line",)),
        ("genotype", ("genotype",)),
        ("sex", ("sex",)),
        ("cell_type", ("cell-type",)),
        ("notes", ("notes",)),
        ("organ", ("organ",)),
        ("compartment_name", ("compartment_name",)),
        ("in_skull", ("in_skull", "inSkull")),
        ("mri", ("mri",)),
        ("in_vivo_mri", ("in_vivo_mri",)),
        ("ex_vivo_mri", ("ex_vivo_mri",)),
        ("ct", ("ct",)),
        ("viewer_3d_url", ("viewer_3d_url",)),
    ]
    for json_key, csv_keys in field_mappings:
        if card.get(json_key) is not None:
            continue
        for cname in ordered_csvs:
            val = None
            for ck in csv_keys:
                val = _clean_text(rows_by_csv[cname][0].get(ck))
                if val is not None:
                    break
            if val is not None:
                if json_key == "orientation":
                    val = val.lower()
                elif json_key == "in_skull" and val in ("0", "1"):
                    val = "yes" if val == "1" else "no"
                card[json_key] = val
                break

    if card.get("species") is None:
        for cname in ordered_csvs:
            if cname in SPECIES_HINTS_BY_CSV:
                card["species"] = SPECIES_HINTS_BY_CSV[cname]
                break

    if card.get("age") is None:
        notes_val = card.get("notes")
        for cname in ordered_csvs:
            age_val = _parse_age(rows_by_csv[cname][0].get("age"), notes=notes_val)
            if age_val is not None:
                card["age"] = age_val
                break

    # Add per-injection tracer metadata
    for idx, inj in enumerate(injections, 1):
        if inj.get("tracer_group"):
            card[f"tracer_group_{idx}"] = inj["tracer_group"]
        if inj.get("enhancer_tracer"):
            card[f"enhancer_tracer_{idx}"] = inj["enhancer_tracer"]

    # Add striatum projection entries if present (striatumProjections.csv)
    sp_rows = rows_by_csv.get("striatumProjections.csv") or []
    for idx, sp in enumerate(sp_rows, 1):
        for csv_col, out_pfx in (
            ("striatum_projection", "striatum_projection"),
            ("injection_site", "injection_site"),
            ("color", "projection_color"),
            ("injection_region", "injection_region"),
            ("striatum zone", "striatum_zone"),
        ):
            val = _clean_text(sp.get(csv_col))
            if val is not None:
                card[f"{out_pfx}_{idx}"] = val

    adapter.validate_datacard(card)
    return card


def generate_all(
    csv_dir: Path,
    seriesset_dir: Path,
    output_dir: Path,
    backup: bool = False,
) -> Dict[str, Any]:
    """Generate and validate datacard JSONs across all brain CSVs and seriessetJSONs."""
    csv_files = sorted(csv_dir.glob("*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"No CSV files found under {csv_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    grouped: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    skipped_csvs: List[str] = []
    brain_csv_counts: Dict[str, int] = {}

    for csv_path in csv_files:
        with csv_path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            cols = reader.fieldnames or []
            sid_col = next((c for c in cols if c and c.lower() == "seriessetid"), None)
            if not sid_col:
                skipped_csvs.append(csv_path.name)
                continue
            rows = list(reader)
        seen_ids = set()
        for raw_row in rows:
            row = _normalize_row(csv_path.name, raw_row)
            sid = _clean_text(row.get(sid_col))
            if not sid:
                continue
            grouped[sid][csv_path.name].append(row)
            seen_ids.add(sid)
        brain_csv_counts[csv_path.name] = len(seen_ids)

    # Include seriessetJSON-only brains so every seriesset<id>.json also gets a datacard
    ss_only_ids: List[str] = []
    if seriesset_dir.is_dir():
        for ss_path in sorted(seriesset_dir.glob("seriesset*.json")):
            sid = ss_path.stem[len("seriesset"):]
            if sid and sid not in grouped:
                grouped[sid] = {}
                ss_only_ids.append(sid)

    warnings: List[str] = []
    written = 0
    with_injections = 0

    for sid, rows_by_csv in sorted(grouped.items()):
        series_list = _load_series_list(seriesset_dir / f"seriesset{sid}.json")
        card = _build_datacard_entry(sid, rows_by_csv, series_list, warnings)
        if any(k.startswith("construct_") for k in card):
            with_injections += 1
        out_path = output_dir / f"seriesset{sid}_datacard.json"
        pipeline.write_json(out_path, card, backup=backup)
        written += 1

    return {
        "written": written,
        "withInjections": with_injections,
        "brainCsvs": len(brain_csv_counts),
        "skippedNonBrainCsvs": len(skipped_csvs),
        "seriessetJsonOnlyCount": len(ss_only_ids),
        "outputDir": str(output_dir),
        "warningCount": len(warnings),
        "warningsSample": warnings[:25],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate seriesset*_datacard.json files from all input_csv brain tables.")
    parser.add_argument("--csv-dir", type=Path, default=DEFAULT_CSV_DIR)
    parser.add_argument("--seriesset-dir", type=Path, default=DEFAULT_SERIESSET_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--backup", action="store_true", help="Create .bak backups when overwriting existing files.")
    args = parser.parse_args()

    summary = generate_all(
        csv_dir=args.csv_dir.expanduser().resolve(),
        seriesset_dir=args.seriesset_dir.expanduser().resolve(),
        output_dir=args.output_dir.expanduser().resolve(),
        backup=args.backup,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
