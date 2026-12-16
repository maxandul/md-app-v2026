"""Display actual SAP field changes without treating absent rows as deletions."""
from .intake_views import date_label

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
        return '; '.join(' · '.join(str(p.get(k,'')) for k in ('permission','permission_for','valid_from','valid_to') if p.get(k)) for p in value)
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
                               after='Fehlt im Export; bleibt erhalten',changed=True))
            continue
        if not left:
            result.append(dict(label='Anstellung '+assignment,before='nicht erfasst',
                               after='neu im Export',changed=True))
        for key in EMPLOYMENT_FIELDS:
            default=None if key=='active' else ''
            add(key,left.get(key,default),right.get(key,default),'Ans. '+assignment+' · '+LABELS[key],left,right)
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


HELD_TEXTS={
    'conflict':lambda n:people(n)+' mit widersprüchlichen Angaben',
    'missing':lambda n:'Bisher aktiv, fehlen in der Datei: '+people(n)+' (niemand wird automatisch inaktiv gesetzt)',
    'manager_email_removed':lambda n:people(n)+' mit offenen Gesprächsteilen als Führungskraft, deren Mailadresse die Datei leeren würde',
    'excluded':lambda n:number(n)+' nicht übernommene Einträge',
}
NOTICE_TEXTS={'no_manager':lambda n:people(n)+' ohne zuständige Führungskraft'}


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


def takeover_view(result):
    """Short lines for the stored result of the last automatic takeover; None without one."""
    if not result:return None
    held=result.get('held') or {}
    waiting=sum(held.values())
    if result['outcome']=='applied':
        applied=result.get('applied') or {}
        headline=(f"Übernommen: {number(applied.get('unchanged',0))} unverändert, {number(applied.get('changed',0))} geändert, "
                  f"{number(applied.get('new',0))} neu.")
    elif result['outcome']=='stopped':
        headline='Noch nicht übernommen: Diese Datei braucht eine Bestätigung.'
    else:
        headline='Keine neuen oder geänderten Angaben gegenüber dem Bestand; es wurde nichts übernommen.'
    if waiting:headline+=f" {number(waiting)} {'wartet' if waiting==1 else 'warten'} auf einen Entscheid."
    followups=result.get('followups') or 0
    return dict(outcome=result['outcome'],headline=headline,
        followups=f"{number(followups)} {'Gesprächsfolge' if followups==1 else 'Gesprächsfolgen'} zu prüfen (strukturelle Änderung bei offenen Gesprächsteilen)." if followups else '',
        held=[HELD_TEXTS[code](count) for code,count in held.items() if code in HELD_TEXTS and count],
        notices=[NOTICE_TEXTS[code](count) for code,count in (result.get('notices') or {}).items() if code in NOTICE_TEXTS and count],
        stop=stop_sentences(result.get('stop') or (),result.get('stop_numbers') or {}) if result['outcome']=='stopped' else [])
