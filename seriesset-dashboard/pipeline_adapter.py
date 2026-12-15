"""Dashboard adapter wrapping seriesset_pipeline for internal NFS workflows.

Reuses seriesset_pipeline's validation, path joining, and atomic JSON writing
without altering BrainViewer JSON schemas or paths.
"""

from __future__ import annotations

import concurrent.futures
import copy
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from collections import Counter, defaultdict
from typing import Any, Callable, Dict, List, Optional, Tuple


REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "seriesset-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import seriesset_pipeline as pipeline  # noqa: E402


DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
REPO_SERIESSET_JSON_DIR = REPO_ROOT / "seriessetJSON"

HISTOLOGY_SECTION_REGEX = r"_(\d+)(?:_(?:lossy|lossless|registered|compressed))+\.jp2$|_(\d+)\.jp2$"

SMART_SERIES_FAMILIES: Dict[str, List[Dict[str, Any]]] = {
    "histology": [
        {
            "name": "IHC", "seriesID": 9, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"-(?:IHC|I)\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
        {
            "name": "HE", "seriesID": 8, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"-(?:H&E|HE|H)\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
        {
            "name": "Fluoro", "seriesID": 3, "bitdepth": 16, "nchannels": 3, "orientation": "coronal",
            "regex": r"-F\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
        {
            "name": "Myelin", "seriesID": 2, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"-(?:My|M)\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
        {
            "name": "Nissl", "seriesID": 1, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"-N\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
        {
            "name": "C", "seriesID": 6, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"-C\d+[-_]",
            "sectionRegex": HISTOLOGY_SECTION_REGEX,
        },
    ],
    "stp": [
        {
            "name": "STP", "seriesID": 5, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"StitchedImage_Z\d+_L\d+(?:_(?:lossy|lossless))?\.jp2$",
            "sectionRegex": r"StitchedImage_Z(\d+)_L\d+(?:_(?:lossy|lossless))?\.jp2$",
        },
    ],
    "wavelengths": [
        {
            "name": "DAPI", "seriesID": 1, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"(^|[^0-9])405([^0-9]|$)",
            "sectionRegex": r"slice(\d+)|_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "FP", "seriesID": 2, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"(^|[^0-9])488([^0-9]|$)",
            "sectionRegex": r"slice(\d+)|_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "Barcode 1", "seriesID": 3, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"(^|[^0-9])555([^0-9]|$)",
            "sectionRegex": r"slice(\d+)|_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "Barcode 2", "seriesID": 4, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"(^|[^0-9])640([^0-9]|$)",
            "sectionRegex": r"slice(\d+)|_(\d+)(?:_lossy)?\.jp2$",
        },
    ],
    "stitched-channels": [
        {
            "name": "Fluoro", "seriesID": 3, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"_(?:ch03_(?:slice\d+_stitched|stitched_\d+)|FP_slice\d+_stitched)(?:_lossy)?\.jp2$",
            "sectionRegex": r"(?:slice|stitched_)(\d+)(?:_stitched)?(?:_lossy)?\.jp2$",
        },
        {
            "name": "Nucleus stain", "seriesID": 1, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"_ch04_(?:slice\d+_stitched|stitched_\d+)(?:_lossy)?\.jp2$",
            "sectionRegex": r"(?:slice|stitched_)(\d+)(?:_stitched)?(?:_lossy)?\.jp2$",
        },
    ],
    "registered-human": [
        {
            "name": "HE", "seriesID": 8, "bitdepth": 8, "nchannels": 1, "orientation": "coronal", "species": "human",
            "regex": r"-ST_HEOS?-SE_\d+_",
            "sectionRegex": r"-SE_(\d+)_(?:registered|lossless_registered|compressed(?:_registered)?)\.jp2$",
        },
        {
            "name": "Nissl", "seriesID": 1, "bitdepth": 8, "nchannels": 1, "orientation": "coronal", "species": "human",
            "regex": r"-ST_NIS(?:SL|L)?-SE_\d+_",
            "sectionRegex": r"-SE_(\d+)_(?:registered|lossless_registered|compressed(?:_registered)?)\.jp2$",
        },
    ],
    "whole-slide": [
        {
            "name": "Thionine", "seriesID": 1, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"_Thionine_WholeSlide_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"_WholeSlide_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "HE", "seriesID": 8, "bitdepth": 8, "nchannels": 3, "orientation": "coronal",
            "regex": r"_HE_WholeSlide_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"_WholeSlide_(\d+)(?:_lossy)?\.jp2$",
        },
    ],
    "fp-barcode": [
        {
            "name": "Fluoro", "seriesID": 1, "bitdepth": 16, "nchannels": 1, "orientation": "coronal",
            "regex": r"^(?:FP|P)_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"^(?:FP|P)_(\d+)(?:_lossy)?\.jp2$",
        },
    ],
    "zebrafinch": [
        {
            "name": "Nissl", "seriesID": 1, "bitdepth": 8, "nchannels": 3, "orientation": "coronal", "species": "zebrafinch",
            "regex": r"_Nissl_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "Myelin", "seriesID": 2, "bitdepth": 8, "nchannels": 3, "orientation": "coronal", "species": "zebrafinch",
            "regex": r"_Myelin_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "Cholera Toxin B", "seriesID": 101, "bitdepth": 8, "nchannels": 3, "orientation": "coronal", "species": "zebrafinch",
            "regex": r"_(?:CTb|Sag)_\d+(?:_lossy)?\.jp2$",
            "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
        },
        {
            "name": "Immunohistochemistry", "seriesID": 1, "bitdepth": 8, "nchannels": 3, "orientation": "coronal", "species": "zebrafinch",
            "regex": r"(?:Converted_\d+_R\d+_C\d+_|_(?:TH|Chat|ChAT)(?:[\d_-]|$)).*\.jp2$",
            "sectionRegex": r"_(\d+)(?:_lossy)?\.jp2$",
        },
    ],
}


def default_color_preset(nchannels: int, bitdepth: int, rgb_max: int = 255) -> Dict[str, Any]:
    """Return standard BrainViewer colorPreset matching seriessetJSON/ conventions."""
    if nchannels == 1:
        max_val = 2000 if bitdepth >= 12 else 255
        return {"mode": "grayscale", "gamma": 1, "gray": {"min": 0, "max": max_val}}
    return {
        "mode": "rgb",
        "gamma": 1,
        "red": {"min": 0, "max": rgb_max},
        "green": {"min": 0, "max": rgb_max},
        "blue": {"min": 0, "max": rgb_max},
    }


def parse_jp2_header_info(data: bytes) -> Optional[Dict[str, Any]]:
    """Fast ISO-15444-1 JP2 ihdr / raw J2K SIZ header parser (width, height, nchannels, bitdepth)."""
    if len(data) < 24:
        return None

    if data[:12] == b"\x00\x00\x00\x0cjP  \r\n\x87\n":
        pos = 12
        limit = len(data)
        while pos + 8 <= limit:
            box_len, box_type = struct.unpack(">I4s", data[pos:pos + 8])
            hdr = 8
            if box_len == 0:
                box_len = limit - pos
            elif box_len == 1:
                if pos + 16 > limit:
                    break
                box_len = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
                hdr = 16
            if box_len < hdr:
                break
            if box_type == b"jp2h":
                end_jp2h = min(limit, pos + box_len)
                ipos = pos + hdr
                while ipos + 8 <= end_jp2h:
                    ilen, itype = struct.unpack(">I4s", data[ipos:ipos + 8])
                    if ilen < 8:
                        break
                    if itype == b"ihdr" and ipos + 19 <= end_jp2h:
                        height, width, nc, bpc = struct.unpack(">IIHB", data[ipos + 8:ipos + 19])
                        if width > 0 and height > 0:
                            bitdepth = None if bpc == 255 else (bpc & 0x7F) + 1
                            return {
                                "width": int(width),
                                "height": int(height),
                                "nchannels": int(nc) if nc > 0 else None,
                                "bitdepth": int(bitdepth) if bitdepth and bitdepth > 0 else None,
                            }
                        return None
                    ipos += ilen
            pos += box_len

    if data[:4] == b"\xff\x4f\xff\x51" and len(data) >= 42:
        xsiz, ysiz, xosiz, yosiz = struct.unpack(">IIII", data[8:24])
        width = xsiz - xosiz
        height = ysiz - yosiz
        csiz = struct.unpack(">H", data[40:42])[0]
        bitdepth = (data[42] & 0x7F) + 1 if len(data) >= 43 else None
        if width > 0 and height > 0:
            return {
                "width": int(width),
                "height": int(height),
                "nchannels": int(csiz) if csiz > 0 else None,
                "bitdepth": int(bitdepth) if bitdepth and bitdepth > 0 else None,
            }

    return None


def read_jp2_header_info(path: Path) -> Optional[Dict[str, Any]]:
    """Read width, height, nchannels, and bitdepth from a JP2 header when available."""
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
    except OSError:
        return None
    return parse_jp2_header_info(head)


def read_dimensions_jp2_header(path: Path) -> Optional[pipeline.ReadResult]:
    """Read JP2 dimensions directly from the first 4KB header without subprocesses."""
    info = read_jp2_header_info(path)
    if info is None:
        return None
    return pipeline.ReadResult(width=info["width"], height=info["height"], reader="jp2-header")


def read_dimensions_kdu(path: Path) -> Optional[pipeline.ReadResult]:
    """Read JP2 dimensions with Kakadu kdu_jp2info if installed."""
    if shutil.which("kdu_jp2info") is None:
        return None
    try:
        completed = subprocess.run(
            ["kdu_jp2info", "-i", str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return None

    output = completed.stdout + "\n" + completed.stderr
    match_xy = re.search(r"width\s*=\s*(\d+)\s*,\s*height\s*=\s*(\d+)", output, re.IGNORECASE)
    if match_xy:
        return pipeline.ReadResult(int(match_xy.group(1)), int(match_xy.group(2)), "kdu_jp2info")
    match_dims = re.search(r"dimensions\s*[:=]\s*(\d+)\s*[xX,]\s*(\d+)", output, re.IGNORECASE)
    if match_dims:
        return pipeline.ReadResult(int(match_dims.group(1)), int(match_dims.group(2)), "kdu_jp2info")
    match_siz = re.search(r"Xsiz\s*=\s*(\d+).*?Ysiz\s*=\s*(\d+)", output, re.IGNORECASE | re.DOTALL)
    if match_siz:
        return pipeline.ReadResult(int(match_siz.group(1)), int(match_siz.group(2)), "kdu_jp2info")
    return None


def read_dimensions_fast(path: Path) -> Optional[pipeline.ReadResult]:
    """Read JP2 dimensions via 4KB header parser first, then Pillow/glymur/identify/kdu."""
    result = read_dimensions_jp2_header(path)
    if result is not None:
        return result
    result = pipeline.read_dimensions(path)
    if result is not None:
        return result
    return read_dimensions_kdu(path)


def default_mount_candidates() -> List[str]:
    """Return plausible internal mount roots and workspace sample paths."""
    candidates = [
        "/nfs/data/main",
        "/nfs/data",
        "/nfs",
        "/brainimg",
        "/brainimg2",
        "/brainimg3",
        "/brainimg4",
        "/brainimg5",
        "/brainimg6",
        "/brainimg7",
        "/mnt",
        str(REPO_SERIESSET_JSON_DIR),
        str(REPO_ROOT),
    ]
    seen: List[str] = []
    for item in candidates:
        if item not in seen:
            seen.append(item)
    return seen


def get_bootstrap_info() -> Dict[str, Any]:
    """Return dashboard defaults for the UI."""
    return {
        "defaultOutputDir": str(DEFAULT_OUTPUT_DIR),
        "defaultDatacardDir": str(DEFAULT_OUTPUT_DIR),
        "defaultUser": getpass.getuser(),
        "mountCandidates": default_mount_candidates(),
    }


def browse_directory(path_str: Optional[str] = None) -> Dict[str, Any]:
    """Inspect a local/NFS directory for subdirectories and JP2 counts."""
    if not path_str:
        existing_roots = [p for p in default_mount_candidates() if Path(p).is_dir()]
        target = Path(existing_roots[0]) if existing_roots else REPO_ROOT
    else:
        target = Path(path_str).expanduser()

    resolved = target.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Directory does not exist: {resolved}")
    if not resolved.is_dir():
        raise NotADirectoryError(f"Not a directory: {resolved}")

    dirs: List[Dict[str, Any]] = []
    jp2_direct_count = 0

    with os.scandir(resolved) as entries:
        sorted_entries = sorted(entries, key=lambda e: (not e.is_dir(), e.name.casefold()))
        for entry in sorted_entries:
            try:
                if entry.is_dir() and not entry.name.startswith("."):
                    dirs.append({"name": entry.name, "path": entry.path})
                elif entry.is_file() and entry.name.lower().endswith(".jp2"):
                    jp2_direct_count += 1
            except OSError:
                continue

    return {
        "path": str(resolved),
        "directories": dirs[:500],
        "directJp2Count": jp2_direct_count,
        "mountCandidates": [p for p in default_mount_candidates() if Path(p).exists()],
    }


def detect_sequence_gaps(secnumbers: List[int]) -> List[str]:
    """Summarize gaps in sorted positive section numbers without expanding huge ranges."""
    if len(secnumbers) < 2:
        return []
    ordered = sorted(set(secnumbers))
    gaps: List[str] = []
    for prev, curr in zip(ordered, ordered[1:]):
        if curr - prev > 1:
            start, end = prev + 1, curr - 1
            gaps.append(str(start) if start == end else f"{start}-{end}")
    return gaps


def _select_jp2_variants(all_files: List[Path], include_lossless: bool = False) -> Dict[str, Any]:
    """Per section stem, pick *_lossy.jp2 > plain .jp2; ignore *_lossless.jp2 unless sole variant."""
    excluded_lossless: List[Path] = []
    excluded_plain_duplicate: List[Path] = []

    lossless_re = re.compile(r"_lossless(?:_(?:registered|compressed))?$", re.IGNORECASE)
    lossy_re = re.compile(r"_lossy(?=(?:_registered)?$)", re.IGNORECASE)

    groups: Dict[Tuple[Path, str], List[Path]] = defaultdict(list)
    for p in all_files:
        base_stem = re.sub(r"_(?:lossy|lossless)", "", p.stem, flags=re.IGNORECASE).casefold()
        groups[(p.parent, base_stem)].append(p)

    selected: List[Path] = []
    preferred_lossy = 0
    plain_fallback = 0
    fallback_to_lossless = False

    for _, paths in sorted(groups.items(), key=lambda kv: str(kv[0])):
        lossless = [p for p in paths if lossless_re.search(p.stem)]
        lossy = [p for p in paths if p not in lossless and lossy_re.search(p.stem)]
        plain = [p for p in paths if p not in lossless and p not in lossy]

        if lossy:
            selected.append(lossy[0])
            preferred_lossy += 1
            excluded_plain_duplicate.extend(plain)
            if include_lossless:
                selected.extend(lossless)
            else:
                excluded_lossless.extend(lossless)
        elif plain:
            selected.append(plain[0])
            plain_fallback += 1
            if include_lossless:
                selected.extend(lossless)
            else:
                excluded_lossless.extend(lossless)
        elif lossless:
            selected.append(lossless[0])
            fallback_to_lossless = True

    return {
        "selected": sorted(selected),
        "excludedLossless": excluded_lossless,
        "excludedPlainDuplicate": excluded_plain_duplicate,
        "preferredLossyCount": preferred_lossy,
        "plainFallbackCount": plain_fallback,
        "fallbackToLossless": fallback_to_lossless,
    }


def _resolve_smart_thumbnail(
    image_path: Path,
    input_dir: Path,
    web_root: str,
    extra_thumb_dir: Optional[Path],
    fallback_ext: str = ".jpg",
    preferred_ext: str = "auto",
) -> Tuple[str, str]:
    """Find .png/.jpg thumbnail in image folder first, then thumb root, else derive."""
    rel_dir = image_path.parent.relative_to(input_dir).as_posix()
    logical_dir = pipeline.ensure_trailing_slash(web_root)
    if rel_dir and rel_dir != ".":
        logical_dir = pipeline.join_web_path(logical_dir, rel_dir)
        if not logical_dir.endswith("/"):
            logical_dir += "/"

    stem = image_path.stem
    plain = re.sub(r"_(?:lossy|lossless)$", "", stem, flags=re.IGNORECASE)
    stems = list(dict.fromkeys((plain, stem)))

    search_dirs: List[Tuple[Path, str]] = [(image_path.parent, "same-folder")]
    if image_path.parent != input_dir:
        search_dirs.append((input_dir, "input-root"))
    if extra_thumb_dir is not None and extra_thumb_dir.is_dir():
        search_dirs.append((extra_thumb_dir, "thumb-dir"))

    pref = (preferred_ext or "auto").lower()
    if pref == ".png":
        exts: Tuple[str, ...] = (".png",)
        derive_ext = ".png"
    elif pref in (".jpg", ".jpeg"):
        exts = (".jpg", ".jpeg")
        derive_ext = ".jpg"
    else:
        exts = (".png", ".jpg", ".jpeg")
        derive_ext = fallback_ext if fallback_ext.startswith(".") else f".{fallback_ext}"

    for directory, source in search_dirs:
        for ext in exts:
            for base in stems:
                candidate = directory / (base + ext)
                if candidate.is_file():
                    return logical_dir + candidate.name, source

    derived_base = plain if stem.lower().endswith("_lossless") else stem
    return logical_dir + derived_base + derive_ext, "derived"


def _detect_smart_family(files: List[Path], input_dir: Path) -> str:
    """Detect the best SMART_SERIES_FAMILIES key from a list of JP2 filenames."""
    names = [p.name for p in files[:500]]
    if any(re.search(r"StitchedImage_Z\d+_L\d+", n, re.IGNORECASE) for n in names):
        return "stp"
    if any(re.search(r"_(?:ch0[34]_|FP_slice\d+_stitched)", n, re.IGNORECASE) for n in names):
        return "stitched-channels"
    if any(re.search(r"-ST_(?:HE|NIS)", n, re.IGNORECASE) for n in names):
        return "registered-human"
    if any(re.search(r"_WholeSlide_\d+", n, re.IGNORECASE) for n in names):
        return "whole-slide"
    if any(re.search(r"^(?:FP|P)_\d+(?:_lossy)?\.jp2$", n, re.IGNORECASE) for n in names):
        return "fp-barcode"
    if any(re.search(r"(?:_(?:Nissl|Myelin|CTb|Sag|TH|Chat|ChAT)(?:[\d_-]|$)|Converted_\d+_R\d+_C\d+_)", n, re.IGNORECASE) for n in names):
        return "zebrafinch"

    rels = [p.relative_to(input_dir).as_posix() for p in files[:500]]
    wave_hits = sum(
        1 for w in ("405", "488", "555", "640")
        if any(re.search(rf"(^|[^0-9]){w}([^0-9]|$)", r) for r in rels)
    )
    if wave_hits >= 2 or (wave_hits >= 1 and any(re.search(r"_slice\d+_stitched", n, re.IGNORECASE) for n in names)):
        return "wavelengths"
    return "histology"


def _pick_latest_duplicate(paths: List[Path]) -> Path:
    """Pick L001 over L002+ if StitchedImage levels collide; otherwise pick the latest timestamped scan."""
    l001 = [p for p in paths if "_L001" in p.name.upper()]
    pool = l001 if l001 else paths

    def sort_key(p: Path) -> Tuple[int, Tuple[int, ...], float, str]:
        m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})-(\d{2})\.(\d{2})\.(\d{2})", p.name)
        if m:
            ts = tuple(int(x) for x in m.groups())
            has_ts = 1
        else:
            ts = (0, 0, 0, 0, 0, 0)
            has_ts = 0
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (has_ts, ts, mtime, p.name)

    return max(pool, key=sort_key)


def smart_scan_to_seriesset(
    payload: Dict[str, Any],
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """One-step NFS scan: picks lossy/plain JP2s, detects series, reads headers, resolves thumbnails."""
    raw_input = (payload.get("inputDir") or "").strip()
    if not raw_input:
        raise ValueError("Please paste or select an NFS images directory path")
    input_dir = Path(raw_input).expanduser().resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        raise ValueError(f"Directory does not exist: {input_dir}")

    brain = (payload.get("brain") or input_dir.name).strip()
    seriesset_id = (payload.get("seriessetID") or brain).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", seriesset_id):
        raise ValueError("seriessetID must contain only letters, numbers, underscores, dots, or hyphens")

    web_root = pipeline.ensure_trailing_slash((payload.get("webRoot") or f"/brainimg/{brain}/").strip())
    species_override = (payload.get("species") or "").strip()
    orientation_override = (payload.get("orientation") or "").strip()
    fallback_thumb_ext = (payload.get("derivedThumbExt") or ".jpg").strip()
    preferred_thumb_ext = (payload.get("thumbExt") or "auto").strip()
    include_lossless = bool(payload.get("includeLossless", False))
    extra_excludes = payload.get("exclude") or []

    raw_thumb_dir = (payload.get("thumbnailDir") or "").strip()
    extra_thumb_dir = Path(raw_thumb_dir).expanduser() if raw_thumb_dir else (Path("/brainimg/thumbnails") / brain)

    if progress_cb:
        progress_cb({"phase": "discover", "message": f"Scanning {input_dir}...", "processed": 0, "total": 0})

    all_files = sorted(p for p in input_dir.rglob("*") if p.is_file())
    all_jp2 = [p for p in all_files if p.suffix.lower() == ".jp2"]
    available_thumb_counts = {
        "png": sum(1 for p in all_files if p.suffix.lower() == ".png"),
        "jpg": sum(1 for p in all_files if p.suffix.lower() in (".jpg", ".jpeg")),
    }
    if extra_thumb_dir is not None and extra_thumb_dir.is_dir():
        for p in extra_thumb_dir.iterdir():
            if p.is_file():
                sfx = p.suffix.lower()
                if sfx == ".png":
                    available_thumb_counts["png"] += 1
                elif sfx in (".jpg", ".jpeg"):
                    available_thumb_counts["jpg"] += 1
    if not all_jp2:
        raise ValueError(f"No .jp2 files found under {input_dir}")

    filtered_jp2 = (
        [p for p in all_jp2 if not any(pipeline.glob_matches(p, input_dir, pat) for pat in extra_excludes)]
        if extra_excludes else all_jp2
    )

    variant_info = _select_jp2_variants(filtered_jp2, include_lossless=include_lossless)
    selected_files: List[Path] = variant_info["selected"]

    requested_family = (payload.get("family") or "auto").strip()
    family_key = _detect_smart_family(selected_files, input_dir) if requested_family == "auto" else requested_family
    rules = SMART_SERIES_FAMILIES.get(family_key, SMART_SERIES_FAMILIES["histology"])

    by_rule: Dict[int, List[Path]] = defaultdict(list)
    unmatched: List[Path] = []
    for p in selected_files:
        rel = p.relative_to(input_dir).as_posix()
        matched_idx = None
        for idx, rule in enumerate(rules):
            if re.search(rule["regex"], p.name if family_key in ("histology", "stp") else rel, re.IGNORECASE):
                matched_idx = idx
                break
        if matched_idx is None:
            unmatched.append(p)
        else:
            by_rule[matched_idx].append(p)

    fallback_mode = False
    if not by_rule and selected_files:
        fallback_mode = True
        rules = [{
            "name": "Fluoro" if family_key == "stp" else "Nissl",
            "seriesID": 1,
            "bitdepth": 8,
            "nchannels": 3,
            "regex": r".*",
            "sectionRegex": r"(\d+)(?:_lossy)?\.jp2$",
        }]
        by_rule[0] = list(selected_files)
        unmatched = []

    series_items: List[Tuple[Dict[str, Any], List[Tuple[int, Path]]]] = []
    duplicate_warnings: List[str] = []
    unparsed_files: List[str] = []

    for idx, rule in enumerate(rules):
        files = by_rule.get(idx, [])
        if not files:
            continue
        grouped_sec: Dict[int, List[Path]] = defaultdict(list)
        for p in files:
            sec = pipeline.parse_section_number(p.name, rule["sectionRegex"])
            if sec is None or sec < 1:
                sec = pipeline.parse_section_number(p.name, r"_(\d+)(?:_lossy)?\.jp2$")
            if sec is None or sec < 1:
                unparsed_files.append(p.relative_to(input_dir).as_posix())
            else:
                grouped_sec[sec].append(p)

        chosen: List[Tuple[int, Path]] = []
        for sec, paths in sorted(grouped_sec.items()):
            if len(paths) > 1:
                pick = _pick_latest_duplicate(paths)
                duplicate_warnings.append(
                    f"{rule['name']} sec {sec}: picked latest {pick.name} (out of {len(paths)} files)"
                )
                chosen.append((sec, pick))
            else:
                chosen.append((sec, paths[0]))
        if chosen:
            series_items.append((rule, chosen))

    if not series_items:
        raise ValueError("Could not parse section numbers from any discovered JP2 files")

    all_chosen_paths = [p for _, pairs in series_items for _, p in pairs]
    total = len(all_chosen_paths)
    dims_map: Dict[Path, Optional[pipeline.ReadResult]] = {}

    if progress_cb:
        progress_cb({"phase": "dimensions", "message": f"Reading {total} JP2 headers...", "processed": 0, "total": total})

    max_workers = min(12, max(1, os.cpu_count() or 4))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(read_dimensions_fast, p): p for p in all_chosen_paths}
        done = 0
        for future in concurrent.futures.as_completed(future_map):
            p = future_map[future]
            try:
                dims_map[p] = future.result()
            except Exception:
                dims_map[p] = None
            done += 1
            if progress_cb and (done % 25 == 0 or done == total):
                progress_cb({
                    "phase": "dimensions",
                    "message": f"Read {done}/{total} JP2 headers",
                    "processed": done,
                    "total": total,
                })

    thumb_source_counts: Counter = Counter()
    reader_counts: Counter = Counter()
    unreadable_files: List[str] = []
    series_list: List[Dict[str, Any]] = []
    gaps_by_series: Dict[str, List[str]] = {}

    for rule, pairs in series_items:
        sections: List[Dict[str, Any]] = []
        hdr_info: Optional[Dict[str, Any]] = None
        for secnum, p in pairs:
            dims = dims_map.get(p)
            if dims is None or dims.width <= 0 or dims.height <= 0:
                unreadable_files.append(p.relative_to(input_dir).as_posix())
                continue
            if hdr_info is None:
                hdr_info = read_jp2_header_info(p)
            reader_counts[dims.reader] += 1
            rel = p.relative_to(input_dir).as_posix()
            imgfname = pipeline.join_web_path(web_root, rel)
            thumbname, tsource = _resolve_smart_thumbnail(
                p, input_dir, web_root, extra_thumb_dir,
                fallback_ext=fallback_thumb_ext, preferred_ext=preferred_thumb_ext,
            )
            thumb_source_counts[tsource] += 1
            sections.append({
                "imgfname": imgfname,
                "thumbname": thumbname,
                "secnumber": secnum,
                "height": dims.height,
                "width": dims.width,
            })

        if not sections:
            continue

        nchannels = int((hdr_info and hdr_info.get("nchannels")) or rule.get("nchannels", 3))
        bitdepth = int((hdr_info and hdr_info.get("bitdepth")) or rule.get("bitdepth", 8))

        series_name = rule["name"]
        series_id = int(rule["seriesID"])
        rgb_max = 255

        if family_key == "stp":
            if nchannels == 3:
                series_name, series_id, rgb_max = "Fluoro", 3, 4000
            else:
                series_name, series_id = "STP", 5
        elif family_key == "histology" and series_name == "Fluoro" and nchannels == 1:
            series_name, series_id = "STP", 5

        series_obj: Dict[str, Any] = {
            "seriessetID": seriesset_id,
            "seriestypeName": series_name,
            "seriesID": series_id,
            "orientation": orientation_override or rule.get("orientation", "coronal"),
            "species": species_override or rule.get("species", "mouse"),
            "bitdepth": bitdepth,
            "thickness": 20,
            "nchannels": nchannels,
            "postfilepath": web_root,
            "resx": 0.92,
            "resy": 0.92,
            "colorPreset": default_color_preset(nchannels, bitdepth, rgb_max=rgb_max),
            "sectionlist": {"section": sections},
        }
        series_list.append(series_obj)
        gaps_by_series[series_name] = detect_sequence_gaps([s["secnumber"] for s in sections])

    if not series_list:
        raise ValueError("No readable JP2 sections were found (check JP2 readers or file permissions)")

    suggested_out_dir = Path(payload.get("outputDir") or DEFAULT_OUTPUT_DIR).expanduser().resolve()
    suggested_dc_dir = Path(payload.get("datacardDir") or suggested_out_dir).expanduser().resolve()
    suggested_out_path = str(suggested_out_dir / f"seriesset{seriesset_id}.json")
    suggested_datacard_path = str(suggested_dc_dir / f"seriesset{seriesset_id}_datacard.json")

    return {
        "inputDir": str(input_dir),
        "brain": brain,
        "seriessetID": seriesset_id,
        "webRoot": web_root,
        "detectedFamily": "fallback" if fallback_mode else family_key,
        "suggestedOutputPath": suggested_out_path,
        "suggestedDatacardPath": suggested_datacard_path,
        "datacard": build_datacard_from_series(series_list, brain=brain),
        "topLevel": "array",
        "series": series_list,
        "summary": {
            "totalJp2Found": len(all_jp2),
            "selectedSections": sum(len(s["sectionlist"]["section"]) for s in series_list),
            "preferredLossyCount": variant_info["preferredLossyCount"],
            "plainFallbackCount": variant_info["plainFallbackCount"],
            "ignoredLosslessCount": len(variant_info["excludedLossless"]),
            "ignoredPlainDuplicateCount": len(variant_info["excludedPlainDuplicate"]),
            "thumbnailSources": dict(thumb_source_counts),
            "availableThumbCounts": available_thumb_counts,
            "readers": dict(reader_counts),
            "gapsBySeries": gaps_by_series,
            "duplicateWarnings": duplicate_warnings[:25],
            "unmatchedFiles": [p.relative_to(input_dir).as_posix() for p in unmatched[:50]],
            "unmatchedCount": len(unmatched),
            "unparsedFiles": unparsed_files[:50],
            "unreadableFiles": unreadable_files[:50],
        },
    }


def validate_seriesset_series_list(series_list: List[Dict[str, Any]]) -> None:
    """Validate a series list before writing back to disk."""
    if not isinstance(series_list, list) or not series_list:
        raise ValueError("At least one series object is required")

    for idx, series in enumerate(series_list):
        if not isinstance(series, dict):
            raise ValueError(f"Series {idx} must be an object")
        name = series.get("seriestypeName")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Series {idx}: seriestypeName must be a nonempty string")
        sid_str = series.get("seriessetID")
        if not isinstance(sid_str, str) or not sid_str.strip():
            raise ValueError(f"Series {name}: seriessetID must be a nonempty string")
        sid = series.get("seriesID")
        if sid is not None and (type(sid) is not int or sid < 1):
            raise ValueError(f"Series {name}: seriesID must be a positive integer")
        if series.get("orientation") not in ("coronal", "sagittal", "transverse"):
            raise ValueError(f"Series {name}: orientation must be coronal, sagittal, or transverse")
        if not isinstance(series.get("species"), str) or not series["species"].strip():
            raise ValueError(f"Series {name}: species must be a nonempty string")
        if not isinstance(series.get("postfilepath"), str) or not series["postfilepath"].strip():
            raise ValueError(f"Series {name}: postfilepath must be a nonempty string")
        for int_key in ("bitdepth", "nchannels"):
            val = series.get(int_key)
            if type(val) is not int or val < 1:
                raise ValueError(f"Series {name}: {int_key} must be a positive integer")
        for num_key in ("thickness", "resx", "resy"):
            val = series.get(num_key)
            if type(val) not in (int, float) or val <= 0:
                raise ValueError(f"Series {name}: {num_key} must be a positive number")
        if "colorPreset" in series and series["colorPreset"] is not None:
            pipeline.validate_color_preset(series["colorPreset"], f"Series {name}")
        if "visibilityPolicy" in series and series["visibilityPolicy"] is not None:
            pipeline.validate_visibility_policy(series["visibilityPolicy"], f"Series {name}")

        sections = (series.get("sectionlist") or {}).get("section")
        if not isinstance(sections, list):
            raise ValueError(f"Series {name}: sectionlist.section must be a list")

    json.dumps(series_list, allow_nan=False)


def save_seriesset_json(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and save seriesset JSON atomically, preserving BrainViewer schema."""
    target_path_str = payload.get("path")
    if not target_path_str or not isinstance(target_path_str, str):
        raise ValueError("Target path is required")
    target_path = Path(target_path_str).expanduser().resolve()

    series_list = copy.deepcopy(payload.get("series"))
    if not isinstance(series_list, list):
        raise ValueError("series must be a list")

    for series in series_list:
        for opt_key in ("colorPreset", "visibilityPolicy"):
            if opt_key in series and series[opt_key] is None:
                del series[opt_key]
        sections = (series.get("sectionlist") or {}).get("section") or []
        for sec in sections:
            for opt_sec_key in ("suppressed", "forceShow", "flags", "note"):
                if opt_sec_key in sec and sec[opt_sec_key] in (None, "", []):
                    del sec[opt_sec_key]

    validate_seriesset_series_list(series_list)

    top_level = payload.get("topLevel") or "array"
    if top_level == "object":
        if len(series_list) != 1:
            raise ValueError("topLevel='object' requires exactly one series")
        root_obj: Any = series_list[0]
    else:
        root_obj = series_list

    backup = bool(payload.get("backup", True))
    pipeline.write_json(target_path, root_obj, backup=backup)
    return {
        "saved": True,
        "path": str(target_path),
        "seriesCount": len(series_list),
        "topLevel": top_level,
    }


def _format_thickness_str(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{num:.1f}" if num.is_integer() else str(num)


def build_datacard_from_series(
    series_list: List[Dict[str, Any]],
    brain: str = "",
    injections: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build a BrainViewer datacard JSON object from generated series metadata."""
    total_sections = sum(
        len((s.get("sectionlist") or {}).get("section") or [])
        for s in series_list
        if isinstance(s, dict)
    )
    first = series_list[0] if series_list else {}
    internal_id = (brain or str(first.get("seriessetID") or "")).strip()
    thickness_str = _format_thickness_str(first.get("thickness", 20))
    resolution_str = str(first.get("resx", 0.92))
    series_types = "; ".join(
        str(s.get("seriestypeName")).strip()
        for s in series_list
        if isinstance(s, dict) and s.get("seriestypeName")
    )

    card: Dict[str, Any] = {
        "internal_id": internal_id,
        "num_sections": int(total_sections),
        "thickness": thickness_str,
        "series_types": series_types,
        "resolution": resolution_str,
    }
    for idx, inj in enumerate(injections or [], 1):
        if not isinstance(inj, dict):
            continue
        construct = str(inj.get("construct") or "").strip()
        region = str(inj.get("region") or "").strip()
        coords = inj.get("AP_ML_SI")
        if not construct and not region and not coords:
            continue
        card[f"construct_{idx}"] = construct
        card[f"AP_ML_SI_{idx}"] = (
            [float(coords[0]), float(coords[1]), float(coords[2])]
            if isinstance(coords, list) and len(coords) == 3
            else [0.0, 0.0, 0.0]
        )
        card[f"region_{idx}"] = region
    return card


def validate_datacard(card: Dict[str, Any]) -> None:
    """Validate datacard JSON structure matching /brainimg/datacardsJSON/ format."""
    if not isinstance(card, dict):
        raise ValueError("Datacard must be a JSON object")
    internal_id = card.get("internal_id")
    if not isinstance(internal_id, str) or not internal_id.strip():
        raise ValueError("Datacard internal_id must be a nonempty string")
    for key in (
        "thickness", "series_types", "resolution",
        "species", "orientation", "project",
        "driver", "reporter", "cell_line", "cell_type", "genotype", "notes", "sex", "collab_id",
        "organ", "compartment_name", "in_skull", "mri", "in_vivo_mri", "ex_vivo_mri", "ct", "viewer_3d_url",
    ):
        val = card.get(key)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"Datacard {key} must be a string or null")
    num_sec = card.get("num_sections")
    if num_sec is not None and (type(num_sec) is not int or num_sec < 0):
        raise ValueError("Datacard num_sections must be a nonnegative integer or null")
    age_val = card.get("age")
    if age_val is not None:
        if isinstance(age_val, bool) or (not isinstance(age_val, (int, float, str))):
            raise ValueError("Datacard age must be a nonnegative number, string, or null")
        if isinstance(age_val, (int, float)) and age_val < 0:
            raise ValueError("Datacard age must be a nonnegative number or null")

    indices = set()
    for key in card:
        m = re.match(r"^(?:construct|AP_ML_SI|region)_(\d+)$", key)
        if m:
            indices.add(int(m.group(1)))
    for idx in sorted(indices):
        coords = card.get(f"AP_ML_SI_{idx}")
        if coords is not None:
            if (
                not isinstance(coords, list)
                or len(coords) != 3
                or any(type(v) not in (int, float) for v in coords)
            ):
                raise ValueError(f"Datacard AP_ML_SI_{idx} must be a 3-number [AP, ML, SI] array")
        for sfield in (f"construct_{idx}", f"region_{idx}"):
            if sfield in card and card[sfield] is not None and not isinstance(card[sfield], str):
                raise ValueError(f"Datacard {sfield} must be a string")

    json.dumps(card, allow_nan=False)


def parse_datacard_injections(card: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract ordered injection dicts from construct_k / AP_ML_SI_k / region_k keys."""
    indices = set()
    for key in card:
        m = re.match(r"^(?:construct|AP_ML_SI|region)_(\d+)$", key)
        if m:
            indices.add(int(m.group(1)))
    injections = []
    for idx in sorted(indices):
        coords = card.get(f"AP_ML_SI_{idx}")
        ap_ml_si = (
            [float(coords[0]), float(coords[1]), float(coords[2])]
            if isinstance(coords, list) and len(coords) == 3
            else [0.0, 0.0, 0.0]
        )
        injections.append({
            "construct": str(card.get(f"construct_{idx}") or ""),
            "AP_ML_SI": ap_ml_si,
            "region": str(card.get(f"region_{idx}") or ""),
        })
    return injections


def save_datacard_json(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and save a datacard JSON atomically."""
    target_str = payload.get("path")
    if not target_str or not isinstance(target_str, str):
        raise ValueError("Datacard output path is required")
    target = Path(target_str).expanduser().resolve()

    card = copy.deepcopy(payload.get("datacard"))
    validate_datacard(card)
    backup = bool(payload.get("backup", True))
    pipeline.write_json(target, card, backup=backup)
    return {"saved": True, "path": str(target), "datacard": card}
