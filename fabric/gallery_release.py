"""Explicit daily gallery mappings. No network, credentials, or TV pipeline edits."""
import copy
import json


STORAGE = {
    'dev': dict(workspaceId='6b0aa155-8df2-4c63-b7f5-4480e7126d9b',
                lakehouseId='8c4f1204-7d92-4e8c-a705-7283a4be4bb5',
                filesPath='Files/TV-Display/gallery-automation-dev'),
    'prod': dict(workspaceId='1c4fa557-f851-45a5-9cb1-9265902af95a',
                 lakehouseId='0aa31311-c887-4f14-9a9a-dbc1b2830c16',
                 filesPath='Files/TV-Display/gallery-automation-prod'),
}


def operations_lw_tx_profile(pipeline, *, environment):
    """Activate the reviewed audience profile without changing targets or timers."""
    from snapshot_profiles import OPERATIONS_LW_TX, profile_path
    if environment not in STORAGE:
        raise ValueError('Explicit snapshot environment required')
    result = copy.deepcopy(pipeline)
    parameters = result['properties']['parameters']
    expected = STORAGE[environment]
    for key, value in [('ENVIRONMENT', environment), ('OUTPUT_WORKSPACE_ID', expected['workspaceId']),
                       ('OUTPUT_LAKEHOUSE_ID', expected['lakehouseId']),
                       ('OUTPUT_FILES_PATH', expected['filesPath'])]:
        if parameters[key]['defaultValue'] != value:
            raise ValueError('Snapshot storage mapping mismatch: ' + key)
    parameters['SNAPSHOT_PROFILE_PATH'] = dict(type='String', defaultValue=profile_path(environment))
    parameters['GALLERY_TITLE']['defaultValue'] = OPERATIONS_LW_TX['displayStem']
    generate = result['properties']['activities'][0]
    if generate['name'] != 'Prepare_Or_Stage_Gallery':
        raise ValueError('Unexpected gallery generation activity')
    generate['typeProperties']['parameters']['SNAPSHOT_PROFILE_PATH'] = dict(type='string',
        value=dict(type='Expression', value='@pipeline().parameters.SNAPSHOT_PROFILE_PATH'))
    return result


