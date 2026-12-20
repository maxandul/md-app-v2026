"""Paged read models over canonical HR objects; no separately closable tasks."""
from datetime import date
from . import goal_queries, part_responsibilities, person_display

STATES = {'open':'Zu bearbeiten','waiting':'Warten auf Rückmeldung','done':'Verlauf','all':'Alle'}
# A return that only lacks the signed scan: nothing is due for HR, the manager has to send it.
RETURN_WAITING_ON = "({0}.scan_missing AND {0}.due_file='' AND NOT {0}.handoff_unclear AND NOT {0}.external_open)"
RETURN_WAITING = RETURN_WAITING_ON.format('s')
KINDS = ('Ziele','Rücklauf','PDF-Prüfung','Postfach','Gesprächsteil','Versand','Feedback','Stammdaten','Zuordnung','Durchlauf','SAP-Datei')
PART_LABELS = {'review':'Rückblick','outlook':'Ausblick','no_md':'Kein MD'}

def page(db, sql, params=(), *, number=1, size=25, order='1'):
    size = size if size in (25,50,100) else 25
    total = db.execute('SELECT COUNT(*) FROM ('+sql+')', params).fetchone()[0]
    pages = max(1,(total+size-1)//size)
    number = min(max(number or 1,1),pages)
    rows = [dict(r) for r in db.execute(sql+' ORDER BY '+order+' LIMIT ? OFFSET ?', [*params,size,(number-1)*size])]
    return dict(rows=rows,total=total,page=number,pages=pages,page_size=size)

def quoted(value):
    return "'"+value.replace("'","''")+"'"

def task_select(kind, target, record_id, title, subject, source, where='1=1', **fields):
    values=dict(kind=quoted(kind),target=quoted(target),record_id=record_id,title=quoted(title),
        subject=subject,context="''",stamp="''",due_date="''",state="'open'",cycle_id='NULL',
        manager_pn="''",person_number="''",org_unit="''",year='NULL')
    values.update(fields)
    return 'SELECT '+','.join(value+' AS '+key for key,value in values.items())+' FROM '+source+' WHERE '+where

def intake_groups(db):
    """Group of each evaluated open PDF intake under the return rules (``return_overview.group_of``).

    None at stage «Aus» or without the return rules: then every open intake stays «Zu bearbeiten».
    """
    from . import return_decisions, return_overview, return_requests
    if return_decisions.mode(db)=='off':return None
    entries=return_decisions.resolved_decisions(db)
    requests=return_requests.request_state(db)
    return {'entries':entries,'requests':requests,
            'groups':{entry.import_id:return_overview.group_of(entry,requests) for entry in entries}}

def intake_state(intakes, import_id):
    """'ready' for an intake the batch button takes over, 'waiting' for one asked for again, else 'open'."""
    from . import return_overview
    group=intakes['groups'].get(import_id) if intakes else None
    if group in return_overview.READY_GROUPS:return 'ready'
    if group==return_overview.REQUESTED:return 'waiting'
    return 'open'

def task_facts(db, template_paths=None):
    """What the task list needs beside SQL, computed once per request and never kept longer."""
    from .dispatch_summary import summary
    from .sap_export import inspect_sap_upload
    from .sap_overview import counts
    return {'template_paths':template_paths,'goal_states':{},'intakes':intake_groups(db),
            'sap':{c['id']:inspect_sap_upload(db,c['id']) for c in db.execute('SELECT id FROM cycles')},
            'master_data':counts(db),'dispatch':summary(db),'delivery':None}

def delivered_function(db, facts):
    """SQL ``hr_part_delivered(case_id,kind,manager_pn,status)``: the part reached today's manager.

    The rule of the reminders (``part_delivery.delivered``): returned, or an output
    confirmed as sent to the manager responsible today. The outputs are read once
    per request (``facts['delivery']``).
    """
    from . import part_delivery
    if facts.get('delivery') is None:
        facts['delivery']=part_delivery.outputs(db)
    outputs=facts['delivery']
    db.create_function('hr_part_delivered',4,lambda case_id,kind,manager,status:
        int(part_delivery.delivered(outputs.get((case_id,kind),()),manager,status)),deterministic=True)

# A part not returned yet: no current document of its case and kind.
PART_NOT_RETURNED = ("o.case_id IS NOT NULL AND o.document_kind IN ('review','outlook') AND NOT EXISTS(SELECT 1 FROM "
                     "official_documents d WHERE d.case_id=o.case_id AND d.document_kind=o.document_kind AND d.is_current=1)")

def part_delivered(db):
    """SQL of «the part reached the manager responsible today» (``delivered_function`` must be set).

    A Word file that came back proves the receipt as well, as for the reminders.
    """
    from . import word_returns
    word_back=' OR EXISTS(SELECT 1 FROM hr_word_returns w WHERE w.obligation_id=o.id)' if word_returns.available(db) else ''
    return '(hr_part_delivered(o.case_id,o.document_kind,o.manager_pn,o.status)'+word_back+')'

def feedback_function(db, facts):
    """SQL ``hr_feedback_state(cycle_id,manager_pn)``: 'open' when bundling the new feedbacks is due, else 'waiting'.

    Due as the page «Feedbacks» offers it: the collection of the manager is complete (the main
    button bundles only those), or the collection of the cycle is closed (later ones are filed
    one by one). An incomplete collection waits for more feedbacks; the bundling rules stay as
    they are. The collections are read once per cycle and request (``facts['feedback']``).
    """
    from . import feedback_workflow
    cache=facts.setdefault('feedback',{})
    closures=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_feedback_closures'").fetchone())
    def state(cycle_id,manager_pn):
        if cycle_id not in cache:
            closed=closures and db.execute('SELECT 1 FROM hr_feedback_closures WHERE cycle_id=?',(cycle_id,)).fetchone() is not None
            cache[cycle_id]={g['manager_pn']:closed or g['complete'] for g in feedback_workflow.collections(db,cycle_id)}
        return 'open' if cache[cycle_id].get(manager_pn,True) else 'waiting'
    db.create_function('hr_feedback_state',2,state)

def dispatch_tasks(facts):
    """At most three tasks of the current cycle (``dispatch_summary``): ready, held back, new people.

    Numbers and texts come from ``dispatch_summary``; nothing of the request enters the SQL.
    """
    from . import dispatch_summary as summary
    if not facts:return []
    cycle=str(int(facts['cycle_id']));subject=quoted('Durchlauf '+facts['label'])
    # Parts held back for a reason only the SAP data settles are no task in the app.
    rows=(('Versand','dispatch_ready',facts['documents'],summary.ready_text),
          ('Versand','dispatch_held',summary.held_in_app(facts),summary.held_in_app_text),
          ('Durchlauf','cycle_additions',facts['new_people'],summary.people_text))
    # The review year keeps the rows under the year filter of the task list.
    return [task_select(kind,target,cycle,text(facts),subject,'(SELECT 1)',cycle_id=cycle,year=str(int(facts['review_year'])))
            for kind,target,count,text in rows if count]

def dispatch_task_count(facts):
    """How many of the tasks of ``dispatch_tasks`` are of the kind «Versand»."""
    from . import dispatch_summary as summary
    return bool(facts and facts['documents'])+bool(facts and summary.held_in_app(facts))

def master_data_tasks(counts):
    """Tasks of the SAP comparison page: one per group with rows to decide, one for a file awaiting confirmation.

    The notice ``no_manager`` is no decision and no task. Codes and numbers come from
    ``sap_overview.counts``; nothing of the request enters the SQL.
    """
    from . import sap_overview
    statements=[task_select('Stammdaten','sap_group',quoted(code),sap_overview.TITLES[code],"'Stammdaten-Abgleich'",'(SELECT 1)',
                    context=quoted(f"{sap_overview.number(n)} {'Entscheid' if n==1 else 'Entscheide'}"))
                for code,n in counts['groups'].items() if n and code!=sap_overview.NO_MANAGER]
    if counts['waiting']:
        statements.append(task_select('Stammdaten','sap','b.id','Stammdaten-Datei wartet auf deine Bestätigung','b.original_filename',
            'hr_sap_batches b','b.id='+str(int(counts['waiting'])),stamp='b.created_at'))
    return statements

def task_query(db, template_paths=None, facts=None):
    facts=facts or task_facts(db,template_paths)
    cache=facts['goal_states']
    def state(source_id):
        if source_id not in cache:cache[source_id]=goal_queries.source_state(db,source_id,facts['template_paths'])
        return cache[source_id]
    db.create_function('hr_goal_state',1,state)
    intakes=facts['intakes']
    db.create_function('hr_intake_state',1,lambda import_id:intake_state(intakes,import_id))
    delivered_function(db,facts)
    feedback_function(db,facts)
    # Only what needs clarifying is a task; a cycle whose reviews are all ready waits for the export page.
    sap_cycles = [str(cycle_id) for cycle_id,rows in facts['sap'].items() if any(r['state']=='attention' for r in rows)]
    sap_where = 'c.id IN ('+','.join(sap_cycles)+')' if sap_cycles else '0=1'
    statements=[
        task_select('Ziele','goal','s.id','Ziele / Folgeaktion bearbeiten',
            "COALESCE(p.first_name||' '||p.last_name,s.original_filename)",
            'hr_goal_sources s JOIN hr_goal_revisions r ON r.source_id=s.id AND r.revision=s.revision LEFT JOIN employment_assignments e ON e.id=r.employment_id LEFT JOIN persons p ON p.person_number=e.person_number',
            state="CASE hr_goal_state(s.id) WHEN 'done' THEN 'done' WHEN 'waiting' THEN 'waiting' ELSE 'open' END",
            context='s.original_filename',stamp='s.created_at',person_number="COALESCE(e.person_number,'')",org_unit="COALESCE(e.org_unit,'')",year='r.goal_year'),
        task_select('Rücklauf','return','d.id','Nachweis / Ablage im Personaldossier bearbeiten',
            "p.first_name||' '||p.last_name",
            'hr_return_status s JOIN official_documents d ON d.id=s.document_id JOIN persons p ON p.person_number=d.employee_pn LEFT JOIN hr_resolved_obligations o ON o.id=d.document_obligation_id JOIN cycles c ON c.id=d.cycle_id',
            'd.is_current=1',
            context="CASE d.document_kind WHEN 'review' THEN 'Rückblick' ELSE 'Ausblick' END",
            state="CASE WHEN s.complete THEN 'done' WHEN "+RETURN_WAITING+" THEN 'waiting' ELSE 'open' END",
            stamp='d.received_at',due_date="COALESCE(o.due_date,'')",cycle_id='d.cycle_id',manager_pn='s.manager_pn',
            person_number='d.employee_pn',org_unit="COALESCE(o.form_org_unit,'')",
            year="CASE d.document_kind WHEN 'outlook' THEN c.outlook_year ELSE c.review_year END"),
        task_select('PDF-Prüfung','pdf','w.id','Eingang am Original prüfen','w.original_filename',
            'word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id',
            "w.status='pending' AND COALESCE(s.dismissed,0)=0 AND NOT EXISTS(SELECT 1 FROM hr_goal_origins g WHERE g.pdf_import_id=w.id)"
            +(" AND hr_intake_state(w.id)<>'ready'" if intakes else ''),
            state='hr_intake_state(w.id)' if intakes else "'open'",stamp='w.created_at'),
        task_select('Postfach','mail','m.id','Zusätzliche Mailanliegen prüfen','m.sender_email','inbound_mail_messages m',
            "(m.status='review_required' AND m.review_completed_at='') OR m.status='failed'",
            context='m.subject',stamp='m.received_at'),
        task_select('Gesprächsteil','part','o.id','Warten auf die Führungskraft',"o.first_name||' '||o.last_name",
            'hr_resolved_obligations o LEFT JOIN cycles c ON c.id=o.cycle_id',
            # We wait only for what reached the manager responsible today; the rest belongs to «Versand».
            OPEN_PART+' AND '+PART_NOT_RETURNED+' AND '+part_delivered(db),
            context="CASE o.document_kind WHEN 'review' THEN 'Rückblick fehlt' ELSE 'Ausblick fehlt' END",state="'waiting'",
            stamp='o.created_at',due_date='o.due_date',cycle_id='o.cycle_id',manager_pn='o.manager_pn',person_number='o.employee_pn',org_unit='o.form_org_unit',
            year="COALESCE(CAST(substr(o.assigned_period_end,1,4) AS INTEGER),CASE o.document_kind WHEN 'outlook' THEN c.outlook_year ELSE c.review_year END)"),
        task_select('Versand','dispatch','p.id','Word-Versand fortsetzen',"COALESCE(e.first_name||' '||e.last_name,p.manager_pn)",
            'word_dispatch_packages p LEFT JOIN word_mail_deliveries d ON d.package_id=p.id LEFT JOIN employees e ON e.pn=p.manager_pn JOIN cycles c ON c.id=p.cycle_id',
            # A regular package never handed to Outlook holds nothing; its parts are ready on «Versand».
            "p.discarded_at='' AND p.id=(SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id AND x.manager_pn=p.manager_pn AND x.discarded_at='')"
            " AND (d.id IS NOT NULL OR json_extract(p.manifest_json,'$.probation_request') IS NOT NULL OR json_extract(p.manifest_json,'$.redelivery') IS NOT NULL)",
            state="CASE WHEN d.status IN ('sent_confirmed','cancelled') THEN 'done' ELSE 'open' END",
            context="COALESCE(d.status,'prepared')",stamp='p.created_at',cycle_id='p.cycle_id',manager_pn='p.manager_pn',year='c.review_year'),
        task_select('Feedback','feedback','s.cycle_id','Feedback bündeln / Nachtrag prüfen',"e.first_name||' '||e.last_name",
            '(SELECT cycle_id,manager_pn,COUNT(*) AS n FROM word_feedback_submissions WHERE bundle_id IS NULL GROUP BY cycle_id,manager_pn) s JOIN employees e ON e.pn=s.manager_pn JOIN cycles c ON c.id=s.cycle_id',
            context="s.n||' geprüfte Eingänge'",cycle_id='s.cycle_id',manager_pn='s.manager_pn',year='c.review_year',
            state='hr_feedback_state(s.cycle_id,s.manager_pn)'),
        *master_data_tasks(facts['master_data']),
        *dispatch_tasks(facts.get('dispatch')),
        task_select('Zuordnung','unassigned','d.id','Ereignis einem Durchlauf zuordnen',"p.first_name||' '||p.last_name",
            'dialog_events d JOIN employment_assignments e ON e.id=d.employment_id JOIN persons p ON p.person_number=e.person_number',
            "d.cycle_id IS NULL AND d.status<>'cancelled'",stamp='d.created_at',person_number='e.person_number',org_unit='e.org_unit',year='d.review_year'),
        task_select('SAP-Datei','sap_export','c.id','SAP-Datei erstellen',"c.review_year||'/'||c.outlook_year",'cycles c',
            sap_where,
            stamp='c.created_at',cycle_id='c.id',year='c.review_year')
    ]
    from .feedback_workflow import available as feedback_available
    if feedback_available(db):
        statements.append(task_select('Feedback','feedback_action','h.action_id','Feedbackübergabe fortsetzen',
            "e.first_name||' '||e.last_name",'hr_feedback_handoffs h JOIN feedback_bundles b ON b.id=h.bundle_id JOIN employees e ON e.pn=b.manager_pn JOIN cycles c ON c.id=b.cycle_id',
            "h.status<>'staged'",context='b.filename',cycle_id='b.cycle_id',manager_pn='b.manager_pn',year='c.review_year'))
    from .case_requirements import available
    if available(db):
        statements.append(task_select('Gesprächsteil','probation_outlook','p.id','Ausblick fürs Restjahr nach Probezeit entscheiden',
            "p.first_name||' '||p.last_name",'hr_probation_outlook_options p',
            "p.decision IS NULL AND p.existing_case_id IS NULL",
            context="'Probezeitrückblick eingegangen; HR entscheidet über den Ausblick'",
            cycle_id='p.cycle_id',person_number='p.employee_pn',manager_pn='p.manager_pn',org_unit='p.form_org_unit',year="CAST(substr(p.probation_end,1,4) AS INTEGER)"))
    return ' UNION ALL '.join(statements)

def task_counts(db, *, template_paths=None, facts=None, today=None):
    """Tasks per (kind, state) exactly as ``work`` filters them; ``overdue``: with a past due date."""
    sql="SELECT kind,state,COUNT(*) AS n,SUM(due_date<>'' AND due_date<?) AS overdue FROM ("+task_query(db,template_paths,facts)+') GROUP BY kind,state'
    return {(r['kind'],r['state']):{'count':r['n'],'overdue':r['overdue'] or 0}
            for r in db.execute(sql,((today or date.today()).isoformat(),))}

def work(db, *, q='', state='open', kind='', year=None, org_unit='', manager='', due='', cycle_id=None, page_number=1, page_size=25, template_paths=None, facts=None):
    where=[];params=[]
    if state in ('open','waiting','done'):where.append('state=?');params.append(state)
    elif state!='all':raise ValueError('Unbekannte Arbeitsansicht.')
    if cycle_id:where.append('cycle_id=?');params.append(cycle_id)
    if kind:where.append('kind=?');params.append(kind)
    if q:where.append("subject||' '||context||' '||person_number LIKE ?");params.append('%'+q+'%')
    if year:where.append('year=?');params.append(year)
    if org_unit:where.append('org_unit=?');params.append(org_unit)
    if manager:
        where.append("EXISTS(SELECT 1 FROM employees m WHERE m.pn=manager_pn AND m.first_name||' '||m.last_name||' '||m.pn LIKE ?)");params.append('%'+manager+'%')
    if due=='overdue':where.append("state<>'done' AND due_date<>'' AND due_date<?");params.append(date.today().isoformat())
    elif due=='dated':where.append("due_date<>''")
    facts=facts or task_facts(db,template_paths)
    sql='SELECT * FROM ('+task_query(db,template_paths,facts)+')'+(' WHERE '+' AND '.join(where) if where else '')
    result=page(db,sql,params,number=page_number,size=page_size,order="CASE WHEN due_date<>'' THEN 0 ELSE 1 END,due_date,stamp,kind,record_id,manager_pn")
    from . import return_review
    for row in result['rows']:
        if row['target']=='return':
            row['title']=return_review.next_action(return_review.view(db,row['record_id'],include_history=False))
        elif row['target']=='goal':
            if row['record_id'] not in facts['goal_states']:
                facts['goal_states'][row['record_id']]=goal_queries.source_state(db,row['record_id'],template_paths)
            row['goal_state']=facts['goal_states'][row['record_id']]
            row['title']=goal_queries.LABELS[row['goal_state']]
    person_display.enrich(db,result['rows'])
    return result

def like(value):
    return value.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')

def person_search(db, q):
    """Every word matches: digits the start of the personnel number, else part of the first or last name.

    Both name orders and any letter case (``casefold``) match.
    """
    db.create_function('hr_fold',1,lambda value:(value or '').casefold(),deterministic=True)
    where=[];params=[]
    for word in q.split():
        if word.isdigit():where.append("p.person_number LIKE ? ESCAPE '\\'");params.append(like(word)+'%')
        else:where.append("hr_fold(p.first_name||' '||p.last_name) LIKE ? ESCAPE '\\'");params.append('%'+like(word.casefold())+'%')
    return where,params

# A part in the list and the file of a person: open while required, active and not yet complete.
OPEN_PART = "o.required=1 AND o.active=1 AND o.event_status<>'cancelled' AND o.status NOT IN ('complete','waived')"

def people(db, *, q='', org_unit='', state='open', role='', page_number=1, page_size=25):
    """Everyone in one list: own open parts and, for whoever is responsible for any part, those of the team.

    One statement for the page: the counts come from a single pass over the parts, never per row.
    """
    where,params=person_search(db,q)
    if org_unit:where.append('EXISTS(SELECT 1 FROM employment_assignments e WHERE e.person_number=p.person_number AND e.org_unit=?)');params.append(org_unit)
    if role=='manager':where.append('team.pn IS NOT NULL')
    if state=='open':where.append('(COALESCE(own.n,0)>0 OR COALESCE(team.n,0)>0)')
    sql="""WITH parts AS (SELECT o.employee_pn,o.manager_pn,("""+OPEN_PART+""") AS open FROM hr_resolved_obligations o
            WHERE o.document_kind IN ('review','outlook')),
        own AS (SELECT employee_pn AS pn,SUM(open) AS n FROM parts GROUP BY employee_pn),
        team AS (SELECT manager_pn AS pn,SUM(open) AS n FROM parts GROUP BY manager_pn)
        SELECT p.*,COALESCE(own.n,0) AS open_parts,team.pn IS NOT NULL AS leads,COALESCE(team.n,0) AS team_open
        FROM persons p LEFT JOIN own ON own.pn=p.person_number LEFT JOIN team ON team.pn=p.person_number"""+(' WHERE '+' AND '.join(where) if where else '')
    result=page(db,sql,params,number=page_number,size=page_size,order='last_name,first_name,person_number')
    person_display.enrich(db,result['rows'])
    return result

def team(db, pn):
    """The parts a person is responsible for: how many, for how many people, how many open."""
    row=db.execute("""SELECT COUNT(*) AS total,COUNT(DISTINCT o.employee_pn) AS people,COALESCE(SUM("""+OPEN_PART+"""),0) AS open
        FROM hr_resolved_obligations o WHERE o.manager_pn=? AND o.document_kind IN ('review','outlook')""",(pn,)).fetchone()
    # The newest cycle with feedbacks to this person, for the link to the collection.
    feedback=db.execute('''SELECT c.id FROM cycles c WHERE c.id IN (SELECT cycle_id FROM word_feedback_submissions WHERE manager_pn=?
        UNION SELECT cycle_id FROM feedback_bundles WHERE manager_pn=?) ORDER BY c.review_year DESC,c.id DESC LIMIT 1''',(pn,pn)).fetchone()
    return {**dict(row),'feedback':feedback[0] if feedback else None}

def person_actions(db, pn):
    """The open parts of a person the further actions of the file start from, newest first."""
    return [dict(r) for r in db.execute("""SELECT o.case_id,o.cycle_id,o.document_kind,o.event_type FROM hr_resolved_obligations o
        LEFT JOIN cycles c ON c.id=o.cycle_id WHERE o.employee_pn=? AND o.case_id IS NOT NULL AND o.document_kind IN ('review','outlook')
        AND o.required=1 AND o.active=1 AND o.event_status<>'cancelled' AND o.status='open'
        ORDER BY c.review_year DESC,o.id DESC""",(pn,))]

def parts(db, *, person='', manager='', year=None, state='open', kind='', org_unit='', page_number=1, page_size=25, newest=False):
    """Parts of a person or of a responsible manager; open ones first, or with ``newest`` the latest year first."""
    where=["o.document_kind IN ('review','outlook')"];params=[]
    for key,value in (('o.employee_pn',person),('o.manager_pn',manager),('o.document_kind',kind),('o.form_org_unit',org_unit)):
        if value:where.append(key+'=?');params.append(value)
    if state=='open':where.extend(["o.required=1","o.active=1","o.event_status<>'cancelled'","o.status NOT IN ('complete','waived')"])
    part_year="COALESCE(CAST(NULLIF(substr(o.assigned_period_end,1,4),'') AS INTEGER),CASE o.document_kind WHEN 'outlook' THEN c.outlook_year ELSE c.review_year END)"
    if year:
        where.append(part_year+"=?")
        params.append(year)
    sql="""SELECT o.*,c.review_year,c.outlook_year FROM hr_resolved_obligations o LEFT JOIN cycles c ON c.id=o.cycle_id WHERE """+' AND '.join(where)
    order="o.status IN ('complete','waived'),c.review_year DESC,o.last_name,o.first_name,o.assignment_number,o.id"
    if newest:order=part_year+" DESC,c.review_year DESC,o.document_kind='outlook' DESC,o.assignment_number,o.id DESC"
    result=page(db,sql,params,number=page_number,size=page_size,order=order)
    for row in result['rows']:
        row['part']=part_responsibilities.resolve(db,row['case_id'],row['document_kind']) if row['case_id'] else None
        from .word_returns import decorate
        decorate(db, row)
    person_display.enrich(db,result['rows'])
    return result

def handoffs(db, *, q='', state='open', year=None, page_number=1, page_size=25):
    sql="""WITH rows AS (
        SELECT d.id,d.document_kind AS kind,d.cycle_id,d.case_id,d.employee_pn AS pn,
        e.first_name||' '||e.last_name AS subject,d.received_at AS stamp,d.handoff_filename AS filename,
        CASE WHEN r.document_id IS NOT NULL THEN 'return' ELSE 'case' END AS target,
        CASE WHEN r.document_id IS NOT NULL THEN r.complete ELSE d.handoff_status='staged' END AS complete,
        COALESCE("""+RETURN_WAITING_ON.format('r')+""",0) AS waiting,
        CASE WHEN r.external_open THEN 'Externe Ablage klären' WHEN r.handoff_unclear THEN 'Unklare Ablage klären'
            WHEN r.due_file<>'' THEN 'Ablage offen'
            WHEN r.scan_missing THEN 'Wartet auf Scan («Scan erforderlich»)'
            WHEN r.locally_staged OR d.handoff_status='staged' THEN 'Im Personaldossier-Ausgang abgelegt' ELSE 'Ablage offen' END AS label,
        CASE d.document_kind WHEN 'outlook' THEN c.outlook_year ELSE c.review_year END AS year
        FROM official_documents d JOIN employees e ON e.pn=d.employee_pn JOIN cycles c ON c.id=d.cycle_id
        LEFT JOIN hr_return_status r ON r.document_id=d.id
        WHERE d.is_current=1 AND NOT EXISTS(SELECT 1 FROM hr_return_evidence x WHERE x.legacy_document_id=d.id)
        UNION ALL SELECT b.id,'feedback',b.cycle_id,'',b.manager_pn,e.first_name||' '||e.last_name,b.created_at,b.filename,
            'feedback_bundle',COALESCE(fh.status,'staged')='staged',0,CASE WHEN COALESCE(fh.status,'staged')='staged' THEN 'Im Personaldossier-Ausgang abgelegt' ELSE 'Ablage der Feedbacks offen' END,c.review_year FROM feedback_bundles b LEFT JOIN hr_feedback_handoffs fh ON fh.bundle_id=b.id
            JOIN employees e ON e.pn=b.manager_pn JOIN cycles c ON c.id=b.cycle_id
    ) SELECT * FROM rows WHERE 1=1"""
    params=[]
    if q:sql+=" AND subject||' '||pn||' '||filename LIKE ?";params.append('%'+q+'%')
    if year:sql+=' AND year=?';params.append(year)
    # A return that only lacks the scan waits for the manager; it is not open for HR (``RETURN_WAITING``).
    waiting=db.execute('SELECT COUNT(*) FROM ('+sql+') WHERE NOT complete AND waiting',params).fetchone()[0]
    if state=='open':sql+=' AND NOT complete AND NOT waiting'
    elif state=='waiting':sql+=' AND NOT complete AND waiting'
    elif state=='done':sql+=' AND complete'
    result=page(db,sql,params,number=page_number,size=page_size,order='complete,stamp DESC,kind,id')
    result['waiting']=waiting
    return result

def operational_counts(db, *, cycle_id=None, org_unit='', event_type=''):
    where=["o.required=1","o.active=1","o.event_status<>'cancelled'","o.document_kind IN ('review','outlook')"];params=[]
    for key,value in (('o.cycle_id',cycle_id),('o.form_org_unit',org_unit),('o.event_type',event_type)):
        if value:where.append(key+'=?');params.append(value)
    return [dict(r) for r in db.execute("""SELECT o.document_kind,o.form_org_unit,o.status,COUNT(*) AS count
        FROM hr_resolved_obligations o WHERE """+' AND '.join(where)+' GROUP BY o.document_kind,o.form_org_unit,o.status ORDER BY o.form_org_unit,o.document_kind,o.status',params)]
