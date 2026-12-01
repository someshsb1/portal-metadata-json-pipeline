# Seriesset Pipeline

`seriesset_pipeline.py` is a config-driven Python replacement for the one-off
MATLAB seriesset JSON generators.

## Help

Show the top-level help:

```bash
python3 seriesset_pipeline.py --help
```

Show help for generating JSON:

```bash
python3 seriesset_pipeline.py generate --help
```

Show help for scanning filename patterns:

```bash
python3 seriesset_pipeline.py scan-patterns --help
```

If the script is named with a hyphen on the brainviewer machine, use that
filename instead:

```bash
python3 seriesset-pipeline.py generate --help
```

## Generate JSON

Histology-style data matching `seriessetGenMul.m`:

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/PTM980 \
  --brain PTM980 \
  --preset histology \
  --orientation sagittal \
  --species mouse \
  --output seriessetPTM980.json
```

StitchedImage Z/L data, such as `StitchedImage_Z001_L001_lossy.jp2`
or `StitchedImage_Z001_L001.jp2`:

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/HUA_160611 \
  --brain HUA_160611 \
  --preset stitchedimage-z \
  --orientation coronal \
  --species mouse \
  --output seriessetHUA_160611.json
```

The section number comes from `Z` (`Z012_L001` becomes section 12).
Use `stitchedimage-z` for these filenames; the `histology` preset expects
histology naming conventions. The existing `stitchedimage-z` defaults are
Fluoro (seriesID 3), 8-bit, and one channel. Use a config to override the series
name/ID if needed, and set metadata overrides to match the acquisition.
When run from `/brainimg/somesh/seriessetGenPipeline`, this command writes
`/brainimg/somesh/seriessetGenPipeline/seriessetHUA_160611.json`.

Four-wavelength data:

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/mit_tyrionCol \
  --brain mit_tyrionCol \
  --preset wavelengths \
  --orientation coronal \
  --species mouse \
  --output seriessetmit_tyrionCol5.json
```

Write directly to the brainviewer backend path:

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/mit_tyrionCol \
  --brain mit_tyrionCol \
  --preset wavelengths \
  --species mouse \
  --place-backend \
  --backup
```

Default backend path:

```text
/home/ubuntu/portal/node-js-express-upload-download-files/resources/static/assets/seriessetJSON/
```

The `--backup` flag creates a unique timestamped `.bak` copy if the target JSON already
exists. Backend placement always backs up an existing target. Local output replaces
an existing target without backup unless `--backup` is supplied. All JSON writes
use a temporary file in the destination directory followed by atomic replacement.

## Scan Filename Patterns

Scan all standard mounts:

```bash
python3 seriesset_pipeline.py scan-patterns \
  --output seriesset_pattern_report.json
```

Scan one brain across the mounted roots:

```bash
python3 seriesset_pipeline.py scan-patterns \
  --brain A5 \
  --output seriesset_pattern_report_A5.json
```

Scan specific mounts:

```bash
python3 seriesset_pipeline.py scan-patterns \
  --mount /brainimg \
  --mount /brainimg5 \
  --max-files 10000 \
  --output seriesset_pattern_report.json
```

## Config Files

Examples live in:

```text
configs/histology_seriesset.example.json
configs/wavelength_seriesset.example.json
```

Use a config when a dataset needs custom series names, IDs, match rules, or
section-number parsing:

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/MyBrain \
  --brain MyBrain \
  --config configs/mybrain.json \
  --place-backend \
  --backup
