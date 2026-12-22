"""Part responsibility editing and navigation over existing cases."""
import json
from datetime import date
import secrets
import hashlib
from itsdangerous import URLSafeTimedSerializer,BadSignature
from urllib.parse import urlsplit
from flask import Blueprint,abort,current_app,flash,redirect,render_template,request,session,url_for
from markupsafe import Markup
from .db import get_db
from .goal_routes import protect,actor
from .services import part_responsibilities as parts,part_queries,reminders,part_actions,part_changes,part_change_links,part_standing,return_decisions

bp=Blueprint('parts',__name__,url_prefix='/arbeit/dialogteile')
bp.before_request(protect)


def back_link():
    value=request.values.get('back','');parsed=urlsplit(value)
    return value if not parsed.netloc and not parsed.scheme and '\\' not in value and parsed.path.startswith(('/start','/arbeit','/cycles/','/mitarbeitende','/fuehrungskraefte','/stammdaten/abgleich')) else url_for('parts.index')


def render(template,**values):
    return render_template(template,active_nav='parts',back=back_link(),csrf_token=session['goal_csrf'],**values)


def list_filters(values):
    result={k:values.get(k,'') for k in ('q','manager','kind','org_unit','due')}
    result['perspective']='managers' if values.get('perspective')=='managers' else 'people'
    result.update(state=values.get('state','open'),year=values.get('year',type=int),cycle_id=values.get('cycle_id',type=int),
        page=values.get('page',1,type=int),page_size=values.get('page_size',25,type=int))
    return result


def selection_owner():
    session.setdefault('part_selection_owner',secrets.token_urlsafe(32))
    return session['part_selection_owner']


@bp.get('')
def index():
    filters=list_filters(request.args)
    chosen=None
    if request.args.get('selection'):
        try:chosen=part_actions.selection(get_db(),request.args['selection'],selection_owner(),filters)
        except ValueError as exc:flash(str(exc),'error')
    return render('parts/index.html',filters=filters,selection=chosen,selected_cycle=get_db().execute('SELECT * FROM cycles WHERE id=?',(filters['cycle_id'],)).fetchone(),
        page_url=lambda p:url_for('parts.index',**{**filters,'page':p},selection=chosen['id'] if chosen else ''),
        **part_queries.listing(get_db(),**filters))


@bp.post('/auswahl')
def select_parts():
    filters=list_filters(request.form)
    chosen=None
    mode=request.form.get('mode','page')
    try:
        chosen=part_actions.select(get_db(),owner=selection_owner(),filters=filters,
            key=request.form.get('selection',''),revision=request.form.get('revision',0,type=int),
            mode='page' if mode=='preview' else mode,checked=request.form.getlist('part'))
        if mode=='preview':
            key=part_actions.preview(get_db(),owner=selection_owner(),selection_id=chosen['id'],revision=chosen['revision'],
                action=request.form.get('action'),new_due_date=request.form.get('new_due_date',''),
                reason=request.form.get('reason',''),sender_email=current_app.config['HR_MAILBOX_EMAIL'])
            back=url_for('parts.index',**filters,selection=chosen['id'])
            return redirect(url_for('parts.action_preview',key=key,back=back))
    except ValueError as exc:
        flash(str(exc),'error')
        return redirect(url_for('parts.index',**filters,selection=chosen['id'] if chosen else request.form.get('selection','')))
    filters['page']=request.form.get('next_page',filters['page'],type=int)
    count=len(chosen['ids'])
    flash({'all':f'Alle {count} gefilterten Rückblicke und Ausblicke ausgewählt.','clear':'Gesamte Auswahl aufgehoben.'}.get(mode,
        f"Auswahl gespeichert: {count} {'Rückblick oder Ausblick' if count==1 else 'Rückblicke und Ausblicke'} ausgewählt."),'success')
    return redirect(url_for('parts.index',**filters,selection=chosen['id']))


@bp.post('/vorschau')
def preview_action():
    try:
        key=part_actions.preview(get_db(),owner=selection_owner(),selection_id=request.form.get('selection',''),
            revision=request.form.get('revision',type=int),action=request.form.get('action'),
            new_due_date=request.form.get('new_due_date',''),reason=request.form.get('reason',''),
            sender_email=current_app.config['HR_MAILBOX_EMAIL'])
    except ValueError as exc:
        flash(str(exc),'error')
        return redirect(back_link())
    return redirect(url_for('parts.action_preview',key=key,back=back_link()))


