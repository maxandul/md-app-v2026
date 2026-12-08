"""Year-end case overview and reviewed feedback release."""
import hashlib
import secrets
from pathlib import Path
from itsdangerous import URLSafeTimedSerializer,BadSignature
from flask import Blueprint,current_app,request,session,render_template,redirect,url_for,flash,abort
from .db import get_db
from .goal_routes import protect,actor
from .services import year_end,feedback_workflow as service
from .services.intake_views import date_label

bp=Blueprint('year_end',__name__,url_prefix='/arbeit/jahresabschluss')
bp.before_request(protect)


def sign():return URLSafeTimedSerializer(current_app.secret_key,salt='md-feedback-release')


def paths():return dict(handoff_dir=Path(current_app.config['DOSSIER_HANDOFF_ROOT']),archive_dir=Path(current_app.config['STORAGE_ROOT'])/'feedback_bundles')


def proof(kind,id):
    saved=sign().loads(request.form.get('review_token',''),max_age=3600)
    if saved['owner']!=session.get('feedback_owner') or saved['kind']!=kind or saved['id']!=id:raise ValueError('Diese Vorschau gehört zu einer anderen Sitzung oder Auswahl.')
    return saved


def token(kind,id,**values):
    session.setdefault('feedback_owner',secrets.token_urlsafe(32))
    return sign().dumps(dict(kind=kind,id=id,owner=session['feedback_owner'],nonce=secrets.token_urlsafe(24),**values))


def render(name,**values):return render_template(name,csrf_token=session['goal_csrf'],date_label=date_label,active_nav='feedback',**values)


@bp.get('')
def index():
    cycles=get_db().execute('SELECT * FROM cycles ORDER BY review_year DESC,id DESC').fetchall()
    return render('year_end/index.html',cycles=cycles)


@bp.get('/<int:cycle_id>')
def overview(cycle_id):
    filters=dict(org_unit=request.args.get('org_unit',''),state=request.args.get('state','all'),q=request.args.get('q',''),page_size=request.args.get('page_size',25,type=int))
    try:value=year_end.listing(get_db(),cycle_id,page=request.args.get('page',1,type=int),**filters)
    except ValueError as exc:abort(400,str(exc))
    reminder_tokens={p['obligation_id']:token('reminder',cycle_id,ids=[p['obligation_id']],back=request.full_path) for c in value['rows'] for p in c['parts'] if p['required'] and not p['pdf_received'] and not p['waiver']}
    return render('year_end/overview.html',reminder_tokens=reminder_tokens,reminder_all=token('reminder',cycle_id,ids=value['open_ids'],back=request.full_path),filters=filters,page_url=lambda p:url_for('year_end.overview',cycle_id=cycle_id,page=p,**filters),**value)