```

## JP2 Dimensions

The tool tries dimension readers in this order:

1. Pillow, if installed.
2. glymur, if installed.
3. ImageMagick `identify`, if installed.

Unreadable images block generation by default. Their paths appear in the run report
and a unique `<output-stem>.<run-id>.failed.txt` beside the output. `--log` selects
a fixed log path and refreshes it on every scanned run, including clearing it on success.


## Reliability and migration notes

Generation is now strict by default. Unmatched JP2s, invalid section numbers,
invalid dimensions, and unreadable images prevent replacing the output. Duplicate
section numbers within a series and assignment to multiple series are always fatal.
Absent optional series are still skipped; this release cannot detect an entirely
missing expected stain or a section absent from disk. Metadata defaults remain
assumptions and must be checked against acquisition records.

Every scanned run writes a unique `<output-stem>.<run-id>.report.json`, even when
no sections are readable or no JP2s are found. Use `--report PATH` for a fixed
report path. Reports contain effective configuration, file-by-file outcomes
(`included`, `excluded`, `failed`), failure reasons, counts, and whether output was
written. A fixed report is replaced on subsequent runs. Invalid CLI/configuration
or inaccessible input can fail before scanning and do not produce a run report.

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | Complete output written; explicitly excluded files are accounted for. |
| 2 | Validation, configuration, or I/O failure; inspect the error/report. |
| 3 | Partial output explicitly requested and written. |

`--allow-partial` permits local output with unmatched, unparseable, or unreadable
files, but never resolves ambiguity or duplicates. It cannot be combined with
`--place-backend`. Do not use it to publish incomplete data. `--output` and
`--place-backend` are mutually exclusive.

### Explicit file selection

The tool does not guess which original, lossy, level, or rescan version to use.
Choose intentionally with repeatable exclusions, which match basenames or paths
relative to `--input` (case insensitive):

```bash
# Select original L001 files when original and lossy variants coexist.
python3 seriesset_pipeline.py generate \
  --input /brainimg/HUA_160611 --brain HUA_160611 \
  --preset stitchedimage-z --exclude '*_lossy.jp2' \
  --exclude '*_L002*' --output seriessetHUA_160611.json --backup
```

For other unwanted levels, specify their exclusions too. The JSON configuration
can contain an `"exclude": ["*_lossless.jp2", "archive/*"]` list. CLI exclusions
are added to this list. Every excluded image is recorded in the report.

### Matching and metadata precedence

Histology now matches explicit `-N<number>-`, `-F<number>-`, `-IHC<number>-`,
`-I<number>-`, `-HE<number>-`, `-H<number>-`, `-M<number>-`, `-My<number>-`, and
`-C<number>-` tokens in basenames, followed by `_lossy.jp2`; an underscore may
replace the delimiter after the number. Custom naming needs custom rules.
The histology example configuration uses these same rules.

Custom `match` rules accept `target: "name"` or `target: "path"` (default).
Regexes inspect that target. Path globs test both relative paths and basenames.
`ignoreCase` defaults to true and applies to both regex and glob rules. When both
`glob` and `regex` are supplied, **both must match** (previously either matched).

Configuration merging at the top level remains shallow: a configured `series`
list replaces the preset list. Effective metadata precedence, highest first:

1. Explicit CLI metadata options, applied to every series.
2. Per-series configuration values.
3. Top-level configuration values / preset defaults / built-in defaults.

For example, `--bitdepth 16` now overrides Fluoro's preset value of 12 too.
Without that option, the per-series Fluoro default remains 12. Names and series
IDs must be unique, IDs and integer metadata positive integers, physical metadata
finite and positive, and regexes valid. JP2 extension discovery is case insensitive.

### Verification

```bash
python3 -m unittest discover -s . -v
```

Run this from the directory containing `seriesset_pipeline.py`. Regression tests
exercise synthetic filenames and mocked dimensions, including interrupted writes.
Before server rollout, generate local outputs for one representative HUA/STP brain
and one histology brain. Compare series metadata, paths, counts, section numbers,
and dimensions with known-good JSON. Actual server JP2 readers, mount access,
portal IDs, and backend compatibility still require this pilot.

This release does not add dataset manifests, batch generation, separate thumbnail
roots, automatic acquisition metadata inference, or remaining MATLAB parsing
strategies. Thumbnail paths are selected from existing PNG/JPG files in
`/brainimg/thumbnails/<brain>` by default, as described below.


### Optional display settings

A series configuration may include the portal grayscale layout:

```json
"colorPreset": {
  "gamma": 1,
  "gray": {"min": 0, "max": 2000},
  "mode": "grayscale"
}
```

Place this alongside `name`, `seriesID`, and `match` inside the series object.
It is copied into the generated series unchanged. Gamma must be positive and
finite; gray bounds must be finite numbers with min < max. RGB presets use `mode: "rgb"` with `red`, `green`, and `blue` objects instead
of `gray`, each containing finite `min` and `max` with min < max. All channel
objects and gamma are required. Other modes/keys are rejected until their portal
schema is verified. No display settings are inferred or read from existing output files;
if omitted, the output has no `colorPreset`. For existing portal datasets, explicitly
copy the verified settings into the series configuration before regeneration.


### Automatic thumbnail lookup (default)

The generator checks `/brainimg/thumbnails/<brain>` for each selected image.
Use `--thumbnail-dir PATH` to check another physical directory. JSON thumbnail
paths retain the image directory prefix; the physical thumbnail root is not
written into JSON. For example, a physical
`/brainimg/thumbnails/PTM980/example.png` produces the logical path
`/brainimg/PTM980/example.png`.

Candidates are checked in this order: PNG without trailing `_lossy`, PNG with
the original stem, JPG without trailing `_lossy`, JPG with the original stem.
Names without `_lossy` yield only one candidate per extension. Lookup uses exact
basename spelling and lowercase `.png`/`.jpg` extensions. Subdirectories of the
thumbnail root are not searched. If both formats exist, PNG wins. If no candidate
exists, the image fails validation and strict generation blocks output. A missing
thumbnail directory therefore blocks generation too. This checks file existence,
not image integrity. Reports include the physical lookup directory and mode.

### Per-series thumbnail naming (explicit mapped mode)

For legacy naming without physical existence checks, use `--thumbnail-mode mapped`.
In this mode, add this field
inside each applicable series configuration:

```json
"thumbnail": {
  "regex": "_lossy\\.jp2$",
  "replacement": ".png"
}
```

The case-insensitive regex is applied to the generated image path. It must change
exactly one match for each selected image; otherwise that image fails validation.
In mapped mode without this setting, `.jp2` becomes `.jpg`. Auto mode ignores
this naming rule and selects an existing thumbnail instead. Mapped mode does not
create thumbnails or verify their existence. Regex/replacement strings are
validated before scanning; Python regex replacement backreferences are supported.


### Existing visibility policies

Copy an existing series' `visibilityPolicy` into its series configuration when
regenerating a portal dataset. The generator validates its basic structure and
copies it unchanged, including audit fields and additional JSON metadata. It does
not interpret the mode, filter sections, update audit timestamps, or infer policies
from the target file. `mode` must be `allow` or `deny`. Optional `allow` and `deny` lists accept
nonnegative integer section numbers, numeric strings, and range strings such as
`"300-360"`. Range tokens are preserved rather than expanded or reordered. Optional `updatedAt` and `updatedBy`
must be strings. Missing policies remain omitted. Other portal extensions are not
automatically copied; compare regenerated output with the working JSON before
publishing.


Suppression compatibility: per-section `suppressed`, `forceShow`, `flags`, and
`note` are not yet imported from an existing JSON by the generator. Preserve these
through the suppression utility after regeneration, or compare them explicitly
before publishing. Series-level policies do not cover those per-section values.


## Optional suppression during generation

Suppression is opt-in and applies after section generation. It writes viewer
policies/annotations, never removes sections. Without suppression arguments,
configured policies are copied unchanged and no new policies are added.

```bash
python3 seriesset_pipeline.py generate \
  --input /brainimg/PTM980 --brain PTM980 \
  --config histology_pilot.json --output pilot_PTM980.json \
  --suppression-series Nissl --deny '37,40,300-360' \
  --suppression-user somesh
