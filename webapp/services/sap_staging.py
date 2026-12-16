"""Reviewed SAP observations; applying master data never decides MD obligations."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
from numbers import Number
from pathlib import Path
import sqlite3

from . import cycle_follow, sap_import as legacy, sap_rules
from .outlook_lock import serialized_goal_delivery

logger=logging.getLogger(__name__)


PERSON_FIELDS=('first_name','last_name','email','salutation')
EMPLOYMENT_FIELDS=('assignment_number','position','org_unit','employment_degree','entry_date','exit_date','probation_end','active')
PREVIEW_COLUMNS = (
    ('ID_NO_ZERO',), ('Rufname',), ('Nachname',), ('lange ID/Nummer',),
    ('Dir. Vorgesetzter (PN)',), ('Ans.', 'Ans', 'Anstellung'),
    ('Anredeschlüssel', 'Anredeschluessel', 'Anrede'),
    ('OE Bez.',), ('Plans. Bez.',),
    ('BG', 'BsGrd', 'Beschäftigungsgrad', 'Beschaeftigungsgrad'),
    ('Eintritt',), ('Austritt',), ('Ende Probezeit',),
    ('Beginn Bewilligung', 'Beginn'), ('Ende Bewilligung', 'Ende'),
    ('Bewilligung',), ('Bewilligung für',),
)
IDENTITY_COLUMNS = ('ID_NO_ZERO', 'Ans.')
PERSON_COLUMNS = {'Rufname':'first_name', 'Nachname':'last_name',
                  'lange ID/Nummer':'email', 'Anredeschlüssel':'salutation'}
EMPLOYMENT_COLUMNS = {'OE Bez.':'org_unit', 'Plans. Bez.':'position', 'BG':'employment_degree',
                      'Eintritt':'entry_date', 'Austritt':'exit_date', 'Ende Probezeit':'probation_end',
                      'Dir. Vorgesetzter (PN)':'managers'}
PERMISSION_COLUMNS = ('Beginn Bewilligung', 'Ende Bewilligung', 'Bewilligung', 'Bewilligung für')


def preview_frame(path):
    frame = legacy.pd.read_excel(path, dtype=object)
    frame.columns = [str(c).strip() for c in frame.columns]
    frame = legacy._canonicalize_sap_columns(frame)
    missing=[]
    for names in PREVIEW_COLUMNS:
        found=legacy._column(frame,*names)
        if found:frame[names[0]]=frame[found]
        else:missing.append(names[0])
    required=[name for name in missing if name in IDENTITY_COLUMNS]
    if required:
        raise ValueError('Für die eindeutige Zuordnung fehlen Pflichtspalten: ' + ', '.join(required) +
                         '. Bitte einen vollständigen SAP-Export hochladen. Es wurden keine Stammdaten übernommen.')
    frame.attrs['missing_columns']=missing
    return frame


def preserve_missing(before, after, missing):
    """Absent columns carry no update intent; present empty cells still do."""
    if not before or not after:return after
    if 'BG' in missing:after['active']=before['active']
    for column,field in PERSON_COLUMNS.items():
        if column in missing:after['person'][field]=before['person'][field]
    old={e['assignment_number']:e for e in before['employments']}
    for employment in after['employments']:
        prior=old.get(employment['assignment_number'])
        if not prior:continue
        if 'BG' in missing:employment['active']=prior['active']
        for column,field in EMPLOYMENT_COLUMNS.items():
            if column in missing:employment[field]=prior[field]
        # Permission rows have no stable SAP ID for matching partial records.
        # Preserve the complete prior set rather than guessing a row mapping.
        if set(missing).intersection(PERMISSION_COLUMNS):employment['permissions']=prior['permissions']
    return after


def check_periods(value, issues):
    for e in value.get('employments',[]):
        if e['entry_date'] and e['exit_date'] and e['entry_date']>e['exit_date']:
            if not any(i['text']=='Austritt liegt vor Eintritt.' for i in issues):
                issues.append({'blocking':True,'text':'Austritt liegt vor Eintritt.','rows':[]})


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_sap_batches'").fetchone())


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def encode(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def snapshot(db,pn):
    person=db.execute('SELECT * FROM employees WHERE pn=?',(pn,)).fetchone()
    if not person:return {}
    result={'person':{k:person[k] for k in PERSON_FIELDS},'active':person['active'],'employments':[]}
    for row in db.execute('SELECT * FROM employment_assignments WHERE person_number=? ORDER BY assignment_number',(pn,)):
        item={k:row[k] for k in EMPLOYMENT_FIELDS}
        item['managers']=[r[0] for r in db.execute('''SELECT manager_pn FROM reporting_lines
            WHERE sap_import_id=? AND employee_pn=? AND employment_assignment=? ORDER BY manager_pn''',(row['last_import_id'],pn,row['assignment_number']))]
        item['permissions']=[dict(r) for r in db.execute('''SELECT valid_from,valid_to,permission,permission_for,source_fingerprint
            FROM secondary_activity_permissions WHERE employment_id=? AND last_import_id=? ORDER BY source_fingerprint''',(row['id'],row['last_import_id']))]
        result['employments'].append(item)
    return result


def parse(path, frame=None):
    """Reuse the established parser in an isolated in-memory database only."""
    if frame is None:frame=preview_frame(path)
    missing=frame.attrs.get('missing_columns',[])
    source=frame.copy()
    for column in missing:source[column]=None
    memory=sqlite3.connect(':memory:');memory.row_factory=sqlite3.Row
    try:
        memory.executescript(Path(__file__).parents[1].joinpath('schema.sql').read_text(encoding='utf-8'))
        result=legacy.import_sap_workbook(memory,path,original_filename=path.name,stored_filename=path.name,source_frame=source)
        people={r[0]:snapshot(memory,r[0]) for r in memory.execute('SELECT pn FROM employees')}
        issues={}
        for row in memory.execute("SELECT * FROM sap_import_issues WHERE severity IN ('warning','blocking')"):
            label={'conflicting_duplicate':'Widersprüchliche Angaben derselben Anstellung','missing_manager':'Direkte Führungskraft fehlt','missing_person_number':'Personalnummer fehlt'}.get(row['issue_type'],row['issue_type'])
            issues.setdefault(row['person_number'],[]).append({'blocking':row['severity']=='blocking','text':label,'rows':json.loads(row['row_numbers_json'])})
        # The old parser tolerates malformed dates and multiple managers. The
        # preview must make these ambiguities explicit before any live update.
        assignment=legacy._column(frame,'Ans.','Ans','Anstellung')
        for pn,rows in frame.groupby('ID_NO_ZERO',sort=False):
            pn=legacy.clean(pn)
            if pn not in people:continue
            errors=[]
            for col in ('Rufname','Nachname','lange ID/Nummer'):
                if col not in frame:continue
                if len({legacy.clean(v) for v in rows[col]})>1:errors.append('Widersprüchliche Personenangabe: '+col)
            if not assignment or any(not legacy.clean(v) for v in rows[assignment]):errors.append('Anstellungsnummer fehlt; bitte im Export klären.')
            for col in ('Eintritt','Austritt','Ende Probezeit'):
                # Unformatted Excel serial numbers are ambiguous. Timestamp
                # treats numbers as epoch offsets, not Excel calendar dates.
                if col in rows and any(legacy.clean(v) and (isinstance(v,Number) or not legacy.iso_date(v) or not '1900'<=legacy.iso_date(v)[:4]<='2100') for v in rows[col]):errors.append('Ungültiges Datum: '+col)
            if assignment:
                for _,same_assignment in rows.groupby(assignment,dropna=False):
                    for col in ('OE Bez.','Plans. Bez.'):
                        if col in same_assignment and len({legacy.clean(v) for v in same_assignment[col]})>1:errors.append('Widersprüchliche Anstellungsangabe: '+col)
            for employment in people[pn]['employments']:
                if len(employment['managers'])>1:errors.append('Mehrere direkte Führungskräfte für dieselbe Anstellung.')
                if employment['entry_date'] and employment['exit_date'] and employment['entry_date']>employment['exit_date']:errors.append('Austritt liegt vor Eintritt.')
            issues.setdefault(pn,[]).extend({'blocking':True,'text':e,'rows':[]} for e in errors)
        return people,issues,{'rows':result.row_count,'people':result.employee_count,'lines':result.reporting_line_count,
            'warnings':result.warnings,'bg_zero':result.ignored_bg_zero_count,'duplicates':result.exact_duplicate_count,
            'missing_columns':missing,'column_policy':2}
    finally:memory.close()


def stage(db,path,*,original_filename,user_id=None):
    path=Path(path);digest=legacy.file_sha256(path)
    frame=preview_frame(path)
    missing=frame.attrs['missing_columns']
    previous=db.execute('SELECT * FROM hr_sap_batches WHERE sha256=?',(digest,)).fetchone()
    if previous:
        original=Path(previous['stored_path'])
        if not original.is_file() or legacy.file_sha256(original)!=digest:
            # Exact bytes restore the source reference; preserve the previous
            # path in the audit and never remove a differing old file.
            with db:
                db.execute('UPDATE hr_sap_batches SET stored_path=? WHERE id=?',(str(path.resolve()),previous['id']))
                db.execute('''INSERT INTO audit_log(user_id,action,object_type,object_id,details_json,created_at)
                    VALUES (?,'sap_original_restored','sap_preview',?,?,?)''',(user_id,str(previous['id']),encode({'previous_path':previous['stored_path'],'restored_path':str(path.resolve()),'sha256':digest}),stamp()))
        if not missing or json.loads(previous['summary_json']).get('column_policy')==2:return previous['id']
        if not db.execute("SELECT 1 FROM hr_sap_changes WHERE batch_id=? AND data_status='pending' AND superseded_by IS NULL LIMIT 1",(previous['id'],)).fetchone():
            return previous['id']
    incoming,issues,summary=parse(path,frame)
    if legacy.file_sha256(path)!=digest:raise ValueError('Die Quelldatei hat sich während der Prüfung geändert. Bitte erneut hochladen.')
    content_sha=hashlib.sha256(encode({'people':incoming,'missing_columns':missing,'column_policy':2,'issues':{pn:[{k:i[k] for k in ('blocking','text')} for i in values] for pn,values in issues.items()}}).encode()).hexdigest()
    summary['content_sha256']=content_sha
    db.execute('BEGIN IMMEDIATE')
    try:
        equivalent=db.execute("SELECT * FROM hr_sap_batches WHERE json_extract(summary_json,'$.content_sha256')=?",(content_sha,)).fetchone()
        if equivalent and json.loads(equivalent['summary_json']).get('column_policy')==2 and Path(equivalent['stored_path']).is_file() and legacy.file_sha256(Path(equivalent['stored_path']))==equivalent['sha256']:
            db.rollback();return equivalent['id']
        current={r[0]:snapshot(db,r[0]) for r in db.execute('SELECT pn FROM employees')}
        base=db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
        summary.update(previous_people=len(current),missing_people=len(set(current)-set(incoming)),unassigned_issues=issues.get('',[]))
        now=stamp()
        if previous:
            batch=previous['id']
            # Preserve the historical batch counts; only pending proposals are refreshed.
            original_summary=json.loads(previous['summary_json'])
            for key in ('previous_people','missing_people','unassigned_issues'):
                if key in original_summary:summary[key]=original_summary[key]
            db.execute('UPDATE hr_sap_batches SET summary_json=? WHERE id=?',(encode(summary),batch))
        else:
            batch=db.execute('INSERT INTO hr_sap_batches(sha256,original_filename,stored_path,created_at,user_id,base_import_id,summary_json) VALUES (?,?,?,?,?,?,?)',
                (digest,original_filename,str(path.resolve()),now,user_id,base,encode(summary))).lastrowid
        for pn in sorted(set(current)|set(incoming)):
            existing=db.execute('SELECT * FROM hr_sap_changes WHERE batch_id=? AND person_number=?',(batch,pn)).fetchone() if previous else None
            if previous and not existing:continue
            if existing and (existing['data_status']!='pending' or existing['superseded_by']):continue
            before=current.get(pn,{});after=preserve_missing(before,incoming.get(pn,{}),missing)
            alerts=issues.get(pn,[])
            check_periods(after,alerts)
            if not after:category='missing'
            elif any(a['blocking'] for a in alerts):category='conflict'
            elif not before:category='new'
            elif before==after:category='unchanged'
            else:category='changed'
            if before and after:
                absent={e['assignment_number'] for e in before['employments']}-{e['assignment_number'] for e in after['employments']}
                if absent:alerts.append({'blocking':False,'text':'Fehlende Anstellungen bleiben erhalten: '+', '.join(sorted(absent)),'rows':[]})
            who=(after or before)['person']
            if existing:
                change=existing['id']
                db.execute('''UPDATE hr_sap_changes SET first_name=?,last_name=?,before_json=?,after_json=?,issues_json=?,category=?,revision=revision+1 WHERE id=?''',
                    (who['first_name'],who['last_name'],encode(before),encode(after),encode(alerts),category,change))
            else:
                change=db.execute('''INSERT INTO hr_sap_changes(batch_id,person_number,first_name,last_name,before_json,after_json,issues_json,category)
                    VALUES (?,?,?,?,?,?,?,?)''',(batch,pn,who['first_name'],who['last_name'],encode(before),encode(after),encode(alerts),category)).lastrowid
            if category=='missing' and not before.get('active'):
                db.execute("UPDATE hr_sap_changes SET data_status='retained' WHERE id=?",(change,))
            # Only pending proposals are superseded. Already applied decisions
            # and open MD consequences remain until an actual newer application.
            db.execute("UPDATE hr_sap_changes SET superseded_by=? WHERE person_number=? AND id<>? AND superseded_by IS NULL AND data_status='pending'",(change,pn,change))
        db.commit();return batch
    except Exception:db.rollback();raise


APPLICABLE = "superseded_by IS NULL AND data_status='pending' AND category IN ('new','changed','unchanged')"


def change_query(batch_id=None,*,q='',state='open'):
    where=['1'];params=[]
    if batch_id is not None:where.append('batch_id=?');params.append(batch_id)
    if q:where.append("first_name||' '||last_name||' '||person_number LIKE ?");params.append('%'+q+'%')
    if state=='followup':where.extend(['superseded_by IS NULL',"data_status='applied' AND followup_status='open'"])
    elif state=='data':where.extend(['superseded_by IS NULL',"data_status='pending' AND category<>'unchanged'"])
    elif state=='open':where.extend(['superseded_by IS NULL',"((data_status='pending' AND category<>'unchanged') OR followup_status='open')"])
    elif state in ('new','changed','missing','conflict','unchanged','excluded'):where.append('category=?');params.append(state)
    return ' FROM hr_sap_changes WHERE '+' AND '.join(where),params


def eligible_changes(db,batch_id,*,q='',state='open'):
    if batch_id is None:raise ValueError('Bitte zuerst einen einzelnen SAP-Export öffnen.')
    base,params=change_query(batch_id,q=q,state=state)
    return db.execute('SELECT *'+base+' AND '+APPLICABLE+' ORDER BY last_name,first_name,id',params).fetchall()


def changes(db,batch_id=None,*,q='',state='open',page=1,page_size=25):
    base,params=change_query(batch_id,q=q,state=state)
    total=db.execute('SELECT COUNT(*)'+base,params).fetchone()[0]
    pages=max(1,(total+page_size-1)//page_size);page=max(1,min(page,pages))
    rows=[dict(r) for r in db.execute('SELECT *'+base+' ORDER BY last_name,first_name,id LIMIT ? OFFSET ?',[*params,page_size,(page-1)*page_size])]
    for row in rows:
        row['after']=json.loads(row['after_json']);row['before']=json.loads(row['before_json'])
    selectable=db.execute('SELECT COUNT(*)'+base+' AND '+APPLICABLE,params).fetchone()[0]
    return dict(rows=rows,total=total,page=page,pages=pages,selectable=selectable)


def decision(db,row,action,reason,user_id,details):
    db.execute('INSERT INTO hr_sap_decisions(change_id,action,reason,details_json,user_id,created_at) VALUES (?,?,?,?,?,?)',
        (row['id'],action,reason,encode(details),user_id,stamp()))


def impacts(db,pn):
    from .part_responsibilities import case_parts
    result=[]
    for case in db.execute('''SELECT dc.* FROM dialog_cases dc WHERE dc.employee_pn=? OR dc.manager_pn=?
        OR EXISTS(SELECT 1 FROM hr_resolved_obligations o WHERE o.case_id=dc.case_id AND o.manager_pn=?) ORDER BY dc.id''',(pn,pn,pn)):
        item=dict(case);item['parts']=case_parts(db,case['case_id'])
        item['documents']=[dict(r) for r in db.execute('SELECT id,document_kind,manager_pn,received_at,handoff_status,is_current FROM official_documents WHERE case_id=? ORDER BY id',(case['case_id'],))]
        item['outputs']=[dict(r) for r in db.execute('''SELECT id,created_at,status,recipient_email FROM word_person_corrections WHERE case_id=? ORDER BY id''',(case['case_id'],))]
        item['packages']=[dict(r) for r in db.execute('''SELECT DISTINCT p.id,p.created_at,d.status FROM word_dispatch_packages p
            JOIN json_each(p.manifest_json,'$.documents') j LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
            WHERE json_extract(j.value,'$.case_id')=? ORDER BY p.id''',(case['case_id'],))]
        result.append(item)
    return result


def context_token(db,pn):
    return hashlib.sha256(encode({'master':snapshot(db,pn),'impacts':impacts(db,pn)}).encode()).hexdigest()


def preserve_parts(db,pn,user_id):
    from .part_responsibilities import case_parts
    # Save the previous period/OE before replacing employee fields; no new HR
    # assignment is inferred. Existing explicit overrides are untouched.
    for case in db.execute('SELECT case_id FROM dialog_cases WHERE employee_pn=?',(pn,)):
        for part in case_parts(db,case['case_id']):
            if part['responsibility_revision']:continue
            db.execute('''INSERT INTO hr_part_responsibilities
                (obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,user_id,updated_at,origin)
                VALUES (?,?,?,?,?,?,1,?,?,?,'preserved')''',(part['obligation_id'],part['manager_pn'],part['form_org_source'],part['form_org_unit'],
                part['period_start'],part['period_end'],'Bestehende Teilgrundlage vor SAP-Übernahme gesichert; keine neue Fachentscheidung',user_id,stamp()))


def write_person(db,pn,value,import_id,now):
    who=value['person'];active=value.get('active',1)
    db.execute('''INSERT INTO persons VALUES (?,?,?,?,?,?,?) ON CONFLICT(person_number) DO UPDATE SET
        first_name=excluded.first_name,last_name=excluded.last_name,email=excluded.email,active=excluded.active,last_import_id=excluded.last_import_id,updated_at=excluded.updated_at''',
        (pn,who['first_name'],who['last_name'],who['email'],active,import_id,now))
    old=db.execute('SELECT employment_assignment FROM employees WHERE pn=?',(pn,)).fetchone()
    primary=next((e for e in value['employments'] if old and e['assignment_number']==old[0]),value['employments'][0])
    fields={'pn':pn,**who,**{k:primary[k] for k in ('position','org_unit','employment_degree','entry_date','exit_date','probation_end')},
            'employment_assignment':primary['assignment_number'],'secondary_employment':'\n'.join(p['permission_for'] for p in primary['permissions']),
            'active':active,'last_import_id':import_id,'updated_at':now}
    keys=list(fields)
    db.execute('INSERT INTO employees('+','.join(keys)+') VALUES ('+','.join('?' for _ in keys)+') ON CONFLICT(pn) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in keys if k!='pn'),list(fields.values()))
    for item in value['employments']:
        data={'person_number':pn,**{k:item[k] for k in EMPLOYMENT_FIELDS},'last_import_id':import_id,'updated_at':now};keys=list(data)
        eid=db.execute('INSERT INTO employment_assignments('+','.join(keys)+') VALUES ('+','.join('?' for _ in keys)+') ON CONFLICT(person_number,assignment_number) DO UPDATE SET '+','.join(k+'=excluded.'+k for k in keys if k not in ('person_number','assignment_number'))+' RETURNING id',list(data.values())).fetchone()[0]
        for permission in item['permissions']:
            db.execute('''INSERT INTO secondary_activity_permissions(employment_id,valid_from,valid_to,permission,permission_for,source_fingerprint,last_import_id)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(employment_id,source_fingerprint) DO UPDATE SET last_import_id=excluded.last_import_id''',
                (eid,*[permission[k] for k in ('valid_from','valid_to','permission','permission_for','source_fingerprint')],import_id))
        for manager in item['managers']:
            db.execute('INSERT INTO reporting_lines(sap_import_id,employee_pn,employment_assignment,manager_pn,org_unit,position) VALUES (?,?,?,?,?,?)',
                (import_id,pn,item['assignment_number'],manager,item['org_unit'],item['position']))
            db.execute('''INSERT INTO manager_assignments(employment_id,manager_person_number,source,sap_import_id,valid_from,valid_to,active,reason,created_at,updated_at)
                VALUES (?,?,'sap',?,'','',1,'Im SAP-Export beobachtet; Wirksamkeitszeitraum unbekannt',?,?)''',(eid,manager,import_id,now,now))


def check_source(batch,*,allow_missing_columns):
    """The stored original is intact; returns its missing columns and the batch summary."""
    source=Path(batch['stored_path'])
    if not source.is_file() or legacy.file_sha256(source)!=batch['sha256']:
        raise ValueError('Der Originalexport fehlt oder wurde verändert. Vor Übernahme die Quelle klären.')
    # Also protect previews created before the required-column check existed.
    missing=preview_frame(source).attrs['missing_columns']
    summary=json.loads(batch['summary_json'])
    if missing and summary.get('column_policy')!=2:
        raise ValueError('Diese ältere Vorschau berücksichtigt fehlende Spalten noch nicht. Bitte dieselbe Datei erneut hochladen und die aktualisierte Vorschau prüfen.')
    if missing and not allow_missing_columns:
        raise ValueError('Fehlende Spalten: '+', '.join(missing)+'. Bitte die Übernahme mit unveränderten Bestandswerten ausdrücklich bestätigen.')
    return missing,summary


def open_import(db,batch,summary,rows,*,label,note,now):
    """A new import that keeps every person not taken over on its prior observation."""
    import_id=db.execute('''INSERT INTO sap_imports(original_filename,stored_filename,sha256,imported_at,row_count,employee_count,reporting_line_count,warning_count,warnings_json)
        VALUES (?,?,?,?,?,?,0,1,?)''',(label+batch['original_filename'],batch['stored_path'],batch['sha256'],now,summary['rows'],len(rows),encode([note]))).lastrowid
    # Snapshot the complete prior observation set. Retained people still
    # appear in the effective reporting-line set for future planning.
    selected={r['person_number'] for r in rows}
    for person in db.execute('SELECT pn FROM employees').fetchall():
        old=snapshot(db,person[0])
        db.execute('INSERT INTO hr_sap_observations(sap_import_id,person_number,snapshot_json,created_at) VALUES (?,?,?,?)',(import_id,person[0],encode(old),now))
        if person[0] not in selected:
            for e in old['employments']:
                for manager in e['managers']:db.execute('INSERT INTO reporting_lines(sap_import_id,employee_pn,employment_assignment,manager_pn,org_unit,position) VALUES (?,?,?,?,?,?)',(import_id,person[0],e['assignment_number'],manager,e['org_unit'],e['position']))
    return import_id


def write_change(db,row,import_id,missing,user_id,now,*,preserve_unchanged=True,after=None,category=None):
    """Write one row into the master data; returns the prior and the written value.

    ``after`` and ``category`` replace the stored proposal where the takeover
    writes a different value than the file (``sap_rules.effective_after``).
    """
    pn=row['person_number'];before=json.loads(row['before_json'])
    value=preserve_missing(before,after if after is not None else json.loads(row['after_json']),missing)
    if before:
        known={e['assignment_number'] for e in value['employments']}
        value['employments'].extend(e for e in before['employments'] if e['assignment_number'] not in known)
        # An unchanged row changes no field a part reads; freezing its parts is then optional.
        if preserve_unchanged or (category or row['category'])!='unchanged':preserve_parts(db,pn,user_id)
    write_person(db,pn,value,import_id,now)
    db.execute('INSERT INTO hr_sap_observations(sap_import_id,person_number,snapshot_json,created_at) VALUES (?,?,?,?) ON CONFLICT(sap_import_id,person_number) DO UPDATE SET snapshot_json=excluded.snapshot_json',(import_id,pn,encode(snapshot(db,pn)),now))
    return before,value


def settle_change(db,row,import_id,followup):
    """Mark a written row as applied; an open follow-up replaces the person's earlier open one."""
    pn=row['person_number']
    db.execute("UPDATE hr_sap_changes SET data_status='applied',applied_import_id=?,followup_status=?,revision=revision+1 WHERE id=?",(import_id,followup,row['id']))
    if followup=='open':
        db.execute("UPDATE hr_sap_changes SET superseded_by=? WHERE person_number=? AND id<>? AND superseded_by IS NULL AND followup_status='open'",(row['id'],pn,row['id']))


