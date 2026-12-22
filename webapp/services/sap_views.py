"""Display actual SAP field changes without treating absent rows as deletions."""
from ..formatting import date_label, datum

LABELS={'first_name':'Vorname','last_name':'Nachname','email':'E-Mail','salutation':'Anrede',
        'active':'Bestand','position':'Funktion','org_unit':'OE','employment_degree':'BG',
        'entry_date':'Eintritt','exit_date':'Austritt','probation_end':'Probezeitende',
        'managers':'Direkte Führungskraft','permissions':'Bewilligungen'}
EMPLOYMENT_FIELDS=('position','org_unit','employment_degree','entry_date','exit_date',
                   'probation_end','managers','permissions','active')


def display(key,value,employment=None):
    if key=='active':return 'nicht erfasst' if value is None else 'Aktiv' if value else 'Inaktiv'
    if value is None or value=='' or value==[]:return 'leer'
    if key in ('entry_date','exit_date','probation_end'):return date_label(value)
    if key=='employment_degree':return str(value)+' %'
    if key=='salutation':return {'frau':'Frau','herr':'Herr'}.get(str(value).casefold(),str(value))
    if key=='managers':
        names=(employment or {}).get('manager_names',value)
        return ', '.join(str(name)+' (PN '+str(pn)+')' for name,pn in zip(names,value))
    if key=='permissions':
        return '; '.join(' · '.join(datum(p[k]) if k.startswith('valid_') else str(p[k]) for k in ('permission','permission_for','valid_from','valid_to') if p.get(k)) for p in value)
    return str(value)


def comparison(before,after):
    if not after:return []
    result=[]
    def add(key,left,right,label=None,old=None,new=None):
        result.append(dict(label=label or LABELS[key],before=display(key,left,old),
                           after=display(key,right,new),changed=left!=right))
    for key in ('first_name','last_name','email','salutation'):
        add(key,before.get('person',{}).get(key,''),after['person'].get(key,''))
    add('active',before.get('active'),after.get('active'))
    old={e['assignment_number']:e for e in before.get('employments',[])}
    new={e['assignment_number']:e for e in after.get('employments',[])}
    for assignment in dict.fromkeys([*old,*new]):
        left,right=old.get(assignment,{}),new.get(assignment,{})
        if not right:
            result.append(dict(label='Anstellung '+assignment,before='Im bisherigen Bestand',
                               after='Fehlt in der Stammdaten-Datei; bleibt erhalten',changed=True))
            continue
        if not left:
            result.append(dict(label='Anstellung '+assignment,before='nicht erfasst',
                               after='neu in der Stammdaten-Datei',changed=True))
        for key in EMPLOYMENT_FIELDS:
            default=None if key=='active' else ''
            add(key,left.get(key,default),right.get(key,default),'Ans. '+assignment+' · '+LABELS[key],left,right)
    return result


# --- Contradictions in the file --------------------------------------------------------------------

# Column names of older stored issues without values, in the words of this page.
COLUMN_WORDS=(('lange ID/Nummer','E-Mail'),('Rufname','Vorname'),('Plans. Bez.','Funktion'),('OE Bez.','OE'),
              ('Ende Probezeit','Probezeitende'))


def lines_text(lines):
    if not lines:return ''
    return ' (Zeile '+str(lines[0])+')' if len(lines)==1 else ' (Zeilen '+', '.join(map(str,lines))+')'


def listed(parts):
    return parts[0] if len(parts)==1 else ', '.join(parts[:-1])+' und '+parts[-1]


def issue_label(issue,*,full=False):
    """«OE», with «Ans. 2 · » when the person has several employments (always on the detail page)."""
    if issue.get('kind')=='period':
        return 'Ans. '+issue['assignment']+' · Austritt und Eintritt' if full else ''
    label=LABELS.get(issue.get('key'),'')
    if issue.get('assignment') and (full or issue.get('several')) and issue.get('key') in EMPLOYMENT_FIELDS:
        label='Ans. '+issue['assignment']+' · '+label
    return label


def issue_values(issue):
    """The contradicting values with their Excel rows; '' for issues stored before values were kept."""
    if issue.get('kind')=='period':
        return ('Austritt '+date_label(issue.get('exit'))+' liegt vor Eintritt '+date_label(issue.get('entry'))
                +lines_text(issue.get('lines')))
    if issue.get('kind')!='values' or not issue.get('values'):return ''
    text=listed(['«'+(v['value'] or 'leer')+'»'+lines_text(v.get('lines')) for v in issue['values']])
    return ('ungültiges Datum '+text) if issue.get('invalid') else text


def issue_text(issue):
    """One contradiction in plain words, without a final period: «OE: «A» (Zeile 14) und «B» (Zeile 15)»."""
    values=issue_values(issue)
    if values:
        label=issue_label(issue)
        return label+': '+values if label else values
    text=issue['text']
    for column,word in COLUMN_WORDS:text=text.replace(column,word)
    return text.rstrip('.')