```

CLI actions include `--allow`, `--deny`, `--hide`, `--show`, `--force-show`, and
`--suppression-mode allow|deny`. Specify `--suppression-series Nissl,HE` or
`--suppression-all` explicitly. An empty `--deny ''` or `--allow ''` clears the
respective list. A deny list defaults to mode allow on a new policy, matching the
original suppression utility. Existing mode and unspecified lists remain intact.

For independent rules, use `--suppression-policy policy.json`:

```json
{
  "rules": [
    {"matchSeriestype": "HE", "mode": "allow", "deny": ["20", "25", "31-39"]},
    {"matchSeriestype": "Nissl", "mode": "allow", "deny": [37, 40]},
    {"matchSeriestype": "Nissl", "hide": [37], "forceShow": [40]}
  ]
}
```

Selectors accept comma-separated strings or lists. `matchSeriestype` is case
insensitive; `matchSeriesID` selects IDs; both together require both to match.
Use `allSeries: true` explicitly to target every generated series. A rule matching
no series blocks output. Rules run in order, then CLI actions run last. Policy
`allow`/`deny` lists replace the corresponding previous lists; they do not append.
Ranges are checked without expansion. Within each rule, show overrides hide;
forceShow sets its independent viewer flag. Rule `flag` and `note` apply to **all
sections in matched series**, matching the original utility, not just hide targets.

Only explicitly targeted series receive new `updatedBy`/`updatedAt` audit values.
User defaults to the current OS user; `--suppression-user` overrides it. Run reports
record normalized rules and matched series. The viewer remains responsible for
interpreting policy modes and suppression precedence. Existing per-section flags
are still not automatically imported from an old JSON; reapply them via rules.