def close_import(db,import_id):
    db.execute('UPDATE sap_imports SET employee_count=(SELECT COUNT(*) FROM employees),reporting_line_count=(SELECT COUNT(*) FROM reporting_lines WHERE sap_import_id=?) WHERE id=?',(import_id,import_id))


@serialized_goal_delivery
def apply(db,selection,*,reason,user_id=None,allow_missing_columns=False,keep_dialogs=False,review_contexts=None):
    """One transaction for selected person groups; reject stale/conflicting rows."""
    if not selection:raise ValueError('Bitte Personen auswählen.')
    db.execute('BEGIN IMMEDIATE')
    try:
        rows=[]
        for change_id,revision in selection.items():
            row=db.execute('SELECT * FROM hr_sap_changes WHERE id=?',(change_id,)).fetchone()
            if not row or row['revision']!=revision or row['superseded_by']:raise ValueError('Die Auswahl ist inzwischen geändert. Bitte neu prüfen.')
            if row['data_status']=='applied':continue
            if row['data_status']!='pending' or row['category'] not in ('new','changed','unchanged'):raise ValueError('Die Auswahl enthält einen fehlenden oder widersprüchlichen Datensatz. Zulässige Personen separat auswählen.')
            if encode(snapshot(db,row['person_number']))!=row['before_json']:raise ValueError('Der Vergleichsstand ist veraltet. Bitte die betroffene Person erneut vergleichen.')
            from .sap_views import structural_change
            if keep_dialogs and row['category']=='changed' and not structural_change(json.loads(row['before_json']),json.loads(row['after_json'])):
                if (review_contexts or {}).get(change_id)!=context_token(db,row['person_number']):
                    raise ValueError('Der Gesprächsstand für die Sammelbestätigung wurde inzwischen geändert oder noch nicht geprüft. Bitte die Auswahl erneut prüfen.')
            rows.append(row)
        if not rows:db.rollback();return None
        if len({r['batch_id'] for r in rows})!=1:raise ValueError('Bitte nur Personen desselben Exports gemeinsam übernehmen.')
        batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(rows[0]['batch_id'],)).fetchone()
        missing,summary=check_source(batch,allow_missing_columns=allow_missing_columns)
        now=stamp()
        import_id=open_import(db,batch,summary,rows,label=f"Geprüfte Auswahl ({len(rows)} Personen): ",now=now,
            note='Ausgewählte Daten übernommen; zurückgehaltene und fehlende Einträge bleiben separat offen. Kein vollständiger SAP-Gesamtabgleich.')
        for row in rows:
            before,value=write_change(db,row,import_id,missing,user_id,now)
            from .sap_views import structural_change
            reviewed=bool(keep_dialogs and not structural_change(before,json.loads(row['after_json'])))
            followup='none' if row['category']=='unchanged' else 'done' if reviewed else 'open'
            settle_change(db,row,import_id,followup)
            decision(db,row,'apply',reason,user_id,{'before':before,'applied':value,'import_id':import_id,'missing_columns':missing,'allow_missing_columns':bool(allow_missing_columns)})
            if reviewed and row['category']!='unchanged':
                decision(db,row,'followup_done','Sammelprüfung: bestehende Gespräche und Formulare bleiben passend; keine weitere Folgearbeit.',user_id,
                    {'before':before,'applied':value,'import_id':import_id,'explicit_batch_review':True})
        close_import(db,import_id)
        follow_cycles(db,user_id)
        db.commit();return import_id
    except Exception:db.rollback();raise


