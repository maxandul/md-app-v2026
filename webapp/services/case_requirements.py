"""Explicit HR decisions on individual duties; source records stay intact."""
import json
from datetime import date
from . import part_changes, part_responsibilities as parts
from .outlook_lock import serialized_goal_delivery


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_part_requirements'").fetchone())


def override(db, obligation_id):
    if not available(db):return None
    row=db.execute('SELECT * FROM hr_part_requirements WHERE obligation_id=?',(obligation_id,)).fetchone()
    return dict(row) if row else None


def waived_kinds(db, case_id):
    if not available(db):return set()
    return {r[0] for r in db.execute('''SELECT o.document_kind FROM document_obligations o
        JOIN dialog_events e ON e.id=o.dialog_event_id JOIN hr_part_requirements r ON r.obligation_id=o.id
        WHERE e.legacy_case_id=? AND r.mode='waived' ''',(case_id,))}


def early_exit(part):
    end=part.get('exit_date','')
    return bool(part['kind']=='outlook' and part['event_type']=='annual' and end
                and f"{part['outlook_year']}-01-01"<=end<=f"{part['outlook_year']}-06-30"
                and part['required'] and part['obligation_status']=='open')


def context(db, case_id, kind):
    value=part_changes.context(db,case_id,kind)
    value['requirement']=override(db,value['part']['obligation_id'])
    value['early_exit']=early_exit(value['part'])
    value['history']=[dict(r) for r in db.execute("SELECT * FROM hr_goal_events WHERE case_id=? AND action='part_requirement_changed' AND json_extract(details_json,'$.kind')=? ORDER BY id DESC",(case_id,kind))]
    for item in value['history']:item['details']=json.loads(item['details_json'])
    return value


def plan(db,case_id,kind,*,action,reason,effective_date):
    if action not in ('waive','restore'):raise ValueError('Bitte Wegfall oder erneute Anforderung wählen.')
    if not reason.strip():raise ValueError('Bitte den Fallentscheid begründen.')
    try:date.fromisoformat(effective_date)
    except (ValueError,TypeError):raise ValueError('Bitte ein gültiges Entscheiddatum angeben.') from None
    value=context(db,case_id,kind);part=value['part'];impact=value['effects']
    blockers=[];current=value['requirement']
    if not part['active'] or part['event_status']=='cancelled':blockers.append('Dieses Gespräch ist nicht aktiv. Zuerst das Ereignis klären.')
    if action=='waive' and not part['required']:blockers.append('Dieser Teil ist bereits entfallen.')
    if action=='restore' and (not current or current['mode']!='waived'):blockers.append('Es gibt keinen separaten Wegfallentscheid für diesen Teil.')
    if (action=='waive' and impact['evidence']) or part['obligation_status'] in ('complete','received','review','scan_pending'):
        blockers.append('Ein Rücklauf liegt vor oder ist ungeklärt. Original und Korrekturbedarf zuerst prüfen.')
    if any(f['status'] in part_changes.OPEN for f in impact['files']):
        blockers.append('Ein Outlook-Vorgang ist offen. Den tatsächlichen Versandstand zuerst klären.')
    if any(r['status'] in ('prepared','draft_created','failed') and not r['resolution'] for r in impact['reminders']):
        blockers.append('Ein Erinnerungsvorgang ist offen. Den tatsächlichen Outlook-Stand zuerst klären.')
    if impact['reminder_mails']:
        blockers.append(part_changes.REMINDER_MAIL_OPEN)
    value.update(action=action,reason=reason.strip(),effective_date=effective_date,blockers=blockers)
    value['fingerprint']=part_changes.digest(value)
    return value


@serialized_goal_delivery
def apply(db,case_id,kind,*,action,reason,effective_date,expected,request_key,user_id=None):
    db.execute('BEGIN IMMEDIATE')
    try:
        old=db.execute("SELECT id FROM hr_goal_events WHERE case_id=? AND action='part_requirement_changed' AND json_extract(details_json,'$.request_key')=?",(case_id,request_key)).fetchone()
        if old:db.rollback();return old['id']
        event=write(db,case_id,kind,action=action,reason=reason,effective_date=effective_date,expected=expected,request_key=request_key,user_id=user_id)
        db.commit();return event
    except Exception:db.rollback();raise


