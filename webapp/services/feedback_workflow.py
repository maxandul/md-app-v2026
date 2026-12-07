"""Reviewed collection release with durable, separate robot handoff records."""
import json
import os
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from pypdf import PdfReader,PdfWriter
from .documents import file_sha256
from .feedback import _cover_page,_filename_part
from .part_changes import digest
from .part_responsibilities import stamp
from .outlook_lock import serialized_goal_delivery,package_lock

LABELS={'prepared':'Bereitstellung offen','processing':'Übergabeausgang prüfen','staged':'Im Roboterordner bereitgestellt','failed':'Bereitstellung fehlgeschlagen','uncertain':'Übergabeausgang unklar'}


def available(db):return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_feedback_handoffs'").fetchone())


def respondent(row):
    parsed=json.loads(row['parsed_json'] or '{}')
    text=parsed.get('text','')
    match=re.search(r'Name\s+Mitarbeitende/r[ \t]*:[ \t]*([^\n\r]*)',text,re.I)
    name=match[1].strip() if match else ''
    if not name:
        match=re.match(r'(.+?)[_ -]+Feedback[_ -]+an[_ -]',row['original_filename'],re.I)
        name=match[1] if match else ''
    if name.casefold() in ('namema','name ma','unbekannt',''):return ''
    return ' '.join(re.sub(r'[_\W]+',' ',unicodedata.normalize('NFKC',name).casefold()).split())


def collections(db,cycle_id):
    cycle=db.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    if not cycle:raise ValueError('Durchlauf nicht gefunden.')
    scope={r[0] for r in db.execute('''SELECT manager_pn FROM dialog_cases WHERE cycle_id=?
        UNION SELECT manager_pn FROM reporting_lines WHERE sap_import_id=?
        UNION SELECT manager_pn FROM word_feedback_submissions WHERE cycle_id=?
        UNION SELECT manager_pn FROM feedback_bundles WHERE cycle_id=?''',(cycle_id,cycle['sap_import_id'],cycle_id,cycle_id))}
    result=[]
    for pn in sorted(scope):
        manager=db.execute('SELECT pn,first_name,last_name FROM employees WHERE pn=?',(pn,)).fetchone()
        if not manager:continue
        expected=db.execute('''SELECT COUNT(DISTINCT r.employee_pn) FROM reporting_lines r
            WHERE r.sap_import_id=? AND r.manager_pn=? AND r.employee_pn<>r.manager_pn
            AND EXISTS(SELECT 1 FROM dialog_cases c WHERE c.cycle_id=? AND c.employee_pn=r.employee_pn
                AND c.employment_assignment=r.employment_assignment AND c.active=1)''',(cycle['sap_import_id'],pn,cycle_id)).fetchone()[0]
        rows=[dict(r) for r in db.execute('''SELECT w.*,s.bundle_id FROM word_feedback_submissions s
            JOIN word_pdf_imports w ON w.id=s.import_id WHERE s.cycle_id=? AND s.manager_pn=? ORDER BY w.id''',(cycle_id,pn))]
        names=[respondent(r) for r in rows]
        estimate=len(set(n for n in names if n))+sum(not n for n in names)
        ids=[r['id'] for r in rows if r['bundle_id'] is None]
        unresolved=db.execute('''SELECT COUNT(*) FROM hr_feedback_handoffs h JOIN feedback_bundles b ON b.id=h.bundle_id
            WHERE b.cycle_id=? AND b.manager_pn=? AND h.status<>'staged' ''',(cycle_id,pn)).fetchone()[0]
        result.append(dict(manager,manager_pn=pn,cycle_id=cycle_id,review_year=cycle['review_year'],expected=expected,total=len(rows),respondents=estimate,
            count=len(ids),pending=db.execute("""SELECT COUNT(*) FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
                WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0 AND json_extract(w.parsed_json,'$.data.document_kind')='feedback'
                AND COALESCE(json_extract(NULLIF(w.reviewed_json,''),'$.manager_pn'),json_extract(w.parsed_json,'$.data.manager_pn'))=?""",(pn,)).fetchone()[0],bundled=len(rows)-len(ids),ids=ids,complete=expected>0 and estimate>=expected,unresolved=unresolved))
    return result


