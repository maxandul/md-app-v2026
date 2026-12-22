"""Paged intake views, with recognition kept separate from confirmed assignment."""
from datetime import date

from ..formatting import date_label  # noqa: F401  (kept for existing callers)
from . import hr_workflow, hr_views, person_display, return_review


PDF_STATES = {'pending':'Prüfung offen','dismissed':'Zurückgestellt','not_md':'Kein MD-Dokument',
              'external':'Ans HR-Postfach übergeben',
              'imported':'Übernommen','historical':'Vorjahresziele','duplicate':'Dublette','all':'Alle'}


# Open PDF intakes: pending, not dismissed, not kept as goals of the year before.
OPEN_PDF = """SELECT w.id FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
    WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0
    AND NOT EXISTS(SELECT 1 FROM hr_goal_origins o WHERE o.pdf_import_id=w.id)"""


def counts(db, intakes=False):
    """What the tabs of the intake page count: only what HR does in the app, and apart what waits.

    ``pdf``: open PDF intakes but those asked for again (they wait for the manager,
    ``pdf_requested``), from the groups of the list (``hr_views.intake_groups``; pass
    them when already read). ``returns``: returns HR has to settle; ``returns_waiting``:
    those that only lack the scan (``hr_views.RETURN_WAITING``). ``mail``: mail requests to work on.
    """
    from .return_overview import REQUESTED
    from .word_returns import available as word_available
    if intakes is False:
        intakes = hr_views.intake_groups(db)
    pending = [row[0] for row in db.execute(OPEN_PDF)]
    groups = intakes['groups'] if intakes else {}
    requested = sum(1 for import_id in pending if groups.get(import_id) == REQUESTED)
    return dict(words=db.execute('SELECT COUNT(*) FROM hr_word_returns WHERE obligation_id IS NULL').fetchone()[0] if word_available(db) else 0,
        pdf=len(pending) - requested, pdf_requested=requested,
        mail=db.execute("SELECT COUNT(*) FROM inbound_mail_messages WHERE (status='review_required' AND review_completed_at='') OR status IN ('failed','new','ready_to_move')").fetchone()[0],
        returns=db.execute('SELECT COUNT(*) FROM hr_return_status s WHERE s.is_current=1 AND NOT s.complete AND NOT '+hr_views.RETURN_WAITING).fetchone()[0],
        returns_waiting=db.execute('SELECT COUNT(*) FROM hr_return_status s WHERE s.is_current=1 AND NOT s.complete AND '+hr_views.RETURN_WAITING).fetchone()[0])


def last_read(db, schedule) -> str:
    """When the mailbox was last read: by hand (a pass of ``mail_scans``) or by the schedule, the later one."""
    from . import mail_scans
    stamps = [schedule.get('last_started') or '']
    if mail_scans.available(db):
        stamps.append(db.execute('SELECT COALESCE(MAX(started_at),\'\') FROM hr_mail_scans').fetchone()[0])
    # Both are local ISO moments of this PC, as the page «Postfach» compares them.
    return max(stamps)


def read_hint(stamp: str, *, automatic: bool, today=None) -> str:
    """The tab «Postfach» without a request to work on: when it was read, never a number of mails.

    The app cannot know unread mails before it reads the mailbox, so it never claims «0 offen».
    """
    from ..formatting import datum, zeitpunkt
    prefix = 'Automatik · ' if automatic else ''
    if not stamp:
        return prefix + 'noch nie gelesen'
    day, _, time = zeitpunkt(stamp).partition(' ')
    return prefix + 'gelesen ' + (time if time and day == datum(today or date.today()) else day)


READ_FAILED_HINT = 'Lesen fehlgeschlagen'


def tabs(db, counts_value: dict, schedule: dict, today=None) -> list:
    """(key, label, hint) of the three tabs. A number stands only for what HR does in the app."""
    def plural(number, one, many):
        return f"{number} {one if number == 1 else many}"
    if counts_value['pdf']:
        documents = f"{counts_value['pdf']} offen"
    elif counts_value['pdf_requested']:
        documents = f"{counts_value['pdf_requested']} nachgefordert"
    else:
        documents = 'nichts offen'
    if counts_value['returns']:
        returns_hint = f"{counts_value['returns']} offen"
    elif counts_value['returns_waiting']:
        returns_hint = plural(counts_value['returns_waiting'], 'wartet auf Scan', 'warten auf Scan')
    else:
        returns_hint = 'nichts offen'
    if counts_value['mail']:
        mail = plural(counts_value['mail'], 'Anliegen offen', 'Anliegen offen')
    elif schedule.get('read_failed'):
        mail = ''
    else:
        mail = read_hint(last_read(db, schedule), automatic=bool(schedule.get('enabled')), today=today)
    if schedule.get('read_failed'):
        # Seen from every tab; the block «Postfach» says what to do.
        mail = ' · '.join(filter(None, (mail, READ_FAILED_HINT)))
    return [('documents', 'Dokumente prüfen', documents), ('returns', 'Nachweise & Ablage', returns_hint),
            ('mail', 'Postfach', mail)]


