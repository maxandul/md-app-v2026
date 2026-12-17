"""Whether a conversation part reached the manager responsible for it today.

One rule for the dispatch stages, the batch reminders and the SAP overview.
A part moved to another manager after its dispatch (``part_responsibilities``)
was never received by the new manager: an output for the earlier manager
no longer covers it, so the dispatch stage offers it again and nobody is
reminded of it before. A return, or an Outlook step still open for the part
(whoever it goes to), keeps it covered as before; the responsibility of such
a part cannot be changed anyway (``part_changes.plan``).

``outputs`` reads the outputs holding the parts; ``covering`` (is the part
reserved or delivered?), ``delivered`` (did the responsible manager receive
it?) and ``sent_elsewhere`` (was it sent, but not to the responsible
manager?) decide on them and read nothing. Only a delivered part is reminded:
a part never sent to the manager responsible today belongs to the dispatch.
"""
from __future__ import annotations

import json

RETURNED = ('received', 'complete', 'scan_pending', 'review')
OUTLOOK_OPEN = ('processing', 'draft_created', 'failed')
SENT = 'sent_confirmed'
CANCELLED = 'cancelled'


def part_kind(kind: str) -> str:
    """The part a document kind belongs to: a probation review is the review."""
    return 'review' if kind == 'probation' else kind


def outputs(db, *, cycle_id=None, case_ids=None) -> dict:
    """``(case id, part kind)`` -> the outputs holding the part, oldest first.

    Each output is ``{package_id or correction_id, status, manager_pn}``.
    Regular packages count while Outlook holds them or once sent, and the
    latest prepared package per manager and stage; discarded and cancelled
    ones never. Individual outputs (corrections) count unless cancelled.
    """
    wanted = set(case_ids) if case_ids is not None else None
    result: dict = {}

    def add(row, key, value):
        for doc in json.loads(row['manifest_json'])['documents']:
            if wanted is None or doc['case_id'] in wanted:
                result.setdefault((doc['case_id'], part_kind(doc['kind'])), []).append(
                    {key: value, 'status': row['status'], 'manager_pn': row['manager_pn']})

    for row in db.execute('''SELECT p.id,p.manager_pn,p.manifest_json,COALESCE(d.status,'prepared') AS status
            FROM word_dispatch_packages p LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
            WHERE (? IS NULL OR p.cycle_id=?) AND p.discarded_at='' AND COALESCE(d.status,'')<>'cancelled'
            AND (d.status IN ('processing','draft_created','failed','sent_confirmed') OR p.id=(
                SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id AND x.manager_pn=p.manager_pn
                AND x.discarded_at='' AND COALESCE(json_extract(x.manifest_json,'$.stage_key'),'')=COALESCE(json_extract(p.manifest_json,'$.stage_key'),'')))
            ORDER BY p.id''', (cycle_id, cycle_id)):
        add(row, 'package_id', row['id'])
    for row in db.execute('''SELECT p.id,p.manifest_json,p.status,json_extract(p.manifest_json,'$.manager_pn') AS manager_pn
            FROM word_person_corrections p JOIN dialog_cases c ON c.case_id=p.case_id
            WHERE (? IS NULL OR c.cycle_id=?) AND p.status<>'cancelled' ORDER BY p.id''', (cycle_id, cycle_id)):
        add(row, 'correction_id', row['id'])
    return result


def covering(held, manager_pn, obligation_status):
    """The output that covers the part for ``manager_pn``; ``{'status': 'received'}`` for a bare return; else None.

    ``held``: the outputs of the part, oldest first, each with ``status`` and
    ``manager_pn``. A return covers the part; so does an open Outlook step and
    any output for the responsible manager. An output only for another manager
    (prepared or sent) does not: the responsible manager never received it.
    """
    live = [o for o in held if o['status'] != CANCELLED]
    if obligation_status in RETURNED:
        return live[-1] if live else {'status': 'received'}
    holding = [o for o in live if o['status'] in OUTLOOK_OPEN or o['manager_pn'] == manager_pn]
    return holding[-1] if holding else None


def delivered(held, manager_pn, obligation_status) -> bool:
    """The responsible manager received the part: it came back, or an output was confirmed sent to them.

    Any output counts (regular package, run, individual correction, repeated
    delivery, probation request), but only once confirmed as sent: an output
    merely prepared, a draft or a mail still open in Outlook has not reached
    the manager, and neither has one sent to an earlier manager.
    """
    if obligation_status in RETURNED:
        return True
    return any(o['status'] == SENT and o['manager_pn'] == manager_pn for o in held)


def sent_elsewhere(held, manager_pn, obligation_status) -> bool:
    """Sent to another manager, not yet to the responsible one, and not returned (``delivered`` is False)."""
    return not delivered(held, manager_pn, obligation_status) and any(o['status'] == SENT for o in held)
