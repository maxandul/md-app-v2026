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
    'returns': 'inbox',
    'people': 'people',
    'data': 'data', 'analytics': 'data', 'sap_export': 'data', 'handoffs': 'data', 'clarifications': 'data',
    'help': None, 'administration': None,
}


# Utility entries below the menu that have pages of their own beneath them.
UTILITY = {'administration': ('main.administration', 'Administration')}


def area(active_nav) -> str | None:
    """The menu area of a page; None for help pages and pages without ``active_nav``."""
    return NAV_AREAS.get(active_nav) if isinstance(active_nav, str) else None


def area_crumb(active_nav, **args) -> tuple[str, str]:
    """``(label, url)`` of the menu entry highlighted for a page: the first step of its path.

    ``args`` go to the entry's address (for example ``cycle_id`` of the cycle the page belongs to).
    """
    from flask import url_for
    key = area(active_nav)
    for name, endpoint, label in AREAS:
        if name == key:
            return label, url_for(endpoint, **args)
    endpoint, label = UTILITY[active_nav]
    return label, url_for(endpoint, **args)
