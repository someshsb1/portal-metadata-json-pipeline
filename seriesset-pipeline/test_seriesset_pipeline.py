import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import seriesset_pipeline as pipeline


class StitchedImageZTests(unittest.TestCase):
    def test_lossy_and_original_filenames(self):
        series = pipeline.PRESETS["stitchedimage-z"]["series"][0]
        root = Path("/images")
        for suffix in (".jp2", "_lossy.jp2"):
            for number in (1, 12, 260):
                filename = f"StitchedImage_Z{number:03d}_L007{suffix}"
                with self.subTest(filename=filename):
                    path = root / filename
                    self.assertEqual(
                        pipeline.match_series_files([path], root, series), [path]
                    )
                    self.assertEqual(
                        pipeline.parse_section_number(filename, series["sectionRegex"]),
                        number,
                    )
                    self.assertEqual(
                        pipeline.classify_filename(filename), "stitchedimage_z_l"
                    )

    def test_generate_260_lossy_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            images = root / "HUA_160611"
            images.mkdir()
            for number in range(1, 261):
                (images / f"StitchedImage_Z{number:03d}_L001_lossy.jp2").touch()
            output = root / "seriessetHUA_160611.json"
            args = [
                "seriesset_pipeline.py", "generate",
                "--input", str(images), "--brain", "HUA_160611",
                "--preset", "stitchedimage-z", "--orientation", "coronal",
                "--species", "mouse", "--output", str(output),
                "--thumbnail-mode", "mapped",
            ]
            # Synthetic files exercise naming and JSON generation; dimensions
            # are mocked because the actual JP2 images live on the server.
            with patch.object(sys, "argv", args), patch.object(
                pipeline, "read_dimensions",
                return_value=pipeline.ReadResult(100, 200, "test"),
            ):
                self.assertEqual(pipeline.main(), 0)

            series, = json.loads(output.read_text())
            self.assertEqual(series["seriessetID"], "HUA_160611")
            self.assertEqual(series["orientation"], "coronal")
            sections = series["sectionlist"]["section"]
            self.assertEqual([s["secnumber"] for s in sections], list(range(1, 261)))
            self.assertEqual(
                sections[0]["imgfname"],
                "/brainimg/HUA_160611/StitchedImage_Z001_L001_lossy.jp2",
            )
            self.assertEqual(
                sections[-1]["thumbname"],
                "/brainimg/HUA_160611/StitchedImage_Z260_L001_lossy.jpg",
            )
            self.assertFalse((root / "failed_files_seriessetgen.txt").exists())


if __name__ == "__main__":
    unittest.main()
