"""Regression tests for classification, strict generation, and safe replacement."""
import argparse
import copy
import json
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import seriesset_pipeline as p


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.images = self.root / 'images'
        self.images.mkdir()
        self.output = self.root / 'out.json'
        self.report = self.root / 'report.json'
        self.log = self.root / 'failed.txt'

    def image(self, name):
        path = self.images / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def run_generator(self, *extra, dimensions=p.ReadResult(100, 200, 'mock')):
        argv = ['tool', 'generate', '--input', str(self.images), '--brain', 'HUA',
                '--preset', 'stitchedimage-z', '--output', str(self.output),
                '--report', str(self.report), '--log', str(self.log), '--thumbnail-mode', 'mapped', *extra]
        with patch.object(sys, 'argv', argv), patch.object(p, 'read_dimensions', return_value=dimensions):
            return p.main()

    def report_data(self):
        return json.loads(self.report.read_text())

    def config_args(self, **overrides):
        values = dict(preset='histology', config=None, **{key: None for key in p.DEFAULT_METADATA})
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_histology_tokens_are_exclusive(self):
        for token, expected in [('N', 'Nissl'), ('IHC', 'IHC'), ('I', 'IHC'), ('H', 'HE'),
                                ('HE', 'HE'), ('F', 'Fluoro'), ('M', 'Myelin'), ('My', 'Myelin'), ('C', 'C')]:
            path = self.images / f'CSHL-FB-IHC/CSHL-{token}1-2026.01.01-12.00.00_Brain_1_0001_lossy.jp2'
            matches = [s['name'] for s in p.PRESETS['histology']['series']
                       if p.match_series_files([path], self.images, s)]
            self.assertEqual(matches, [expected])

    def test_cli_overrides_series_and_does_not_mutate_preset(self):
        original = copy.deepcopy(p.PRESETS)
        config = p.build_config(self.config_args(bitdepth=16))
        self.assertTrue(all(s['bitdepth'] == 16 for s in config['series']))
        self.assertEqual(p.PRESETS, original)
        self.assertEqual(p.build_config(self.config_args())['series'][2]['bitdepth'], 12)

    def test_invalid_configurations(self):
        base = p.build_config(self.config_args())
        variants = []
        for key, value in [('resx', 0), ('thickness', float('nan')), ('nchannels', 1.5),
                           ('species', ''), ('orientation', 'wrong')]:
            c = copy.deepcopy(base)
            c['series'][0][key] = value
            variants.append(c)
        for change in [{'match': {}}, {'match': {'regex': '['}}, {'seriesID': 0},
                       {'sectionRegex': '['}, {'match': {'glob': '*.jp2', 'ignoreCase': 'yes'}}]:
            c = copy.deepcopy(base)
            c['series'][0].update(change)
            variants.append(c)
        c = copy.deepcopy(base)
        c['series'][1]['seriesID'] = c['series'][0]['seriesID']
        variants.append(c)
        for config in variants:
            with self.subTest(config=config), self.assertRaises((ValueError, p.re.error)):
                p.validate_config(config)

    def test_glob_case_and_combined_conditions(self):
        path = self.images / 'N1.JP2'
        rule = {'match': {'glob': '*.jp2', 'regex': '^N', 'target': 'name'}}
        self.assertEqual(p.match_series_files([path], self.images, rule), [path])
        rule['match']['ignoreCase'] = False
        self.assertEqual(p.match_series_files([path], self.images, rule), [])
        rule['match'].update(ignoreCase=True, regex='^F')
        self.assertEqual(p.match_series_files([path], self.images, rule), [])

    def test_duplicate_variants_never_write_even_allow_partial(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('StitchedImage_Z001_L001_lossy.jp2')
        self.output.write_text('existing')
        self.assertEqual(self.run_generator('--allow-partial'), 2)
        self.assertEqual(self.output.read_text(), 'existing')
        self.assertEqual({r['reason'] for r in self.report_data()['files']}, {'duplicate-section'})

    def test_multiple_levels_are_duplicates(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('StitchedImage_Z001_L002.jp2')
        self.assertEqual(self.run_generator(), 2)

    def test_explicit_exclusion_resolves_variant(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('StitchedImage_Z001_L001_lossy.jp2')
        self.assertEqual(self.run_generator('--exclude', '*_lossy.jp2'), 0)
        self.assertEqual(self.report_data()['counts'], {'included': 1, 'excluded': 1})

    def test_unmatched_blocks_and_preserves_output(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('unknown.jp2')
        self.output.write_text('existing')
        self.assertEqual(self.run_generator(), 2)
        self.assertEqual(self.output.read_text(), 'existing')
        self.assertFalse(self.report_data()['outputWritten'])
        self.assertIn('unmatched', self.log.read_text())

    def test_partial_is_explicit_and_nonzero(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('unknown.jp2')
        self.assertEqual(self.run_generator('--allow-partial'), 3)
        self.assertEqual(self.report_data()['status'], 'partial')
        self.assertTrue(self.report_data()['outputWritten'])

    def test_all_unreadable_still_reports(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.assertEqual(self.run_generator(dimensions=None), 2)
        self.assertEqual(self.report_data()['files'][0]['reason'], 'dimensions-unreadable')
        self.assertFalse(self.output.exists())

    def test_empty_scan_reports(self):
        self.assertEqual(self.run_generator(), 2)
        self.assertEqual(self.report_data()['discovered'], 0)

    def test_uppercase_extension_and_numeric_order(self):
        self.image('StitchedImage_Z012_L001.JP2')
        self.image('StitchedImage_Z002_L001.jp2')
        self.assertEqual(self.run_generator(), 0)
        sections = json.loads(self.output.read_text())[0]['sectionlist']['section']
        self.assertEqual([s['secnumber'] for s in sections], [2, 12])
        self.assertTrue(sections[-1]['thumbname'].endswith('.jpg'))
        self.assertEqual(self.log.read_text(), '')

    def test_ambiguous_series_is_fatal(self):
        self.image('StitchedImage_Z001_L001.jp2')
        config = self.root / 'config.json'
        series = copy.deepcopy(p.PRESETS['stitchedimage-z']['series'][0])
        second = {**series, 'name': 'Other', 'seriesID': 9}
        config.write_text(json.dumps({'series': [series, second]}))
        self.assertEqual(self.run_generator('--config', str(config), '--allow-partial'), 2)
        self.assertEqual(self.report_data()['files'][0]['reason'], 'ambiguous-series')

    def test_invalid_dimensions_block(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.assertEqual(self.run_generator(dimensions=p.ReadResult(0, 200, 'mock')), 2)

    def test_collision_cannot_replace_output_with_report(self):
        self.output.write_text('existing')
        self.assertEqual(self.run_generator('--report', str(self.output)), 2)
        self.assertEqual(self.output.read_text(), 'existing')

    def test_serialization_failure_preserves_destination(self):
        self.output.write_text('existing')
        with self.assertRaises(ValueError):
            p.write_json(self.output, {'bad': float('nan')}, backup=True)
        self.assertEqual(self.output.read_text(), 'existing')

    def test_replace_failure_preserves_destination_and_cleans_temporary(self):
        self.output.write_text('existing')
        with patch.object(p.os, 'replace', side_effect=OSError('simulated')), self.assertRaises(OSError):
            p.write_json(self.output, {'new': True}, backup=True)
        self.assertEqual(self.output.read_text(), 'existing')
        self.assertEqual(list(self.root.glob('.out.json.*')), [])
        self.assertEqual(next(self.root.glob('out.json.*.bak')).read_text(), 'existing')

    def test_successful_atomic_replacement_keeps_permissions(self):
        self.output.write_text('existing')
        self.output.chmod(0o640)
        p.write_json(self.output, {'new': True}, backup=True)
        self.assertEqual(json.loads(self.output.read_text()), {'new': True})
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o640)
        self.assertEqual(next(self.root.glob('out.json.*.bak')).read_text(), 'existing')

    def test_backend_rejects_partial_before_writing(self):
        with patch.object(sys, 'argv', ['tool', 'generate', '--input', str(self.images),
                                       '--brain', 'HUA', '--place-backend', '--allow-partial']):
            with self.assertRaises(SystemExit) as exc:
                p.main()
        self.assertEqual(exc.exception.code, 2)

    def test_histology_generation_keeps_stains_separate(self):
        for token in ('N', 'F', 'IHC'):
            self.image(f'CSHL-{token}1-2026.01.01-12.00.00_Brain_1_0001_lossy.jp2')
        self.assertEqual(self.run_generator('--preset', 'histology'), 0)
        result = json.loads(self.output.read_text())
        self.assertEqual({s['seriestypeName'] for s in result}, {'Nissl', 'Fluoro', 'IHC'})
        self.assertTrue(all(len(s['sectionlist']['section']) == 1 for s in result))

    def test_backend_success_automatically_backs_up(self):
        self.image('StitchedImage_Z001_L001.jp2')
        backend = self.root / 'backend'
        backend.mkdir()
        target = backend / 'seriessetHUA.json'
        target.write_text('previous backend JSON')
        argv = ['tool', 'generate', '--input', str(self.images), '--brain', 'HUA',
                '--preset', 'stitchedimage-z', '--place-backend', '--backend-dir', str(backend),
                '--thumbnail-mode', 'mapped']
        with patch.object(sys, 'argv', argv), patch.object(p, 'read_dimensions',
                                                         return_value=p.ReadResult(100, 200, 'mock')):
            self.assertEqual(p.main(), 0)
        self.assertEqual(next(backend.glob('*.bak')).read_text(), 'previous backend JSON')
        self.assertEqual(json.loads(target.read_text())[0]['seriessetID'], 'HUA')

    def test_write_failure_is_recorded(self):
        self.image('StitchedImage_Z001_L001.jp2')
        real_replace = p.os.replace
        def replace(source, target):
            if Path(target) == self.output:
                raise OSError('simulated output failure')
            return real_replace(source, target)
        with patch.object(p.os, 'replace', side_effect=replace):
            self.assertEqual(self.run_generator(), 2)
        self.assertEqual(self.report_data()['status'], 'write-failed')
        self.assertFalse(self.report_data()['outputWritten'])

    def test_config_malformed_series_and_invalid_id_are_clean_errors(self):
        config = self.root / 'bad.json'
        config.write_text('{"series": null}')
        self.assertEqual(self.run_generator('--config', str(config)), 2)
        self.assertEqual(self.run_generator('--seriesset-id', '../escape'), 2)

    def test_real_jp2_header_when_pillow_supports_jpeg2000(self):
        try:
            from PIL import Image, features
        except ImportError:
            self.skipTest('Pillow unavailable')
        if not features.check('jpg_2000'):
            self.skipTest('Pillow JPEG2000 unavailable')
        path = self.images / 'StitchedImage_Z001_L001.jp2'
        Image.new('L', (13, 17), color=128).save(path, format='JPEG2000')
        result = p.read_dimensions(path)
        self.assertEqual((result.width, result.height), (13, 17))

    def test_color_preset_survives_generation(self):
        self.image('StitchedImage_Z001_L001.jp2')
        preset = {'mode': 'grayscale', 'gamma': 1, 'gray': {'min': 0, 'max': 2000}}
        series = copy.deepcopy(p.PRESETS['stitchedimage-z']['series'][0])
        series['colorPreset'] = preset
        config = self.root / 'color.json'
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 0)
        result = json.loads(self.output.read_text())[0]
        self.assertEqual(result['colorPreset'], preset)
        self.assertEqual(self.report_data()['effectiveConfig']['series'][0]['colorPreset'], preset)

    def test_color_preset_omitted_when_not_configured_and_copied(self):
        config = p.build_config(self.config_args())
        series = config['series'][0]
        result = p.make_series_object('1', '/brainimg/B/', config, series, [])
        self.assertNotIn('colorPreset', result)
        series['colorPreset'] = {'mode': 'grayscale', 'gamma': 1, 'gray': {'min': 0, 'max': 2000}}
        result = p.make_series_object('1', '/brainimg/B/', config, series, [])
        result['colorPreset']['gray']['max'] = 5
        self.assertEqual(series['colorPreset']['gray']['max'], 2000)

    def test_rgb_preset_survives_generation(self):
        self.image('PTM980-N20-2026.04.14-17.15.05_PTM980_1_0020_lossy.jp2')
        preset = {'mode': 'rgb', 'gamma': 1,
                  **{c: {'min': 0, 'max': 255} for c in ('red', 'green', 'blue')}}
        series = copy.deepcopy(p.PRESETS['histology']['series'][4])
        series['colorPreset'] = preset
        config = self.root / 'rgb.json'
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 0)
        self.assertEqual(json.loads(self.output.read_text())[0]['colorPreset'], preset)

    def test_invalid_rgb_bounds_and_channels(self):
        valid = {'mode': 'rgb', 'gamma': 1,
                 **{c: {'min': 0, 'max': 255} for c in ('red', 'green', 'blue')}}
        variants = []
        for channel in ('red', 'green', 'blue'):
            missing = copy.deepcopy(valid)
            del missing[channel]
            variants.append(missing)
            for bounds in ({'min': 5, 'max': 1}, {'min': 0, 'max': float('inf')},
                           {'min': False, 'max': 255}, {'min': 0}, 'invalid'):
                invalid = copy.deepcopy(valid)
                invalid[channel] = bounds
                variants.append(invalid)
        variants.append({**valid, 'gray': {'min': 0, 'max': 255}})
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):
                p.validate_color_preset(value, 'test')

    def test_invalid_color_presets_rejected(self):
        valid = {'mode': 'grayscale', 'gamma': 1, 'gray': {'min': 0, 'max': 2000}}
        variants = [None, [], {}, {**valid, 'mode': 'unknown'},
                    {**valid, 'typo': 1}, {**valid, 'gamma': True},
                    {**valid, 'gamma': 0}, {**valid, 'gamma': float('inf')},
                    {**valid, 'gray': {'min': 0}},
                    {**valid, 'gray': {'min': 0, 'max': 0}},
                    {**valid, 'gray': {'min': 2, 'max': 1}},
                    {**valid, 'gray': {'min': '0', 'max': 2000}},
                    {**valid, 'gray': {'min': 0, 'max': float('nan')}}]
        for value in variants:
            config = p.build_config(self.config_args())
            config['series'][0]['colorPreset'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                p.validate_config(config)

    def test_invalid_color_preserves_existing_output(self):
        self.output.write_text('existing')
        config = self.root / 'color.json'
        series = copy.deepcopy(p.PRESETS['stitchedimage-z']['series'][0])
        series['colorPreset'] = {'mode': 'grayscale', 'gamma': -1, 'gray': {'min': 0, 'max': 2000}}
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 2)
        self.assertEqual(self.output.read_text(), 'existing')

    def test_custom_thumbnail_naming_and_default(self):
        path = self.image('PTM980-N20-2026.04.14-17.15.05_PTM980_1_0020_lossy.jp2')
        series = copy.deepcopy(p.PRESETS['histology']['series'][4])
        series['thumbnail'] = {'regex': r'_lossy\.jp2$', 'replacement': '.png'}
        config = self.root / 'thumb.json'
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 0)
        section = json.loads(self.output.read_text())[0]['sectionlist']['section'][0]
        self.assertTrue(section['thumbname'].endswith('_0020.png'))
        self.assertTrue(section['imgfname'].endswith('_0020_lossy.jp2'))
        del series['thumbnail']
        with patch.object(p, 'read_dimensions', return_value=p.ReadResult(10, 20, 'mock')):
            section = p.build_sections([path], self.images, '/brainimg/PTM980/', series, [])[0]
        self.assertTrue(section['thumbname'].endswith('_0020_lossy.jpg'))

    def test_unmatched_thumbnail_rule_blocks_output(self):
        self.image('StitchedImage_Z001_L001.jp2')
        config = self.root / 'thumb.json'
        series = copy.deepcopy(p.PRESETS['stitchedimage-z']['series'][0])
        series['thumbnail'] = {'regex': r'_lossy\.jp2$', 'replacement': '.png'}
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 2)
        self.assertFalse(self.output.exists())
        self.assertIn('thumbnail-rule', self.report_data()['files'][0]['reason'])

    def test_invalid_thumbnail_configurations(self):
        for value in (None, {}, {'regex': '[' , 'replacement': '.png'},
                      {'regex': '.jp2$', 'replacement': 5},
                      {'regex': '(x)', 'replacement': r'\2'}):
            config = p.build_config(self.config_args())
            config['series'][0]['thumbnail'] = value
            with self.subTest(value=value), self.assertRaises((ValueError, p.re.error)):
                p.validate_config(config)

    def test_auto_thumbnail_png_preferred_and_logical_root_retained(self):
        image = self.image('StitchedImage_Z001_L001_lossy.jp2')
        thumbs = self.root / 'thumbnails'
        thumbs.mkdir()
        (thumbs / (image.stem + '.jpg')).touch()
        (thumbs / 'StitchedImage_Z001_L001.png').touch()
        # Auto mode must ignore older explicit naming rules.
        self.assertEqual(self.run_generator('--thumbnail-mode', 'auto', '--thumbnail-dir', str(thumbs)), 0)
        section = json.loads(self.output.read_text())[0]['sectionlist']['section'][0]
        self.assertEqual(section['thumbname'], '/brainimg/HUA/StitchedImage_Z001_L001.png')
        self.assertEqual(self.report_data()['thumbnailDirectory'], str(thumbs))

    def test_auto_thumbnail_jpg_fallback_and_missing_blocks(self):
        image = self.image('StitchedImage_Z001_L001_lossy.jp2')
        thumbs = self.root / 'thumbnails'
        thumbs.mkdir()
        jpg = thumbs / (image.stem + '.jpg')
        jpg.touch()
        self.assertEqual(self.run_generator('--thumbnail-mode', 'auto', '--thumbnail-dir', str(thumbs)), 0)
        section = json.loads(self.output.read_text())[0]['sectionlist']['section'][0]
        self.assertTrue(section['thumbname'].endswith('_lossy.jpg'))
        previous = self.output.read_text()
        jpg.unlink()
        self.assertEqual(self.run_generator('--thumbnail-mode', 'auto', '--thumbnail-dir', str(thumbs)), 2)
        self.assertEqual(self.output.read_text(), previous)
        self.assertIn('thumbnail-not-found', self.report_data()['files'][0]['reason'])

    def test_auto_thumbnail_default_directory(self):
        image = self.image('StitchedImage_Z001_L001.jp2')
        with patch.object(p, 'find_thumbnail', return_value='StitchedImage_Z001_L001.png') as lookup:
            self.assertEqual(self.run_generator('--thumbnail-mode', 'auto'), 0)
        self.assertEqual(lookup.call_args.args[1], Path('/brainimg/thumbnails/HUA'))

    def test_thumbnail_candidate_variants(self):
        image = Path('PTM980_N20_lossy.jp2')
        thumbs = self.root / 'thumbnails'
        thumbs.mkdir()
        for name in ('PTM980_N20.png', 'PTM980_N20_lossy.png',
                     'PTM980_N20.jpg', 'PTM980_N20_lossy.jpg'):
            with self.subTest(name=name):
                candidate = thumbs / name
                candidate.touch()
                self.assertEqual(p.find_thumbnail(image, thumbs), name)
                candidate.unlink()
        self.assertIsNone(p.find_thumbnail(image, thumbs))

    def test_visibility_policy_preserved_without_filtering_sections(self):
        self.image('StitchedImage_Z001_L001.jp2')
        policy = {'mode': 'allow', 'allow': [], 'deny': [1, 37],
                  'updatedAt': '2026-07-07T17:08:18.850Z', 'updatedBy': 'ubuntu'}
        series = copy.deepcopy(p.PRESETS['stitchedimage-z']['series'][0])
        series['visibilityPolicy'] = policy
        config = self.root / 'policy.json'
        config.write_text(json.dumps({'series': [series]}))
        self.assertEqual(self.run_generator('--config', str(config)), 0)
        result = json.loads(self.output.read_text())[0]
        self.assertEqual(result['visibilityPolicy'], policy)
        self.assertEqual(len(result['sectionlist']['section']), 1)
        defaults = p.build_config(self.config_args())
        copied = p.make_series_object('1', '/brainimg/B/', defaults, series, [])
        copied['visibilityPolicy']['deny'].append(99)
        self.assertNotIn(99, policy['deny'])
        self.assertNotIn('visibilityPolicy', p.make_series_object('1', '/brainimg/B/', defaults, defaults['series'][0], []))

    def test_invalid_visibility_policy_rejected(self):
        valid = {'mode': 'allow', 'allow': [], 'deny': [1]}
        for value in (None, {}, {**valid, 'mode': ''}, {**valid, 'allow': 'all'},
                      {**valid, 'deny': [True]}, {**valid, 'deny': [-1]},
                      {**valid, 'updatedBy': 5}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                p.validate_visibility_policy(value, 'test')

    def test_suppression_cli_token_formats_preserved(self):
        config = p.build_config(self.config_args())
        policy = {'mode': 'allow', 'deny': ['300-360', 12, '14', ' 20 - 25 ', '30-10', 0],
                  'updatedBy': 'somesh', 'updatedAt': '2025-10-28T15:12:00Z'}
        config['series'][0]['visibilityPolicy'] = policy
        p.validate_config(config)
        result = p.make_series_object('1', '/brainimg/B/', config, config['series'][0], [])
        self.assertEqual(result['visibilityPolicy'], policy)
        self.assertNotIn('allow', result['visibilityPolicy'])
        for token in ('bad', '1-2-3', 1.5, None, True, '-1'):
            with self.subTest(token=token), self.assertRaises(ValueError):
                p.validate_visibility_policy({'mode': 'deny', 'allow': [token]}, 'test')

    def test_cli_suppression_optional_and_preserves_sections(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.image('StitchedImage_Z002_L001.jp2')
        self.assertEqual(self.run_generator('--deny', '1,300-360', '--suppression-series', 'fluoro',
                                            '--suppression-user', 'somesh'), 0)
        result = json.loads(self.output.read_text())[0]
        self.assertEqual(result['visibilityPolicy']['deny'], ['1', '300-360'])
        self.assertEqual(result['visibilityPolicy']['updatedBy'], 'somesh')
        self.assertEqual(len(result['sectionlist']['section']), 2)
        self.assertEqual(self.report_data()['suppression'][0]['seriesID'], 3)
        self.assertEqual(self.run_generator(), 0)
        self.assertNotIn('visibilityPolicy', json.loads(self.output.read_text())[0])

    def test_suppression_policy_multi_series_flags_and_precedence(self):
        for token in ('N', 'HE'):
            self.image(f'PTM980-{token}1-2026.04.14-17.15.05_PTM980_1_0001_lossy.jp2')
        policy = self.root / 'suppression.json'
        policy.write_text(json.dumps({'rules': [
            {'matchSeriestype': 'Nissl', 'deny': ['1-10'], 'hide': [1], 'flag': 'artifact', 'note': 'tear'},
            {'matchSeriesID': [1], 'show': ['1'], 'forceShow': ['1']},
            {'matchSeriestype': 'HE', 'mode': 'deny', 'allow': [1]}
        ]}))
        self.assertEqual(self.run_generator('--preset', 'histology', '--suppression-policy', str(policy)), 0)
        result = {s['seriestypeName']: s for s in json.loads(self.output.read_text())}
        n = result['Nissl']['sectionlist']['section'][0]
        self.assertFalse(n['suppressed'])
        self.assertTrue(n['forceShow'])
        self.assertEqual(n['flags'], ['artifact'])
        self.assertEqual(n['note'], 'tear')
        self.assertNotIn('flags', result['HE']['sectionlist']['section'][0])
        self.assertEqual(result['HE']['visibilityPolicy']['allow'], [1])

    def test_bad_suppression_and_missing_target_preserve_output(self):
        self.image('StitchedImage_Z001_L001.jp2')
        self.output.write_text('existing')
        for extra in (('--deny', '1'), ('--deny', 'bad', '--suppression-all'),
                      ('--deny', '1', '--suppression-series', 'Typo'),
                      ('--suppression-series', 'Fluoro')):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_generator(*extra), 2)
                self.assertEqual(self.output.read_text(), 'existing')

    def test_suppression_ranges_do_not_expand_and_empty_list_clears(self):
        self.assertTrue(p.matches_section(5, ['999999999999999999999-1']))
        self.assertFalse(p.matches_section(5, [1, '10-20']))
        self.image('StitchedImage_Z001_L001.jp2')
        self.assertEqual(self.run_generator('--deny', '', '--suppression-all'), 0)
        self.assertEqual(json.loads(self.output.read_text())[0]['visibilityPolicy']['deny'], [])

    def test_policy_then_cli_override(self):
        self.image('StitchedImage_Z001_L001.jp2')
        policy = self.root / 'suppression.json'
        policy.write_text(json.dumps({'rules': [{'allSeries': True, 'deny': [1, 2]}]}))
        self.assertEqual(self.run_generator('--suppression-policy', str(policy), '--deny', '3',
                                            '--suppression-all'), 0)
        self.assertEqual(json.loads(self.output.read_text())[0]['visibilityPolicy']['deny'], ['3'])

    def test_bad_section_capture_is_a_failure_not_exception(self):
        self.assertIsNone(p.parse_section_number('foo.jp2', r'(foo)'))


if __name__ == '__main__':
    unittest.main()
