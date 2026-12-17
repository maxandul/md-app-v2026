"""Version-bound data validation, scan evidence and recoverable handoff per file."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import uuid

from .outlook_lock import serialized_goal_delivery


# Note on a document with overall rating D or E as long as no signed scan is present.
SCAN_REQUIRED='Scan erforderlich'
FILE_LABELS={'document':'PDF','scan':'Scan'}
ACTION_LABELS={'data_validated':'Angaben übernommen','data_automated':'Angaben automatisch validiert','scan_received':'Scan zugeordnet','scan_duplicate':'Identischen Scan verknüpft',
    'confirmed':'Beide Unterschriften bestätigt','missing':'Fehlende Unterschrift erfasst','requested':'Nachforderung dokumentiert',
    'later_signature_requirement':'Nachträgliche Prüfpflicht erkannt (früheres Vorgehen)','handoff_started':'Ablage im Personaldossier begonnen',
    'handoff_uncertain':'Ablage im Personaldossier unklar','handoff_staged':'Im Personaldossier-Ausgang abgelegt',
    'handoff_not_delivered':'Nicht erfolgte Ablage geklärt'}


# Facts HR supplies in the list of the return rules (codes in reviewed['_rules']['clarified']).
GIVEN_BY_HR={'person':'Person von HR bestimmt','assignment':'Anstellung von HR gewählt',
             'document_type':'Dokumentart von HR bestimmt','rating':'Gesamtbeurteilung von HR am Original abgelesen',
             'decision':'Entscheid zur Weiterbeschäftigung von HR am Original abgelesen',
             'conducted':'Gespräch laut HR durchgeführt','not_conducted':'Gespräch laut HR nicht durchgeführt',
             'part':'Rückblick oder Ausblick von HR gewählt'}


def given_basis(codes):
    """Basis of a takeover with facts HR supplied: what HR gave, the rest by the rules."""
    texts=[GIVEN_BY_HR[code] for code in codes if code in GIVEN_BY_HR]
    given='; '.join(texts) if texts else 'Fehlende Angabe von HR geliefert'
    return f'{given}. Übrige Angaben nach den Rücklaufregeln'


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_return_reviews'").fetchone())


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def checked_file(path,sha):
    path=Path(path)
    if not path.is_file() or digest(path)!=sha:
        raise ValueError('Das gespeicherte Original fehlt oder wurde verändert. Quelle zuerst klären.')
    return path


def decision(db,document_id,action,reason,user_id=None,details=None):
    row=db.execute('SELECT evidence_id FROM hr_return_reviews WHERE document_id=?',(document_id,)).fetchone()
    db.execute('''INSERT INTO hr_return_decisions(document_id,evidence_id,action,reason,details_json,user_id,created_at)
        VALUES (?,?,?,?,?,?,?)''',(document_id,row[0] if row else None,action,reason,encoded(details or {}),user_id,stamp()))


def register(db,document_id,*,source_role='digital',user_id=None,reviewed=None,validation_origin='manual'):
    """Participates in the caller's data-import transaction; never publishes."""
    if source_role not in ('digital','scan'):raise ValueError('Bitte Datenquelle als digitales PDF oder Scan kennzeichnen.')
    doc=db.execute('SELECT * FROM official_documents WHERE id=?',(document_id,)).fetchone()
    if not doc:return
    db.execute('''INSERT INTO hr_return_reviews(document_id,source_role,validation_origin,validated_at,validated_by,validation_json)
        VALUES (?,?,?,?,?,?)''',(document_id,source_role,validation_origin,stamp(),user_id,encoded(reviewed or {})))
    if source_role=='scan':
        evidence=db.execute('''INSERT INTO hr_return_evidence(document_id,original_filename,stored_path,sha256,created_at,created_by)
            VALUES (?,?,?,?,?,?)''',(document_id,doc['original_filename'],doc['stored_path'],doc['sha256'],stamp(),user_id)).lastrowid
        db.execute('UPDATE hr_return_reviews SET evidence_id=? WHERE document_id=?',(evidence,document_id))
    automatic=validation_origin=='automatic'
    if automatic and (reviewed or {}).get('_rules'):
        # Taken over by the return rules: the form layout need not be validated there.
        basis='Rücklaufregeln: eindeutige Zuordnung, Beurteilung oder Entscheid gelesen'
    elif automatic:
        basis='Validiertes Formularprofil und eindeutige Zuordnung zu Rückblick oder Ausblick'
    elif isinstance((reviewed or {}).get('_rules'),dict) and isinstance(reviewed['_rules'].get('clarified'),list):
        # Taken over by the return rules with the facts HR supplied in the list.
        basis=given_basis(reviewed['_rules']['clarified'])
    else:
        basis='Angaben vollständig am Original geprüft'
    decision(db,document_id,'data_automated' if automatic else 'data_validated',basis,
             user_id,{'source_role':source_role,'sha256':doc['sha256'],'profile':(reviewed or {}).get('format_validation',{}).get('profile','')})


