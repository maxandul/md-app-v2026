"""Regular packages for tests, made with the services that remain in use.

The earlier ways to prepare a package by hand (``word_dispatch.prepare_word_batch``,
``dispatch_stages.prepare``) are gone; regular packages go out on «Versand». Tests that
only need a prepared package choose parts by manager or area here, plan them with
``dispatch_stages.plan`` and write them with ``dispatch_stages.write_packages``.
"""
from pathlib import Path

from webapp.services import dispatch_stages as stages


def obligations(db, cycle_id, *, manager_pns=(), org_units=(), exclude_managers=()):
    """The parts of the given managers and areas (form unit, sub-units included)."""
    units = [unit.strip() for unit in org_units if unit.strip()]
    result = []
    for part in stages.inventory(db, cycle_id):
        unit = part['form_org_unit']
        if part['manager_pn'] in exclude_managers:
            continue
        if part['manager_pn'] in manager_pns or any(
                unit == u or unit.startswith(u + ' ') or unit.startswith(u + '/') for u in units):
            result.append(part['obligation_id'])
    return result


def plan(db, cycle_id, *, template_paths, **selection):
    """``dispatch_stages.plan`` for the chosen parts; no groups when nothing is chosen."""
    ids = obligations(db, cycle_id, **selection)
    if not ids:
        return dict(cycle_id=cycle_id, groups=[], excluded=[])
    return stages.plan(db, cycle_id, obligation_ids=ids, template_paths=template_paths)


def write(db, value, *, template_paths, output_dir):
    """Write a plan in its own transaction; returns the batch and the package ids."""
    db.execute('BEGIN IMMEDIATE')
    try:
        batch, packages = stages.write_packages(db, {**value, 'template_paths': template_paths}, Path(output_dir))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return batch, packages


def prepare(db, cycle_id, *, template_paths, output_dir, **selection):
    """Plan and write the packages of the chosen managers or areas; returns the batch and the package ids."""
    value = plan(db, cycle_id, template_paths=template_paths, **selection)
    return write(db, value, template_paths=template_paths, output_dir=output_dir)


def prepare_again(db, package_id, *, template_paths, output_dir):
    """A newer package for the same manager, parts and stage as ``package_id``; returns its id.

    The newer package supersedes the earlier one, as a new output of the same stage does.
    """
    import json
    import uuid
    from webapp.services.word_dispatch import source_snapshot
    row = db.execute('SELECT cycle_id,manager_pn,manifest_json FROM word_dispatch_packages WHERE id=?',
                     (package_id,)).fetchone()
    manifest = json.loads(row['manifest_json'])
    selection = manifest['selected_parts']
    directory = Path(output_dir) / ('WORD-BATCH-' + uuid.uuid4().hex)
    directory.mkdir(parents=True)
    db.execute('BEGIN IMMEDIATE')
    try:
        snapshot = source_snapshot(db, cycle_id=row['cycle_id'], manager_pn=row['manager_pn'],
                                   template_paths=template_paths, selected_parts=selection)
        group = dict(manager_pn=row['manager_pn'], selected_parts=selection, snapshot=snapshot)
        new_id, _manifest = stages.write_package(db, cycle_id=row['cycle_id'], group=group, template_paths=template_paths,
                                                 directory=directory, stage_key=manifest['stage_key'])
        db.commit()
    except Exception:
        db.rollback()
        raise
    return new_id