def daily_profile(tested, *, environment, notebook_id, cleanup_notebook_id=None, carousel_folder_path=None):
    """Use the existing private SharePoint pilot destinations intentionally.

    Separate daily profile has no email activity or mail-credential reference.
    Only completed same-Central-day exports qualify for automatic selection.
    """
    if environment not in STORAGE:
        raise ValueError('Explicit dev/prod environment required')
    result = copy.deepcopy(tested)
    actions = result['properties']['activities']
    expected = ['Prepare_Or_Stage_Gallery'] + [f'Upload_Carousel_Image_{n}' for n in range(1, 7)]
    expected += ['Upload_Lossless_HTML_Archive', 'Upload_Lossless_HTML_Latest', 'Optional_Gallery_Email']
    dynamic = ['Prepare_Or_Stage_Gallery', 'Upload_Carousel_Images', 'Upload_Lossless_HTML_Archive', 'Upload_Lossless_HTML_Latest']
    with_cleanup = dynamic + ['Read_Carousel_Inventory','Plan_Carousel_Cleanup','Backup_Retired_Carousel_Images',
        'Verify_Carousel_Backups','Remove_Verified_Retired_Images','Read_Carousel_Inventory_After','Commit_Carousel_Cleanup']
    names = [a['name'] for a in actions]
    contract_names = [n for n in names if n != 'Upload_Lossless_HTML_Legacy_Latest']
    if contract_names != expected and contract_names not in (dynamic, dynamic + ['Optional_Gallery_Email'], with_cleanup, with_cleanup + ['Optional_Gallery_Email']):
        raise ValueError('Unexpected tested gallery activity contract')
    if actions[-1]['name'] == 'Optional_Gallery_Email':
        result['properties']['activities'] = actions[:-1]
    defaults = result['properties']['parameters']
    defaults.setdefault('GALLERY_TITLE', dict(type='String', defaultValue='Power BI Report Snapshots — Operations'))
    if 'Plan_Carousel_Cleanup' in names:
        if not carousel_folder_path:
            raise ValueError('Explicit carousel folder mapping required for cleanup')
        defaults['CAROUSEL_FOLDER_PATH']['defaultValue'] = carousel_folder_path
        if environment == 'prod':
            defaults['SHAREPOINT_HTML_FILENAME']['defaultValue'] = 'power-bi-gallery-latest.html'
    destination = STORAGE[environment]
    values = dict(ENVIRONMENT=environment, SOURCE_ENVIRONMENT='prod',
        SOURCE_WORKSPACE_ID=STORAGE['prod']['workspaceId'],
        SOURCE_LAKEHOUSE_ID=STORAGE['prod']['lakehouseId'],
        SOURCE_FILES_PATH='Files/TV-Display',
        OUTPUT_WORKSPACE_ID=destination['workspaceId'],
        OUTPUT_LAKEHOUSE_ID=destination['lakehouseId'], OUTPUT_FILES_PATH=destination['filesPath'],
        BATCH_ID='', RESOLVE_LATEST_BATCH=True, SOURCE_WAIT_SECONDS=600, SOURCE_POLL_SECONDS=30,
        DRY_RUN=True, WRITE_OUTPUT=True, AUTH_MODE='disabled',
        EMAIL_PREPARE_PREVIEW=False, EMAIL_SENDING_ENABLED=False,
        EMAIL_CONFIG_JSON='{}', EMAIL_CONFIG_FILES_PATH='', RETURN_EMAIL_PAYLOAD=False,
        SEND_EMAIL_TEST=False, ALLOW_WARNING_BATCH=True,
        TARGET_CONFIG_JSON=json.dumps(dict(environment=environment, approvedStorage=STORAGE)))
    for key, value in values.items():
        defaults.setdefault(key, dict(type='Bool' if type(value) is bool
                                     else 'Int' if type(value) is int else 'String'))['defaultValue'] = value
    generate = result['properties']['activities'][0]
    generate['typeProperties'].update(workspaceId=destination['workspaceId'], notebookId=notebook_id)
    generate['typeProperties'].setdefault('parameters', {})['GALLERY_TITLE'] = dict(type='string',
        value=dict(type='Expression', value='@pipeline().parameters.GALLERY_TITLE'))
    for action in walk_activities(result['properties']['activities']):
        if action['type'] == 'TridentNotebook' and action['name'] != generate['name']:
            if not cleanup_notebook_id:
                raise ValueError('Explicit cleanup notebook mapping required')
            action['typeProperties'].update(workspaceId=destination['workspaceId'], notebookId=cleanup_notebook_id)
    for action in copy_activities(result['properties']['activities']):
        for side in ('source', 'sink'):
            settings = action['typeProperties'].get(side, {}).get('datasetSettings', {}).get('connectionSettings', {}).get('properties')
            if settings:
                settings['typeProperties'].update(workspaceId=destination['workspaceId'], artifactId=destination['lakehouseId'])
                settings.pop('externalReferences', None)
    result['properties']['description'] = (
        'Daily gallery publication only. Completed TV batch read-only; manifest-driven carousel PNGs and '
        'dated/latest lossless HTML to the existing private SharePoint pilot. No email or TV mutation.')
    validate_daily_profile(result, environment=environment, notebook_id=notebook_id, cleanup_notebook_id=cleanup_notebook_id)
    return result