@serialized_goal_delivery
def deactivate_missing(db,selection,*,contexts,checked,reason,user_id=None):
    """Explicit selected absence decisions; never infer an exit date or remove history."""
    if not selection or not checked or not reason.strip():
        raise ValueError('Bitte Personen auswählen, den Exportumfang und die Inaktivsetzung bestätigen und eine Begründung angeben.')
    db.execute('BEGIN IMMEDIATE')
    try:
        rows=[]
        for key,revision in selection.items():
            row=db.execute('SELECT * FROM hr_sap_changes WHERE id=?',(key,)).fetchone()
            if not row or row['revision']!=revision or row['superseded_by'] or row['data_status']!='pending' or row['category']!='missing':
                raise ValueError('Die Auswahl enthält inzwischen geänderte oder nicht fehlende Personen. Bitte neu prüfen.')
            before=snapshot(db,row['person_number'])
            if not before or not before['active'] or encode(before)!=row['before_json'] or contexts.get(key)!=context_token(db,row['person_number']):
                raise ValueError('Stammdaten oder Gesprächsstand wurden inzwischen geändert. Bitte neu prüfen.')
            rows.append(row)
        if len({r['batch_id'] for r in rows})!=1:raise ValueError('Bitte Personen eines einzelnen Exports auswählen.')
        batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(rows[0]['batch_id'],)).fetchone()
        path=Path(batch['stored_path'])
        if not path.is_file() or legacy.file_sha256(path)!=batch['sha256']:
            raise ValueError('Der Originalexport fehlt oder wurde verändert. Bitte die Quelle klären.')
        now=stamp()
        for row in rows:
            pn=row['person_number']
            before,after=mark_inactive(db,pn,user_id,now)
            followup='open' if impacts(db,pn) else 'none'
            db.execute("UPDATE hr_sap_changes SET data_status='applied',followup_status=?,revision=revision+1 WHERE id=?",(followup,row['id']))
            decision(db,row,'deactivate_missing',reason,user_id,{'before':before,'after':after,
                'batch_id':batch['id'],'absence_confirmed_at':now,'exit_date_inferred':False})
        follow_cycles(db,user_id)
        db.commit();return len(rows)
    except Exception:db.rollback();raise


