"""The documents of one review or outlook: every received version and declined submissions; reading only."""
import json

from . import return_review

VARIANT_LABELS = {
    'digital': 'PDF',
    'scan': 'Scan',
    'administrative': 'Bestätigung «nicht durchgeführt»',
}

# The filing state of a version without a return review (older returns).
HANDOFF_LABELS = {
    'not_applicable': 'Keine Ablage im Personaldossier vorgesehen',
    'needs_signature_check': 'Ablage im Personaldossier offen',
    'waiting_scan': 'Scan erforderlich',
    'staged': 'Für die Ablage im Personaldossier bereitgestellt',
}


def _data_block(value):
    try:
        result = json.loads(value or '{}')
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def _state(row, tracked):
    """The filing state in HR terms: from the return review where there is one, else from the version."""
    if tracked and row['tracked']:
        return return_review.next_action(row)
    return HANDOFF_LABELS.get(row['handoff_status'], '')


def documents(db, case_id, kind):
    """Every version of the part ``kind`` of ``case_id``, current first, newest first.

    A confirmation «not conducted» (``no_md``) belongs to both parts.
    Each row: ``id, label, filename, received_at, current, state, sha256,
    replacement_reason, not_conducted, no_md_reason, review_import_id, return_id``.
    """
    tracked = return_review.available(db)
    status = ('LEFT JOIN hr_return_status s ON s.document_id=d.id' if tracked else '')
    columns = ('s.document_id AS tracked,s.complete,s.external_open,s.handoff_unclear,s.due_file,s.scan_missing'
               if tracked else 'NULL AS tracked')
    rows = db.execute(f'''SELECT d.id,d.variant,d.original_filename,d.received_at,d.is_current,d.sha256,
            d.replacement_reason,d.replaces_document_id,d.handoff_status,d.data_block_json,{columns}
        FROM official_documents d {status}
        WHERE d.case_id=? AND d.document_kind IN (?,'no_md')
        ORDER BY d.is_current DESC,d.received_at DESC,d.id DESC''', (case_id, kind)).fetchall()
    result = []
    for row in rows:
        data = _data_block(row['data_block_json'])
        import_id = data.get('word_pdf_import_id')
        result.append({
            'id': row['id'], 'label': VARIANT_LABELS.get(row['variant'], 'Dokument'),
            'filename': row['original_filename'], 'received_at': row['received_at'],
            'current': bool(row['is_current']), 'state': _state(row, tracked),
            'sha256': row['sha256'],
            # Why this version took the place of an earlier one; a note without an earlier version says nothing here.
            'replacement_reason': row['replacement_reason'] if row['replaces_document_id'] else '',
            'not_conducted': data.get('conducted') == 'nein', 'no_md_reason': data.get('no_md_reason', ''),
            'review_import_id': int(import_id) if str(import_id or '').isdigit() else None,
            'return_id': row['id'] if tracked and row['tracked'] and row['is_current'] else None,
        })
    return result


def declined(db, case_id, kind):
    """Submissions for this part that were not taken over; the current version is still expected."""
    return [dict(r) for r in db.execute('''SELECT id,original_filename,created_at,review_note FROM word_pdf_imports
        WHERE case_id=? AND json_extract(NULLIF(reviewed_json,''),'$._intake_decision.action')='expect_current'
          AND COALESCE(json_extract(NULLIF(reviewed_json,''),'$.data.document_kind'),'') IN (?,'')
        ORDER BY id''', (case_id, kind))]


def present(db, case_ids):
    """The parts ``(case_id, kind)`` among ``case_ids`` that have something to show: a version or a declined submission."""
    ids = sorted({value for value in case_ids if value})
    if not ids:
        return set()
    marks = ','.join('?' for _ in ids)
    found = set()
    for row in db.execute(f'SELECT DISTINCT case_id,document_kind FROM official_documents WHERE case_id IN ({marks})', ids):
        found.update((row['case_id'], kind) for kind in (('review', 'outlook') if row['document_kind'] == 'no_md' else (row['document_kind'],)))
    for row in db.execute(f"""SELECT DISTINCT case_id,COALESCE(json_extract(NULLIF(reviewed_json,''),'$.data.document_kind'),'') AS kind
            FROM word_pdf_imports WHERE case_id IN ({marks})
              AND json_extract(NULLIF(reviewed_json,''),'$._intake_decision.action')='expect_current'""", ids):
        found.update((row['case_id'], kind) for kind in ((row['kind'],) if row['kind'] else ('review', 'outlook')))
    return found