def conflict_fields(issues,before):
    """Rows for «Vorher und nachher»: each contradiction with the stored value and the values of the file."""
    old={e['assignment_number']:e for e in (before or {}).get('employments',[])}
    result=[]
    for issue in issues:
        values=issue_values(issue)
        if not issue.get('blocking') or not values:continue
        key=issue.get('key')
        if key in ('first_name','last_name','email','salutation'):
            shown=display(key,(before or {}).get('person',{}).get(key,''))
        elif key in EMPLOYMENT_FIELDS and issue.get('assignment') in old:
            employment=old[issue['assignment']];shown=display(key,employment.get(key,''),employment)
        elif issue.get('kind')=='period' and issue.get('assignment') in old:
            employment=old[issue['assignment']]
            shown='Austritt '+date_label(employment.get('exit_date'))+', Eintritt '+date_label(employment.get('entry_date'))
        else:
            shown='nicht erfasst'
        result.append(dict(label=issue_label(issue,full=True) or 'Angabe',before=shown,after=values))
    return result


def structural_change(before,after):
    if not before or not after:return True
    old={e['assignment_number']:e for e in before.get('employments',[])}
    new={e['assignment_number']:e for e in after.get('employments',[])}
    if old.keys()!=new.keys() or before.get('active')!=after.get('active'):return True
    return any(old[a].get(k)!=new[a].get(k) for a in old for k in
               ('entry_date','exit_date','probation_end','managers','active'))


def enrich(rows):
    for row in rows:
        row['field_changes']=[v for v in comparison(row['before'],row['after']) if v['changed']]
        row['structural_change']=structural_change(row['before'],row['after'])
    return rows


# --- Result of the automatic takeover ------------------------------------------------------------

def number(value):
    """Swiss thousands separator: 2'431."""
    return f'{int(value):,}'.replace(',', "'")


def people(value):
    return number(value)+(' Person' if value==1 else ' Personen')


# Notices of the takeover itself; people without a manager are listed live in their group.
NOTICE_TEXTS={
    'manager_email_kept':lambda n:f"Bei {number(n)} {'Führungskraft' if n==1 else 'Führungskräften'} mit offenen Unterlagen "
                                  'wurde die leere Mailadresse nicht übernommen.',
}


def exited_text(value):
    return f"{number(value)} {'ausgetretene Person' if value==1 else 'ausgetretene Personen'} vermerkt."


def stop_sentences(codes,numbers):
    """One sentence per file stop code, with the numbers behind it."""
    from .sap_rules import EMAIL_REMOVED_SHARE_LIMIT,MISSING_SHARE_LIMIT,NEW_SHARE_LIMIT
    share=lambda limit:f'mehr als {round(limit*100)} %'
    texts={
        'missing_columns':lambda v:f"In der Datei fehlen {number(v['missing_columns'])} Spalten; deren bisherige Werte bleiben unverändert.",
        'many_missing':lambda v:f"{number(v['missing_people'])} von {people(v['active_stock_people'])} im aktiven Bestand fehlen in der Datei ({share(MISSING_SHARE_LIMIT)}).",
        'many_new':lambda v:f"{number(v['new_people'])} von {people(v['file_people'])} in der Datei sind neu ({share(NEW_SHARE_LIMIT)}).",
        'many_emails_removed':lambda v:f"Bei {people(v['emails_removed'])} würde die Mailadresse geleert ({share(EMAIL_REMOVED_SHARE_LIMIT)} des Bestands).",
    }
    return [texts[code](numbers) for code in codes if code in texts]


def added_lines(items):
    """Per cycle with people taken up by the app: its id and the sentence (``cycle_additions.added_sentence``)."""
    from .cycle_additions import added_sentence
    return [dict(cycle_id=item['cycle_id'],text=added_sentence(item['people'])) for item in items or () if item.get('people')]


def takeover_view(result):
    """Short lines for the stored result of the last automatic takeover; None without one."""
    if not result:return None
    if result['outcome']=='applied':
        applied=result.get('applied') or {}
        headline=(f"Übernommen: {number(applied.get('unchanged',0))} unverändert, {number(applied.get('changed',0))} geändert, "
                  f"{number(applied.get('new',0))} neu.")
    elif result['outcome']=='stopped':
        headline='Noch nicht übernommen: Diese Datei braucht eine Bestätigung.'
    else:
        headline='Keine neuen oder geänderten Angaben gegenüber dem Bestand; es wurde nichts übernommen.'
    # What waits for a decision is not repeated here: the groups of the page count it live.
    exited=result.get('exited') or 0
    from .cycle_follow import sentences,settled_sentence
    follow=sentences(result.get('follow'))+[settled_sentence(result.get('settled') or 0)]
    return dict(outcome=result['outcome'],headline=headline,exited=exited_text(exited) if exited else '',
        follow=[line for line in follow if line],added=added_lines(result.get('added')),
        notices=[NOTICE_TEXTS[code](count) for code,count in (result.get('notices') or {}).items() if code in NOTICE_TEXTS and count],
        stop=stop_sentences(result.get('stop') or (),result.get('stop_numbers') or {}) if result['outcome']=='stopped' else [])