def mark_inactive(db,pn,user_id,now):
    """Set a person missing from the export inactive in the open transaction.

    Saves the parts first; infers no exit date and removes no history.
    Returns the snapshots before and after.
    """
    before=snapshot(db,pn)
    preserve_parts(db,pn,user_id)
    db.execute('UPDATE employees SET active=0,updated_at=? WHERE pn=?',(now,pn))
    db.execute('UPDATE persons SET active=0,updated_at=? WHERE person_number=?',(now,pn))
    db.execute('UPDATE employment_assignments SET active=0,updated_at=? WHERE person_number=?',(now,pn))
    return before,snapshot(db,pn)


def recompare(db,row,missing):
    """Compare a pending row afresh with the current stock; returns the current snapshot."""
    current=snapshot(db,row['person_number'])
    after=preserve_missing(current,json.loads(row['after_json']),missing)
    issues=json.loads(row['issues_json'])
    check_periods(after,issues)
    category=row['category']
    if category not in ('missing','conflict','excluded'):
        category='conflict' if any(i['blocking'] for i in issues) else 'unchanged' if current==after else 'changed' if current else 'new'
    db.execute('UPDATE hr_sap_changes SET before_json=?,after_json=?,issues_json=?,category=?,revision=revision+1 WHERE id=?',
        (encode(current),encode(after),encode(issues),category,row['id']))
    return current


