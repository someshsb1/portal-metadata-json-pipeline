#!/usr/bin/env python3
"""Generate brainviewer seriesset JSON files.

This is a config-driven replacement for the one-off MATLAB generators. It can:

  1. Generate a seriesset JSON for one brain/image directory.
  2. Scan mounted brain image roots and summarize filename/path patterns.

The generator intentionally uses only the Python standard library by default.
If Pillow or glymur is installed, it uses them for JP2 dimensions. Otherwise it
tries ImageMagick `identify`.
"""

from __future__ import annotations

import argparse
import copy
import getpass
import math
import os
import tempfile
import uuid
import fnmatch
import json
import logging
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_BACKEND_DIR = Path(
    "/home/ubuntu/portal/node-js-express-upload-download-files/"
    "resources/static/assets/seriessetJSON"
)

DEFAULT_METADATA = {
    "orientation": "sagittal",
    "species": "mouse",
    "bitdepth": 8,
    "thickness": 20,
    "nchannels": 3,
    "resx": 0.92,
    "resy": 0.92,
}

PRESETS = {
    "histology": {
        "series": [
            {
                "name": "IHC",
                "seriesID": 9,
                "match": {"regex": r"-(?:IHC|I)\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
            {
                "name": "HE",
                "seriesID": 8,
                "match": {"regex": r"-(?:HE|H)\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
            {
                "name": "Fluoro",
                "seriesID": 3,
                "bitdepth": 12,
                "match": {"regex": r"-F\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
            {
                "name": "Myelin",
                "seriesID": 2,
                "match": {"regex": r"-(?:My|M)\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
            {
                "name": "Nissl",
                "seriesID": 1,
                "match": {"regex": r"-N\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
            {
                "name": "C",
                "seriesID": 6,
                "match": {"regex": r"-C\d+[-_].*_lossy\.jp2$", "target": "name"},
                "sectionRegex": r"_(\d+)_lossy\.jp2$",
            },
        ]
    },
    "wavelengths": {
        "bitdepth": 16,
        "nchannels": 1,
        "orientation": "coronal",
        "series": [
            {
                "name": "DAPI",
                "seriesID": 1,
                "match": {"regex": r"(^|[^0-9])405([^0-9]|$)"},
                "sectionRegex": r"slice(\d+)|_(\d+)(?=\.[^.]+$)",
            },
            {
                "name": "FP",
                "seriesID": 2,
                "match": {"regex": r"(^|[^0-9])488([^0-9]|$)"},
                "sectionRegex": r"slice(\d+)|_(\d+)(?=\.[^.]+$)",
            },
            {
                "name": "Barcode 1",
                "seriesID": 3,
                "match": {"regex": r"(^|[^0-9])555([^0-9]|$)"},
                "sectionRegex": r"slice(\d+)|_(\d+)(?=\.[^.]+$)",
            },
            {
                "name": "Barcode 2",
                "seriesID": 4,
                "match": {"regex": r"(^|[^0-9])640([^0-9]|$)"},
                "sectionRegex": r"slice(\d+)|_(\d+)(?=\.[^.]+$)",
            },
        ]
    },
    "legacy": {
        "series": [
            {
                "name": "IHC",
                "seriesID": 9,
                "match": {"regex": r"-IHC\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
            {
                "name": "HE",
                "seriesID": 8,
                "match": {"regex": r"-HE\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
            {
                "name": "Fluoro",
                "seriesID": 3,
                "bitdepth": 12,
                "match": {"regex": r"-F\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
            {
                "name": "Myelin",
                "seriesID": 2,
                "match": {"regex": r"-(?:M|My)\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
            {
                "name": "Nissl",
                "seriesID": 1,
                "match": {"regex": r"-N\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
            {
                "name": "C",
                "seriesID": 6,
                "match": {"regex": r"-C\d+[-_]"},
                "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
            },
        ]
    },
    "stitched-channels": {
        "bitdepth": 16,
        "nchannels": 1,
        "orientation": "coronal",
        "series": [
            {
                "name": "Fluoro",
                "seriesID": 3,
                "match": {"regex": r"(^|/)?.*_ch03_slice\d+_stitched\.jp2$"},
                "sectionRegex": r"slice(\d+)_stitched\.jp2$",
            },
            {
                "name": "Nucleus stain",
                "seriesID": 1,
                "match": {"regex": r"(^|/)?.*_ch04_slice\d+_stitched\.jp2$"},
                "sectionRegex": r"slice(\d+)_stitched\.jp2$",
            },
        ],
    },
    "registered-human": {
        "orientation": "coronal",
        "species": "human",
        "series": [
            {
                "name": "HE",
                "seriesID": 8,
                "nchannels": 1,
                "match": {"regex": r"-ST_HEOS?-SE_\d+_"},
                "sectionRegex": r"-SE_(\d+)_(?:registered|lossless_registered|compressed(?:_registered)?)\.jp2$",
            },
            {
                "name": "Nissl",
                "seriesID": 1,
                "nchannels": 1,
                "match": {"regex": r"-ST_NIS(?:SL|L)?-SE_\d+_"},
                "sectionRegex": r"-SE_(\d+)_(?:registered|lossless_registered|compressed(?:_registered)?)\.jp2$",
            },
        ],
    },
    "stitchedimage-z": {
        "bitdepth": 8,
        "nchannels": 1,
        "orientation": "coronal",
        "series": [
            {
                "name": "Fluoro",
                "seriesID": 3,
                "match": {"regex": r"StitchedImage_Z\d+_L\d+(?:_lossy)?\.jp2$"},
                "sectionRegex": r"StitchedImage_Z(\d+)_L\d+(?:_lossy)?\.jp2$",
            }
        ],
    },
}

MAIN_HELP = """examples:
  python3 seriesset_pipeline.py generate --help
  python3 seriesset_pipeline.py scan-patterns --help
"""

GENERATE_HELP = """examples:
  # Legacy non-lossy histology files such as Hua35&34-F38-..._Hua34_1_0112.jp2
  python3 seriesset_pipeline.py generate \\
    --input /brainimg2/Hua34 \\
    --brain Hua34 \\
    --preset legacy \\
    --orientation coronal \\
    --species mouse \\
    --output seriessetHua34.json

  # Four-wavelength stitched files such as A5_405_slice0001_stitched.jp2
  python3 seriesset_pipeline.py generate \\
    --input /brainimg/A5 \\
    --brain A5 \\
    --preset wavelengths \\
    --orientation coronal \\
    --species mouse \\
    --place-backend \\
    --backup

  # ch03/ch04 stitched files such as A4_ch03_slice0001_stitched.jp2
  python3 seriesset_pipeline.py generate \\
    --input /brainimg6/A4 \\
    --brain A4 \\
    --preset stitched-channels \\
    --output seriessetA4.json

presets:
  histology          seriessetGenMul.m-style *_lossy.jp2 files
  legacy            older F/N/IHC/HE/My filename prefixes, with or without _lossy
  wavelengths       405/488/555/640 wavelength files
  stitched-channels ch03/ch04 stitched slice files
  registered-human  FB-style ST_HEOS/ST_NISL registered files
  stitchedimage-z   StitchedImage_Z###_L###.jp2 files, with or without _lossy
"""

SCAN_HELP = """examples:
  # Scan all standard mounts: /brainimg, /brainimg2, ..., /brainimg6
  python3 seriesset_pipeline.py scan-patterns \\
    --output seriesset_pattern_report.json

  # Scan one brain across the standard mounts
  python3 seriesset_pipeline.py scan-patterns \\
    --brain Hua34 \\
    --output seriesset_pattern_report_Hua34.json

  # Scan selected mounts with a larger sample per brain
  python3 seriesset_pipeline.py scan-patterns \\
    --mount /brainimg \\
    --mount /brainimg5 \\
    --max-files 20000 \\
    --output seriesset_pattern_report.json
"""


@dataclass
class ReadResult:
    width: int
    height: int
    reader: str


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate seriesset JSON files or inspect image filename patterns.",
        epilog=MAIN_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser(
        "generate",
        help="Generate a seriesset JSON.",
        description="Generate one seriesset JSON from an image directory.",
        epilog=GENERATE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    generate.add_argument(
        "--input",
        required=True,
        type=Path,
        help="Local brain image directory to scan, for example /brainimg2/Hua34.",
    )
    generate.add_argument(
        "--brain",
        required=True,
        help="Brain folder/name used in JSON paths and as seriessetID unless --seriesset-id is set.",
    )
    generate.add_argument("--seriesset-id", help="Override the seriessetID written in JSON.")
    generate.add_argument("--config", type=Path, help="JSON config file with custom series rules.")
    generate.add_argument(
        "--preset",
        choices=sorted(PRESETS),
        default="histology",
        help="Built-in series rules. Default: histology.",
    )
    generate.add_argument(
        "--web-root",
        help="Path prefix written inside JSON. Default: /brainimg/{brain}/.",
    )
    generate.add_argument(
        "--output",
        type=Path,
        help="Output JSON path. Default: ./seriesset{seriessetID}.json.",
    )
    generate.add_argument(
        "--backend-dir",
        type=Path,
        help=f"Backend output directory used with --place-backend. Default: {DEFAULT_BACKEND_DIR}.",
    )
    generate.add_argument(
        "--place-backend",
        action="store_true",
        help="Write directly into --backend-dir as seriesset{seriessetID}.json.",
    )
    generate.add_argument(
        "--backup",
        action="store_true",
        help="Before overwrite, create a timestamped .bak copy of an existing output file.",
    )
    generate.add_argument(
        "--top-level",
        choices=["array", "object", "auto"],
        default="array",
        help="JSON root shape. 'array' matches seriessetGenMul.m.",
    )
    generate.add_argument(
        "--log",
        type=Path,
        help="Failure log path. Default: a unique <output-stem>.<run-id>.failed.txt beside output.",
    )
    generate.add_argument(
        "--orientation",
        choices=["coronal", "sagittal", "transverse"],
        help="Override orientation metadata.",
    )
    generate.add_argument("--species", help="Override species metadata, for example mouse or human.")
    generate.add_argument("--bitdepth", type=int, help="Override bitdepth for every series.")
    generate.add_argument("--nchannels", type=int, help="Override default nchannels metadata.")
    generate.add_argument("--resx", type=float, help="Override X resolution metadata.")
    generate.add_argument("--resy", type=float, help="Override Y resolution metadata.")
    generate.add_argument("--thickness", type=float, help="Override section thickness metadata.")

    generate.add_argument("--allow-partial", action="store_true",
                          help="Write incomplete local output; returns exit code 3. Never allowed with --place-backend.")
    generate.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                          help="Intentionally exclude files by basename or relative path; repeatable.")
    generate.add_argument("--thumbnail-dir", type=Path,
                          help="Directory checked for thumbnails. Default: /brainimg/thumbnails/{brain}.")
    generate.add_argument("--thumbnail-mode", choices=("auto", "mapped"), default="auto",
                          help="auto selects existing PNG/JPG; mapped uses configured naming without existence checks.")
    generate.add_argument("--report", type=Path, help="Run report path; default is a unique file beside output.")

    generate.add_argument("--suppression-policy", type=Path, help="Optional JSON file containing suppression rules.")
    generate.add_argument("--suppression-series", help="Comma-separated series names targeted by CLI suppression options.")
    generate.add_argument("--suppression-all", action="store_true", help="Explicitly target all series with CLI suppression options.")
    generate.add_argument("--suppression-mode", choices=("allow", "deny"))
    generate.add_argument("--deny", help="Section numbers/ranges to deny, e.g. 12,14,300-360.")
    generate.add_argument("--allow", help="Section numbers/ranges to allow; empty string clears this list.")
    generate.add_argument("--hide", help="Set suppressed=true for section numbers/ranges.")
    generate.add_argument("--show", help="Set suppressed=false for section numbers/ranges.")
    generate.add_argument("--force-show", help="Set forceShow=true for section numbers/ranges.")
    generate.add_argument("--suppression-user", help="Audit user; defaults to current OS user.")

    scan = subparsers.add_parser(
        "scan-patterns",
        help="Summarize JP2 filename patterns.",
        description="Scan mounted brain image folders and summarize JP2 filename families.",
        epilog=SCAN_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    scan.add_argument(
        "--mount",
        action="append",
        type=Path,
        default=[],
        help="Mount root to scan. Can be repeated. Defaults to /brainimg through /brainimg6.",
    )
    scan.add_argument("--brain", help="Only scan this brain folder under each mount.")
    scan.add_argument(
        "--max-files",
        type=int,
        default=5000,
        help="Maximum JP2 files sampled per brain folder. Default: 5000.",
    )
    scan.add_argument("--output", type=Path, help="Write report JSON to this path.")

    args = parser.parse_args()
    configure_logging()

    try:
        if args.command == "generate":
            if args.output and args.place_backend:
                parser.error("--output and --place-backend are mutually exclusive")
            if args.allow_partial and args.place_backend:
                parser.error("--allow-partial cannot be used with --place-backend")
            return run_generate(args)
        if args.command == "scan-patterns":
            return run_scan_patterns(args)
    except (ValueError, OSError, re.error) as exc:
        logging.error("%s", exc)
        return 2

    parser.error(f"unknown command {args.command}")
    return 2


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def run_generate(args: argparse.Namespace) -> int:
    input_dir = args.input.resolve()
    if not input_dir.exists():
        raise SystemExit(f"Input directory does not exist: {input_dir}")
    if not input_dir.is_dir():
        raise SystemExit(f"Input path is not a directory: {input_dir}")

    config = build_config(args)
    suppression_rules = load_suppression_rules(args)
    seriesset_id = args.seriesset_id or config.get("seriessetID") or args.brain
    web_root = args.web_root or config.get("webRoot") or f"/brainimg/{args.brain}/"
    if not isinstance(seriesset_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", seriesset_id):
        raise ValueError("seriessetID must contain only letters, numbers, underscores, dots, or hyphens")
    if not isinstance(web_root, str) or not web_root.strip():
        raise ValueError("web root must be a nonempty string")

    thumbnail_dir = (args.thumbnail_dir or Path("/brainimg/thumbnails") / args.brain
                     if args.thumbnail_mode == "auto" else None)
    output = choose_output_path(args, seriesset_id)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
    report_path = args.report or output.with_name(f"{output.stem}.{run_id}.report.json")
    log_path = args.log or output.with_name(f"{output.stem}.{run_id}.failed.txt")
    destinations = [output.resolve(), report_path.resolve(), log_path.resolve()]
    if len(set(destinations)) != 3:
        raise ValueError("Output, report, and log must have different paths")
    if any(path.suffix.lower() == ".jp2" for path in destinations):
        raise ValueError("Output, report, and log cannot overwrite JP2 images")
    for source in (args.config, args.suppression_policy):
        if source and source.resolve() in destinations:
            raise ValueError("Output, report, and log cannot overwrite input configuration or policy")

    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".jp2")
    logging.info("Found %d JP2 files under %s", len(all_files), input_dir)
    records = {path: {"path": path.relative_to(input_dir).as_posix()} for path in all_files}
    exclusions = config.get("exclude", []) + args.exclude
    eligible = []
    for path in all_files:
        if any(glob_matches(path, input_dir, pattern) for pattern in exclusions):
            records[path].update(status="excluded", reason="explicit-exclusion")
        else:
            eligible.append(path)

    assignments = defaultdict(list)
    for index, series in enumerate(config["series"]):
        for path in match_series_files(eligible, input_dir, series):
            assignments[path].append(index)
    fatal = []
    for path in eligible:
        matches = assignments[path]
        if not matches:
            records[path].update(status="failed", reason="unmatched")
        elif len(matches) > 1:
            records[path].update(status="failed", reason="ambiguous-series",
                                 series=[config["series"][i]["name"] for i in matches])
            fatal.append(f"Ambiguous series assignment: {path}")

    series_objects = []
    for index, series in enumerate(config["series"]):
        groups = defaultdict(list)
        for path in eligible:
            if assignments[path] != [index]:
                continue
            records[path]["series"] = series["name"]
            number = parse_section_number(path.name, series.get("sectionRegex", r"_(\d+)(?=\.[^.]+$)"))
            if number is None or number < 1:
                records[path].update(status="failed", reason="invalid-section-number")
            else:
                records[path]["secnumber"] = number
                groups[number].append(path)
        selected = []
        for number, paths in groups.items():
            if len(paths) > 1:
                fatal.append(f"Duplicate section {number} in {series['name']}; explicitly exclude unwanted variants")
                for path in paths:
                    records[path].update(status="failed", reason="duplicate-section")
            else:
                selected.extend(paths)
        failed = []
        sections = build_sections(selected, input_dir, web_root, series, failed, thumbnail_dir)
        failures = {line.split("\t", 1)[0]: line.split("\t", 1)[1] for line in failed}
        for path in selected:
            reason = failures.get(str(path))
            records[path].update(status="failed" if reason else "included",
                                 **({"reason": reason} if reason else {}))
        if sections:
            series_objects.append(make_series_object(seriesset_id, web_root, config, series, sections))

    suppression_summary = []
    if suppression_rules and series_objects:
        try:
            suppression_summary = apply_suppression(series_objects, suppression_rules,
                                                     args.suppression_user or getpass.getuser())
        except ValueError as exc:
            fatal.append(str(exc))

    errors = [f"{path}\t{record['reason']}" for path, record in records.items() if record["status"] == "failed"]
    if not all_files:
        fatal.append("No JP2 files found")
    if not series_objects:
        fatal.append("No series had readable sections")
    if args.top_level == "object" and len(series_objects) != 1:
        fatal.append("--top-level object requires exactly one generated series")
    blocked = bool(fatal or (errors and not args.allow_partial))
    status = "blocked" if blocked else "partial" if errors else "complete"
    root_obj = (series_objects[0] if len(series_objects) == 1 and args.top_level in ("object", "auto")
                else series_objects)
    report = {"runID": run_id, "status": status, "output": str(output), "outputWritten": False,
              "input": str(input_dir), "effectiveConfig": config,
              "thumbnailMode": args.thumbnail_mode,
              "thumbnailDirectory": str(thumbnail_dir) if thumbnail_dir is not None else None,
              "counts": dict(Counter(record["status"] for record in records.values())),
              "discovered": len(all_files), "errors": fatal,
              "suppressionRules": suppression_rules, "suppression": suppression_summary,
              "files": list(records.values())}
    # Persist diagnostics before any attempt to replace the requested output.
    write_json(report_path, report, backup=False)
    if errors or args.log:
        write_failed_log(log_path, errors)
    if blocked:
        logging.error("Generation blocked: %s; %d failed files. Report: %s",
                      "; ".join(fatal) or "strict validation failed", len(errors), report_path)
        return 2
    try:
        write_json(output, root_obj, backup=args.backup or args.place_backend)
    except (OSError, ValueError) as exc:
        report.update(status="write-failed", errors=[str(exc)])
        write_json(report_path, report, backup=False)
        raise
    report["outputWritten"] = True
    write_json(report_path, report, backup=False)
    logging.info("Wrote %s (%s). Report: %s", output, status, report_path)
    return 3 if errors else 0


def build_config(args: argparse.Namespace) -> dict[str, Any]:
    config = copy.deepcopy(merge_dicts(DEFAULT_METADATA, PRESETS[args.preset]))
    if args.config:
        config = merge_dicts(config, read_json(args.config))

    if not isinstance(config.get("series"), list):
        raise ValueError("Config must define a series list")
    for key in ("orientation", "species", "bitdepth", "nchannels", "resx", "resy", "thickness"):
        value = getattr(args, key)
        if value is not None:
            config[key] = value
            for series in config.get("series", []):
                if isinstance(series, dict):
                    series[key] = value

    validate_config(config)
    return config


def merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        merged[key] = value
    return merged


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("Configuration must be a JSON object")
    return value


def validate_config(config: dict[str, Any]) -> None:
    series_list = config.get("series")
    if not isinstance(series_list, list) or not series_list:
        raise ValueError("Config must define a nonempty series list")
    for key in ("webRoot", "seriessetID"):
        if key in config and (not isinstance(config[key], str) or not config[key].strip()):
            raise ValueError(f"{key} must be a nonempty string")
    excludes = config.get("exclude", [])
    if not isinstance(excludes, list) or any(not isinstance(x, str) or not x for x in excludes):
        raise ValueError("exclude must be a list of nonempty glob strings")
    ids, names = set(), set()
    for series in series_list:
        if not isinstance(series, dict):
            raise ValueError("Each series must be an object")
        name, sid = series.get("name"), series.get("seriesID")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each series needs a nonempty name")
        if type(sid) is not int or sid < 1 or sid in ids or name.casefold() in names:
            raise ValueError(f"Series {name}: IDs must be positive integers; names and IDs must be unique")
        ids.add(sid)
        names.add(name.casefold())
        if "thumbnail" in series:
            thumbnail = series["thumbnail"]
            if not isinstance(thumbnail, dict) or set(thumbnail) != {"regex", "replacement"}:
                raise ValueError(f"Series {name}: thumbnail requires exactly regex and replacement")
            if not isinstance(thumbnail["regex"], str) or not thumbnail["regex"]:
                raise ValueError(f"Series {name}: thumbnail.regex must be nonempty")
            if not isinstance(thumbnail["replacement"], str) or not thumbnail["replacement"]:
                raise ValueError(f"Series {name}: thumbnail.replacement must be nonempty")
            re.compile(thumbnail["regex"], re.IGNORECASE).sub(thumbnail["replacement"], "")
        if "visibilityPolicy" in series:
            validate_visibility_policy(series["visibilityPolicy"], f"Series {name}")
        if "colorPreset" in series:
            validate_color_preset(series["colorPreset"], f"Series {name}")
        effective = {**config, **series}
        if effective.get("orientation") not in ("coronal", "sagittal", "transverse"):
            raise ValueError(f"Series {name}: invalid orientation")
        if not isinstance(effective.get("species"), str) or not effective["species"].strip():
            raise ValueError(f"Series {name}: species is required")
        for key in ("bitdepth", "nchannels", "resx", "resy", "thickness"):
            value = effective.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Series {name}: {key} must be finite and positive")
            if key in ("bitdepth", "nchannels") and type(value) is not int:
                raise ValueError(f"Series {name}: {key} must be an integer")
        rule = series.get("match")
        if not isinstance(rule, dict) or not (rule.get("glob") or rule.get("regex")):
            raise ValueError(f"Series {name}: match requires glob or regex")
        if rule.get("target", "path") not in ("path", "name"):
            raise ValueError(f"Series {name}: match target must be name or path")
        if "ignoreCase" in rule and type(rule["ignoreCase"]) is not bool:
            raise ValueError(f"Series {name}: ignoreCase must be boolean")
        for key in ("glob", "regex"):
            if key in rule and (not isinstance(rule[key], str) or not rule[key]):
                raise ValueError(f"Series {name}: {key} must be a nonempty string")
        if rule.get("regex"):
            re.compile(rule["regex"])
        section_regex = series.get("sectionRegex", r"_(\d+)(?=\.[^.]+$)")
        if not isinstance(section_regex, str) or not section_regex:
            raise ValueError(f"Series {name}: sectionRegex must be a nonempty string")
        re.compile(section_regex)


def section_tokens(value: Any) -> list[int | str]:
    if isinstance(value, str):
        value = [token.strip() for token in value.split(",") if token.strip()]
    if not isinstance(value, list):
        raise ValueError("Suppression sections must be a list or comma-separated string")
    validate_visibility_policy({"mode": "allow", "deny": value}, "Suppression rule")
    return copy.deepcopy(value)


def matches_section(number: int, tokens: list[int | str]) -> bool:
    # Compare intervals directly instead of expanding potentially huge ranges.
    for token in tokens:
        parts = str(token).strip().split("-")
        low, high = int(parts[0]), int(parts[-1])
        if min(low, high) <= number <= max(low, high):
            return True
    return False


def load_suppression_rules(args: argparse.Namespace) -> list[dict[str, Any]]:
    rules = []
    if args.suppression_policy:
        policy = read_json(args.suppression_policy)
        if set(policy) != {"rules"} or not isinstance(policy["rules"], list) or not policy["rules"]:
            raise ValueError("Suppression policy requires a nonempty rules list")
        rules = copy.deepcopy(policy["rules"])
    actions = {key: getattr(args, key) for key in ("allow", "deny", "hide", "show")
               if getattr(args, key) is not None}
    if args.force_show is not None:
        actions["forceShow"] = args.force_show
    if args.suppression_mode:
        actions["mode"] = args.suppression_mode
    if actions:
        if bool(args.suppression_series) == bool(args.suppression_all):
            raise ValueError("CLI suppression needs --suppression-series or --suppression-all, exclusively")
        actions.update({"allSeries": True} if args.suppression_all else
                       {"matchSeriestype": args.suppression_series})
        rules.append(actions)
    elif args.suppression_series or args.suppression_all:
        raise ValueError("Suppression target supplied without an action")
    allowed = {"matchSeriestype", "matchSeriesID", "allSeries", "mode", "allow", "deny",
               "hide", "show", "forceShow", "flag", "note"}
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) - allowed:
            raise ValueError("Suppression rule contains unsupported fields")
        if "allSeries" in rule and type(rule["allSeries"]) is not bool:
            raise ValueError("allSeries must be boolean")
        targets = []
        for key in ("matchSeriestype", "matchSeriesID"):
            if key in rule:
                raw = rule[key]
                if isinstance(raw, str):
                    raw = [item.strip() for item in raw.split(",") if item.strip()]
                if not isinstance(raw, list) or not raw or any(type(v) not in (str, int) or not str(v).strip() for v in raw):
                    raise ValueError(f"Suppression {key} must contain target names/IDs")
                rule[key] = [str(v) for v in raw]
                targets.append(key)
        if (not targets and not rule.get("allSeries")) or (targets and rule.get("allSeries")):
            raise ValueError("Suppression needs a target selector or allSeries=true, exclusively")
        if "mode" in rule and rule["mode"] not in ("allow", "deny"):
            raise ValueError("Suppression mode must be allow or deny")
        if not set(rule).intersection({"mode", "allow", "deny", "hide", "show", "forceShow", "flag", "note"}):
            raise ValueError("Suppression rule needs an action")
        for key in ("allow", "deny", "hide", "show", "forceShow"):
            if key in rule:
                rule[key] = section_tokens(rule[key])
        for key in ("flag", "note"):
            if key in rule and not isinstance(rule[key], str):
                raise ValueError(f"Suppression {key} must be a string")
    return rules


def apply_suppression(series_list: list[dict[str, Any]], rules: list[dict[str, Any]], user: str) -> list[dict[str, Any]]:
    summary = []
    for index, rule in enumerate(rules, 1):
        selected = [series for series in series_list
                    if ("matchSeriestype" not in rule or series["seriestypeName"].casefold() in
                        [v.casefold() for v in rule["matchSeriestype"]])
                    and ("matchSeriesID" not in rule or str(series["seriesID"]) in rule["matchSeriesID"])]
        if not selected:
            raise ValueError(f"Suppression rule {index} matched no generated series")
        for series in selected:
            policy = series.setdefault("visibilityPolicy", {"mode": "allow", "allow": [], "deny": []})
            for key in ("mode", "allow", "deny"):
                if key in rule:
                    policy[key] = copy.deepcopy(rule[key])
            changed_sections = 0
            for section in series["sectionlist"]["section"]:
                number = section["secnumber"]
                before = copy.deepcopy(section)
                for key, field, value in (("hide", "suppressed", True), ("show", "suppressed", False),
                                          ("forceShow", "forceShow", True)):
                    if key in rule and matches_section(number, rule[key]):
                        section[field] = value
                # As in the original CLI, flag/note apply to all sections of matched series.
                if "flag" in rule:
                    flags = section.setdefault("flags", [])
                    if rule["flag"] not in flags:
                        flags.append(rule["flag"])
                if "note" in rule:
                    section["note"] = rule["note"]
                changed_sections += section != before
            policy["updatedBy"] = user
            policy["updatedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            validate_visibility_policy(policy, f"Series {series['seriestypeName']}")
            summary.append({"rule": index, "seriesID": series["seriesID"],
                            "series": series["seriestypeName"], "annotatedSections": changed_sections})
    return summary


def validate_visibility_policy(value: Any, context: str) -> None:
    """Check policy structure without interpreting frontend visibility semantics."""
    prefix = f"{context}: visibilityPolicy"
    if not isinstance(value, dict):
        raise ValueError(f"{prefix} must be an object")
    if value.get("mode") not in ("allow", "deny"):
        raise ValueError(f"{prefix}.mode must be 'allow' or 'deny'")
    for key in ("allow", "deny"):
        if key not in value:
            continue
        numbers = value[key]
        if not isinstance(numbers, list):
            raise ValueError(f"{prefix}.{key} must be a list")
        for token in numbers:
            # Preserve tokens and range direction; the viewer interprets them.
            valid = type(token) is int and token >= 0
            if isinstance(token, str):
                valid = re.fullmatch(r"\d+(?:\s*-\s*\d+)?", token.strip()) is not None
            if not valid:
                raise ValueError(f"{prefix}.{key}: invalid section token {token!r}")
    for key in ("updatedAt", "updatedBy"):
        if key in value and not isinstance(value[key], str):
            raise ValueError(f"{prefix}.{key} must be a string")
    # Preserve additional JSON policy metadata without guessing its semantics.
    json.dumps(value, allow_nan=False)


def validate_color_preset(value: Any, context: str) -> None:
    """Validate grayscale and RGB layouts verified against portal pilot JSONs."""
    prefix = f"{context}: colorPreset"
    if not isinstance(value, dict):
        raise ValueError(f"{prefix} must be an object")
    mode = value.get("mode")
    if mode == "grayscale":
        channels = ("gray",)
    elif mode == "rgb":
        channels = ("red", "green", "blue")
    else:
        raise ValueError(f"{prefix}.mode must be 'grayscale' or 'rgb'")
    if set(value) != {"mode", "gamma", *channels}:
        raise ValueError(f"{prefix} requires exactly mode, gamma, and {', '.join(channels)}")
    gamma = value["gamma"]
    if type(gamma) not in (int, float) or not math.isfinite(gamma) or gamma <= 0:
        raise ValueError(f"{prefix}.gamma must be finite and positive")
    for channel in channels:
        bounds = value[channel]
        if not isinstance(bounds, dict) or set(bounds) != {"min", "max"}:
            raise ValueError(f"{prefix}.{channel} requires exactly min and max")
        for key in ("min", "max"):
            number = bounds[key]
            if type(number) not in (int, float) or not math.isfinite(number):
                raise ValueError(f"{prefix}.{channel}.{key} must be a finite number")
        if bounds["min"] >= bounds["max"]:
            raise ValueError(f"{prefix}.{channel}.min must be less than max")


def choose_output_path(args: argparse.Namespace, seriesset_id: str) -> Path:
    if args.place_backend:
        backend_dir = args.backend_dir or DEFAULT_BACKEND_DIR
        return backend_dir / f"seriesset{seriesset_id}.json"
    if args.output:
        return args.output
    return Path.cwd() / f"seriesset{seriesset_id}.json"


def glob_matches(path: Path, root: Path, pattern: str, ignore_case: bool = True) -> bool:
    name, rel = path.name, path.relative_to(root).as_posix()
    if ignore_case:
        name, rel, pattern = name.casefold(), rel.casefold(), pattern.casefold()
    return fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(rel, pattern)


def match_series_files(files: list[Path], root: Path, series_config: dict[str, Any]) -> list[Path]:
    match = series_config.get("match", {})
    glob_pattern = match.get("glob")
    regex_pattern = match.get("regex")
    flags = 0 if match.get("ignoreCase") is False else re.IGNORECASE
    path_regex = re.compile(regex_pattern, flags) if regex_pattern else None

    matched = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        name = path.name

        target = name if match.get("target") == "name" else rel
        checks = []
        if glob_pattern:
            if match.get("target") == "name":
                checks.append(fnmatch.fnmatchcase(name.casefold() if flags else name,
                                                  glob_pattern.casefold() if flags else glob_pattern))
            else:
                checks.append(glob_matches(path, root, glob_pattern, bool(flags)))
        if path_regex:
            checks.append(bool(path_regex.search(target)))
        is_match = bool(checks) and all(checks)

        if is_match:
            matched.append(path)

    return sorted(matched, key=lambda p: p.relative_to(root).as_posix())


def build_sections(
    files: list[Path],
    root: Path,
    web_root: str,
    series_config: dict[str, Any],
    failed: list[str],
    thumbnail_dir: Path | None = None,
) -> list[dict[str, Any]]:
    sections = []
    section_regex = series_config.get("sectionRegex", r"_(\d+)(?=\.[^.]+$)")

    for path in files:
        secnumber = parse_section_number(path.name, section_regex)
        if secnumber is None:
            failed.append(f"{path}\tsection-number-not-found")
            logging.warning("Skipping %s: could not parse section number", path)
            continue

        dims = read_dimensions(path)
        if dims is None or type(dims.width) is not int or type(dims.height) is not int or min(dims.width, dims.height) <= 0:
            failed.append(f"{path}\tdimensions-unreadable")
            logging.warning("Skipping %s: could not read dimensions", path)
            continue

        rel = path.relative_to(root).as_posix()
        imgfname = join_web_path(web_root, rel)
        if thumbnail_dir is not None:
            # Physical thumbnails are flat; JSON retains the logical image prefix.
            filename = find_thumbnail(path, thumbnail_dir)
            if filename is None:
                failed.append(f"{path}\tthumbnail-not-found-in:{thumbnail_dir}")
                continue
            thumbname = imgfname.rsplit("/", 1)[0] + "/" + filename
        else:
            thumbnail = series_config.get("thumbnail", {"regex": r"\.jp2$", "replacement": ".jpg"})
            thumbname, replacements = re.subn(thumbnail["regex"], thumbnail["replacement"],
                                              imgfname, flags=re.IGNORECASE)
            if replacements != 1 or not thumbname.strip() or thumbname == imgfname:
                failed.append(f"{path}\tthumbnail-rule-must-change-exactly-one-match")
                continue
        sections.append(
            {
                "imgfname": imgfname,
                "thumbname": thumbname,
                "secnumber": secnumber,
                "height": dims.height,
                "width": dims.width,
            }
        )

    return sorted(sections, key=lambda item: item["secnumber"])


def find_thumbnail(image: Path, directory: Path) -> str | None:
    """Prefer PNG, then JPG; accept names with or without trailing _lossy."""
    stem = image.stem
    plain = re.sub(r"_lossy$", "", stem, flags=re.IGNORECASE)
    for extension in (".png", ".jpg"):
        for base in dict.fromkeys((plain, stem)):
            candidate = directory / (base + extension)
            if candidate.is_file():
                return candidate.name
    return None


def parse_section_number(filename: str, section_regex: str) -> int | None:
    match = re.search(section_regex, filename, flags=re.IGNORECASE)
    if not match:
        return None

    for group in match.groups() or (match.group(0),):
        if group:
            try:
                return int(group)
            except ValueError:
                return None
    return None


def read_dimensions(path: Path) -> ReadResult | None:
    for reader in (read_dimensions_pillow, read_dimensions_glymur, read_dimensions_identify):
        result = reader(path)
        if result is not None:
            return result
    return None


def read_dimensions_pillow(path: Path) -> ReadResult | None:
    try:
        from PIL import Image
    except ImportError:
        return None

    try:
        with Image.open(path) as image:
            width, height = image.size
            return ReadResult(width=width, height=height, reader="Pillow")
    except Exception:
        return None


def read_dimensions_glymur(path: Path) -> ReadResult | None:
    try:
        import glymur
    except ImportError:
        return None

    try:
        image = glymur.Jp2k(str(path))
        height, width = image.shape[:2]
        return ReadResult(width=int(width), height=int(height), reader="glymur")
    except Exception:
        return None


def read_dimensions_identify(path: Path) -> ReadResult | None:
    if shutil.which("identify") is None:
        return None

    try:
        completed = subprocess.run(
            ["identify", "-format", "%w %h", str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except Exception:
        return None

    parts = completed.stdout.strip().split()
    if len(parts) != 2:
        return None
    try:
        return ReadResult(width=int(parts[0]), height=int(parts[1]), reader="identify")
    except ValueError:
        return None


def make_series_object(
    seriesset_id: str,
    web_root: str,
    defaults: dict[str, Any],
    series_config: dict[str, Any],
    sections: list[dict[str, Any]],
) -> dict[str, Any]:
    result = {
        "seriessetID": seriesset_id,
        "seriestypeName": series_config["name"],
        "seriesID": int(series_config["seriesID"]),
        "orientation": series_config.get("orientation", defaults["orientation"]),
        "species": series_config.get("species", defaults["species"]),
        "bitdepth": int(series_config.get("bitdepth", defaults["bitdepth"])),
        "thickness": series_config.get("thickness", defaults["thickness"]),
        "nchannels": int(series_config.get("nchannels", defaults["nchannels"])),
        "postfilepath": ensure_trailing_slash(web_root),
        "resx": float(series_config.get("resx", defaults["resx"])),
        "resy": float(series_config.get("resy", defaults["resy"])),
        "sectionlist": {"section": sections},
    }

    if "colorPreset" in series_config:
        validate_color_preset(series_config["colorPreset"], f"Series {series_config['name']}")
        result["colorPreset"] = copy.deepcopy(series_config["colorPreset"])
    if "visibilityPolicy" in series_config:
        validate_visibility_policy(series_config["visibilityPolicy"], f"Series {series_config['name']}")
        result["visibilityPolicy"] = copy.deepcopy(series_config["visibilityPolicy"])
    return result


def join_web_path(root: str, rel: str) -> str:
    return f"{ensure_trailing_slash(root)}{rel.lstrip('/')}"


def ensure_trailing_slash(value: str) -> str:
    return value if value.endswith("/") else f"{value}/"


def atomic_write(path: Path, text: str, backup: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            shutil.copymode(path, temporary)
            if backup:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
                backup_path = path.with_name(f"{path.name}.{stamp}.bak")
                shutil.copy2(path, backup_path)
                logging.info("Backed up existing JSON to %s", backup_path)
        else:
            # NamedTemporaryFile is private by default; backend files must be readable.
            temporary.chmod(0o644)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, obj: Any, backup: bool) -> None:
    # Serialize completely before touching the destination. Reject NaN/Infinity.
    text = json.dumps(obj, indent=2, allow_nan=False) + "\n"
    atomic_write(path, text, backup)


def write_failed_log(path: Path, failed: list[str]) -> None:
    atomic_write(path, "".join(f"{line}\n" for line in failed))


def run_scan_patterns(args: argparse.Namespace) -> int:
    mounts = args.mount or [Path(f"/brainimg{i}") for i in ["", "2", "3", "4", "5", "6"]]
    report: dict[str, Any] = {}

    for mount in mounts:
        if not mount.exists():
            logging.warning("Skipping missing mount: %s", mount)
            continue

        brains = [mount / args.brain] if args.brain else [p for p in mount.iterdir() if p.is_dir()]
        for brain_dir in brains:
            if not brain_dir.exists() or not brain_dir.is_dir():
                continue
            key = str(brain_dir)
            report[key] = summarize_brain_dir(brain_dir, max_files=args.max_files)
            logging.info(
                "%s: sampled %d JP2 files",
                brain_dir,
                report[key]["sampledFileCount"],
            )

    if args.output:
        write_json(args.output, report, backup=False)
        logging.info("Wrote %s", args.output)
    else:
        print(json.dumps(report, indent=2))

    return 0


def summarize_brain_dir(brain_dir: Path, max_files: int) -> dict[str, Any]:
    files = []
    for path in brain_dir.rglob("*.jp2"):
        files.append(path)
        if len(files) >= max_files:
            break

    filename_shapes = Counter(shape_filename(path.name) for path in files)
    filename_families = Counter(classify_filename(path.name) for path in files)
    parent_dirs = Counter(path.parent.relative_to(brain_dir).as_posix() for path in files)
    wavelengths = defaultdict(int)

    for path in files:
        rel = path.relative_to(brain_dir).as_posix()
        for wave in ("405", "488", "555", "640"):
            if re.search(rf"(^|[^0-9]){wave}([^0-9]|$)", rel):
                wavelengths[wave] += 1

    return {
        "sampledFileCount": len(files),
        "filenameFamilies": filename_families.most_common(20),
        "filenameShapes": filename_shapes.most_common(20),
        "parentDirs": parent_dirs.most_common(20),
        "wavelengthCounts": dict(sorted(wavelengths.items())),
        "examples": [path.relative_to(brain_dir).as_posix() for path in files[:50]],
    }


def shape_filename(filename: str) -> str:
    shaped = re.sub(r"\d+", "{n}", filename)
    shaped = re.sub(r"[A-Za-z]+", "{a}", shaped)
    shaped = re.sub(r"\{a\}(?:\{a\})+", "{a}", shaped)
    shaped = re.sub(r"\{n\}(?:\{n\})+", "{n}", shaped)
    return shaped


def classify_filename(filename: str) -> str:
    checks = [
        ("legacy_triplet_lossy", r".+-[A-Z]+\d+-\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}_.+_\d+_\d+_lossy\.jp2$"),
        ("legacy_triplet", r".+-[A-Z]+\d+-\d{4}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}_.+_\d+_\d+\.jp2$"),
        ("stitched_channel_slice", r".+_ch\d+_slice\d+_stitched\.jp2$"),
        ("wavelength_slice", r".+_(?:405|488|555|640)_slice\d+_stitched\.jp2$"),
        ("stitchedimage_z_l", r"StitchedImage_Z\d+_L\d+(?:_lossy)?\.jp2$"),
        ("registered_sl_st_se", r".+-SL_\d+-ST_[A-Z0-9]+-SE_\d+_(?:compressed|lossless|registered).*\.jp2$"),
        ("fp_or_p_number", r"(?:FP|P)_\d+\.jp2$"),
        ("whole_slide", r".+_WholeSlide_\d+\.jp2$"),
        ("number_only", r"\d+\.jp2$"),
    ]
    for name, pattern in checks:
        if re.match(pattern, filename, flags=re.IGNORECASE):
            return name
    return "other"


if __name__ == "__main__":
    sys.exit(main())
