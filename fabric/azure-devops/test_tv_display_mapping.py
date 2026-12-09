"""Run with TV_MAPPING_FIXTURES pointing to a private Git-format dev snapshot.

Uses the real pinned fabric-cicd parameter engine. Never authenticates or publishes.
"""
import copy
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fabric_cicd import FabricWorkspace
from fabric_cicd._parameter._parameter import Parameter

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('tv_release', HERE / 'deploy-tv-display.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        shutil.copytree(os.environ['TV_MAPPING_FIXTURES'], self.source)
        self.stage = self.base / 'stage'

    def prepare(self):
        return release.prepare(self.source, self.stage, HERE / 'tv-display.parameters.yml')

    def contents(self):
        return {name: (folder / release.ITEMS[name][1]).read_text(encoding='utf-8-sig')
                for name, folder in release.discover(self.stage).items()}

    def test_actual_accepted_dev_maps_to_pi02_and_typed_cleanup(self):
        report = self.prepare()
        defaults = release.validate_mapped(self.contents())
        self.assertIs(defaults['pisignage_dry_run'], False)
        self.assertIs(defaults['pisignage_cleanup_enabled'], True)
        self.assertEqual(json.loads(defaults['pisignage_players_json']), ['VinsonPi02'])
        self.assertEqual(report['cleanupKeepBatches'], 2)

    def test_repairs_array_default_and_raw_roster_expression(self):
        folder = release.discover(self.source)['PL_TV_Display_Export_Parameterized']
        file = folder / 'pipeline-content.json'
        pipeline = json.loads(file.read_text())
        pipeline['properties']['parameters']['pisignage_players_json']['defaultValue'] = ['VinsonPi02']
        activity = next(a for a in pipeline['properties']['activities'] if a['name'] == 'NB_PiSignage_Deploy')
        activity['typeProperties']['parameters']['EXPECTED_PLAYER_NAMES_JSON']['value']['value'] = '@pipeline().parameters.pisignage_players_json'
        file.write_text(json.dumps(pipeline))
        self.prepare()
        self.assertIsInstance(release.validate_mapped(self.contents())['pisignage_players_json'], str)

    def test_untracked_tv_item_blocks_deployment(self):
        folder = release.discover(self.source)['NB_PiSignage_Deploy']
        (folder / '.platform').unlink()
        with self.assertRaisesRegex(ValueError, 'Commit the three accepted dev TV items'):
            self.prepare()

    def test_missing_cleanup_parameter_is_not_silently_accepted(self):
        folder = release.discover(self.source)['NB_PiSignage_Deploy']
        file = folder / 'notebook-content.py'
        import re
        file.write_text(re.sub(r'(?m)^CLEANUP_ENABLED\s*=.*\n', '', file.read_text()))
        with self.assertRaisesRegex(ValueError, 'Expected one top-level parameter assignment'):
            self.prepare()

    def test_schedule_files_are_neither_staged_nor_hashed(self):
        folder = release.discover(self.source)['PL_TV_Display_Export_Parameterized']
        (folder / '.schedules').write_text('{"enabled":true,"time":"07:00"}')
        report = self.prepare()
        self.assertEqual(list(self.stage.rglob('.schedules')), [])
        self.assertFalse(any(k.endswith('/.schedules') for k in report['sourceFiles']))

    def test_warehouse_models_and_unrelated_notebooks_do_not_match_template(self):
        self.prepare()
        parameter = Parameter(self.stage, ['Notebook', 'DataPipeline'], 'prod')
        workspace = SimpleNamespace(repository_directory=self.stage, environment='prod', environment_parameter=parameter.environment_parameter)
        for name, kind in [('DW_Gold', 'Warehouse'), ('sm_OTD', 'SemanticModel'), ('OtherNotebook', 'Notebook')]:
            text = 'ENVIRONMENT = "test"\n# 6b0aa155-8df2-4c63-b7f5-4480e7126d9b\n'
            f = self.stage / ('sentinel-' + name + '.py')
            f.write_text(text)
            actual = FabricWorkspace._replace_parameters(workspace, SimpleNamespace(contents=text, file_path=f), SimpleNamespace(name=name, type=kind))
            self.assertEqual(actual, text)

    def test_two_pass_mapping_is_idempotent(self):
        self.prepare()
        first = self.contents()
        second_stage = self.base / 'second'
        release.prepare(self.stage, second_stage, HERE / 'tv-display.parameters.yml')
        second = {name: (folder / release.ITEMS[name][1]).read_text() for name, folder in release.discover(second_stage).items()}
        self.assertEqual(first, second)

    def test_changed_source_cannot_reuse_dev_acceptance(self):
        report = self.prepare()
        evidence = {'allSixPngsVerified': True, 'freshnessPassed': True, 'devScheduleOff': True,
                    'devPipelineRunId': 'e3049830-1606-48ef-96de-9b6190ad42fb', 'sourceFiles': copy.deepcopy(report['sourceFiles'])}
        path = self.base / 'acceptance.json'
        path.write_text(json.dumps(evidence))
        release.verify_acceptance(path, report)
        evidence['sourceFiles'][next(iter(evidence['sourceFiles']))] = 'changed'
        path.write_text(json.dumps(evidence))
        with self.assertRaisesRegex(ValueError, 'Source changed after dev acceptance'):
            release.verify_acceptance(path, report)

    def test_existing_staging_directory_is_never_overwritten(self):
        self.stage.mkdir()
        marker = self.stage / 'keep.txt'
        marker.write_text('keep')
        with self.assertRaisesRegex(ValueError, 'new staging directory'):
            self.prepare()
        self.assertEqual(marker.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
