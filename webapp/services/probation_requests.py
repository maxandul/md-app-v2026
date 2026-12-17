"""An explicit manager request creates one reviewed, durable probation delivery."""
import json
import shutil
from datetime import date,timedelta
from pathlib import Path
from . import part_responsibilities as parts,part_changes,dispatch_stages as stages
from .dialog_events import _create_manual_event
from .outlook_lock import serialized_goal_delivery
from .word_dispatch import _hash


def context(db,case_id):
    source=db.execute("""SELECT c.*,e.first_name,e.last_name,de.status AS event_status
        FROM dialog_cases c JOIN employees e ON e.pn=c.employee_pn
        JOIN dialog_events de ON de.legacy_case_id=c.case_id WHERE c.case_id=?""",(case_id,)).fetchone()
    if not source:raise ValueError('Ausgangsfall nicht gefunden.')
    source=dict(source)
    employment=db.execute('SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number=?',
        (source['employee_pn'],source['employment_assignment'])).fetchone()
    if not employment or not employment['active']:raise ValueError('Die Anstellung ist nicht aktiv. Zuerst Stammdaten prüfen.')
    related=[];invalid=[]
    for case in db.execute('SELECT case_id FROM dialog_cases WHERE employee_pn=? AND employment_assignment=? AND active=1 ORDER BY case_id',
            (source['employee_pn'],source['employment_assignment'])):
        for row in db.execute("""SELECT o.document_kind,de.event_type,de.status FROM document_obligations o
                JOIN dialog_events de ON de.id=o.dialog_event_id
                WHERE de.legacy_case_id=? AND o.document_kind IN ('review','outlook')""",(case['case_id'],)):
            if row['status']=='cancelled':continue
            try:related.append(part_changes.context(db,case['case_id'],row['document_kind']))
            except ValueError as exc:
                invalid.append(dict(case_id=case['case_id'],kind=row['document_kind'],event_type=row['event_type'],error=str(exc)))
    requests=[dict(r) for r in db.execute('''SELECT r.* FROM hr_probation_requests r JOIN dialog_cases c ON c.case_id=r.review_case_id
        WHERE c.employee_pn=? AND c.employment_assignment=? ORDER BY r.id DESC''',(source['employee_pn'],source['employment_assignment']))]
    return dict(source=source,employment=dict(employment),related=related,invalid_related=invalid,requests=requests)


def defaults(value):
    employment=value['employment'];end=employment['probation_end'];start=employment['entry_date']
    next_day=(date.fromisoformat(end)+timedelta(days=1)).isoformat() if end else ''
    year_end=end[:4]+'-12-31' if end else ''
    outlook_end=min(year_end,employment['exit_date'] or year_end)
    return dict(manager_pn=value['source']['manager_pn'],form_org_source='employee',period_start=start,period_end=end,
        include_outlook='yes' if end and end<end[:4]+'-06-30' and next_day<=outlook_end else 'no',
        outlook_start=next_day,outlook_end=outlook_end,review_due_date=end,outlook_due_date=outlook_end,
        request_date=date.today().isoformat(),reason='')


