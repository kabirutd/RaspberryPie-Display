"""Run in a NEW dev setup notebook, with the configuration variables below set first.

Creates a separately named delivery notebook. Optionally appends a disabled delivery
activity to the tracked export pipeline. Never stores the piSignage password.
"""
import base64
import importlib.util
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import notebookutils
import requests

WORKSPACE_ID = globals().get('WORKSPACE_ID', '')
LAKEHOUSE_ID = globals().get('LAKEHOUSE_ID', '')
SOURCE_COMMIT = globals().get('SOURCE_COMMIT', '')
DELIVERY_CONFIG_JSON = globals().get('DELIVERY_CONFIG_JSON', '')
CREDENTIAL_CONNECTION_ID = globals().get('CREDENTIAL_CONNECTION_ID', '')
WIRE_DISABLED_PIPELINE_ACTIVITY = globals().get('WIRE_DISABLED_PIPELINE_ACTIVITY', False)
DELIVERY_NOTEBOOK_NAME = 'NB_TV_Display_PiSignage_Delivery'


def deploy_delivery():
    if not re.fullmatch(r'[a-f0-9]{40}', SOURCE_COMMIT):
        raise ValueError('Pin SOURCE_COMMIT to the reviewed full Git commit hash')
    for value in (WORKSPACE_ID, LAKEHOUSE_ID):
        if not re.fullmatch(r'[a-f0-9-]{36}', value):
            raise ValueError('Supply the dev workspace and Lakehouse GUIDs')
    config = json.loads(DELIVERY_CONFIG_JSON)
    if config.get('environment') != 'test' or any('password' in key.lower() for key in config):
        raise ValueError('Use the nonsecret test configuration only')
    root = f'abfss://{WORKSPACE_ID}@onelake.dfs.fabric.microsoft.com/{LAKEHOUSE_ID}/Files/TV-Display'
    record_path = root + '/config/pisignage-deployment.test.json'
    old = json.loads(notebookutils.fs.head(record_path, 65536)) if notebookutils.fs.exists(record_path) else {}
    source = f'https://raw.githubusercontent.com/kabirutd/RaspberryPie-Display/{SOURCE_COMMIT}/fabric/'

    def fetch(name):
        response = requests.get(source + name, timeout=60, allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError(f'Pinned source download failed: {name}, HTTP {response.status_code}')
        return response.text

    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        for name in ('build_delivery_bundle.py', 'export_engine.py', 'pisignage_delivery.py'):
            (folder / name).write_text(fetch(name), encoding='utf-8')
        spec = importlib.util.spec_from_file_location('reviewed_delivery_builder', folder / 'build_delivery_bundle.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        params = {**builder.DEFAULTS, 'source_workspace_id': WORKSPACE_ID,
                  'source_lakehouse_id': LAKEHOUSE_ID, 'delivery_config_json': '',
                  'delivery_mode': 'source_only', 'credential_connection_id': CREDENTIAL_CONNECTION_ID}
        notebook_content = builder.notebook(params)
        notebookutils.fs.mkdirs(root + '/config')
        notebookutils.fs.put(root + '/config/pisignage.test.json', json.dumps(config, indent=2), True)

        # Only update the delivery notebook previously tracked by this bootstrap.
        existing = notebookutils.notebook.list(workspaceId=WORKSPACE_ID)
        matches = [item for item in existing if item.displayName == DELIVERY_NOTEBOOK_NAME]
        if matches:
            if len(matches) != 1 or matches[0].id != old.get('notebookId'):
                raise RuntimeError('An untracked delivery notebook already exists; inspect it before updating')
            notebookutils.notebook.updateDefinition(DELIVERY_NOTEBOOK_NAME, notebook_content, workspaceId=WORKSPACE_ID)
            notebook_id = matches[0].id
        else:
            created = notebookutils.notebook.create(DELIVERY_NOTEBOOK_NAME,
                description='Direct piSignage integration: source validation and read-only API dry runs',
                content=notebook_content, workspaceId=WORKSPACE_ID)
            notebook_id = created.id
        record = {**old, 'sourceCommit': SOURCE_COMMIT, 'notebookId': notebook_id,
                  'mode': 'source_only', 'pipelineWired': bool(old.get('pipelineWired'))}
        notebookutils.fs.put(record_path, json.dumps(record, indent=2), True)

        if WIRE_DISABLED_PIPELINE_ACTIVITY:
            export_record = json.loads(notebookutils.fs.head(root + '/config/deployment.test.json', 65536))
            pipeline_id = export_record['pipelineId']
            if old.get('pipelineId') and pipeline_id != old['pipelineId']:
                raise RuntimeError('Tracked export pipeline ID changed')
            api_root = f'https://api.fabric.microsoft.com/v1/workspaces/{WORKSPACE_ID}'

            def api(method, url, body=None):
                if urlsplit(url).hostname != 'api.fabric.microsoft.com' or not url.startswith('https://'):
                    raise ValueError('Unexpected Fabric API URL')
                response = requests.request(method, url, json=body, timeout=90, allow_redirects=False,
                    headers={'Authorization': 'Bearer ' + notebookutils.credentials.getToken('pbi')})
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f'Fabric request failed: HTTP {response.status_code}')
                return response

            response = api('POST', api_root + f'/dataPipelines/{pipeline_id}/getDefinition')
            if response.status_code == 202:
                operation_url = response.headers['Location']
                for _ in range(60):
                    operation = api('GET', operation_url).json()
                    if operation.get('status') == 'Succeeded':
                        response = api('GET', operation_url.rstrip('/') + '/result')
                        break
                    if operation.get('status') in ('Failed', 'Cancelled'):
                        raise RuntimeError('Pipeline definition retrieval failed')
                    time.sleep(2)
                else:
                    raise RuntimeError('Pipeline definition retrieval timed out')
            parts = response.json()['definition']['parts']
            part = next(p for p in parts if p['path'] == 'pipeline-content.json')
            content = json.loads(base64.b64decode(part['payload']))
            # Save a private pre-change recovery copy before touching the definition.
            if not old.get('pipelineWired'):
                notebookutils.fs.put(root + '/config/pipeline-before-pisignage.test.json', json.dumps(content), False)
            params['delivery_mode'] = 'disabled'
            extended = builder.extend_pipeline(content, notebook_id, WORKSPACE_ID, params)
            part['payload'] = base64.b64encode(json.dumps(extended).encode()).decode()
            response = api('POST', api_root + f'/dataPipelines/{pipeline_id}/updateDefinition', {'definition': {'parts': parts}})
            if response.status_code == 202:
                operation_url = response.headers['Location']
                for _ in range(60):
                    status = api('GET', operation_url).json().get('status')
                    if status == 'Succeeded': break
                    if status in ('Failed', 'Cancelled'): raise RuntimeError('Pipeline update failed')
                    time.sleep(2)
                else: raise RuntimeError('Pipeline update timed out; inspect the tracked pipeline')
            record.update(pipelineId=pipeline_id, pipelineWired=True, pipelineDeliveryMode='disabled')
            notebookutils.fs.put(record_path, json.dumps(record, indent=2), True)
        print(json.dumps(record, indent=2))
        print('Run the separate delivery notebook in source_only mode first. No piSignage writes are enabled.')


deploy_delivery()
