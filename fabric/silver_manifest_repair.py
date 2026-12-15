"""Extend a frozen Silver manifest without editing runtime, metadata, or SQL objects.

All inputs come from separately reviewed live snapshots. This module performs no
I/O and does not execute notebook code or SQL.
"""
import ast
import copy
import hashlib
import json
import re
from uuid import UUID


def manifest_assignment(source):
    tree = ast.parse(source)
    matches = [node for node in tree.body if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == 'MANIFEST' for t in node.targets)]
    if len(matches) != 1:
        raise ValueError('Expected one top-level MANIFEST assignment')
    node = matches[0]
    call = node.value
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name) and call.func.value.id == 'json'
            and call.func.attr == 'loads' and len(call.args) == 1 and not call.keywords
            and node.col_offset == 0):
        raise ValueError('Expected a literal json.loads manifest')
    manifest = json.loads(ast.literal_eval(call.args[0]))
    return tree, node, manifest


def rebuild_manifest(source, *, environment, workspace_id, active_children,
                     live_child_ids, reviewed_additions):
    """Add missing active children using reviewed definitions and exact live IDs."""
    if environment not in ('dev', 'tst', 'test', 'prod'):
        raise ValueError('Explicit environment required')
    workspace_id = str(UUID(workspace_id))
    tree, assignment, original = manifest_assignment(source)
    if (original.get('environment'), original.get('workspace_id')) != (environment, workspace_id):
        raise ValueError('Manifest environment mapping mismatch')
    active = set(active_children)
    if not active or any(not re.fullmatch(r'NB_Dynamics_[A-Za-z0-9_]+', n) for n in active):
        raise ValueError('Invalid active child inventory')
    if not active <= live_child_ids.keys():
        raise ValueError('Active children lack live notebook IDs')
    result = copy.deepcopy(original)
    rows = result['views']
    for field in ('child', 'target', 'child_id'):
        if len({r[field] for r in rows}) != len(rows):
            raise ValueError('Duplicate existing manifest identity')
    known = {r['child'] for r in rows}
    additions = {r['child']: r for r in reviewed_additions}
    if len(additions) != len(reviewed_additions):
        raise ValueError('Duplicate reviewed addition')
    missing = sorted(active - known)
    if not set(missing) <= additions.keys():
        raise ValueError('Active children lack reviewed definitions')
    for child in missing:
        row = copy.deepcopy(additions[child])
        if (not re.fullmatch(r'Dynamics\.[A-Za-z0-9_]+', row['target'])
                or not row['sql'].startswith('CREATE OR REPLACE MATERIALIZED LAKE VIEW ' + row['target'] + ' AS')
                or not re.fullmatch(r'[a-f0-9]{64}', row['definition_hash'])
                or not row.get('select_sql')):
            raise ValueError('Invalid reviewed Silver definition')
        row['child_id'] = str(UUID(live_child_ids[child]))
        rows.append(row)
    for row in rows:
        if row['child'] in active and row['child_id'] != live_child_ids.get(row['child']):
            raise ValueError('Existing child ID differs from live environment')
    for field in ('child', 'target', 'child_id'):
        if len({r[field] for r in rows}) != len(rows):
            raise ValueError('Rebuilt manifest identity collision')
    lines = source.splitlines(keepends=True)
    replacement = 'MANIFEST = json.loads(' + repr(json.dumps(result, ensure_ascii=False)) + ')\n'
    changed = ''.join(lines[:assignment.lineno - 1]) + replacement + ''.join(lines[assignment.end_lineno:])
    new_tree, new_assignment, _ = manifest_assignment(changed)
    def without_assignment(parsed, excluded):
        return ast.dump(ast.Module(body=[n for n in parsed.body if n is not excluded], type_ignores=[]))
    if without_assignment(tree, assignment) != without_assignment(new_tree, new_assignment):
        raise ValueError('Runtime or parameters changed')
    if result['views'][:len(original['views'])] != original['views']:
        raise ValueError('An existing business definition changed')
    return changed, dict(addedChildren=missing, beforeCount=len(original['views']),
                         afterCount=len(rows), runtimePreserved=True,
                         sha256=hashlib.sha256(changed.encode()).hexdigest())