def resolve(db,change_id,*,revision,action,reason,token,user_id=None):
    db.execute('BEGIN IMMEDIATE')
    try:
        row=db.execute('SELECT * FROM hr_sap_changes WHERE id=?',(change_id,)).fetchone()
        if not row or row['revision']!=revision or row['superseded_by']:raise ValueError('Der Abgleich wurde inzwischen geändert. Bitte neu laden.')
        if token!=context_token(db,row['person_number']):raise ValueError('Stammdaten oder Dialogstand inzwischen geändert. Bitte neu prüfen.')
        if action=='recompare' and row['data_status']=='pending':
            batch=db.execute('SELECT summary_json FROM hr_sap_batches WHERE id=?',(row['batch_id'],)).fetchone()
            recompare(db,row,json.loads(batch['summary_json']).get('missing_columns',[]))
        elif action=='retain' and row['data_status']=='pending':
            db.execute("UPDATE hr_sap_changes SET data_status='retained',revision=revision+1 WHERE id=?",(change_id,))
        elif action=='followup_done' and row['data_status']=='applied' and row['followup_status']=='open':
            db.execute("UPDATE hr_sap_changes SET followup_status='done',revision=revision+1 WHERE id=?",(change_id,))
        else:raise ValueError('Diese Entscheidung passt nicht zum aktuellen Bearbeitungsstand.')
        decision(db,row,action,reason,user_id,{'before':json.loads(row['before_json']),'current':snapshot(db,row['person_number']),'context':token})
        db.commit()
    except Exception:db.rollback();raise


