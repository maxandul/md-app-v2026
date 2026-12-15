"""HTTP-Routen der lokalen MD-Verwaltungsanwendung."""

from __future__ import annotations

import json
import secrets
import shutil
import uuid
from io import BytesIO
from datetime import datetime
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from .auth import audit, login_required, system_admin_required
from .db import close_db, connect_database, get_db
from .services import hr_workflow as workflow
from .services.mail_schedule import run_scan, schedule_state
from .services.cycles import (
    CYCLE_STATUS_LABELS,
    change_cycle_status,
    create_cycle,
    cycle_overview,
    dashboard_data,
    manager_case_overview,
    synchronize_open_cycles,
)
from .services.cockpit import cockpit_overview
from .services.dialog_events import (
    EVENT_TYPE_LABELS,
    SCOPE_LABELS,
    create_manual_event,
    dialog_event_rows,
    set_leading_sap_event,
)
from .services.documents import (
    confirm_digital_signature,
    import_handwritten_scan,
    import_official_pdf,
    inspect_pdf,
)
from .services.sap_import import import_sap_workbook
from .services.word_pdf import inspect_word_pdf
from .services.word_pdf_imports import stage_pdf, matching_cases, confirm_import
from .services.legacy_forms import COMPETENCY_TAGS
from .services.word_packages import create_word_package, word_template_status
from .services.word_dispatch import DEFAULT_WORD_SUBJECT, DEFAULT_WORD_BODY, word_message, discard_word_package, prepare_word_batch, word_dispatch_candidates, dispatch_word_packages, confirm_word_draft_sent, discard_word_draft
from .services.sap_export import (
    create_sap_upload_batch,
    get_sap_export_batch,
    sap_export_batches,
)
from .services.mail_intake import (
    mail_inbox_overview,
    resolve_inbound_message,
    scan_outlook_inbox,
)
from .services.feedback import feedback_overview
from .services import word_feedback
from .services.case_review import case_review_detail, correct_case_data
from .services.deadlines import extend_deadlines
from .services.reminders import (
    confirm_reminder_sent,
    create_reminder_drafts,
    reminder_candidates,
)
from .services.analytics import analysis_options, analytics_csv, analytics_data
from .services.operations import (
    audit_rows,
    create_system_backup,
    list_backups,
    restore_system_backup,
)


bp = Blueprint("main", __name__)


@bp.before_request
@login_required
def protect_hr_cockpit():
    """Alle fachlichen Routen verlangen ein persönliches HR-Konto."""
    if not current_app.config.get("AUTH_DISABLED") and g.user and g.user["password_temporary"]:
        return redirect(url_for("auth.change_password"))
    chosen = request.args.get('cycle_id',type=int) or (request.view_args or {}).get('cycle_id')
    if chosen and get_db().execute('SELECT 1 FROM cycles WHERE id=?',(chosen,)).fetchone():
        session['active_cycle_id']=chosen
    return None


@bp.url_defaults
def preserve_cycle(endpoint, values):
    if current_app.config.get('HR_GOAL_WORKFLOW') and endpoint=='main.dashboard':return
    if endpoint in {'main.dashboard','main.dialogs','main.dispatch','main.returns_overview','main.worklist','main.analytics'} and 'cycle_id' not in values and not values.get('unassigned') and session.get('active_cycle_id'):
        values['cycle_id']=session['active_cycle_id']


def _storage_dir(name: str) -> Path:
    path = Path(current_app.config["STORAGE_ROOT"]) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _handoff_dir() -> Path:
    path = Path(current_app.config["DOSSIER_HANDOFF_ROOT"])
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stored_name(original: str) -> str:
    safe = secure_filename(original) or "datei"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{uuid.uuid4().hex[:8]}_{safe}"


def _backup_root() -> Path:
    path = Path(current_app.config["BACKUP_ROOT"])
    path.mkdir(parents=True, exist_ok=True)
    return path


def _manager_pns_for_org_unit(connection, cycle_id: int, org_unit: str) -> list[str]:
    """Löst eine OE in alle darunterliegenden Führungskräfte des Durchlaufs auf."""
    from webapp.migrations import available as parts_available
    part_managers=set()
    if parts_available(connection):
        part_managers={r['manager_pn'] for r in connection.execute('''SELECT DISTINCT o.manager_pn FROM hr_resolved_obligations o
            JOIN employees m ON m.pn=o.manager_pn WHERE o.cycle_id=? AND o.active=1 AND o.required=1
            AND o.event_status<>'cancelled' AND (o.form_org_unit=? OR m.org_unit=?) ORDER BY o.manager_pn''',(cycle_id,org_unit,org_unit))}
    available = {
        row["manager_pn"]
        for row in connection.execute(
            "SELECT DISTINCT manager_pn FROM dialog_cases WHERE cycle_id = ? AND active = 1",
            (cycle_id,),
        ).fetchall()
    }
    frontier = {
        row["pn"]
        for row in connection.execute(
            "SELECT pn FROM employees WHERE active = 1 AND org_unit = ?",
            (org_unit,),
        ).fetchall()
    }
    selected = available.intersection(frontier)
    while frontier:
        placeholders = ",".join("?" for _ in frontier)
        reports = {
            row["employee_pn"]
            for row in connection.execute(
                f"""
                SELECT employee_pn FROM dialog_cases
                WHERE cycle_id = ? AND active = 1
                  AND manager_pn IN ({placeholders})
                """,
                (cycle_id, *frontier),
            ).fetchall()
        }
        next_frontier = reports.intersection(available).difference(selected)
        selected.update(next_frontier)
        frontier = next_frontier
    return sorted(selected|part_managers)


@bp.get("/")
def dashboard():
    if current_app.config.get("HR_GOAL_WORKFLOW") and request.args.get("view")!="cycles":
        return redirect(url_for("hr.start"))
    selected_cycle_id = request.args.get("cycle_id", type=int)
    return render_template(
        "dashboard.html",
        now_year=request.args.get('next_year',datetime.now().year,type=int),
        active_nav="overview",
        **cockpit_overview(get_db(), selected_cycle_id=selected_cycle_id),
    )


@bp.get("/stammdaten")
def master_data():
    if current_app.config.get('HR_GOAL_WORKFLOW') and request.args.get('history')!='yes':return redirect(url_for('sap_work.index'))
    return render_template(
        "master_data.html",
        active_nav="master_data",
        **dashboard_data(get_db()),
    )


def _planning_back():
    from urllib.parse import urlsplit
    value=request.values.get('back','')
    try:parsed=urlsplit(value)
    except ValueError:return ''
    return value if not parsed.scheme and not parsed.netloc and '\\' not in value and (parsed.path=='/durchlauf' or parsed.path.startswith(('/stammdaten/abgleich','/arbeit/dialogteile/'))) else ''


@bp.get("/dialoge")
def dialogs():
    connection = get_db()
    data = dashboard_data(connection)
    selected_cycle_id = request.args.get("cycle_id", type=int)
    unassigned = request.args.get('unassigned') == 'yes'
    if unassigned:
        selected_cycle_id = None
    if selected_cycle_id is None and data["cycles"] and not unassigned and not current_app.config.get('HR_GOAL_WORKFLOW'):
        selected_cycle_id = data["cycles"][0]["id"]
    query = request.args.get("q", "").strip()
    event_type = request.args.get("event_type", "").strip()
    event_status = request.args.get("status", "").strip()
    page = max(1, request.args.get("page", default=1, type=int) or 1)
    per_page = 50
    all_events = dialog_event_rows(connection, selected_cycle_id)
    if unassigned:
        all_events = [item for item in all_events if item["cycle_id"] is None]
    if query:
        needle = query.casefold()
        all_events = [
            item for item in all_events
            if needle in " ".join(
                str(item.get(key, "")) for key in (
                    "first_name", "last_name", "employee_pn", "assignment_number",
                    "manager_name", "manager_pn", "part_search_text",
                )
            ).casefold()
        ]
    if event_type:
        all_events = [item for item in all_events if item["event_type"] == event_type]
    if event_status:
        all_events = [item for item in all_events if item["status"] == event_status]
    event_total = len(all_events)
    event_pages = max(1, (event_total + per_page - 1) // per_page)
    page = min(page, event_pages)
    events = all_events[(page - 1) * per_page:page * per_page]
    selected_cycle = next(
        (cycle for cycle in data["cycles"] if cycle["id"] == selected_cycle_id), None
    )
    return render_template(
        "dialogs.html",
        active_nav="dialogs",
        now_year=request.args.get('next_year',datetime.now().year,type=int),
        selected_cycle_id=selected_cycle_id,
        selected_cycle=selected_cycle,
        events=events,
        event_total=event_total,
        unassigned=unassigned,
        event_page=page,
        event_pages=event_pages,
        event_query=query,
        selected_event_type=event_type,
        selected_event_status=event_status,
        cycle_status_labels=CYCLE_STATUS_LABELS,
        reminder_rows=(
            reminder_candidates(
                connection,
                cycle_id=selected_cycle_id,
                sender_email=current_app.config["HR_MAILBOX_EMAIL"],
            )
            if selected_cycle_id else []
        ),
        employee_choices=connection.execute("""
            SELECT a.id,a.assignment_number,a.org_unit,a.position,a.entry_date,a.probation_end,
                   e.first_name,e.last_name,a.person_number
            FROM employment_assignments a JOIN employees e ON e.pn=a.person_number
            WHERE a.active=1 ORDER BY e.last_name,e.first_name,a.org_unit,a.assignment_number
        """).fetchall(),
        manager_choices=connection.execute("SELECT pn,first_name,last_name,org_unit FROM employees WHERE active=1 ORDER BY last_name,first_name,pn").fetchall(),
        event_types=EVENT_TYPE_LABELS,
        planning_back=_planning_back(),
        scopes=SCOPE_LABELS,
        **data,
    )


@bp.post("/cycles/<int:cycle_id>/deadlines")
def change_deadlines(cycle_id: int):
    try:
        result = extend_deadlines(
            get_db(),
            cycle_id=cycle_id,
            scope=request.form.get("scope", ""),
            document_kind=request.form.get("document_kind", ""),
            new_due_date=request.form.get("new_due_date", ""),
            reason=request.form.get("reason", ""),
            user_id=g.user["id"] if g.user else None,
            manager_pn=request.form.get("manager_pn", ""),
            case_id=request.form.get("case_id", ""),
        )
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
    else:
        audit(
            "deadlines_extended", "cycle", str(cycle_id),
            scope=result["scope"], document_kind=result["document_kind"],
            new_due_date=result["new_due_date"], changed=result["changed"],
            reason=result["reason"],
        )
        flash(f"{result['changed']} Frist(en) wurden nachvollziehbar angepasst.", "success")
    return redirect(request.referrer or url_for("main.dialogs", cycle_id=cycle_id))


@bp.post("/cycles/<int:cycle_id>/reminder-drafts")
def prepare_reminder_drafts(cycle_id: int):
    manager_pns = request.form.getlist("manager_pn")
    if request.form.get("selection") == "all":
        manager_pns = [
            item["manager_pn"] for item in reminder_candidates(
                get_db(), cycle_id=cycle_id,
                sender_email=current_app.config["HR_MAILBOX_EMAIL"],
            ) if item["ready"]
        ]
    try:
        result = create_reminder_drafts(
            get_db(), cycle_id=cycle_id,
            manager_pns=manager_pns,
            sender_email=current_app.config["HR_MAILBOX_EMAIL"],
        )
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
    else:
        if result["created"]:
            audit(
                "reminder_drafts_created", "cycle", str(cycle_id),
                created=result["created"],
            )
            flash(
                f"{result['created']} S/MIME-markierte(r) Erinnerungsentwurf/-entwürfe "
                "wurden erstellt. Bitte in Outlook prüfen und manuell senden.",
                "success",
            )
        if result["failed"]:
            flash(
                f"{result['failed']} Entwurf/Entwürfe konnten nicht erstellt werden: "
                + " ".join(result["errors"]),
                "error",
            )
    return redirect(url_for("main.dialogs", cycle_id=cycle_id))


@bp.post("/reminders/<int:reminder_id>/sent-confirmed")
def mark_reminder_sent(reminder_id: int):
    try:
        reminder = confirm_reminder_sent(get_db(), reminder_id=reminder_id)
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("main.dialogs"))
    audit(
        "reminder_sent_confirmed", "reminder", str(reminder_id),
        cycle_id=reminder["cycle_id"], manager_pn=reminder["manager_pn"],
    )
    flash("Der manuelle Versand wurde bestätigt.", "success")
    return redirect(url_for("main.dialogs", cycle_id=reminder["cycle_id"]))


