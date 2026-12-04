"""Build a separate delivery notebook and add its activity to an existing pipeline.

No cloud calls or credentials. Source notebook/export activity remain unchanged.
"""
import copy
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    'delivery_mode': 'dry_run', 'delivery_environment': 'test',
    'source_workspace_id': '', 'source_lakehouse_id': '',
    'source_files_path': 'Files/TV-Display', 'source_batch_id': '',
    'delivery_config_path': 'Files/TV-Display/config/pisignage.test.json',
    'delivery_config_json': '',
    'credential_mode': 'fabric_connection', 'credential_connection_id': '',
    'max_source_age_hours': '36',
}

RUNTIME = '''import json, tempfile
from pathlib import Path
import notebookutils

if delivery_mode == 'disabled':
    notebookutils.notebook.exit(json.dumps({'status': 'Disabled', 'piSignageMutationsPerformed': False}))
if delivery_mode not in {'dry_run', 'source_only', 'live'}:
    raise ValueError('delivery_mode must be disabled, source_only, dry_run, or live')

# Reuse the export engine's GUID/path validation and OneLake access conventions.
source_root = lake_path(source_workspace_id, source_lakehouse_id, source_files_path)
source_storage = OneLakeStore(notebookutils.fs, source_root)
class SourceReader:
    def read_json(self, relative):
        return source_storage.read_json(source_root + '/' + relative)
    def read_bytes(self, relative):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'image.png'
            if notebookutils.fs.cp(source_root + '/' + relative, target.as_uri(), False) is False:
                raise DeliveryError('Could not read source PNG')
            if target.stat().st_size > 50 * 1024 * 1024:
                raise DeliveryError('Source PNG exceeds 50 MiB')
            return target.read_bytes()

manifest, images = read_batch(SourceReader(), source_batch_id,
    environment=delivery_environment, max_age_hours=float(max_source_age_hours))
if delivery_mode == 'source_only':
    result = {'status': 'SourceVerified', 'runId': manifest['runId'], 'imageCount': len(images),
              'hashesVerified': True, 'piSignageMutationsPerformed': False}
else:
    config_uri = lake_path(source_workspace_id, source_lakehouse_id, delivery_config_path)
    config = json.loads(delivery_config_json) if delivery_config_json else source_storage.read_json(config_uri)
    if config.get('environment') != delivery_environment:
        raise DeliveryError('Delivery configuration environment mismatch')
    if credential_mode == 'fabric_connection':
        if not credential_connection_id:
            raise DeliveryError('Bind a notebook-enabled Basic connection and supply its connection ID')
        connection_value = notebookutils.connections.getCredential(credential_connection_id)
        credential = connection_value['credential']
        credential = json.loads(credential) if isinstance(credential, str) else credential
        fields = {item['name'].lower(): item['value'] for item in credential['credentialData']}
        if fields.get('username') != config['username'] or not fields.get('password'):
            raise DeliveryError('Connection does not contain the expected Basic username/password')
        password_provider = lambda: fields['password']
    elif credential_mode == 'interactive':
        import getpass
        # This mode is for a manual test only, never an unattended schedule.
        password_provider = lambda: getpass.getpass('piSignage API password: ')
    else:
        raise DeliveryError('Use fabric_connection or interactive credentials; no plaintext parameter')
    client = PiSignageClient(config['base_url'], config['username'], password_provider,
                            dry_run=delivery_mode != 'live')
    if delivery_mode == 'live':
        raise DeliveryError('Live activation is held pending pilot upload/response and durable lock validation')
    result = deliver(client, config, manifest, images)
    result['status'] = 'DryRunReady' if result['readyForLive'] else 'DryRunNeedsReview'
    result['sourceHashesVerified'] = True
    # No credentials, API token, or raw account configuration are printed or saved.
    print(json.dumps(result, indent=2))
    notebookutils.fs.mkdirs(source_root + '/delivery/dry-runs')
    source_storage.put_json('delivery/dry-runs/' + manifest['runId'] + '.json', result)
print(json.dumps({k: result[k] for k in result if k != 'uploads'}, indent=2))
notebookutils.notebook.exit(json.dumps({k: result[k] for k in result if k != 'uploads'}))
'''


