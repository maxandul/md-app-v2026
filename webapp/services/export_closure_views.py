"""Read-only task guidance; export decisions continue to use the canonical collector."""
import json
from dataclasses import asdict
from . import sap_export,part_changes,part_responsibilities as parts,person_display,hr_workflow

LABELS={'ready':'Kommt in die Datei','attention':'Zuerst klären','waiting':'Rückblick noch nicht zurück','exported':'Schon in einer früheren Datei','excluded':'Keine Beurteilung für SAP'}

# Why a review waiting for its PDF stays out of the file, from the stored data; the order is the
# order of the check. (label of the row and the filter, words in the count line)
WAITING_REASONS={
    'requested':('Zurück, aber nachgefordert','zurück, aber nachgefordert'),
    'received':('Eingegangen, noch nicht übernommen','eingegangen, noch nicht übernommen'),
    'left':('Ausgetreten, Rückblick nicht zurück','ausgetreten'),
    'outstanding':('Rückblick noch nicht zurück','noch nicht zurück'),
}
# A case whose event asks for the outlook only has no review to wait for (as «outlook_only» in sap_export).
NO_REVIEW='Kein Rückblick in diesem Durchlauf vorgesehen (nur Ausblick).'
# Where the date for SAP comes from when the form has no plausible one (``sap_export``, ``date_origin``).
REPLACEMENT_ORIGINS={'received_at':'mit dem Eingangsdatum','first_import':'mit dem Datum des ersten Imports','current_date':'mit dem aktuellen Datum'}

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


def table(db,name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(name,)).fetchone() is not None


def waiting_reasons(db,rows):
    """Name, for each review still waiting for its PDF, why: requested again, received but not
    taken over, the person left, or simply not back. Cases with the outlook only leave the count.

    Only the display changes; ``sap_export.inspect_sap_upload`` decides what enters the file.
    """
    waiting=[r for r in rows if r['state']=='waiting']
    if not waiting:return
    from . import return_requests
    events=[r['event_db_id'] for r in waiting if r['event_db_id']]
    marks=','.join('?' for _ in events)
    outlook_only={r[0] for r in db.execute(f"SELECT id FROM dialog_events WHERE id IN ({marks}) AND required_scope='outlook_only'",events)} if events else set()
    people=sorted({r['employee_pn'] for r in waiting})
    marks=','.join('?' for _ in people)
    left={r[0] for r in db.execute(f'SELECT pn FROM employees WHERE pn IN ({marks}) AND active=0',people)}
    received,requested={},set()
    if table(db,'hr_return_rule_outcomes'):
        # Open intakes of a review whose part is known; an intake without a case is counted where it is decided.
        for intake in db.execute("""SELECT o.import_id,o.case_id FROM hr_return_rule_outcomes o JOIN word_pdf_imports w ON w.id=o.import_id
                WHERE w.status='pending' AND o.part_kind='review' AND o.case_id<>''"""):
            received.setdefault(intake['case_id'],set()).add(intake['import_id'])
        requested=return_requests.requested_ids(db)
    for row in waiting:
        if row['event_db_id'] in outlook_only:
            row.update(state='excluded',reason=NO_REVIEW);continue
        intakes=received.get(row['case_id'],set())
        row['waiting_reason']=('requested' if intakes&requested else 'received' if intakes
                               else 'left' if row['employee_pn'] in left else 'outstanding')


def waiting_groups(rows):
    """[(key, words, count)] of the waiting reasons with rows, in the order of ``WAITING_REASONS``."""
    counts={key:sum(r.get('waiting_reason')==key for r in rows if r['state']=='waiting') for key in WAITING_REASONS}
    return [{'key':'waiting_'+key,'words':WAITING_REASONS[key][1],'count':n} for key,n in counts.items() if n]


def replacement_summary(items):
    """How many of ``items`` (dicts with ``date_origin`` and ``dialog_date``) carry a replacement date.

    ``origins``: one entry per kind of replacement with its count and the dates used.
    """
    replaced=[i for i in items if (i.get('date_origin') or 'form')!='form']
    origins=[]
    for origin,label in REPLACEMENT_ORIGINS.items():
        chosen=[i for i in replaced if i['date_origin']==origin]
        if chosen:origins.append({'label':label,'count':len(chosen),'dates':sorted({str(i['dialog_date'])[:10] for i in chosen})})
    other=len(replaced)-sum(o['count'] for o in origins)
    if other:origins.append({'label':'Herkunft unbekannt','count':other,'dates':[]})
    return {'count':len(replaced),'total':len(items),'origins':origins,'prominent':len(replaced)*5>=len(items) if items else False}


def replaced(row):
    """A row that enters the file with a replacement date instead of the date of the form."""
    return bool(row.get('export_row')) and (row.get('evidence') or {}).get('date_origin','form')!='form'


# Filters of the list «Alle Rückblicke einzeln»: the states, the waiting reasons and the replacement dates.
def filters(plan):
    result=[]
    for key,label in LABELS.items():
        if key=='waiting':
            for group in plan['waiting_groups']:
                result.append((group['key'],WAITING_REASONS[group['key'][len('waiting_'):]][0],group['count']))
            continue
        result.append((key,label,plan['counts'][key]))
        if key=='ready' and plan['replacements']['count']:
            result.append(('replaced','Kommt in die Datei, mit Ersatzdatum',plan['replacements']['count']))
    return result


def matches(row,key):
    if not key:return True
    if key=='replaced':return replaced(row)
    if key.startswith('waiting_'):return row['state']=='waiting' and row.get('waiting_reason')==key[len('waiting_'):]
    return row['state']==key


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
    waiting_reasons(db,rows)
    error=''
    if not ready:
        error='; '.join(r['first_name']+' '+r['last_name']+': '+r['reason'] for r in rows if r['state']=='attention')
    person_display.enrich(db,rows)
    groups={}
    for row in rows:
        if row['state']=='attention':groups.setdefault(row['hint'],[]).append(row)
    value={'cycle':dict(cycle),'rows':rows,'ready':ready,'error':error,
        'counts':{k:sum(r['state']==k for r in rows) for k in LABELS},
        'waiting_groups':waiting_groups(rows),
        'replacements':replacement_summary([{'date_origin':r['evidence'].get('date_origin'),'dialog_date':r['export_row']['dialog_date']}
                                            for r in rows if r['state']=='ready']),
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