def plan(db,cycle_id,*,mode,manager_pn='',reason=''):
    if mode not in ('complete','individual','close'):raise ValueError('Unbekannte Feedbackaktion.')
    groups=collections(db,cycle_id)
    closure=db.execute('SELECT * FROM hr_feedback_closures WHERE cycle_id=?',(cycle_id,)).fetchone()
    if closure:raise ValueError('Die Feedbacksammlung ist bereits freigegeben. Bestehende Übergaben fortsetzen; spätere Eingänge werden einzeln bereitgestellt.')
    if mode=='close' and not reason.strip():raise ValueError('Bitte den Abschluss der Feedbacksammlung kurz begründen.')
    chosen=[g for g in groups if g['ids'] and (mode=='close' or (mode=='complete' and g['complete']) or (mode=='individual' and g['manager_pn']==manager_pn))]
    if mode!='close' and not chosen:raise ValueError('Für diese Auswahl liegen keine neuen passenden Feedbacks vor.')
    for g in chosen:
        g['originals']=[dict(r) for r in db.execute(f"SELECT id,original_filename,stored_path,sha256 FROM word_pdf_imports WHERE id IN ({','.join('?' for _ in g['ids'])}) ORDER BY id",g['ids'])]
        for r in g['originals']:
            if not Path(r['stored_path']).is_file() or file_sha256(Path(r['stored_path']))!=r['sha256']:raise ValueError('Ein Feedbackoriginal fehlt oder wurde verändert. Sammlung dieser Führungskraft zuerst prüfen.')
    value=dict(cycle_id=cycle_id,mode=mode,manager_pn=manager_pn,reason=reason.strip(),groups=chosen,excluded=[g for g in groups if g not in chosen])
    value['fingerprint']=digest({k:v for k,v in value.items() if k!='excluded'})
    return value


def reserve_group(db,action_id,cycle_id,manager_pn,ids,*,handoff_dir,archive_dir,single=False):
    rows=[dict(r) for r in db.execute(f'''SELECT w.* FROM word_feedback_submissions s JOIN word_pdf_imports w ON w.id=s.import_id
        WHERE s.cycle_id=? AND s.manager_pn=? AND s.bundle_id IS NULL AND w.id IN ({','.join('?' for _ in ids)}) ORDER BY w.id''',(cycle_id,manager_pn,*ids))]
    if [r['id'] for r in rows]!=ids:raise ValueError('Die Feedbacksammlung hat sich verändert. Vorschau erneut prüfen.')
    manager=db.execute('SELECT * FROM employees WHERE pn=?',(manager_pn,)).fetchone()
    year=db.execute('SELECT review_year FROM cycles WHERE id=?',(cycle_id,)).fetchone()[0]
    sequence=db.execute('SELECT COUNT(*) FROM feedback_bundles WHERE cycle_id=? AND manager_pn=?',(cycle_id,manager_pn)).fetchone()[0]+1
    suffix=f'_Nachtrag_{sequence:02}' if sequence>1 or single else ''
    prefix=(_filename_part(respondent(rows[0]) or 'Unbekannt')+'_Feedback_an') if single else f'Feedback_{year}'
    filename=f"{prefix}_{_filename_part(manager['last_name'])}_{_filename_part(manager['first_name'])}{suffix}_{_filename_part(manager_pn)}.pdf"
    directory=Path(archive_dir);directory.mkdir(parents=True,exist_ok=True)
    archive=directory/(uuid.uuid4().hex+'.pdf')
    try:
        for row in rows:
            if not Path(row['stored_path']).is_file() or file_sha256(Path(row['stored_path']))!=row['sha256']:raise ValueError('Ein Feedbackoriginal fehlt oder wurde verändert.')
        if single:shutil.copyfile(rows[0]['stored_path'],archive)
        else:
            writer=PdfWriter();writer.append(PdfReader(_cover_page(manager_name=manager['first_name']+' '+manager['last_name'],manager_pn=manager_pn,review_year=year,count=len(rows))))
            for row in rows:writer.append(PdfReader(row['stored_path']))
            with archive.open('xb') as output:writer.write(output)
        for row in rows:
            if file_sha256(Path(row['stored_path']))!=row['sha256']:raise ValueError('Ein Original wurde während der Zusammenstellung verändert.')
        if single and file_sha256(archive)!=rows[0]['sha256']:raise ValueError('Die Einzelkopie stimmt nicht mit dem Original überein.')
        hash_value=file_sha256(archive);target=Path(handoff_dir).resolve()/filename;now=stamp()
        bundle_id=db.execute('''INSERT INTO feedback_bundles(cycle_id,manager_pn,filename,stored_path,sha256,submission_count,created_at)
            VALUES (?,?,?,?,?,?,?)''',(cycle_id,manager_pn,filename,str(target),hash_value,len(rows),now)).lastrowid
        db.execute('INSERT INTO word_feedback_bundle_archives VALUES (?,?)',(bundle_id,str(archive)))
        db.executemany('UPDATE word_feedback_submissions SET bundle_id=? WHERE import_id=?',[(bundle_id,i) for i in ids])
        db.executemany('UPDATE feedback_submissions SET bundle_id=? WHERE sha256=? AND bundle_id IS NULL',[(bundle_id,r['sha256']) for r in rows])
        db.execute("INSERT INTO hr_feedback_handoffs VALUES (?,?,?,'prepared',?,?,'',?,?)",(bundle_id,action_id,'single' if single else 'bundle',str(target),hash_value,now,now))
        return bundle_id,archive
    except Exception:archive.unlink(missing_ok=True);raise