# --- Automatic takeover --------------------------------------------------------------------------
# A whole export at once: every clear row is taken over, only what is
# contradictory or not assignable waits (``sap_rules``). Audit entries, the
# stored result and log messages hold ids, counts and codes only.

AUTO_REASON='Automatisch übernommen: eindeutig'
AUTO_RECOMPARE_REASON='Automatisch neu verglichen: Bestand seit der Vorschau geändert'
AUTO_EXIT_REASON='Automatisch als ausgetreten vermerkt: Austrittsdatum vergangen, keine offenen Gesprächsteile'
AUTO_KEY='auto'
# Hand-checked definition of an open required part (``hr_views.people`` / ``managers``).
OPEN_PART="o.required=1 AND o.active=1 AND o.event_status<>'cancelled' AND o.status NOT IN ('complete','waived')"


@dataclass(frozen=True)
class ClearResult:
    """Outcome of ``apply_clear``: ``applied``, ``stopped`` or ``nothing``; numbers and codes only."""
    outcome: str
    applied: dict = field(default_factory=dict)
    followups: int = 0
    held: dict = field(default_factory=dict)
    notices: dict = field(default_factory=dict)
    import_id: int | None = None
    stop: tuple = ()
    stop_numbers: dict = field(default_factory=dict)
    recompared: int = 0
    exited: int = 0
    follow: tuple = ()  # per changed cycle: id, label and numbers (``cycle_follow.follow``)
    settled: int = 0    # earlier open follow-ups closed because the cycles followed (``settle_followed``)

    def to_dict(self):
        value=asdict(self);value['stop']=list(self.stop);value['follow']=list(self.follow)
        return value


@dataclass(frozen=True)
class TakeoverPlan:
    """What a takeover of the pending rows would do; read only."""
    rows: list
    verdicts: dict
    values: dict      # change id -> (category, value) to write for the rows taken over
    chosen: list      # rows taken over
    exits: list       # missing rows marked as left
    kept: dict        # change id -> (category, encoded value) where the takeover writes other than the file

    @property
    def writes(self):
        return bool(self.exits) or any(self.values[r['id']][0] in ('new','changed') for r in self.chosen)


