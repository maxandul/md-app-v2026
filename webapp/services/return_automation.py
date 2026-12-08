"""Admit only validated new originals; use the existing versioned handoff.

No OCR guesses, replacement, email movement or signature decisions. Data commit
and file delivery are separate: a delivery failure must not import data twice.
"""
from copy import deepcopy
import json
from pathlib import Path

from . import return_review as returns
from .word_pdf import inspect_word_pdf


def enabled():
    from flask import current_app, has_app_context
    return bool(has_app_context() and current_app.config.get('HR_GOAL_WORKFLOW')
                and current_app.config.get('HR_RETURN_AUTOMATION'))


def record(db, import_id, state, reasons=()):
    row = db.execute('SELECT parsed_json FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
    parsed = json.loads(row[0])
    parsed['automation'] = {'state':state,'reasons':list(reasons)}
    with db:
        db.execute('UPDATE word_pdf_imports SET parsed_json=? WHERE id=?',
                   (json.dumps(parsed,ensure_ascii=False),import_id))
    return parsed['automation']


def process_new(db, import_id, *, handoff_dir):
    from .word_pdf_imports import confirm_import, _validate
    if not enabled() or not returns.available(db):
        return {'state':'disabled','reasons':[]}
    db.execute('BEGIN IMMEDIATE')
    try:
        item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone()
        if not item or item['status']!='pending' or item['reviewed_json']:
            db.rollback()
            return {'state':'unchanged','reasons':[]}
        staged = json.loads(item['parsed_json'])
        conflicts = staged.get('identity_conflicts', [])
        if conflicts:
            db.rollback()
            return record(db,import_id,'needs_review',conflicts)
        if db.execute('SELECT 1 FROM workflow_pdf_state WHERE import_id=?',(import_id,)).fetchone():
            raise ValueError('Die manuelle Bearbeitung dieses Eingangs hat bereits begonnen.')
        if db.execute('SELECT 1 FROM hr_goal_origins WHERE pdf_import_id=?',(import_id,)).fetchone():
            raise ValueError('Dieser Eingang wird bereits als Zielquelle bearbeitet.')
        source = returns.checked_file(item['stored_path'],item['sha256'])
        parsed = inspect_word_pdf(source)
        if 'MD-DATENBLOCK' in parsed.get('text',''):
            raise ValueError('Frühere Arbeitsmappenfassung: vollständige Angaben manuell prüfen.')
        from .return_identity import check_form_name
        check_form_name(db, parsed)
        if parsed.get('form_name_hint'):
            from .pdf_validation import validate_format
            validate_format(source, parsed)
        validation = parsed.get('validation',{})
        if not validation.get('eligible'):
            db.rollback()
            return record(db,import_id,'needs_review',validation.get('reasons') or ['Formularformat nicht validiert.'])
        data = parsed['data']
        if data.get('probation') == 'ja' and data.get('employment_continues') not in ('ja','nein'):
            raise ValueError('Anstellungsentscheid fehlt oder ist nicht eindeutig lesbar (Ja oder Nein erforderlich).')
        from .return_assignment import select_part
        regular_review = data.get('document_kind')=='review' and data.get('probation')!='ja'
        if regular_review:
            from .import_periods import review_year, normalize
            year = review_year(data, parsed.get('period_original',{}))
            # Selection uses the explicit year, while normalisation below still
            # uses the original, independently extracted boundaries.
            selection = {**data, 'period_end':data.get('period_end') or f'{year}-12-31'}
            if data.get('period_start') and data['period_start'][:4]!=str(year):
                raise ValueError('Beurteilungsjahr ist nicht eindeutig lesbar.')
            part = select_part(db, selection, normalize_review=True)
            employment = db.execute('SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number=?',
                                    (data['pn'],part['employment_assignment'])).fetchone()
            period = normalize(data, employment, year)
            if data.get('dialog_date') and data['dialog_date'] < period['period_start']:
                raise ValueError('Das Gesprächsdatum liegt vor dem Rückblickzeitraum. Datum und Zuordnung klären.')
        else:
            part = select_part(db, data)
        if db.execute('SELECT 1 FROM official_documents WHERE case_id=? AND document_kind=? AND is_current=1',
                      (part['case_id'],data['document_kind'])).fetchone():
            raise ValueError('Für diesen Gesprächsteil besteht bereits eine Fassung. Ersatz oder zusätzlichen Scan manuell klären.')
        others = db.execute("""SELECT w.id,w.parsed_json FROM word_pdf_imports w
            LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
            WHERE w.id<>? AND w.status='pending' AND COALESCE(s.dismissed,0)=0""",(import_id,))
        for other in others:
            prior_parsed = json.loads(other['parsed_json'])
            prior = prior_parsed.get('data',{})
            same = all(prior.get(k)==data.get(k) for k in ('pn','document_kind','period_start','period_end'))
            if (regular_review and prior.get('pn')==data.get('pn') and prior.get('document_kind')=='review'
                and prior.get('probation')!='ja' and (not prior.get('ans') or prior['ans']==part['employment_assignment'])):
                try:
                    prior_year = review_year(prior, prior_parsed.get('period_original',{}))
                    if prior_year==year:
                        prior_period = normalize(prior,employment,year)
                        same = part['period_start'] <= prior_period['period_start'] <= prior_period['period_end'] <= part['period_end']
                except ValueError:
                    # An undated pending return of this person cannot safely be
                    # discarded as belonging to a different conversation.
                    same = True
            if same:
                raise ValueError('Ein weiterer ungeklärter Rücklauf für denselben Gesprächsteil liegt bereits vor.')
        reviewed = {k:deepcopy(parsed.get(k,{} if k in ('data','narratives','assessments') else []))
                    for k in ('data','narratives','assessments','performance_goals','development_goals')}
        if regular_review:
            changed = {key:{'original':data.get(key) or parsed.get('period_original',{}).get(key,''),
                            'value':value, 'origin':'employment_year'}
                       for key,value in period.items() if value!=data.get(key)}
            if changed:
                reviewed['period_normalization'] = changed
                reviewed['filled_fields'] = {key:{'value':v['value'],'origin':v['origin']} for key,v in changed.items()}
            reviewed['data'].update(period)
        reviewed['content_warnings'] = parsed.get('content_warnings',[])
        reviewed['unavailable_content'] = parsed.get('unavailable_content',[])
        if data.get('conducted')=='nein' and reviewed['unavailable_content']:
            raise ValueError('Nichtdurchführung und unklare Inhalte: Widersprüche zuerst am Original prüfen.')
        for field in reviewed['unavailable_content']:
            group, _, name = field.partition('.')
            if name:
                reviewed[group].pop(name,None)
            elif group in reviewed:
                reviewed[group] = {} if group in ('narratives','assessments') else []
        for key in ('performance_goals','development_goals'):
            for goal in reviewed[key]:goal.pop('evidence',None)
        if parsed.get('form_name_hint'):
            reviewed['identity_basis']=parsed['form_name_hint']
        reviewed.update(scope=part['official_scope'] or part['suggested_scope'],source_role='digital',
                        format_validation={**validation,'sha256':item['sha256']})
        _validate(reviewed)
        # confirm_import commits this reservation and all data in one transaction.
        doc = confirm_import(db,import_id,reviewed=reviewed,assignment=part['employment_assignment'],case_id=part['case_id'],
                             historical=False,reason='',validation_origin='automatic')
        if regular_review and not part['responsibility_revision']:
            part = {**part, **period}
    except (ValueError,LookupError) as exc:
        db.rollback()
        return record(db,import_id,'needs_review',[str(exc)])
    except Exception:
        db.rollback()
        raise
    if doc is None:
        return record(db,import_id,'duplicate')
    state = returns.view(db,doc)
    if any(state['part'][k]!=part[k] for k in ('manager_pn','period_start','period_end','responsibility_revision','required','active')):
        return record(db,import_id,'handoff_pending',['Gesprächsteilzuordnung hat sich nach der Datenübernahme geändert. Bereitstellung manuell prüfen.'])
    if not state['signature_ready']:
        return record(db,import_id,'signature_required',[state['signature_label']])
    try:
        returns.handoff(db,doc,directory=Path(handoff_dir),revision=state['revision'],token=state['token'])
    except (OSError,ValueError) as exc:
        return record(db,import_id,'handoff_pending',[str(exc)])
    return record(db,import_id,'staged')