def plan(db,case_id,proposal,template_paths):
    value=context(db,case_id);p=dict(proposal);employment=value['employment'];blockers=[]
    manager=db.execute('SELECT pn,first_name,last_name,email,org_unit FROM employees WHERE pn=? AND active=1',(p['manager_pn'],)).fetchone()
    if not manager or not manager['email']:raise ValueError('Bitte eine aktive Führungskraft mit E-Mail-Adresse auswählen.')
    if p['form_org_source'] not in ('employee','manager') or p['include_outlook'] not in ('yes','no'):
        raise ValueError('Bitte OE und Ausblickentscheid wählen.')
    if not p['reason'].strip():raise ValueError('Bitte die Anfrage der Führungskraft und den Fallentscheid festhalten.')
    try:
        start,end=date.fromisoformat(p['period_start']),date.fromisoformat(p['period_end'])
        request_day=date.fromisoformat(p['request_date']);due=date.fromisoformat(p['review_due_date'])
        if start>end or request_day>date.today() or due<request_day:raise ValueError()
        if not 2020<=end.year<=2100:raise ValueError()
        if (employment['entry_date'] and p['period_start']<employment['entry_date']) or (employment['exit_date'] and p['period_end']>employment['exit_date']):raise ValueError()
    except (ValueError,TypeError):raise ValueError('Bitte gültigen Probezeitraum innerhalb der Anstellung, Anfragedatum und Frist angeben.') from None
    if not value['source']['active'] or value['source']['event_status']=='cancelled':blockers.append('Das Ausgangsgespräch ist nicht aktiv. Von einem aktiven Gespräch starten.')
    if p['include_outlook']=='yes':
        try:
            a,b=date.fromisoformat(p['outlook_start']),date.fromisoformat(p['outlook_end'])
            d=date.fromisoformat(p['outlook_due_date'])
            if not end<a<=b or a.year!=end.year or b.year!=end.year or d<request_day:raise ValueError()
            if employment['exit_date'] and p['outlook_end']>employment['exit_date']:raise ValueError()
        except (ValueError,TypeError):raise ValueError('Der Restjahr-Ausblick muss nach der Probezeit im selben Jahr und innerhalb der Anstellung liegen; eine Frist ist erforderlich.') from None
    org=employment['org_unit'] if p['form_org_source']=='employee' else manager['org_unit']
    if any(r['event_type']=='probation_review' for r in value['invalid_related']):
        blockers.append('Ein bestehender Probezeitauftrag ist anhand der Stammdaten nicht auflösbar. Zuerst diesen Auftrag klären.')
    selected=[];reuse={}
    for c in value['related']:
        part=c['part'];key=None
        if part['kind']=='review' and part['event_type']=='probation_review':key='review'
        elif p['include_outlook']=='yes' and part['kind']=='outlook' and part['required'] and part['period_start']<=p['outlook_end'] and part['period_end']>=p['outlook_start']:key='outlook'
        if not key:continue
        if key in reuse:blockers.append('Mehrere passende Aufträge bestehen bereits. Zuerst die vorhandenen Aufträge klären.');continue
        reuse[key]=part['case_id'];selected.append(c)
        a,b=(p['period_start'],p['period_end']) if key=='review' else (p['outlook_start'],p['outlook_end'])
        expected_due=p['review_due_date'] if key=='review' else p['outlook_due_date']
        if not part['required'] or (part['period_start'],part['period_end'],part['manager_pn'],part['form_org_unit'],part['due_date'])!=(a,b,p['manager_pn'],org,expected_due):
            blockers.append('Ein bestehender Probezeit- oder Restjahr-Auftrag weicht ab. Diesen Auftrag zuerst bearbeiten; es wird kein zweiter angelegt.')
        if c['effects']['evidence'] or part['obligation_status'] in ('complete','received','review','scan_pending'):
            blockers.append('Unterlagen sind bereits eingegangen oder ungeklärt. Den vorhandenen Rücklauf und gegebenenfalls den nachträglichen Ausblickentscheid öffnen.')
        if any(f['status']!='cancelled' for f in c['effects']['files']):
            blockers.append('Unterlagen sind bereits erstellt oder zugestellt. Den bestehenden Versand fortsetzen; keine zweiten Unterlagen erzeugen.')
        if any(r['status'] in ('prepared','draft_created','failed') and not r['resolution'] for r in c['effects']['reminders']):
            blockers.append('Eine Erinnerung ist offen. Den Outlook-Stand zuerst klären.')
        if c['effects']['reminder_mails']:
            blockers.append(part_changes.REMINDER_MAIL_OPEN)
    if value['requests']:blockers.append('Eine Probezeitanfrage ist bereits vorbereitet. Bestehenden Vorgang öffnen.')
    templates={}
    for kind in (['probation','outlook'] if p['include_outlook']=='yes' else ['probation']):
        path=template_paths.get(kind)
        if not path or not Path(path).is_file():raise ValueError(f'Word-Vorlage «{kind}» fehlt in der Konfiguration.')
        templates[kind]=_hash(path)
    from .word_packages import preparation_templates
    for kind,path in preparation_templates(template_paths).items():templates[kind]=_hash(path)
    value.update(proposal=p,reuse=reuse,selected=selected,manager=dict(manager),form_org_unit=org,templates=templates,blockers=list(dict.fromkeys(blockers)))
    value['fingerprint']=part_changes.digest(value)
    return value


