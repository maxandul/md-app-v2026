"""Review an explicit request before creating probation cases and their delivery."""
import hashlib
import json
import secrets
from pathlib import Path
from itsdangerous import URLSafeTimedSerializer,BadSignature
from flask import Blueprint,current_app,request,session,render_template,redirect,url_for,flash,abort
from .db import get_db
from .goal_routes import protect,actor
from .part_routes import back_link
from .services import probation_requests as service

bp=Blueprint('probation_requests',__name__,url_prefix='/arbeit/probezeitanfragen')
bp.before_request(protect)


def signer():return URLSafeTimedSerializer(current_app.secret_key,salt='md-probation-request')


@bp.route('/<case_id>',methods=['GET','POST'])
def index(case_id):
    db=get_db()
    try:value=service.context(db,case_id)
    except ValueError as exc:flash(str(exc),'error');return redirect(back_link())
    session.setdefault('probation_request_owner',secrets.token_urlsafe(32))
    proposal=service.defaults(value);preview=None;token=''
    try:
        if request.method=='POST':
            if request.form.get('action')=='apply':
                saved=signer().loads(request.form.get('request_token',''),max_age=3600)
                if saved['owner']!=session['probation_request_owner'] or saved['case_id']!=case_id:
                    raise ValueError('Die Vorschau gehört zu einer anderen Sitzung oder einem anderen Gespräch.')
                proposal=saved['proposal']
                if request.form.get('checked')!='yes':raise ValueError('Bitte Anfrage, Unterlagen und Empfänger ausdrücklich prüfen.')
                id=service.apply(db,case_id,proposal,expected=saved['fingerprint'],request_key=hashlib.sha256(request.form['request_token'].encode()).hexdigest(),
                    template_paths=current_app.config['WORD_TEMPLATE_PATHS'],output_dir=Path(current_app.config['STORAGE_ROOT'])/'word_dispatch',user_id=actor())
                flash('Probezeitanfrage vorbereitet. Die Unterlagen sind gespeichert; zugestellt ist noch nichts.','success')
                return redirect(url_for('probation_requests.result',request_id=id,back=back_link()))
            proposal={key:request.form.get(key,'') for key in proposal}
            preview=service.plan(db,case_id,proposal,current_app.config['WORD_TEMPLATE_PATHS'])
            token=signer().dumps(dict(owner=session['probation_request_owner'],case_id=case_id,proposal=proposal,fingerprint=preview['fingerprint'],nonce=secrets.token_urlsafe(24)))
    except (BadSignature,ValueError,KeyError,TypeError,OSError) as exc:
        db.rollback();flash(str(exc) or 'Vorschau abgelaufen. Bitte erneut prüfen.','error')
    manager=db.execute('SELECT first_name,last_name,org_unit FROM employees WHERE pn=?',(proposal['manager_pn'],)).fetchone()
    return render_template('probation_requests/request.html',active_nav='parts',context=value,proposal=proposal,preview=preview,request_token=token,
        csrf_token=session['goal_csrf'],back=back_link(),manager_label=(manager['first_name']+' '+manager['last_name']+' · '+manager['org_unit']) if manager else 'Auswahl prüfen')


@bp.route('/vorgaenge/<int:request_id>',methods=['GET','POST'])
def result(request_id):
    db=get_db();record=db.execute('SELECT * FROM hr_probation_requests WHERE id=?',(request_id,)).fetchone()
    if not record:abort(404)
    session.setdefault('probation_request_owner',secrets.token_urlsafe(32))
    if request.method=='POST':
        try:
            saved=signer().loads(request.form.get('request_token',''),max_age=3600)
            if saved.get('request_id')!=request_id or saved.get('owner')!=session['probation_request_owner']:
                raise ValueError('Die Vorschau gehört zu einer anderen Sitzung oder Anfrage.')
            if request.form.get('checked')!='yes':raise ValueError('Bitte Unterlagen und Empfänger prüfen.')
            service.reprepare(db,request_id,expected=saved['fingerprint'],request_key=hashlib.sha256(request.form['request_token'].encode()).hexdigest(),template_paths=current_app.config['WORD_TEMPLATE_PATHS'],output_dir=Path(current_app.config['STORAGE_ROOT'])/'word_dispatch',user_id=actor())
            flash('Gemeinsame Unterlagen neu bereitgestellt. Frühere Unterlagen bleiben erhalten.','success')
        except (BadSignature,ValueError,KeyError,TypeError,OSError) as exc:db.rollback();flash(str(exc),'error')
        return redirect(url_for('probation_requests.result',request_id=request_id,back=back_link()))
    recovery=None;token=''
    old=db.execute('''SELECT p.discarded_at,d.status FROM word_dispatch_packages p
        LEFT JOIN word_mail_deliveries d ON d.package_id=p.id WHERE p.id=?''',(record['package_id'],)).fetchone()
    if old['discarded_at'] or old['status']=='cancelled':
        try:
            recovery=service.reprepare_plan(db,request_id,current_app.config['WORD_TEMPLATE_PATHS'])
            token=signer().dumps(dict(owner=session['probation_request_owner'],request_id=request_id,fingerprint=recovery['fingerprint']))
        except (ValueError,OSError) as exc:flash(str(exc),'error')
    from .services.part_responsibilities import resolve
    review=resolve(db,record['review_case_id'],'review')
    outlook=resolve(db,record['outlook_case_id'],'outlook') if record['outlook_case_id'] else None
    delivery=db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?',(record['package_id'],)).fetchone()
    return render_template('probation_requests/result.html',active_nav='dispatch',record=record,review=review,outlook=outlook,
        proposal=json.loads(record['proposal_json']),delivery=delivery,recovery=recovery,request_token=token,csrf_token=session['goal_csrf'],back=back_link())
