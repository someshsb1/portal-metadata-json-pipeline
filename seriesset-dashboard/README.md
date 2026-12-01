# Seriesset Generator

Simple web dashboard for generating BrainViewer `seriesset*.json` files from internal NFS brain folders.

## Run

```bash
cd /home/someshbalani/somesh/seriessetGen/seriesset-dashboard
python3.8 server.py --port 8765
```

Open `http://127.0.0.1:8765`.

## Workflow

1. **Paste Brain Images Folder**: Paste an NFS path (e.g. `/nfs/data/main/M38/main/mba_converted_imaging_data/PMD3668/PMD3668/`) and click **Scan Folder**.
   - Automatically selects `*_lossy.jp2` when present, falls back to `.jp2` if no lossy/lossless exists, and ignores `*_lossless.jp2`.
   - Pick **Thumbnail Extension** (`Auto`, `.jpg`, or `.png`) based on what is available in your folder.
2. **Metadata & Color Preset**: Review/edit series metadata and color preset (`RGB 0–255`, `Fluoro 0–4000`, `Gray 0–2000`, `Gray 0–45000`).
3. **Hide Sections**: Check **Hide** on individual sections or enter numbers/ranges (`1-5, 37, 40`).
4. **Save / Download JSON**: Click **Save JSON** or **Download JSON**.

## Tests

```bash
python3.8 -m unittest discover -s . -v
```
