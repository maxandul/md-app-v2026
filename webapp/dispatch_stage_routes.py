"""Session-bound preview and preparation of a dispatch stage."""
import secrets
from pathlib import Path
from itsdangerous import URLSafeTimedSerializer, BadSignature
from flask import Blueprint, current_app, request, session, render_template, redirect, url_for, flash, abort
from .db import get_db
from .goal_routes import protect
from .services import dispatch_stages as service
from .services.intake_views import date_label
from .services.dispatch_views import LABELS

bp=Blueprint('dispatch_stages',__name__,url_prefix='/arbeit/versandetappen')
bp.before_request(protect)


def signer():
    return URLSafeTimedSerializer(current_app.secret_key,salt='md-dispatch-stage')


@bp.route('/<int:cycle_id>',methods=['GET','POST'])
def index(cycle_id):
    db=get_db()
    if not db.execute('SELECT 1 FROM cycles WHERE id=?',(cycle_id,)).fetchone():abort(404)
    paths=current_app.config['WORD_TEMPLATE_PATHS'];preview=None;token=''
    session.setdefault('dispatch_stage_owner',secrets.token_urlsafe(32))
    proposal=dict(org_units=request.values.getlist('org_unit'),manager_pns=request.form.getlist('manager_pn'),exclude_managers=request.form.getlist('exclude_manager'))
    try:
        if request.method=='POST':
            if request.form.get('action')=='prepare':
                saved=signer().loads(request.form.get('stage_token',''),max_age=3600)
                if saved['owner']!=session['dispatch_stage_owner'] or saved['cycle_id']!=cycle_id:
                    raise ValueError('Die Vorschau gehört zu einer anderen Sitzung oder einem anderen Durchlauf.')
                batch,ids=service.prepare(db,cycle_id,expected=saved['fingerprint'],template_paths=paths,
                    output_dir=Path(current_app.config['STORAGE_ROOT'])/'word_dispatch',**saved['proposal'])
                from .auth import audit
                audit('dispatch_stage_prepared','cycle',str(cycle_id),package_ids=ids)
                flash(f'{len(ids)} Versandpaket(e) vorbereitet. Jetzt Outlook-Entwürfe erstellen und den Versand bestätigen.','success')
                return redirect(url_for('main.dispatch',cycle_id=cycle_id,word_batch=batch.parent.name))
            preview=service.plan(db,cycle_id,template_paths=paths,**proposal)
            token=signer().dumps(dict(owner=session['dispatch_stage_owner'],cycle_id=cycle_id,proposal=proposal,fingerprint=preview['fingerprint']))
    except (ValueError,LookupError,OSError,BadSignature,KeyError,TypeError) as exc:
        db.rollback();flash(str(exc) or 'Vorschau abgelaufen. Bitte erneut prüfen.','error')
    rows=service.inventory(db,cycle_id)
    managers={p['manager_pn']:p['manager_name'] for p in rows}
    return render_template('shipping/stage.html',active_nav='dispatch',cycle_id=cycle_id,proposal=proposal,preview=preview,stage_token=token,
        date_label=date_label,status_labels={**LABELS,'received':'Unterlage bereits eingegangen'},units=sorted({p['form_org_unit'] for p in rows if p['form_org_unit']}),managers=managers,csrf_token=session['goal_csrf'])