@serialized_goal_delivery
def prepare(db,cycle_id,*,mode,manager_pn='',reason='',expected,request_key,handoff_dir,archive_dir,user_id=None):
    archives=[]
    db.execute('BEGIN IMMEDIATE')
    try:
        prior=db.execute('SELECT id FROM hr_feedback_actions WHERE request_key=?',(request_key,)).fetchone()
        if prior:db.rollback();return prior['id']
        value=plan(db,cycle_id,mode=mode,manager_pn=manager_pn,reason=reason)
        if value['fingerprint']!=expected:raise ValueError('Die Feedbacksammlungen haben sich geändert. Vorschau erneut prüfen.')
        now=stamp()
        action=db.execute('INSERT INTO hr_feedback_actions(request_key,cycle_id,mode,plan_json,user_id,created_at) VALUES (?,?,?,?,?,?)',(request_key,cycle_id,mode,json.dumps(value,ensure_ascii=False),user_id,now)).lastrowid
        for g in value['groups']:
            _,archive=reserve_group(db,action,cycle_id,g['manager_pn'],g['ids'],handoff_dir=handoff_dir,archive_dir=archive_dir);archives.append(archive)
        if mode=='close':db.execute("INSERT INTO hr_feedback_closures VALUES (?,'closing',?,?,?,'')",(cycle_id,reason,user_id,now))
        db.commit();return action
    except Exception:
        db.rollback()
        for path in archives:path.unlink(missing_ok=True)
        raise


def queue_late(db,import_id,*,handoff_dir,archive_dir):
    """Caller owns the input transaction; queue one original after release."""
    row=db.execute('SELECT * FROM word_feedback_submissions WHERE import_id=?',(import_id,)).fetchone()
    if not row or row['bundle_id'] is not None:return None
    if not db.execute('SELECT 1 FROM hr_feedback_closures WHERE cycle_id=?',(row['cycle_id'],)).fetchone():return None
    action=db.execute("INSERT INTO hr_feedback_actions(request_key,cycle_id,mode,plan_json,created_at) VALUES (?,?,'late','{}',?)",('late:'+str(import_id),row['cycle_id'],stamp())).lastrowid
    bundle,_=reserve_group(db,action,row['cycle_id'],row['manager_pn'],[import_id],handoff_dir=handoff_dir,archive_dir=archive_dir,single=True)
    return bundle


def finish_closure(db,cycle_id):
    db.execute("""UPDATE hr_feedback_closures SET status='closed',completed_at=? WHERE cycle_id=? AND status='closing'
        AND NOT EXISTS(SELECT 1 FROM hr_feedback_handoffs h JOIN hr_feedback_actions a ON a.id=h.action_id
            WHERE a.cycle_id=? AND a.mode='close' AND h.status<>'staged')""",(stamp(),cycle_id,cycle_id))


