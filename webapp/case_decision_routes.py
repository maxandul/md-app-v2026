"""Reviewed case decisions with session-bound, immutable previews."""
import hashlib
import secrets
from datetime import date
from itsdangerous import URLSafeTimedSerializer, BadSignature
from flask import Blueprint, current_app, request, session, render_template, redirect, url_for, flash, abort
from .db import get_db
from .goal_routes import protect, actor
from .part_routes import back_link
from .services import case_requirements as service, part_change_links, return_decisions

bp=Blueprint('case_work',__name__,url_prefix='/arbeit/fallentscheide')
bp.before_request(protect)


def render(name,**values):
    return render_template(name,active_nav='parts',back=back_link(),csrf_token=session['goal_csrf'],**values)


@bp.get('')
def index():
    from .services.hr_views import page
    result=page(get_db(),'''SELECT p.*,e.first_name||' '||e.last_name AS manager_name
        FROM hr_probation_outlook_options p LEFT JOIN employees e ON e.pn=p.manager_pn
        WHERE p.decision IS NULL AND p.existing_case_id IS NULL''',number=request.args.get('page',1,type=int),order='last_name,first_name,id')
    return render('case_decisions/index.html',**result)


def sign():return URLSafeTimedSerializer(current_app.secret_key,salt='md-case-requirement')


def proof(case_id,kind):
    value=sign().loads(request.form.get('decision_token',''),max_age=3600)
    if value['owner']!=session.get('case_decision_owner') or value['case_id']!=case_id or value['kind']!=kind:
        raise ValueError('Diese Vorschau gehört zu einer anderen Person, Auswahl oder Sitzung.')
    return value


def preview(case_id,kind,proposal,plan):
    token=sign().dumps({'owner':session['case_decision_owner'],'case_id':case_id,'kind':kind,'proposal':proposal,'fingerprint':plan['fingerprint'],'nonce':secrets.token_urlsafe(24)})
    if kind!='probation':part_change_links.enrich(get_db(),plan,back_link())
    return render('case_decisions/preview.html',plan=plan,token=token,kind=kind)


@bp.route('/<case_id>/<kind>/pflicht',methods=['GET','POST'])
def requirement(case_id,kind):
    db=get_db()
    try:value=service.context(db,case_id,kind)
    except ValueError:abort(404)
    session.setdefault('case_decision_owner',secrets.token_urlsafe(32))
    proposal=dict(action='restore' if value['requirement'] and value['requirement']['mode']=='waived' else 'waive',reason='',effective_date=date.today().isoformat())
    if request.method=='POST':
        try:
            if request.form.get('phase') in ('apply','edit'):
                saved=proof(case_id,kind);proposal=saved['proposal']
                if request.form['phase']=='edit':flash('Deine Eingaben stehen wieder zur Bearbeitung bereit. Gespeichert ist noch nichts.','info')
                if request.form['phase']=='apply':
                    if request.form.get('checked')!='yes':raise ValueError('Bitte den Fallentscheid und seine Auswirkungen bestätigen.')
                    service.apply(db,case_id,kind,**proposal,expected=saved['fingerprint'],request_key=hashlib.sha256(request.form['decision_token'].encode()).hexdigest(),user_id=actor())
                    return_decisions.after_change_in_app(db)
                    flash('Fallentscheid gespeichert. Es wurde keine Nachricht versandt. Frühere Unterlagen und Zustellungen bleiben erhalten.','success')
                    return redirect(url_for('case_work.requirement',case_id=case_id,kind=kind,back=back_link()))
            else:
                proposal={k:request.form.get(k,proposal[k]) for k in proposal}
                return preview(case_id,kind,proposal,service.plan(db,case_id,kind,**proposal))
        except (BadSignature,ValueError,KeyError,TypeError) as exc:db.rollback();flash(str(exc) or 'Vorschau abgelaufen. Bitte erneut prüfen.','error')
        value=service.context(db,case_id,kind)
    part_change_links.enrich(db,value,back_link())
    return render('case_decisions/requirement.html',context=value,proposal=proposal)


@bp.route('/<case_id>/probezeit-ausblick',methods=['GET','POST'])
def probation(case_id):
    db=get_db()
    try:value=service.probation_context(db,case_id)
    except ValueError as exc:flash(str(exc),'error');return redirect(url_for('case_work.index'))
    session.setdefault('case_decision_owner',secrets.token_urlsafe(32))
    source=value['source'];option=value['option']
    proposal=dict(outcome='requested',reason='',manager_pn=source['manager_pn'],period_start=option['proposed_start'],period_end=option['proposed_end'],due_date=option['proposed_end'],form_org_source=source['form_org_source'])
    if request.method=='POST':
        try:
            if request.form.get('phase') in ('apply','edit'):
                saved=proof(case_id,'probation');proposal=saved['proposal']
                if request.form['phase']=='edit':flash('Deine Eingaben stehen wieder zur Bearbeitung bereit. Gespeichert ist noch nichts.','info')
                if request.form['phase']=='apply':
                    if request.form.get('checked')!='yes':raise ValueError('Bitte den Entscheid zum Ausblick ausdrücklich bestätigen.')
                    target=service.decide_probation(db,case_id,**proposal,expected=saved['fingerprint'],request_key=hashlib.sha256(request.form['decision_token'].encode()).hexdigest(),user_id=actor())
                    flash('Ausblick angefordert. Als Nächstes die Unterlagen vorbereiten und zustellen.' if target else 'Wegfall des Restjahr-Ausblicks begründet. Es wurde kein Auftrag oder Versand angelegt.','success')
                    return redirect(url_for('case_work.probation',case_id=case_id,back=back_link()))
            else:
                proposal={k:request.form.get(k,proposal[k]) for k in proposal}
                return preview(case_id,'probation',proposal,service.probation_plan(db,case_id,**proposal))
        except (BadSignature,ValueError,KeyError,TypeError) as exc:db.rollback();flash(str(exc) or 'Vorschau abgelaufen. Bitte erneut prüfen.','error')
        value=service.probation_context(db,case_id)
    manager=db.execute('SELECT first_name,last_name,org_unit FROM employees WHERE pn=?',(proposal['manager_pn'],)).fetchone()
    target=(value['decision'] or {}).get('target_case_id') or value['option']['existing_case_id']
    target_row=db.execute('SELECT cycle_id FROM dialog_cases WHERE case_id=?',(target,)).fetchone() if target else None
    return render('case_decisions/probation.html',context=value,proposal=proposal,target=target,target_cycle_id=target_row['cycle_id'] if target_row else None,manager=manager)
