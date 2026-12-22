"""Read-only entry points for the consolidated HR workspace."""
import json
from urllib.parse import urlsplit
from flask import Blueprint, abort, current_app, render_template, request, url_for, redirect, flash
from .db import get_db
from .goal_routes import protect
from .services import hr_views as views
from .services.dialog_events import EVENT_TYPE_LABELS

bp=Blueprint('hr',__name__)
bp.before_request(protect)

def filters(*names):
    result={key:request.args.get(key,'').strip() for key in names}
    result.update(page_number=request.args.get('page',1,type=int),page_size=request.args.get('page_size',25,type=int))
    return result

def year_filter(values):
    values['year']=request.args.get('year',type=int)
    return values

def back_link(default):
    value=request.args.get('back','');parsed=urlsplit(value)
    return value if value.startswith('/') and not value.startswith('//') and '\\' not in value and not parsed.netloc and not parsed.scheme else default

def render(template, data, **values):
    def page_url(number):
        args=request.args.to_dict();args['page']=number
        return url_for(request.endpoint,**{**args,**request.view_args})
    def filter_url(**updates):
        args=request.args.to_dict();args.update(updates);args.pop('page',None)
        return url_for(request.endpoint,**{**args,**request.view_args})
    return render_template(template,**data,states=views.STATES,page_url=page_url,filter_url=filter_url,**values)

def task_link(row):
    target=row['target'];key=row['record_id']
    if target=='goal':
        if row.get('goal_state') not in ('review','withdrawal','done'):
            source=get_db().execute('SELECT r.status FROM hr_goal_sources s JOIN hr_goal_revisions r ON r.source_id=s.id AND r.revision=s.revision WHERE s.id=?',(key,)).fetchone()
            if source['status']=='confirmed':return url_for('goal_work.outputs',source=key,back=request.full_path)
        return url_for('goal_work.source',source_id=key,back=request.full_path)
    if target=='return':return url_for('return_work.detail',document_id=key,back=request.full_path)
    if target=='pdf':return url_for('main.word_pdf_review',import_id=key)
    if target=='mail':return url_for('main.returns_overview',mail_q=row['context'],mail_status='all')+'#postfach'
    if target=='sap':return url_for('sap_work.index',batch_id=key)
    if target=='sap_group':return url_for('sap_work.index',_anchor='gruppe-'+key)
    if target=='unassigned':return url_for('main.dialogs',unassigned='yes')
    if target=='probation_outlook':
        part=get_db().execute('SELECT case_id FROM hr_resolved_obligations WHERE id=?',(key,)).fetchone()
        return url_for('case_work.probation',case_id=part['case_id'],back=request.full_path)
    if target=='part':
        part=get_db().execute('SELECT case_id,document_kind FROM hr_resolved_obligations WHERE id=?',(key,)).fetchone()
        return url_for('parts.detail',case_id=part['case_id'],kind=part['document_kind'],back=request.full_path)
    if target=='feedback_action':return url_for('year_end.action',action_id=row['record_id'])
    if target=='feedback':return url_for('year_end.feedback',cycle_id=row['cycle_id'],mode='individual',manager_pn=row['manager_pn'])
    if target=='sap_export':return url_for('export_work.export',cycle_id=row['cycle_id'])
    if target in ('dispatch_ready','dispatch_held'):return url_for('dispatch_stages.index',cycle_id=row['cycle_id'])
    if target=='cycle_additions':return url_for('hr.cycle_plan',cycle_id=row['cycle_id'],_anchor='neue-personen')
    if target=='dispatch':
        # Probation requests and repeated deliveries keep their own page; the regular dispatch is «Versand».
        package=get_db().execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?',(key,)).fetchone()
        manifest=json.loads(package['manifest_json']) if package else {}
        if manifest.get('probation_request') or manifest.get('redelivery'):
            return url_for('main.dispatch_package',package_id=key,back=request.full_path)
        return url_for('dispatch_stages.index',cycle_id=row['cycle_id'])
    return url_for('dispatch_stages.entry',cycle_id=row['cycle_id'])

@bp.get('/start')
def start():
    from .services import today
    paths=current_app.config['WORD_TEMPLATE_PATHS']
    blocks=today.overview(get_db(),template_paths=paths)
    data=views.work(get_db(),state='open',page_size=25,template_paths=paths,facts=blocks['facts'])
    for row in data['rows']:row['href']=task_link(row)
    return render_template('hr/start.html',active_nav='start',blocks=blocks['blocks'],**data)