def write(db,case_id,kind,*,action,reason,effective_date,expected,request_key,user_id=None):
    """The decision of ``apply`` in the open transaction of the caller, who holds the Outlook lock."""
    value=plan(db,case_id,kind,action=action,reason=reason,effective_date=effective_date)
    if value['fingerprint']!=expected:raise ValueError('Rücklauf, Stammdaten oder Versandstand haben sich geändert. Bitte die Vorschau neu prüfen.')
    if value['blockers']:raise ValueError(' '.join(value['blockers']))
    part=value['part'];now=parts.stamp();required=action=='restore'
    revision=(value['requirement'] or {}).get('revision',0)+1
    db.execute('''INSERT INTO hr_part_requirements(obligation_id,mode,revision,reason,effective_date,user_id,updated_at) VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(obligation_id) DO UPDATE SET mode=excluded.mode,revision=excluded.revision,
        reason=excluded.reason,effective_date=excluded.effective_date,user_id=excluded.user_id,updated_at=excluded.updated_at''',
        (part['obligation_id'],'required' if required else 'waived',revision,reason.strip(),effective_date,user_id,now))
    db.execute('UPDATE document_obligations SET required=?,status=?,updated_at=? WHERE id=?',
        (int(required),'open' if required else 'waived',now,part['obligation_id']))
    event=db.execute("INSERT INTO hr_goal_events(case_id,action,details_json,user_id,created_at) VALUES (?,'part_requirement_changed',?,?,?)",(case_id,json.dumps({'kind':kind,'action':action,'reason':reason.strip(),'effective_date':effective_date,'request_key':request_key,'before':part},ensure_ascii=False),user_id,now)).lastrowid
    from .documents import refresh_case_status
    refresh_case_status(db,case_id)
    return event


def probation_context(db,case_id):
    row=db.execute('SELECT * FROM hr_probation_outlook_options WHERE case_id=?',(case_id,)).fetchone()
    if not row:raise ValueError('Für diesen Probezeitrückblick ist kein Restjahr-Ausblick vorgeschlagen. Zeitraum, Anstellungsentscheid und bestehende Aufträge prüfen.')
    source=parts.resolve(db,case_id,'review')
    pending=[dict(r) for r in db.execute("""SELECT w.id,w.sha256 FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0
        AND json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.pn')=?
        AND json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.document_kind')='outlook'
        AND substr(json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.period_end'),1,4)=? ORDER BY w.id""",(source['employee_pn'],row['proposed_end'][:4]))]
    decision=db.execute('SELECT * FROM hr_probation_outlook_decisions WHERE case_id=?',(case_id,)).fetchone()
    history=[dict(r) for r in db.execute("SELECT created_at,details_json FROM hr_goal_events WHERE case_id=? AND action='probation_outlook_decided' ORDER BY id DESC",(case_id,))]
    for item in history:item['details']=json.loads(item['details_json'])
    return {'source':source,'option':dict(row),'decision':dict(decision) if decision else None,'history':history,'pending_outlooks':pending}


