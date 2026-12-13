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
