"""Reviewed export and campaign closure over existing records."""
import hashlib
import secrets
import json
from pathlib import Path
from flask import Blueprint,current_app,request,session,url_for,render_template,redirect,flash,abort
from itsdangerous import URLSafeTimedSerializer,BadSignature
from .db import get_db
from .goal_routes import protect,actor
from .services import export_closure_views as views,sap_export,reviewed_closure

bp=Blueprint('export_work',__name__,url_prefix='/abschluss-export')
bp.before_request(protect)


def signer():return URLSafeTimedSerializer(current_app.secret_key,salt='md-export-close')


def token(kind,cycle_id,fingerprint):
    session.setdefault('export_close_owner',secrets.token_urlsafe(32))
    return signer().dumps({'owner':session['export_close_owner'],'kind':kind,'cycle_id':cycle_id,'fingerprint':fingerprint,'nonce':secrets.token_urlsafe(24)})


def proof(kind,cycle_id):
    value=signer().loads(request.form.get('review_token',''),max_age=3600)
    if value['owner']!=session.get('export_close_owner') or value['kind']!=kind or value['cycle_id']!=cycle_id:raise ValueError('Diese Vorschau gehört zu einer anderen Sitzung oder einem anderen Durchlauf.')
    return value


def render(template,active_nav='sap_export',**values):return render_template(template,active_nav=active_nav,csrf_token=session['goal_csrf'],**values)


def page(plan=None,**values):
    """«SAP-Export»: the chosen cycle on top, the files already made below."""
    from .services.cycles import phase_labels
    db=get_db();cycles=db.execute('SELECT * FROM cycles ORDER BY review_year DESC,id DESC').fetchall()
    return render('export_work/preview.html',plan=plan,cycles=cycles,phases=phase_labels(db,cycles),
        export_batches=sap_export.sap_export_batches(db),**values)


def entry(cycle_id=None):
    """The address «SAP-Export»: the chosen cycle, else the current one; without a cycle the empty page."""
    db=get_db()
    from .services.cycles import default_cycle
    known=cycle_id and db.execute('SELECT 1 FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    cycle_id=cycle_id if known else default_cycle(db)
    if not cycle_id:
        session.setdefault('goal_csrf',secrets.token_urlsafe(32))
        return page()
    return redirect(url_for('export_work.export',cycle_id=cycle_id))


@bp.route('/<int:cycle_id>/sap',methods=['GET','POST'])
def export(cycle_id):
    db=get_db()
    if request.method=='POST':
        try:
            value=proof('sap',cycle_id)
            # One confirmation for the whole file: the button names the counts
            # and every correction, and the signed fingerprint binds exactly them.
            batch=sap_export.create_sap_upload_batch(db,cycle_id=cycle_id,template_path=Path(current_app.root_path).parent/'templates'/'massenupload.xlsx',
                output_dir=Path(current_app.config['STORAGE_ROOT'])/'sap_exports',user_id=actor(),expected_fingerprint=value['fingerprint'],
                request_key=hashlib.sha256(request.form['review_token'].encode()).hexdigest(),corrections_checked=True)
            count=batch['row_count']
            flash(f"SAP-Datei erstellt: {count} {'Gesamtbeurteilung' if count==1 else 'Gesamtbeurteilungen'} für den Massenupload in SAP. Lade sie jetzt herunter.",'success')
            return redirect(url_for('export_work.batch',batch_id=batch['id']))
        except (BadSignature,ValueError,KeyError,TypeError) as exc:flash(str(exc) or 'Die Bestätigung ist abgelaufen. Bitte den Stand unten erneut bestätigen.','error')
    try:plan=views.export_plan(db,cycle_id)
    except LookupError:abort(404)
    filtered=[r for r in plan['rows'] if views.matches(r,request.args.get('state','')) and request.args.get('q','').casefold() in (r['first_name']+' '+r['last_name']+' '+str(r.get('manager_name',''))+' '+str(r['part']['employee_org_unit'] if r['part'] else '')).casefold()]
    pages=max(1,(len(filtered)+24)//25);number=min(max(request.args.get('page',1,type=int),1),pages)
    return page(plan,rows=filtered[(number-1)*25:number*25],page=number,pages=pages,total=len(filtered),labels=views.LABELS,
        filters=views.filters(plan),waiting_labels={k:v[0] for k,v in views.WAITING_REASONS.items()},
        review_token=token('sap',cycle_id,plan['fingerprint']))


@bp.get('/batch/<int:batch_id>')
def batch(batch_id):
    db=get_db()
    try:batch=dict(sap_export.get_sap_export_batch(db,batch_id))
    except (LookupError,ValueError) as exc:flash(str(exc),'error');return redirect(url_for('main.sap_exports'))
    rows=[dict(r) for r in db.execute('''SELECT s.*,e.first_name,e.last_name FROM sap_export_rows s JOIN dialog_cases c ON c.case_id=s.case_id JOIN employees e ON e.pn=c.employee_pn
        WHERE s.batch_id=? ORDER BY e.last_name,e.first_name,s.id''',(batch_id,))]
    for row in rows:
        row['evidence']=json.loads(row.get('evidence_json') or '{}')
    replacements=views.replacement_summary([{'date_origin':r['evidence'].get('date_origin'),'dialog_date':r['dialog_date']} for r in rows])
    only_replaced=request.args.get('datum')=='ersatz'
    if only_replaced:rows=[r for r in rows if r['evidence'].get('date_origin','form')!='form']
    page=max(1,request.args.get('page',1,type=int));pages=max(1,(len(rows)+24)//25);page=min(page,pages)
    return render('export_work/batch.html',batch=batch,rows=rows[(page-1)*25:page*25],page=page,pages=pages,
        replacements=replacements,only_replaced=only_replaced)


@bp.route('/<int:cycle_id>/abschluss',methods=['GET','POST'])
def close(cycle_id):
    db=get_db();reason=request.form.get('closure_reason','');owner=request.form.get('closure_owner','')
    if request.method=='POST' and request.form.get('action')!='refresh':
        try:
            value=proof('close',cycle_id)
            changed=reviewed_closure.apply(db,cycle_id,expected=value['fingerprint'],request_key=hashlib.sha256(request.form['review_token'].encode()).hexdigest(),
                reason=reason,owner=owner,checked=request.form.get('external_checked')=='yes',user_id=actor())
            flash('Durchlauf abgeschlossen. Restfälle bleiben bearbeitbar; eine Verarbeitung in SAP wurde dadurch nicht ausgelöst.' if changed else 'Diese Bestätigung wurde bereits dokumentiert. Der aktuelle Stand steht unten.','success')
            return redirect(url_for('export_work.close',cycle_id=cycle_id))
        except (BadSignature,ValueError,KeyError,TypeError) as exc:flash(str(exc) or 'Vorschau abgelaufen. Bitte neu prüfen.','error')
    elif request.method=='POST':flash('Prüfstand aktualisiert. Die Zahlen unten zeigen den jetzigen Stand.','info')
    try:plan=views.closure_plan(db,cycle_id)
    except LookupError:abort(404)
    record=db.execute('SELECT * FROM workflow_cycle_closures WHERE cycle_id=?',(cycle_id,)).fetchone()
    saved_summary=json.loads(record['summary_json']) if record else None
    # Closing is the last step of the cycle: the menu shows «Durchlauf», not «Auswertung und Export».
    return render('export_work/closure.html',active_nav='cycle',plan=plan,record=record,saved_summary=saved_summary,reason=reason,owner=owner,
        review_token=token('close',cycle_id,plan['fingerprint']))