@serialized_goal_delivery
def apply(db,case_id,proposal,*,expected,request_key,template_paths,output_dir,user_id=None):
    batch=None
    db.execute('BEGIN IMMEDIATE')
    try:
        old=db.execute('SELECT id FROM hr_probation_requests WHERE request_key=?',(request_key,)).fetchone()
        if old:db.rollback();return old['id']
        value=plan(db,case_id,proposal,template_paths)
        if value['fingerprint']!=expected:raise ValueError('Stammdaten, Aufträge, Rückläufe oder Versandstände haben sich geändert. Vorschau erneut prüfen.')
        if value['blockers']:raise ValueError(' '.join(value['blockers']))
        p=value['proposal'];source=value['source'];year=int(p['period_end'][:4]);targets={}
        for key in (['review','outlook'] if p['include_outlook']=='yes' else ['review']):
            start,end=(p['period_start'],p['period_end']) if key=='review' else (p['outlook_start'],p['outlook_end'])
            target=value['reuse'].get(key)
            if not target:
                target=_create_manual_event(db,employee_pn=source['employee_pn'],assignment_number=source['employment_assignment'],
                    manager_pn=p['manager_pn'],event_type='probation_review' if key=='review' else 'probation_outlook',
                    required_scope='review_only' if key=='review' else 'outlook_only',review_year=year,period_start=start,period_end=end,
                    reason=p['reason'],form_org_source=p['form_org_source'],review_due_date=p['review_due_date'],outlook_due_date=p['outlook_due_date'],commit=False)
                part=parts.resolve(db,target,key)
                db.execute('UPDATE manager_assignments SET active=0 WHERE id=(SELECT manager_assignment_id FROM dialog_events WHERE legacy_case_id=?)',(target,))
                db.execute('''INSERT INTO hr_part_responsibilities(obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,user_id,updated_at,origin)
                    VALUES (?,?,?,?,?,?,1,?,?,?,'manual')''',(part['obligation_id'],p['manager_pn'],p['form_org_source'],value['form_org_unit'],start,end,p['reason'],user_id,parts.stamp()))
            targets[key]=target
        review=parts.resolve(db,targets['review'],'review')
        obligations=[parts.resolve(db,target,kind)['obligation_id'] for kind,target in targets.items()]
        delivery=stages.plan(db,review['cycle_id'],obligation_ids=obligations,template_paths=template_paths)
        if delivery['excluded'] or len(delivery['groups'])!=1 or sum(len(g['parts']) for g in delivery['groups'])!=len(obligations):
            raise ValueError('Die vorgesehenen Unterlagen sind nicht mehr gemeinsam verfügbar. Bestehende Aufträge prüfen.')
        batch,packages=stages.write_packages(db,{**delivery,'template_paths':template_paths,'probation_request':{**p,'person_name':source['first_name']+' '+source['last_name'],'source_case_id':case_id}},output_dir)
        now=parts.stamp()
        saved=db.execute('''INSERT INTO hr_probation_requests(request_key,source_case_id,review_case_id,outlook_case_id,package_id,request_date,reason,proposal_json,user_id,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',(request_key,case_id,targets['review'],targets.get('outlook'),packages[0],p['request_date'],p['reason'],json.dumps(p,ensure_ascii=False),user_id,now)).lastrowid
        db.execute("INSERT INTO hr_goal_events(case_id,action,details_json,user_id,created_at) VALUES (?,'probation_request_prepared',?,?,?)",(case_id,json.dumps({'request_id':saved,'review_case_id':targets['review'],'outlook_case_id':targets.get('outlook'),'package_id':packages[0],'proposal':p},ensure_ascii=False),user_id,now))
        db.commit();return saved
    except Exception:
        db.rollback()
        if batch:shutil.rmtree(batch.parent,ignore_errors=True)
        raise


def reprepare_plan(db,request_id,template_paths):
    row=db.execute('SELECT * FROM hr_probation_requests WHERE id=?',(request_id,)).fetchone()
    if not row:raise ValueError('Probezeitanfrage nicht gefunden.')
    review=parts.resolve(db,row['review_case_id'],'review')
    outlook=parts.resolve(db,row['outlook_case_id'],'outlook') if row['outlook_case_id'] else None
    package=db.execute('''SELECT p.discarded_at,COALESCE(d.status,'prepared') AS status FROM word_dispatch_packages p
        LEFT JOIN word_mail_deliveries d ON d.package_id=p.id WHERE p.id=?''',(row['package_id'],)).fetchone()
    blockers=[]
    if not package['discarded_at'] and package['status']!='cancelled':
        blockers.append('Die gespeicherten Unterlagen sind noch verfügbar. Den bestehenden Versand fortsetzen.')
    selected=[review]+([outlook] if outlook else [])
    if any(not p['active'] or not p['required'] or p['event_status']=='cancelled' for p in selected):
        blockers.append('Ein Rückblick oder Ausblick ist nicht mehr vorgesehen. Das Gespräch zuerst prüfen.')
    if outlook and (outlook['cycle_id']!=review['cycle_id'] or outlook['manager_pn']!=review['manager_pn']):
        blockers.append('Rückblick und Ausblick haben unterschiedliche Empfänger oder Durchläufe. Zustellung einzeln in der Akte prüfen.')
    delivery=stages.plan(db,review['cycle_id'],obligation_ids=[p['obligation_id'] for p in selected],template_paths=template_paths)
    if delivery['excluded'] or sum(len(g['parts']) for g in delivery['groups'])!=len(selected):
        blockers.append('Unterlagen sind bereits bearbeitet oder anderweitig reserviert. Bestehenden Vorgang prüfen.')
    meta=json.loads(row['proposal_json'])
    meta.update(person_name=review['first_name']+' '+review['last_name'],period_start=review['period_start'],period_end=review['period_end'],review_due_date=review['due_date'])
    if outlook:meta.update(outlook_start=outlook['period_start'],outlook_end=outlook['period_end'],outlook_due_date=outlook['due_date'])
    value=dict(record=dict(row),review=review,outlook=outlook,delivery=delivery,metadata=meta,blockers=blockers)
    value['fingerprint']=part_changes.digest(value)
    return value


@serialized_goal_delivery
def reprepare(db,request_id,*,expected,request_key,template_paths,output_dir,user_id=None):
    batch=None
    db.execute('BEGIN IMMEDIATE')
    try:
        previous=db.execute("SELECT details_json FROM hr_goal_events WHERE action='probation_request_reprepared' AND json_extract(details_json,'$.request_key')=?",(request_key,)).fetchone()
        if previous:db.rollback();return json.loads(previous[0])['package_id']
        value=reprepare_plan(db,request_id,template_paths)
        if value['fingerprint']!=expected:raise ValueError('Aufträge oder Versandstände haben sich geändert. Vorschau erneut prüfen.')
        if value['blockers']:raise ValueError(' '.join(value['blockers']))
        batch,packages=stages.write_packages(db,{**value['delivery'],'template_paths':template_paths,'probation_request':value['metadata']},output_dir)
        if len(packages)!=1:raise ValueError('Die gemeinsame Zustellung ist nicht mehr möglich.')
        db.execute('UPDATE hr_probation_requests SET package_id=? WHERE id=?',(packages[0],request_id))
        db.execute("INSERT INTO hr_goal_events(case_id,action,details_json,user_id,created_at) VALUES (?,'probation_request_reprepared',?,?,?)",(value['record']['source_case_id'],json.dumps({'request_id':request_id,'previous_package_id':value['record']['package_id'],'package_id':packages[0],'request_key':request_key}),user_id,parts.stamp()))
        db.commit();return packages[0]
    except Exception:
        db.rollback()
        if batch:shutil.rmtree(batch.parent,ignore_errors=True)
        raise
