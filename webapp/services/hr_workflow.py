"""Arbeitslisten und kontrollierte Übergänge für die eigenständige HR-Betreuung."""
from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path


def stamp():
    return datetime.now().astimezone().isoformat(timespec='microseconds')


def pending_pdfs(db):
    from webapp.migrations import available
    routed=" AND NOT EXISTS(SELECT 1 FROM hr_goal_origins o WHERE o.pdf_import_id=w.id)" if available(db) else ''
    return db.execute("""SELECT w.* FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0"""+routed+' ORDER BY w.id').fetchall()


def pdf_queue(db, *, query='', status='pending', page=1):
    where=[];args=[]
    classification="COALESCE(json_extract(NULLIF(w.reviewed_json,''),'$._intake.classification'),'')"
    from webapp.migrations import available
    if available(db) and status=='pending':
        where.append('NOT EXISTS(SELECT 1 FROM hr_goal_origins o WHERE o.pdf_import_id=w.id)')
    from .mail_forwards import available as forwards_available
    transferred = 'EXISTS(SELECT 1 FROM hr_external_probation_imports x WHERE x.import_id=w.id)' if forwards_available(db) else '0'
    if status=='external':where.append(transferred)
    elif status=='not_md':where.extend(['COALESCE(s.dismissed,0)=1',classification+"='not_md'"])
    elif status=='dismissed':where.extend(['COALESCE(s.dismissed,0)=1',classification+"<>'not_md'", 'NOT '+transferred])
    elif status=='pending':where.append("w.status='pending' AND COALESCE(s.dismissed,0)=0")
    elif status in ('imported','historical','duplicate'):where.append('w.status=?');args.append(status)
    elif status!='all':raise ValueError('Unbekannter Prüfstatus.')
    if query.strip():
        where.append("(w.original_filename LIKE ? OR json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.pn') LIKE ? OR COALESCE(p.first_name,'')||' '||COALESCE(p.last_name,'') LIKE ?)")
        args += ['%'+query.strip()+'%']*3
    clause=' WHERE '+' AND '.join(where) if where else ''
    source=" FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id LEFT JOIN persons p ON p.person_number=json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.pn')"
    total=db.execute('SELECT COUNT(*)'+source+clause,args).fetchone()[0]
    pages=max(1,(total+24)//25);page=max(1,min(page,pages))
    rows=db.execute("SELECT w.id,w.original_filename,w.status,w.created_at,w.official_document_id,p.first_name,p.last_name,p.person_number, json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.document_kind') AS document_kind, json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.period_end') AS period_end, COALESCE(json_extract(NULLIF(w.reviewed_json,''),'$._draft.assignment'),json_extract(COALESCE(NULLIF(w.reviewed_json,''),w.parsed_json),'$.data.ans')) AS assignment_number,COALESCE(s.dismissed,0) AS dismissed,"+classification+" AS classification"+source+clause+' ORDER BY w.id DESC LIMIT 25 OFFSET ?',[*args,(page-1)*25]).fetchall()
    return dict(word_pdf_queue=rows,pdf_total=total,pdf_page=page,pdf_pages=pages,pdf_query=query,pdf_status=status)


def pdf_state(db, item_id):
    row=db.execute('SELECT * FROM workflow_pdf_state WHERE import_id=?',(item_id,)).fetchone()
    result=dict(row) if row else {'revision':0,'dismissed':0,'reason':''}
    item=db.execute('SELECT reviewed_json FROM word_pdf_imports WHERE id=?',(item_id,)).fetchone()
    result['not_md']=bool(result['dismissed'] and item and
        json.loads(item['reviewed_json'] or '{}').get('_intake',{}).get('classification')=='not_md')
    return result


def lock_pdf(db,item_id,revision):
    db.execute('BEGIN IMMEDIATE')
    from .mail_forwards import external, reserved
    if external(db, item_id) or reserved(db, item_id):
        db.rollback()
        raise ValueError('Dieser Probezeiteingang wurde vollständig an die Postfachbetreuung übergeben. Die Bearbeitung in der App ist abgeschlossen.')
    item=db.execute('SELECT status FROM word_pdf_imports WHERE id=?',(item_id,)).fetchone()
    state=pdf_state(db,item_id)
    if not item or item['status']!='pending' or str(state['revision'])!=str(revision):
        db.rollback()
        raise ValueError('Die Prüfung wurde inzwischen geändert. Lade die Seite neu und vergleiche den gespeicherten Stand. Deine Eingaben werden unten weiterhin angezeigt.')
    return state


def advance_pdf(db,item_id,*,dismissed=0,reason=''):
    db.execute('''INSERT INTO workflow_pdf_state(import_id,revision,dismissed,reason,updated_at) VALUES (?,1,?,?,?)
        ON CONFLICT(import_id) DO UPDATE SET revision=revision+1,dismissed=excluded.dismissed,reason=excluded.reason,updated_at=excluded.updated_at''',(item_id,dismissed,reason,stamp()))


def closure_summary(db,cycle_id):
    def count(sql):return db.execute(sql,(cycle_id,)).fetchone()[0]
    from .return_review import available
    pending_handoffs=count("SELECT COUNT(*) FROM hr_return_status WHERE cycle_id=? AND is_current=1 AND NOT complete") if available(db) else count("SELECT COUNT(*) FROM official_documents WHERE cycle_id=? AND is_current=1 AND variant='digital' AND signature_checked=0")
    result={
      'Offene Pflichtdokumente':count("SELECT COUNT(*) FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id WHERE e.cycle_id=? AND e.status<>'cancelled' AND o.required=1 AND o.status NOT IN ('complete','waived')"),
      'Offene Dossierübergaben':pending_handoffs,
      'Offene Word-Versandvorgänge':count("SELECT COUNT(*) FROM word_dispatch_packages p LEFT JOIN word_mail_deliveries d ON d.package_id=p.id WHERE p.cycle_id=? AND p.id=(SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id AND x.manager_pn=p.manager_pn AND x.discarded_at='' AND COALESCE(json_extract(x.manifest_json,'$.stage_key'),'')=COALESCE(json_extract(p.manifest_json,'$.stage_key'),'')) AND COALESCE(d.status,'') NOT IN ('sent_confirmed','cancelled')"),
      'Noch nicht exportierte vollständige Rückblicke':count("SELECT COUNT(*) FROM dialog_cases c JOIN dialog_events e ON e.legacy_case_id=c.case_id WHERE c.cycle_id=? AND c.status='vollstaendig' AND c.official_scope IN ('full','review_only') AND e.sap_leading=1 AND c.overall_rating_code<>'' AND NOT EXISTS(SELECT 1 FROM sap_export_rows r WHERE r.dialog_event_id=e.id)"),
      'Ungebündelte Feedbacks':count('SELECT COUNT(*) FROM word_feedback_submissions WHERE cycle_id=? AND bundle_id IS NULL'),
      'Ungeprüfte PDFs (durchlaufübergreifend)':len(pending_pdfs(db)),
      'Ereignisse ohne Durchlauf (gesamt)':db.execute("SELECT COUNT(*) FROM dialog_events WHERE cycle_id IS NULL AND status<>'cancelled'").fetchone()[0],
    }
    from . import word_returns
    if word_returns.available(db):
        result['Davon nur Word eingegangen – PDF ausstehend'] = count('SELECT COUNT(*) FROM hr_resolved_obligations o WHERE o.cycle_id=? AND '+word_returns.pending_sql())
        result['Word-Rückblicke mit offener Zuordnung (gesamt)'] = db.execute('SELECT COUNT(*) FROM hr_word_returns WHERE obligation_id IS NULL').fetchone()[0]
    from .feedback_workflow import available as feedback_model
    if feedback_model(db):
        result['Offene Feedbackübergaben']=count("SELECT COUNT(*) FROM hr_feedback_handoffs h JOIN feedback_bundles b ON b.id=h.bundle_id WHERE b.cycle_id=? AND h.status<>'staged'")
    from .case_requirements import available as requirement_model
    if requirement_model(db):
        result['Offene Ausblickentscheide nach Probezeit']=count("SELECT COUNT(*) FROM hr_probation_outlook_options WHERE cycle_id=? AND decision IS NULL AND existing_case_id IS NULL")
    result['Ungeklärte Postfachnachrichten (gesamt)']=db.execute("SELECT COUNT(*) FROM inbound_mail_messages WHERE (status='review_required' AND review_completed_at='') OR status IN ('failed','new','ready_to_move')").fetchone()[0]
    from webapp.migrations import available as modern
    if modern(db):
        result['Offene Einzelausgaben']=count("SELECT COUNT(*) FROM word_person_corrections WHERE case_id IN (SELECT case_id FROM dialog_cases WHERE cycle_id=?) AND status NOT IN ('sent_confirmed','cancelled')")
        result['Offene Zielnachreichungs-Versandvorgänge']=count("SELECT COUNT(DISTINCT d.id) FROM hr_goal_dispatches d JOIN hr_goal_dispatch_outputs m ON m.dispatch_id=d.id JOIN hr_goal_outputs o ON o.id=m.output_id JOIN dialog_cases c ON c.case_id=o.case_id WHERE c.cycle_id=? AND d.status NOT IN ('sent_confirmed','cancelled')")
        result['Ungeklärte Erinnerungsvorgänge']=count("SELECT COUNT(*) FROM reminders r LEFT JOIN hr_reminder_resolutions rr ON rr.reminder_id=r.id WHERE r.cycle_id=? AND r.status IN ('prepared','draft_created','failed') AND rr.reminder_id IS NULL")
        from .export_closure_views import export_plan
        export=export_plan(db,cycle_id)
        result['Noch nicht exportierte vollständige Rückblicke']=export['counts']['ready']
        result['SAP-Rückblicke mit Klärungsbedarf']=export['counts']['attention']
    return result


def setup_checks(config,db):
    templates=config.get('WORD_TEMPLATE_PATHS',{})
    items=[]
    config_path=config.get('WORD_CONFIG_PATH','instance/word_config.json')
    config_hint=config.get('WORD_CONFIG_ERROR') or str(config_path)
    if Path(str(config_path)+'.txt').is_file():
        config_hint+=' · Zusätzliche Endung .txt entfernen: word_config.json.txt'
    items.append(('Word-Konfiguration geladen',config.get('WORD_CONFIG_LOADED',False),config_hint))
    for kind,name in [('review','Rückblick'),('outlook','Ausblick'),('probation','Probezeit')]:
        ready=bool(templates.get(kind) and Path(templates[kind]).is_file())
        items.append((name+'-Vorlage vorhanden',ready,templates.get(kind) or 'Kein Pfad in '+str(config_path)+' eingetragen.'))
    from .word_packages import preparation_templates
    for kind,path in preparation_templates(templates).items():
        items.append((('Reflexionsvorlage' if kind=='reflection' else 'Feedbackvorlage')+' vorhanden',path.is_file(),'Dateien unter templates/preparation prüfen; eigene Pfade optional in instance/word_config.json hinterlegen.'))
    for key,name,hint in [('HR_MAILBOX_EMAIL','HR-Absender hinterlegt','HR_MAILBOX_EMAIL in instance/organisation.json ergänzen.'),('OUTLOOK_MAILBOX_NAME','Outlook-Postfach hinterlegt','OUTLOOK_MAILBOX_NAME mit Systemadministration prüfen.')]:
        items.append((name,bool(config.get(key)),hint))
    items.append(('Dossierordner vorhanden',Path(config['DOSSIER_HANDOFF_ROOT']).is_dir(),'Dossierpfad mit Systemadministration prüfen; Schreibzugriff und RPA separat testen.'))
    items.append(('SAP-Daten vorhanden',bool(db.execute('SELECT 1 FROM sap_imports LIMIT 1').fetchone()),'Vollständigen freigegebenen SAP-Export unter Stammdaten einlesen.'))
    items.append(('Prozessbackup vorhanden',bool(list(Path(config['BACKUP_ROOT']).glob('MD_Backup_*.zip'))),'Systemadministration erstellt ein Backup; Vorlagen und Konfiguration zusätzlich sichern.'))
    return items


def attach_event(db,event_id,cycle_id,reason):
    from .sap_staging import available as staged
    e=db.execute('''SELECT e.*,a.person_number,a.assignment_number,m.manager_person_number FROM dialog_events e JOIN employment_assignments a ON a.id=e.employment_id JOIN manager_assignments m ON m.id=e.manager_assignment_id WHERE e.id=?''',(event_id,)).fetchone()
    c=db.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    if not e or e['cycle_id'] is not None or e['status']=='cancelled':raise ValueError('Nur ein offenes Ereignis ohne Durchlauf kann zugeordnet werden.')
    if not c or c['review_year']!=e['review_year'] or (not staged(db) and c['status']=='abgeschlossen'):raise ValueError('Wähle einen passenden Durchlauf mit demselben Rückblickjahr.')
    if not staged(db) and db.execute('SELECT 1 FROM dialog_cases WHERE cycle_id=? AND employee_pn=? AND employment_assignment=? AND manager_pn=?',(cycle_id,e['person_number'],e['assignment_number'],e['manager_person_number'])).fetchone():
        raise ValueError('Für diese Person, Anstellung und Führungslinie besteht bereits ein Fall im Durchlauf. Prüfe diesen bestehenden Fall. Eine doppelte Fehlanlage kannst du aufheben; fachlich unterschiedliche Gespräche benötigen eine Klärung mit der Systemadministration.')
    with db:
        db.execute('''INSERT INTO dialog_cases(case_id,cycle_id,employee_pn,employment_assignment,manager_pn,suggested_scope,suggestion_reason,status,period_start,period_end,data_json,active,updated_at)
            VALUES (?,?,?,?,?,?,?,'offen',?,?,'',1,?)''',(e['event_id'],cycle_id,e['person_number'],e['assignment_number'],e['manager_person_number'],e['required_scope'],reason,e['period_start'],e['period_end'],stamp()))
        db.execute('UPDATE dialog_events SET cycle_id=?,legacy_case_id=?,updated_at=? WHERE id=?',(cycle_id,e['event_id'],stamp(),event_id))
    return e['event_id']


def cancel_manual_event(db,event_id,reason):
    e=db.execute('SELECT * FROM dialog_events WHERE id=?',(event_id,)).fetchone()
    if not e or e['source']!='manual' or e['status']=='cancelled':raise ValueError('Nur ein noch nicht aufgehobenes manuelles Ereignis kann hier aufgehoben werden.')
    if e['legacy_case_id'] and db.execute('SELECT 1 FROM official_documents WHERE case_id=?',(e['legacy_case_id'],)).fetchone():raise ValueError('Zum Ereignis liegen Dokumente vor. Eine Aufhebung erfordert eine separate fachliche Klärung.')
    with db:
        db.execute("UPDATE dialog_events SET status='cancelled',sap_leading=0,source_reason=source_reason || ?,updated_at=? WHERE id=?",('\nAufgehoben: '+reason,stamp(),event_id))
        db.execute("UPDATE document_obligations SET status='waived',updated_at=? WHERE dialog_event_id=?",(stamp(),event_id))
        if e['legacy_case_id']:db.execute('UPDATE dialog_cases SET active=0 WHERE case_id=?',(e['legacy_case_id'],))
