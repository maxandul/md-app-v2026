"""Filename hints supplement document identities; contradictions stay explicit."""
import re


def check_form_name(db, parsed):
    """Compare a labelled printed employee name, never manager/free text or OCR."""
    if parsed.get('source_role') == 'scan':
        return
    data = parsed.get('data', {})
    if data.get('document_kind') not in ('review', 'outlook'):
        return
    names = set(re.findall(r'(?<!\w)Name:\s*([^\n]+?)\s+(?:PN|Personalnummer)\s*:', parsed.get('text', ''), re.I))
    if len(names) != 1:
        return
    name = names.pop().strip()
    normalise = lambda value: ' '.join(re.findall(r'\w+', value.casefold()))
    if not data.get('pn'):
        matches = [p for p in db.execute('SELECT person_number,first_name,last_name FROM persons')
                   if normalise(name) in (normalise(p['first_name']+' '+p['last_name']), normalise(p['last_name']+' '+p['first_name']))]
        if len(matches)==1:
            data['pn']=matches[0]['person_number']
            parsed['form_name_hint']={'name':name,'pn':data['pn'],'origin':'unique_form_name'}
            parsed['issues']=[i for i in parsed.get('issues',[]) if i!='Personalnummer: nicht eindeutig lesbar oder nicht ausgefüllt.']
            # Revalidation is performed by the caller with the original bytes.
        return
    person = db.execute('SELECT first_name,last_name FROM persons WHERE person_number=?', (data['pn'],)).fetchone()
    if not person:
        return
    expected = (normalise(person['first_name']+' '+person['last_name']), normalise(person['last_name']+' '+person['first_name']))
    if normalise(name) in expected:
        return
    matches = [p for p in db.execute('SELECT person_number,first_name,last_name FROM persons')
               if normalise(name) in (normalise(p['first_name']+' '+p['last_name']), normalise(p['last_name']+' '+p['first_name']))]
    if (matches and all(p['person_number'] != data['pn'] for p in matches)) or len(normalise(name).split()) >= 2:
        conflict = {'name':name, 'pn':data['pn'], 'pn_name':person['first_name']+' '+person['last_name'],
                    'name_candidates':[dict(p) for p in matches]}
        parsed['form_name_pn_conflict'] = conflict
        reason = f"Name und Personalnummer widersprechen sich: {name}; Personalnummer {data['pn']} gehört zu {conflict['pn_name']}."
        parsed.setdefault('identity_conflicts', []).append(reason)
        parsed.setdefault('issues', []).append(reason)


def filename_pn(filename, *, feedback=False):
    name = filename.replace('\\', '/').rsplit('/', 1)[-1]
    if not feedback:
        name = re.sub(r'_Ans_[^_]+_[a-f0-9]{8}(?=\.pdf$)', '', name, flags=re.I)
    prefix = r'.*Feedback_an_.+' if feedback else r'(?:Rückblick|Rueckblick|Ausblick)_.+'
    match = re.fullmatch(prefix + r'_(\d+)\.pdf', name, re.I)
    return match[1] if match else ''


def supplement_identity(parsed, filename):
    data = parsed.get('data', {})
    feedback = data.get('document_kind') == 'feedback'
    if not feedback and data.get('document_kind') not in ('review', 'outlook'):
        return
    key = 'manager_pn' if feedback else 'pn'
    number = filename_pn(filename, feedback=feedback)
    if not number:
        return
    label = 'Personalnummer der Führungskraft' if feedback else 'Personalnummer'
    if data.get(key) and data[key] != number:
        parsed.setdefault('identity_warnings', []).append(
            f'{label} im Dateinamen ({number}) weicht vom Formular ({data[key]}) ab. Für die Zuordnung gilt das Formular.')
    elif not data.get(key):
        # A conflicting/multiple printed identity must never become a certain
        # filename identity. Leave that choice to the original-document review.
        if len(set(re.findall(r'\b(?:PN|Personalnummer)\s*:\s*(\d+)\b', parsed.get('text', ''), re.I))) > 1:
            return
        data[key] = number
        parsed.setdefault('identity_hints', {})[key] = {'value': number, 'origin': 'filename'}
        parsed['issues'] = [issue for issue in parsed.get('issues', [])
                            if issue != label + ': nicht eindeutig lesbar oder nicht ausgefüllt.']


def check_multiple_people(parsed):
    """Employee labels exclude PN VG; repeated headers of one person are fine."""
    numbers = sorted(set(re.findall(r'\b(?:PN|Personalnummer)\s*:\s*(\d+)\b', parsed.get('text', ''), re.I)))
    if len(numbers)==1 and re.search(r'Mitarbeitenden[-–]Dialog\s*\(MD\)\s*[-–]\s*Rückblick',parsed.get('text',''),re.I) and re.search(r'Mitarbeitenden[-–]Dialog\s*\(MD\)\s*[-–]\s*Ausblick',parsed.get('text',''),re.I):
        parsed['shared_scan_person']=numbers[0]
    if len(numbers) > 1:
        parsed['multiple_people'] = numbers
        reason = 'Dieses PDF enthält Unterlagen mehrerer Mitarbeitender. Bitte manuell trennen und die Einzel-PDFs neu einlesen.'
        parsed.setdefault('identity_conflicts', []).append(reason)
        parsed.setdefault('issues', []).append(reason)