def view(db,document_id,*,include_history=True):
    row=db.execute('''SELECT d.*,r.source_role,r.validation_origin,r.validated_at,r.validated_by,r.validation_json,
        r.evidence_id,r.external_followup,r.revision,e.first_name,e.last_name,c.employment_assignment
        FROM official_documents d JOIN hr_return_reviews r ON r.document_id=d.id
        JOIN employees e ON e.pn=d.employee_pn JOIN dialog_cases c ON c.case_id=d.case_id WHERE d.id=?''',(document_id,)).fetchone()
    if not row:raise ValueError('Der übernommene Rücklauf wurde nicht gefunden.')
    result=dict(row)
    result['filled_fields']=json.loads(row['validation_json'] or '{}').get('filled_fields',{})
    result['period_normalization']=json.loads(row['validation_json'] or '{}').get('period_normalization',{})
    result['content_warnings']=json.loads(row['validation_json'] or '{}').get('content_warnings',[])
    evidence=db.execute('SELECT * FROM hr_return_evidence WHERE id=?',(row['evidence_id'],)).fetchone()
    result['evidence']=dict(evidence) if evidence else None
    derived=db.execute('SELECT * FROM hr_return_status WHERE document_id=?',(document_id,)).fetchone()
    for key in ('scan_required','scan_present','scan_missing','scan_staged','locally_staged','handoff_unclear','external_open','complete'):
        result[key]=bool(derived[key])
    result['due_file']=derived['due_file']
    result['mark']=SCAN_REQUIRED if result['scan_missing'] else ''
    # One handoff per file ('document', 'scan'); 'handoff' is the one that matters now.
    result['handoffs']={h['file_role']:dict(h) for h in db.execute('SELECT * FROM hr_return_handoffs WHERE document_id=? ORDER BY started_at',(document_id,))}
    unclear=[h for h in result['handoffs'].values() if h['status'] in ('processing','uncertain')]
    result['handoff']=unclear[0] if unclear else result['handoffs'].get(result['due_file']) or (list(result['handoffs'].values())[-1] if result['handoffs'] else None)
    from .part_responsibilities import resolve
    result['part']=resolve(db,row['case_id'],row['document_kind'])
    basis={key:result[key] for key in ('sha256','revision','evidence_id','scan_missing','due_file','external_open','is_current')}
    basis['part']=result['part'];basis['evidence_sha256']=evidence['sha256'] if evidence else None
    result['token']=hashlib.sha256(encoded(basis).encode()).hexdigest()
    result['history']=([dict(r) for r in db.execute('''SELECT x.*,u.email AS actor FROM hr_return_decisions x
        LEFT JOIN app_users u ON u.id=x.user_id WHERE document_id=? ORDER BY x.id''',(document_id,))] if include_history else [])
    for entry in result['history']:entry['action_label']=ACTION_LABELS.get(entry['action'],entry['action'])
    return result


def next_action(item):
    if item['complete']:return 'Im Personaldossier-Ausgang abgelegt'
    if item['external_open']:return 'Externe Ablage und zusätzlichen Nachweis klären'
    if item['handoff_unclear']:return 'Unklare Ablage im Personaldossier klären'
    if item['due_file']:return 'Im Personaldossier ablegen'
    if item['scan_missing']:return SCAN_REQUIRED
    return 'Im Personaldossier ablegen'


