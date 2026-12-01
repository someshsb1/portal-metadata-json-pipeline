"""End-to-end tests for Seriesset Generator adapter, fast JP2 reader, and HTTP server."""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DASHBOARD_DIR = Path(__file__).resolve().parent
PIPELINE_DIR = DASHBOARD_DIR.parent / "seriesset-pipeline"
for p in (str(DASHBOARD_DIR), str(PIPELINE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pipeline_adapter as adapter  # noqa: E402
import server as dashboard_server  # noqa: E402


def make_minimal_jp2_bytes(width: int, height: int, nchannels: int = 3, bitdepth: int = 8) -> bytes:
    """Build a minimal valid ISO-15444-1 JP2 container header (signature + ftyp + jp2h/ihdr)."""
    ihdr_payload = struct.pack(">IIHBBBB", height, width, nchannels, bitdepth - 1, 7, 0, 0)
    ihdr_box = struct.pack(">I4s", 8 + len(ihdr_payload), b"ihdr") + ihdr_payload
    jp2h_box = struct.pack(">I4s", 8 + len(ihdr_box), b"jp2h") + ihdr_box
    ftyp_box = struct.pack(">I4s", 12, b"ftyp") + b"jp2 "
    return b"\x00\x00\x00\x0cjP  \r\n\x87\n" + ftyp_box + jp2h_box


class DashboardWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.nfs_brain = self.root / "nfs" / "data" / "main" / "PMD3668" / "PMD3668"
        self.nfs_brain.mkdir(parents=True)
        self.thumbs = self.root / "nfs_thumbs" / "PMD3668"
        self.thumbs.mkdir(parents=True)
        self.output_dir = self.root / "outputs"
        self.output_dir.mkdir()

    def write_jp2(self, filename: str, width: int = 2400, height: int = 1800,
                  nchannels: int = 3, bitdepth: int = 8) -> Path:
        p = self.nfs_brain / filename
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(make_minimal_jp2_bytes(width, height, nchannels=nchannels, bitdepth=bitdepth))
        return p

    def test_fast_jp2_header_reader_jp2_and_j2k(self) -> None:
        jp2 = self.write_jp2("test_ihdr.jp2", width=48538, height=35841)
        res = adapter.read_dimensions_jp2_header(jp2)
        self.assertIsNotNone(res)
        self.assertEqual((res.width, res.height, res.reader), (48538, 35841, "jp2-header"))

        j2k = self.nfs_brain / "test_raw.jp2"
        j2k.write_bytes(b"\xff\x4f\xff\x51" + b"\x00\x2f\x00\x00" + struct.pack(">IIII", 1200, 900, 0, 0) + b"\x00" * 20)
        res2 = adapter.read_dimensions_jp2_header(j2k)
        self.assertEqual((res2.width, res2.height), (1200, 900))

    def test_smart_scan_variants_and_thumbnail_selection(self) -> None:
        self.write_jp2("PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001_lossy.jp2", 1000, 800)
        self.write_jp2("PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001_lossless.jp2", 1000, 800)
        self.write_jp2("PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001.jp2", 1000, 800)
        (self.nfs_brain / "PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        self.write_jp2("PMD3668-N2-2026.01.01-12.05.00_PMD3668_2_0002.jp2", 1100, 850)
        (self.thumbs / "PMD3668-N2-2026.01.01-12.05.00_PMD3668_2_0002.jpg").write_bytes(b"\xff\xd8\xff")

        self.write_jp2("PMD3668-F1-2026.01.01-12.10.00_PMD3668_1_0003.jp2", 1200, 900)

        res = adapter.smart_scan_to_seriesset({
            "inputDir": str(self.nfs_brain),
            "thumbnailDir": str(self.thumbs),
            "outputDir": str(self.output_dir),
        })
        self.assertEqual(res["brain"], "PMD3668")
        self.assertEqual(res["webRoot"], "/brainimg/PMD3668/")
        self.assertEqual(res["summary"]["preferredLossyCount"], 1)
        self.assertEqual(res["summary"]["plainFallbackCount"], 2)
        self.assertEqual(res["summary"]["ignoredLosslessCount"], 1)
        self.assertEqual(res["summary"]["ignoredPlainDuplicateCount"], 1)
        self.assertEqual(res["summary"]["availableThumbCounts"], {"png": 1, "jpg": 1})

        by_name = {s["seriestypeName"]: s for s in res["series"]}
        self.assertEqual(set(by_name), {"Nissl", "Fluoro"})
        n_secs = by_name["Nissl"]["sectionlist"]["section"]
        self.assertEqual(n_secs[0]["imgfname"], "/brainimg/PMD3668/PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001_lossy.jp2")
        self.assertEqual(n_secs[0]["thumbname"], "/brainimg/PMD3668/PMD3668-N1-2026.01.01-12.00.00_PMD3668_1_0001.png")
        self.assertEqual(n_secs[1]["imgfname"], "/brainimg/PMD3668/PMD3668-N2-2026.01.01-12.05.00_PMD3668_2_0002.jp2")
        self.assertEqual(n_secs[1]["thumbname"], "/brainimg/PMD3668/PMD3668-N2-2026.01.01-12.05.00_PMD3668_2_0002.jpg")
        self.assertEqual(by_name["Fluoro"]["sectionlist"]["section"][0]["thumbname"],
                         "/brainimg/PMD3668/PMD3668-F1-2026.01.01-12.10.00_PMD3668_1_0003.jpg")

        jpg_res = adapter.smart_scan_to_seriesset({
            "inputDir": str(self.nfs_brain),
            "thumbnailDir": str(self.thumbs),
            "thumbExt": ".jpg",
        })
        jpg_n = {s["seriestypeName"]: s for s in jpg_res["series"]}["Nissl"]["sectionlist"]["section"]
        self.assertTrue(all(sec["thumbname"].endswith(".jpg") for sec in jpg_n))

        png_res = adapter.smart_scan_to_seriesset({
            "inputDir": str(self.nfs_brain),
            "thumbnailDir": str(self.thumbs),
            "thumbExt": ".png",
        })
        png_n = {s["seriestypeName"]: s for s in png_res["series"]}["Nissl"]["sectionlist"]["section"]
        self.assertTrue(all(sec["thumbname"].endswith(".png") for sec in png_n))

    def test_smart_scan_stp_matches_production_seriesset_json(self) -> None:
        self.write_jp2("StitchedImage_Z001_L001_lossless.jp2", 8557, 11377, nchannels=1, bitdepth=16)
        self.write_jp2("StitchedImage_Z001_L001.jp2", 8557, 11377, nchannels=1, bitdepth=16)
        self.write_jp2("StitchedImage_Z004_L001.jp2", 8557, 11377, nchannels=1, bitdepth=16)

        res = adapter.smart_scan_to_seriesset({"inputDir": str(self.nfs_brain)})
        self.assertEqual(res["detectedFamily"], "stp")
        series = res["series"][0]
        self.assertEqual(series["seriestypeName"], "STP")
        self.assertEqual(series["seriesID"], 5)
        self.assertEqual(series["nchannels"], 1)
        self.assertEqual(series["bitdepth"], 16)
        self.assertEqual(series["colorPreset"], {"mode": "grayscale", "gamma": 1, "gray": {"min": 0, "max": 2000}})
        self.assertEqual(res["summary"]["gapsBySeries"]["STP"], ["2-3"])

    def test_duplicate_section_picks_latest_timestamped_rescan(self) -> None:
        older = self.write_jp2("MD924-N8-2023.08.17-14.30.19_MD924_4_0032_lossy.jp2", 1000, 800)
        newer = self.write_jp2("MD924-N8-2023.08.28-19.17.24_MD924_4_0032_lossy.jp2", 1000, 800)
        os.utime(newer, (1000000, 1000000))
        os.utime(older, (2000000, 2000000))

        res = adapter.smart_scan_to_seriesset({
            "inputDir": str(self.nfs_brain),
            "brain": "MD924",
            "seriessetID": "MD924",
        })
        secs = res["series"][0]["sectionlist"]["section"]
        self.assertEqual(len(secs), 1)
        self.assertEqual(
            secs[0]["imgfname"],
            "/brainimg/MD924/MD924-N8-2023.08.28-19.17.24_MD924_4_0032_lossy.jp2",
        )
        self.assertTrue(any("picked latest MD924-N8-2023.08.28-19.17.24" in w for w in res["summary"]["duplicateWarnings"]))

    def test_http_endpoints_save_and_nested_thumbnails(self) -> None:
        self.write_jp2("405/A5_405_slice0001_stitched.jp2", 2000, 1500, nchannels=1, bitdepth=16)
        (self.nfs_brain / "405" / "A5_405_slice0001_stitched.png").write_bytes(b"\x89PNG\r\n\x1a\n")

        dc_dir = self.root / "datacards_out"
        dc_dir.mkdir()
        httpd = dashboard_server.create_server("127.0.0.1", 0, output_dir=self.output_dir, datacard_dir=dc_dir)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)

        def call(method: str, path: str, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
            if data is not None:
                req.add_header("Content-Type", "application/json")
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        status, boot = call("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(boot["defaultOutputDir"], str(self.output_dir))
        self.assertEqual(boot["defaultDatacardDir"], str(dc_dir))

        status, job = call("POST", "/api/jobs/smart-scan", {"inputDir": str(self.nfs_brain), "seriessetID": "5555"})
        self.assertEqual(status, 202)
        for _ in range(40):
            _, job_state = call("GET", f"/api/jobs/{job['jobID']}")
            if job_state["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)

        self.assertEqual(job_state["status"], "completed")
        scan_res = job_state["result"]
        self.assertEqual(Path(scan_res["suggestedOutputPath"]).parent, self.output_dir.resolve())
        self.assertEqual(Path(scan_res["suggestedDatacardPath"]).parent, dc_dir.resolve())

        # Path status check before and after saving
        _, pre_status = call(
            "GET",
            f"/api/path-status?outputPath={scan_res['suggestedOutputPath']}&datacardPath={scan_res['suggestedDatacardPath']}",
        )
        self.assertFalse(pre_status["outputExists"])
        self.assertFalse(pre_status["datacardExists"])

        # Save seriesset + datacard
        scan_res["series"][0]["visibilityPolicy"] = {"mode": "allow", "allow": [], "deny": [1]}
        _, save_ss = call("POST", "/api/seriesset/save", {
            "path": scan_res["suggestedOutputPath"],
            "series": scan_res["series"],
        })
        self.assertTrue(save_ss["saved"])

        card = adapter.build_datacard_from_series(
            scan_res["series"],
            brain="PMD3668",
            injections=[{"construct": "CTb", "AP_ML_SI": [-4.5, -0.8, 2.25], "region": "Visual area 2"}],
        )
        _, save_dc = call("POST", "/api/datacard/save", {
            "path": scan_res["suggestedDatacardPath"],
            "datacard": card,
        })
        self.assertTrue(save_dc["saved"])
        self.assertEqual(json.loads(Path(scan_res["suggestedDatacardPath"]).read_text())["construct_1"], "CTb")

        _, post_status = call(
            "GET",
            f"/api/path-status?outputPath={scan_res['suggestedOutputPath']}&datacardPath={scan_res['suggestedDatacardPath']}",
        )
        self.assertTrue(post_status["outputExists"])
        self.assertTrue(post_status["datacardExists"])

        with urlopen(
            f"http://127.0.0.1:{port}/api/thumbnail?inputDir={self.nfs_brain}"
            f"&postfilepath=/brainimg/PMD3668/&thumbname=/brainimg/PMD3668/405/A5_405_slice0001_stitched.png"
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.read().startswith(b"\x89PNG"))

        with self.assertRaises(HTTPError) as exc:
            urlopen(f"http://127.0.0.1:{port}/api/thumbnail?inputDir={self.nfs_brain}&thumbname=/etc/passwd")
        self.assertEqual(exc.exception.code, 403)

    def test_golden_parity_against_production_seriesset_jsons(self) -> None:
        json_dir = DASHBOARD_DIR.parent / "seriessetJSON"
        if not json_dir.is_dir():
            self.skipTest("seriessetJSON directory not present")

        golden_cases = [
            "seriesset1.json",
            "seriesset1497.json",
            "seriessetA4.json",
            "seriessetA2_combine.json",
            "seriessettyrionCombined.json",
            "seriesset100012.json",
            "seriesset100015.json",
            "seriesset9004.json",
            "seriesset919191_6.json",
            "seriesset850008.json",
        ]

        for filename in golden_cases:
            ref_path = json_dir / filename
            if not ref_path.is_file():
                continue
            with self.subTest(filename=filename):
                raw = json.loads(ref_path.read_text(encoding="utf-8"))
                ref_series = [raw] if isinstance(raw, dict) else raw
                adapter.validate_seriesset_series_list(ref_series)
                first_img = ref_series[0]["sectionlist"]["section"][0]["imgfname"].lstrip("/")
                parts = first_img.split("/", 2)
                brain = parts[1]
                web_root = f"/{parts[0]}/{brain}/"

                case_dir = self.root / "golden" / filename.replace(".json", "") / brain
                case_dir.mkdir(parents=True, exist_ok=True)
                expected_by_name = {}
                for s in ref_series:
                    secs = s["sectionlist"]["section"]
                    sample = [secs[0]] + ([secs[len(secs) // 2]] if len(secs) > 2 else []) + ([secs[-1]] if len(secs) > 1 else [])
                    nc = int(s.get("nchannels") or 3)
                    bd = int(s.get("bitdepth") or 8)
                    for sec in sample:
                        rel = sec["imgfname"].lstrip("/").split("/", 2)[2]
                        jp2_path = case_dir / rel
                        jp2_path.parent.mkdir(parents=True, exist_ok=True)
                        jp2_path.write_bytes(make_minimal_jp2_bytes(int(sec["width"]), int(sec["height"]), nc, bd))
                    expected_by_name[s["seriestypeName"]] = {
                        "seriesID": s["seriesID"],
                        "nchannels": nc,
                        "bitdepth": bd,
                        "postfilepath": s["postfilepath"],
                        "colorPresetMode": (s.get("colorPreset") or {}).get("mode"),
                        "by_sec": {sec["secnumber"]: sec for sec in sample},
                    }

                res = adapter.smart_scan_to_seriesset({
                    "inputDir": str(case_dir),
                    "brain": brain,
                    "seriessetID": str(ref_series[0]["seriessetID"]),
                    "webRoot": web_root,
                    "orientation": ref_series[0]["orientation"],
                    "species": ref_series[0]["species"],
                })
                gen_by_name = {s["seriestypeName"]: s for s in res["series"]}
                self.assertEqual(set(gen_by_name), set(expected_by_name))
                for sname, exp in expected_by_name.items():
                    gs = gen_by_name[sname]
                    self.assertEqual(gs["seriesID"], exp["seriesID"])
                    self.assertEqual(gs["nchannels"], exp["nchannels"])
                    self.assertEqual(gs["bitdepth"], exp["bitdepth"])
                    self.assertEqual(gs["postfilepath"], exp["postfilepath"])
                    if exp["colorPresetMode"]:
                        self.assertEqual(gs["colorPreset"]["mode"], exp["colorPresetMode"])
                    g_by_sec = {x["secnumber"]: x for x in gs["sectionlist"]["section"]}
                    self.assertEqual(set(g_by_sec), set(exp["by_sec"]))
                    for secnum, exp_sec in exp["by_sec"].items():
                        self.assertEqual(g_by_sec[secnum]["imgfname"], exp_sec["imgfname"])
                        self.assertEqual(g_by_sec[secnum]["width"], int(exp_sec["width"]))
                        self.assertEqual(g_by_sec[secnum]["height"], int(exp_sec["height"]))

    def test_all_real_datacards_json_validate_and_parse(self) -> None:
        dc_dir = DASHBOARD_DIR.parent / "datacardsJSON"
        if not dc_dir.is_dir():
            self.skipTest("datacardsJSON directory not present")
        files = sorted(dc_dir.glob("*.json"))
        self.assertGreater(len(files), 2000)
        for p in files:
            card = json.loads(p.read_text(encoding="utf-8"))
            adapter.validate_datacard(card)
            adapter.parse_datacard_injections(card)


if __name__ == "__main__":
    unittest.main()
