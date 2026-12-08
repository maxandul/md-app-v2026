"""Gefilterte operative und anonymisierte MD-Auswertungen."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections import Counter
from datetime import date
from typing import Any

from .dialog_events import EVENT_TYPE_LABELS


def _rating(value: Any) -> str:
    match = re.match(r"^\s*([A-E])\b", str(value or ""), re.IGNORECASE)
    return match.group(1).upper() if match else ""


def _names(items: Any) -> set[str]:
    if not isinstance(items, list):
        return set()
    return {
        str(item.get("competency", "")).strip()
        for item in items if isinstance(item, dict) and item.get("competency")
    }


def _pipe_names(value: Any) -> set[str]:
    return {part.strip() for part in str(value or "").split("|") if part.strip()}


def analysis_options(connection: sqlite3.Connection) -> dict[str, Any]:
    overrides = " UNION SELECT form_org_unit AS org_unit FROM hr_part_responsibilities WHERE form_org_unit<>''" if connection.execute("SELECT 1 FROM sqlite_master WHERE name='hr_part_responsibilities'").fetchone() else ''
    return {
        "cycles": connection.execute(
            "SELECT id, review_year, outlook_year FROM cycles ORDER BY review_year DESC"
        ).fetchall(),
        "org_units": [
            row["org_unit"] for row in connection.execute(
                f"""
                SELECT DISTINCT org_unit FROM employment_assignments
                WHERE org_unit <> '' UNION SELECT org_unit FROM dialog_form_org_units WHERE org_unit<>'' {overrides} ORDER BY org_unit
                """
            ).fetchall()
        ],
        "event_types": EVENT_TYPE_LABELS,
    }


def _summary(values, missing, minimum):
    known = [v for v in values if v is not None]
    hidden = 0 < len(known) < minimum
    return dict(count=len(known),missing=missing+len(values)-len(known),suppressed=hidden,
                mean=round(sum(known)/len(known),2) if known and not hidden else None,
                minimum=min(known) if known and not hidden else None,
                maximum=max(known) if known and not hidden else None)


def analytics_data(connection, *, cycle_id=None, org_unit='', event_type='', minimum_group_size=5):
    from .analytics_facts import facts
    all_facts = facts(connection,cycle_id=cycle_id,event_type=event_type)
    selected = [f for f in all_facts if not org_unit or f['org_unit']==org_unit]
    timings=[];form_fields=[];rating_cases={};timing_missing=Counter();returns={}
    competency_people={'review':{},'outlook':{}}
    person_values={key:{} for key in ('performance_goals','development_goals','review_competencies','development_competencies')}
    words={key:[] for key in ('performance_goals','development_goals','assessments')}
    words_missing=Counter();word_people={k:set() for k in words};answer_people=set();rating_people=set();rating_missing=0;answers=Counter();waived_cases=set();waived_parts=Counter()
    obligations_seen=set();pairs={};followups=[]
    contacts={(r['case_id'],r['topic']):dict(r) for r in connection.execute('SELECT * FROM hr_followups')}
    for fact in selected:
        e=fact['event'];kind=fact['kind'];section=fact['section'];block=fact['block'];doc=fact['document']
        case=e['legacy_case_id'] or 'event-'+str(e['id']);pn=e['employee_pn'];unit=fact['org_unit']
        regular=e['event_type'] not in ('probation_review','probation_outlook')
        label='Rückblick' if kind=='review' else 'Ausblick'
        item=dict(cycle_id=e['cycle_id'],employee_name=(e['first_name']+' '+e['last_name']).strip(),org_unit=unit,
            case_id=e['legacy_case_id'],cycle=f"{e['review_year']}/{e['outlook_year']}",employee_pn=pn,
            assignment_number=e['assignment_number'],dialog_part=label,dialog_date=fact['dialog_date'],
            date_origin=fact['date_origin'],period_start=block.get('period_start',''),period_end=block.get('period_end',''))
        obligation=fact['obligation']
        if obligation and obligation['id'] not in obligations_seen:
            obligations_seen.add(obligation['id'])
            group=returns.setdefault(unit,dict(org_unit=unit or 'Ohne Organisationseinheit',expected=0,received=0,
                missing=0,review=0,scan=0,complete=0,waived=0))
            if fact['waiver']:
                group['waived']+=1;waived_cases.add(case);waived_parts[kind]+=1
            elif obligation['required'] and obligation['status']!='waived':
                group['expected']+=1
                received=bool(doc) or obligation['status'] in ('received','scan_pending','complete')
                group['received']+=int(received);group['missing']+=int(not received)
                if fact['signature_pending']:group['scan']+=1
                if obligation['status']=='complete':group['complete']+=1
                elif received:group['review']+=1
        if fact['observed'] and not fact['waiver']:
            if fact['dialog_date']:
                parsed=date.fromisoformat(fact['dialog_date']);iso=parsed.isocalendar()
                timings.append(dict(item,event_type=EVENT_TYPE_LABELS.get(e['event_type'],e['event_type']),
                    calendar_week=f"{iso.year}-KW{iso.week:02d}",month=parsed.strftime('%Y-%m')))
            else:timing_missing[kind]+=1
        if doc and block.get('source')=='word_pdf':
            answer=lambda key:{'ja':'Ja','nein':'Nein'}.get(block.get(key),'Offen')
            row=dict(item,conducted=answer('conducted'),
                higher_manager_requested=answer('higher_manager_requested') if kind=='review' else '–',
                sap_current=answer('sap_current') if kind=='review' else '–',
                sap_clarification='Klärung erforderlich' if block.get('sap_current')=='nein' else '',
                career_requested=answer('career_requested') if kind=='outlook' else '–',
                performance_goal_count=len(section['performance_goals']) if kind=='outlook' and isinstance(section.get('performance_goals'),list) and 'performance_goals' not in section.get('unavailable_content',[]) and not fact['waiver'] else '',
                review_competencies=block.get('review_competencies','') if kind=='review' else '',
                development_competencies=block.get('development_competencies','') if kind=='outlook' else '',
                character_counts=section.get('character_counts',{}),assessment_character_counts=section.get('assessment_character_counts',{}),
                word_counts=fact['metrics'].get('word_counts',{}),assessment_word_counts=fact['metrics'].get('assessment_word_counts',{}))
            form_fields.append(row)
            for topic,field,value,title in (('career','career_requested','Ja','Laufbahnentwicklung'),('higher_manager','higher_manager_requested','Ja','Gespräch nächsthöhere Führungskraft'),('permissions','sap_current','Nein','Bewilligungen klären')):
                if row[field]==value:
                    state=contacts.get((case,topic),{})
                    followups.append(dict(row,topic=topic,topic_label=title,contact_status=state.get('status','offen'),contact_note=state.get('note',''),contact_updated=state.get('updated_at','')))
        if not regular or fact['waiver'] or not fact['observed']:continue
        if kind=='review':
            rating=_rating(e['overall_rating_code'] or section.get('overall_rating') or block.get('rating'))
            if rating:rating_cases[case]=rating;rating_people.add(pn)
            else:rating_missing+=1
            answer=block.get('higher_manager_requested',section.get('higher_manager_requested',''))
            answers[answer if answer in ('ja','nein') else 'unknown']+=1
            if answer in ('ja','nein'):answer_people.add(pn)
        # Count a competency once per person in the selected OE and time range.
        source='competencies' if kind=='review' else 'development_goals'
        known=isinstance(section.get(source),list) or ('review_competencies' if kind=='review' else 'development_competencies') in block
        unavailable = set(section.get('unavailable_content', block.get('unavailable_content', [])))
        if ('assessments' if kind=='review' else 'development_goals') in unavailable:
            known=False;names=set()
        else:
            names=_names(section.get(source)) | _pipe_names(block.get('review_competencies' if kind=='review' else 'development_competencies'))
        if known or names:competency_people[kind].setdefault(pn,set()).update(names)
        stats_keys=('review_competencies',) if kind=='review' else ('performance_goals','development_goals','development_competencies')
        for key in stats_keys:
            values=person_values[key]
            key_known=known if 'competencies' in key else isinstance(section.get(key),list) and key not in unavailable
            if not key_known:values[pn]=None
            elif values.get(pn,'new') is not None:
                if 'competencies' in key:values.setdefault(pn,set()).update(names)
                else:values[pn]=values.get(pn,0)+len(section[key])
        groups=('assessments',) if kind=='review' else ('performance_goals','development_goals')
        for key in groups:
            counts=fact['metrics'].get('assessment_word_counts' if key=='assessments' else key+'_word_counts')
            if counts is None:words_missing[key]+=1
            else:
                values=list(counts.values()) if isinstance(counts,dict) else counts
                words[key].extend(values)
                if any(v is not None for v in values):word_people[key].add(pn)
    # Pairs are assigned to the review OE, even when their outlook belongs elsewhere.
    for f in all_facts:
        if f['event']['event_type'] in ('probation_review','probation_outlook') or f['waiver']:continue
        pairs.setdefault(f['event']['id'],{})[f['kind']]=f
    pair_rows=[p for p in pairs.values() if 'review' in p and 'outlook' in p and (not org_unit or p['review']['org_unit']==org_unit)]
    eligible_pairs=[p for p in pair_rows if p['review']['dialog_date'] and p['outlook']['dialog_date']]
    pair_count=sum(p['review']['dialog_date']==p['outlook']['dialog_date'] for p in eligible_pairs)
    pair_hidden=bool(eligible_pairs) and len({p['review']['event']['employee_pn'] for p in eligible_pairs})<minimum_group_size
    valid_answers=answers['ja']+answers['nein'];answer_hidden=bool(valid_answers) and len(answer_people)<minimum_group_size
    requested=dict(yes=None if answer_hidden else answers['ja'],no=None if answer_hidden else answers['nein'],
        valid=valid_answers,missing=answers['unknown'],suppressed=answer_hidden,
        percent=round(answers['ja']*100/valid_answers,1) if valid_answers and not answer_hidden else None)
    group_size=len(rating_cases);ratings_suppressed=bool(group_size) and len(rating_people)<minimum_group_size
    rating_counts=Counter(rating_cases.values())
    ratings=[dict(rating=r,count=None if ratings_suppressed else rating_counts[r],
        percent=round(rating_counts[r]*100/group_size,1) if group_size and not ratings_suppressed else None) for r in 'ABCDE']
    for kind,key in (('review','review_competencies'),('outlook','development_competencies')):
        for pn,value in person_values[key].items():
            if value is None:competency_people[kind].pop(pn,None)
    competencies=[];denominators={};hidden_kinds={}
    for kind,people in competency_people.items():
        size=len(people);usage='Im Rückblick thematisiert' if kind=='review' else 'Als Entwicklungsziel vereinbart'
        denominators[usage]=size;hidden_kinds[usage]=0<size<minimum_group_size
        if hidden_kinds[usage]:continue
        counts=Counter(name for names in people.values() for name in names)
        competencies.extend(dict(competency=name,usage=usage,count=count,percent=round(count*100/size,1),denominator=size)
            for name,count in sorted(counts.items(),key=lambda v:(-v[1],v[0])))
    competency_size=len(set(competency_people['review'])|set(competency_people['outlook']))
    timing_counts=Counter((t['month'],t['dialog_part']) for t in timings)
    timing_months=[dict(month=m,review_count=timing_counts[(m,'Rückblick')],outlook_count=timing_counts[(m,'Ausblick')],
        total=timing_counts[(m,'Rückblick')]+timing_counts[(m,'Ausblick')]) for m in sorted({t['month'] for t in timings})]
    stats={key:_summary([len(v) if isinstance(v,set) else v for v in values.values()],0,minimum_group_size) for key,values in person_values.items()}
    word_stats={key:_summary(values,words_missing[key],1) for key,values in words.items()}
    for key,stat in word_stats.items():
        stat['people']=len(word_people[key])
        stat['suppressed']=bool(stat['count']) and stat['people']<minimum_group_size
        if stat['suppressed']:stat.update(mean=None,minimum=None,maximum=None)
    selected_cycle=connection.execute('SELECT review_year,outlook_year FROM cycles WHERE id=?',(cycle_id,)).fetchone() if cycle_id else None
    selection={'cycle':f"{selected_cycle['review_year']}/{selected_cycle['outlook_year']}" if selected_cycle else 'Alle Durchläufe','org_unit':org_unit or 'Alle Formular-OEs','event_type':EVENT_TYPE_LABELS.get(event_type,'Alle Dialogarten')}
    totals={key:sum(g[key] for g in returns.values()) for key in ('expected','received','missing','waived','scan')}
    totals['percent']=round(totals['received']*100/totals['expected'],1) if totals['expected'] else None
    from .return_review import available
    from .hr_views import operational_counts
    part_status=operational_counts(connection,cycle_id=cycle_id,org_unit=org_unit,event_type=event_type) if available(connection) else []
    return dict(selection=selection,part_status=part_status,followups=followups,return_summary=list(returns.values()),return_totals=totals,
        waiver_summary=dict(cases=len(waived_cases),parts=sum(waived_parts.values()),by_kind=dict(waived_parts)),
        unassigned_pdf_count=connection.execute("SELECT COUNT(*) FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id WHERE w.status='pending' AND NULLIF(w.case_id,'') IS NULL AND COALESCE(s.dismissed,0)=0").fetchone()[0],
        career_requests=[r for r in form_fields if r['career_requested']=='Ja'],form_fields=form_fields,
        timings=timings,timing_months=timing_months,timing_max=max((r['total'] for r in timing_months),default=0),timing_missing=dict(timing_missing),
        ratings=ratings,rating_missing=rating_missing,rating_people=len(rating_people),rating_group_size=group_size,ratings_suppressed=ratings_suppressed,
        competencies=competencies,competency_group_size=competency_size,competencies_suppressed=any(hidden_kinds.values()),
        competency_denominators=denominators,competency_suppression=hidden_kinds,
        higher_manager_requested=requested,person_statistics=stats,word_statistics=word_stats,
        same_day=dict(equal=None if pair_hidden else pair_count,valid=len(eligible_pairs),missing=len(pair_rows)-len(eligible_pairs),suppressed=pair_hidden,
            percent=round(pair_count*100/len(eligible_pairs),1) if eligible_pairs and not pair_hidden else None),minimum_group_size=minimum_group_size)


def analytics_csv(report: str, data: dict[str, Any]) -> tuple[str, bytes]:
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    if report == 'summary':
        writer.writerow(['Kennzahl','Wert','Zähler / gültige Einträge','Nenner / fehlende Angaben','Bezugsregel'])
        r=data['higher_manager_requested']
        writer.writerow(['Gespräch nächsthöhere FK gewünscht','unterdrückt' if r['suppressed'] else r['percent'], 'unterdrückt' if r['suppressed'] else r['yes'],r['valid'],'Anteil Ja unter gültigen Ja/Nein; fehlend: '+str(r['missing'])])
        r=data['same_day']
        writer.writerow(['Rückblick und Ausblick am selben Tag','unterdrückt' if r['suppressed'] else r['percent'],'unterdrückt' if r['suppressed'] else r['equal'],r['valid'],'Paare mit zwei belegten Terminen; Rückblick-OE; fehlend: '+str(r['missing'])])
        for group,title in (('person_statistics','Anzahl pro Person'),('word_statistics','Wörter pro Eintrag')):
            for key,r in data[group].items():
                for stat in ('mean','minimum','maximum'):
                    writer.writerow([title+' / '+key+' / '+stat,'unterdrückt' if r['suppressed'] else r[stat],r['count'],r['missing'],'Gültige Grundlage; keine Zeichenzahl-Umrechnung'])
        name='MD_Kennzahlen.csv'
    elif report == 'followups':
        writer.writerow(['Durchlauf','Name','Personalnummer','Ans.','Organisationseinheit','Anliegen','Kontaktstatus','Notiz','Aktualisiert'])
        for row in data['followups']:
            writer.writerow([row[key] for key in ('cycle','employee_name','employee_pn','assignment_number','org_unit','topic_label','contact_status','contact_note','contact_updated')])
        name='MD_HR_Klaerungen.csv'
    elif report == 'career_requests':
        writer.writerow(['Durchlauf', 'Name', 'Personalnummer', 'Ans.', 'Organisationseinheit', 'Gesprächsdatum', 'Laufbahnentwicklung gewünscht'])
        for row in data['career_requests']:
            writer.writerow([row[key] for key in ('cycle', 'employee_name', 'employee_pn', 'assignment_number', 'org_unit', 'dialog_date', 'career_requested')])
        name = 'MD_Laufbahnwuensche.csv'
    elif report == 'form_fields':
        from .word_pdf import NARRATIVE_FIELDS
        from .legacy_forms import COMPETENCY_TAGS
        keys = ('cycle','employee_pn','assignment_number','dialog_part','period_start','period_end','dialog_date','conducted','higher_manager_requested','sap_current','sap_clarification','career_requested','performance_goal_count','review_competencies','development_competencies')
        writer.writerow(['Durchlauf','Personalnummer','Ans.','Gesprächsteil','Zeitraum von','Zeitraum bis','Gesprächsdatum','Durchgeführt','Gespräch nächsthöhere FK gewünscht','Bewilligungen aktuell','Klärungsbedarf','Laufbahnentwicklung gewünscht','Anzahl Leistungsziele','Aktuell eingeschätzte Kompetenzen','Entwicklungskompetenzen'] +
                        ['Wörter: '+label for label,_pattern in NARRATIVE_FIELDS.values()] +
                        ['Wörter Einschätzung: '+name for name in COMPETENCY_TAGS.values()])
        for row in data['form_fields']:
            writer.writerow([row[key] for key in keys] +
                            [row['word_counts'].get(key,'') for key in NARRATIVE_FIELDS] +
                            [row['assessment_word_counts'].get(name,'') for name in COMPETENCY_TAGS.values()])
        name = 'MD_Formularangaben.csv'
    elif report == "timings":
        headers = ["Durchlauf", "Organisationseinheit", "Dialogart", "Gesprächsteil", "Gesprächsdatum", "Kalenderwoche", "Monat", "Name", "Personalnummer", "Ans."]
        writer.writerow(headers)
        for row in data["timings"]:
            writer.writerow([row[key] for key in ("cycle", "org_unit", "event_type", "dialog_part", "dialog_date", "calendar_week", "month", "employee_name", "employee_pn", "assignment_number")])
        name = "MD_Gespraechszeitpunkte.csv"
    elif report == "ratings":
        writer.writerow(["Gesamtbeurteilung", "Anzahl", "Anteil Prozent", "Grundgesamtheit"])
        for row in data["ratings"]:
            writer.writerow([row["rating"], "unterdrückt" if row["count"] is None else row["count"], "" if row["percent"] is None else row["percent"], data["rating_group_size"] if not data["ratings_suppressed"] else "unterdrückt"])
        name = "MD_Gesamtbeurteilungen.csv"
    elif report == "competencies":
        writer.writerow(['Kompetenz','Verwendung','Anzahl Personen','Anteil Prozent','Gültige Personen'])
        if data["competencies_suppressed"]:
            writer.writerow(["Unterdrückt", f"Mindestgruppengrösse {data['minimum_group_size']} nicht erreicht", "", "", ""])
        for row in data["competencies"]:
            writer.writerow([row["competency"], row["usage"], row["count"], row["percent"], row['denominator']])
        name = "MD_Kompetenzen.csv"
    else:
        raise ValueError("Die gewählte Auswertung ist ungültig.")
    selected=data.get('selection',{})
    scoped=io.StringIO(newline='');scoped_writer=csv.writer(scoped,delimiter=';',lineterminator='\r\n')
    for index,row in enumerate(csv.reader(io.StringIO(output.getvalue()),delimiter=';')):
        scoped_writer.writerow(row+(['Durchlauf-Auswahl','Formular-OE-Auswahl','Dialogart-Auswahl'] if index==0 else [selected.get('cycle',''),selected.get('org_unit',''),selected.get('event_type','')]))
    return name, scoped.getvalue().encode('utf-8-sig')