def documents(db, **filters):
    value=hr_workflow.pdf_queue(db,**filters)
    value['word_pdf_queue']=[dict(r) for r in value['word_pdf_queue']]
    person_display.enrich(db,value['word_pdf_queue'])
    for row in value['word_pdf_queue']:
        from .mail_forwards import external
        row['external'] = external(db, row['id'])
        source=db.execute('SELECT source_id FROM hr_goal_origins WHERE pdf_import_id=?',(row['id'],)).fetchone()
        row['goal_source_id']=source['source_id'] if source else None
        row['registered']=bool(row['official_document_id'] and db.execute('SELECT 1 FROM hr_return_reviews WHERE document_id=?',(row['official_document_id'],)).fetchone())
        row['label']='Kein MD-Dokument' if row['classification']=='not_md' else 'Zurückgestellt' if row['dismissed'] else PDF_STATES.get(row['status'],row['status'])
        if row['external']:
            row['label'] = 'Ans HR-Postfach übergeben – Bearbeitung in der App abgeschlossen'
    return value


def returns(db, *, q='',state='open',page=1,person='',newest=False):
    """Current returns; ``person``: exactly this personnel number; ``newest``: latest first."""
    where=['s.is_current=1'];params=[]
    if state=='open':where.append('NOT s.complete AND NOT '+hr_views.RETURN_WAITING)
    elif state=='waiting':where.append('NOT s.complete AND '+hr_views.RETURN_WAITING)
    elif state=='done':where.append('s.complete')
    elif state!='all':raise ValueError('Unbekannter Rücklaufstand.')
    if q:
        where.append("p.first_name||' '||p.last_name||' '||d.original_filename||' '||d.employee_pn LIKE ?")
        params.append('%'+q+'%')
    if person:where.append('d.employee_pn=?');params.append(person)
    sql='''SELECT d.id,p.first_name,p.last_name,d.employee_pn,d.original_filename,d.document_kind,
        c.employment_assignment,s.manager_pn,o.form_org_unit AS org_unit,d.received_at,s.complete,
        s.external_open,s.handoff_unclear,s.due_file,s.scan_missing
        FROM hr_return_status s JOIN official_documents d ON d.id=s.document_id
        JOIN persons p ON p.person_number=d.employee_pn JOIN dialog_cases c ON c.case_id=d.case_id
        LEFT JOIN hr_resolved_obligations o ON o.id=d.document_obligation_id WHERE '''+' AND '.join(where)
    value=hr_views.page(db,sql,params,number=page,order='d.received_at DESC,d.id DESC' if newest else 's.complete,d.received_at,d.id')
    person_display.enrich(db,value['rows'])
    for row in value['rows']:
        # The state columns of ``hr_return_status`` are what ``return_review.view`` reads them from.
        row['next_action']=return_review.next_action(row)
    return value


def employment_choices(db, *, q='',person_number='',employment_id=None):
    where=[];params=[]
    if employment_id is not None:where.append('a.id=?');params.append(employment_id)
    elif person_number:where.append('a.person_number=?');params.append(person_number)
    else:
        where.append("p.first_name||' '||p.last_name||' '||a.person_number LIKE ?")
        params.append('%'+q.strip()+'%')
    rows=[dict(r) for r in db.execute('''SELECT a.id,a.person_number,a.assignment_number,a.org_unit,a.position,
        a.active,p.first_name,p.last_name FROM employment_assignments a JOIN persons p ON p.person_number=a.person_number
        WHERE '''+' AND '.join(where)+' ORDER BY p.last_name,p.first_name,a.org_unit,a.assignment_number LIMIT 25',params)]
    person_display.enrich(db,rows)
    for row in rows:
        managers=list(dict.fromkeys(c['manager_name'] for c in row['current_contexts'] if c['manager_person_number']))
        row['label']=' · '.join(filter(None,[row['first_name']+' '+row['last_name'],row['org_unit'],row['position'],
            'Direkt vorgesetzt: '+', '.join(managers) if managers else 'Aktuelle Führungskraft offen',
            '' if row['active'] else 'Historische Anstellung','Anstellung '+row['assignment_number']]))
    return rows
