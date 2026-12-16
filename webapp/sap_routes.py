"""SAP upload with automatic takeover of clear rows; group decisions on the exceptions; older hand paths."""
import json
import logging
from io import BytesIO
from pathlib import Path
import uuid
from zipfile import BadZipFile
from urllib.parse import urlsplit
from flask import Blueprint,abort,current_app,flash,redirect,render_template,request,send_file,session,url_for
from .db import get_db
from .goal_routes import protect,actor
from .services import sap_staging as service, planning_views, sap_views, sap_overview, sap_actions
from .services.intake_views import date_label

logger=logging.getLogger(__name__)
bp=Blueprint('sap_work',__name__,url_prefix='/stammdaten/abgleich')
bp.before_request(protect)
LABELS={'new':'Neue Person / Anstellung','changed':'Geänderte Angaben','missing':'Im Export nicht enthalten','conflict':'Widerspruch klären','unchanged':'Unverändert','excluded':'Nicht übernommen'}


@bp.get('/vorlage')
def template():
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    book=Workbook();sheet=book.active;sheet.title='SAP-Export'
    for index,names in enumerate(service.PREVIEW_COLUMNS,1):
        cell=sheet.cell(1,index,names[0]);required=names[0] in service.IDENTITY_COLUMNS
        cell.font=Font(bold=True,color='FFFFFF')
        cell.fill=PatternFill('solid',fgColor='9C2F25' if required else '175A70')
        cell.comment=Comment('Pflichtspalte zur eindeutigen Zuordnung.' if required else
            'Im vollständigen Export erwartet. Fehlt die Spalte, bleiben bestehende Werte nach bestätigter Teilübernahme erhalten.', 'MD-Verwaltung')
        sheet.column_dimensions[get_column_letter(index)].width=max(18,len(names[0])+2)
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    notes=book.create_sheet('Hinweise')
    for line in ('Bitte den vollständigen SAP-Export mit allen Spalten verwenden.',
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
    return render_template(name,plan_cycle=plan_cycle,date_label=date_label,active_nav='master_data',csrf_token=session['goal_csrf'],category_labels=LABELS,back=back,**values)


@bp.get('')
def index():
    db=get_db();batch_id=request.args.get('batch_id',type=int)
    batch=db.execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone() if batch_id else None
    if batch_id and not batch:abort(404)
    filters=dict(q=request.args.get('q',''),state=request.args.get('state','open'),page=request.args.get('page',1,type=int))
    data=service.changes(db,batch_id,**filters)
    base,params=service.change_query(batch_id,q=filters['q'],state=filters['state'])
    data['missing_selectable']=db.execute("SELECT COUNT(*)"+base+" AND superseded_by IS NULL AND data_status='pending' AND category='missing' AND json_extract(before_json,'$.active')=1",params).fetchone()[0]
    planning_views.named_snapshots(db,data['rows'])
    sap_views.enrich(data['rows'])
    for row in data['rows']:
        row['absence_confirmed']=bool(db.execute("SELECT 1 FROM hr_sap_decisions WHERE change_id=? AND action='deactivate_missing'",(row['id'],)).fetchone())
        observed=db.execute('SELECT imported_at FROM sap_imports WHERE id=(SELECT last_import_id FROM employees WHERE pn=?)',(row['person_number'],)).fetchone()
        row['last_observed_at']=observed[0] if observed else ''
    categories={r['category']:r['n'] for r in db.execute('SELECT category,COUNT(*) AS n FROM hr_sap_changes WHERE superseded_by IS NULL'+(' AND batch_id=?' if batch_id else '')+' GROUP BY category',[batch_id] if batch_id else [])}
    # The result line shows the opened export, otherwise the last uploaded one.
    shown=batch or db.execute('SELECT * FROM hr_sap_batches ORDER BY id DESC LIMIT 1').fetchone()
    takeover=sap_views.takeover_view(service.last_result(json.loads(shown['summary_json']))) if shown else None
    return render('sap/index.html',overview=sap_overview.overview(db),batch=batch,summary=json.loads(batch['summary_json']) if batch else None,categories=categories,missing_mode=filters['state']=='missing',
        takeover=takeover,takeover_batch=shown,
        batches=db.execute('''SELECT b.*,COUNT(c.id) AS people,SUM(c.data_status='applied') AS applied,
            SUM(c.category='conflict') AS conflicts FROM hr_sap_batches b LEFT JOIN hr_sap_changes c ON c.batch_id=b.id
            GROUP BY b.id ORDER BY b.id DESC LIMIT 50''').fetchall(),filters=filters,
        page_url=lambda p:url_for('sap_work.index',batch_id=batch_id,plan_cycle=request.args.get('plan_cycle',type=int),**{**filters,'page':p}),
        **data)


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
    flash(sap_actions.message(result),'info' if result.stale or result.blocked else 'success')
    return redirect(back)


@bp.post('/upload')
def upload():
    file=request.files.get('sap_file')
    if not file or not file.filename or not file.filename.lower().endswith('.xlsx'):
        flash('Bitte einen SAP-Export im XLSX-Format auswählen.','error');return redirect(url_for('sap_work.index'))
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
        dossier_root=Path(config['DOSSIER_HANDOFF_ROOT']),backup_root=Path(config['BACKUP_ROOT']))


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
    message={'applied':'Datei übernommen. Vorher wurde eine Sicherung erstellt.' if result.follow else
                        'Datei übernommen. Vorher wurde eine Sicherung erstellt; bestehende Gespräche bleiben unverändert.',
             'stopped':'Noch nichts übernommen: Diese Datei braucht zuerst eine Bestätigung.'}.get(result.outcome,
             'Keine neuen oder geänderten Angaben; es wurde nichts übernommen.')
    flash(message,'error' if result.outcome=='stopped' else 'success')
    return result