def tasks(db):
    result=[]
    for row in db.execute('''SELECT d.id FROM official_documents d JOIN hr_return_reviews r ON r.document_id=d.id
        WHERE d.is_current=1 ORDER BY d.received_at,d.id'''):
        item=view(db,row['id'],include_history=False)
        if item['complete']:continue
        title=next_action(item)
        result.append(dict(priority='hoch',priority_rank=2,kind='Rücklauf',title=title,
            subject=item['first_name']+' '+item['last_name'],context=('Rückblick' if item['document_kind']=='review' else 'Ausblick')+' · '+item['part']['manager_pn'],
            date=item['received_at'],target='return_review',document_id=item['id'],case_id=item['case_id'],cycle_id=item['cycle_id'],
            manager_pn=item['part']['manager_pn'],scan_missing=item['scan_missing'],waiting=title==SCAN_REQUIRED))
    return result


def fresh(db,document_id,revision,token):
    row=view(db,document_id)
    if not row['is_current'] or row['revision']!=int(revision) or row['token']!=token:
        raise ValueError('Der Rücklauf oder seine Zuordnung hat sich geändert. Bitte neu öffnen und prüfen.')
    checked_file(row['stored_path'],row['sha256'])
    if row['evidence']:checked_file(row['evidence']['stored_path'],row['evidence']['sha256'])
    return row


@serialized_goal_delivery
def attach_evidence(db,document_id,*,path,filename,directory,revision,token,user_id=None,import_id=None,shared_from=None):
    """Store a scan without importing data twice; it is then due for the dossier (``due_file``)."""
    from .documents import inspect_pdf
    source=Path(path);sha=digest(source);inspection=inspect_pdf(source)
    from .return_identity import check_multiple_people
    content={'text':inspection.text}
    check_multiple_people(content)
    if content.get('multiple_people'):
        raise ValueError('Sammelscan zuerst manuell trennen und die Einzel-PDFs neu einlesen.')
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    stored=directory/(sha+'-'+uuid.uuid4().hex+'.pdf')
    db.execute('BEGIN IMMEDIATE')
    try:
        row=fresh(db,document_id,revision,token)
        if shared_from:
            shared=view(db,shared_from)
            if shared['case_id']!=row['case_id'] or shared['document_kind']==row['document_kind'] or not shared['is_current'] or not shared['evidence'] or shared['evidence']['sha256']!=sha:
                raise ValueError('Ein gemeinsamer Scan muss dieselbe Person und denselben Dialog mit Rückblick und Ausblick belegen.')
            checked_file(shared['evidence']['stored_path'],sha)
        existing=db.execute('SELECT * FROM hr_return_evidence WHERE document_id=? AND sha256=?',(document_id,sha)).fetchone()
        if import_id:
            incoming=db.execute("SELECT * FROM word_pdf_imports WHERE id=? AND status='pending'",(import_id,)).fetchone()
            if not incoming or incoming['sha256']!=sha:raise ValueError('Dieser Eingang ist nicht mehr unverändert offen.')
            if db.execute('SELECT 1 FROM hr_goal_origins WHERE pdf_import_id=?',(import_id,)).fetchone():raise ValueError('Dieser Eingang gehört zur Zielprüfung.')
            if db.execute('SELECT 1 FROM workflow_pdf_state WHERE import_id=? AND dismissed=1',(import_id,)).fetchone():raise ValueError('Den zurückgestellten Eingang zuerst wieder öffnen.')
            if json.loads(incoming['parsed_json']).get('multiple_people'):
                raise ValueError('Sammelscan zuerst manuell trennen und die Einzel-PDFs neu einlesen.')
            if json.loads(incoming['parsed_json']).get('data',{}).get('document_kind')=='feedback':raise ValueError('Ein Feedback ist kein Unterschriftennachweis für einen MD-Teil.')
        if existing and row['evidence_id']==existing['id']:
            if import_id:
                db.execute("UPDATE word_pdf_imports SET status='imported',case_id=?,official_document_id=?,review_note='Identischer bereits zugeordneter Scan; vorhandener Prüfstand unverändert',reviewed_by=?,reviewed_at=? WHERE id=?",
                    (row['case_id'],document_id,user_id,stamp(),import_id))
                decision(db,document_id,'scan_duplicate','Identischen Eingang mit bestehendem Scan verknüpft',user_id,{'import_id':import_id,'sha256':sha})
                db.commit()
            else:db.rollback()
            return existing['id']
        if row['scan_staged']:
            # Never a silent second scan in the dossier. The view also knows a scan that was
            # filed before there was a handoff row per file (legacy evidence).
            raise ValueError('Für dieses Dokument wurde bereits ein Scan im Personaldossier-Ausgang abgelegt. Einen anderen Scan mit der Dossierverarbeitung klären.')
        if existing:evidence_id=existing['id']
        else:
            shutil.copyfile(source,stored)
            checked_file(stored,sha)
            evidence_id=db.execute('''INSERT INTO hr_return_evidence(document_id,original_filename,stored_path,sha256,import_id,created_at,created_by)
                VALUES (?,?,?,?,?,?,?)''',(document_id,Path(filename).name,str(stored),sha,import_id,stamp(),user_id)).lastrowid
        db.execute('UPDATE hr_return_reviews SET evidence_id=?,revision=revision+1 WHERE document_id=?',(evidence_id,document_id))
        if import_id:
            db.execute("UPDATE word_pdf_imports SET status='imported',case_id=?,official_document_id=?,review_note='Als Scan zum übernommenen Rücklauf zugeordnet',reviewed_by=?,reviewed_at=? WHERE id=?",
                       (row['case_id'],document_id,user_id,stamp(),import_id))
        decision(db,document_id,'scan_received','Scan zugeordnet; keine Fachdaten erneut übernommen',user_id,{'sha256':sha,'data_sha256':row['sha256']})
        refresh(db,row['case_id']);db.commit();return evidence_id
    except Exception:
        db.rollback();stored.unlink(missing_ok=True);raise


