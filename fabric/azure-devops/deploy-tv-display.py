"""TV-only Azure DevOps release. Offline validation is the default; no SQL/unpublish.

Requires fabric-cicd==1.5.0. Copies exactly three tracked Fabric items into a new
staging directory, applies the real library's mappings, then checks the result.
Only --publish obtains a token or calls Fabric. It requires dev acceptance hashes.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

from fabric_cicd import FabricWorkspace, publish_all_items
from fabric_cicd._parameter._parameter import Parameter

WORKSPACE = '1c4fa557-f851-45a5-9cb1-9265902af95a'
LAKEHOUSE = '0aa31311-c887-4f14-9a9a-dbc1b2830c16'
GROUP = '6b108c9bb4cc75c23e40f11a'
ITEMS = {
    'NB_TV_Display_Export_Parameterized': ('Notebook', 'notebook-content.py'),
    'NB_PiSignage_Deploy': ('Notebook', 'notebook-content.py'),
    'PL_TV_Display_Export_Parameterized': ('DataPipeline', 'pipeline-content.json'),
}
FORBIDDEN = ['6b0aa155-8df2-4c63-b7f5-4480e7126d9b',
             '8c4f1204-7d92-4e8c-a705-7283a4be4bb5',
             '34b58128-3c4b-4f1a-b65a-4cbc70ece4fb',
             'd67295e1-86d2-46a5-9ecc-36d642b8aeea',
             'fc44e02b-c742-4f36-8382-42173975365d',
             'd5bfa2b7-6a26-49dd-9a72-eb7f05242200']


def require(condition, message):
    if not condition:
        raise ValueError(message)


def constants(source):
    values = {}
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name):
            try:
                values[statement.targets[0].id] = ast.literal_eval(statement.value)
            except (ValueError, TypeError, SyntaxError):
                pass
    return values


def discover(root):
    found = {}
    for meta in root.rglob('.platform'):
        if '.git' in meta.parts:
            continue
        data = json.loads(meta.read_text(encoding='utf-8-sig')).get('metadata', {})
        name = data.get('displayName')
        if name in ITEMS:
            require(name not in found, 'Duplicate TV item: ' + name)
            require(data.get('type') == ITEMS[name][0], 'Unexpected TV item type')
            require((meta.parent / ITEMS[name][1]).is_file(), 'Missing Git-format content for ' + name)
            found[name] = meta.parent
    require(set(found) == set(ITEMS), 'Commit the three accepted dev TV items to this repository first; missing: ' + ', '.join(set(ITEMS) - set(found)))
    return found


def validate_mapped(contents):
    deploy = constants(contents['NB_PiSignage_Deploy'])
    export = constants(contents['NB_TV_Display_Export_Parameterized'])
    pipeline = json.loads(contents['PL_TV_Display_Export_Parameterized'])
    defaults = {k: v.get('defaultValue') for k, v in pipeline['properties']['parameters'].items()}
    expected = {
        'ENVIRONMENT': 'prod', 'SOURCE_WORKSPACE_ID': WORKSPACE, 'SOURCE_LAKEHOUSE_ID': LAKEHOUSE,
        'SOURCE_FILES_PATH': 'Files/TV-Display', 'REPORT_CONFIG_PATH': 'Files/TV-Display/config/reports.prod.json',
        'CREDENTIAL_CONNECTION_ID': 'c10e164d-c6e9-4717-a53a-bc352a153f89',
        'PLAYLIST_NAME': 'PowerBI-Reports-Operations', 'GROUP_NAME': 'PowerBI-Reports', 'GROUP_ID': GROUP,
        'EXPECTED_PLAYER_NAMES_JSON': '["VinsonPi02"]', 'DEPLOY_GROUP': True,
        'STATE_FILES_PATH': 'Files/TV-Display', 'CLEANUP_KEEP_BATCHES': 2, 'CLEANUP_MAX_DELETE_FILES': 50,
        'DRY_RUN': True, 'CLEANUP_ENABLED': False,
    }
    require(all(type(deploy.get(k)) is type(v) and deploy.get(k) == v for k, v in expected.items()), 'Production notebook mapping mismatch')
    require(set(json.loads(deploy['ALLOWED_PLAYLIST_GROUP_IDS_JSON'])) == {GROUP, '654404811040905562af46f1'}, 'Unexpected shared playlist consumers')
    require('cleanup_after_delivery' in contents['NB_PiSignage_Deploy'], 'Accepted cleanup implementation is missing')
    require(export.get('environment') == 'prod' and export.get('config_lakehouse_id') == LAKEHOUSE and export.get('output_lakehouse_id') == LAKEHOUSE, 'Export notebook storage mapping mismatch')
    for key in ['freshness_required', 'freshness_retry_enabled']:
        require(export.get(key) == defaults.get(key) == 'true', 'Freshness protection must remain enabled')
    require(export.get('freshness_timezone') == defaults.get('freshness_timezone') == 'America/Chicago', 'Business date must use Central time')
    require(export.get('freshness_retry_cutoff') == defaults.get('freshness_retry_cutoff') == '09:00', 'Retry cutoff mismatch')
    for key in ['pisignage_enabled', 'pisignage_deploy_group', 'pisignage_cleanup_enabled']:
        require(defaults.get(key) is True, key + ' must be Boolean true')
    require(defaults.get('pisignage_dry_run') is False, 'Pipeline delivery must be live')
    require(defaults.get('pisignage_players_json') == '["VinsonPi02"]', 'Player roster must be JSON text')
    require(type(defaults.get('pisignage_cleanup_keep_batches')) is int and defaults['pisignage_cleanup_keep_batches'] == 2, 'Retain two accepted batches')
    require(type(defaults.get('pisignage_cleanup_max_delete_files')) is int and defaults['pisignage_cleanup_max_delete_files'] == 50, 'Cleanup limit mismatch')
    require(defaults.get('pisignage_state_files_path') == 'Files/TV-Display', 'Cleanup state must use stable storage')
    require(defaults.get('pisignage_group_id') == GROUP and defaults.get('pisignage_group') == 'PowerBI-Reports' and defaults.get('pisignage_playlist') == expected['PLAYLIST_NAME'], 'Pipeline target mapping mismatch')
    require(set(json.loads(defaults['pisignage_allowed_group_ids_json'])) == {GROUP, '654404811040905562af46f1'}, 'Pipeline shared-consumer mismatch')
    activities = {a['name']: a for a in pipeline['properties']['activities']}
    delivery = activities['NB_PiSignage_Deploy']
    roster = delivery['typeProperties']['parameters']['EXPECTED_PLAYER_NAMES_JSON']
    require(roster == {'value': {'value': '@string(pipeline().parameters.pisignage_players_json)', 'type': 'Expression'}, 'type': 'string'}, 'Explicit roster string conversion is required')
    require(delivery['dependsOn'] == [{'activity': 'Export_Report_Images_To_OneLake', 'dependencyConditions': ['Succeeded']}], 'Delivery must follow successful export')
    for name, notebook_id in [('Export_Report_Images_To_OneLake', 'fff32e19-3620-476a-abed-ab5b18ae23d5'), ('NB_PiSignage_Deploy', '85b9b15e-91f5-4db4-99d8-17b8fb454718')]:
        tp = activities[name]['typeProperties']
        require(tp.get('workspaceId') == WORKSPACE and tp.get('notebookId') == notebook_id, 'Unmapped notebook activity')
    for activity in activities.values():
        if activity['type'] == 'InvokePipeline':
            tp = activity['typeProperties']
            require(tp.get('workspaceId') == WORKSPACE and tp.get('pipelineId') == '9a57e519-2041-4ff4-88d6-2f83b05e8ee7', 'Unmapped email pipeline')
            require(activity.get('externalReferences', {}).get('connection') == 'ba38fb9a-e254-451e-85e3-a55e869f46af', 'Unexpected existing mail connection')
    payload = '\n'.join(contents.values())
    require(not any(value in payload for value in FORBIDDEN), 'Unintended dev reference in mapped source')
    return defaults


def prepare(repository, staging, template):
    repository, staging = Path(repository).resolve(), Path(staging).resolve()
    require(not staging.exists(), 'Use a new staging directory; no overwrite or recursive deletion is allowed')
    require(not staging.is_relative_to(repository), 'Staging must be outside the source checkout')
    source_items = discover(repository)
    staging.mkdir(parents=True)
    source_hashes = {}
    for name, folder in source_items.items():
        for f in folder.rglob('*'):
            require(not f.is_symlink(), 'Symlink in TV source')
            if f.is_file() and f.name != '.schedules':
                source_hashes[f.relative_to(repository).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
        shutil.copytree(folder, staging / folder.relative_to(repository), ignore=shutil.ignore_patterns('.schedules', '.git'))
    (staging / '.deploy').mkdir(exist_ok=True)
    shutil.copyfile(template, staging / '.deploy/tv-display.parameters.yml')
    (staging / 'parameter.yml').write_text('extend:\n  - .deploy/tv-display.parameters.yml\n', encoding='utf-8')
    parameter = Parameter(staging, ['Notebook', 'DataPipeline'], 'prod')
    require(parameter._validate_parameter_file(), 'fabric-cicd rejected TV mappings')
    offline = SimpleNamespace(repository_directory=staging, environment='prod', environment_parameter=parameter.environment_parameter)
    mapped = {}
    for name, folder in source_items.items():
        content = staging / folder.relative_to(repository) / ITEMS[name][1]
        file_obj = SimpleNamespace(contents=content.read_text(encoding='utf-8-sig'), file_path=content)
        item_obj = SimpleNamespace(name=name, type=ITEMS[name][0])
        for rule in parameter.environment_parameter.get('find_replace', []):
            if rule.get('is_regex') == 'true' and rule.get('item_name') == name:
                require(len(list(re.finditer(rule['find_value'], file_obj.contents))) == 1,
                        'Expected one top-level parameter assignment: ' + rule['find_value'])
        mapped[name] = FabricWorkspace._replace_parameters(offline, file_obj, item_obj)
        content.write_text(mapped[name], encoding='utf-8')
    defaults = validate_mapped(mapped)
    report = {'status': 'Validated', 'library': 'fabric-cicd==1.5.0', 'items': sorted(ITEMS),
              'sourceFiles': source_hashes, 'targetWorkspace': WORKSPACE, 'warehouseAndModelsExcluded': True,
              'scheduleFilesExcluded': True, 'cleanupKeepBatches': defaults['pisignage_cleanup_keep_batches']}
    (staging / 'tv-validation.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


def verify_acceptance(path, report):
    evidence = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    for key in ['allSixPngsVerified', 'freshnessPassed', 'devScheduleOff']:
        require(evidence.get(key) is True, 'Missing verified dev acceptance: ' + key)
    require(bool(re.fullmatch(r'[0-9a-fA-F-]{36}', evidence.get('devPipelineRunId', ''))), 'Missing dev pipeline run ID')
    require(evidence.get('sourceFiles') == report['sourceFiles'], 'Source changed after dev acceptance; test and freeze it again')


class ReleaseAPI:
    def __init__(self, credential):
        import requests
        self.session = requests.Session()
        self.session.headers['Authorization'] = 'Bearer ' + credential.get_token('https://api.fabric.microsoft.com/.default').token
        self.base = 'https://api.fabric.microsoft.com/v1/workspaces/' + WORKSPACE

    def get(self, path):
        response = self.session.get(self.base + path, timeout=90)
        require(response.status_code == 200, 'Fabric read failed: HTTP ' + str(response.status_code))
        return response.json()

    def definition(self, item_id, notebook=False):
        response = self.session.post(self.base + '/items/' + item_id + '/getDefinition',
                                     params={'format': 'ipynb'} if notebook else None, timeout=90)
        if response.status_code == 202:
            location = response.headers.get('Location', '')
            require(location.startswith('https://api.fabric.microsoft.com/v1/operations/'), 'Unexpected operation location')
            for _ in range(180):
                time.sleep(5)
                poll = self.session.get(location, timeout=90)
                require(poll.status_code == 200, 'Definition polling failed')
                status = poll.json().get('status')
                if status == 'Succeeded':
                    response = self.session.get(location.rstrip('/') + '/result', timeout=90)
                    break
                require(status not in {'Failed', 'Cancelled'}, 'Definition operation failed')
            else:
                raise TimeoutError('Definition backup timed out')
        require(response.status_code == 200, 'Definition read failed: HTTP ' + str(response.status_code))
        return response.json()['definition']


def publish_checked(staging, credential):
    import base64
    ids = {'NB_TV_Display_Export_Parameterized': 'fff32e19-3620-476a-abed-ab5b18ae23d5',
           'NB_PiSignage_Deploy': '85b9b15e-91f5-4db4-99d8-17b8fb454718',
           'PL_TV_Display_Export_Parameterized': '5025ce26-eabd-40b2-a168-8d98bd8b38b6'}
    api = ReleaseAPI(credential)
    backup = Path(staging) / 'release-backup'
    backup.mkdir()
    schedule_path = '/items/' + ids['PL_TV_Display_Export_Parameterized'] + '/jobs/Pipeline/schedules'
    schedules = api.get(schedule_path)
    require(len(schedules.get('value', [])) == 1, 'Review production schedule inventory before publishing')
    schedule = schedules['value'][0]
    require(schedule.get('enabled') is True and schedule['configuration'].get('times') == ['08:00']
            and schedule['configuration'].get('localTimeZoneId') == 'Central Standard Time', 'Preserve the approved 8 AM Central schedule')
    (backup / 'schedules.before.json').write_text(json.dumps(schedules), encoding='utf-8')
    for name, item_id in ids.items():
        item = api.get('/items/' + item_id)
        require(item.get('displayName') == name and item.get('type') == ITEMS[name][0], 'Existing production item mapping mismatch')
        definition = api.definition(item_id, notebook=ITEMS[name][0] == 'Notebook')
        (backup / (name + '.before.json')).write_text(json.dumps(definition), encoding='utf-8')
    workspace = FabricWorkspace(workspace_id=WORKSPACE, environment='prod', repository_directory=str(staging),
                                item_type_in_scope=['Notebook', 'DataPipeline'], token_credential=credential)
    publish_all_items(workspace)
    mapped = {}
    for name, item_id in ids.items():
        definition = api.definition(item_id, notebook=ITEMS[name][0] == 'Notebook')
        (backup / (name + '.after.json')).write_text(json.dumps(definition), encoding='utf-8')
        part = next(p for p in definition['parts'] if p['path'] == ('notebook-content.ipynb' if ITEMS[name][0] == 'Notebook' else 'pipeline-content.json'))
        text = base64.b64decode(part['payload']).decode('utf-8-sig')
        if ITEMS[name][0] == 'Notebook':
            text = '\n'.join(''.join(c['source']) for c in json.loads(text)['cells'] if c['cell_type'] == 'code')
        mapped[name] = text
    validate_mapped(mapped)
    require(api.get(schedule_path) == schedules, 'Production schedule changed; review the private backup')
    (backup / 'readback.json').write_text(json.dumps({'mappedReadbackPassed': True, 'scheduleUnchanged': True}), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repository', required=True)
    parser.add_argument('--staging', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-only', action='store_true')
    mode.add_argument('--publish', action='store_true')
    parser.add_argument('--acceptance-file')
    args = parser.parse_args()
    report = prepare(args.repository, args.staging, Path(__file__).with_name('tv-display.parameters.yml'))
    if args.publish:
        require(bool(args.acceptance_file), 'Publish requires a private dev acceptance file')
        verify_acceptance(args.acceptance_file, report)
        from azure.identity import ClientSecretCredential
        credential = ClientSecretCredential(os.environ['AZTENANTID'], os.environ['AZCLIENTID'], os.environ['AZSPSECRET'])
        publish_checked(args.staging, credential)
        # No unpublish, warehouse lookup, SQL, lakehouse/model/report publish, or schedule upload.
        report['status'] = 'PublishedAwaitingProductionAcceptance'
    print(json.dumps(report))


if __name__ == '__main__':
    main()