def validate_daily_profile(pipeline, *, environment, notebook_id, cleanup_notebook_id=None):
    destination = STORAGE[environment]
    props = pipeline['properties']
    defaults = {k: v.get('defaultValue') for k, v in props['parameters'].items()}
    for key, expected in [('ENVIRONMENT', environment), ('OUTPUT_WORKSPACE_ID', destination['workspaceId']),
                          ('OUTPUT_LAKEHOUSE_ID', destination['lakehouseId']), ('OUTPUT_FILES_PATH', destination['filesPath'])]:
        if defaults[key] != expected:
            raise ValueError('Gallery mapping mismatch: ' + key)
    if defaults['BATCH_ID'] or defaults['EMAIL_SENDING_ENABLED'] or defaults['SEND_EMAIL_TEST']:
        raise ValueError('Daily profile must resolve latest without sending email')
    actions = props['activities']
    contract_actions = [a for a in actions if a['name'] != 'Upload_Lossless_HTML_Legacy_Latest']
    if len(contract_actions) != len(actions):
        from gallery_latest_pipeline import with_latest_compatibility
        with_latest_compatibility(pipeline)  # Validate its exact Copy and success boundary.
    if [a['type'] for a in contract_actions] not in (['TridentNotebook'] + ['Copy'] * 8, ['TridentNotebook', 'ForEach', 'Copy', 'Copy'], ['TridentNotebook', 'ForEach', 'Copy', 'Copy','GetMetadata','TridentNotebook','ForEach','TridentNotebook','ForEach','GetMetadata','TridentNotebook']):
        raise ValueError('Unexpected daily publication activity contract')
    if actions[0]['typeProperties']['workspaceId'] != destination['workspaceId'] or actions[0]['typeProperties']['notebookId'] != notebook_id:
        raise ValueError('Notebook activity mapping mismatch')
    for action in walk_activities(actions):
        if action['type'] == 'TridentNotebook' and action['name'] != actions[0]['name']:
            if (not cleanup_notebook_id or action['typeProperties']['workspaceId'] != destination['workspaceId']
                    or action['typeProperties']['notebookId'] != cleanup_notebook_id):
                raise ValueError('Cleanup notebook mapping mismatch')
    for action in copy_activities(actions):
        for side in ('source', 'sink'):
            settings = action['typeProperties'].get(side, {}).get('datasetSettings', {}).get('connectionSettings', {}).get('properties')
            if settings:
                storage = settings['typeProperties']
                if storage['workspaceId'] != destination['workspaceId'] or storage['artifactId'] != destination['lakehouseId']:
                    raise ValueError('Copy storage mapping mismatch')
    return True


def copy_activities(actions):
    for action in walk_activities(actions):
        if action['type'] == 'Copy':
            yield action


def walk_activities(actions):
    for action in actions:
        yield action
        for key in ('activities', 'ifTrueActivities', 'ifFalseActivities'):
            yield from walk_activities(action.get('typeProperties', {}).get(key, []))


def daily_email_profile(tested, *, environment, notebook_id, cleanup_notebook_id,
                        carousel_folder_path, sender_notebook_id, secret_activity,
                        email_enabled=False):
    """Map the tested publication and sender using an explicit credential activity.

    Publishing a new production credential path requires separate approval.
    Generic candidates stay no-send. Recipient addresses live only in OneLake.
    """
    from gallery_delivery_pipeline import with_delivery
    if type(email_enabled) is not bool or not sender_notebook_id:
        raise ValueError('Explicit sender mapping and Boolean email control required')
    base = daily_profile(tested, environment=environment, notebook_id=notebook_id,
        cleanup_notebook_id=cleanup_notebook_id, carousel_folder_path=carousel_folder_path)
    result = with_delivery(base, workspace_id=STORAGE[environment]['workspaceId'],
        sender_notebook_id=sender_notebook_id, secret_activity=secret_activity,
        send_parameter='SEND_GALLERY_EMAIL')
    result['properties']['parameters']['SEND_GALLERY_EMAIL']['defaultValue'] = email_enabled
    result['properties']['description'] = ('Daily gallery publication, protected cleanup, and optional '
        'recipient-JSON email with batch-specific SharePoint links and HTML attachment. No TV mutation.')
    validate_daily_email_profile(result, environment=environment, notebook_id=notebook_id,
        cleanup_notebook_id=cleanup_notebook_id, sender_notebook_id=sender_notebook_id,
        secret_activity=secret_activity)
    return result


def validate_daily_email_profile(pipeline, *, environment, notebook_id,
                               cleanup_notebook_id, sender_notebook_id, secret_activity):
    from gallery_delivery_pipeline import with_delivery
    base = copy.deepcopy(pipeline)
    email = base['properties']['activities'].pop()
    if email['name'] != 'Optional_Gallery_Email':
        raise ValueError('Daily email must be the final activity')
    validate_daily_profile(base, environment=environment, notebook_id=notebook_id,
        cleanup_notebook_id=cleanup_notebook_id)
    expected = with_delivery(base, workspace_id=STORAGE[environment]['workspaceId'],
        sender_notebook_id=sender_notebook_id, secret_activity=secret_activity,
        send_parameter='SEND_GALLERY_EMAIL')['properties']['activities'][-1]
    if email != expected:
        raise ValueError('Email sender, exact-batch dependency, credential mapping, or masking mismatch')
    control = pipeline['properties']['parameters']['SEND_GALLERY_EMAIL']
    if control['type'] != 'Bool' or type(control['defaultValue']) is not bool:
        raise ValueError('Daily email control must be Boolean')
    return True
