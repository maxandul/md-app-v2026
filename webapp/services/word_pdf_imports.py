"""Prüfbare PDF-Rückläufe und versionierte Zielquellen ohne Arbeitsmappen-ID."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import uuid
from datetime import date, datetime
from pathlib import Path

from .word_pdf import inspect_word_pdf, NARRATIVE_FIELDS
from .documents import PdfInspection, inspect_pdf, _case_row, _store_current_document, refresh_case_status, update_scope_obligations
from .legacy_forms import COMPETENCY_TAGS


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def stage_pdf(connection, path: Path, *, filename: str, directory: Path, auto_handoff_dir=None):
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    existing=connection.execute('SELECT id FROM word_pdf_imports WHERE sha256=?',(digest,)).fetchone()
    if existing:
        return existing['id'], True
    if connection.execute('SELECT id FROM official_documents WHERE sha256=?',(digest,)).fetchone():
        raise ValueError('Dieses PDF wurde bereits als offizielles Dokument importiert.')
    if connection.execute('SELECT id FROM feedback_submissions WHERE sha256=?',(digest,)).fetchone():
        raise ValueError('Dieses Feedback wurde bereits über das Datenblockverfahren importiert.')
    parsed = analyse_pdf(connection, path, filename=filename)
    directory.mkdir(parents=True,exist_ok=True)
    stored=directory/(digest+'-'+uuid.uuid4().hex[:12]+'.pdf')
    try:
        shutil.copyfile(path,stored)
        cursor=connection.execute('''INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,created_at)
            VALUES (?,?,?,?,?)''',(Path(filename).name,str(stored),digest,json.dumps(parsed,ensure_ascii=False),now()))
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback(); stored.unlink(missing_ok=True)
        duplicate=connection.execute('SELECT id FROM word_pdf_imports WHERE sha256=?',(digest,)).fetchone()
        if duplicate:
            return duplicate['id'], True
        raise
    except Exception:
        connection.rollback(); stored.unlink(missing_ok=True); raise
    import_id = cursor.lastrowid
    from . import return_decisions
    rules_mode = return_decisions.mode(connection)
    # With the return rules on «apply», only they take over; the older
    # automation keeps its own switch otherwise.
    if auto_handoff_dir is not None and rules_mode != 'apply':
        from .return_automation import enabled, process_new
        if enabled():
            process_new(connection, import_id, handoff_dir=auto_handoff_dir)
    if rules_mode != 'off':
        # Never raises: the intake itself is already committed.
        return_decisions.on_staged(connection, import_id, setting=rules_mode, handoff_dir=auto_handoff_dir)
    return import_id, False


def analyse_pdf(connection, path: Path, *, filename: str, recognised_text: str | None = None) -> dict:
    """Read-only intake analysis of one PDF; reads master data, writes nothing.

    ``recognised_text`` evaluates a separately recognised text (OCR of an
    image-only scan) exactly like a text layer the scanner supplied; the file
    itself still decides scan or digital. None keeps the PDF's own text.
    """
    from .word_feedback import is_feedback, inspect_feedback
    inspection = inspect_pdf(path, recognised_text=recognised_text)
    parsed = (inspect_feedback(path, filename, recognised_text=recognised_text)
              if inspection.data.get('document','').upper()=='FEEDBACK' or is_feedback(inspection.text, filename)
              else inspect_word_pdf(path, recognised_text=recognised_text))
    from .return_review import available as return_model
    if return_model(connection) and inspection.data.get('document','').upper() in ('RUECKBLICK','AUSBLICK'):
        # Retain the legacy intake via the same explicit review; a data block
        # alone is not a validated form profile for automatic acceptance.
        block=inspection.data
        parsed['data'].update({k:block[k] for k in ('pn','manager_pn','ans','period_start','period_end','dialog_date','rating') if k in block})
        parsed['data']['document_kind']='review' if block['document'].upper()=='RUECKBLICK' else 'outlook'
        parsed['scope']=block.get('scope','')
        parsed['issues'].append('Frühere Version der Arbeitsmappe: Angaben, Durchführung und alle Inhalte vollständig am Original prüfen.')
    if parsed.get('data', {}).get('document_kind') != 'feedback':
        from .return_identity import supplement_identity, check_form_name, check_multiple_people
        check_form_name(connection, parsed)
        if parsed.get('form_name_hint'):
            from .pdf_validation import validate_format
            validate_format(path, parsed)
        supplement_identity(parsed, filename)
        check_multiple_people(parsed)
    return parsed


def matching_cases(connection, data):
    # Führungskraft nur anzeigen: Wechsel darf die richtige Person nicht ausschliessen.
    pn=data.get('pn',''); kind=data.get('document_kind','')
    year=data.get('period_end','')[:4]
    if not pn or kind not in ('review','outlook'):
        return []
    year_column='outlook_year' if kind=='outlook' else 'review_year'
    from webapp.migrations import available
    if available(connection):
        from .part_responsibilities import resolve
        matches=[]
        for row in connection.execute('SELECT case_id FROM dialog_cases WHERE employee_pn=? ORDER BY id',(pn,)):
            if not connection.execute('''SELECT 1 FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
                WHERE de.legacy_case_id=? AND o.document_kind=?''',(row['case_id'],kind)).fetchone():continue
            part=resolve(connection,row['case_id'],kind)
            if not year.isdigit() or part['period_end'][:4]==year:matches.append(part)
        return matches
    return [dict(row) for row in connection.execute(f'''SELECT dc.*,c.review_year,c.outlook_year,e.first_name,e.last_name
        FROM dialog_cases dc JOIN cycles c ON c.id=dc.cycle_id JOIN employees e ON e.pn=dc.employee_pn
        WHERE dc.employee_pn=? AND (?='' OR c.{year_column}=?) ORDER BY dc.id''',
        (pn,year if year.isdigit() else '',int(year) if year.isdigit() else 0))]


def _fill_context_value(reviewed, key, value, origin):
    """Keep original extraction untouched and make every default traceable."""
    if not reviewed['data'].get(key) and value:
        reviewed['data'][key] = value
        reviewed.setdefault('filled_fields', {})[key] = {'value':value,'origin':origin}


def _validate(reviewed):
    data=reviewed['data']
    if data.get('document_kind') not in ('review','outlook') or not str(data.get('pn','')).isdigit():
        raise ValueError('Dokumenttyp und Personalnummer müssen geprüft sein.')
    regular_review = data['document_kind']=='review' and data.get('probation')!='ja'
    for key in ('period_start','period_end','dialog_date','conducted'):
        data.setdefault(key,'')
    if regular_review and (not data['period_start'] or not data['period_end']):
        raise ValueError('Bitte beide Datumsfelder «Rückblick auf: von … bis …» ausfüllen.')
    for key in ('period_start','period_end','dialog_date'):
        if data[key]:
            try:
                date.fromisoformat(data[key])
            except (ValueError,TypeError):
                raise ValueError('Bitte gültige Datumsangaben erfassen.') from None
    if data['period_start'] and data['period_end'] and data['period_start']>data['period_end']:
        raise ValueError('Der Zeitraum endet vor seinem Beginn.')
    if data.get('conducted') not in ('', 'ja', 'nein'):
        raise ValueError('Ungültige Angabe zur Durchführung.')
    if data['conducted'] == 'nein':
        if any(data.get(k) for k in ('dialog_date', 'rating', 'employment_continues')) or reviewed.get('scan_required'):
            raise ValueError('Bei Nichtdurchführung Gesprächsdatum, Beurteilung, Anstellungsentscheid und Scan-Anforderung leer lassen.')
        if reviewed.get('assessments') or (data['document_kind']=='outlook' and (reviewed.get('performance_goals') or reviewed.get('development_goals'))):
            raise ValueError('Bei Nichtdurchführung sind aktuelle Einschätzungen oder vereinbarte Ziele widersprüchlich. Bitte am Original klären.')
    for key in ('higher_manager_requested', 'sap_current', 'career_requested', 'employment_continues'):
        if data.get(key, '') not in ('', 'ja', 'nein'):
            raise ValueError('Ungültige Ja-/Nein-Angabe.')
    narratives = reviewed.get('narratives', {})
    if not isinstance(narratives, dict) or any(k not in NARRATIVE_FIELDS or not isinstance(v, str) for k, v in narratives.items()):
        raise ValueError('Ungültige Freitextangaben.')
    if data.get('rating','') not in ('','A','B','C','D','E'):
        raise ValueError('Ungültige Gesamtbeurteilung.')
    if data['document_kind']=='review' and data['conducted']!='nein':
        if regular_review and data.get('rating') not in tuple('ABCDE'):
            raise ValueError('Bitte die Gesamtbeurteilung anhand des PDF prüfen und auswählen.')
        _fill_context_value(reviewed,'dialog_date',date.today().isoformat(),'current_date')
    for key in ('performance_goals','development_goals'):
        goals=reviewed.get(key,[])
        if not isinstance(goals,list) or len(goals)>200:
            raise ValueError('Ungültige Zielanzahl.')
        for goal in goals:
            if not isinstance(goal,dict) or any(not isinstance(goal.get(k,''),str) for k in ('title','criteria','steps','target_date','competency')):
                raise ValueError('Ungültige Zielangaben.')
            if key=='development_goals' and goal.get('competency') and goal['competency'] not in COMPETENCY_TAGS.values():
                raise ValueError('Unbekannte Kompetenz beim Entwicklungsziel.')
        reviewed[key]=[goal for goal in goals if any(goal.get(k,'').strip() for k in ('title','criteria','steps','target_date'))]
    if not isinstance(reviewed.get('assessments',{}),dict) or any(k not in COMPETENCY_TAGS.values() or not isinstance(v,str) for k,v in reviewed.get('assessments',{}).items()):
        raise ValueError('Ungültige Kompetenz-Einschätzung.')


def confirm_import(connection, import_id: int, *, reviewed: dict, assignment: str, case_id: str,
                   historical: bool, reason: str, user_id=None, validation_origin='manual'):
    from .mail_forwards import external, reserved
    if external(connection, import_id) or reserved(connection, import_id):
        raise ValueError('Dieser Probezeiteingang wurde vollständig an die Postfachbetreuung übergeben.')
    if validation_origin not in ('manual','automatic'):
        raise ValueError('Ungültige Herkunft der Datenprüfung.')
    _validate(reviewed)
    reviewed['data']['ans']=assignment
    reviewed['data']['probation']='ja' if reviewed['data'].get('probation')=='ja' else 'nein'
    reviewed.setdefault('scan_required',False)
    reviewed.setdefault('narratives',{})
    for key in ('narratives', 'assessments'):
        reviewed[key] = {name: value.replace('\r\n','\n').replace('\r','\n').strip() for name,value in reviewed.get(key,{}).items()}
    data=reviewed['data']; kind=data['document_kind']; pn=data['pn']
    item=connection.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
    if not item or item['status']!='pending':
        raise ValueError('Dieser Rücklauf ist nicht mehr zur Prüfung offen.')
    original = json.loads(item['parsed_json'])
    if original.get('multiple_people'):
        raise ValueError('Sammelscan zuerst manuell trennen und die Einzel-PDFs neu einlesen.')
    if original.get('identity_conflicts') and (validation_origin=='automatic' or not reason.strip()):
        raise ValueError('Widersprüchliche Formularidentität: Zuordnung am Original prüfen und begründen.')
    if connection.execute('SELECT 1 FROM workflow_pdf_state WHERE import_id=? AND dismissed=1',(import_id,)).fetchone():
        raise ValueError('Diese Prüfung ist zurückgestellt. Bitte zuerst wieder öffnen.')
    employment=connection.execute('SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number=?',(pn,assignment)).fetchone()
    if not employment:
        raise ValueError('Personalnummer und Anstellung sind nicht in den Stammdaten vorhanden.')
    case=None
    part=None
    if historical:
        if data['conducted']=='nein':
            raise ValueError('Ein nicht durchgeführter Ausblick kann nicht als vereinbarte Vorjahresziele übernommen werden.')
        if kind!='outlook':
            raise ValueError('Als nachgereichte Vorjahresziele sind nur Ausblicke zulässig.')
        if not data['period_end']:
            raise ValueError('Bitte die Vorjahresziele einem Zieljahr zuordnen.')
        year=int(data['period_end'][:4])
        _fill_context_value(reviewed,'period_start',f'{year}-01-01','goal_year')
    else:
        case=_case_row(connection,case_id)
        current_scope = case['official_scope'] or case['suggested_scope']
        if reviewed.get('scope') and reviewed['scope'] != current_scope:
            raise ValueError('Der gesamte MD-Umfang bleibt wie im bestehenden Gespräch. Eine Umfangsänderung separat in der Akte klären.')
        reviewed['scope'] = current_scope
        expected=case['outlook_year'] if kind=='outlook' else case['review_year']
        from webapp.migrations import available
        if available(connection):
            from .part_responsibilities import resolve
            part=resolve(connection,case_id,kind)
            from .case_requirements import override
            decision=override(connection,part['obligation_id'])
            if decision and decision['mode']=='waived':
                raise ValueError('Dieser Rückblick oder Ausblick ist nach HR-Entscheid entfallen. Für einen neuen Rücklauf zuerst den Auftrag ausdrücklich wieder aktivieren.')
            if kind!='review' or data.get('probation')=='ja':
                expected=int(part['period_end'][:4])
            case={**dict(case),'manager_pn':part['manager_pn']}
            if original.get('data',{}).get('manager_pn') and original['data']['manager_pn'] != part['manager_pn'] and not reason.strip():
                raise ValueError('Abweichende Führungskraft: Übernahme der eingereichten Version bitte begründen.')
        if kind!='review' or data.get('probation')=='ja':
            context=part or {'period_start':case['period_start'] if kind=='review' and case['period_start'] else f'{expected}-01-01',
                            'period_end':case['period_end'] if kind=='review' and case['period_end'] else f'{expected}-12-31'}
            for key in ('period_start','period_end'):
                _fill_context_value(reviewed,key,context[key],'selected_case')
        year=int(data['period_end'][:4])
        if case['employee_pn']!=pn or case['employment_assignment']!=assignment or expected!=year:
            raise ValueError('Personalnummer, Anstellung oder Zielzeitraum passen nicht zum gewählten Gespräch.')
        event_status=connection.execute('SELECT status FROM dialog_events WHERE legacy_case_id=?',(case_id,)).fetchone()
        if event_status and event_status['status']=='cancelled':
            raise ValueError('Dieses Ereignis wurde aufgehoben. Bitte die Fallzuordnung fachlich klären.')
        from .sap_staging import available as staged
        if not staged(connection) and case['status'] and connection.execute('SELECT status FROM cycles WHERE id=?',(case['cycle_id'],)).fetchone()[0]=='abgeschlossen':
            raise ValueError('Dieser Durchlauf ist abgeschlossen. Öffne ihn für die Nachbearbeitung zuerst wieder in der Durchlaufübersicht.')
        if part:
            case['_document_manager']=data.get('manager_pn') or part['manager_pn']
    _validate(reviewed)
    if kind=='review' and data.get('probation')!='ja':
        from .form_data import validate_review_period
        validate_review_period(data['period_start'],data['period_end'],expected,
                               employment['entry_date'],employment['exit_date'])
    if case and kind=='review':
        event=connection.execute('SELECT event_type FROM dialog_events WHERE legacy_case_id=?',(case_id,)).fetchone()
        if event and (event['event_type']=='probation_review') != (data.get('probation')=='ja'):
            raise ValueError('Probezeitformular und Ereignisart des Falls passen nicht zusammen.')
    source=Path(item['stored_path'])
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest()!=item['sha256']:
        raise ValueError('Das gespeicherte Original-PDF fehlt oder wurde verändert.')
    comparable = lambda value: {k:v for k,v in value.items() if k in ('data','scope','performance_goals','development_goals','assessments','scan_required','narratives','unavailable_content') and (k!='unavailable_content' or v)}
    for previous in connection.execute("SELECT id,reviewed_json,case_id FROM word_pdf_imports WHERE status IN ('imported','historical') ORDER BY id"):
        if (previous['case_id'] or '') == (case_id if not historical else '') and comparable(json.loads(previous['reviewed_json'])) == comparable(reviewed):
            with connection:
                connection.execute("""UPDATE word_pdf_imports SET status='duplicate',duplicate_of=?,
                    reviewed_json=?,case_id=?,review_note=?,reviewed_by=?,reviewed_at=? WHERE id=?""",
                    (previous['id'],json.dumps(reviewed,ensure_ascii=False),previous['case_id'],
                     f"Inhaltliche Dublette von Prüfung {previous['id']}. " + reason,user_id,now(),import_id))
            return None
    if kind=='outlook' and data['conducted']=='nein' and connection.execute(
        'SELECT 1 FROM word_pdf_goal_versions WHERE employee_pn=? AND assignment_number=? AND goal_year=? AND is_current=1', (pn, assignment, year)).fetchone():
        raise ValueError('Für dieses Jahr bestehen bereits vereinbarte Vorjahresziele. Die Nichtdurchführung muss zuerst fachlich geklärt werden.')
    inspection=inspect_pdf(source)
    timestamp=now(); document_id=None
    with connection:
        # Alle Änderungen in einer Transaktion; kein partieller Ziel-/Dokumentimport.
        unavailable = reviewed.get('unavailable_content', [])
        if kind=='outlook' and data['conducted']!='nein' and not set(unavailable).intersection(('performance_goals','development_goals')):
            old=connection.execute('''SELECT * FROM word_pdf_goal_versions WHERE employee_pn=? AND assignment_number=? AND goal_year=? AND is_current=1''',(pn,assignment,year)).fetchone()
            if old:
                if old['case_id'] and old['case_id']!=case_id:
                    raise ValueError('Die bisherigen Vorjahresziele gehören zu einem anderen Gespräch. Bitte dort ersetzen, damit die Quellen nicht auseinanderlaufen.')
                connection.execute('UPDATE word_pdf_goal_versions SET is_current=0 WHERE id=?',(old['id'],))
            connection.execute('''INSERT INTO word_pdf_goal_versions(import_id,employee_pn,assignment_number,goal_year,period_start,period_end,goals_json,case_id,replaces_id,replacement_reason)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',(import_id,pn,assignment,year,data['period_start'],data['period_end'],json.dumps({'performance_goals':reviewed.get('performance_goals',[]),'development_goals':reviewed.get('development_goals',[])},ensure_ascii=False),case_id if case else None,old['id'] if old else None,reason.strip()))
        if case:
            scope=reviewed.get('scope','')
            if scope not in ('full','review_only','outlook_only') or (kind=='review' and scope=='outlook_only') or (kind=='outlook' and scope=='review_only'):
                raise ValueError('Bitte einen zum Dokument passenden MD-Umfang wählen.')
            block={**data,'source':'word_pdf','word_pdf_import_id':str(import_id),
                   'review_competencies':'|'.join(k for k,v in reviewed.get('assessments',{}).items() if v.strip()),
                   'development_competencies':'|'.join(dict.fromkeys(g.get('competency','') for g in reviewed.get('development_goals',[]) if kind=='outlook' and g.get('competency')))}
            block['unavailable_content'] = unavailable
            not_conducted = data['conducted']=='nein'
            document_id=_store_current_document(connection,case=case,document_kind=kind,variant='administrative' if not_conducted else 'digital',original_filename=item['original_filename'],stored_path=source,digest=item['sha256'],received_at=item['created_at'],inspection=PdfInspection(inspection.text,block,inspection.page_count,inspection.fill_sign_detected,inspection.fill_sign_count),signature_checked=False,scan_required=False if not_conducted else (kind=='review' and data.get('rating') in ('D','E')),handoff_status='not_applicable' if not_conducted else 'needs_signature_check',replacement_reason=reason)
            payload=json.loads(case['data_json'] or '{}')
            section=dict(payload.get(kind) or {})
            if kind=='outlook':
                section.update(performance_goals=reviewed.get('performance_goals',[]),development_goals=reviewed.get('development_goals',[]))
            else:
                section.update(previous_performance_goals=reviewed.get('performance_goals',[]),previous_development_goals=reviewed.get('development_goals',[]),competencies=[{'competency':k,'text':v} for k,v in reviewed.get('assessments',{}).items() if v.strip()])
            section.update({key: data.get(key, '') for key in ('conducted', 'no_md_reason', 'period_start', 'period_end', 'dialog_date', 'higher_manager_requested', 'sap_current', 'career_requested')})
            section['narratives'] = reviewed.get('narratives', {})
            section['unavailable_content'] = unavailable
            section['character_counts'] = {key: len(value.strip()) for key, value in section['narratives'].items()}
            section['assessment_character_counts'] = {key: len(value.strip()) for key, value in reviewed.get('assessments', {}).items()}
            section['sap_clarification_required'] = data.get('sap_current') == 'nein'
            from .text_metrics import section_metrics
            section.update(section_metrics({**section,'assessments':reviewed.get('assessments',{})}))
            section['word_pdf_import_id']=import_id
            payload[kind]=section
            connection.execute('UPDATE dialog_cases SET data_json=?,official_scope=?,updated_at=? WHERE case_id=?',(json.dumps(payload,ensure_ascii=False),scope,timestamp,case_id))
            if kind=='review':
                connection.execute("UPDATE dialog_cases SET dialog_date=?,period_start=?,period_end=?,overall_rating_code=?,agreement='' WHERE case_id=?",(data['dialog_date'],data['period_start'],data['period_end'],data.get('rating',''),case_id))
            update_scope_obligations(connection,case_id=case_id,scope=scope,timestamp=timestamp)
            from . import return_review
            if return_review.available(connection):
                return_review.register(connection,document_id,source_role=reviewed.get('source_role','digital'),user_id=user_id,reviewed=reviewed,validation_origin=validation_origin)
            refresh_case_status(connection,case_id)
        connection.execute('''UPDATE word_pdf_imports SET reviewed_json=?,status=?,case_id=?,official_document_id=?,review_note=?,reviewed_by=?,reviewed_at=? WHERE id=?''',(json.dumps(reviewed,ensure_ascii=False),'historical' if historical else 'imported',case_id if case else None,document_id,reason,user_id,timestamp,import_id))
    return document_id
