"""Generate a dev-only sender notebook. Publishing and credentials are separate."""
import json
from pathlib import Path

HERE = Path(__file__).parent
from build_gallery_delivery_sender import RUNTIME


def notebook():
    def cell(source, metadata=None):
        return dict(cell_type='code',metadata=metadata or {},execution_count=None,
                    outputs=[],source=source.splitlines(keepends=True))
    parameters="ENVIRONMENT = 'dev'\nPUBLICATION_CONFIRMED = False\nWORKSPACE_ID = ''\nLAKEHOUSE_ID = ''\nBATCH_ID = ''\nHTML_SHA256 = ''\nSEND_ENABLED = False\nSENDGRID_API_KEY = ''\n"
    modules='import sys,types\n'
    for name in ['gallery_attachment','gallery_sendgrid','gallery_mail_sender','gallery_delivery_email']:
        source=(HERE/(name+'.py')).read_text(encoding='utf-8')
        modules+=f'module=types.ModuleType({name!r})\nsys.modules[{name!r}]=module\nexec(compile({source!r},{name+".py"!r},"exec"),module.__dict__)\n'
    return dict(nbformat=4,nbformat_minor=5,metadata=dict(
        kernelspec=dict(display_name='Synapse PySpark',language='python',name='synapse_pyspark'),
        language_info=dict(name='python')),cells=[
        dict(cell_type='markdown',metadata={},source=['# Isolated dev gallery mail sender\n',
            'Reads exact OneLake bytes; defaults to no-send. No TV pipeline references.\n']),
        cell(parameters,{'tags':['parameters']}),cell(modules),cell(RUNTIME)])


if __name__ == '__main__':
    (HERE/'NB_Gallery_Email_Dev.ipynb').write_text(json.dumps(notebook(),indent=2)+'\n',encoding='utf-8')