def selection():
    result={}
    try:
        for value in request.form.getlist('selected'):
            key,revision=value.split(':');result[int(key)]=int(revision)
    except ValueError:abort(400)
    if not result:raise ValueError('Bitte mindestens eine Person auswählen.')
    return result


def list_url():
    back=request.form.get('back','');parsed=urlsplit(back)
    if not parsed.scheme and not parsed.netloc and '\\' not in back and parsed.path=='/stammdaten/abgleich':return back
    return url_for('sap_work.index',batch_id=request.form.get('batch_id',type=int),
        q=request.form.get('q',''),state=request.form.get('state','open'),page=request.form.get('page',1,type=int),plan_cycle=request.form.get('plan_cycle',type=int))


@bp.post('/auswahl')
def selected():
    try:
        if request.form.get('selection_scope')=='all_filtered':
            chosen={r['id']:r['revision'] for r in service.eligible_changes(get_db(),
                request.form.get('batch_id',type=int),q=request.form.get('q',''),state=request.form.get('state','open'))}
            if not chosen:raise ValueError('Keine übernehmbaren Einträge für diesen Export und Filter vorhanden.')
        else:chosen=selection()
    except ValueError as exc:flash(str(exc),'error');return redirect(list_url())
    rows=[]
    for key,revision in chosen.items():
        row=get_db().execute('SELECT * FROM hr_sap_changes WHERE id=?',(key,)).fetchone()
        if not row or row['revision']!=revision or row['superseded_by'] or row['data_status']!='pending' or row['category'] not in ('new','changed','unchanged'):
            flash('Die Auswahl enthält inzwischen geänderte oder nicht zulässige Einträge. Bitte neu auswählen.','error');return redirect(list_url())
        value=dict(row);value['assignments']=[e['assignment_number'] for e in json.loads(row['after_json'])['employments']];rows.append(value)
    if len({r['batch_id'] for r in rows})!=1:
        flash('Bitte einen Export öffnen und daraus Personen auswählen.','error');return redirect(url_for('sap_work.index'))
    planning_views.named_snapshots(get_db(),rows)
    sap_views.enrich(rows)
    for row in rows:
        if not row['structural_change']:
            row['review_context']=service.context_token(get_db(),row['person_number'])
    batch=get_db().execute('SELECT summary_json FROM hr_sap_batches WHERE id=?',(rows[0]['batch_id'],)).fetchone()
    return render('sap/selection.html',rows=rows,missing_columns=json.loads(batch['summary_json']).get('missing_columns',[]))


@bp.post('/uebernehmen')
def apply_selection():
    try:
        if request.form.get('checked')!='yes':raise ValueError('Bitte den Umfang der Datenübernahme bestätigen.')
        chosen=selection()
        imported=service.apply(get_db(),chosen,reason=request.form.get('reason',''),user_id=actor(),
            allow_missing_columns=request.form.get('allow_missing_columns')=='yes',keep_dialogs=request.form.get('keep_dialogs')=='yes',
            review_contexts={key:request.form.get('review_context_'+str(key),'') for key in chosen})
    except ValueError as exc:flash(str(exc),'error')
    else:
        if imported:
            refresh_return_rules()
        message='Bestätigte Routinefolgen sind abgeschlossen; weitere Gesprächsfolgen bleiben separat offen.' if request.form.get('keep_dialogs')=='yes' else 'Dialogentscheidungen bleiben separat offen.'
        flash(f'Datenübernahme {imported} gespeichert. '+message if imported else 'Diese Auswahl wurde bereits übernommen.','success')
    return redirect(list_url())


def refresh_return_rules():
    """The open returns are decided again with the new master data; never fails the import."""
    try:
        from .services.return_decisions import after_master_data_change
        after_master_data_change(get_db())
    except Exception:
        pass