def probation_plan(db,case_id,*,outcome,reason,manager_pn,period_start,period_end,due_date,form_org_source):
    value=probation_context(db,case_id);source=value['source'];blockers=[]
    if value['pending_outlooks']:blockers.append('Ein Ausblick dieser Person für das Restjahr liegt bereits zur Prüfung vor. Zuerst diesen Eingang zuordnen oder klären.')
    if outcome not in ('requested','waived'):raise ValueError('Bitte Nachforderung oder Wegfall wählen.')
    if not reason.strip():raise ValueError('Bitte den Entscheid zum Ausblick begründen.')
    if outcome=='waived':
        if value['option']['existing_case_id']:blockers.append('Ein passender Ausblick besteht bereits. Änderungen an diesem Ausblick vornehmen.')
        if value['decision']:blockers.append('Ein Entscheid besteht bereits. Den angeforderten Ausblick bearbeiten oder einen bisherigen Wegfall durch eine Nachforderung ersetzen.')
        value.update(outcome=outcome,reason=reason.strip(),blockers=blockers)
        value['fingerprint']=part_changes.digest(value)
        return value
    manager=db.execute('SELECT pn,first_name,last_name,org_unit FROM employees WHERE pn=? AND active=1',(manager_pn,)).fetchone()
    if not manager:raise ValueError('Bitte eine aktive Führungskraft aus der Namensauswahl wählen.')
    if form_org_source not in ('employee','manager'):raise ValueError('Bitte die OE wählen.')
    try:
        start,end=date.fromisoformat(period_start),date.fromisoformat(period_end)
        date.fromisoformat(due_date)
    except (ValueError,TypeError):raise ValueError('Bitte gültigen Zeitraum und Einreichefrist angeben.') from None
    if start>end or period_start<value['option']['proposed_start'] or period_end>value['option']['proposed_end']:
        raise ValueError('Der Ausblick muss nach der Probezeit und innerhalb des Restjahrs sowie der Anstellung liegen.')
    if value['option']['existing_case_id']:blockers.append('Ein passender Ausblick besteht bereits. Diesen Ausblick öffnen statt einen zweiten Auftrag anzulegen.')
    if value['decision'] and value['decision']['outcome']=='requested':blockers.append('Der Ausblick wurde bereits angefordert. Änderungen am bestehenden Auftrag vornehmen.')
    value.update(outcome=outcome,reason=reason.strip(),manager_pn=manager_pn,manager_name=manager['first_name']+' '+manager['last_name'],period_start=period_start,period_end=period_end,due_date=due_date,form_org_source=form_org_source,
        form_org_unit=source['employee_org_unit'] if form_org_source=='employee' else manager['org_unit'],blockers=blockers)
    value['fingerprint']=part_changes.digest(value)
    return value


@serialized_goal_delivery
def decide_probation(db,case_id,*,expected,request_key,user_id=None,**proposal):
    db.execute('BEGIN IMMEDIATE')
    try:
        old=db.execute("SELECT details_json FROM hr_goal_events WHERE case_id=? AND action='probation_outlook_decided' AND json_extract(details_json,'$.request_key')=?",(case_id,request_key)).fetchone()
        if old:db.rollback();return json.loads(old[0])['target_case_id']
        value=probation_plan(db,case_id,**proposal)
        if value['fingerprint']!=expected:raise ValueError('Die Grundlage hat sich geändert. Bitte die Vorschau erneut prüfen.')
        if value['blockers']:raise ValueError(' '.join(value['blockers']))
        target=None;source=value['source'];now=parts.stamp()
        if proposal['outcome']=='requested':
            from .dialog_events import _create_manual_event
            target=_create_manual_event(db,employee_pn=source['employee_pn'],assignment_number=source['employment_assignment'],manager_pn=value['manager_pn'],event_type='probation_outlook',required_scope='outlook_only',review_year=int(value['period_end'][:4]),period_start=value['period_start'],period_end=value['period_end'],reason=value['reason'],outlook_due_date=value['due_date'],form_org_source=value['form_org_source'],commit=False)
            db.execute('UPDATE manager_assignments SET active=0 WHERE id=(SELECT manager_assignment_id FROM dialog_events WHERE event_id=?)',(target,))
            part=parts.resolve(db,target,'outlook')
            db.execute("INSERT INTO hr_part_responsibilities(obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,user_id,updated_at,origin) VALUES (?,?,?,?,?,?,1,?,?,?,'manual')",(part['obligation_id'],value['manager_pn'],value['form_org_source'],value['form_org_unit'],value['period_start'],value['period_end'],value['reason'],user_id,now))
        revision=(value['decision'] or {}).get('revision',0)+1
        db.execute('''INSERT INTO hr_probation_outlook_decisions VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(case_id) DO UPDATE SET source_document_id=excluded.source_document_id,outcome=excluded.outcome,
            target_case_id=excluded.target_case_id,revision=excluded.revision,reason=excluded.reason,proposal_json=excluded.proposal_json,user_id=excluded.user_id,updated_at=excluded.updated_at''',
            (case_id,value['option']['source_document_id'],value['outcome'],target,revision,value['reason'],json.dumps(proposal,ensure_ascii=False),user_id,now))
        db.execute("INSERT INTO hr_goal_events(case_id,action,details_json,user_id,created_at) VALUES (?,'probation_outlook_decided',?,?,?)",(case_id,json.dumps({'target_case_id':target,'request_key':request_key,'proposal':proposal,'source_document_id':value['option']['source_document_id']},ensure_ascii=False),user_id,now))
        db.commit();return target
    except Exception:db.rollback();raise