@bp.get('/daten')
def data_hub():
    """What can be made or filed here, with the counts the task list already knows."""
    from .services.cycles import default_cycle
    from .services.sap_export import inspect_sap_upload
    db=get_db();cycle_id=default_cycle(db)
    cycle=db.execute('SELECT review_year,outlook_year FROM cycles WHERE id=?',(cycle_id,)).fetchone() if cycle_id else None
    counts=dict(sap=sum(r['state']=='ready' for r in inspect_sap_upload(db,cycle_id)) if cycle_id else 0,
        handoffs=views.handoffs(db,state='open')['total'],
        # As the task «Feedback bündeln»: one per cycle and manager with checked feedbacks not yet bundled.
        feedback=db.execute('SELECT COUNT(*) FROM (SELECT 1 FROM word_feedback_submissions WHERE bundle_id IS NULL GROUP BY cycle_id,manager_pn)').fetchone()[0])
    return render_template('hr/data.html',active_nav='data',counts=counts,cycle=cycle)

@bp.get('/arbeit')
def work():
    args=year_filter(filters('q','kind','org_unit','manager','due'));args['state']=request.args.get('state','open')
    args['cycle_id']=request.args.get('cycle_id',type=int)
    try:data=views.work(get_db(),template_paths=current_app.config['WORD_TEMPLATE_PATHS'],**args)
    except ValueError:abort(400,'Unbekannte Arbeitsansicht.')
    for row in data['rows']:row['href']=task_link(row)
    return render('hr/work.html',data,active_nav='work',filters=args,kinds=views.KINDS)

def person_filters():
    args=filters('q','org_unit','role');args['state']=request.args.get('state','open')
    if args['role']!='manager':args['role']=''
    return args

@bp.get('/mitarbeitende')
def people():
    args=person_filters()
    return render('hr/directory.html',views.people(get_db(),**args),active_nav='people',filters=args)

@bp.get('/suche')
def search():
    """The search in the header: one person opens directly, several or none show the list."""
    args=person_filters();args['state']=request.args.get('state','all')
    if not args['q']:return redirect(url_for('hr.people'))
    data=views.people(get_db(),**args)
    if data['total']==1:return redirect(url_for('hr.person',pn=data['rows'][0]['person_number']))
    return render('hr/directory.html',data,active_nav='people',filters=args,searched=True)

@bp.get('/fuehrungskraefte')
def managers():
    """Former list of managers: the list of people, managers only."""
    kept={key:request.args[key] for key in ('q','state','page') if request.args.get(key)}
    return redirect(url_for('hr.people',role='manager',**kept))

@bp.get('/mitarbeitende/<pn>')
def person(pn):
    """The file of a person: reviews and outlooks, the team if responsible for any, returns and, on request, the history."""
    from .services import intake_views, part_standing, person_display, person_history
    db=get_db()
    subject=(db.execute('SELECT person_number,first_name,last_name FROM persons WHERE person_number=?',(pn,)).fetchone()
             or db.execute('SELECT pn AS person_number,first_name,last_name FROM employees WHERE pn=?',(pn,)).fetchone())
    if not subject:abort(404)
    args=request.args.to_dict()
    def here(**updates):
        values={**args,**updates};values.pop('back',None)
        anchor=values.pop('_anchor',None)
        return url_for('hr.person',pn=pn,_anchor=anchor,**{k:v for k,v in values.items() if v not in (None,'')})
    size=request.args.get('page_size',25,type=int)
    # Views: '' (default) open parts with the done ones folded, 'all' every part in one table, 'open' open parts only.
    state=request.args.get('state','');state=state if state in ('open','all') else ''
    own_filters=dict(year=request.args.get('year',type=int),state=state)
    own=views.parts(db,person=pn,page_number=request.args.get('page',1,type=int),page_size=size,newest=True,
                    year=own_filters['year'],state=state or 'all')
    team=views.team(db,pn)
    team_rows=views.parts(db,manager=pn,state='all',page_number=request.args.get('team_page',1,type=int),page_size=size) if team['total'] else None
    assignments=db.execute('SELECT * FROM employment_assignments WHERE person_number=? ORDER BY assignment_number',(pn,)).fetchall()
    contexts={}
    for context in person_display.enrich(db,[{'person_number':pn}])[0]['current_contexts']:
        contexts.setdefault(context['id'],[]).append(context)
    open_parts=views.person_actions(db,pn)
    history=request.args.get('verlauf',type=int)
    from datetime import date
    from .services import part_documents
    returns=intake_views.returns(db,person=pn,state='all',newest=True)['rows'][:10]
    for row in returns:  # only the signed scan is missing: the manager has to send it, nothing to do for HR
        row['waiting']=bool(row['scan_missing'] and not row['due_file'] and not row['handoff_unclear'] and not row['external_open'])
    return render_template('hr/person.html',today=date.today().isoformat(),active_nav='people',subject=subject,pn=pn,own=own,own_filters=own_filters,team=team,team_rows=team_rows,
        with_documents=part_documents.present(db,[row['case_id'] for row in own['rows']]),
        assignments=assignments,contexts=contexts,newest=open_parts[0] if open_parts else None,
        outlook=next((r for r in open_parts if r['document_kind']=='outlook'),None),
        returns=returns,standing=part_standing.cycle_parts(db,pn),
        history=person_history.entries(db,pn,page=history) if history else None,
        event_labels=EVENT_TYPE_LABELS,here=here,back=back_link(url_for('hr.people')))

