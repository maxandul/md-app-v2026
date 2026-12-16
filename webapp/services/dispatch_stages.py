"""Reviewed dispatch stages select obligations, rather than whole reporting lines."""
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from . import part_delivery as delivery, part_responsibilities as parts
from .outlook_lock import serialized_goal_delivery, check_goal_workflow
from .word_dispatch import source_snapshot, source_fingerprint
from .word_packages import create_word_package


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def inventory(db, cycle_id, obligation_ids=(), *, held=None, on_error=None):
    """The required parts of a cycle, each with the output covering it (``covered``) or None.

    ``held``: the outputs holding the parts (``part_delivery.outputs``), read here when
    not given. ``on_error``: called with the row and the error for a part that cannot be
    resolved (e.g. its manager is missing in the master data); the part is left out.
    Without it the error is raised, as before.
    """
    if not db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle_id,)).fetchone():
        raise ValueError('Durchlauf nicht gefunden.')
    # Regular packages and individually prepared outputs (corrections) reserve the part; confirmed
    # returns never get a fresh blank form through a bulk selection. An output only for an earlier
    # manager does not cover the part for the manager responsible today (``part_delivery``).
    if held is None:
        held = delivery.outputs(db, cycle_id=cycle_id)
    result=[]
    ids=sorted(set(int(i) for i in obligation_ids))
    where=(' AND o.id IN ('+','.join('?' for _ in ids)+')') if ids else ''
    for row in db.execute('''SELECT dc.case_id,o.document_kind,o.id AS obligation_id,dc.employee_pn FROM dialog_cases dc
            JOIN dialog_events de ON de.legacy_case_id=dc.case_id
            JOIN document_obligations o ON o.dialog_event_id=de.id
            WHERE dc.cycle_id=? AND dc.active=1 AND o.document_kind IN ('review','outlook')'''+where+' ORDER BY dc.case_id,o.id', (cycle_id,*ids)):
        try:
            part=parts.resolve(db,row['case_id'],row['document_kind'])
        except ValueError as exc:
            if on_error is None:
                raise
            on_error(dict(row),exc)
            continue
        if not part['required'] or part['event_status'] in ('cancelled','no_md'):
            continue
        kind='probation' if part['kind']=='review' and part['event_type']=='probation_review' else part['kind']
        item=dict(part, document_kind=kind)
        item['covered']=delivery.covering(held.get((part['case_id'],part['kind']),[]),part['manager_pn'],part['obligation_status'])
        result.append(item)
    return result


def plan(db, cycle_id, *, org_units=(), manager_pns=(), exclude_managers=(), template_paths, obligation_ids=()):
    org_units=sorted(set(u.strip() for u in org_units if u.strip()))
    manager_pns=sorted(set(manager_pns));exclude_managers=sorted(set(exclude_managers))
    obligation_ids=sorted(set(int(i) for i in obligation_ids))
    if not org_units and not manager_pns and not obligation_ids:
        raise ValueError('Bitte mindestens einen Bereich oder eine Führungskraft auswählen.')
    groups={};excluded=[]
    for p in inventory(db,cycle_id,obligation_ids):
        unit=p['form_org_unit']
        matches=any(unit==u or unit.startswith(u+' ') or unit.startswith(u+'/') for u in org_units)
        if not (p['obligation_id'] in obligation_ids if obligation_ids else matches or p['manager_pn'] in manager_pns) or p['manager_pn'] in exclude_managers:
            continue
        if p['covered']:
            excluded.append(p);continue
        group=groups.setdefault(p['manager_pn'],dict(manager_pn=p['manager_pn'],manager_name=p['manager_name'],recipient_email=p['recipient_email'],parts=[],selected_parts={}))
        group['parts'].append(p)
        group['selected_parts'].setdefault(p['case_id'],[]).append(p['document_kind'])
    for group in groups.values():
        if not group['recipient_email']:
            raise ValueError(f"E-Mail-Adresse für {group['manager_name']} fehlt.")
        group['snapshot']=source_snapshot(db,cycle_id=cycle_id,manager_pn=group['manager_pn'],template_paths=template_paths,selected_parts=group['selected_parts'])
        check_goal_workflow(db,list(group['selected_parts']),documents=[dict(case_id=p['case_id'],kind=p['document_kind']) for p in group['parts']])
    value=dict(cycle_id=cycle_id,org_units=org_units,manager_pns=manager_pns,exclude_managers=exclude_managers,groups=list(groups.values()),excluded=excluded)
    if obligation_ids:value['obligation_ids']=obligation_ids
    value['fingerprint']=digest(value)
    return value