@bp.post("/dialog-events")
def add_dialog_event():
    cycle_id = request.form.get("cycle_id", type=int)
    try:
        employee_pn=request.form.get('employee_pn','')
        assignment_number=request.form.get('assignment_number','')
        if 'employment_id' in request.form:
            employment=get_db().execute('SELECT person_number,assignment_number FROM employment_assignments WHERE id=? AND active=1',(request.form.get('employment_id'),)).fetchone()
            if not employment: raise ValueError('Bitte eine mitarbeitende Person mit Anstellung auswählen.')
            employee_pn,assignment_number=employment['person_number'],employment['assignment_number']
        event_id = create_manual_event(
            get_db(),
            employee_pn=employee_pn,
            assignment_number=assignment_number,
            manager_pn=request.form.get("manager_pn", ""),
            event_type=request.form.get("event_type", ""),
            required_scope=request.form.get("required_scope", ""),
            review_year=int(request.form.get("review_year", "")),
            period_start=request.form.get("period_start", ""),
            period_end=request.form.get("period_end", ""),
            reason=request.form.get("reason", ""),
            dialog_date=request.form.get("dialog_date", ""),
            review_due_date=request.form.get("review_due_date", ""),
            outlook_due_date=request.form.get("outlook_due_date", ""),
            cycle_id=cycle_id,
            form_org_source=request.form.get("form_org_source","employee"),
        )
    except (TypeError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.dialogs", cycle_id=cycle_id,back=_planning_back()))
    audit(
        "dialog_event_created", "dialog_event", str(event_id),
        cycle_id=cycle_id, event_type=request.form.get("event_type", ""),
    )
    if request.form.get("event_type") == "probation_review":
        saved = get_db().execute(
            "SELECT cycle_id,legacy_case_id FROM dialog_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if saved and saved['legacy_case_id'] and current_app.config.get('HR_GOAL_WORKFLOW'):
            flash('Rückblick Probezeit erfasst. Ein bestehender Ausblick bleibt als eigener Auftrag bestehen. Hier kannst du die Word-Vorlage erstellen.', 'success')
            return redirect(url_for('main.person_word_correction', cycle_id=saved['cycle_id'],
                case_id=saved['legacy_case_id'], kind='probation',
                back=url_for('main.dialogs', cycle_id=saved['cycle_id'])))
    flash(f"Dialogereignis {event_id} wurde angelegt.", "success")
    return redirect(_planning_back() or (url_for("main.dialogs", cycle_id=cycle_id) if cycle_id else url_for("main.dialogs")))


@bp.post("/dialog-events/<int:event_id>/leading-sap")
def mark_leading_sap_event(event_id: int):
    try:
        set_leading_sap_event(get_db(), event_id)
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        flash("Das führende SAP-Ereignis wurde festgelegt.", "success")
    return redirect(request.referrer or url_for("main.dialogs"))


@bp.get("/versand")
def dispatch():
    if current_app.config.get('HR_GOAL_WORKFLOW') and (request.args.get('view')=='overview' or
            (request.args.get('view')!='regular' and 'cycle_id' not in request.args and not request.args.get('word_batch'))):
        from .services import dispatch_views
        from .services.intake_views import date_label
        filters=dict(q=request.args.get('q',''),state=request.args.get('state','open'),kind=request.args.get('kind',''),year=request.args.get('year',type=int))
        try:data=dispatch_views.listing(get_db(),page_number=request.args.get('page',1,type=int),**filters)
        except ValueError as exc:abort(400,str(exc))
        for row in data['rows']:
            if row['kind']=='regular':row['href']=url_for('main.dispatch_package',package_id=row['id'],back=request.full_path)
            elif row['kind']=='person':row['href']=url_for('main.person_word_correction',cycle_id=row['cycle_id'],case_id=row['case_id'],back=request.full_path,_anchor='correction-'+str(row['id']))
            else:row['href']=url_for('goal_work.dispatch',dispatch_id=row['id'],back=request.full_path)
        return render_template('shipping/index.html',active_nav='dispatch',filters=filters,date_label=date_label,labels=dispatch_views.LABELS,kinds=dispatch_views.KINDS,
            page_url=lambda page:url_for('main.dispatch',view='overview',cycle_id='',page=page,**filters),**data)
    data = cockpit_overview(
        get_db(), selected_cycle_id=request.args.get("cycle_id", type=int)
    )
    managers = []
    if data["selected_cycle"]:
        _cycle, managers = cycle_overview(get_db(), data["selected_cycle"]["id"])
        connection = get_db()
        enriched = []
        for row in managers:
            item = dict(row)
            item["org_unit"] = connection.execute(
                """
                SELECT COALESCE(NULLIF(m.org_unit, ''), MIN(dc_employee.org_unit), '') AS org_unit
                FROM dialog_cases dc
                LEFT JOIN employees m ON m.pn = dc.manager_pn
                LEFT JOIN employees dc_employee ON dc_employee.pn = dc.employee_pn
                WHERE dc.cycle_id = ? AND dc.manager_pn = ?
                """,
                (data["selected_cycle"]["id"], item["manager_pn"]),
            ).fetchone()["org_unit"]
            enriched.append(item)
        managers = enriched
    org_units = sorted({row["org_unit"] for row in managers if row["org_unit"]})
    return render_template(
        "dispatch.html",
        active_nav="dispatch", managers=managers,
        default_word_subject=DEFAULT_WORD_SUBJECT, default_word_body=DEFAULT_WORD_BODY,
        word_candidates=word_dispatch_candidates(get_db(),cycle_id=data['selected_cycle']['id'],template_paths=current_app.config['WORD_TEMPLATE_PATHS']) if data['selected_cycle'] else [],
        word_templates=word_template_status(current_app.config['WORD_TEMPLATE_PATHS']),
        hr_sender=current_app.config['HR_MAILBOX_EMAIL'],
        org_units=org_units, **data
    )


def _dispatch_back(default=None):
    from urllib.parse import urlsplit
    value=request.values.get('back','');parsed=urlsplit(value)
    if not parsed.scheme and not parsed.netloc and '\\' not in value and (parsed.path in ('/versand', '/dialoge') or parsed.path.startswith(('/versand/pakete/','/stammdaten/abgleich','/arbeit/dialogteile/','/mitarbeitende/','/fuehrungskraefte/'))):
        return value
    return default or url_for('main.dispatch',view='overview',cycle_id='')


@bp.route('/versand/pakete/<int:package_id>',methods=['GET','POST'])
def dispatch_package(package_id):
    if not current_app.config.get('HR_GOAL_WORKFLOW'):abort(404)
    db=get_db()
    package=db.execute('''SELECT p.*,c.review_year,c.outlook_year,m.first_name||' '||m.last_name AS manager_name,
        m.org_unit,m.email FROM word_dispatch_packages p JOIN cycles c ON c.id=p.cycle_id
        LEFT JOIN employees m ON m.pn=p.manager_pn WHERE p.id=?''',(package_id,)).fetchone()
    if not package:abort(404)
    if request.method=='POST':
        action=request.form.get('action','')
        try:
            if request.form.get('checked')!='yes':raise ValueError('Bitte die konkret beschriebene Prüfung ausdrücklich bestätigen.')
            if action=='draft':
                if current_app.config.get('HR_REVIEW_SANDBOX'):abort(403,'HR-Test: Outlook bleibt gesperrt.')
                result=dispatch_word_packages(db,cycle_id=package['cycle_id'],package_ids=[package_id],
                    template_paths=current_app.config['WORD_TEMPLATE_PATHS'],sender_email=current_app.config['HR_MAILBOX_EMAIL'],
                    delivery_mode='draft',subject_template=request.form.get('subject_template',''),body_template=request.form.get('body_template',''),
                    retry_confirmed=request.form.get('retry_confirmed')=='yes')
                flash(f"{result['created']} Outlook-Entwurf erstellt · {result['failed']} fehlgeschlagen. Noch kein Versand bestätigt.",'error' if result['failed'] else 'success')
                for error in result['errors']:flash(error,'error')
            elif action=='sent_confirmed':
                confirm_word_draft_sent(db,package_id)
                flash('Tatsächlicher Versand dieser Ausgabe dokumentiert.','success')
            elif action=='cancelled':
                discard_word_draft(db,package_id)
                flash('Nicht versandter Outlook-Vorgang als verworfen dokumentiert.','success')
            elif action=='discard':
                discard_word_package(db,package_id)
                flash('Unbenutzte Ausgabe verworfen. Frühere Versandnachweise bleiben erhalten.','success')
            elif action in ('resolve_sent','resolve_cancelled'):
                from .services.word_dispatch import resolve_interrupted_delivery
                resolve_interrupted_delivery(db,package_id,outcome='sent_confirmed' if action=='resolve_sent' else 'cancelled',reason=request.form.get('reason',''))
                flash('Unterbrochenen Outlook-Vorgang geklärt. Keine neue Nachricht erstellt.','success')
            else:raise ValueError('Unbekannte Aktion für diese Ausgabe.')
            audit('word_package_focused_action','word_package',str(package_id),action_taken=action)
        except (ValueError,LookupError,OSError) as exc:flash(str(exc),'error')
        return redirect(url_for('main.dispatch_package',package_id=package_id,back=_dispatch_back()))
    candidate=next((item for item in word_dispatch_candidates(db,cycle_id=package['cycle_id'],manager_pn=package['manager_pn'],template_paths=current_app.config['WORD_TEMPLATE_PATHS']) if item['id']==package_id),None)
    latest=db.execute("SELECT MAX(id) FROM word_dispatch_packages WHERE cycle_id=? AND manager_pn=? AND discarded_at='' AND COALESCE(json_extract(manifest_json,'$.stage_key'),'')=?",(package['cycle_id'],package['manager_pn'],json.loads(package['manifest_json']).get('stage_key',''))).fetchone()[0]
    delivery=db.execute('SELECT * FROM word_mail_deliveries WHERE package_id=?',(package_id,)).fetchone()
    manifest=json.loads(package['manifest_json'])
    names={r['case_id']:r for r in db.execute('''SELECT c.case_id,p.first_name,p.last_name,a.org_unit AS employee_org_unit FROM dialog_cases c
        JOIN persons p ON p.person_number=c.employee_pn LEFT JOIN dialog_events de ON de.legacy_case_id=c.case_id LEFT JOIN employment_assignments a ON a.id=de.employment_id WHERE c.case_id IN (SELECT json_extract(value,'$.case_id') FROM json_each(?))''',(json.dumps(manifest['documents']),))}
    for doc in manifest['documents']:
        person=names.get(doc['case_id'])
        doc['person_name']=(person['first_name']+' '+person['last_name']) if person else 'Person nicht mehr in Stammdaten'
        doc['org_unit']=doc.get('responsibility',{}).get('form_org_unit',person['employee_org_unit'] if person else '')
    doc_pages=max(1,(len(manifest['documents'])+49)//50)
    doc_page=min(max(request.args.get('doc_page',1,type=int),1),doc_pages)
    sent=db.execute("""SELECT p.id,d.updated_at,d.recipient_email FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id
        WHERE p.cycle_id=? AND p.manager_pn=? AND d.status='sent_confirmed' AND COALESCE(json_extract(p.manifest_json,'$.stage_key'),'')=? ORDER BY d.updated_at DESC,p.id DESC LIMIT 1""",(package['cycle_id'],package['manager_pn'],manifest.get('stage_key',''))).fetchone()
    from .services.dispatch_views import LABELS
    from .services.intake_views import date_label
    return render_template('shipping/package.html',active_nav='dispatch',package=package,candidate=candidate,latest_id=latest,
        manifest=manifest,documents=manifest['documents'][(doc_page-1)*50:doc_page*50],doc_page=doc_page,doc_pages=doc_pages,
        doc_page_url=lambda page:url_for('main.dispatch_package',package_id=package_id,back=_dispatch_back(),doc_page=page),delivery=delivery,status=delivery['status'] if delivery else ('cancelled' if package['discarded_at'] else 'prepared'),labels=LABELS,last_sent=sent,
        back=_dispatch_back(),default_word_subject=('Erneut: MD-Unterlagen Durchlauf {years}' if manifest.get('redelivery') else DEFAULT_WORD_SUBJECT),default_word_body=('{greeting}\n\nWie gewünscht erhältst du die bereits zugestellten Formulare nochmals unverändert. Wenn du die erste Fassung bereits bearbeitet hast, arbeite mit deinem bisherigen Bearbeitungsstand weiter. Der Anhang enthält diese lokalen Ergänzungen nicht.\n\nFreundliche Grüsse\nHR' if manifest.get('redelivery') else DEFAULT_WORD_BODY),
        date_label=date_label,hr_sender=current_app.config['HR_MAILBOX_EMAIL'])


@bp.get("/ruecklaeufe")
def returns_overview():
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        from .services import intake_views
        tab=request.args.get('tab') or ('mail' if any(k.startswith('mail_') for k in request.args) else 'documents')
        if tab not in ('documents','mail','returns'):abort(400,'Unbekannte Eingangsansicht.')
        data={}
        try:
            if tab=='documents':
                data=intake_views.documents(get_db(),query=request.args.get('pdf_q',''),
                    status=request.args.get('pdf_status','pending'),page=request.args.get('pdf_page',1,type=int))
            elif tab=='mail':
                data=mail_inbox_overview(get_db(),query=request.args.get('mail_q',''),
                    status=request.args.get('mail_status','open'),page=request.args.get('mail_page',1,type=int))
                data['mail_status_labels']={'open':'Zu bearbeiten',**data['mail_status_labels']}
                from .services import mail_scans
                data.update(mail_scans.overview(get_db(),scan_id=request.args.get('mail_scan',type=int),
                    page=request.args.get('mail_text_page',1,type=int),before=request.args.get('mail_before',type=int)))
            else:
                data=intake_views.returns(get_db(),q=request.args.get('q',''),state=request.args.get('state','open'),page=request.args.get('page',1,type=int))
        except ValueError as exc:abort(400,str(exc))
        if tab=='documents':
            from .return_rule_routes import page_state
            data.update(page_state(get_db()))
        return render_template('intake/index.html',active_nav='returns',tab=tab,counts=intake_views.counts(get_db()),
            pdf_states=intake_views.PDF_STATES,date_label=intake_views.date_label,mail_schedule=schedule_state(get_db()),**data)
    connection = get_db()
    cockpit = cockpit_overview(
        connection, selected_cycle_id=request.args.get("cycle_id", type=int)
    )
    selected_cycle = cockpit.get("selected_cycle")
    return render_template(
        "returns.html",
        mail_schedule=schedule_state(connection),
        **workflow.pdf_queue(connection,query=request.args.get('pdf_q',''),status=request.args.get('pdf_status','pending'),page=request.args.get('pdf_page',1,type=int)),
        active_nav="returns",
        **cockpit,
        feedback_collections=word_feedback.collections(connection),
        feedback_bundles=feedback_overview(
            connection,
            cycle_id=selected_cycle["id"] if selected_cycle else None,
        ),
        **mail_inbox_overview(
            connection,
            page=request.args.get("mail_page", default=1, type=int) or 1,
            query=request.args.get("mail_q", ""),
            status=request.args.get("mail_status", ""),
        ),
    )


@bp.get("/sap-export")
def sap_exports():
    connection = get_db()
    return render_template(
        "sap_exports.html",
        active_nav="sap_export",
        cycle_status_labels=CYCLE_STATUS_LABELS,
        export_batches=sap_export_batches(connection),
        **dashboard_data(connection),
    )


@bp.get("/auswertungen")
def analytics():
    connection = get_db()
    cycle_id = request.args.get("cycle_id", type=int)
    org_unit = request.args.get("org_unit", "").strip()
    event_type = request.args.get("event_type", "").strip()
    minimum_group_size = current_app.config["ANALYTICS_MIN_GROUP_SIZE"]
    try:data=analytics_data(connection,cycle_id=cycle_id,org_unit=org_unit,event_type=event_type,minimum_group_size=minimum_group_size)
    except ValueError as exc:abort(400,str(exc))
    pages=max(1,(len(data['form_fields'])+24)//25)
    page=min(max(request.args.get('form_page',1,type=int),1),pages)
    return render_template('analytics.html',active_nav='analytics',selected_cycle_id=cycle_id,
        selected_org_unit=org_unit,selected_event_type=event_type,form_page=page,form_pages=pages,
        visible_form_fields=data['form_fields'][(page-1)*25:page*25],**analysis_options(connection),**data)


@bp.get('/hr-klaerungen')
def hr_clarifications():
    cycle_id=request.args.get('cycle_id',type=int);org_unit=request.args.get('org_unit','');event_type=request.args.get('event_type','')
    try:data=analytics_data(get_db(),cycle_id=cycle_id,org_unit=org_unit,event_type=event_type,minimum_group_size=current_app.config['ANALYTICS_MIN_GROUP_SIZE'])
    except ValueError as exc:abort(400,str(exc))
    rows=data['followups'];pages=max(1,(len(rows)+24)//25);page=min(max(request.args.get('page',1,type=int),1),pages)
    return render_template('hr_clarifications.html',active_nav='work',rows=rows[(page-1)*25:page*25],page=page,pages=pages,
        total=len(rows),selected_cycle_id=cycle_id,selected_org_unit=org_unit,selected_event_type=event_type,**analysis_options(get_db()))



@bp.post('/hr-followups/<case_id>/<topic>')
def save_hr_followup(case_id,topic):
    status=request.form.get('status','')
    if topic not in ('career','higher_manager','permissions') or status not in ('offen','kontaktiert','abgeschlossen'): abort(400)
    db=get_db()
    if not db.execute('SELECT 1 FROM dialog_cases WHERE case_id=?',(case_id,)).fetchone(): abort(404)
    try:
        db.execute('BEGIN IMMEDIATE')
        previous=db.execute('SELECT updated_at FROM hr_followups WHERE case_id=? AND topic=?',(case_id,topic)).fetchone()
        if (previous['updated_at'] if previous else '') != request.form.get('revision',''):
            raise ValueError('Der Kontaktstatus wurde inzwischen geändert. Bitte neu laden.')
        db.execute("""INSERT INTO hr_followups(case_id,topic,status,note,updated_at) VALUES (?,?,?,?,?)
            ON CONFLICT(case_id,topic) DO UPDATE SET status=excluded.status,note=excluded.note,updated_at=excluded.updated_at""",
            (case_id,topic,status,request.form.get('note','').strip(),workflow.stamp()))
        db.commit();audit('hr_followup_updated','dialog_case',case_id,topic=topic,status=status)
        flash('Kontaktstatus gespeichert.','success')
    except ValueError as exc:
        db.rollback();flash(str(exc),'error')
    return redirect(url_for('main.hr_clarifications',cycle_id=request.form.get('cycle_id'),org_unit=request.form.get('org_unit',''),event_type=request.form.get('event_type',''),page=request.form.get('page',1,type=int)))


@bp.get("/administration")
@system_admin_required
def administration():
    import socket
    hostname = socket.gethostname()
    port = current_app.config.get('SERVER_BIND_PORT')
    return render_template(
        "administration.html", active_nav="administration",
        server_hostname=hostname,
        public_base_url=current_app.config.get('PUBLIC_BASE_URL',''),
        server_bind_host=current_app.config.get('SERVER_BIND_HOST','Nicht vom Starter gemeldet'),
        server_bind_port=port,
        hostname_url=('http://' + hostname + ':' + str(port)) if port else '',
        audit_entries=audit_rows(get_db()), backups=list_backups(_backup_root()),
    )


@bp.post("/administration/backups")
@system_admin_required
def create_backup():
    result = create_system_backup(
        get_db(), database_path=Path(current_app.config["DATABASE"]),
        storage_root=Path(current_app.config["STORAGE_ROOT"]),
        dossier_root=Path(current_app.config["DOSSIER_HANDOFF_ROOT"]),
        backup_root=_backup_root(),
    )
    audit(
        "system_backup_created", "backup", result["filename"],
        sha256=result["sha256"], file_count=result["file_count"],
    )
    return send_file(
        result["path"], as_attachment=True, download_name=result["filename"],
        mimetype="application/zip",
    )


@bp.post("/administration/backups/<path:filename>/download")
@system_admin_required
def download_backup(filename: str):
    if filename != Path(filename).name:
        abort(404)
    path = _backup_root() / filename
    if not path.is_file() or not filename.startswith("MD_Backup_"):
        abort(404)
    audit("system_backup_downloaded", "backup", filename)
    return send_file(path, as_attachment=True, download_name=filename, mimetype="application/zip")


@bp.post("/administration/restore")
@system_admin_required
def restore_backup():
    request.max_content_length = current_app.config["MAX_BACKUP_CONTENT_LENGTH"]
    upload = request.files.get("backup_file")
    if not upload or not upload.filename or not upload.filename.lower().endswith(".zip"):
        flash("Bitte wähle eine MD-Backup-ZIP-Datei aus.", "error")
        return redirect(url_for("main.administration"))
    if request.form.get("confirmation", "").strip() != "WIEDERHERSTELLEN":
        flash("Bitte bestätige den Restore mit WIEDERHERSTELLEN.", "error")
        return redirect(url_for("main.administration"))
    backup_root = _backup_root()
    uploaded_path = backup_root / f"Restore_Upload_{uuid.uuid4().hex}.zip"
    upload.save(uploaded_path)
    current_email = g.user["email"] if g.user else ""
    try:
        safety = create_system_backup(
            get_db(), database_path=Path(current_app.config["DATABASE"]),
            storage_root=Path(current_app.config["STORAGE_ROOT"]),
            dossier_root=Path(current_app.config["DOSSIER_HANDOFF_ROOT"]),
            backup_root=backup_root,
        )
        audit(
            "system_restore_started", "backup", upload.filename,
            safety_backup=safety["filename"],
        )
        close_db()
        result = restore_system_backup(
            uploaded_path, database_path=Path(current_app.config["DATABASE"]),
            storage_root=Path(current_app.config["STORAGE_ROOT"]),
            dossier_root=Path(current_app.config["DOSSIER_HANDOFF_ROOT"]),
        )
        restored = connect_database(current_app.config["DATABASE"])
        try:
            user = restored.execute(
                "SELECT id FROM app_users WHERE email = ? COLLATE NOCASE", (current_email,)
            ).fetchone()
            restored.execute(
                """
                INSERT INTO audit_log (user_id, action, object_type, object_id, details_json, created_at)
                VALUES (?, 'system_restore_completed', 'backup', ?, ?, ?)
                """,
                (
                    user["id"] if user else None, upload.filename,
                    json.dumps({"source_created_at": result["created_at"], "safety_backup": safety["filename"]}, ensure_ascii=False),
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )
            restored.commit()
        finally:
            restored.close()
    except (OSError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.administration"))
    finally:
        uploaded_path.unlink(missing_ok=True)
    session.clear()
    flash("Das Backup wurde wiederhergestellt. Bitte melde dich erneut an.", "success")
    return redirect(url_for("auth.login"))


@bp.post("/auswertungen/export")
def export_analytics():
    report = request.form.get("report", "")
    cycle_id = request.form.get("cycle_id", type=int)
    org_unit = request.form.get("org_unit", "").strip()
    event_type = request.form.get("event_type", "").strip()
    try:
        data = analytics_data(
            get_db(), cycle_id=cycle_id, org_unit=org_unit, event_type=event_type,
            minimum_group_size=current_app.config["ANALYTICS_MIN_GROUP_SIZE"],
        )
        filename, content = analytics_csv(report, data)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for(
            "main.analytics", cycle_id=cycle_id, org_unit=org_unit,
            event_type=event_type,
        ))
    audit(
        "analytics_exported", "analytics", report,
        cycle_id=cycle_id, org_unit=org_unit, event_type=event_type,
        row_count=(2+3*(len(data["person_statistics"])+len(data["word_statistics"]))) if report=="summary" else len(data["followups"] if report == "followups" else data["career_requests"] if report == "career_requests" else data["form_fields"] if report == "form_fields" else data["timings"] if report == "timings" else data["ratings"] if report == "ratings" else data["competencies"]),
    )
    return send_file(
        BytesIO(content), as_attachment=True, download_name=filename,
        mimetype="text/csv; charset=utf-8",
    )


@bp.post("/imports")
def upload_sap_import():
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        from .sap_routes import upload
        return upload()
    upload = request.files.get("sap_file")
    if not upload or not upload.filename:
        flash("Bitte wähle einen SAP-Excel-Export aus.", "error")
        return redirect(url_for("main.master_data"))
    if not upload.filename.lower().endswith(".xlsx"):
        flash("Der SAP-Import muss eine XLSX-Datei sein.", "error")
        return redirect(url_for("main.master_data"))

    stored_name = _stored_name(upload.filename)
    path = _storage_dir("sap_imports") / stored_name
    upload.save(path)
    try:
        result = import_sap_workbook(
            get_db(),
            path,
            original_filename=upload.filename,
            stored_filename=stored_name,
        )
    except Exception as exc:
        path.unlink(missing_ok=True)
        flash(str(exc), "error")
        return redirect(url_for("main.master_data"))

    message = (
        f"SAP-Import {result.import_id}: {result.employee_count} Personen und "
        f"{result.reporting_line_count} Führungslinien übernommen."
    )
    if result.ignored_bg_zero_count:
        message += f" {result.ignored_bg_zero_count} BG-0-Zeile(n) ignoriert."
    if result.exact_duplicate_count:
        message += f" {result.exact_duplicate_count} identische Dublette(n) dedupliziert."
    if result.conflict_count:
        message += f" {result.conflict_count} Konflikt(e) sind in der Prüfliste offen."
    if result.warnings:
        message += f" {len(result.warnings)} Hinweis(e) beachten."
    synchronized = synchronize_open_cycles(get_db(), sap_import_id=result.import_id)
    try:
        # The open returns are decided again with the new master data; never fails the import.
        from .services.return_decisions import after_master_data_change
        after_master_data_change(get_db())
    except Exception:
        pass
    if synchronized["cycles"]:
        message += (
            f" {synchronized['cycles']} offene Durchlauf/Durchläufe aktualisiert: "
            f"{synchronized['added']} neue und {synchronized['deactivated']} nicht mehr "
            "aktive Führungslinie(n)."
        )
    audit(
        "sap_import_completed", "sap_import", str(result.import_id),
        employee_count=result.employee_count,
        reporting_line_count=result.reporting_line_count,
        exact_duplicate_count=result.exact_duplicate_count,
        conflict_count=result.conflict_count,
        synchronized_cycles=synchronized["cycles"],
    )
    flash(message, "success")
    return redirect(url_for("main.master_data"))


@bp.get("/imports/<int:import_id>")
def import_detail(import_id: int):
    connection = get_db()
    imported = connection.execute("SELECT * FROM sap_imports WHERE id = ?", (import_id,)).fetchone()
    if not imported:
        abort(404)
    issues = connection.execute(
        """
        SELECT * FROM sap_import_issues
        WHERE sap_import_id = ?
        ORDER BY CASE severity WHEN 'blocking' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END,
                 person_number, employment_assignment, id
        """,
        (import_id,),
    ).fetchall()
    return render_template(
        "import_detail.html", imported=imported, issues=issues, active_nav="master_data"
    )


@bp.post("/cycles")
def add_cycle():
    try:
        review_year = int(request.form.get("review_year", ""))
        sap_import_id = int(request.form.get("sap_import_id", ""))
        cycle_id = create_cycle(
            get_db(), review_year=review_year, sap_import_id=sap_import_id
        )
    except (TypeError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.dialogs"))
    audit("cycle_created", "cycle", str(cycle_id), review_year=review_year)
    flash(f"Jahresprozess {review_year}/{review_year + 1} wurde angelegt.", "success")
    return redirect(url_for("main.cycle_detail", cycle_id=cycle_id))


@bp.get("/cycles/<int:cycle_id>")
def cycle_detail(cycle_id: int):
    try:
        cycle, managers = cycle_overview(get_db(), cycle_id)
    except LookupError:
        abort(404)
    manager_rows = []
    for row in managers:
        item = dict(row)
        manager_rows.append(item)
    return render_template(
        "cycle.html", cycle=cycle, managers=manager_rows,
        word_status={item['manager_pn']: item for item in word_dispatch_candidates(get_db(),cycle_id=cycle_id,template_paths=current_app.config['WORD_TEMPLATE_PATHS'])},
        export_batches=sap_export_batches(get_db(), cycle_id=cycle_id),
        closure_record=get_db().execute("SELECT * FROM workflow_cycle_closures WHERE cycle_id=?",(cycle_id,)).fetchone(),
        cycle_status_labels=CYCLE_STATUS_LABELS,
        active_nav="dialogs"
    )


@bp.post("/cycles/<int:cycle_id>/status")
def set_cycle_status(cycle_id: int):
    if current_app.config.get('HR_GOAL_WORKFLOW') and request.form.get('status')=='abgeschlossen':
        return redirect(url_for('export_work.close',cycle_id=cycle_id))
    try:
        old_status, new_status = change_cycle_status(
            get_db(), cycle_id=cycle_id,
            new_status=request.form.get("status", "").strip(),
            closure_reason=request.form.get('closure_reason',''),closure_owner=request.form.get('closure_owner',''),external_checked=request.form.get('external_checked')=='yes',
        )
    except LookupError:
        abort(404)
    except ValueError as exc:
        flash(str(exc), "error")
    else:
        audit(
            "cycle_status_changed", "cycle", str(cycle_id),
            old_status=old_status, new_status=new_status,
        )
        flash(
            f"Der Durchlauf befindet sich jetzt in der Phase "
            f"«{CYCLE_STATUS_LABELS[new_status]}».",
            "success",
        )
    return redirect(url_for("main.cycle_detail", cycle_id=cycle_id))


@bp.get("/cycles/<int:cycle_id>/managers/<manager_pn>")
def manager_detail(cycle_id: int, manager_pn: str):
    try:
        cycle, manager, cases, events = manager_case_overview(
            get_db(), cycle_id, manager_pn
        )
    except LookupError:
        abort(404)
    return render_template(
        "manager.html",
        cycle=cycle,
        manager=manager,
        cases=cases,
        events=events,
        word_templates=word_template_status(current_app.config["WORD_TEMPLATE_PATHS"]),
        word_packages=get_db().execute("SELECT id,created_at FROM word_dispatch_packages WHERE cycle_id=? AND manager_pn=? ORDER BY id DESC LIMIT 5", (cycle_id,manager_pn)).fetchall(),
        active_nav="dialogs",
    )


def _analysis_return():
    from urllib.parse import urlsplit
    value=request.values.get('back','');parsed=urlsplit(value)
    return value if not parsed.scheme and not parsed.netloc and '\\' not in value and parsed.path in ('/hr-klaerungen','/auswertungen') else ''


@bp.get("/cycles/<int:cycle_id>/cases/<case_id>")
def case_detail(cycle_id: int, case_id: str):
    try:
        detail = case_review_detail(get_db(), cycle_id=cycle_id, case_id=case_id)
    except LookupError:
        abort(404)
    declined_returns=get_db().execute(
        "SELECT id,original_filename,created_at,review_note FROM word_pdf_imports WHERE case_id=? AND json_extract(NULLIF(reviewed_json,''),'$._intake_decision.action')='expect_current' ORDER BY id",(case_id,)).fetchall()
    return render_template(
        "case_detail.html", active_nav="dialogs", cycle_id=cycle_id, selection_back=_analysis_return(), declined_returns=declined_returns, **detail
    )


@bp.post("/cycles/<int:cycle_id>/cases/<case_id>/correction")
def correct_case(cycle_id: int, case_id: str):
    try:
        changed = correct_case_data(
            get_db(),
            cycle_id=cycle_id,
            case_id=case_id,
            values={
                field: request.form.get(field, "")
                for field in (
                    "official_scope", "dialog_date", "period_start", "period_end",
                    "overall_rating_code", "agreement",
                )
            },
            reason=request.form.get("reason", ""),
            user_id=g.user["id"] if g.user else None,
        )
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
    else:
        audit(
            "case_data_corrected", "dialog_case", case_id,
            fields=changed, reason=request.form.get("reason", "").strip(),
        )
        flash(f"{len(changed)} Angabe(n) wurden korrigiert.", "success")
    return redirect(url_for("main.case_detail", cycle_id=cycle_id, case_id=case_id,back=_analysis_return() or None))


@bp.post("/cycles/<int:cycle_id>/cases/<case_id>/replacement-pdf")
def replace_case_pdf(cycle_id: int, case_id: str):
    upload = request.files.get("replacement_pdf")
    reason = request.form.get("replacement_reason", "").strip()
    if not upload or not upload.filename or not upload.filename.lower().endswith(".pdf"):
        flash("Bitte wähle eine korrigierte PDF-Datei aus.", "error")
        return redirect(url_for("main.case_detail", cycle_id=cycle_id, case_id=case_id))
    stored_name = _stored_name(upload.filename)
    temporary = _storage_dir("pdf_pending") / stored_name
    upload.save(temporary)
    try:
        inspection = inspect_pdf(temporary)
        if inspection.data.get("case_id", "") != case_id:
            raise ValueError("Die korrigierte PDF-Datei gehört zu einem anderen MD-Fall.")
        target_case = get_db().execute(
            "SELECT cycle_id FROM dialog_cases WHERE case_id = ?", (case_id,)
        ).fetchone()
        if not target_case or target_case["cycle_id"] != cycle_id:
            raise ValueError("Der MD-Fall gehört zu einem anderen Durchlauf.")
        result = import_official_pdf(
            get_db(),
            path=temporary,
            original_filename=upload.filename,
            accepted_dir=_storage_dir("pdf_processed"),
            replacement_reason=reason,
        )
    except Exception as exc:
        rejected = _storage_dir("pdf_rejected") / stored_name
        if temporary.exists():
            shutil.move(str(temporary), str(rejected))
        flash(str(exc), "error")
    else:
        audit(
            "document_version_replaced", "official_document",
            str(result["document_id"]), case_id=case_id, reason=reason,
        )
        flash("Die korrigierte PDF-Version wurde übernommen und protokolliert.", "success")
    return redirect(url_for("main.case_detail", cycle_id=cycle_id, case_id=case_id))


@bp.post("/cycles/<int:cycle_id>/sap-export")
def download_sap_export(cycle_id: int):
    if current_app.config.get('HR_GOAL_WORKFLOW'):return redirect(url_for('export_work.export',cycle_id=cycle_id))
    try:
        batch = create_sap_upload_batch(
            get_db(),
            cycle_id=cycle_id,
            template_path=Path(current_app.root_path).parent / "templates" / "massenupload.xlsx",
            output_dir=_storage_dir("sap_exports"),
            user_id=g.user["id"] if g.user else None,
        )
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("main.sap_exports"))
    audit(
        "sap_export_batch_created", "sap_export_batch", str(batch["id"]),
        cycle_id=cycle_id, row_count=batch["row_count"], sha256=batch["sha256"],
    )
    return send_file(
        batch["path"],
        as_attachment=True,
        download_name=batch["filename"],
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.post("/sap-export-batches/<int:batch_id>/download")
def download_existing_sap_export(batch_id: int):
    try:
        batch = get_sap_export_batch(get_db(), batch_id)
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.sap_exports"))
    audit(
        "sap_export_batch_downloaded", "sap_export_batch", str(batch_id),
        cycle_id=batch["cycle_id"], sha256=batch["sha256"],
    )
    return send_file(
        Path(batch["stored_path"]), as_attachment=True,
        download_name=batch["filename"],
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.post("/cycles/<int:cycle_id>/managers/<manager_pn>/word-package")
def download_word_package(cycle_id: int, manager_pn: str):
    try:
        case_id = request.form.get('case_id','').strip()
        if case_id:
            path, manifest = create_word_package(
                get_db(), cycle_id=cycle_id, manager_pn=manager_pn,
                template_paths=current_app.config['WORD_TEMPLATE_PATHS'],
                output_dir=_storage_dir('word_packages'), case_id=case_id)
        else:
            _batch, result = prepare_word_batch(get_db(),cycle_id=cycle_id,manager_pns=[manager_pn],
                template_paths=current_app.config['WORD_TEMPLATE_PATHS'],output_dir=_storage_dir('word_dispatch'))
            path, manifest = result['packages'][0]['path'],result['packages'][0]['manifest']
    except (LookupError, ValueError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.manager_detail", cycle_id=cycle_id, manager_pn=manager_pn))
    audit("word_package_created", "word_package", manifest["export_id"],
          cycle_id=cycle_id, manager_pn=manager_pn,
          document_count=len(manifest["documents"]), sha256=manifest["sha256"])
    flash(f"{len(manifest['documents'])} Word-Vorlage(n) erzeugt. Bestehende Ausgaben bleiben erhalten. Ein Versand wurde nicht ausgelöst.", "success")
    warnings = manifest.get("goal_warnings", [])
    if warnings:
        flash(f"{len(warnings)} Rückblick(e) ohne Vorjahresziele. Details unter Versand beim erzeugten Paket prüfen." if not case_id else warnings[0], "warning")
    if manifest["skipped_cases"]:
        flash(f"{len(manifest['skipped_cases'])} Fall/Fälle ohne Rückblick-/Ausblickpflicht übersprungen.", "info")
    return send_file(path, as_attachment=True, download_name=path.name, mimetype="application/zip")


@bp.post("/word-pdf-preview")
def preview_word_pdfs():
    uploads = [item for item in request.files.getlist("word_pdf_files") if item and item.filename]
    if not uploads:
        flash("Bitte wähle mindestens ein Word-PDF aus.", "error")
        return redirect(url_for("main.returns_overview"))
    results = []
    for upload in uploads:
        result = {"filename": upload.filename}
        if not upload.filename.lower().endswith(".pdf"):
            result["error"] = "Bitte eine PDF-Datei auswählen."
        else:
            temporary = _storage_dir("word_pdf_preview") / _stored_name(upload.filename)
            try:
                upload.save(temporary)
                result.update(inspect_word_pdf(temporary))
            except ValueError as exc:
                result["error"] = str(exc)
            finally:
                temporary.unlink(missing_ok=True)
        results.append(result)
    return render_template("word_pdf_preview.html", active_nav="returns", results=results)


@bp.post("/pdf-returns")
def upload_pdf_returns():
    uploads = [item for item in request.files.getlist("pdf_files") if item and item.filename]
    if not uploads:
        flash("Bitte wähle mindestens ein PDF aus.", "error")
        return redirect(url_for("main.returns_overview"))

    imported: list[dict] = []
    errors: list[str] = []
    for upload in uploads:
        original_filename = upload.filename or "ruecklauf.pdf"
        if not original_filename.lower().endswith(".pdf"):
            errors.append(f"{original_filename}: kein PDF")
            continue
        stored_name = _stored_name(original_filename)
        temporary = _storage_dir("pdf_pending") / stored_name
        upload.save(temporary)
        try:
            imported.append(
                import_official_pdf(
                    get_db(),
                    path=temporary,
                    original_filename=original_filename,
                    accepted_dir=_storage_dir("pdf_processed"),
                    handoff_dir=_handoff_dir(),
                )
            )
        except Exception as exc:
            rejected = _storage_dir("pdf_rejected") / stored_name
            if temporary.exists():
                shutil.move(str(temporary), str(rejected))
            errors.append(f"{original_filename}: {exc}")

    if imported:
        flash(f"{len(imported)} PDF-Rücklauf/Rückläufe wurden ausgelesen.", "success")
    if errors:
        flash(" ".join(errors), "error")
    if len(imported) == 1:
        item = imported[0]
        case = get_db().execute(
            "SELECT manager_pn FROM dialog_cases WHERE case_id = ?", (item["case_id"],)
        ).fetchone()
        return redirect(
            url_for(
                "main.manager_detail",
                cycle_id=item["cycle_id"],
                manager_pn=case["manager_pn"],
            )
        )
    return redirect(url_for("main.returns_overview"))


def _mail_return_url():
    from urllib.parse import urlsplit
    back=request.form.get('back','')
    parsed=urlsplit(back)
    if parsed.path=='/ruecklaeufe' and not parsed.scheme and not parsed.netloc and '\\' not in back:
        return back
    return url_for('main.returns_overview',tab='mail',_anchor='postfach') if current_app.config.get('HR_GOAL_WORKFLOW') else url_for('main.returns_overview')+'#postfach'


@bp.post("/mail-inbox/schedule")
def configure_mail_schedule():
    enabled = request.form.get('enabled') == '1'
    if enabled and not current_app.config.get('OUTLOOK_MAILBOX_NAME'):
        flash('Bitte zuerst das Outlook-Postfach konfigurieren.', 'error')
    else:
        get_db().execute('UPDATE mail_scan_schedule SET enabled=? WHERE id=1', (int(enabled),))
        get_db().commit()
        audit('mail_scan_schedule_changed', 'mail_scan_schedule', '1', enabled=enabled)
        flash('Automatische Postfachprüfung aktiviert.' if enabled else 'Automatische Postfachprüfung deaktiviert.', 'success')
    return redirect(_mail_return_url())


@bp.post('/mail-inbox/<int:message_id>/retry')
def retry_mail_message(message_id):
    from .services.outlook_lock import package_lock
    try:
        with package_lock(Path(current_app.config['DATABASE']).with_suffix('.mail-scan')):
            db=get_db()
            row=db.execute('SELECT status FROM inbound_mail_messages WHERE id=?',(message_id,)).fetchone()
            if not row or row['status'] not in ('new','failed'):
                raise ValueError('Nur unterbrochene Verarbeitungen können erneut gestartet werden.')
            db.execute("UPDATE inbound_mail_messages SET status='failed' WHERE id=?",(message_id,));db.commit()
        run_scan(current_app)
        flash('Postfach erneut geprüft. Bereits gesicherte Anhänge wurden beibehalten.','success')
    except (ValueError,OSError,RuntimeError) as exc:
        flash(str(exc),'error')
    return redirect(_mail_return_url())


@bp.get('/mail-attachments/<int:attachment_id>/original')
def mail_attachment_original(attachment_id):
    row=get_db().execute('SELECT stored_path,original_filename FROM inbound_mail_attachments WHERE id=?',(attachment_id,)).fetchone()
    if not row or not row['stored_path'] or not Path(row['stored_path']).is_file(): abort(404)
    return send_file(row['stored_path'],download_name=row['original_filename'],as_attachment=True)


@bp.post('/mail-inbox/<int:message_id>/forward-outcome')
def reconcile_mail_forward(message_id):
    from .services import mail_forwards
    from .services.outlook_lock import package_lock
    try:
        if not session.get('goal_csrf') or not secrets.compare_digest(session['goal_csrf'], request.form.get('csrf_token','')):
            abort(400)
        if request.form.get('checked') != 'yes' or request.form.get('outcome') not in ('submitted','not_submitted'):
            raise ValueError('Bitte zuerst den tatsächlichen Versandstand in Outlook prüfen.')
        with package_lock(Path(current_app.config['DATABASE']).with_suffix('.mail-scan')):
            mail_forwards.reconcile(get_db(), message_id,
                submitted=request.form['outcome']=='submitted', note=request.form.get('note',''))
        audit('mail_forward_reconciled','inbound_mail_message',str(message_id),outcome=request.form['outcome'])
        flash('Versandstand festgehalten. Der nächste Postfachscan setzt beim offenen Schritt fort.', 'success')
    except (ValueError,OSError,RuntimeError) as exc:
        flash(str(exc), 'error')
    return redirect(_mail_return_url())


@bp.post("/mail-inbox/scan")
def scan_mail_inbox():
    try:
        result = run_scan(current_app)
    except Exception as exc:
        flash(str(exc), "error")
    else:
        flash(
            f"Postfach gelesen: {result['read']} Nachricht(en), "
            f"{result['stored']} neue Anhänge gesichert, "
            f"{result['moved']} verarbeitet und verschoben, "
            f"{result['review']} zur HR-Prüfung, {result['ignored']} ohne MD-Bezug ignoriert, "
            f"{result['duplicates']} bereits bekannt, "
            f"{result['feedback_bundles']} Feedback-Sammel-PDF(s) erstellt, "
            f"{result['failed']} Nachricht(en)/Verarbeitungsschritt(e) fehlgeschlagen.",
            "warning" if result["errors"] else "success",
        )
        if result["errors"]:
            flash(" ".join(result["errors"]), "error")
    return redirect(_mail_return_url())


@bp.post("/mail-inbox/<int:message_id>/resolve")
def resolve_mail_message(message_id: int):
    try:
        result = resolve_inbound_message(
            get_db(),
            message_id=message_id,
            review_note=request.form.get("review_note", ""),
            mailbox_name=current_app.config["OUTLOOK_MAILBOX_NAME"],
            target_folder=current_app.config["OUTLOOK_TARGET_FOLDER"],
        )
    except (LookupError, ValueError, RuntimeError) as exc:
        flash(str(exc), "error")
    else:
        if result["status"] == "review_completed":
            audit(
                "inbound_mail_review_completed",
                "inbound_mail_message",
                str(message_id),
            )
            flash("Die E-Mail-Prüfung wurde als erledigt markiert.", "success")
        else:
            audit(
                "inbound_mail_moved",
                "inbound_mail_message",
                str(message_id),
                target_folder=result["target_folder"],
            )
            flash("Die Nachricht wurde in Outlook verschoben.", "success")
    return redirect(_mail_return_url())


@bp.get('/documents/<int:document_id>/original')
def document_original(document_id):
    document=get_db().execute('SELECT stored_path,original_filename FROM official_documents WHERE id=?',(document_id,)).fetchone()
    if not document or not Path(document['stored_path']).is_file(): abort(404)
    return send_file(document['stored_path'],download_name=document['original_filename'],mimetype='application/pdf')


@bp.post("/documents/<int:document_id>/signature-checked")
def mark_signature_checked(document_id: int):
    from .services.return_review import available as return_model
    if return_model(get_db()):
        return redirect(url_for('return_work.detail',document_id=document_id))
    try:
        result = confirm_digital_signature(
            get_db(), document_id=document_id, handoff_dir=_handoff_dir()
        )
    except OSError:
        get_db().rollback()
        flash('Die Dossierübergabe ist fehlgeschlagen. Prüfe, ob der Ablageordner erreichbar und beschreibbar ist. Der Fall bleibt zur Prüfung offen. Vor einem erneuten Versuch den PDF-Verlauf und Übergabeordner vergleichen; bei Unklarheit die Systemadministration beiziehen.', 'error')
        return redirect(request.referrer or url_for('main.returns_overview'))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("main.dashboard"))
    if result["scan_required"]:
        flash("Rückblick D/E: Der unterschriebene Scan muss noch geprüft werden.", "success")
    else:
        flash(
            f"Kopie von «{result['handoff_filename']}» für die Personaldossier-Ablage bereitgestellt.",
            "success",
        )
    return redirect(request.referrer or url_for("main.dashboard"))


@bp.post("/cases/<case_id>/scans/<document_kind>")
def upload_scan(case_id: str, document_kind: str):
    from .services.return_review import available as return_model
    if return_model(get_db()):
        doc=get_db().execute("SELECT id FROM official_documents WHERE case_id=? AND document_kind=? AND variant='digital' AND is_current=1",(case_id,document_kind)).fetchone()
        flash('Den Scan beim Rücklauf zuordnen. Ohne vorhandene Datenquelle den Scan über die PDF-Prüfung vollständig erfassen.','info')
        return redirect(url_for('return_work.detail',document_id=doc['id']) if doc else url_for('main.returns_overview'))
    if request.form.get('scan_checked') != 'yes':
        flash('Bitte Person, Zeitraum, Vollständigkeit und erforderliche Unterschriften am Scan prüfen und bestätigen.', 'error')
        return redirect(request.referrer or url_for('main.returns_overview'))
    upload = request.files.get("scan_file")
    if not upload or not upload.filename:
        flash("Bitte wähle den handschriftlich unterzeichneten PDF-Scan aus.", "error")
        return redirect(request.referrer or url_for("main.dashboard"))
    if not upload.filename.lower().endswith(".pdf"):
        flash("Der handschriftliche Rücklauf muss ein PDF sein.", "error")
        return redirect(request.referrer or url_for("main.dashboard"))

    stored_name = _stored_name(upload.filename)
    temporary = _storage_dir("scan_pending") / stored_name
    upload.save(temporary)
    try:
        result = import_handwritten_scan(
            get_db(),
            case_id=case_id,
            document_kind=document_kind,
            path=temporary,
            original_filename=upload.filename,
            handoff_dir=_handoff_dir(),
        )
    except Exception as exc:
        rejected = _storage_dir("scan_rejected") / stored_name
        if temporary.exists():
            shutil.move(str(temporary), str(rejected))
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("main.dashboard"))
    flash(
        f"Handschriftlicher Scan «{result['handoff_filename']}» für die Personaldossier-Ablage bereitgestellt.",
        "success",
    )
    return redirect(request.referrer or url_for("main.dashboard"))


@bp.app_errorhandler(413)
def file_too_large(_error):
    flash("Die Datei ist grösser als 25 MB.", "error")
    return redirect(url_for("main.dashboard"))


@bp.post("/word-pdf-imports")
def upload_word_pdfs():
    uploads = [item for item in request.files.getlist('word_pdf_files') if item and item.filename]
    if not uploads:
        flash('Bitte mindestens ein PDF auswählen.', 'error')
    ids = []
    for upload in uploads:
        temporary = _storage_dir('word_pdf_preview') / _stored_name(upload.filename)
        try:
            if upload.filename.lower().endswith(('.docx', '.docm')):
                from .services.word_returns import stage as stage_word
                upload.save(temporary)
                word_id = stage_word(get_db(), temporary, filename=upload.filename, directory=_storage_dir('word_returns'))
                if not word_id:
                    raise ValueError('Kein Word-Rückblick erkannt. Alte Ausblicke bitte über die Zielnachreichung einlesen.')
                flash(f'{upload.filename}: Word-Eingang gesichert. PDF-Stand beim Gesprächsteil prüfen.', 'info')
                continue
            if not upload.filename.lower().endswith('.pdf'):
                raise ValueError('Bitte eine PDF-Datei auswählen.')
            upload.save(temporary)
            item_id, duplicate = stage_pdf(get_db(), temporary, filename=upload.filename, directory=_storage_dir('word_pdf_imports'), auto_handoff_dir=_handoff_dir())
            ids.append(item_id)
            if duplicate:
                flash(f'{upload.filename}: bereits vorhanden; vorhandene Prüfung geöffnet.', 'info')
        except ValueError as exc:
            flash(f'{upload.filename}: {exc}', 'error')
        finally:
            temporary.unlink(missing_ok=True)
    if uploads and _file_taken_over():
        return redirect(url_for('main.returns_overview', tab='documents', cycle_id='', weiter='ablegen', _anchor='ergebnis'))
    return redirect(url_for('main.word_pdf_review', import_id=ids[0]) if len(ids)==1 else url_for('main.returns_overview'))


def _file_taken_over() -> bool:
    """End of an upload: file what the return rules took over, once for all files.

    True when more is left and this pass made progress: the list then goes on by itself.
    """
    from .return_rule_routes import DEFAULT_TIME_BUDGET, FILE_SESSION_KEY
    from .services import return_decisions
    result = return_decisions.file_pending(
        get_db(), Path(current_app.config["DOSSIER_HANDOFF_ROOT"]), g.user["id"] if g.user else None,
        time_budget=current_app.config.get('RETURN_RULES_TIME_BUDGET', DEFAULT_TIME_BUDGET))
    if result['interrupted']:
        if not result['technical']:
            flash('Der Personaldossier-Ausgang ist nicht erreichbar. Die übernommenen Dokumente werden später abgelegt.', 'error')
        return False
    # The continuation of an upload never carries on an earlier «Jetzt ablegen» (and its backlog).
    session.pop(FILE_SESSION_KEY, None)
    return bool(result['remaining'] and result['staged'])


@bp.route('/word-returns', methods=['GET', 'POST'])
def word_returns():
    from .services import word_returns as service
    if not service.available(get_db()):
        abort(404)
    session.setdefault('goal_csrf', secrets.token_urlsafe(32))
    if request.method == 'POST':
        if not secrets.compare_digest(request.form.get('csrf_token', ''), session['goal_csrf']):
            abort(400)
        try:
            service.assign(get_db(), request.form.get('word_id', type=int), request.form.get('obligation_id', type=int), request.form.get('note', ''))
            audit('word_return_assigned', 'word_return', str(request.form.get('word_id', type=int)),
                  obligation_id=request.form.get('obligation_id', type=int), reason=request.form.get('note', ''))
            flash('Word-Eingang zugeordnet. Das PDF bleibt erforderlich.', 'success')
        except ValueError as exc:
            flash(str(exc), 'error')
        return redirect(url_for('main.word_returns'))
    from .services.hr_views import page
    q = request.args.get('q', '').strip()
    result = page(get_db(), '''SELECT w.*,p.first_name,p.last_name,o.case_id,o.cycle_id
        FROM hr_word_returns w LEFT JOIN hr_resolved_obligations o ON o.id=w.obligation_id
        LEFT JOIN persons p ON p.person_number=o.employee_pn
        WHERE w.original_filename LIKE ?''', ['%'+q+'%'], number=request.args.get('page', 1, type=int),
        order='w.obligation_id IS NOT NULL,w.id DESC')
    for row in result['rows']:
        row['parsed'] = json.loads(row['parsed_json'])
    choices = [dict(row) for row in get_db().execute('''SELECT * FROM hr_resolved_obligations WHERE document_kind='review'
        AND first_name||' '||last_name||' '||employee_pn LIKE ? ORDER BY last_name,first_name,id LIMIT 50''', ['%'+request.args.get('person', '').strip()+'%']).fetchall()
        if row['case_id']]
    from .services.part_responsibilities import resolve
    for choice in choices:
        part = resolve(get_db(), choice['case_id'], 'review')
        choice.update(period_start=part['period_start'], period_end=part['period_end'], manager_name=part['manager_name'])
    return render_template('intake/word_returns.html', active_nav='returns', csrf_token=session['goal_csrf'], choices=choices, **result)


@bp.get('/word-returns/<int:word_id>/original')
def word_return_original(word_id):
    row = get_db().execute('SELECT * FROM hr_word_returns WHERE id=?', (word_id,)).fetchone()
    if not row:
        abort(404)
    return send_file(row['stored_path'], as_attachment=True, download_name=row['original_filename'])


def _reviewed_word_form(form):
    data={key:form.get(key,'').strip() for key in ('document_kind','pn','manager_pn','period_start','period_end','dialog_date','conducted','rating','probation','employment_continues','no_md_reason','higher_manager_requested','sap_current','career_requested')}
    from .services.word_pdf import NARRATIVE_FIELDS
    result={'data':data,'scope':form.get('scope',''),'source_role':form.get('source_role','digital'),'assessments':{},'scan_required':form.get('scan_required')=='yes',
            'narratives':{key: form.get('narrative_'+key,'').strip() for key in NARRATIVE_FIELDS if form.get('narrative_present_'+key)=='yes' or form.get('narrative_'+key,'').strip()}}
    for group in ('performance','development'):
        keys=('title','criteria','steps','target_date') + (('competency',) if group=='development' else ())
        columns={key:form.getlist(group+'_'+key) for key in keys}
        rows=[]
        for i in range(len(columns['title'])):
            row={key:(values[i].strip() if i<len(values) else '') for key,values in columns.items()}
            if any(row[key] for key in ('title','criteria','steps','target_date')):
                rows.append(row)
        result[group+'_goals']=rows
    for tag,name in COMPETENCY_TAGS.items():
        text=form.get('assessment_'+tag,'').strip()
        if text:
            result['assessments'][name]=text
    return result


@bp.route('/word-pdf-imports/<int:import_id>', methods=['GET','POST'])
def word_pdf_review(import_id):
    connection=get_db()
    from urllib.parse import urlsplit
    goal_back=request.values.get('back','')
    parsed_back=urlsplit(goal_back)
    if parsed_back.scheme or parsed_back.netloc or '\\' in goal_back or not (
        parsed_back.path in ('/ruecklaeufe','/arbeit/ziele') or parsed_back.path.startswith(('/arbeit/ziele/','/arbeit/dialogteile/aktionen/'))):
        goal_back=''
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        session.setdefault('goal_csrf',secrets.token_urlsafe(32))
        routed=connection.execute('SELECT source_id FROM hr_goal_origins WHERE pdf_import_id=?',(import_id,)).fetchone()
        if routed:
            return redirect(url_for('goal_work.source',source_id=routed['source_id'],**({'back':goal_back} if goal_back else {})))
    item=connection.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
    if not item:
        abort(404)
    from .services.mail_forwards import external
    if external(connection, import_id):
        if request.method == 'POST':
            abort(409, 'Dieser Probezeiteingang wurde vollständig an die Postfachbetreuung übergeben.')
        return render_template('intake/external_probation.html', item=item)
    state=workflow.pdf_state(connection,import_id)
    parsed=json.loads(item['parsed_json'])
    if parsed.get('data',{}).get('document_kind') == 'feedback':
        return redirect(url_for('main.feedback_review', import_id=import_id), code=307 if request.method=='POST' else 302)
    if not parsed.get('identity_hints') and not parsed.get('identity_conflicts'):
        from .services.return_identity import supplement_identity
        supplement_identity(parsed, item['original_filename'])
    reviewed=json.loads(item['reviewed_json']) if item['reviewed_json'] else parsed
    form=request.form.copy()
    selection_error=''
    if current_app.config.get('HR_GOAL_WORKFLOW') and request.method=='POST' and form.get('action') not in ('not_md','reopen') and 'employment_id' in form:
        selected=connection.execute('SELECT person_number,assignment_number FROM employment_assignments WHERE id=?',(form.get('employment_id'),)).fetchone()
        if selected:
            form['pn']=selected['person_number'];form['assignment']=selected['assignment_number']
        elif form.get('employment_id') or form.get('action','confirm')=='confirm':
            selection_error='Bitte eine eindeutige Person und Anstellung aus der Namenssuche wählen.'
    if request.method=='POST' and form.get('action') not in ('not_md','reopen'):
        reviewed=_reviewed_word_form(form)
        if form.get('employment_id') and not selection_error:reviewed['data']['ans']=form.get('assignment','')
    if request.method=='POST' and request.form.get('refresh')!='yes':
        try:
            if selection_error:raise ValueError(selection_error)
            workflow.lock_pdf(connection,import_id,request.form.get('revision','0'))
            action=request.form.get('action','confirm')
            if current_app.config.get('HR_GOAL_WORKFLOW') and request.form.get('destination')=='historical' and action=='confirm':
                raise ValueError('Bitte den Ausblick über «Diesen Ausblick als Zielquelle bearbeiten» direkt prüfen und bestätigen.')
            if action in ('draft','dismiss','reopen','not_md'):
                reason=request.form.get('reason','').strip()
                if state['dismissed'] and action not in ('reopen','not_md'):
                    raise ValueError('Diese Prüfung ist zurückgestellt. Öffne sie zuerst wieder.')
                if action=='not_md':
                    reason=reason or 'Am Original geprüft: kein MD-Dokument.'
                    reviewed['_intake']={'classification':'not_md','classified_at':workflow.stamp()}
                elif action=='reopen':
                    reviewed.pop('_intake',None)
                else:
                    reviewed['_draft']={key:form.get(key,'') for key in ('assignment','case_id','destination','reason','employment_id')}
                connection.execute('UPDATE word_pdf_imports SET reviewed_json=? WHERE id=?',(json.dumps(reviewed,ensure_ascii=False),import_id))
                workflow.advance_pdf(connection,import_id,dismissed=int(action in ('dismiss','not_md')),reason=reason)
                connection.commit()
                audit('word_pdf_'+action,'word_pdf_import',str(import_id),reason=reason)
                flash({'draft':'Prüfentwurf gespeichert. Es wurden noch keine Fachdaten übernommen.','dismiss':'Prüfung zurückgestellt. Das Original bleibt erhalten; unter «Zurückgestellt» kannst du sie wieder öffnen.','reopen':'Prüfung wieder geöffnet.',
                       'not_md':'Als kein MD-Dokument ausgeschlossen. Dieser Eingang blockiert keine Rückblicke mehr. Das Original bleibt erhalten; du kannst den Ausschluss wieder aufheben.'}[action],'success')
                return redirect(url_for('main.word_pdf_review',import_id=import_id,**({'back':goal_back} if goal_back else {})))
            if action=='expect_current':
                from .services.part_responsibilities import resolve
                reason=request.form.get('reason','').strip()
                if not reason or request.form.get('checked')!='yes':
                    raise ValueError('Bitte Original und Zuordnung prüfen und den Entscheid begründen.')
                kind=parsed.get('data',{}).get('document_kind')
                part=resolve(connection,request.form.get('case_id',''),kind)
                if part['employee_pn']!=parsed.get('data',{}).get('pn') or not parsed.get('data',{}).get('manager_pn') or part['manager_pn']==parsed['data']['manager_pn']:
                    raise ValueError('Dieser Entscheid verlangt einen passenden Gesprächsteil mit abweichender Führungskraft.')
                if item['status']!='pending' or state['dismissed']:
                    raise ValueError('Dieser Eingang ist nicht mehr offen.')
                from .services.return_assignment import candidates as return_candidates
                if part['case_id'] not in {p['case_id'] for p in return_candidates(connection,parsed['data'])}:
                    raise ValueError('Person, Anstellung und Zeitraum passen nicht zum gewählten offenen Gesprächsteil.')
                original_decision=dict(parsed)
                original_decision['_intake_decision']={'action':'expect_current','reason':reason,'manager_pn':part['manager_pn']}
                connection.execute('UPDATE word_pdf_imports SET case_id=?,review_note=?,reviewed_json=? WHERE id=?',
                    (part['case_id'],'Aktuelle Fassung weiter erwarten: '+reason,json.dumps(original_decision,ensure_ascii=False),import_id))
                workflow.advance_pdf(connection,import_id,dismissed=1,reason='Aktuelle Fassung weiter erwarten: '+reason)
                connection.commit()
                audit('return_current_expected','word_pdf_import',str(import_id),reason=reason,case_id=part['case_id'])
                flash('Entscheid gespeichert. Der Gesprächsteil bleibt offen; das eingereichte Original bleibt im Verlauf.','success')
                return redirect(url_for('main.word_pdf_review',import_id=import_id))
            if state['dismissed']:
                raise ValueError('Diese Prüfung ist zurückgestellt. Bitte zuerst wieder öffnen.')
            if request.form.get('checked')!='yes':
                raise ValueError('Bitte die Prüfung am Original-PDF bestätigen.')
            from copy import deepcopy
            confirmed_review=deepcopy(reviewed)
            confirm_import(connection,import_id,reviewed=confirmed_review,assignment=form.get('assignment','').strip(),case_id=request.form.get('case_id','').strip(),historical=request.form.get('destination')=='historical',reason=request.form.get('reason','').strip(),user_id=g.user['id'] if g.user else None)
            reviewed=confirmed_review
            if reviewed.get('filled_fields',{}).get('dialog_date'):
                flash('Fehlendes Gesprächsdatum mit '+reviewed['data']['dialog_date']+' ergänzt.','success')
            audit('word_pdf_imported','word_pdf_import',str(import_id))
            status = connection.execute('SELECT status FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()['status']
            if status == 'historical':
                message = 'Nachgereichte Zielquelle übernommen. Neue Word-Ausgaben berücksichtigen diese Ziele; bestehende Ausgaben bleiben unverändert.'
            elif status == 'duplicate':
                message = 'Inhaltliche Dublette erkannt. Es wurden keine zusätzlichen Fachdaten übernommen.'
            elif reviewed['data'].get('conducted') == 'nein':
                from .services import return_review
                if return_review.available(connection):
                    doc = connection.execute('SELECT official_document_id FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
                    flash('Verzicht übernommen. Das Original kann für das Dossier bereitgestellt werden.','success')
                    return redirect(url_for('return_work.detail',document_id=doc['official_document_id']))
                message = 'Nichtdurchführung übernommen. Der Nachweis bleibt gespeichert.'
            else:
                doc = connection.execute('SELECT official_document_id FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
                from .services import return_review
                if return_review.available(connection):
                    flash('Angaben übernommen. Scan und Bereitstellung hier weiterbearbeiten.','success')
                    return redirect(url_for('return_work.detail',document_id=doc['official_document_id'],back=goal_back or url_for('main.returns_overview',tab='returns')))
                try:
                    released = confirm_digital_signature(connection, document_id=doc['official_document_id'], handoff_dir=_handoff_dir())
                    message = 'Angaben übernommen. Rückblick D/E: unterschriebenen Scan anfordern und im Fall prüfen; noch keine Roboterübergabe.' if released['scan_required'] else 'Angaben übernommen und Kopie im Roboter-Ordner bereitgestellt. Original bleibt im Projekt. Keine Unterschriftenprüfung erforderlich.'
                except (OSError, ValueError) as exc:
                    connection.rollback()
                    message = 'Angaben übernommen, aber Dossierübergabe noch offen: ' + str(exc) + ' Im Fall «Dossierübergabe erneut versuchen» verwenden.'
            flash(message, 'success')
            return redirect(url_for('main.word_pdf_review',import_id=import_id))
        except (ValueError,LookupError) as exc:
            connection.rollback()
            flash(str(exc),'error')
    candidates=matching_cases(connection,reviewed.get('data',{}))
    assignments=connection.execute('SELECT assignment_number,org_unit FROM employment_assignments WHERE person_number=? ORDER BY assignment_number',(reviewed.get('data',{}).get('pn',''),)).fetchall()
    from .services.form_data import bounded_review_period
    for candidate in candidates:
        employment=connection.execute('SELECT entry_date,exit_date FROM employment_assignments WHERE person_number=? AND assignment_number=?',
                                      (candidate['employee_pn'],candidate['employment_assignment'])).fetchone()
        try:
            candidate['review_min'],candidate['review_max']=bounded_review_period(candidate['review_year'],
                employment['entry_date'] if employment else '',employment['exit_date'] if employment else '')
        except ValueError:
            candidate['review_min']=candidate['review_max']=''

    from .services import intake_views
    choices=intake_views.employment_choices(connection,person_number=reviewed.get('data',{}).get('pn','')) if reviewed.get('data',{}).get('pn') else []
    selected_employment=form.get('employment_id',reviewed.get('_draft',{}).get('employment_id',''))
    if not selected_employment:
        matching=[c for c in choices if c['assignment_number']==str(form.get('assignment',reviewed.get('_draft',{}).get('assignment',reviewed.get('data',{}).get('ans',''))))]
        if len(matching)==1:selected_employment=matching[0]['id']
        elif len(choices)==1:selected_employment=choices[0]['id']
    if selected_employment and not any(str(c['id'])==str(selected_employment) for c in choices):
        choices+=intake_views.employment_choices(connection,employment_id=selected_employment)
    selected_case = str(form.get('case_id', reviewed.get('_draft', {}).get('case_id', item['case_id'] or '')))
    if not selected_case and not parsed.get('identity_conflicts'):
        selected_assignment = next((c['assignment_number'] for c in choices if str(c['id'])==str(selected_employment)), '')
        proposals = [c for c in candidates if selected_assignment and c['employment_assignment']==selected_assignment
                     and c['active'] and c.get('event_status') not in ('cancelled', 'no_md')
                     and (not c.get('event_type') or (c['event_type']=='probation_review')==(reviewed.get('data',{}).get('probation')=='ja'))]
        # Exact period/manager may resolve multiple events, but never discard
        # all candidates or guess from the newest record.
        for keys in (('period_start', 'period_end'), ('manager_pn',)):
            exact = [c for c in proposals if all(reviewed.get('data',{}).get(k) and c[k]==reviewed['data'][k] for k in keys)]
            if len(proposals)>1 and exact:
                proposals=exact
        if len(proposals)==1:
            selected_case=proposals[0]['case_id']
    manager_choice=connection.execute('SELECT pn,first_name,last_name,org_unit FROM employees WHERE pn=?',(reviewed.get('data',{}).get('manager_pn',''),)).fetchone()
    for candidate in candidates:
        manager=connection.execute('SELECT first_name,last_name FROM employees WHERE pn=?',(candidate['manager_pn'],)).fetchone()
        candidate['manager_name']=(manager['first_name']+' '+manager['last_name']) if manager else 'Zuständigkeit klären'
        candidate['scope_label'] = SCOPE_LABELS.get(candidate['official_scope'] or candidate['suggested_scope'], 'Umfang klären')
    from .services.word_pdf import NARRATIVE_FIELDS
    from .services import return_review
    evidence_targets=[]
    return_document_id=None
    if return_review.available(connection) and item['official_document_id']:
        registered=connection.execute('SELECT document_id FROM hr_return_reviews WHERE document_id=?',(item['official_document_id'],)).fetchone()
        if registered:return_document_id=registered['document_id']
    if return_review.available(connection) and item['status']=='pending':
        for candidate in candidates:
            for document in connection.execute("SELECT id FROM official_documents WHERE case_id=? AND document_kind=? AND variant='digital' AND is_current=1",(candidate['case_id'],reviewed.get('data',{}).get('document_kind',''))):
                evidence_targets.append(return_review.view(connection,document['id'],include_history=False))
    if return_review.available(connection) and item['status']=='pending' and parsed.get('shared_scan_person') and not parsed.get('multiple_people'):
        evidence_targets=[return_review.view(connection,d['id'],include_history=False) for d in connection.execute(
            "SELECT id FROM official_documents WHERE employee_pn=? AND variant='digital' AND is_current=1 AND document_kind IN ('review','outlook')",(parsed['shared_scan_person'],))]
    return render_template('word_pdf_review.html',active_nav='returns',employment_choices=choices,selected_employment=selected_employment,selected_case=selected_case,manager_choice=manager_choice,goal_back=goal_back,item=item,parsed=parsed,reviewed=reviewed,pdf_state=state,candidates=candidates,evidence_targets=evidence_targets,return_document_id=return_document_id,assignments=assignments,competencies=COMPETENCY_TAGS,narrative_fields=NARRATIVE_FIELDS, scan_cases=connection.execute("SELECT d.case_id,d.cycle_id,e.first_name,e.last_name,d.employee_pn,c.employment_assignment,c.period_start,c.period_end FROM official_documents d JOIN dialog_cases c ON c.case_id=d.case_id JOIN employees e ON e.pn=d.employee_pn WHERE d.is_current=1 AND d.variant='digital' AND d.scan_required=1 AND d.handoff_status='waiting_scan'").fetchall())


@bp.post('/word-pdf-imports/<int:import_id>/scan')
def assign_inbound_scan(import_id):
    db=get_db()
    from .services.return_review import available as return_model
    if return_model(db):
        flash('Den gesicherten Scan in der PDF-Prüfung dem passenden Rücklauf zuordnen.','info')
        return redirect(url_for('main.word_pdf_review',import_id=import_id))
    try:
        if request.form.get('scan_checked')!='yes':
            raise ValueError('Bitte Zuordnung, vollständigen Inhalt und Unterschriften am Original-Scan bestätigen.')
        workflow.lock_pdf(db,import_id,request.form.get('revision','0'))
        if workflow.pdf_state(db,import_id)['dismissed']:
            raise ValueError('Bitte den zurückgestellten Eingang zuerst wieder öffnen.')
        item=db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
        result=import_handwritten_scan(db,case_id=request.form.get('case_id',''),document_kind='review',
            path=Path(item['stored_path']),original_filename=item['original_filename'],handoff_dir=_handoff_dir())
        db.execute("UPDATE word_pdf_imports SET status='imported',case_id=?,official_document_id=?,review_note='Unterschriebener Rückblick-Scan geprüft',reviewed_at=? WHERE id=?",(result['case_id'],result['document_id'],workflow.stamp(),import_id))
        workflow.advance_pdf(db,import_id);db.commit()
        audit('inbound_scan_checked','word_pdf_import',str(import_id),case_id=result['case_id'])
        flash('Geprüfter Scan als Kopie im Roboter-Ordner bereitgestellt. Original bleibt erhalten.','success')
    except (ValueError,LookupError,OSError) as exc:
        db.rollback();flash(str(exc),'error')
    return redirect(url_for('main.word_pdf_review',import_id=import_id))


@bp.get('/word-pdf-imports/<int:import_id>/original')
def word_pdf_original(import_id):
    item=get_db().execute('''SELECT w.original_filename,w.stored_path AS original_path,w.sha256,COALESCE(d.stored_path,w.stored_path) AS stored_path
        FROM word_pdf_imports w LEFT JOIN official_documents d ON d.id=w.official_document_id WHERE w.id=?''',(import_id,)).fetchone()
    if not item:
        abort(404)
    from .services.return_review import checked_file
    path=item['original_path'] if Path(item['original_path']).is_file() else item['stored_path']
    try:path=checked_file(path,item['sha256'])
    except ValueError:abort(409,'Das Original fehlt oder wurde verändert.')
    return send_file(path,download_name=item['original_filename'],mimetype='application/pdf')


@bp.post('/cycles/<int:cycle_id>/word-packages/batch')
def prepare_word_packages(cycle_id):
    try:
        selection = request.form.get('selection_mode','selected')
        if selection=='all':
            _cycle, managers = cycle_overview(get_db(),cycle_id)
            numbers = [row['manager_pn'] for row in managers]
        elif selection=='org_unit':
            if current_app.config.get('HR_GOAL_WORKFLOW'):
                return redirect(url_for('dispatch_stages.index',cycle_id=cycle_id,org_unit=request.form.get('org_unit','').strip()))
            numbers = _manager_pns_for_org_unit(get_db(),cycle_id,request.form.get('org_unit','').strip())
        elif selection=='selected':
            numbers = request.form.getlist('manager_pn')
        else:
            raise ValueError('Unbekannte Auswahl.')
        batch, result = prepare_word_batch(get_db(),cycle_id=cycle_id,manager_pns=numbers,
            template_paths=current_app.config['WORD_TEMPLATE_PATHS'],output_dir=_storage_dir('word_dispatch'))
        audit('word_dispatch_prepared','cycle',str(cycle_id),package_ids=[p['id'] for p in result['packages']])
        flash(f"{len(result['packages'])} Word-Paket(e) für Outlook vorbereitet. {len(result['skipped'])} Führungslinie(n) ohne Formularpflicht übersprungen.",'success')
        return redirect(url_for('main.dispatch',cycle_id=cycle_id,word_batch=batch.parent.name))
    except (ValueError,LookupError) as exc:
        flash(str(exc),'error')
        return redirect(url_for('main.dispatch',cycle_id=cycle_id))


@bp.get('/word-packages/batch/<batch_id>')
def download_word_batch(batch_id):
    import re
    if not re.fullmatch(r'WORD-BATCH-[0-9a-f]{32}',batch_id):
        abort(404)
    path = _storage_dir('word_dispatch') / batch_id / 'MD_Word_Sammelausgabe.zip'
    if not path.is_file():
        abort(404)
    return send_file(path,as_attachment=True,download_name=path.name)


@bp.get('/word-packages/<int:package_id>/download')
def download_prepared_word_package(package_id):
    row=get_db().execute('SELECT stored_path FROM word_dispatch_packages WHERE id=?',(package_id,)).fetchone()
    if not row or not Path(row['stored_path']).is_file():
        abort(404)
    return send_file(row['stored_path'],as_attachment=True,download_name=Path(row['stored_path']).name)


@bp.post('/cycles/<int:cycle_id>/word-mail-preview')
def preview_word_mail(cycle_id):
    cycle = get_db().execute('SELECT * FROM cycles WHERE id=?', (cycle_id,)).fetchone()
    if not cycle:
        abort(404)
    preview_id=request.form.get('preview_word_package_id',type=int)
    preview_package=None
    preview_manager=request.form.get('preview_manager_pn','')
    if preview_id:
        preview_package=get_db().execute("SELECT manager_pn,manifest_json FROM word_dispatch_packages WHERE id=? AND cycle_id=? AND discarded_at=''",(preview_id,cycle_id)).fetchone()
        if not preview_package:return {'error':'Ausgabe nicht gefunden.'},400
        preview_manager=preview_package['manager_pn']
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        manager=get_db().execute('''SELECT e.pn,e.first_name,e.salutation,TRIM(e.first_name||' '||e.last_name) AS name
            FROM employees e WHERE e.pn=? AND EXISTS(SELECT 1 FROM hr_resolved_obligations o
                WHERE o.cycle_id=? AND o.manager_pn=e.pn AND o.active=1 AND o.required=1
                AND o.document_kind IN ('review','outlook') AND o.event_status<>'cancelled')''',
            (preview_manager,cycle_id)).fetchone()
    else:
        manager = get_db().execute("""SELECT e.pn, e.first_name, e.salutation, TRIM(e.first_name || ' ' || e.last_name) AS name
            FROM employees e WHERE e.pn=? AND EXISTS
            (SELECT 1 FROM dialog_cases dc WHERE dc.cycle_id=? AND dc.manager_pn=e.pn AND dc.active=1)""",
            (preview_manager, cycle_id)).fetchone()
    if not manager:
        return {'error': 'Bitte eine Führungskraft für die Vorschau auswählen.'}, 400
    row = dict(cycle, manager_pn=manager['pn'], manager_name=manager['name'],
               manager_first_name=manager['first_name'], manager_salutation=manager['salutation'])
    package = preview_package or get_db().execute(
        "SELECT manifest_json FROM word_dispatch_packages WHERE cycle_id=? AND manager_pn=? "
        "AND discarded_at='' ORDER BY id DESC LIMIT 1", (cycle_id, manager['pn'])
    ).fetchone()
    if package:
        row['manifest_json'] = package['manifest_json']
    try:
        subject, body = word_message(row, sender_email=current_app.config['HR_MAILBOX_EMAIL'],
            subject_template=request.form.get('subject_template', ''), body_template=request.form.get('body_template', ''))
    except ValueError as exc:
        return {'error': str(exc)}, 400
    return {'subject': subject, 'body_html': body}


@bp.post('/cycles/<int:cycle_id>/word-mail')
def prepare_word_mail(cycle_id):
    try:
        result=dispatch_word_packages(get_db(),cycle_id=cycle_id,package_ids=request.form.getlist('word_package_id',type=int),
            template_paths=current_app.config['WORD_TEMPLATE_PATHS'],sender_email=current_app.config['HR_MAILBOX_EMAIL'],
            delivery_mode=request.form.get('delivery_mode','draft'),subject_template=request.form.get('subject_template',''),
            body_template=request.form.get('body_template',''),retry_confirmed=request.form.get('retry_confirmed')=='yes')
        audit('word_mail_processed','cycle',str(cycle_id),created=result['created'],sent=result['sent'],failed=result['failed'])
        flash(f"{result['created']} Outlook-Entwurf/Entwürfe erstellt, {result['sent']} direkt versendet, {result['failed']} fehlgeschlagen.",'error' if result['failed'] else 'success')
        for error in result['errors']:
            flash(error,'error')
    except (LookupError,ValueError) as exc:
        flash(str(exc),'error')
    return redirect(url_for('main.dispatch',cycle_id=cycle_id))


@bp.post('/word-packages/<int:package_id>/changes')
def resolve_word_change(package_id):
    from .services.dispatch_changes import resolve_change
    db=get_db()
    package=db.execute('SELECT cycle_id FROM word_dispatch_packages WHERE id=?',(package_id,)).fetchone()
    if not package:abort(404)
    try:
        item=next((x for x in word_dispatch_candidates(db,cycle_id=package['cycle_id'],template_paths=current_app.config['WORD_TEMPLATE_PATHS']) if x['id']==package_id),None)
        if not item or item['delivery_status']!='sent_confirmed':
            raise ValueError('Korrekturen hier nur für eine aktuelle, bestätigt versendete Ausgabe dokumentieren.')
        resolve_change(db,package_id=package_id,case_id=request.form.get('case_id',''),signature=request.form.get('signature',''),outcome=request.form.get('outcome',''),reason=request.form.get('reason',''),current_changes=item['source_changes'])
        audit('word_change_resolved','word_package',str(package_id),case_id=request.form.get('case_id'),outcome=request.form.get('outcome'))
        flash('Vorgehen dokumentiert. Der ursprüngliche Versandnachweis bleibt bestehen.','success')
    except ValueError as exc:flash(str(exc),'error')
    return redirect(url_for('main.dispatch',cycle_id=package['cycle_id'])+'#changes-'+str(package_id))


@bp.post('/word-packages/<int:package_id>/discard')
def discard_unused_word_package(package_id):
    row = get_db().execute('SELECT cycle_id FROM word_dispatch_packages WHERE id=?', (package_id,)).fetchone()
    if not row:
        abort(404)
    try:
        discard_word_package(get_db(), package_id)
        audit('word_package_discarded', 'word_package', str(package_id))
        flash('Ausgabe verworfen. Die vorherige nicht verworfene Ausgabe ist wieder massgebend; bestätigte Versände bleiben erhalten.', 'success')
    except ValueError as exc:
        flash(str(exc), 'error')
    return redirect(url_for('main.dispatch', cycle_id=row['cycle_id']))


@bp.post('/word-packages/<int:package_id>/confirm-sent')
def confirm_word_sent(package_id):
    row=get_db().execute('SELECT cycle_id FROM word_dispatch_packages WHERE id=?',(package_id,)).fetchone()
    if not row:
        abort(404)
    try:
        if request.form.get('sent_checked')!='yes':
            raise ValueError('Bitte den tatsächlichen Versand des Entwurfs in Outlook bestätigen.')
        confirm_word_draft_sent(get_db(),package_id)
        audit('word_draft_sent_confirmed','word_package',str(package_id))
        flash('Der manuelle Outlook-Versand ist bestätigt.','success')
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect(url_for('main.dispatch',cycle_id=row['cycle_id']))


@bp.post('/word-packages/<int:package_id>/discard-draft')
def discard_word_mail_draft(package_id):
    row=get_db().execute('SELECT cycle_id FROM word_dispatch_packages WHERE id=?',(package_id,)).fetchone()
    if not row:
        abort(404)
    try:
        if request.form.get('discard_checked')!='yes':
            raise ValueError('Bitte in Outlook prüfen, dass die Nachricht nicht versendet wurde, und einen vorhandenen Entwurf löschen.')
        discard_word_draft(get_db(),package_id)
        audit('word_draft_discarded','word_package',str(package_id))
        flash('Entwurf als verworfen markiert. Ein neues Paket kann erzeugt werden.','success')
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect(url_for('main.dispatch',cycle_id=row['cycle_id']))


@bp.get('/aufgaben')
def worklist():
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        return redirect(url_for('hr.work',**request.args.to_dict()))
    data=cockpit_overview(get_db(),selected_cycle_id=request.args.get('cycle_id',type=int))
    kind=request.args.get('kind','');query=request.args.get('q','').casefold()
    rows=[t for t in data['tasks'] if (not kind or t['kind']==kind) and (not query or query in (t['title']+' '+t['subject']+' '+t.get('context','')).casefold())]
    return render_template('worklist.html',active_nav='overview',rows=rows,kind=kind,query=query,kinds=sorted({t['kind'] for t in data['tasks']}),**data)


@bp.get('/einrichtung')
def setup_guide():
    from .services import return_decisions, return_overview
    return render_template('setup_guide.html',active_nav='help',checks=workflow.setup_checks(current_app.config,get_db()),
        return_rules=return_overview.setup_state(get_db(),return_decisions.ocr_reader()))


@bp.get('/hilfe')
def help_page():
    from .services.help_content import sections
    return render_template('help.html',active_nav='help',help_sections=sections(bool(current_app.config.get('HR_GOAL_WORKFLOW'))))


@bp.post('/dialog-events/<int:event_id>/attach')
def attach_dialog_event(event_id):
    try:
        cycle_id=request.form.get('cycle_id',type=int)
        reason=request.form.get('reason','')
        case_id=workflow.attach_event(get_db(),event_id,cycle_id,reason)
        audit('event_attached','dialog_event',str(event_id),cycle_id=cycle_id,reason=reason)
        flash('Ereignis zugeordnet. Hier kannst du den Fall prüfen und über die Führungslinie Word-Vorlagen erzeugen.','success')
        return redirect(url_for('main.case_detail',cycle_id=cycle_id,case_id=case_id))
    except ValueError as exc:
        flash(str(exc),'error')
        return redirect(url_for('main.dialogs',unassigned='yes'))


@bp.post('/dialog-events/<int:event_id>/cancel')
def cancel_dialog_event(event_id):
    try:
        workflow.cancel_manual_event(get_db(),event_id,request.form.get('reason',''))
        audit('event_cancelled','dialog_event',str(event_id),reason=request.form.get('reason',''))
        flash('Manuelles Ereignis aufgehoben. Es bleibt nachvollziehbar gespeichert.','success')
    except ValueError as exc:flash(str(exc),'error')
    return redirect(url_for('main.dialogs'))


@bp.get('/hilfe/dokument/<name>')
def help_document(name):
    if name not in {'HR_BETREUUNG.md','BUEROTEST.md','PLAN_B_WORD_PDF.md','BETRIEBSKONZEPT.md','FLASK_SQLITE_MVP.md','ANFORDERUNGEN.md'}:abort(404)
    return send_file(Path(current_app.root_path).parent/'docs'/name,as_attachment=True,download_name=name)


@bp.get('/cycles/<int:cycle_id>/abschluss')
def cycle_closure(cycle_id):
    cycle=get_db().execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    if not cycle:abort(404)
    if current_app.config.get('HR_GOAL_WORKFLOW'):return redirect(url_for('export_work.close',cycle_id=cycle_id))
    return render_template('cycle_closure.html',active_nav='dialogs',cycle=cycle,summary=workflow.closure_summary(get_db(),cycle_id))


@bp.app_errorhandler(OSError)
def storage_problem(error):
    get_db().rollback()
    reference=uuid.uuid4().hex[:10]
    current_app.logger.exception('Dateisystemfehler %s',reference)
    return render_template('operation_error.html',reference=reference),503


@bp.post('/word-packages/<int:package_id>/resolve-interrupted')
def resolve_interrupted_word(package_id):
    from .services.word_dispatch import resolve_interrupted_delivery
    try:
        if request.form.get('outlook_checked')!='yes':raise ValueError('Bitte in Outlook prüfen, ob die Nachricht bereits verschlüsselt versendet wurde oder ob kein Versand und kein Entwurf mehr offen ist. Alte Serverversionen müssen zuvor beendet sein.')
        resolve_interrupted_delivery(get_db(),package_id,outcome=request.form.get('outcome',''),reason=request.form.get('reason',''))
        audit('word_delivery_resolved','word_package',str(package_id),outcome=request.form.get('outcome'),reason=request.form.get('reason'))
        flash('Outlook-Vorgang geklärt. Dabei wurde keine zusätzliche Nachricht versendet.','success')
    except ValueError as exc:flash(str(exc),'error')
    return redirect(url_for('main.dispatch'))


@bp.route('/zielquellen',methods=['GET','POST'])
def goal_sources():
    from .services.word_packages import prior_goals,goal_sources_fingerprint
    values=request.form if request.method=='POST' else request.args
    pn=values.get('pn','').strip();assignment=values.get('assignment','').strip();year=values.get('year',type=int)
    sources=[];fingerprint=''
    try:
        if pn and assignment and year:
            sources=prior_goals(get_db(),employee_pn=pn,assignment=assignment,year=year,sources_only=True)
            fingerprint=goal_sources_fingerprint(sources)
        if request.method=='POST':
            index=values.get('source',type=int);reason=values.get('reason','').strip()
            if not fingerprint or values.get('fingerprint')!=fingerprint:raise ValueError('Die Quellen haben sich geändert. Bitte die neue Übersicht vergleichen.')
            if index is None or not 0<=index<len(sources):raise ValueError('Bitte eine Quelle wählen.')
            with get_db():
                get_db().execute("""INSERT INTO workflow_goal_choices VALUES (?,?,?,?,?,?,?) ON CONFLICT(employee_pn,assignment_number,goal_year) DO UPDATE SET source_json=excluded.source_json,sources_fingerprint=excluded.sources_fingerprint,reason=excluded.reason,updated_at=excluded.updated_at""",(pn,assignment,year,json.dumps(sources[index][2]),fingerprint,reason,workflow.stamp()))
            audit('goal_source_selected','person',pn,assignment=assignment,year=year,source=sources[index][2],reason=reason)
            flash('Zielquelle festgelegt. Die nächste Word-Erzeugung verwendet diese Quelle; frühere Ausgaben bleiben unverändert.','success')
    except ValueError as exc:flash(str(exc),'error')
    choice=get_db().execute('SELECT * FROM workflow_goal_choices WHERE employee_pn=? AND assignment_number=? AND goal_year=?',(pn,assignment,year)).fetchone()
    selected_source=json.loads(choice['source_json']) if choice else None
    return render_template('goal_sources.html',active_nav='master_data',sources=sources,pn=pn,assignment=assignment,year=year,fingerprint=fingerprint,choice=choice,selected_source=selected_source)


def _goal_batch_directory(batch_id):
    import re
    if not re.fullmatch('[0-9a-f]{32}', batch_id):
        abort(404)
    directory = _storage_dir('legacy_preview') / batch_id
    if not (directory / 'year.json').is_file():
        abort(404)
    return directory


@bp.route('/alte-ziele', methods=['GET', 'POST'])
def legacy_goal_upload():
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        if request.method=='POST':
            from .goal_routes import accept_uploads
            return accept_uploads(request.files.getlist('forms'),request.form.get('goal_year',type=int))
        return redirect(url_for('goal_work.index')+'#upload')
    from .services.goal_batches import create_batch, save_upload
    if request.method == 'POST':
        try:
            uploads = [u for u in request.files.getlist('forms') if u.filename]
            if not uploads:
                raise ValueError('Bitte mindestens eine Word- oder PDF-Datei wählen.')
            batch, directory = create_batch(_storage_dir('legacy_preview'), request.form.get('goal_year', type=int))
            for upload in uploads:
                save_upload(directory, upload)
            return redirect(url_for('main.legacy_goal_preview', batch_id=batch))
        except ValueError as exc:
            flash(str(exc), 'error')
    return render_template('legacy_goal_upload.html', active_nav='master_data')


@bp.post('/alte-ziele/batches')
def create_goal_batch():
    from .services.goal_batches import create_batch
    try:
        batch, _ = create_batch(_storage_dir('legacy_preview'), request.form.get('goal_year', type=int))
    except ValueError as exc:
        return {'error': str(exc)}, 400
    preview_url=url_for('main.legacy_goal_preview',batch_id=batch)
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        from .services.goal_review import batch as goal_batch
        group=goal_batch(get_db(),'legacy-upload:'+batch,'Eingelesene Ausblicke')
        preview_url=url_for('goal_work.index',batch_id=group,state='all')
    return {'upload_url': url_for('main.upload_goal_batch_file', batch_id=batch), 'preview_url':preview_url}


@bp.post('/alte-ziele/<batch_id>/files')
def upload_goal_batch_file(batch_id):
    from .services.goal_batches import save_upload
    directory = _goal_batch_directory(batch_id)
    upload = request.files.get('file')
    if not upload or not upload.filename:
        return {'error': 'Keine Datei erhalten.'}, 400
    try:
        file_id = save_upload(directory, upload)
        if current_app.config.get('HR_GOAL_WORKFLOW'):
            from .services import goal_review
            group=goal_review.batch(get_db(),'legacy-upload:'+batch_id,'Eingelesene Ausblicke')
            path=next((directory/'files'/file_id).iterdir())
            year=json.loads((directory/'year.json').read_text())['year']
            goal_review.stage(get_db(),path,filename=upload.filename,batch_id=group,origin_key=f'legacy-upload:{batch_id}:{file_id}',goal_year=year)
    except ValueError as exc:
        return {'error': str(exc)}, 400
    return {'file_id': file_id}


@bp.get('/alte-ziele/<batch_id>/original/<file_id>')
def download_goal_original(batch_id, file_id):
    import re
    if not re.fullmatch('[0-9a-f]{32}', file_id):
        abort(404)
    directory = _goal_batch_directory(batch_id) / 'files' / file_id
    paths = list(directory.glob('*'))
    if len(paths) != 1 or not paths[0].is_file():
        abort(404)
    return send_file(paths[0], as_attachment=True, download_name=paths[0].name)


@bp.route('/alte-ziele/<batch_id>', methods=['GET', 'POST'])
def legacy_goal_preview(batch_id):
    from .services.goal_batches import preview, validate_selection
    from .services.legacy_forms import import_legacy_forms
    directory = _goal_batch_directory(batch_id)
    year = json.loads((directory / 'year.json').read_text())['year']
    result, fingerprint = preview(get_db(), directory, year)
    if current_app.config.get('HR_GOAL_WORKFLOW'):
        if request.method=='POST':
            from .services import goal_review
            group=goal_review.batch(get_db(),'legacy-upload:'+batch_id,'Bereits gesicherte Ausblicke')
            for item in result['items']:
                goal_review.stage(get_db(),item['path'],filename=item['filename'],batch_id=group,
                    origin_key=f'legacy-file:{batch_id}:{item["file_id"] or item["sha256"]}',goal_year=year)
            return redirect(url_for('goal_work.index',batch_id=group,state='all'))
        return render_template('goal_work/legacy_bridge.html',active_nav='goal_work',batch_id=batch_id)
    if request.method == 'POST':
        try:
            if request.form.get('checked') != 'yes' or request.form.get('fingerprint') != fingerprint:
                raise ValueError('Bitte die aktuelle Vorschau einschliesslich Zieljahr und Zuordnungen prüfen und bestätigen.')
            selected = set(request.form.getlist('source'))
            validate_selection(result, selected)
            imported = import_legacy_forms(get_db(), forms_root=directory, goal_year=year, selected_hashes=selected)
            audit('legacy_goals_imported', 'goal_batch', batch_id, year=year, imported=imported['imported'])
            flash(f"{imported['imported']} ausgewählte Quelle(n) importiert. Bitte die Word-Dossiers neu erzeugen.", 'success')
            return redirect(url_for('main.legacy_goal_preview', batch_id=batch_id))
        except ValueError as exc:
            flash(str(exc), 'error')
    return render_template('legacy_goal_preview.html', active_nav='master_data', result=result, fingerprint=fingerprint, batch_id=batch_id)


@bp.post('/word-pdf-imports/<int:import_id>/as-feedback')
def classify_feedback(import_id):
    connection=get_db()
    try:
        workflow.lock_pdf(connection,import_id,request.form.get('revision','0'))
        item=connection.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
        if not item or item['status']!='pending':
            raise ValueError('Nur offene Prüfungen können zugeordnet werden.')
        parsed=word_feedback.inspect_feedback(Path(item['stored_path']),item['original_filename'])
        connection.execute("UPDATE word_pdf_imports SET parsed_json=?,reviewed_json='' WHERE id=?",(json.dumps(parsed,ensure_ascii=False),import_id))
        workflow.advance_pdf(connection,import_id)
        connection.commit()
        audit('word_pdf_classified_feedback','word_pdf_import',str(import_id))
    except (ValueError,LookupError) as exc:
        connection.rollback(); flash(str(exc),'error')
        return redirect(url_for('main.word_pdf_review',import_id=import_id))
    return redirect(url_for('main.feedback_review',import_id=import_id))


@bp.route('/feedback-imports/<int:import_id>',methods=['GET','POST'])
def feedback_review(import_id):
    connection=get_db()
    item=connection.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
    if not item: abort(404)
    parsed=json.loads(item['parsed_json'])
    if parsed.get('data',{}).get('document_kind')!='feedback': abort(404)
    state=workflow.pdf_state(connection,import_id)
    reviewed=json.loads(item['reviewed_json']) if item['reviewed_json'] else {
        'manager_pn':parsed['data'].get('manager_pn',''),'cycle_id':'','feedback_fields':parsed.get('feedback_fields',{})}
    if request.method=='POST':
        reviewed={'manager_pn':request.form.get('manager_pn','').strip(),'cycle_id':request.form.get('cycle_id',''),
                  'feedback_fields':{key:request.form.get('field_'+key,'').strip() for key in word_feedback.FIELDS if request.form.get('present_'+key)=='yes' or request.form.get('field_'+key,'').strip()}}
        reason=request.form.get('reason','').strip()
        try:
            workflow.lock_pdf(connection,import_id,request.form.get('revision','0'))
            action=request.form.get('action','confirm')
            if item['status']!='pending': raise ValueError('Bereits verarbeitet; das Original bleibt erhalten.')
            if state['dismissed'] and action!='reopen': raise ValueError('Bitte die Prüfung zuerst wieder öffnen.')
            if action=='to_document':
                from .services.word_pdf import inspect_word_pdf
                connection.execute("UPDATE word_pdf_imports SET parsed_json=?,reviewed_json='' WHERE id=?",(json.dumps(inspect_word_pdf(Path(item['stored_path'])),ensure_ascii=False),import_id))
                workflow.advance_pdf(connection,import_id); connection.commit()
                audit('feedback_reclassified','word_pdf_import',str(import_id))
                return redirect(url_for('main.word_pdf_review',import_id=import_id))
            if action in ('draft','dismiss','reopen'):
                reviewed['reason']=reason
                connection.execute('UPDATE word_pdf_imports SET reviewed_json=? WHERE id=?',(json.dumps(reviewed,ensure_ascii=False),import_id))
                workflow.advance_pdf(connection,import_id,dismissed=int(action=='dismiss'),reason=reason)
                connection.commit()
                audit('feedback_'+action,'word_pdf_import',str(import_id))
                flash('Prüfstand gespeichert.','success')
            elif action=='confirm':
                if request.form.get('checked')!='yes': raise ValueError('Bitte Führungskraft, Jahr und Inhalte am Original prüfen und bestätigen.')
                late_bundle=word_feedback.confirm_feedback(connection,import_id,cycle_id=int(reviewed['cycle_id']),manager_pn=reviewed['manager_pn'],fields=reviewed['feedback_fields'],reason=reason,user_id=g.user['id'] if g.user else None,handoff_dir=_handoff_dir(),archive_dir=_storage_dir('feedback_bundles'))
                workflow.advance_pdf(connection,import_id); connection.commit()
                audit('feedback_confirmed','word_pdf_import',str(import_id),cycle_id=reviewed['cycle_id'],manager_pn=reviewed['manager_pn'])
                if late_bundle:
                    from .services.feedback_workflow import publish
                    status=publish(connection,late_bundle)
                    flash('Spätes Feedback einzeln im Roboterordner bereitgestellt.' if status=='staged' else 'Feedback übernommen; Einzelübergabe offen. Unter Jahresabschluss → Feedbacks fortsetzen.','success' if status=='staged' else 'error')
                else:flash('Feedback in die Sammlung übernommen. Bündelung unter Rückläufe → Feedbacks.','success')
            else: raise ValueError('Unbekannte Aktion.')
            return redirect(url_for('main.feedback_review',import_id=import_id))
        except (ValueError,LookupError) as exc:
            connection.rollback(); flash(str(exc) or 'Bitte Jahresprozess auswählen.','error')
    submission=connection.execute('SELECT * FROM word_feedback_submissions WHERE import_id=?',(import_id,)).fetchone()
    managers=connection.execute('SELECT DISTINCT e.pn,e.first_name,e.last_name FROM employees e JOIN dialog_cases d ON d.manager_pn=e.pn ORDER BY e.last_name,e.first_name').fetchall()
    cycles=connection.execute('SELECT * FROM cycles ORDER BY review_year DESC').fetchall()
    return render_template('feedback_review.html',active_nav='returns',item=item,parsed=parsed,reviewed=reviewed,pdf_state=state,managers=managers,cycles=cycles,fields=word_feedback.FIELDS,submission=submission)


@bp.route('/feedback-collections/<int:cycle_id>/<manager_pn>',methods=['GET','POST'])
def feedback_collection(cycle_id,manager_pn):
    connection=get_db()
    if request.method=='POST':
        try:
            if request.form.get('checked')!='yes': raise ValueError('Bitte die Zusammenstellung bestätigen.')
            ids=[int(value) for value in request.form.getlist('import_id')]
            bundle_id=word_feedback.bundle_feedback(connection,cycle_id=cycle_id,manager_pn=manager_pn,expected_ids=ids,handoff_dir=_handoff_dir(),archive_dir=_storage_dir('feedback_bundles'))
            audit('feedback_bundle_created','feedback_bundle',str(bundle_id),cycle_id=cycle_id,manager_pn=manager_pn)
            from .services import feedback_workflow as feedback_flow
            if feedback_flow.available(connection):
                return redirect(url_for('year_end.feedback',cycle_id=cycle_id))
            flash('Feedback-Sammel-PDF für die Dossierablage bereitgestellt.','success')
            return redirect(url_for('main.returns_overview',cycle_id=cycle_id)+'#feedbacks')
        except (ValueError,OSError) as exc:
            connection.rollback(); flash(str(exc),'error')
    rows=connection.execute('''SELECT w.* FROM word_feedback_submissions s JOIN word_pdf_imports w ON w.id=s.import_id
        WHERE s.cycle_id=? AND s.manager_pn=? AND s.bundle_id IS NULL ORDER BY w.id''',(cycle_id,manager_pn)).fetchall()
    cycle=connection.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    manager=connection.execute('SELECT * FROM employees WHERE pn=?',(manager_pn,)).fetchone()
    if not cycle or not manager: abort(404)
    pending=connection.execute("SELECT COUNT(*) FROM word_pdf_imports WHERE status='pending' AND json_extract(parsed_json,'$.data.document_kind')='feedback'").fetchone()[0]
    bundle_page=request.args.get('bundle_page',1,type=int)
    from .services.hr_views import page as paged
    from .services.feedback_workflow import available as feedback_model
    history_query=("SELECT b.*,COALESCE(h.status,'staged') AS handoff_state,h.action_id FROM feedback_bundles b LEFT JOIN hr_feedback_handoffs h ON h.bundle_id=b.id WHERE b.cycle_id=? AND b.manager_pn=?" if feedback_model(connection) else "SELECT *,'staged' AS handoff_state,NULL AS action_id FROM feedback_bundles WHERE cycle_id=? AND manager_pn=?")
    history=paged(connection,history_query,(cycle_id,manager_pn),number=bundle_page,size=25,order='id DESC')
    return render_template('feedback_collection.html', bundle_history=history,collection=next((x for x in word_feedback.collections(connection) if x['cycle_id']==cycle_id and x['manager_pn']==manager_pn),None),active_nav='returns',rows=rows,cycle=cycle,manager=manager,pending=pending)


@bp.get('/feedback-bundles/<int:bundle_id>/download')
def feedback_bundle_download(bundle_id):
    row=get_db().execute('''SELECT b.filename,COALESCE(a.stored_path,b.stored_path) AS path FROM feedback_bundles b
        LEFT JOIN word_feedback_bundle_archives a ON a.bundle_id=b.id WHERE b.id=?''',(bundle_id,)).fetchone()
    if not row or not Path(row['path']).is_file(): abort(404)
    return send_file(row['path'],download_name=row['filename'],mimetype='application/pdf',as_attachment=True)


@bp.post('/feedback-imports/<int:import_id>/reopen')
def reopen_feedback(import_id):
    connection=get_db()
    try:
        reason=request.form.get('reason','').strip()
        connection.execute('BEGIN IMMEDIATE')
        state=workflow.pdf_state(connection,import_id)
        row=connection.execute('SELECT * FROM word_feedback_submissions WHERE import_id=?',(import_id,)).fetchone()
        if not row or row['bundle_id'] or str(state['revision'])!=request.form.get('revision'):
            raise ValueError('Bereits gebündelt oder inzwischen geändert. Bitte die Seite neu laden.')
        from .services.sap_staging import available as staged
        if not staged(connection) and connection.execute('SELECT status FROM cycles WHERE id=?',(row['cycle_id'],)).fetchone()[0]=='abgeschlossen':
            raise ValueError('Den Jahresprozess für die Korrektur zuerst wieder öffnen.')
        previous=dict(row)
        connection.execute('DELETE FROM word_feedback_submissions WHERE import_id=?',(import_id,))
        connection.execute("UPDATE word_pdf_imports SET status='pending' WHERE id=?",(import_id,))
        workflow.advance_pdf(connection,import_id,reason=reason)
        connection.commit()
        audit('feedback_correction_opened','word_pdf_import',str(import_id),reason=reason,previous=previous)
        flash('Feedback zur Korrektur geöffnet. Bitte danach erneut bestätigen.','success')
    except ValueError as exc:
        connection.rollback();flash(str(exc),'error')
    return redirect(url_for('main.feedback_review',import_id=import_id))


@bp.route('/cycles/<int:cycle_id>/cases/<case_id>/word-correction', methods=['GET','POST'])
def person_word_correction(cycle_id, case_id):
    from .services import person_corrections as corrections
    db = get_db()
    try:
        case = corrections.person(db,case_id,cycle_id)
    except ValueError:
        abort(404)
    if request.method == 'POST':
        try:
            correction_ids,errors = corrections.prepare_groups(db,case=case,kinds=request.form.getlist('kind'),template_paths=current_app.config['WORD_TEMPLATE_PATHS'],output_dir=_storage_dir('word_corrections'))
            for correction_id in correction_ids:audit('person_word_correction_prepared','word_correction',str(correction_id),case_id=case_id)
            for error in errors:flash(error,'error')
            if correction_ids:flash(f'{len(correction_ids)} Ausgabe(n) nach zuständiger Führungskraft erzeugt. Dateien und Nachricht prüfen, dann Outlook-Entwurf erstellen.','success')
            return redirect(url_for('main.person_word_correction',cycle_id=cycle_id,case_id=case_id,**({'back':_dispatch_back()} if request.values.get('back') else {}))+('#correction-'+str(correction_ids[0]) if correction_ids else ''))
        except (ValueError,LookupError,OSError) as exc:
            flash(str(exc),'error')
    rows = [dict(r) for r in db.execute('SELECT * FROM word_person_corrections WHERE case_id=? ORDER BY id DESC',(case_id,))]
    from .services.intake_views import date_label
    for row in rows:
        row['manifest'] = json.loads(row['manifest_json'])
        row['created_label']=date_label(row['created_at'],True)
        row['redelivery_error']=''
        meta=row['manifest'].get('redelivery') or {}
        row['redelivery_source_url']=(url_for('main.person_word_correction',cycle_id=cycle_id,case_id=case_id,_anchor='correction-'+str(meta['source_id'])) if meta.get('source_kind')=='person' else url_for('main.dispatch_package',package_id=meta['source_package_id']) if meta else '')
        if row['manifest'].get('redelivery') and row['status']=='prepared':
            try:
                from .services.redeliveries import validate_prepared
                validate_prepared(db,row,current_app.config['WORD_TEMPLATE_PATHS'],kind='person')
            except (ValueError,OSError) as exc:row['redelivery_error']=str(exc)
    return render_template('person_word_correction.html',active_nav='dispatch',case=case,corrections=rows,preselected_kinds=set(request.args.getlist('kind')) & set(case['kinds']),redelivery_sources=db.execute("""SELECT DISTINCT p.id,p.created_at,m.first_name||' '||m.last_name AS manager_name FROM word_dispatch_packages p
        JOIN word_mail_deliveries d ON d.package_id=p.id LEFT JOIN employees m ON m.pn=p.manager_pn
        WHERE p.cycle_id=? AND d.status='sent_confirmed' AND p.discarded_at=''
        AND p.id=(SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id AND x.manager_pn=p.manager_pn AND x.discarded_at='' AND COALESCE(json_extract(x.manifest_json,'$.stage_key'),'')=COALESCE(json_extract(p.manifest_json,'$.stage_key'),''))
        AND EXISTS(SELECT 1 FROM json_each(p.manifest_json,'$.documents') j WHERE json_extract(j.value,'$.case_id')=?) ORDER BY p.id DESC""",(cycle_id,case_id)).fetchall(),correction_back=_dispatch_back() if request.args.get('back') else '')


@bp.get('/word-corrections/<int:correction_id>/download')
def download_person_correction(correction_id):
    row = get_db().execute('SELECT stored_path FROM word_person_corrections WHERE id=?',(correction_id,)).fetchone()
    if not row or not Path(row['stored_path']).is_file(): abort(404)
    return send_file(row['stored_path'],as_attachment=True,download_name=Path(row['stored_path']).name)


@bp.post('/word-corrections/<int:correction_id>/action')
def person_correction_action(correction_id):
    from .services.person_corrections import act
    row = get_db().execute('SELECT p.case_id,dc.cycle_id FROM word_person_corrections p JOIN dialog_cases dc ON dc.case_id=p.case_id WHERE p.id=?',(correction_id,)).fetchone()
    if not row: abort(404)
    try:
        act(get_db(),correction_id=correction_id,action=request.form.get('action'),template_paths=current_app.config['WORD_TEMPLATE_PATHS'],sender_email=current_app.config['HR_MAILBOX_EMAIL'],subject=request.form.get('subject',''),body=request.form.get('body',''),checked=request.form.get('checked')=='yes')
        audit('person_word_correction_action','word_correction',str(correction_id),action_taken=request.form.get('action'))
        flash('Outlook-Entwurf erstellt; in Outlook prüfen und versenden.' if request.form.get('action')=='draft' else 'Outlook-Stand der Einzelausgabe dokumentiert.','success')
    except (ValueError,OSError) as exc: flash(str(exc),'error')
    return redirect(url_for('main.person_word_correction',cycle_id=row['cycle_id'],case_id=row['case_id'],**({'back':_dispatch_back()} if request.form.get('back') else {}))+'#correction-'+str(correction_id))