@bp.get('/fuehrungskraefte/<pn>')
def manager(pn):
    """Former page of a manager: the file of the person, at the team."""
    kept={'back':request.args['back']} if request.args.get('back') else {}
    return redirect(url_for('hr.person',pn=pn,_anchor='team',**kept))

@bp.get('/arbeit/feedback')
def feedback():
    """Former list of all feedback collections: the feedbacks of the cycle of ``year`` or the default cycle."""
    from .year_end_routes import default_cycle
    cycle_id=default_cycle(get_db(),request.args.get('year',type=int))
    return redirect(url_for('year_end.feedback',cycle_id=cycle_id) if cycle_id else url_for('hr.cycle_plan'))

@bp.get('/arbeit/uebergaben')
def handoffs():
    args=year_filter(filters('q'));args['state']=request.args.get('state','open')
    data=views.handoffs(get_db(),**args)
    for row in data['rows']:
        if row['target']=='return':row['href']=url_for('return_work.detail',document_id=row['id'],back=request.full_path)
        elif row['target']=='feedback_bundle':row['href']=url_for('main.feedback_bundle_download',bundle_id=row['id'])
        elif row['kind'] in ('review','outlook'):row['href']=url_for('parts.detail',case_id=row['case_id'],kind=row['kind'],back=request.full_path,_anchor='dokumente')
        else:row['href']=url_for('hr.person',pn=row['pn'],back=request.full_path,_anchor='rueckblicke')
    return render('hr/handoffs.html',data,active_nav='handoffs',filters=args)


