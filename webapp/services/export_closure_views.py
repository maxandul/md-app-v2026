"""Read-only task guidance; export decisions continue to use the canonical collector."""
import json
from dataclasses import asdict
from . import sap_export,part_changes,part_responsibilities as parts,person_display,hr_workflow

LABELS={'ready':'Kommt in die Datei','attention':'Zuerst klären','waiting':'Rückblick noch nicht zurück','exported':'Schon in einer früheren Datei','excluded':'Keine Beurteilung für SAP'}

# Each unclear case gets one reason HR can act on, matched on the canonical
# collector's message, and the place where it is resolved.
HINTS=(('führende SAP-Ereignis','Es ist nicht festgelegt, welcher Rückblick für SAP zählt.','leading'),
    ('nicht eindeutig verknüpft','Das Gespräch ist keiner Anstellung zugeordnet.','case'),
    ('Eintrittsdatum fehlt','Das Eintrittsdatum fehlt in den Stammdaten.','person'),
    ('kein Zeitraum','Das Jahr des Rückblicks liegt ausserhalb der Anstellung.','person'),
    ('nicht numerisch','Personalnummer oder Anstellungsnummer fehlt in den Stammdaten.','person'),
    ('Gesamtbeurteilung','Im Rückblick fehlt die Gesamtbeurteilung (A bis E).','case'),
    ('Datum MAB','Das Gesprächsdatum fehlt, und der Eingang des Rückblicks ist nicht belegt.','case'),
    ('Ersatzdatum','Das Eingangsdatum des Rückblicks liegt in der Zukunft.','case'),
    ('ungültig','Die gespeicherten Angaben zum Rückblick sind beschädigt.','case'))
FALLBACK=('Die Angaben zum Rückblick sind unvollständig.','case')
CHANGES=(('overall_rating','Gesamtbeurteilung'),('dialog_date','Gesprächsdatum'),('assessment_period_start','Zeitraum von'),
    ('assessment_period_end','Zeitraum bis'),('employment_assignment','Anstellung'),('employee_pn','Personalnummer'))


def packed(value):
    return json.loads(json.dumps(value,default=str,sort_keys=True,ensure_ascii=False))


def hint(reason):
    return next(((text,target) for key,text,target in HINTS if key in reason),FALLBACK)


def corrections(db,rows):
    """Names every re-export of an already exported assessment with old and new values."""
    from .intake_views import date_label
    result=[]
    for row in rows:
        if not row['correction']:continue
        new=row['export_row'];old=db.execute('SELECT * FROM sap_export_rows WHERE id=?',(new['correction_of'],)).fetchone()
        current={**new,'employee_pn':new['personal_number']}
        changes=[]
        for key,label in CHANGES:
            before,after=str(old[key]) if old else '',str(current[key])
            if before!=after:
                if key in ('dialog_date','assessment_period_start','assessment_period_end'):before,after=date_label(before),date_label(after)
                changes.append({'label':label,'old':before,'new':after})
        result.append({'case_id':row['case_id'],'first_name':row['first_name'],'last_name':row['last_name'],'changes':changes})
    return result


def export_plan(db,cycle_id):
    cycle=db.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    if not cycle:raise LookupError('Durchlauf nicht gefunden.')
    rows=sap_export.inspect_sap_upload(db,cycle_id)
    fingerprint=sap_export.file_fingerprint(rows)
    ready=[]
    for row in rows:
        if row['export_row']:
            row['export_row']=packed(asdict(row['export_row']))
            ready.append(row['export_row'])
        if row['state']=='attention':row['hint'],row['hint_target']=hint(row['reason'])
        row['part']=None
        try:
            row['part']=parts.resolve(db,row['case_id'],'review')
            row['manager_pn']=row['part']['manager_pn'];row['manager_name']=row['part']['manager_name']
        except ValueError:row['manager_name']='Keine Rückblickzuständigkeit'
    error=''
    if not ready:
        error='; '.join(r['first_name']+' '+r['last_name']+': '+r['reason'] for r in rows if r['state']=='attention')
    person_display.enrich(db,rows)
    groups={}
    for row in rows:
        if row['state']=='attention':groups.setdefault(row['hint'],[]).append(row)
    value={'cycle':dict(cycle),'rows':rows,'ready':ready,'error':error,
        'counts':{k:sum(r['state']==k for r in rows) for k in LABELS},
        'corrections':corrections(db,rows),
        'attention_groups':sorted(({'reason':k,'rows':v} for k,v in groups.items()),key=lambda g:(-len(g['rows']),g['reason']))}
    # Only the file content is confirmed; see sap_export.file_fingerprint.
    value['fingerprint']=fingerprint
    return value