@bp.route('/aktionen/<key>',methods=['GET','POST'])
def action_preview(key):
    try:batch=part_actions.view(get_db(),key,selection_owner())
    except ValueError:abort(404)
    if request.method=='POST':
        if request.form.get('checked')!='yes':
            flash('Bitte die Vorschau ausdrücklich prüfen und bestätigen.','error')
        elif current_app.config.get('HR_REVIEW_SANDBOX') and batch['plan']['action']=='reminder':
            abort(403,'HR-Test: Outlook-Zugriff bleibt gesperrt.')
        else:
            try:
                result=part_actions.execute(get_db(),key,owner=selection_owner(),
                    sender_email=current_app.config['HR_MAILBOX_EMAIL'],user_id=actor())
                summary=(str(result['changed'])+' Frist(en) geändert. ' if 'changed' in result else
                    str(result['created'])+' Entwurf/-entwürfe erstellt · '+str(result['failed'])+' fehlgeschlagen. ')
                flash(summary+result['message'],'error' if result.get('errors') else 'success')
            except ValueError as exc:flash(str(exc),'error')
        return redirect(url_for('parts.action_preview',key=key,back=back_link()))
    try:chosen=part_actions.selection(get_db(),batch['selection_id'],selection_owner())
    except ValueError:chosen=None
    def page_rows(excluded):
        rows=[r for r in batch['plan']['rows'] if bool(r['exclusion'])==excluded]
        key='excluded_page' if excluded else 'eligible_page'
        pages=max(1,(len(rows)+49)//50)
        page=min(max(request.args.get(key,1,type=int),1),pages)
        def href(number):
            args=request.args.to_dict();args[key]=number
            return url_for('parts.action_preview',key=batch['id'],**{k:v for k,v in args.items() if k!='key'})
        return dict(rows=rows[(page-1)*50:page*50],total=len(rows),page=page,pages=pages,page_url=href)
    from .services.reminders import blocking_pdfs
    pending_inputs=blocking_pdfs(get_db()) if batch['plan']['action']=='reminder' else []
    return render('parts/action_preview.html',batch=batch,selection=chosen,pending_inputs=pending_inputs,
        included=page_rows(False),excluded=page_rows(True))


def saved_message(db,case_id,kind):
    """The message after a saved assignment: what comes next for the part, with a link to it."""
    part=parts.resolve(db,case_id,kind)
    state=part_standing.dispatch_state(db,part)
    if state is None:
        return 'Gespeichert. Die bisherige Zuständigkeit dafür ist abgelöst; frühere Dateien und Versandnachweise bleiben erhalten. Für diesen Teil steht kein Versand an.'
    receiver=part['manager_name'] or 'die zuständige Führungskraft'
    step=('Sie sind für den Versand angehalten: '+state['held']+'.') if state['held'] else \
        ('Die Unterlagen für '+receiver+' gehen mit dem nächsten '+('Nachversand' if state['after_first'] else 'Versand')+' mit.')
    if state['held']:step='Die Unterlagen für '+receiver+' gehen noch nicht hinaus. '+step
    return Markup('Gespeichert. {} <a href="{}">Zum Versand</a>').format(step,url_for('dispatch_stages.index',cycle_id=part['cycle_id']))


def change_signer():return URLSafeTimedSerializer(current_app.secret_key,salt='md-part-change')


def change_proof(token,case_id,kind):
    proof=change_signer().loads(token,max_age=3600)
    if proof['owner']!=session.get('part_change_owner') or proof['case_id']!=case_id or proof['kind']!=kind:
        raise ValueError('Diese Vorschau gehört zu einer anderen Auswahl oder Sitzung.')
    return proof


@bp.route('/<case_id>/<kind>',methods=['GET','POST'])
def detail(case_id,kind):
    db=get_db()
    try:current=part_changes.context(db,case_id,kind)
    except ValueError:abort(404)
    part=current['part']
    session.setdefault('part_change_owner',secrets.token_urlsafe(32))
    values={k:part[k] for k in ('manager_pn','form_org_source','period_start','period_end')};values['reason']=''
    search=None
    def show_preview(proposal,revision):
        preview=part_changes.plan(db,case_id,kind=kind,expected_revision=revision,**proposal)
        token=change_signer().dumps({'owner':session['part_change_owner'],'case_id':case_id,'kind':kind,
            'revision':part['responsibility_revision'],'proposal':proposal,'fingerprint':preview['fingerprint'],'nonce':secrets.token_urlsafe(24)})
        part_change_links.enrich(db,preview,url_for('parts.detail',case_id=case_id,kind=kind,back=back_link()))
        return render('parts/change_preview.html',plan=preview,token=token,followup=part_changes.followup(db,preview))
    if request.method=='POST':
        action=request.form.get('action','preview')
        try:
            if action in ('apply','edit','refresh'):
                proof=change_proof(request.form.get('change_token',''),case_id,kind)
                values=proof['proposal']
                if action=='refresh':
                    flash('Aktuellen Stand neu eingelesen. Bitte diese Vorschau erneut prüfen.','info')
                    return show_preview(values,part['responsibility_revision'])
                if action=='edit':flash('Deine Eingaben stehen unter «Weitere Aktionen» wieder zur Bearbeitung bereit. Gespeichert ist noch nichts.','info')
                if action=='apply':
                    # The signed proof and the fingerprint of the shown preview are the confirmation; no tick box.
                    event_id=parts.assign(db,case_id,kind=kind,expected_revision=proof['revision'],user_id=actor(),
                        expected_change_context=proof['fingerprint'],change_request=hashlib.sha256(request.form['change_token'].encode()).hexdigest(),**values)
                    return_decisions.after_change_in_app(db)
                    flash(saved_message(db,case_id,kind),'success')
                    return redirect(url_for('parts.detail',case_id=case_id,kind=kind,back=back_link(),changed=event_id))
            elif action=='search':
                # The fields under «Mehr» keep what was entered; the manager is chosen from the hits.
                values={**{k:request.form.get(k) or v for k,v in values.items()},'manager_pn':part['manager_pn']}
                revision=request.form.get('revision',type=int)
                try:search=part_changes.manager_search(db,request.form.get('manager_query',''),part['manager_pn'])
                except ValueError as exc:search={'query':'','error':str(exc)}
                if len(search.get('rows',()))==1 and not search['more']:
                    return show_preview({**values,'manager_pn':search['rows'][0]['pn']},revision)
                search['revision']=revision
            elif action=='preview':
                values={k:request.form.get(k,'') for k in values}
                return show_preview(values,request.form.get('revision',type=int))
            else:raise ValueError('Unbekannte Änderungsaktion.')
        except (BadSignature,KeyError,TypeError,ValueError) as exc:flash(str(exc) or 'Vorschau abgelaufen. Bitte neu prüfen.','error')
        current=part_changes.context(db,case_id,kind);part=current['part']
    history=part_changes.history(db,case_id,kind)
    chosen=db.execute("SELECT first_name||' '||last_name FROM employees WHERE pn=?",(values['manager_pn'],)).fetchone() \
        if values['manager_pn']!=part['manager_pn'] else None
    changed_event=next((r for r in history if r['id']==request.args.get('changed',type=int)),None)
    pending=[r for r in current['effects']['reminders'] if r['status'] in ('prepared','draft_created','failed') and not r['resolution']]
    from .services.word_returns import decorate
    word_state = {'id': part['obligation_id']}
    decorate(db, word_state)
    part.update({k:v for k,v in word_state.items() if k != 'id'})
    part_change_links.enrich(db,current,request.full_path)
    from .services import case_requirements
    requirement=case_requirements.override(db,part['obligation_id'])
    probation_option=db.execute('SELECT case_id,decision FROM hr_probation_outlook_options WHERE case_id=?',(case_id,)).fetchone() if case_requirements.available(db) else None
    from .services import part_documents
    return render('parts/detail.html',today=date.today().isoformat(),dispatch=part_standing.dispatch_state(db,part),documents=part_documents.documents(db,case_id,kind),declined=part_documents.declined(db,case_id,kind),requirement=requirement,early_exit=case_requirements.early_exit(part),probation_option=probation_option,part=part,context=current,values=values,search=search,chosen_manager=chosen[0] if chosen else '',
        history=history,pending_reminders=pending,changed_event=changed_event,
        additions=[json.loads(r[0]) for r in db.execute("SELECT details_json FROM hr_goal_events WHERE action='additional_conversation_created' AND case_id=? ORDER BY id DESC",(case_id,))])


@bp.post('/erinnerung/<int:reminder_id>')
def resolve_reminder(reminder_id):
    try:reminders.resolve_reminder(get_db(),reminder_id,outcome=request.form.get('outcome'),reason=request.form.get('reason',''),checked=request.form.get('checked')=='yes',user_id=actor())
    except ValueError as exc:flash(str(exc),'error')
    else:flash('Tatsächlicher Erinnerungsstand dokumentiert.','success')
    return redirect(back_link())


@bp.route('/<case_id>/zusaetzlich',methods=['GET','POST'])
def additional(case_id):
    from .services import additional_conversations as additions
    db=get_db()
    try:context=additions.context(db,case_id)
    except ValueError as exc:flash(str(exc),'error');return redirect(back_link())
    first=context['parts'][0]['part']
    session.setdefault('additional_owner',secrets.token_urlsafe(32))
    signer=URLSafeTimedSerializer(current_app.secret_key,salt='md-additional-conversation')
    values=dict(manager_pn=first['manager_pn'],event_type='interim',required_scope='review_only',
        period_start=first['period_start'],period_end=first['period_end'],review_due_date='',outlook_due_date='',
        form_org_source='employee',disposition='',reason='')
    if request.method == 'GET' and request.args.get('type') == 'probation_review':
        employment = context['employment']
        outlook = next((c['part'] for c in context['parts']
                        if c['part']['kind'] == 'outlook' and c['part']['required']), first)
        values.update(event_type='probation_review', disposition='keep', manager_pn=outlook['manager_pn'],
                      period_start=employment['entry_date'], period_end=employment['probation_end'])

    def preview():
        plan=additions.plan(db,case_id,values)
        token=signer.dumps({'owner':session['additional_owner'],'case_id':case_id,'proposal':values,
            'fingerprint':plan['fingerprint'],'nonce':secrets.token_urlsafe(24)})
        for c in plan['parts']:part_change_links.enrich(db,c,back_link())
        return render('parts/additional_preview.html',plan=plan,token=token,types=additions.TYPES,scopes=additions.SCOPES)
    if request.method=='POST':
        action=request.form.get('action','preview')
        try:
            if action in ('apply','edit','refresh'):
                proof=signer.loads(request.form.get('change_token',''),max_age=3600)
                if proof['owner']!=session['additional_owner'] or proof['case_id']!=case_id:raise ValueError('Diese Vorschau gehört zu einer anderen Sitzung oder Person.')
                values=proof['proposal']
                if action=='refresh':
                    flash('Aktuellen Stand neu eingelesen. Bitte diese Vorschau erneut prüfen.','info')
                    return preview()
                if action=='edit':flash('Deine Eingaben stehen wieder zur Bearbeitung bereit. Gespeichert ist noch nichts.','info')
                if action=='apply':
                    if request.form.get('checked')!='yes':raise ValueError('Bitte den neuen Auftrag und die Entscheidung zum bisherigen Auftrag prüfen.')
                    new_id=additions.apply(db,case_id,values,expected=proof['fingerprint'],
                        request_key=hashlib.sha256(request.form['change_token'].encode()).hexdigest(),user_id=actor())
                    return_decisions.after_change_in_app(db)
                    flash('Gespräch angelegt. Es wurde nichts versandt; die Unterlagen erstellst du in der Akte.','success')
                    return redirect(url_for('parts.additional_result',case_id=case_id,new_case_id=new_id,back=back_link()))
            elif action=='preview':
                values={k:request.form.get(k,'') for k in values}
                return preview()
            else:raise ValueError('Unbekannte Aktion.')
        except (BadSignature,ValueError,KeyError,TypeError) as exc:flash(str(exc) or 'Vorschau abgelaufen. Bitte neu prüfen.','error')
    for c in context['parts']:part_change_links.enrich(db,c,back_link())
    manager=db.execute('SELECT first_name,last_name,org_unit FROM employees WHERE pn=?',(values['manager_pn'],)).fetchone()
    return render('parts/additional.html',context=context,values=values,types=additions.TYPES,scopes=additions.SCOPES,
        manager_label=(manager['first_name']+' '+manager['last_name']+' · '+manager['org_unit']) if manager else 'Auswahl erneut prüfen')


@bp.get('/<case_id>/zusaetzlich/<new_case_id>')
def additional_result(case_id,new_case_id):
    row=get_db().execute("SELECT details_json FROM hr_goal_events WHERE case_id=? AND action='additional_conversation_created' AND json_extract(details_json,'$.new_case_id')=?",(case_id,new_case_id)).fetchone()
    if not row:abort(404)
    details=json.loads(row[0])
    return render('parts/additional_result.html',details=details,new_parts=parts.case_parts(get_db(),new_case_id))
