"""Word-Versand: Stand der Grundlagen, Mailtext und separat protokollierter S/MIME-Versand."""
from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime, date
from pathlib import Path
from .mail_attachments import individual_attachments, outlook_attachments, package_documents
from .outlook_lock import serialized_goal_delivery
from . import deadlines

from webapp.adapters.outlook import OutlookDraftAdapter
from .form_data import _secondary_employment_text
from .word_packages import prior_goals, preparation_templates


def _stamp():
    return datetime.now().astimezone().isoformat(timespec='microseconds')


def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_snapshot(connection, *, cycle_id, manager_pn, template_paths, selected_parts=None):
    cycle = connection.execute('SELECT review_year,outlook_year,sap_import_id FROM cycles WHERE id=?', (cycle_id,)).fetchone()
    manager = connection.execute('SELECT pn,first_name,last_name,email FROM employees WHERE pn=?', (manager_pn,)).fetchone()
    if not cycle or not manager:
        raise ValueError('Durchlauf oder Stammdaten der Führungskraft fehlen.')
    cases = connection.execute('''SELECT dc.case_id,dc.employee_pn,dc.employment_assignment,
        dc.official_scope,dc.suggested_scope,dc.period_start,dc.period_end,
        e.first_name,e.last_name,e.position,COALESCE(fo.org_unit,e.org_unit) AS org_unit,e.entry_date,e.exit_date,e.probation_end,e.secondary_employment,
        COALESCE(de.event_type,'annual') AS event_type
        FROM dialog_cases dc JOIN employees e ON e.pn=dc.employee_pn
        LEFT JOIN dialog_events de ON de.legacy_case_id=dc.case_id
        LEFT JOIN dialog_form_org_units fo ON fo.dialog_event_id=de.id
        WHERE dc.cycle_id=? AND dc.manager_pn=? AND dc.active=1 ORDER BY dc.case_id''', (cycle_id,manager_pn)).fetchall()
    from webapp.migrations import available
    from .part_responsibilities import case_rows,case_parts,assigned_kinds
    modern=available(connection)
    if modern:cases=case_rows(connection,cycle_id,manager_pn)
    if selected_parts is not None:
        cases = [c for c in cases if c['case_id'] in selected_parts]
    snapshot = {'package_format': 3 if modern else 2, 'cycle':dict(cycle),'manager':dict(manager),'cases':[],'templates':{}}
    needed = set()
    for row in cases:
        item = dict(row)
        if modern:item={k:item[k] for k in ('case_id','employee_pn','employment_assignment','official_scope','suggested_scope','period_start','period_end','first_name','last_name','position','org_unit','entry_date','exit_date','probation_end','secondary_employment','event_type')}
        scope = row['official_scope'] or row['suggested_scope']
        if modern and scope!='none':
            kinds=assigned_kinds(connection,row['case_id'],manager_pn)
            if selected_parts is not None:
                kinds=[k for k in kinds if k in selected_parts[row['case_id']]]
            scope='full' if len(kinds)==2 else ('outlook_only' if kinds==['outlook'] else 'review_only' if any(k in ('review','probation') for k in kinds) else 'none')
            item['official_scope']=scope if row['official_scope'] else ''
            item['suggested_scope']=scope
            # A sibling nobody is responsible for (its manager is missing) never belongs to this package.
            own=[p for p in case_parts(connection,row['case_id'],resolvable_only=True) if p['manager_pn']==manager_pn and p['required']
                 and (selected_parts is None or ('probation' if p['kind']=='review' and row['event_type']=='probation_review' else p['kind']) in selected_parts[row['case_id']])]
            item['parts']=[{key:p[key] for key in ('kind','manager_pn','recipient_email','form_org_unit','form_org_source','period_start','period_end','responsibility_revision')} for p in own]
            if selected_parts is not None:
                for saved,p in zip(item['parts'],own):
                    saved['due_date']=p['due_date']
            if selected_parts is not None and item['parts']:
                item['period_start']=item['parts'][0]['period_start']
                item['period_end']=item['parts'][0]['period_end']
                item['org_unit']=item['parts'][0]['form_org_unit']
            review_part=next((p for p in item['parts'] if p['kind']=='review'),None)
            if review_part:item['period_end']=review_part['period_end']
        if scope in ('full','review_only'):
            needed.add('probation' if row['event_type']=='probation_review' else 'review')
            if row['event_type']!='probation_review':
                year = int(item['period_end'][:4]) if item['period_end'] else cycle['review_year']
                item['goals'] = prior_goals(connection,employee_pn=row['employee_pn'],assignment=row['employment_assignment'],year=year)
        if scope in ('full','outlook_only'):
            needed.add('outlook')
        item['secondary'] = _secondary_employment_text(connection,employee_pn=row['employee_pn'],employment_assignment=row['employment_assignment'],fallback=row['secondary_employment'])
        snapshot['cases'].append(item)
    for kind in sorted(needed):
        path = template_paths.get(kind)
        if not path or not Path(path).is_file():
            raise ValueError(f'Word-Vorlage «{kind}» fehlt in der lokalen Konfiguration.')
        snapshot['templates'][kind] = _hash(path)
    if modern:
        from .word_packages import feedback_cases
        snapshot['feedback_case_ids']=feedback_cases(connection,cycle,manager_pn,cases)
    for kind,path in preparation_templates(template_paths).items():
        if modern and kind=='feedback' and not snapshot['feedback_case_ids']:continue
        if not path.is_file():
            raise ValueError(f'Beilage «{kind}» fehlt. Vorlagenkonfiguration prüfen.')
        snapshot['templates'][kind] = _hash(path)
    numbers = [manager_pn, *(row['employee_pn'] for row in cases)]
    conflicts = connection.execute(f"SELECT COUNT(*) FROM sap_import_issues WHERE sap_import_id=? AND status='open' AND severity='blocking' AND person_number IN ({','.join('?' for _ in numbers)})", (cycle['sap_import_id'],*numbers)).fetchone()[0]
    if conflicts:
        raise ValueError('Offene SAP-Zuordnungskonflikte müssen zuerst geklärt werden.')
    return snapshot


