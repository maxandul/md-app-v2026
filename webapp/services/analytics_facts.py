"""Read current conversation parts in bulk, preserving dates and field availability."""
import json
from datetime import date
from .text_metrics import section_metrics


def object_data(value):
    try:
        result = json.loads(value or '{}')
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def facts(db, *, cycle_id=None, event_type=''):
    from .dialog_events import EVENT_TYPE_LABELS
    if event_type and event_type not in EVENT_TYPE_LABELS:
        raise ValueError('Die gewählte Dialogart ist ungültig.')
    where = ["de.status<>'cancelled'",'COALESCE(dc.active,1)=1']
    params = []
    if cycle_id is not None:
        where.append('de.cycle_id=?');params.append(cycle_id)
    if event_type:
        where.append('de.event_type=?');params.append(event_type)
    events = [dict(r) for r in db.execute('''SELECT de.*,dc.data_json,dc.overall_rating_code,
        dc.dialog_date AS case_dialog_date,dc.status AS case_status,
        ea.person_number AS employee_pn,ea.assignment_number,ea.org_unit,
        p.first_name,p.last_name,c.outlook_year
        FROM dialog_events de JOIN employment_assignments ea ON ea.id=de.employment_id
        JOIN persons p ON p.person_number=ea.person_number
        LEFT JOIN dialog_cases dc ON dc.case_id=de.legacy_case_id
        LEFT JOIN cycles c ON c.id=de.cycle_id WHERE '''+' AND '.join(where)+' ORDER BY de.id',params)]
    event_ids = {e['id'] for e in events}
    cases = {e['legacy_case_id'] for e in events}
    documents = {}
    for row in db.execute("""SELECT * FROM official_documents WHERE is_current=1
        AND document_kind IN ('review','outlook','no_md')
        ORDER BY CASE variant WHEN 'digital' THEN 0 WHEN 'administrative' THEN 1 ELSE 2 END,id DESC"""):
        if row['case_id'] in cases or row['dialog_event_id'] in event_ids:
            documents.setdefault((row['case_id'],row['document_kind']),dict(row))
    imports = {str(r['id']):dict(r) for r in db.execute('SELECT id,parsed_json,reviewed_json FROM word_pdf_imports')}
    obligations = {}
    modern = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_resolved_obligations'").fetchone())
    if modern:
        rows = db.execute('SELECT * FROM hr_resolved_obligations')
    else:
        rows = db.execute('''SELECT o.*,fo.org_unit AS form_org_unit FROM document_obligations o
            JOIN dialog_events de ON de.id=o.dialog_event_id
            LEFT JOIN dialog_form_org_units fo ON fo.dialog_event_id=de.id''')
    for row in rows:
        if row['dialog_event_id'] in event_ids:
            obligations[(row['dialog_event_id'],row['document_kind'])] = dict(row)
    signature = {r['document_id']:bool(r['required'] and not r['signature_ready']) for r in db.execute('SELECT * FROM hr_return_status')} if modern else {}
    result = []
    for event in events:
        if event['event_type']=='location_meeting':continue
        payload = object_data(event['data_json'])
        for kind in ('review','outlook'):
            section = payload.get(kind) if isinstance(payload.get(kind),dict) else {}
            doc = documents.get((event['legacy_case_id'],kind))
            if kind=='review' and not doc:doc=documents.get((event['legacy_case_id'],'no_md'))
            block = object_data(doc['data_block_json']) if doc else {}
            obligation = obligations.get((event['id'],kind))
            expected = (event['required_scope'] in ('full',kind+'_only'))
            if not expected and not doc and not section:continue
            org = obligation.get('form_org_unit') if obligation else None
            if org is None:org=event['org_unit']
            conducted = block.get('conducted',section.get('conducted',''))
            waiver = conducted=='nein' or bool(doc and doc['document_kind']=='no_md')
            raw_date = ((event['case_dialog_date'] or section.get('dialog_date') or block.get('dialog_date'))
                        if kind=='review' else (section.get('dialog_date') or block.get('dialog_date') or (event['dialog_date'] if event['required_scope']=='outlook_only' else '')))
            origin = 'form'
            imp = imports.get(str(block.get('word_pdf_import_id') or section.get('word_pdf_import_id')))
            if imp:
                filled = object_data(imp['reviewed_json']).get('filled_fields',{}).get('dialog_date',{})
                if filled and raw_date==filled.get('value'):origin=filled.get('origin','replacement')
            try:
                actual = date.fromisoformat(str(raw_date or '')).isoformat() if origin=='form' else ''
                if actual and (actual > date.today().isoformat() or actual < str(event['review_year'])+'-01-01'):actual=''
            except ValueError:actual=''
            if waiver:actual=''
            metrics = {k:section[k] for k in ('word_counts','assessment_word_counts','performance_goals_word_counts','development_goals_word_counts') if k in section}
            metrics.update(section_metrics(section))
            # Competency texts are stored as a list in the canonical case payload.
            if isinstance(section.get('competencies'),list):
                from .text_metrics import word_count
                metrics.setdefault('assessment_word_counts',{}).update({v['competency']:word_count(v.get('text'))
                    for v in section['competencies'] if isinstance(v,dict) and v.get('competency')})
            for group in section.get('unavailable_content', block.get('unavailable_content', [])):
                metric = {'assessments':'assessment_word_counts','performance_goals':'performance_goals_word_counts',
                          'development_goals':'development_goals_word_counts','narratives':'word_counts'}.get(group)
                if metric:
                    metrics.pop(metric,None)
            result.append(dict(event=event,kind=kind,org_unit=org or '',section=section,block=block,
                document=doc,signature_pending=signature.get(doc['id'],bool(doc['scan_required'] and not doc['signature_checked'])) if doc else False,obligation=obligation,expected=expected,waiver=waiver,
                observed=bool(doc or section or (kind=='review' and event['overall_rating_code'])),
                dialog_date=actual,date_origin=origin,raw_dialog_date=raw_date or '',metrics=metrics))
    return result