def notebook(parameters=None):
    params = {**DEFAULTS, **(parameters or {})}
    def code(text, tags=None):
        return {'cell_type': 'code', 'execution_count': None, 'outputs': [],
                'metadata': {'tags': tags or [], 'microsoft': {'language': 'python'}},
                'source': text.splitlines(keepends=True)}
    return {'nbformat': 4, 'nbformat_minor': 5,
            'metadata': {'kernelspec': {'name': 'synapse_pyspark', 'display_name': 'Synapse PySpark'},
                         'language_info': {'name': 'python'}},
            'cells': [
                {'cell_type': 'markdown', 'metadata': {}, 'source': [
                    '# Direct Fabric to piSignage delivery\n',
                    'Dry-run default: verifies PNGs, authenticates, and reads piSignage configuration.\n',
                    'It does not upload, alter playlists, deploy, or delete piSignage files.\n',
                    'Source-only mode needs no API credentials. Bind an approved notebook-enabled\n',
                    'Fabric Basic connection for API dry runs; its password stays out of this notebook.\n',
                    'Live activation is intentionally held until the pilot write contract and lock are validated.\n']},
                code('\n'.join(f'{name} = {value!r}' for name, value in params.items()) + '\n', ['parameters']),
                code((HERE / 'export_engine.py').read_text(encoding='utf-8')),
                code((HERE / 'pisignage_delivery.py').read_text(encoding='utf-8')),
                code(RUNTIME)]}


def extend_pipeline(content, notebook_id, workspace_id, parameters=None):
    """Append one tracked delivery activity. Export parameters and schedule are preserved."""
    result = copy.deepcopy(content)
    properties = result['properties']
    activities = properties['activities']
    if any(a['name'] == 'Deliver_Images_To_PiSignage' for a in activities):
        raise ValueError('Delivery activity already exists; review instead of duplicating it')
    exports = [a for a in activities if a['name'] == 'Export_Report_Images_To_OneLake']
    if len(exports) != 1:
        raise ValueError('Expected the existing export notebook activity')
    params = {**DEFAULTS, **(parameters or {})}
    for key, value in params.items():
        if key in properties.get('parameters', {}):
            raise ValueError('Delivery parameter collides with an existing pipeline parameter')
        properties.setdefault('parameters', {})[key] = {'type': 'String', 'defaultValue': value}
    mapping = {key: {'value': {'value': f'@string(pipeline().parameters.{key})', 'type': 'Expression'},
                     'type': 'string'} for key in params}
    mapping['source_batch_id']['value']['value'] = (
        "@if(equals(pipeline().parameters.mode,'export'),"
        "string(json(activity('Export_Report_Images_To_OneLake').output.result.exitValue).runId),'')")
    mapping['delivery_mode']['value']['value'] = (
        "@if(equals(pipeline().parameters.mode,'export'),"
        "string(pipeline().parameters.delivery_mode),'disabled')")
    activities.append({'name': 'Deliver_Images_To_PiSignage', 'type': 'TridentNotebook',
        'dependsOn': [{'activity': exports[0]['name'], 'dependencyConditions': ['Succeeded']}],
        'policy': {'timeout': '0.01:00:00', 'retry': 0, 'retryIntervalInSeconds': 60,
                   'secureInput': True, 'secureOutput': True},
        'typeProperties': {'notebookId': notebook_id, 'workspaceId': workspace_id, 'parameters': mapping}})
    properties['concurrency'] = 1
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parameters', type=Path)
    parser.add_argument('--out', type=Path, default=HERE / 'NB_TV_Display_PiSignage_Delivery.ipynb')
    args = parser.parse_args()
    params = json.loads(args.parameters.read_text()) if args.parameters else None
    args.out.write_text(json.dumps(notebook(params), indent=2) + '\n', encoding='utf-8')
    print('Generated delivery notebook; no cloud changes performed.')