def source_fingerprint(connection, *, cycle_id, manager_pn, template_paths, selected_parts=None):
    snapshot=source_snapshot(connection,cycle_id=cycle_id,manager_pn=manager_pn,template_paths=template_paths,selected_parts=selected_parts)
    return hashlib.sha256(json.dumps(snapshot,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def basis_unchanged(connection, row, manifest, template_paths, *, ignore_deadlines=False):
    """Whether the stored package ``row`` still rests on the current data.

    ``ignore_deadlines``: for a repeated delivery. No form prints a deadline, and the repeated
    delivery sets a new one itself; everything else has to be the same.
    """
    current = source_snapshot(connection, cycle_id=row['cycle_id'], manager_pn=row['manager_pn'],
                              template_paths=template_paths, selected_parts=manifest.get('selected_parts'))
    def digest(snapshot):
        return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if ignore_deadlines and manifest.get('source_snapshot'):
        return digest(without_deadlines(manifest['source_snapshot'])) == digest(without_deadlines(current))
    return digest(current) == row['source_fingerprint']


def without_deadlines(snapshot):
    return {**snapshot, 'cases': [{**case, 'parts': [{key: value for key, value in part.items() if key != 'due_date'}
                                                     for part in case['parts']]} if 'parts' in case else case
                                  for case in snapshot['cases']]}


def renews_deadlines(manifest):
    """A repeated delivery sets deadlines (``deadlines``); a probation request keeps its own, also when repeated."""
    return bool(manifest.get('redelivery')) and not manifest.get('probation_request')


def redelivery_preview_manifest(connection, cycle_id, manifest):
    """The manifest with the deadlines a repeated delivery of today would name; writes nothing."""
    if not renews_deadlines(manifest):
        return manifest
    parts = deadlines.document_parts(connection, manifest['documents'])
    return {**manifest, 'deadlines': deadlines.for_mail(connection, cycle_id, parts)}


def word_dispatch_candidates(connection, *, cycle_id, template_paths, manager_pn=None):
    rows = connection.execute('''SELECT p.*, e.email AS recipient_email,
        TRIM(e.first_name || ' ' || e.last_name) AS manager_name,
        e.first_name AS manager_first_name, e.salutation AS manager_salutation,
        c.review_year,c.outlook_year,c.review_due_date,c.outlook_due_date,
        d.status AS delivery_status,d.error_message,d.updated_at AS delivery_updated_at
        FROM word_dispatch_packages p JOIN cycles c ON c.id=p.cycle_id
        LEFT JOIN employees e ON e.pn=p.manager_pn
        LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
        WHERE p.cycle_id=? AND (? IS NULL OR p.manager_pn=?) AND p.id=(SELECT MAX(p2.id) FROM word_dispatch_packages p2 WHERE p2.cycle_id=p.cycle_id AND p2.manager_pn=p.manager_pn AND p2.discarded_at='' AND COALESCE(json_extract(p2.manifest_json,'$.stage_key'),'')=COALESCE(json_extract(p.manifest_json,'$.stage_key'),''))
        ORDER BY manager_name,p.manager_pn''', (cycle_id,manager_pn,manager_pn)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item['can_discard'] = row['delivery_status'] in (None, 'cancelled')
        manifest = json.loads(row['manifest_json'])
        try:
            if not Path(row['stored_path']).is_file() or _hash(row['stored_path'])!=row['sha256']:
                raise ValueError('Die Versanddatei fehlt oder wurde verändert. Bitte neu erzeugen.')
            # A sent output stays as it is: a new manager or a new part is ready on «Versand»,
            # other changes need nothing (no decision or reason per person).
            unchanged=basis_unchanged(connection,row,manifest,template_paths,ignore_deadlines=renews_deadlines(manifest))
            if not unchanged and row['delivery_status']!='sent_confirmed':
                raise ValueError('Die Grundlagen haben sich geändert; diese noch nicht versendeten Unterlagen sind veraltet. Vor einem Versand neu erzeugen.')
            if not row['recipient_email']:
                raise ValueError('Geschäftliche E-Mail-Adresse fehlt.')
            if manifest.get('redelivery') and row['delivery_status'] not in ('sent_confirmed','cancelled'):
                from .redeliveries import validate_prepared
                validate_prepared(connection,row,template_paths,kind='regular')
            item['readiness_error'] = ''
        except (ValueError,OSError) as exc:
            item['readiness_error'] = str(exc)
        item['ready'] = not item['readiness_error'] and row['delivery_status'] not in ('processing','draft_created','sent_confirmed','cancelled')
        result.append(item)
    return result


DEFAULT_WORD_SUBJECT = 'MD-Unterlagen Durchlauf {years}'
DEFAULT_WORD_BODY = """{greeting}

Der jährliche Mitarbeitenden-Dialog steht an. Im Anhang findest du:

- Ein Formular MD Feedback und MD Reflexion zum Verteilen an deine Mitarbeitenden.
- Ein Formular MD Rückblick pro Mitarbeiter/in.
- Ein Formular MD Rückblick Probezeit für Mitarbeitende, die in der Zeit von Oktober bis Januar ihre Probezeit abschliessen.
- Ein Formular MD Ausblick pro Mitarbeiter/in, es sei denn, sie verlassen die Organisation bis Ende Januar.
- Für Mitarbeitende, die zwischen Juni und September ihre Probezeit abgeschlossen haben, erhältst du nur einen MD Ausblick.

Bitte überlege dir im Rahmen des Ausblicks, ob Mitarbeitende in deinem Team für die Nominierung für das [KNF I](https://ktzuerich.sharepoint.com/sites/zh-personelles/SitePages/KNF-I.aspx) oder [KNF II](https://ktzuerich.sharepoint.com/sites/zh-personelles/SitePages/KNF-II.aspx) (Kadernachwuchsförderung) für {outlook_year} in Frage kommen. Halte ein allfälliges Interesse im Ausblick unter Punkt 3 schriftlich fest.

Für den Rückversand als PDF an [{sender_email}](mailto:{sender_email}) gelten folgende Vorgaben:

**Bis zum {review_due}:**

- Pro Mitarbeiter/in ein PDF mit dem Feedback an dich. Beschriftung: NameMitarbeiter/in_Feedback_an_DeinNachname_DeinVorname_DeinePersonalnummer.
- Pro Mitarbeiter/in ein ausgefüllter Rückblick als PDF mit Unterschrift. Beschriftung: Rückblick_{review_year}_NachnameMA_VornameMA_PersonalnummerMA.

**Bis zum {outlook_due}:**

- Pro Mitarbeiter/in ein ausgefüllter Ausblick als PDF mit Unterschrift. Beschriftung: Ausblick_{outlook_year}_NachnameMA_VornameMA_PersonalnummerMA.

**Hinweise:**

- {attachment_instructions} Beim Speichern als PDF kannst du den vorgegebenen Dateinamen übernehmen. Sende nur die PDFs zurück ans HR.
- Die Dokumente im Anhang sind automatisch generiert. Mitarbeitende in der Probezeit, kurz vor dem Austritt oder mit vakanten Vorgesetzten sind weitgehend berücksichtigt worden. Dennoch können nicht alle Eventualitäten vollständig vorweggenommen werden. Hier findest du Infos zu den [Spezialfällen](https://ktzuerich.sharepoint.com/sites/vd/SitePages/Mitarbeitenden-Dialog-%28MD%29.aspx#spezialf%C3%A4lle).
- Sofern wir im letzten Durchlauf den Ausblick als Word-Datei korrekt erhalten haben, konnten wir die Ziele in den aktuellen Rückblick übernehmen. Falls bei dir keine Ziele übernommen wurden, kannst du uns die Ausblicke nachreichen und wir senden dir die ergänzten Rückblicke.
- Gemäss der [Allgemeinen Nutzungsrichtlinie M365](https://ktzuerich.sharepoint.com/:b:/r/sites/gd/Freigegebene%20Dokumente/Informationssicherheit/Allgemeine-Nutzungsrichtlinie-Microsoft365-Stand-1.%20Februar%202023.pdf?d=we6c7c63a52394d86a99cc39a42edac14&csf=1&web=1&e=S8GSP1) müssen E-Mails mit vertraulichem Inhalt verschlüsselt versendet werden.
- Die administrative Verarbeitung erfolgt maschinell. Deshalb ist es wichtig, dass die PDFs die Personalnummern am Ende der Beschriftung tragen.
- Standardmässig genügt die einfache elektronische Unterschrift auf dem PDF, wie sie in Adobe Acrobat möglich ist. Bei einer Gesamtbewertung genügend / ungenügend oder wenn Uneinigkeit besteht, müssen beide Parteien die Dokumente handschriftlich unterzeichnen und den Scan beilegen.
- Sämtliche Unterlagen und Informationen zum Mitarbeitenden-Dialog sind auf [ZHub](https://ktzuerich.sharepoint.com/sites/vd/SitePages/Mitarbeitenden-Dialog-%28MD%29.aspx) zu finden.

Bei Fragen steht dir dein/e HR Verantwortliche/r gerne zur Verfügung.

Wir wünschen dir spannende und konstruktive Dialoge!

Herzliche Grüsse
Dein Human Resources & Entwicklung

#### Dies ist eine automatisch generierte E-Mail ####"""


def _mail_html(body):
    # Escape all user input; only supported formatting and safe link schemes become HTML.
    def inline(text):
        text = html.escape(text)
        text = re.sub(r'\[([^\]\n]+)\]\(((?:https?://|mailto:)[^\s<>]+?)\)', r'<a href="\2">\1</a>', text)
        return re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', text)
    parts = []
    for paragraph in body.replace('\r\n', '\n').split('\n\n'):
        if not paragraph.strip():
            continue
        lines = paragraph.splitlines()
        if all(line.startswith('- ') for line in lines):
            parts.append('<ul>' + ''.join('<li>' + inline(line[2:]) + '</li>' for line in lines) + '</ul>')
        else:
            parts.append('<p>' + inline(paragraph).replace('\n', '<br>') + '</p>')
    return ''.join(parts)


def word_message(row, *, sender_email, subject_template='', body_template='', as_written=False):
    """Subject and HTML text of the mail of one package.

    ``as_written``: the text is taken as given, even when it is the default text (the
    dispatch runs show and send exactly the text HR sees); otherwise a stage package with
    the unchanged default gets the short text of its parts, as before.
    """
    def due(value):
        if not value:
            return 'noch nicht festgelegt'
        return date.fromisoformat(value).strftime('%d.%m.%Y')
    def part_due(doc):
        return own.get((doc['case_id'], 'review' if doc['kind']=='probation' else doc['kind']), '')
    def kind_due(kind, label):
        # The mail names the deadlines of its documents; with several, the list at the end has each one.
        dates = sorted({part_due(d) for d in manifest['documents'] if (d['kind']=='outlook')==(kind=='outlook')})
        if not dates:
            return due(own_dates[kind])+f' (kein {label} beigelegt)'
        return due(dates[0])+(' (einzelne später, siehe Liste am Schluss)' if len(dates)>1 else '')
    first_name = (row.get('manager_first_name') or '').strip()
    salutation = (row.get('manager_salutation') or '').strip().casefold()
    greeting = {'frau': 'Liebe', 'herr': 'Lieber'}.get(salutation, 'Hallo') if first_name else 'Hallo'
    if first_name:
        greeting += ' ' + first_name
    manifest = json.loads(row.get('manifest_json') or '{}')
    # Set by the dispatch runs and repeated deliveries (``deadlines.for_mail``); without them the mail names
    # the deadlines of the cycle.
    own_dates = manifest.get('deadlines')
    own = {(p['case_id'],p['kind']): p['due_date'] for p in own_dates['parts']} if own_dates else {}
    documents = package_documents(manifest)
    if not documents:
        attachment_instructions = 'Speichere die Word-Dateien. Falls du ein ZIP erhältst, entpacke es zuerst.'
    elif individual_attachments(documents):
        attachment_instructions = 'Speichere die angehängten Word-Dateien.'
    else:
        attachment_instructions = 'Speichere das ZIP und entpacke es (Rechtsklick > Alle extrahieren...).'
    values = {'manager_name':row['manager_name'] or row['manager_pn'],
              'manager_first_name':first_name, 'greeting':greeting,
              'years':f"{row['review_year']}/{row['outlook_year']}",
              'review_year':row['review_year'], 'outlook_year':row['outlook_year'],
              'review_due':kind_due('review','Rückblick') if own_dates else due(row['review_due_date']),
              'outlook_due':kind_due('outlook','Ausblick') if own_dates else due(row['outlook_due_date']),
              'sender_email':sender_email,
              'attachment_instructions':attachment_instructions,
              'introduction':'Im Anhang erhältst du die personalisierten Word-Vorlagen für deine Mitarbeitenden.'}
    try:
        subject = (subject_template.strip() or DEFAULT_WORD_SUBJECT).format_map(values)
        body = (body_template.strip() or DEFAULT_WORD_BODY).format_map(values)
        if manifest.get('stage_key') and body_template.strip()==DEFAULT_WORD_BODY.strip() and not as_written:
            body_template=''
        if not body_template.strip() and any(d.get('responsibility') for d in manifest.get('documents',[])):
            labels={'review':'Rückblick','outlook':'Ausblick','probation':'Probezeit-Rückblick'}
            entries='\n'.join('- '+labels[d['kind']]+': '+d['filename'] for d in manifest['documents'])
            body=(f"{greeting}\n\nIm Anhang erhältst du die Word-Formulare für die dir zugewiesenen Gesprächsteile:\n{entries}\n\n"
                  f"Frist Rückblick: {values['review_due']}; Frist Ausblick: {values['outlook_due']}. Individuell vereinbarte Fristen bleiben massgeblich.\n\n"
                  f"{attachment_instructions} Sende die bearbeiteten PDFs S/MIME-verschlüsselt an {sender_email}. Beachte die Unterschriften- und Rücksendehinweise im jeweiligen Formular.\n\n"
                  "Eine vorübergehende MD-Vertretung ändert die Feedback-Zuordnung nicht. Eine beigefügte Feedbackvorlage gilt für deine regulären Mitarbeitenden, nicht automatisch für vertretene Gesprächsteile.\n\nFreundliche Grüsse\nHR")
    except (ValueError,KeyError,IndexError,AttributeError) as exc:
        raise ValueError(f'Ungültiger Platzhalter im Word-E-Mailtext: {exc}') from exc
    probation=manifest.get('probation_request')
    if probation:
        if not subject_template.strip() or subject_template.strip()==DEFAULT_WORD_SUBJECT:
            subject='Probezeitunterlagen – '+probation['person_name']
        if not body_template.strip():
            entries=[]
            for doc in manifest['documents']:
                label='Rückblick Probezeit' if doc['kind']=='probation' else 'Ausblick fürs Restjahr'
                deadline=probation['review_due_date'] if doc['kind']=='probation' else probation['outlook_due_date']
                entries.append('- '+label+': '+due(doc['period_start'])+' bis '+due(doc['period_end'])+'; Einreichefrist '+due(deadline)+'. Datei: '+doc['filename'])
            body=(values['greeting']+'\n\nAuf deine Anfrage erhältst du die Probezeitunterlagen für '+probation['person_name']+':\n'+'\n'.join(entries)+
                  '\n\n'+values['attachment_instructions']+' Bitte sende die ausgefüllten Formulare als PDF S/MIME-verschlüsselt an '+sender_email+
                  '. Beachte die Unterschriftenhinweise im jeweiligen Formular. Weitere Jahresaufträge bleiben separat vorgesehen.\n\nFreundliche Grüsse\nHR')
    if own_dates or (manifest.get('stage_key') and body_template.strip()):
        body+='\n\nUnterlagen dieser '+('Versandetappe' if manifest.get('stage_key') else 'Zustellung')+':\n'+'\n'.join('- '+d['filename']+' · '+d.get('responsibility',{}).get('form_org_unit','')
            +(' · Frist '+due(part_due(d)) if own_dates else '') for d in manifest['documents'])
    return subject, _mail_html(body)


def _dispatch_word_packages(connection, *, cycle_id, package_ids, template_paths, sender_email,
                           delivery_mode='draft', subject_template='', body_template='', retry_confirmed=False, adapter=None, user_id=None):
    if delivery_mode not in ('draft','send'):
        raise ValueError('Ungültige Versandart.')
    if not sender_email or '@' not in sender_email or any(c.isspace() for c in sender_email):
        raise ValueError('Bitte die HR-Absenderadresse in der lokalen Konfiguration hinterlegen.')
    selected = set(package_ids)
    if not selected:
        raise ValueError('Bitte mindestens eine Word-Unterlage auswählen.')
    candidates = {row['id']:row for row in word_dispatch_candidates(connection,cycle_id=cycle_id,template_paths=template_paths)}
    # Gesamte Auswahl vor dem ersten Outlook-Aufruf prüfen.
    for package_id in selected:
        row = candidates.get(package_id)
        if not row or not row['ready']:
            raise ValueError((row or {}).get('readiness_error') or 'Die Auswahl enthält abgelöste oder bereits bearbeitete Word-Unterlagen.')
        if row['delivery_status']=='failed' and not retry_confirmed:
            raise ValueError('Bitte vor einem erneuten Versuch in Outlook prüfen, ob bereits eine Nachricht angelegt oder versendet wurde, und die Wiederholung bestätigen.')
        manifest=json.loads(row['manifest_json'])
        if manifest.get('redelivery'):
            from .redeliveries import validate_prepared
            validate_prepared(connection,row,template_paths,kind='regular')
        row['subject'],row['body_html'] = word_message({**row,'manifest_json':json.dumps(redelivery_preview_manifest(connection,cycle_id,manifest))},
            sender_email=sender_email,subject_template=subject_template,body_template=body_template)
        from .outlook_lock import check_goal_workflow
        documents=manifest['documents']
        row['mail_documents'] = package_documents(manifest)
        check_goal_workflow(connection,[d['case_id'] for d in documents],documents=documents,exclude=('package',package_id))
    outlook = adapter or OutlookDraftAdapter()
    result = {'created':0,'sent':0,'failed':0,'errors':[]}
    for package_id in sorted(selected):
        row = candidates[package_id]
        timestamp = _stamp()
        # Ein zweiter Browser darf dieselbe Ausgabe nicht parallel zustellen.
        try:
            connection.execute('BEGIN IMMEDIATE')
            latest = connection.execute("SELECT MAX(id) FROM word_dispatch_packages WHERE cycle_id=? AND manager_pn=? AND discarded_at='' AND COALESCE(json_extract(manifest_json,'$.stage_key'),'')=?",(cycle_id,row['manager_pn'],json.loads(row['manifest_json']).get('stage_key',''))).fetchone()[0]
            existing = connection.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?',(package_id,)).fetchone()
            if latest!=package_id or (existing and existing['status']!='failed'):
                raise ValueError('Die Word-Unterlagen wurden inzwischen abgelöst oder bereits für Outlook übernommen.')
            manifest = json.loads(row['manifest_json'])
            if _hash(row['stored_path'])!=row['sha256'] or not basis_unchanged(connection,row,manifest,template_paths,ignore_deadlines=renews_deadlines(manifest)):
                raise ValueError('Die Word-Unterlagen sind nicht mehr aktuell. Bitte neu erzeugen.')
            if renews_deadlines(manifest):
                # Written with the reservation, and the mail names exactly what was written.
                manifest['deadlines'] = deadlines.set_for_dispatch(connection,cycle_id=cycle_id,manager_pn=row['manager_pn'],
                    parts=deadlines.document_parts(connection,manifest['documents']),stamp=timestamp,user_id=user_id)
                row['subject'],row['body_html'] = word_message({**row,'manifest_json':json.dumps(manifest)},sender_email=sender_email,
                    subject_template=subject_template,body_template=body_template)
            connection.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,created_at,updated_at)
                VALUES (?,?,?,?,?,'processing',?,?) ON CONFLICT(package_id) DO UPDATE SET
                sender_email=excluded.sender_email,recipient_email=excluded.recipient_email,subject=excluded.subject,body_html=excluded.body_html,status='processing',error_message='',updated_at=excluded.updated_at''',
                (package_id,sender_email,row['recipient_email'],row['subject'],row['body_html'],timestamp,timestamp))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        try:
            method = outlook.send_encrypted if delivery_mode=='send' else outlook.create_encrypted_draft
            with outlook_attachments(row['stored_path'], row['mail_documents']) as attachments:
                response = method(sender_email=sender_email,recipient_email=row['recipient_email'],subject=row['subject'],body_html=row['body_html'],attachments=attachments)
            if not response.encryption_flag_verified:
                raise ValueError('Outlook hat die Verschlüsselungsmarkierung nicht bestätigt. Bitte Nachricht in Outlook prüfen.')
        except Exception as exc:
            connection.execute("UPDATE word_mail_deliveries SET status='failed',encryption_flag_verified=0,error_message=?,updated_at=? WHERE package_id=?", (str(exc),_stamp(),package_id))
            result['failed'] += 1
            result['errors'].append(f"{row['manager_name']}: {exc}")
        else:
            connection.execute('''UPDATE word_mail_deliveries SET status=?,encryption_flag_verified=1,outlook_entry_id=?,error_message='',updated_at=? WHERE package_id=?''', ('sent_confirmed' if delivery_mode=='send' else 'draft_created',response.entry_id,_stamp(),package_id))
            result['sent' if delivery_mode=='send' else 'created'] += 1
        connection.commit()
    return result


def confirm_word_draft_sent(connection, package_id):
    with connection:
        cursor = connection.execute("UPDATE word_mail_deliveries SET status='sent_confirmed',encryption_flag_verified=1,updated_at=? WHERE package_id=? AND status IN ('draft_created','failed')", (_stamp(),package_id))
        if cursor.rowcount!=1:
            raise ValueError('Für diese Unterlagen gibt es keinen offenen oder zu klärenden Outlook-Vorgang.')


def discard_word_draft(connection, package_id):
    with connection:
        cursor = connection.execute("UPDATE word_mail_deliveries SET status='cancelled',updated_at=? WHERE package_id=? AND status IN ('draft_created','failed')", (_stamp(),package_id))
        if cursor.rowcount!=1:
            raise ValueError('Nur ein offener Entwurf oder fehlgeschlagener Outlook-Vorgang kann als verworfen markiert werden.')


def discard_word_package(connection, package_id):
    """Archive an unused output without altering any delivery evidence."""
    from .outlook_lock import package_lock
    row = connection.execute('SELECT * FROM word_dispatch_packages WHERE id=?', (package_id,)).fetchone()
    if not row:
        raise ValueError('Word-Unterlagen nicht gefunden.')
    with package_lock(row['stored_path']):
        try:
            connection.execute('BEGIN IMMEDIATE')
            latest = connection.execute("""SELECT MAX(id) FROM word_dispatch_packages
                WHERE cycle_id=? AND manager_pn=? AND discarded_at='' AND COALESCE(json_extract(manifest_json,'$.stage_key'),'')=?""", (row['cycle_id'], row['manager_pn'], json.loads(row['manifest_json']).get('stage_key',''))).fetchone()[0]
            delivery = connection.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?', (package_id,)).fetchone()
            if latest != package_id:
                raise ValueError('Diese Unterlagen sind nicht mehr aktuell. Bitte die Ansicht aktualisieren.')
            if delivery and delivery['status'] != 'cancelled':
                raise ValueError('Diese Unterlagen wurden bereits an Outlook übergeben. Zuerst den Outlook-Vorgang klären; bestätigte Versände bleiben erhalten.')
            connection.execute('UPDATE word_dispatch_packages SET discarded_at=? WHERE id=?', (_stamp(), package_id))
            connection.commit()
        except Exception:
            connection.rollback()
            raise


@serialized_goal_delivery
def dispatch_word_packages(connection, *, cycle_id, package_ids, **kwargs):
    from contextlib import ExitStack
    from .outlook_lock import package_lock
    with ExitStack() as stack:
        for package_id in sorted(set(package_ids)):
            row=connection.execute('SELECT stored_path FROM word_dispatch_packages WHERE id=? AND cycle_id=?',(package_id,cycle_id)).fetchone()
            if not row:raise ValueError('Die Word-Unterlagen gehören nicht zu diesem Durchlauf.')
            stack.enter_context(package_lock(row['stored_path']))
        return _dispatch_word_packages(connection,cycle_id=cycle_id,package_ids=package_ids,**kwargs)


def resolve_interrupted_delivery(connection, package_id, *, outcome, reason):
    from .outlook_lock import package_lock
    if outcome not in ('sent_confirmed','cancelled'):
        raise ValueError('Bitte Ergebnis der Outlook-Prüfung wählen.')
    row=connection.execute('SELECT stored_path FROM word_dispatch_packages WHERE id=?',(package_id,)).fetchone()
    if not row:raise ValueError('Word-Unterlagen nicht gefunden.')
    with package_lock(row['stored_path']):
        with connection:
            cursor=connection.execute("UPDATE word_mail_deliveries SET status=?,encryption_flag_verified=?,error_message=?,updated_at=? WHERE package_id=? AND status='processing'",(outcome,int(outcome=='sent_confirmed'),'Manuell geklärt: '+reason,_stamp(),package_id))
            if cursor.rowcount!=1:raise ValueError('Der Vorgang ist nicht mehr als unterbrochen offen. Bitte Ansicht aktualisieren.')