def part_facts(db):
    """Person numbers with open required parts that do not follow by themselves, as employee and as manager.

    Parts of a cycle that follows the master data (``cycle_follow``) change with the takeover
    itself; they need no follow-up and leave the rules (``sap_rules.judge``) as they are.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_resolved_obligations'").fetchone():
        return set(),set()
    following=cycle_follow.following_case_ids(db)
    employees,managers=set(),set()
    for row in db.execute('SELECT o.employee_pn,o.manager_pn,o.case_id FROM hr_resolved_obligations o WHERE '+OPEN_PART):
        if row['case_id'] in following:continue
        employees.add(row['employee_pn']);managers.add(row['manager_pn'])
    return employees,managers


AUTO_FOLLOW_REASON='Automatisch erledigt: die Gespräche sind dem neuen Stand von selbst gefolgt'
# The open follow-ups of people related to a following cycle, as employee or as manager: an active
# case there, or a case this follow dropped there (``cycle_follow`` audit). Parameters: none.
FOLLOWED_PEOPLE="""SELECT DISTINCT p.pn FROM (
    SELECT dc.employee_pn AS pn,dc.case_id,dc.active FROM dialog_cases dc
    UNION ALL SELECT dc.manager_pn,dc.case_id,dc.active FROM dialog_cases dc
    UNION ALL SELECT o.manager_pn,o.case_id,o.active FROM hr_resolved_obligations o) p
    JOIN dialog_cases c ON c.case_id=p.case_id
    WHERE c.cycle_id IN ({cycles}) AND (p.active=1 OR EXISTS(SELECT 1 FROM audit_log a
        WHERE a.action='cycle_follow' AND a.object_type='dialog_case' AND a.object_id=p.case_id))"""


def follow_cycles(db,user_id=None):
    """The following cycles follow the stock (``cycle_follow``), then the follow-ups that settled close.

    The one place for every path that writes master data, in its open transaction.
    Returns the changed cycles and the number of follow-ups closed.
    """
    followed=cycle_follow.follow(db,user_id=user_id)
    return followed,settle_followed(db,user_id)


def settle_followed(db,user_id=None):
    """Close open follow-ups that the following cycles made moot; returns their number.

    A follow-up closes only when its person has no open part left that does not follow by
    itself, neither as employee nor as manager (``part_facts``), and is related to a
    following cycle: there the following is the reason. Anything else stays open.
    """
    rows=db.execute("SELECT * FROM hr_sap_changes WHERE followup_status='open' AND superseded_by IS NULL ORDER BY id").fetchall()
    if not rows:return 0
    cycles=[c['id'] for c in cycle_follow.following_cycles(db)]
    if not cycles:return 0
    related={r[0] for r in db.execute(FOLLOWED_PEOPLE.format(cycles=','.join('?' for _ in cycles)),cycles)}
    employees,managers=part_facts(db)
    count=0
    for row in rows:
        pn=row['person_number']
        if pn not in related or pn in employees or pn in managers:continue
        db.execute("UPDATE hr_sap_changes SET followup_status='done',revision=revision+1 WHERE id=?",(row['id'],))
        decision(db,row,'auto_follow',AUTO_FOLLOW_REASON,user_id,{'cycle_ids':cycles})
        count+=1
    if count:logger.info('SAP follow-ups settled by following cycles: %s',count)
    return count


def plan_takeover(db,batch,rows,*,today=''):
    """Verdicts and the values to write for the pending rows of one export."""
    verdicts=judge_rows(db,batch,rows,today=today)
    values,kept={},{}
    for row in rows:
        verdict=verdicts[row['id']]
        if verdict.action!=sap_rules.APPLY:continue
        before,after=json.loads(row['before_json']),json.loads(row['after_json'])
        value=sap_rules.effective_after(verdict,before,after)
        category=row['category']
        if value is not after:
            category='unchanged' if value==before else 'changed'
            kept[row['id']]=(category,encode(value))
        values[row['id']]=(category,value)
    chosen=[r for r in rows if r['id'] in values]
    exits=[r for r in rows if verdicts[r['id']].action==sap_rules.EXIT]
    return TakeoverPlan(rows,verdicts,values,chosen,exits,kept)


def has_changes(db,batch_id):
    """Whether a takeover of the export would write: a new or changed row, or a person marked as left."""
    batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone()
    return bool(batch) and plan_takeover(db,batch,pending_rows(db,batch_id)).writes


def last_result(summary):
    """The stored result of the last automatic takeover of an export, or None."""
    return (summary or {}).get(AUTO_KEY)


def store_result(db,batch,result):
    summary=json.loads(batch['summary_json']);summary[AUTO_KEY]=result.to_dict()
    db.execute('UPDATE hr_sap_batches SET summary_json=? WHERE id=?',(encode(summary),batch['id']))


def refresh_stale(db,batch,rows,user_id):
    """Compare rows whose basis changed since the preview afresh, in the open transaction."""
    missing=json.loads(batch['summary_json']).get('missing_columns',[])
    count=0
    for row in rows:
        if encode(snapshot(db,row['person_number']))==row['before_json']:continue
        current=recompare(db,row,missing)
        decision(db,row,'auto_recompare',AUTO_RECOMPARE_REASON,user_id,{'before':json.loads(row['before_json']),'current':current})
        count+=1
    return count


def judge_rows(db,batch,rows,*,today=''):
    """One ``sap_rules`` verdict per row, with the person facts read in a few set queries."""
    employees,managers=part_facts(db)
    values={row['id']:(json.loads(row['before_json']),json.loads(row['after_json'])) for row in rows}
    def judged(known):
        verdicts={}
        for row in rows:
            pn=row['person_number'];before,after=values[row['id']]
            facts=sap_rules.PersonFacts(open_parts_as_employee=pn in employees,open_parts_as_manager=pn in managers)
            verdicts[row['id']]=sap_rules.judge(row['category'],before,after,json.loads(row['issues_json']),facts,known,today)
        return verdicts
    # Who is active once the export is taken over: the file only for the rows it really writes,
    # the stock for every held row. The action of a verdict never depends on this set.
    known={r[0] for r in db.execute('SELECT pn FROM employees WHERE active=1')}
    first=judged(frozenset())
    for row in rows:
        action=first[row['id']].action
        if action==sap_rules.APPLY:
            (known.add if values[row['id']][1].get('active') else known.discard)(row['person_number'])
        elif action==sap_rules.EXIT:known.discard(row['person_number'])
    return judged(known)


def stop_check(db,batch,rows,missing):
    """``sap_rules.file_stop`` with the numbers of this export and the current stock."""
    stock,active=db.execute('SELECT COUNT(*),COALESCE(SUM(active=1),0) FROM employees').fetchone()
    values=[(r['category'],json.loads(r['before_json']),json.loads(r['after_json'])) for r in rows]
    return sap_rules.file_stop(missing_columns=missing,stock_people=stock,active_stock_people=active,
        file_people=db.execute("SELECT COUNT(*) FROM hr_sap_changes WHERE batch_id=? AND after_json<>'{}'",(batch['id'],)).fetchone()[0],
        missing_people=sum(c=='missing' and bool(b.get('active')) for c,b,_ in values),
        new_people=sum(c=='new' for c,_,_ in values),
        emails_removed=sum(sap_rules.email_removed(b,a) for _,b,a in values))


def tally(rows,verdicts):
    held,notices={},{}
    for row in rows:
        verdict=verdicts[row['id']]
        if verdict.action==sap_rules.HOLD:
            held[verdict.reasons[0]]=held.get(verdict.reasons[0],0)+1
        for code in verdict.notices:notices[code]=notices.get(code,0)+1
    return held,notices


def pending_rows(db,batch_id):
    return db.execute("""SELECT * FROM hr_sap_changes WHERE batch_id=? AND superseded_by IS NULL
        AND data_status='pending' ORDER BY person_number,id""",(batch_id,)).fetchall()


def keep_values(db,plan):
    """Store the value actually taken over where it differs from the file (kept mail address)."""
    for change_id,(category,value) in plan.kept.items():
        db.execute('UPDATE hr_sap_changes SET after_json=?,category=?,revision=revision+1 WHERE id=?',(value,category,change_id))


@serialized_goal_delivery
def apply_clear(db,batch_id,*,user_id=None,confirmed=False,today=''):
    """Take over every clear row of one export in one transaction; hold the rest as pending.

    Stale rows are compared afresh instead of stopping the takeover. A file
    that lacks columns or deviates strongly from the stock waits for one
    confirmation (``confirmed``); until then nothing is written. A missing
    person whose exit date has passed and who has no open part is marked as
    left (``sap_rules.EXIT``).
    """
    db.execute('BEGIN IMMEDIATE')
    try:
        batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone()
        if not batch:raise ValueError('Dieser SAP-Export ist nicht vorhanden.')
        recompared=refresh_stale(db,batch,pending_rows(db,batch_id),user_id)
        rows=pending_rows(db,batch_id)
        plan=plan_takeover(db,batch,rows,today=today)
        held,notices=tally(rows,plan.verdicts)
        if not plan.writes:
            # Nothing to write: no empty import; the result of an earlier takeover stays shown.
            # The stop codes still say whether the file was a partial export.
            keep_values(db,plan)
            stop=stop_check(db,batch,rows,json.loads(batch['summary_json']).get('missing_columns',[]))
            result=ClearResult('nothing',held=held,notices=notices,recompared=recompared,stop=stop.codes if stop else ())
            if (last_result(json.loads(batch['summary_json'])) or {}).get('outcome')!='applied':store_result(db,batch,result)
            db.commit();return result
        missing,summary=check_source(batch,allow_missing_columns=True)
        stop=stop_check(db,batch,rows,missing)
        if stop and not confirmed:
            result=ClearResult('stopped',held=held,notices=notices,stop=stop.codes,stop_numbers=stop.numbers,recompared=recompared)
            store_result(db,batch,result)
            db.commit();return result
        now=stamp()
        import_id=open_import(db,batch,summary,plan.chosen,label=f"Automatische Übernahme ({len(plan.chosen)} Personen): ",now=now,
            note='Eindeutige Daten automatisch übernommen; angehaltene und fehlende Einträge bleiben separat offen. Kein vollständiger SAP-Gesamtabgleich.')
        applied={'unchanged':0,'changed':0,'new':0};followups=0
        for row in plan.chosen:
            verdict=plan.verdicts[row['id']];category,value=plan.values[row['id']]
            before,written=write_change(db,row,import_id,missing,user_id,now,preserve_unchanged=False,after=value,category=category)
            settle_change(db,row,import_id,verdict.followup)
            decision(db,row,'auto_apply',AUTO_REASON,user_id,{'before':before,'applied':written,'import_id':import_id,
                'missing_columns':missing,'confirmed':bool(confirmed),'followup':verdict.followup,
                'reasons':list(verdict.reasons),'notices':list(verdict.notices)})
            applied[category]+=1
            followups+=verdict.followup==sap_rules.FOLLOWUP_OPEN
        keep_values(db,plan)
        for row in plan.exits:
            before,after=mark_inactive(db,row['person_number'],user_id,now)
            db.execute("UPDATE hr_sap_changes SET data_status='applied',followup_status='none',revision=revision+1 WHERE id=?",(row['id'],))
            decision(db,row,'auto_deactivate',AUTO_EXIT_REASON,user_id,{'before':before,'after':after,'batch_id':batch['id'],
                'import_id':import_id,'reasons':list(plan.verdicts[row['id']].reasons),'exit_date_inferred':False})
        close_import(db,import_id)
        followed,settled=follow_cycles(db,user_id)
        result=ClearResult('applied',applied=applied,followups=followups,held=held,notices=notices,
            import_id=import_id,stop=stop.codes if stop else (),recompared=recompared,exited=len(plan.exits),
            follow=tuple(followed),settled=settled)
        store_result(db,batch,result)
        db.commit()
        logger.info('SAP takeover: import %s, %s rows applied, %s marked as left, %s held',import_id,len(plan.chosen),len(plan.exits),sum(held.values()))
        return result
    except Exception:db.rollback();raise