def write_packages(db, value, output_dir):
    """Write a checked plan inside the caller's transaction; do not commit."""
    directory=Path(output_dir)/('WORD-BATCH-'+uuid.uuid4().hex)
    try:
        if not value['groups']:
            raise ValueError('Alle ausgewählten Unterlagen sind bereits vorbereitet, eingegangen oder versendet.')
        directory.mkdir(parents=True)
        stage_key=uuid.uuid4().hex
        packages=[]
        for group in value['groups']:
            packages.append(write_package(db,cycle_id=value['cycle_id'],group=group,template_paths=value['template_paths'],
                                          directory=directory,stage_key=stage_key,probation_request=value.get('probation_request'))[0])
        batch=directory/'MD_Word_Sammelausgabe.zip'
        with ZipFile(batch,'w',ZIP_DEFLATED) as archive:
            for row in db.execute(f"SELECT stored_path FROM word_dispatch_packages WHERE id IN ({','.join('?' for _ in packages)})",packages):
                path=Path(row['stored_path']);archive.write(path,path.name)
        return batch,packages
    except Exception:
        shutil.rmtree(directory,ignore_errors=True);raise


def write_package(db, *, cycle_id, group, template_paths, directory, stage_key, probation_request=None, extra=None):
    """Write and register the package of one checked group inside the caller's transaction.

    ``group`` holds ``manager_pn``, ``selected_parts`` and the ``snapshot`` it was checked
    with. Returns the package id and the manifest. Raises ValueError when the basis changed
    while the package was made. ``extra``: further manifest entries (e.g. the dispatch run).
    """
    pn=group['manager_pn'];selection=group['selected_parts']
    path,manifest=create_word_package(db,cycle_id=cycle_id,manager_pn=pn,template_paths=template_paths,output_dir=directory,selected_parts=selection)
    manifest.update(stage_key=stage_key,selected_parts=selection,source_snapshot=group['snapshot'])
    if probation_request:manifest['probation_request']=probation_request
    if extra:manifest.update(extra)
    fingerprint=source_fingerprint(db,cycle_id=cycle_id,manager_pn=pn,template_paths=template_paths,selected_parts=selection)
    if fingerprint!=digest(group['snapshot']):
        raise ValueError('Die Grundlagen haben sich während der Erzeugung geändert. Bitte erneut prüfen.')
    cursor=db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,source_fingerprint,manifest_json,created_at)
        VALUES (?,?,?,?,?,?,?,?)''',(manifest['export_id'],cycle_id,pn,str(path),manifest['sha256'],fingerprint,json.dumps(manifest,ensure_ascii=False),manifest['created_at']))
    (path.parent/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    return cursor.lastrowid,manifest


@serialized_goal_delivery
def prepare(db, cycle_id, *, expected, org_units=(), manager_pns=(), exclude_managers=(), template_paths, output_dir):
    batch=None
    try:
        db.execute('BEGIN IMMEDIATE')
        value=plan(db,cycle_id,org_units=org_units,manager_pns=manager_pns,exclude_managers=exclude_managers,template_paths=template_paths)
        if value['fingerprint']!=expected:
            raise ValueError('Die Auswahl oder der Versandstand hat sich geändert. Bitte die Vorschau erneut prüfen.')
        batch,packages=write_packages(db,{**value,'template_paths':template_paths},output_dir)
        db.commit()
        return batch,packages
    except Exception:
        db.rollback()
        if batch:shutil.rmtree(batch.parent,ignore_errors=True)
        raise