@bp.route('/<int:cycle_id>/feedback',methods=['GET','POST'])
def feedback(cycle_id):
    db=get_db()
    if not db.execute('SELECT 1 FROM cycles WHERE id=?',(cycle_id,)).fetchone():abort(404)
    mode=request.values.get('mode','complete');manager=request.values.get('manager_pn','');reason=request.form.get('reason','');preview=None;review_token=''
    if request.method=='POST':
        try:
            if request.form.get('action')=='apply':
                saved=proof('release',cycle_id)
                if request.form.get('checked')!='yes':raise ValueError('Bitte Umfang und Ablage bestätigen.')
                if saved['target']!=str(paths()['handoff_dir'].resolve()):raise ValueError('Der Ablageort hat sich geändert. Vorschau erneut prüfen.')
                action=service.prepare(db,cycle_id,**saved['proposal'],expected=saved['fingerprint'],request_key=hashlib.sha256(request.form['review_token'].encode()).hexdigest(),user_id=actor(),**paths())
                service.resume(db,action)
                return redirect(url_for('year_end.action',action_id=action))
            preview=service.plan(db,cycle_id,mode=mode,manager_pn=manager,reason=reason)
            review_token=token('release',cycle_id,proposal=dict(mode=mode,manager_pn=manager,reason=reason),fingerprint=preview['fingerprint'],target=str(paths()['handoff_dir'].resolve()))
        except (BadSignature,ValueError,KeyError,TypeError,OSError) as exc:db.rollback();flash(str(exc),'error')
    if request.method=='GET' and mode=='individual' and manager:
        try:
            preview=service.plan(db,cycle_id,mode=mode,manager_pn=manager)
            review_token=token('release',cycle_id,proposal=dict(mode=mode,manager_pn=manager,reason=''),fingerprint=preview['fingerprint'],target=str(paths()['handoff_dir'].resolve()))
        except ValueError as exc:flash(str(exc),'error')
    groups=service.collections(db,cycle_id)
    closure=db.execute('SELECT * FROM hr_feedback_closures WHERE cycle_id=?',(cycle_id,)).fetchone()
    jobs=db.execute('''SELECT h.*,b.manager_pn,b.filename,a.mode,e.first_name,e.last_name FROM hr_feedback_handoffs h
        JOIN hr_feedback_actions a ON a.id=h.action_id JOIN feedback_bundles b ON b.id=h.bundle_id
        LEFT JOIN employees e ON e.pn=b.manager_pn WHERE a.cycle_id=? ORDER BY h.bundle_id DESC''',(cycle_id,)).fetchall()
    actions=db.execute('SELECT * FROM hr_feedback_actions WHERE cycle_id=? ORDER BY id DESC',(cycle_id,)).fetchall()
    return render('year_end/feedback.html',cycle=db.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone(),groups=groups,closure=closure,jobs=jobs,actions=actions,
        pending_feedback=db.execute("SELECT COUNT(*) FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0 AND json_extract(w.parsed_json,'$.data.document_kind')='feedback'").fetchone()[0],preview=preview,mode=mode,reason=reason,review_token=review_token,labels=service.LABELS,target_directory=str(paths()['handoff_dir'].resolve()))


@bp.route('/feedback-vorgaenge/<int:action_id>',methods=['GET','POST'])
def action(action_id):
    db=get_db();value=db.execute('SELECT * FROM hr_feedback_actions WHERE id=?',(action_id,)).fetchone()
    if not value:abort(404)
    if request.method=='POST':
        try:
            proof('resume',action_id);service.resume(db,action_id)
            return redirect(url_for('year_end.action',action_id=action_id))
        except (BadSignature,ValueError,KeyError,TypeError,OSError) as exc:flash(str(exc),'error')
    jobs=db.execute('''SELECT h.*,b.filename,b.manager_pn,e.first_name,e.last_name FROM hr_feedback_handoffs h
        JOIN feedback_bundles b ON b.id=h.bundle_id LEFT JOIN employees e ON e.pn=b.manager_pn
        WHERE h.action_id=? ORDER BY h.bundle_id''',(action_id,)).fetchall()
    return render('year_end/action.html',record=value,jobs=jobs,labels=service.LABELS,review_token=token('resume',action_id),
        resolve_tokens={j['bundle_id']:token('resolve',j['bundle_id']) for j in jobs})


@bp.post('/feedback-uebergaben/<int:bundle_id>/klaeren')
def resolve(bundle_id):
    db=get_db();row=db.execute('SELECT action_id FROM hr_feedback_handoffs WHERE bundle_id=?',(bundle_id,)).fetchone()
    if not row:abort(404)
    try:
        proof('resolve',bundle_id)
        service.resolve(db,bundle_id,outcome=request.form.get('outcome',''),reason=request.form.get('reason',''),checked=request.form.get('checked')=='yes',user_id=actor())
    except (BadSignature,ValueError,KeyError,TypeError,OSError) as exc:flash(str(exc),'error')
    return redirect(url_for('year_end.action',action_id=row['action_id']))


@bp.post('/<int:cycle_id>/erinnerung')
def reminder(cycle_id):
    from .services import part_actions
    from .part_routes import selection_owner
    try:
        saved=proof('reminder',cycle_id)
        chosen=part_actions.select_exact(get_db(),owner=selection_owner(),ids=saved['ids'],filters=dict(cycle_id=cycle_id,state='open'))
        key=part_actions.preview(get_db(),owner=selection_owner(),selection_id=chosen['id'],revision=chosen['revision'],action='reminder',sender_email=current_app.config['HR_MAILBOX_EMAIL'])
        return redirect(url_for('parts.action_preview',key=key,back=saved['back']))
    except (BadSignature,ValueError,KeyError,TypeError) as exc:flash(str(exc),'error')
    return redirect(url_for('year_end.overview',cycle_id=cycle_id))