def closure_plan(db,cycle_id):
    export=export_plan(db,cycle_id);summary=hr_workflow.closure_summary(db,cycle_id)
    def records(sql,args=(cycle_id,)):return [dict(r) for r in db.execute(sql,args)]
    value={'cycle':export['cycle'],'summary':summary,'export':export,
        'obligations':records('SELECT o.* FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id WHERE e.cycle_id=? ORDER BY o.id'),
        'documents':records('SELECT id,sha256,is_current,handoff_status,signature_checked FROM official_documents WHERE cycle_id=? ORDER BY id'),
        'pdfs':[dict(r) for r in hr_workflow.pending_pdfs(db)],
        'mail':records('SELECT id,status,review_completed_at,updated_at FROM inbound_mail_messages ORDER BY id',()),
        'events':records('SELECT id,updated_at,status,sap_leading FROM dialog_events WHERE cycle_id=? OR cycle_id IS NULL ORDER BY id'),
        'packages':records('SELECT p.id,p.discarded_at,d.status,d.updated_at FROM word_dispatch_packages p LEFT JOIN word_mail_deliveries d ON d.package_id=p.id WHERE p.cycle_id=? ORDER BY p.id'),
        'people_outputs':records('SELECT id,status,updated_at FROM word_person_corrections WHERE case_id IN (SELECT case_id FROM dialog_cases WHERE cycle_id=?) ORDER BY id'),
        'feedback':records('SELECT import_id,bundle_id FROM word_feedback_submissions WHERE cycle_id=? ORDER BY import_id')}
    from webapp.migrations import available
    if available(db):
        value['goals']=records('SELECT DISTINCT d.id,d.status,d.updated_at FROM hr_goal_dispatches d JOIN hr_goal_dispatch_outputs m ON m.dispatch_id=d.id JOIN hr_goal_outputs o ON o.id=m.output_id JOIN dialog_cases c ON c.case_id=o.case_id WHERE c.cycle_id=? ORDER BY d.id')
        value['reminders']=records('SELECT r.id,r.status,r.created_at,rr.outcome FROM reminders r LEFT JOIN hr_reminder_resolutions rr ON rr.reminder_id=r.id WHERE r.cycle_id=? ORDER BY r.id')
    from .return_review import available as return_available
    from .word_returns import available as word_available
    if word_available(db):
        value['word_returns']=records('''SELECT id,sha256,obligation_id,assigned_at FROM hr_word_returns
            WHERE obligation_id IN (SELECT id FROM hr_resolved_obligations WHERE cycle_id=?) OR obligation_id IS NULL ORDER BY id''')
    if return_available(db):value['return_status']=records('SELECT * FROM hr_return_status WHERE cycle_id=? ORDER BY document_id')
    from .feedback_workflow import available as feedback_available
    if feedback_available(db):
        value['feedback_handoffs']=records('SELECT h.* FROM hr_feedback_handoffs h JOIN feedback_bundles b ON b.id=h.bundle_id WHERE b.cycle_id=? ORDER BY h.bundle_id')
        value['feedback_closure']=records('SELECT * FROM hr_feedback_closures WHERE cycle_id=?')
    value['fingerprint']=part_changes.digest(packed(value))
    return value