def refresh(db,case_id):
    from .documents import refresh_case_status
    refresh_case_status(db,case_id)


def refresh_case(db,case_id):
    """Return None only when there are no new-model documents in this case."""
    from .documents import refresh_dialog_event_status
    rows=db.execute('''SELECT o.id,o.document_kind,o.required FROM document_obligations o
        JOIN dialog_events e ON e.id=o.dialog_event_id WHERE e.legacy_case_id=?''',(case_id,)).fetchall()
    has_new=db.execute('''SELECT 1 FROM hr_return_reviews r JOIN official_documents d ON d.id=r.document_id
        WHERE d.case_id=? AND d.is_current=1''',(case_id,)).fetchone()
    if not has_new:return None
    complete=True;all_waived=True;count=0
    for part in rows:
        if not part['required'] or part['document_kind'] not in ('review','outlook'):continue
        count+=1
        docs=db.execute('SELECT * FROM official_documents WHERE case_id=? AND document_kind=? AND is_current=1',(case_id,part['document_kind'])).fetchall()
        admin=next((d for d in docs if d['variant']=='administrative'),None)
        data=next((d for d in docs if d['variant']=='digital'),None)
        all_waived=all_waived and bool(admin)
        if admin:status='complete'
        elif data:
            state=view(db,data['id']);status='complete' if state['complete'] else ('scan_pending' if state['scan_missing'] else 'received')
        else:status='open'
        complete=complete and status=='complete'
        db.execute('UPDATE document_obligations SET status=?,updated_at=? WHERE id=?',(status,stamp(),part['id']))
    status='kein_md' if count and all_waived else ('vollstaendig' if count and complete else 'in_bearbeitung')
    db.execute('UPDATE dialog_cases SET status=?,updated_at=? WHERE case_id=?',(status,stamp(),case_id))
    refresh_dialog_event_status(db,case_id)
    return status


