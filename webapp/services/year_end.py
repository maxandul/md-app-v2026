"""A case view that keeps each conversation part and its own OE visible."""
import json
from . import part_responsibilities as parts,word_returns


def listing(db,cycle_id,*,org_unit='',state='all',q='',page=1,page_size=25):
    cycle=db.execute('SELECT * FROM cycles WHERE id=?',(cycle_id,)).fetchone()
    if not cycle:raise ValueError('Durchlauf nicht gefunden.')
    if state not in ('all','waiver','open','received'):raise ValueError('Unbekannter Rücklaufstand.')
    result=[];units=set();counts=dict(expected=0,received=0,open=0,waived=0,scan=0)
    for case in db.execute('''SELECT c.*,e.first_name,e.last_name FROM dialog_cases c
        JOIN employees e ON e.pn=c.employee_pn WHERE c.cycle_id=? AND c.active=1 ORDER BY e.last_name,e.first_name,c.case_id''',(cycle_id,)):
        values=[]
        for raw in db.execute('''SELECT o.*,de.status AS event_status FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
                WHERE de.legacy_case_id=? AND o.document_kind IN ('review','outlook') ORDER BY o.id''',(case['case_id'],)):
            if raw['event_status']=='cancelled':continue
            try:p=parts.resolve(db,case['case_id'],raw['document_kind']);p['period_error']=''
            except ValueError as exc:
                r=db.execute('SELECT * FROM hr_resolved_obligations WHERE id=?',(raw['id'],)).fetchone()
                p={**dict(r),'kind':raw['document_kind'],'required':bool(raw['required']),'obligation_id':raw['id'],'period_start':'','period_end':'','manager_name':'Zuordnung prüfen','period_error':str(exc),'recipient_email':''}
            docs=[dict(r) for r in db.execute('''SELECT id,document_kind,variant,data_block_json FROM official_documents
                WHERE case_id=? AND is_current=1 AND document_kind IN (?, 'no_md') ORDER BY id''',(case['case_id'],p['kind']))]
            waiver=any(d['document_kind']=='no_md' or json.loads(d['data_block_json'] or '{}').get('conducted')=='nein' for d in docs)
            # A no_md record belongs to the original review, never the accompanying outlook.
            if p['kind']!='review':waiver=any(d['document_kind']=='outlook' and json.loads(d['data_block_json'] or '{}').get('conducted')=='nein' for d in docs)
            received=bool(docs and any(d['document_kind']==p['kind'] for d in docs)) and not waiver
            scan=db.execute('SELECT COUNT(*) FROM hr_return_status r JOIN official_documents d ON d.id=r.document_id WHERE d.case_id=? AND d.document_kind=? AND r.is_current=1 AND r.required=1 AND NOT r.signature_ready',(case['case_id'],p['kind'])).fetchone()[0]
            p.update(waiver=waiver,pdf_received=received,scan_pending=bool(scan),documents=docs,
                matched=not org_unit or p['form_org_unit']==org_unit,last_reminded_at=db.execute('''SELECT MAX(r.updated_at) FROM reminders r
                    JOIN reminder_obligations ro ON ro.reminder_id=r.id WHERE ro.obligation_id=? AND r.status='sent_confirmed' ''',(raw['id'],)).fetchone()[0] or '')
            word={'id':raw['id']};word_returns.decorate(db,word);p.update(word_only=word.get('word_only',False))
            units.add(p['form_org_unit']);values.append(p)
        if not values:continue
        if org_unit and not any(p['matched'] for p in values):continue
        if q.casefold() not in (case['first_name']+' '+case['last_name']+' '+' '.join(p['manager_name'] for p in values)).casefold():continue
        if state=='waiver' and not any(p['waiver'] for p in values):continue
        if state=='open' and not any(p['required'] and not p['pdf_received'] and not p['waiver'] for p in values):continue
        if state=='received' and not any(p['pdf_received'] for p in values):continue
        for p in values:
            if not p['matched']:continue
            if p['waiver']:counts['waived']+=1
            elif p['required']:
                counts['expected']+=1;counts['received' if p['pdf_received'] else 'open']+=1
            counts['scan']+=int(p['scan_pending'])
        result.append(dict(case,parts=values))
    result.sort(key=lambda c:(next((p['form_org_unit'] for p in c['parts'] if p['matched']),''),c['last_name'],c['first_name'],c['case_id']))
    page_size=page_size if page_size in (25,50,100) else 25
    open_ids=[p['obligation_id'] for c in result for p in c['parts'] if p['matched'] and p['required'] and not p['pdf_received'] and not p['waiver']]
    total=len(result);pages=max(1,(total+page_size-1)//page_size);page=min(max(page,1),pages)
    return dict(cycle=dict(cycle),rows=result[(page-1)*page_size:page*page_size],total=total,pages=pages,page=page,page_size=page_size,counts=counts,open_ids=open_ids,units=sorted(u for u in units if u))