@bp.route('/durchlauf',methods=['GET','POST'])
def cycle_plan():
    from datetime import date
    from .services import planning_views
    from .services.cycles import CLOSED, create_cycle, cycle_phase, phase_labels
    from .auth import audit
    db=get_db()
    imports=db.execute('SELECT * FROM sap_imports ORDER BY id DESC LIMIT 1').fetchone()
    if request.method=='POST':
        year=request.form.get('review_year',type=int)
        existing=db.execute('SELECT id FROM cycles WHERE review_year=?',(year,)).fetchone()
        if existing:
            flash('Dieser Durchlauf besteht bereits. Setze ihn hier fort.','info')
            return redirect(url_for('hr.cycle_plan',cycle_id=existing[0]))
        try:
            if not imports or request.form.get('sap_import_id',type=int)!=imports['id']:
                raise ValueError('Der übernommene Datenstand hat sich geändert oder fehlt. Bitte erneut prüfen.')
            if year is None:raise ValueError('Bitte ein gültiges Rückblickjahr angeben.')
            cycle_id=create_cycle(db,review_year=year,sap_import_id=imports['id'])
        except ValueError as exc:
            flash(str(exc),'error');return redirect(url_for('hr.cycle_plan',new='yes'))
        audit('cycle_created','cycle',str(cycle_id),review_year=year)
        flash('Durchlauf eröffnet. Prüfe jetzt Rückblicke, Ausblicke und Fristen. Es wurden noch keine Vorlagen versandt.','success')
        return redirect(url_for('hr.cycle_plan',cycle_id=cycle_id))
    cycles=db.execute('SELECT * FROM cycles ORDER BY review_year DESC,id DESC').fetchall()
    requested=request.args.get('cycle_id',type=int)
    cycle=next((c for c in cycles if c['id']==requested),None) if requested else next((c for c in cycles if c['status']!=CLOSED),cycles[0] if cycles else None)
    if requested and not cycle:abort(404)
    if request.args.get('new')=='yes':cycle=None
    from .services import cycle_additions as proposals, dispatch_summary, today
    # The numbers of «Heute», computed once: the cycle page shows the same, never its own.
    state=today.overview(db,template_paths=current_app.config['WORD_TEMPLATE_PATHS'])
    current=state['facts']['dispatch']
    dispatch=current if cycle and current and current['cycle_id']==cycle['id'] else dispatch_summary.for_cycle(db,cycle)
    additions=proposals.proposal(db,cycle['id']) if dispatch and dispatch['after_first'] else []
    by_app=proposals.by_app(db,cycle['id']) if cycle else []
    shown={item['key']:item['count'] for block in state['blocks'] for item in block['lines']}
    def count(*keys):return sum(shown.get(key,0) for key in keys)
    key=cycle['id'] if cycle else None
    returns=dict(decide=count('exceptions','pdf','unevaluated'),waiting=count('parts'),requested=count('requested'),
        ready=count('accepted','clarified'),remind=count(f'reminders:{key}'))
    sap=dict(ready=count(f'sap_ready:{key}'),attention=count(f'sap_attention:{key}'))
    closure=db.execute('SELECT * FROM workflow_cycle_closures WHERE cycle_id=?',(cycle['id'],)).fetchone() if cycle and cycle['status']==CLOSED else None
    return render_template('hr/cycle_plan.html',active_nav='cycle',cycle=cycle,cycles=cycles,latest_import=imports,
        phases=phase_labels(db,cycles),phase=cycle_phase(db,cycle) if cycle else None,closure=closure,
        counts=planning_views.cycle_progress(db,cycle['id'],state['facts']) if cycle else None,master_data=state['facts']['master_data'],
        dispatch=dispatch,additions=additions,by_app=by_app,returns=returns,sap=sap,
        ready_text=dispatch_summary.ready_text,held_text=dispatch_summary.held_text,
        now_year=request.args.get('year',date.today().year,type=int))

@bp.post('/durchlauf/<int:cycle_id>/neue-personen')
def cycle_additions(cycle_id):
    """New people after the first dispatch: all shown taken up, or all shown not taken up;
    or one person the app took up withdrawn («Doch nicht aufnehmen»)."""
    from .goal_routes import actor
    from .services import cycle_additions as service
    db=get_db()
    if not db.execute('SELECT 1 FROM cycles WHERE id=?',(cycle_id,)).fetchone():abort(404)
    action=request.form.get('action','')
    keys=request.form.getlist('person')
    try:
        if action=='add':
            count=service.take_up(db,cycle_id,keys,user_id=actor())
            flash(f"{count} {'Person' if count==1 else 'Personen'} in den Durchlauf aufgenommen. Ihre Unterlagen gehen mit dem nächsten Versand mit.",'success')
        elif action=='decline':
            count=service.decline(db,cycle_id,keys,user_id=actor())
            flash(f"{count} {'Person wird' if count==1 else 'Personen werden'} nicht aufgenommen und nicht mehr vorgeschlagen.",'success')
        elif action=='withdraw' and len(keys)==1:
            name=service.withdraw(db,cycle_id,keys[0],user_id=actor())
            flash(f'{name} ist nicht mehr im Durchlauf. Die Unterlagen werden nicht versandt, und die App nimmt die Person nicht wieder auf. Es steht nichts weiter an.','success')
            return redirect(url_for('hr.cycle_plan',cycle_id=cycle_id,_anchor='von-der-app'))
        else:abort(400)
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect(url_for('hr.cycle_plan',cycle_id=cycle_id,_anchor='neue-personen'))


@bp.post('/durchlauf/<int:cycle_id>/wieder-oeffnen')
def cycle_reopen(cycle_id):
    """Opens a closed cycle again; its phase follows its data again, the closure record stays."""
    from .auth import audit
    from .services.cycles import reopen_cycle
    try:reopen_cycle(get_db(),cycle_id=cycle_id)
    except LookupError:abort(404)
    except ValueError as exc:flash(str(exc),'error')
    else:
        audit('cycle_reopened','cycle',str(cycle_id))
        flash('Durchlauf wieder geöffnet. Die Phase richtet sich wieder nach Versand und Rückläufen.','success')
    return redirect(url_for('hr.cycle_plan',cycle_id=cycle_id))