@serialized_goal_delivery
def handoff(db,document_id,*,directory,revision,token,user_id=None):
    """Hand the file now due (``due_file``) to the robot: the scan if present, else the PDF, also at D or E."""
    from .documents import _case_row,_handoff_filename
    from .dossier_files import publish_copy
    db.execute('BEGIN IMMEDIATE')
    try:
        row=fresh(db,document_id,revision,token)
        if row['external_open']:raise ValueError('Bereits erfolgte Ablage im Personaldossier: externe Korrektur separat klären. Keine automatische weitere Ablage.')
        role=row['due_file']
        if not role:
            if row['handoff_unclear']:
                raise ValueError('Die bisherige Ablage hat einen unklaren Ausgang. Erst mit der Dossierverarbeitung klären; nicht nochmals kopieren.')
            db.rollback();return row
        scan=role=='scan'
        source=row['evidence'] if scan and row['evidence'] else row
        checked_file(source['stored_path'],source['sha256'])
        case={**dict(_case_row(db,row['case_id'])),'_document_manager':row['part']['manager_pn']}
        if row['document_kind']=='outlook' and row['part']['event_type']!='annual':
            case['outlook_year']=int(row['part']['period_end'][:4])
        filename=_handoff_filename(case,row['document_kind'],scan=scan)
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        target=directory/filename
        if db.execute('SELECT 1 FROM hr_return_handoffs WHERE destination=? AND NOT (document_id=? AND file_role=?)',(str(target),document_id,role)).fetchone() or db.execute("SELECT 1 FROM official_documents WHERE handoff_filename=? AND id<>? AND handoff_status='staged'",(filename,document_id)).fetchone():
            raise ValueError('Dieser Ablagename gehört bereits zu einem anderen Rücklauf. Die externe Dateizuordnung zuerst klären; vorhandene Wirkungen bleiben erhalten.')
        db.execute('''INSERT INTO hr_return_handoffs(document_id,file_role,evidence_id,source_sha256,destination,status,started_at)
            VALUES (?,?,?,?,?,'processing',?) ON CONFLICT(document_id,file_role) DO UPDATE SET evidence_id=excluded.evidence_id,
            source_sha256=excluded.source_sha256,destination=excluded.destination,status='processing',error_message='',started_at=excluded.started_at''',
            (document_id,role,row['evidence']['id'] if scan and row['evidence'] else None,source['sha256'],str(target),stamp()))
        decision(db,document_id,'handoff_started','Ablage im Personaldossier begonnen ('+FILE_LABELS[role]+')',user_id,{'file':role,'sha256':source['sha256'],'destination':str(target)})
        db.commit()
    except Exception:db.rollback();raise
    try:
        publish_copy(Path(source['stored_path']),target)
        checked_file(source['stored_path'],source['sha256'])
    except Exception as exc:
        with db:
            db.execute("UPDATE hr_return_handoffs SET status='uncertain',error_message=? WHERE document_id=? AND file_role=?",(str(exc),document_id,role))
            decision(db,document_id,'handoff_uncertain','Ablage prüfen ('+FILE_LABELS[role]+'); wird nicht wiederholt',user_id,{'file':role,'error':str(exc)})
        raise
    with db:
        db.execute("UPDATE hr_return_handoffs SET status='staged',completed_at=? WHERE document_id=? AND file_role=?",(stamp(),document_id,role))
        # Compatibility fields describe local delivery only (the latest file handed over).
        db.execute("UPDATE official_documents SET handoff_status='staged',handoff_filename=?,handoff_at=? WHERE id=?",(filename,stamp(),document_id))
        db.execute('UPDATE hr_return_reviews SET revision=revision+1 WHERE document_id=?',(document_id,))
        decision(db,document_id,'handoff_staged','Im Personaldossier-Ausgang abgelegt ('+FILE_LABELS[role]+'); externe Verarbeitung nicht bestätigt',user_id,{'file':role,'sha256':source['sha256']})
        refresh(db,row['case_id'])
    return view(db,document_id)


@serialized_goal_delivery
def clarify_failed_handoff(db,document_id,*,revision,token,reason,not_delivered,file_role=None,user_id=None):
    """Mark one unclear handoff (``file_role``; default: the only unclear one) as not delivered."""
    db.execute('BEGIN IMMEDIATE')
    try:
        row=fresh(db,document_id,revision,token)
        unclear=[role for role,h in row['handoffs'].items() if h['status'] in ('processing','uncertain')]
        if file_role:unclear=[role for role in unclear if role==file_role]
        if not unclear:raise ValueError('Keine unklare Ablage vorhanden.')
        if len(unclear)>1:raise ValueError('Bitte angeben, ob die Ablage des PDF oder des Scans geklärt ist.')
        if not not_delivered:raise ValueError('Erst nach Prüfung der Ablage und Dossierverarbeitung bestätigen, dass keine Ablage erfolgte.')
        db.execute("UPDATE hr_return_handoffs SET status='failed' WHERE document_id=? AND file_role=?",(document_id,unclear[0]))
        db.execute('UPDATE hr_return_reviews SET revision=revision+1 WHERE document_id=?',(document_id,))
        decision(db,document_id,'handoff_not_delivered',reason,user_id,{'file':unclear[0]})
        db.commit()
    except Exception:db.rollback();raise
