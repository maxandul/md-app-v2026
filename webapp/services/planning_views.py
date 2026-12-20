"""Read-only planning context over existing imports, conversations and dispatches."""
import json


def named_snapshots(db,rows):
    """Names in a preview reflect that export; never write manager assignments."""
    if not rows:return rows
    names={str(r['pn']):(r['first_name']+' '+r['last_name']).strip() for r in db.execute('SELECT pn,first_name,last_name FROM employees')}
    batch_ids=sorted({r['batch_id'] for r in rows})
    placeholders=','.join('?' for _ in batch_ids)
    exported={}
    for r in db.execute('SELECT batch_id,person_number,first_name,last_name FROM hr_sap_changes WHERE batch_id IN ('+placeholders+')',batch_ids):
        exported[(r['batch_id'],r['person_number'])]=(r['first_name']+' '+r['last_name']).strip()
    for row in rows:
        for key in ('before','after'):
            value=row.get(key)
            if value is None:value=json.loads(row[key+'_json']);row[key]=value
            for e in value.get('employments',[]):
                e['manager_names']=[(exported.get((row['batch_id'],pn)) if key=='after' else None) or names.get(pn) or 'Name nicht hinterlegt (Personalnummer '+pn+')' for pn in e.get('managers',[])]
    return rows


def cycle_progress(db,cycle_id,facts=None):
    """Parts of a cycle; ``facts`` (``hr_views.task_facts``): also where the open ones stand (``open_breakdown``)."""
    counts=dict(db.execute('''SELECT COUNT(*) AS parts,
        COALESCE(SUM(required=1 AND status NOT IN ('complete','waived')),0) AS open_parts
        FROM hr_resolved_obligations WHERE cycle_id=? AND active=1 AND event_status<>'cancelled' AND required=1''',(cycle_id,)).fetchone())
    if facts is not None:counts.update(open_breakdown(db,cycle_id,facts))
    counts['cases']=db.execute('SELECT COUNT(*) FROM dialog_cases WHERE cycle_id=? AND active=1',(cycle_id,)).fetchone()[0]
    counts['prepared']=db.execute('''SELECT COUNT(*) FROM word_dispatch_packages p WHERE cycle_id=? AND discarded_at=''
        AND id=(SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id AND x.manager_pn=p.manager_pn AND x.discarded_at='')''',(cycle_id,)).fetchone()[0]
    counts['sent_managers']=db.execute("SELECT COUNT(DISTINCT p.manager_pn) FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id WHERE p.cycle_id=? AND d.status='sent_confirmed'",(cycle_id,)).fetchone()[0]
    return counts


def open_breakdown(db,cycle_id,facts):
    """The open parts of a cycle by where they stand; the three numbers add up to ``open_parts``.

    ``sent``: reached the manager responsible today and not returned (the line «noch nicht
    zurück» of «Heute», same conditions); ``not_sent``: not returned and not reached that
    manager yet (the page «Versand»); ``received``: returned, but not settled yet (for
    example the scan is missing); ``other_open``: none of these (no case, another kind),
    so that the sum always adds up.
    """
    from . import hr_views
    hr_views.delivered_function(db,facts)
    waiting=hr_views.PART_NOT_RETURNED
    delivered=hr_views.part_delivered(db)
    row=dict(db.execute(f'''SELECT COUNT(*) AS open_parts,
        COALESCE(SUM(({waiting}) AND {delivered}),0) AS sent,
        COALESCE(SUM(({waiting}) AND NOT {delivered}),0) AS not_sent,
        COALESCE(SUM(o.case_id IS NOT NULL AND o.document_kind IN ('review','outlook') AND NOT ({waiting})),0) AS received
        FROM hr_resolved_obligations o WHERE o.cycle_id=? AND {hr_views.OPEN_PART}''',(cycle_id,)).fetchone())
    row['other_open']=row.pop('open_parts')-row['sent']-row['not_sent']-row['received']
    return row