def publish(db,bundle_id):
    row=db.execute('''SELECT h.*,a.cycle_id,b.filename,ar.stored_path AS archive FROM hr_feedback_handoffs h
        JOIN hr_feedback_actions a ON a.id=h.action_id JOIN feedback_bundles b ON b.id=h.bundle_id
        JOIN word_feedback_bundle_archives ar ON ar.bundle_id=b.id WHERE h.bundle_id=?''',(bundle_id,)).fetchone()
    if not row:raise ValueError('Feedbackübergabe nicht gefunden.')
    with package_lock(Path(row['archive'])):
        state=db.execute('SELECT status FROM hr_feedback_handoffs WHERE bundle_id=?',(bundle_id,)).fetchone()[0]
        if state=='staged':return 'staged'
        if state in ('processing','uncertain'):raise ValueError('Der Übergabeausgang ist unklar. Zuerst den tatsächlichen Roboterstand prüfen.')
        source=Path(row['archive']);target=Path(row['target_path']);pending=None;published=False
        try:
            if file_sha256(source)!=row['sha256']:raise ValueError('Das gespeicherte Feedback-PDF wurde verändert.')
            target.parent.mkdir(parents=True,exist_ok=True)
            # Reserve durably before the first externally visible write.
            db.execute("UPDATE hr_feedback_handoffs SET status='processing',updated_at=? WHERE bundle_id=?",(stamp(),bundle_id));db.commit()
            pending=target.parent/('.feedback-'+uuid.uuid4().hex+'.tmp')
            with pending.open('xb') as output,source.open('rb') as input_file:shutil.copyfileobj(input_file,output)
            if os.name=='nt':os.rename(pending,target)
            else:os.link(pending,target)
            published=True;pending.unlink(missing_ok=True)
            db.execute("UPDATE hr_feedback_handoffs SET status='staged',error_message='',updated_at=? WHERE bundle_id=?",(stamp(),bundle_id))
            finish_closure(db,row['cycle_id']);db.commit();return 'staged'
        except Exception as exc:
            db.rollback()
            if pending:pending.unlink(missing_ok=True)
            db.execute("UPDATE hr_feedback_handoffs SET status=?,error_message=?,updated_at=? WHERE bundle_id=?",('uncertain' if published or isinstance(exc,FileExistsError) else 'failed',str(exc),stamp(),bundle_id));db.commit()
            return 'uncertain' if published or isinstance(exc,FileExistsError) else 'failed'


def resume(db,action_id):
    ids=[r[0] for r in db.execute('SELECT bundle_id FROM hr_feedback_handoffs WHERE action_id=? ORDER BY bundle_id',(action_id,))]
    result={}
    for id in ids:
        try:result[id]=publish(db,id)
        except ValueError:result[id]='uncertain'
    cycle=db.execute('SELECT cycle_id FROM hr_feedback_actions WHERE id=?',(action_id,)).fetchone()
    if cycle:
        finish_closure(db,cycle[0]);db.commit()
    return result


def resolve(db,bundle_id,*,outcome,reason,checked,user_id=None):
    if not checked or not reason.strip() or outcome not in ('staged','retry'):raise ValueError('Bitte tatsächlichen Übergabestand und Begründung bestätigen.')
    row=db.execute('''SELECT h.*,ar.stored_path AS archive,a.cycle_id FROM hr_feedback_handoffs h
        JOIN word_feedback_bundle_archives ar ON ar.bundle_id=h.bundle_id JOIN hr_feedback_actions a ON a.id=h.action_id WHERE h.bundle_id=?''',(bundle_id,)).fetchone()
    if not row:raise ValueError('Übergabe nicht gefunden.')
    with package_lock(Path(row['archive'])):
        db.execute('BEGIN IMMEDIATE')
        try:
            current=db.execute('SELECT status FROM hr_feedback_handoffs WHERE bundle_id=?',(bundle_id,)).fetchone()[0]
            if current not in ('processing','uncertain','failed'):raise ValueError('Diese Übergabe ist nicht mehr ungeklärt.')
            if outcome=='retry' and Path(row['target_path']).exists():raise ValueError('Im Ziel liegt bereits eine Datei. Vor einer Wiederholung die tatsächliche Übernahme klären.')
            db.execute('UPDATE hr_feedback_handoffs SET status=?,error_message=?,updated_at=? WHERE bundle_id=?',('prepared' if outcome=='retry' else 'staged',reason,stamp(),bundle_id))
            db.execute("INSERT INTO audit_log(user_id,action,object_type,object_id,details_json,created_at) VALUES (?,'feedback_handoff_resolved','feedback_bundle',?,?,?)",(user_id,str(bundle_id),json.dumps(dict(outcome=outcome,reason=reason)),stamp()))
            finish_closure(db,row['cycle_id']);db.commit()
        except Exception:db.rollback();raise
