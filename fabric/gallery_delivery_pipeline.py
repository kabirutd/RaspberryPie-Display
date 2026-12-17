"""Construct a gallery email candidate; publishing credential references is separate."""
import copy


def with_delivery(published, *, workspace_id, sender_notebook_id, secret_activity,
                  send_parameter='SEND_EMAIL_TEST'):
    result = copy.deepcopy(published)
    actions = result['properties']['activities']
    if actions[-1]['name'] == 'Optional_Gallery_Email':
        actions.pop()
    if send_parameter not in ('SEND_EMAIL_TEST', 'SEND_GALLERY_EMAIL'):
        raise ValueError('Unknown gallery email control')
    after = actions[-1]['name']
    if after not in ('Upload_Lossless_HTML_Latest', 'Upload_Lossless_HTML_Legacy_Latest', 'Commit_Carousel_Cleanup') or not any(a['name'] in ('Upload_Carousel_Images', 'Upload_Carousel_Image_1') for a in actions):
        raise ValueError('Email must follow the complete gallery publication flow')
    key = copy.deepcopy(secret_activity)
    if key.get('name') != 'GetSendGridKey' or key.get('type') != 'WebActivity':
        raise ValueError('Supply the reviewed existing mail credential activity')
    key['dependsOn'] = []
    key['policy'].update(secureInput=True, secureOutput=True, retry=0)
    expr = lambda value: dict(type='Expression', value=value)

    def sender(name, enabled):
        parameters = dict(
            ENVIRONMENT=dict(type='string', value=expr('@pipeline().parameters.ENVIRONMENT')),
            WORKSPACE_ID=dict(type='string', value=expr('@pipeline().parameters.OUTPUT_WORKSPACE_ID')),
            LAKEHOUSE_ID=dict(type='string', value=expr('@pipeline().parameters.OUTPUT_LAKEHOUSE_ID')),
            BATCH_ID=dict(type='string', value=expr("@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).batchId")),
            HTML_SHA256=dict(type='string', value=expr("@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).htmlSha256")),
            PUBLICATION_CONFIRMED=dict(type='bool', value=True),
            SEND_ENABLED=dict(type='bool', value=enabled),
            SENDGRID_API_KEY=dict(type='string', value=expr("@activity('GetSendGridKey').output.value") if enabled else ''))
        return dict(name=name, type='TridentNotebook',
            dependsOn=[dict(activity='GetSendGridKey', dependencyConditions=['Succeeded'])] if enabled else [],
            policy=dict(timeout='0.00:15:00', retry=0, secureInput=True, secureOutput=True),
            typeProperties=dict(workspaceId=workspace_id, notebookId=sender_notebook_id, parameters=parameters))

    actions.append(dict(name='Optional_Gallery_Email', type='IfCondition',
        dependsOn=[dict(activity=after, dependencyConditions=['Succeeded'])],
        typeProperties=dict(expression=expr('@pipeline().parameters.'+send_parameter),
            ifTrueActivities=[key, sender('Send_Gallery_Email', True)],
            ifFalseActivities=[sender('Validate_Gallery_Email_NoSend', False)])))
    result['properties']['parameters'][send_parameter] = dict(type='Bool', defaultValue=False)
    return result
