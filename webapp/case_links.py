"""Where a link to a conversation leads: the file of its person, at the reviews and outlooks."""
from flask import url_for

from .db import get_db


def person_file(case_id, anchor='rueckblicke', **args):
    """URL of the file of the person of ``case_id``; the list of people for an unknown conversation."""
    row = get_db().execute('SELECT employee_pn FROM dialog_cases WHERE case_id=?', (case_id,)).fetchone()
    if not row:
        return url_for('hr.people')
    return url_for('hr.person', pn=row['employee_pn'], _anchor=anchor, **args)