def comparison(before,after):
    return sap_views.comparison(before,after)


@bp.post('/fehlende/auswahl')
def selected_missing():
    try:chosen=selection()
    except ValueError as exc:flash(str(exc),'error');return redirect(list_url())
    rows=[]
    for key,revision in chosen.items():
        row=get_db().execute('SELECT * FROM hr_sap_changes WHERE id=?',(key,)).fetchone()
        if not row or row['revision']!=revision or row['superseded_by'] or row['category']!='missing' or row['data_status']!='pending' or not json.loads(row['before_json']).get('active'):
            flash('Bitte nur fehlende, bisher aktive Personen auswählen.','error');return redirect(list_url())
        value=dict(row);value['context']=service.context_token(get_db(),row['person_number']);rows.append(value)
    if len({r['batch_id'] for r in rows})!=1:
        flash('Bitte Personen eines einzelnen Exports auswählen.','error');return redirect(list_url())
    planning_views.named_snapshots(get_db(),rows)
    source=get_db().execute('SELECT * FROM hr_sap_batches WHERE id=?',(rows[0]['batch_id'],)).fetchone()
    return render('sap/missing.html',rows=rows,source_batch=source,source_summary=json.loads(source['summary_json']))


@bp.post('/fehlende/bestaetigen')
def confirm_missing():
    try:
        chosen=selection()
        contexts={key:request.form.get('context_'+str(key),'') for key in chosen}
        count=service.deactivate_missing(get_db(),chosen,contexts=contexts,checked=request.form.get('checked')=='yes',
            reason=request.form.get('reason',''),user_id=actor())
    except ValueError as exc:flash(str(exc),'error')
    else:
        refresh_return_rules()
        flash(f'{count} ausgewählte Personen als nicht mehr im aktuellen Bestand bestätigt. Gespräche und Unterlagen bleiben erhalten.','success')
    return redirect(list_url())


@bp.route('/person/<int:change_id>',methods=['GET','POST'])
def detail(change_id):
    db=get_db();row=db.execute('SELECT * FROM hr_sap_changes WHERE id=?',(change_id,)).fetchone()
    if not row:abort(404)
    if request.method=='POST':
        try:
            if request.form.get('action')=='followup_done' and not request.form.get('reason','').strip():raise ValueError('Bitte das Ergebnis der Gesprächs- und Formularprüfung festhalten.')
            service.resolve(db,change_id,revision=request.form.get('revision',type=int),action=request.form.get('action',''),reason=request.form.get('reason',''),token=request.form.get('context',''),user_id=actor())
        except ValueError as exc:flash(str(exc),'error')
        else:flash('Entscheidung mit Begründung gespeichert.','success')
        return redirect(url_for('sap_work.detail',change_id=change_id,back=request.values.get('back',''),plan_cycle=request.values.get('plan_cycle',type=int)))
    row=dict(row);planning_views.named_snapshots(db,[row])
    row['absence_confirmed']=bool(db.execute("SELECT 1 FROM hr_sap_decisions WHERE change_id=? AND action='deactivate_missing'",(row['id'],)).fetchone())
    impacts=service.impacts(db,row['person_number'])
    for case in impacts:
        person=db.execute('SELECT first_name,last_name FROM employees WHERE pn=?',(case['employee_pn'],)).fetchone()
        cycle=db.execute('SELECT review_year,outlook_year FROM cycles WHERE id=?',(case['cycle_id'],)).fetchone()
        case['person_name']=' '.join(person) if person else 'Name nicht hinterlegt'
        from .services.case_requirements import early_exit
        for part in case['parts']:part['early_exit_suggestion']=early_exit(part)
        case['years']=str(cycle['review_year'])+'/'+str(cycle['outlook_year'])
    column_summary=json.loads(db.execute('SELECT summary_json FROM hr_sap_batches WHERE id=?',(row['batch_id'],)).fetchone()[0])
    return render('sap/detail.html',row=row,comparison=comparison(row['before'],row['after']),missing_columns=column_summary.get('missing_columns',[]),
        issues=json.loads(row['issues_json']),impacts=impacts,context=service.context_token(db,row['person_number']),
        history=db.execute('SELECT * FROM hr_sap_decisions WHERE change_id=? ORDER BY id DESC',(change_id,)).fetchall())


@bp.get('/<int:batch_id>/original')
def original(batch_id):
    row=get_db().execute('SELECT * FROM hr_sap_batches WHERE id=?',(batch_id,)).fetchone()
    if not row or not Path(row['stored_path']).is_file():abort(404)
    if service.legacy.file_sha256(Path(row['stored_path']))!=row['sha256']:abort(409,'Der Originalexport wurde verändert. Bitte dieselbe Originaldatei erneut hochladen.')
    return send_file(row['stored_path'],as_attachment=True,download_name=row['original_filename'])
