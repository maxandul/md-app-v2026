"""The main menu: five areas by task and which area each page (``active_nav``) belongs to."""

# (area, endpoint, label) in menu order.
AREAS = (
    ('start', 'hr.start', 'Heute'),
    ('cycle', 'hr.cycle_plan', 'Durchlauf'),
    ('inbox', 'main.returns_overview', 'Eingänge'),
    ('people', 'hr.people', 'Personen'),
    ('data', 'hr.data_hub', 'Auswertung und Export'),
)

# Every ``active_nav`` a page passes. None: help, setup and administration, no area.
NAV_AREAS = {
    'start': 'start', 'work': 'start',
    'cycle': 'cycle', 'overview': 'cycle', 'master_data': 'cycle', 'parts': 'cycle', 'dialogs': 'cycle',
    'dispatch': 'cycle', 'goal_work': 'cycle', 'year_end': 'cycle',
    'returns': 'inbox', 'feedback': 'inbox',
    'people': 'people', 'managers': 'people',
    'data': 'data', 'analytics': 'data', 'sap_export': 'data', 'handoffs': 'data', 'clarifications': 'data',
    'help': None, 'administration': None,
}


def area(active_nav) -> str | None:
    """The menu area of a page; None for help pages and pages without ``active_nav``."""
    return NAV_AREAS.get(active_nav) if isinstance(active_nav, str) else None
