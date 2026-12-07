"""Paged views of existing obligations, not a second task ledger."""
from .part_responsibilities import resolve
from .person_display import enrich
from datetime import date


def scope(*,q='',manager='',kind='',state='open',year=None,org_unit='',due='',cycle_id=None,**unused):
    where=["o.document_kind IN ('review','outlook')", "(o.required=1 OR o.status='waived')" if state in ('all','waived') else 'o.required=1'];params=[]
    if cycle_id:where.append('o.cycle_id=?');params.append(cycle_id)
    if q:where.append("o.first_name||' '||o.last_name||' '||o.employee_pn LIKE ?");params.append('%'+q+'%')
    if manager:where.append("o.manager_pn||' '||COALESCE(m.first_name,'')||' '||COALESCE(m.last_name,'') LIKE ?");params.append('%'+manager+'%')
    if kind:where.append('o.document_kind=?');params.append(kind)
    if org_unit:where.append('o.form_org_unit=?');params.append(org_unit)
    if year:
        where.append("COALESCE(substr(o.assigned_period_end,1,4),substr(o.legacy_period_end,1,4),CAST(CASE WHEN o.document_kind='outlook' THEN c.outlook_year ELSE c.review_year END AS TEXT))=?")
        params.append(str(year))
    if due=='overdue':
        where.append("o.due_date<>'' AND o.due_date<? AND o.status NOT IN ('complete','waived') AND o.active=1 AND o.event_status<>'cancelled'");params.append(date.today().isoformat())
    if state == 'word_only':
        from .word_returns import pending_sql
        where.append(pending_sql())
    elif state in ('received','complete','waived','scan_pending','rejected','open') and state!='open':
        where.append('o.status=?');params.append(state)
    elif state!='all':where.extend(["o.status NOT IN ('complete','waived')","o.event_status<>'cancelled'",'o.active=1'])
    base=''' FROM hr_resolved_obligations o LEFT JOIN employees m ON m.pn=o.manager_pn
        LEFT JOIN cycles c ON c.id=o.cycle_id WHERE '''+' AND '.join(where)
    return base,params


def selection_ids(connection, **filters):
    base,params=scope(**filters)
    return [r[0] for r in connection.execute('SELECT o.id'+base+' ORDER BY o.id',params)]


def listing(connection,*,q='',manager='',kind='',state='open',year=None,org_unit='',due='',perspective='people',page=1,page_size=25,cycle_id=None):
    base,params=scope(q=q,manager=manager,kind=kind,state=state,year=year,org_unit=org_unit,due=due,cycle_id=cycle_id)
    total=connection.execute('SELECT COUNT(*)'+base,params).fetchone()[0]
    page_size=page_size if page_size in (25,50,100) else 25
    pages=max(1,(total+page_size-1)//page_size);page=min(max(page or 1,1),pages)
    ordering=('manager_name,' if perspective=='managers' else '')+'o.last_name,o.first_name,o.employee_pn,o.assignment_number,o.id'
    rows=[dict(r) for r in connection.execute('''SELECT o.*,COALESCE(m.first_name||' '||m.last_name,'PN '||o.manager_pn) AS manager_name'''
        +base+' ORDER BY '+ordering+' LIMIT ? OFFSET ?',[*params,page_size,(page-1)*page_size])]
    for row in rows:
        row['part']=resolve(connection,row['case_id'],row['document_kind']) if row['case_id'] else None
        from .word_returns import decorate
        decorate(connection, row)
    enrich(connection, rows)
    return {'rows':rows,'total':total,'page':page,'pages':pages,'page_size':page_size}


def managers(connection,cycle_id):
    rows = [dict(r) for r in connection.execute('''WITH cases AS (
        SELECT manager_pn,case_id,COUNT(*) AS parts,
          SUM(status NOT IN ('complete','waived')) AS open_parts,SUM(status='received') AS received
        FROM hr_resolved_obligations WHERE cycle_id=? AND active=1 AND required=1
          AND document_kind IN ('review','outlook') AND event_status<>'cancelled' GROUP BY manager_pn,case_id
    ), summary AS (
        SELECT manager_pn,COUNT(*) AS case_count,SUM(parts) AS part_count,SUM(open_parts=0) AS done_count,
          SUM(received>0 AND open_parts>0) AS progress_count FROM cases GROUP BY manager_pn
    ), scope AS (
        SELECT manager_pn FROM summary UNION SELECT manager_pn FROM package_events WHERE cycle_id=?
        UNION SELECT manager_pn FROM word_dispatch_packages WHERE cycle_id=?
        UNION SELECT manager_pn FROM official_documents WHERE cycle_id=?
    ) SELECT s.manager_pn,COALESCE(m.first_name||' '||m.last_name,'PN '||s.manager_pn) AS manager_name,
      m.email AS manager_email,COALESCE(c.case_count,0) AS case_count,COALESCE(c.part_count,0) AS part_count,
      COALESCE(c.done_count,0) AS done_count,COALESCE(c.progress_count,0) AS progress_count,
      (SELECT MAX(created_at) FROM package_events WHERE cycle_id=? AND manager_pn=s.manager_pn AND direction='versand') AS sent_at,
      (SELECT MAX(received_at) FROM official_documents WHERE cycle_id=? AND manager_pn=s.manager_pn) AS returned_at,
      (SELECT COUNT(*) FROM official_documents WHERE cycle_id=? AND manager_pn=s.manager_pn AND is_current=1 AND variant='digital' AND signature_checked=0) AS signature_check_count,
      (SELECT COUNT(*) FROM official_documents WHERE cycle_id=? AND manager_pn=s.manager_pn AND is_current=1 AND handoff_status='waiting_scan') AS scan_pending_count
    FROM scope s LEFT JOIN summary c ON c.manager_pn=s.manager_pn LEFT JOIN employees m ON m.pn=s.manager_pn
    ORDER BY manager_name,s.manager_pn''',(cycle_id,)*8)]
    from .return_review import available
    if available(connection):
        counts={r['manager_pn']:r for r in connection.execute('''SELECT manager_pn,
            SUM(required AND NOT signature_ready AND signature_status='pending') AS signature_check_count,
            SUM(required AND NOT signature_ready AND signature_status IN ('missing_scan','missing','requested')) AS scan_pending_count
            FROM hr_return_status WHERE cycle_id=? AND is_current=1 GROUP BY manager_pn''',(cycle_id,))}
        for row in rows:
            counts_for_manager=counts.get(row['manager_pn'])
            for key in ('signature_check_count','scan_pending_count'):
                row[key]=counts_for_manager[key] if counts_for_manager else 0
    return rows
