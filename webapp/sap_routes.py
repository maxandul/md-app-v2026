"""SAP upload with automatic takeover of clear rows; group decisions on the exceptions; history read only."""
import json
import logging
from io import BytesIO
from pathlib import Path
import uuid
from zipfile import BadZipFile
from urllib.parse import urlsplit
from flask import Blueprint,abort,current_app,flash,redirect,render_template,request,send_file,session,url_for
from markupsafe import Markup
from .db import get_db
from .goal_routes import protect,actor
from .services import sap_staging as service, planning_views, sap_history, sap_views, sap_overview, sap_actions
from .services.cycle_additions import added_sentence

logger=logging.getLogger(__name__)
bp=Blueprint('sap_work',__name__,url_prefix='/stammdaten/abgleich')
bp.before_request(protect)


@bp.get('/vorlage')
def template():
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    book=Workbook();sheet=book.active;sheet.title='Stammdaten aus SAP'
    for index,names in enumerate(service.PREVIEW_COLUMNS,1):
        cell=sheet.cell(1,index,names[0]);required=names[0] in service.IDENTITY_COLUMNS
        cell.font=Font(bold=True,color='FFFFFF')
        cell.fill=PatternFill('solid',fgColor='9C2F25' if required else '175A70')
        cell.comment=Comment('Pflichtspalte zur eindeutigen Zuordnung.' if required else
            'In der vollständigen Stammdaten-Datei erwartet. Fehlt die Spalte, bleiben bestehende Werte nach bestätigter Teilübernahme erhalten.', 'MD-Verwaltung')
        sheet.column_dimensions[get_column_letter(index)].width=max(18,len(names[0])+2)
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    notes=book.create_sheet('Hinweise')
    for line in ('Bitte die vollständige Stammdaten-Datei aus SAP mit allen Spalten verwenden.',
        'ID_NO_ZERO und Ans. sind zur eindeutigen Zuordnung zwingend; Personal- und Anstellungsnummern als Text speichern.',
        'Fehlende andere Spalten werden gemeldet. Ihre Übernahme muss ausdrücklich bestätigt werden; bestehende Werte bleiben erhalten.',
        'Bei neuen Personen und Anstellungen bleiben nicht gelieferte Angaben leer.',
        'Fehlt eine Bewilligungsspalte, bleibt der bisherige Bewilligungsbestand der Anstellung als Ganzes erhalten.',
        'Leere Zellen in vorhandenen Spalten gelten als gelieferte Werte und können bestehende Werte leeren.',
        'Datumswerte als Excel-Datum oder im Format JJJJ-MM-TT speichern; keine unformatierten Excel-Seriennummern.',
        'Zusätzliche Spalten sind erlaubt; unterstützte alternative Spaltennamen bleiben gültig.'):
        notes.append([line])
    notes.column_dimensions['A'].width=145
    content=BytesIO();book.save(content);content.seek(0)
    return send_file(content,as_attachment=True,download_name='SAP_Stammdaten_Vorlage.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def render(name,**values):
    back=request.values.get('back','');parsed=urlsplit(back)
    if parsed.netloc or parsed.scheme or '\\' in back or not parsed.path.startswith('/stammdaten/abgleich'):back=url_for('sap_work.index')
    plan_id=request.values.get('plan_cycle',type=int)
    plan_cycle=get_db().execute('SELECT * FROM cycles WHERE id=?',(plan_id,)).fetchone() if plan_id else None
    if plan_id and not plan_cycle:abort(404)
    return render_template(name,plan_cycle=plan_cycle,active_nav='master_data',csrf_token=session['goal_csrf'],category_labels=sap_history.KINDS,back=back,**values)


@bp.get('')
def index():
    db=get_db();batch_id=request.args.get('batch_id',type=int)
    batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone() if batch_id else None
    if batch_id and not batch:abort(404)
    history=sap_history.page(db,batch_id,q=request.args.get('q',''),kind=request.args.get('kind',''),
        state=request.args.get('state',sap_history.ALL),page=request.args.get('page',1,type=int))
    # The result line shows the opened export, otherwise the last uploaded one.
    shown=batch or db.execute('SELECT * FROM hr_sap_batches ORDER BY id DESC LIMIT 1').fetchone()
    takeover=sap_views.takeover_view(service.last_result(json.loads(shown['summary_json']))) if shown else None
    plan_cycle=request.args.get('plan_cycle',type=int)
    return render('sap/index.html',overview=sap_overview.overview(db),batch=batch,summary=json.loads(batch['summary_json']) if batch else None,
        takeover=takeover,takeover_batch=shown,files=sap_history.files(db),earlier_files=sap_history.earlier_files(db),opened_import=request.args.get('import_id',type=int),issue_types=sap_history.ISSUE_TYPES,
        issue_severities=sap_history.SEVERITIES,issue_states=sap_history.ISSUE_STATES,history=history,
        kinds=sap_history.KINDS,states={code:label for code,(label,_) in sap_history.STATES.items()},
        page_url=lambda p:url_for('sap_work.index',batch_id=batch_id,plan_cycle=plan_cycle,**{key:value for key,value in history['filters'].items() if value},page=p,_anchor='verlauf'))


@bp.post('/entscheide/<group>')
def decide_group(group):
    """The decisions of one group of exceptions; a backup first where master data may change."""
    back=url_for('sap_work.index',plan_cycle=request.form.get('plan_cycle',type=int))
    try:entries=sap_actions.entries_from(request.form,group)
    except ValueError:abort(400)
    try:sap_actions.check(group,entries)
    except ValueError as exc:
        flash(str(exc),'error');return redirect(back)
    db=get_db()
    if sap_actions.writes(group,entries):
        try:backup_before_takeover(db)
        except Exception:
            logger.warning('SAP decisions: backup failed, nothing decided')
            flash('Die Sicherung vor den Entscheiden ist fehlgeschlagen. Es wurde nichts geändert. Bitte den Speicherort der Sicherungen prüfen und erneut versuchen.','error')
            return redirect(back)
    try:result=sap_actions.decide(db,group,entries,user_id=actor())
    except ValueError as exc:
        flash(str(exc),'error');return redirect(back)
    if result.wrote:refresh_return_rules()
    flash(with_added(sap_actions.message(result),result.added),'info' if result.stale or result.blocked else 'success')
    return redirect(back)


def added_links(cycle_id):
    """Links after people were taken up by the app: their list on the cycle page and the dispatch."""
    return Markup(' <a href="{}">Liste ansehen</a> · <a href="{}">Zum Versand</a>').format(
        url_for('hr.cycle_plan',cycle_id=cycle_id,_anchor='von-der-app'),url_for('dispatch_stages.index',cycle_id=cycle_id))


def with_added(message,added):
    """The message, followed by what the app took up into the running cycle, with links."""
    result=Markup.escape(message)
    for item in added or ():
        result+=Markup(' ')+added_sentence(item['people'])+added_links(item['cycle_id'])
    return result


@bp.post('/upload')
def upload():
    file=request.files.get('sap_file')
    if not file or not file.filename or not file.filename.lower().endswith('.xlsx'):
        flash('Keine Stammdaten-Datei ausgewählt. Wähle die Stammdaten-Datei aus SAP im Format XLSX aus.','error');return redirect(url_for('sap_work.index'))
    root=Path(current_app.config['STORAGE_ROOT'])/'sap_staging';root.mkdir(parents=True,exist_ok=True)
    path=root/(uuid.uuid4().hex+'.xlsx');file.save(path)
    try:batch=service.stage(get_db(),path,original_filename=file.filename,user_id=actor())
    except (ValueError,KeyError,OSError,BadZipFile) as exc:
        path.unlink(missing_ok=True);flash(str(exc),'error');return redirect(url_for('sap_work.index'))
    saved=get_db().execute('SELECT stored_path FROM hr_sap_batches WHERE id=?',(batch,)).fetchone()[0]
    if Path(saved)!=path:path.unlink(missing_ok=True)
    take_over(batch)
    return redirect(url_for('sap_work.index',batch_id=batch,plan_cycle=request.form.get('plan_cycle',type=int)))


@bp.post('/<int:batch_id>/bestaetigen')
def confirm_takeover(batch_id):
    """The one confirmation of a file that lacks columns or deviates strongly from the stock."""
    if not get_db().execute('SELECT 1 FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone():abort(404)
    take_over(batch_id,confirmed=True)
    return redirect(url_for('sap_work.index',batch_id=batch_id,plan_cycle=request.form.get('plan_cycle',type=int)))


def backup_before_takeover(db):
    """A backup with the app's existing mechanism before master data change."""
    from .services.operations import create_system_backup
    config=current_app.config
    create_system_backup(db,database_path=Path(config['DATABASE']),storage_root=Path(config['STORAGE_ROOT']),
        dossier_root=Path(config['DOSSIER_HANDOFF_ROOT']),backup_root=Path(config['BACKUP_ROOT']),keep=config['BACKUP_KEEP'])


def take_over(batch_id,*,confirmed=False):
    """Back up, take over what is clear and decide the open returns again; flashes the outcome."""
    db=get_db()
    if confirmed or service.has_changes(db,batch_id):
        try:backup_before_takeover(db)
        except Exception:
            logger.warning('SAP takeover: backup failed, nothing taken over')
            flash('Die Sicherung vor der Übernahme ist fehlgeschlagen. Es wurde nichts übernommen; die Datei steht als Vorschau bereit. '
                  'Bitte den Speicherort der Sicherungen prüfen und die Übernahme danach '+('erneut bestätigen.' if confirmed else 'mit derselben Datei erneut starten.'),'error')
            return None
    try:result=service.apply_clear(db,batch_id,user_id=actor(),confirmed=confirmed)
    except ValueError as exc:
        flash(str(exc),'error');return None
    except (KeyError,OSError,BadZipFile) as exc:
        logger.warning('SAP takeover failed: %s',type(exc).__name__)
        flash('Die Übernahme ist fehlgeschlagen. Es wurde nichts übernommen; die Datei steht als Vorschau bereit.','error');return None
    if result.outcome=='applied':
        refresh_return_rules()
    # The page shows the numbers once, in the result of the file; the message only names the outcome.
    message={'applied':'Datei übernommen. Vorher wurde eine Sicherung erstellt.' if result.follow or result.added else
                        'Datei übernommen. Vorher wurde eine Sicherung erstellt; bestehende Gespräche bleiben unverändert.',
             'stopped':'Noch nichts übernommen: Diese Datei braucht zuerst eine Bestätigung.'}.get(result.outcome,
             'Keine neuen oder geänderten Angaben; es wurde nichts übernommen.')
    flash(with_added(message,result.added),'error' if result.outcome=='stopped' else 'success')
    return result


def refresh_return_rules():
    """The open returns are decided again with the new master data; never fails the import."""
    try:
        from .services.return_decisions import after_master_data_change
        after_master_data_change(get_db())
    except Exception:
        pass


@bp.get('/person/<int:change_id>')
def detail(change_id):
    """One row of the comparison, read only: before and after, where it stands, and its decisions."""
    db=get_db();row=db.execute('SELECT * FROM hr_sap_changes WHERE id=?',(change_id,)).fetchone()
    if not row:abort(404)
    row=dict(row);planning_views.named_snapshots(db,[row])
    group=next((code for code,values in sap_overview.classify(db,sap_overview.open_rows(db,[change_id])).items() if values),'')
    decisions=db.execute('SELECT * FROM hr_sap_decisions WHERE change_id=? ORDER BY id DESC',(change_id,)).fetchall()
    _,stand=sap_history.stand(row,group,(decisions[0]['action'],decisions[0]['created_at']) if decisions else None)
    column_summary=json.loads(db.execute('SELECT summary_json FROM hr_sap_batches WHERE id=?',(row['batch_id'],)).fetchone()[0])
    issues=[{**issue,'shown':sap_views.issue_text(issue)} for issue in json.loads(row['issues_json'])]
    return render('sap/detail.html',row=row,group=group,stand=stand,comparison=sap_views.comparison(row['before'],row['after']),
        conflicts=sap_views.conflict_fields(issues,row['before']) if row['category']=='conflict' else [],
        conflict_note=sap_overview.CONFLICT_NOTE,
        missing_columns=column_summary.get('missing_columns',[]),issues=issues,history=decisions,action_texts=sap_history.ACTION_TEXTS)


@bp.get('/<int:batch_id>/original')
def original(batch_id):
    row=get_db().execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone()
    if not row or not Path(row['stored_path']).is_file():abort(404)
    if service.legacy.file_sha256(Path(row['stored_path']))!=row['sha256']:abort(409,'Die hochgeladene Originaldatei wurde verändert. Bitte dieselbe Datei erneut hochladen.')
    return send_file(row['stored_path'],as_attachment=True,download_name=row['original_filename'])
