"""Flask-Anwendung für die administrative MD-Verarbeitung."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from flask import Flask, request, session

from . import db


def _secret_key(instance_path: str) -> str:
    configured = os.environ.get("MD_SECRET_KEY", "").strip()
    if configured:
        return configured
    path = Path(instance_path) / "secret_key"
    if path.exists():
        stored = path.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    path.write_text(generated, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return generated


def create_app(test_config: dict | None = None, *, instance_path: str | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True, instance_path=instance_path)
    app.config.from_mapping(
        SECRET_KEY=test_config['SECRET_KEY'] if test_config and 'SECRET_KEY' in test_config else _secret_key(app.instance_path),
        DATABASE=str(Path(app.instance_path) / "md.sqlite3"),
        STORAGE_ROOT=str(Path(app.instance_path) / "data"),
        BACKUP_ROOT=str(Path(app.instance_path) / "backups"),
        BACKUP_KEEP=os.environ.get("MD_BACKUP_KEEP", ""),
        MAX_CONTENT_LENGTH=25 * 1024 * 1024,
        MAX_BACKUP_CONTENT_LENGTH=2 * 1024 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=os.environ.get("MD_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=8 * 60 * 60,
        AUTH_DISABLED=False,
        HR_GOAL_WORKFLOW=True,
        HR_RETURN_AUTOMATION=os.environ.get("MD_HR_RETURN_AUTOMATION", "0") == "1",
        ANALYTICS_MIN_GROUP_SIZE=max(
            1, int(os.environ.get("MD_ANALYTICS_MIN_GROUP_SIZE", "5"))
        ),
    )
    from .organisation import load_organisation, validate_organisation
    app.config.update(load_organisation())
    if test_config:
        app.config.update(test_config)

    # Only historical database fixtures may opt out of the new schema.
    if not app.testing:
        app.config['HR_GOAL_WORKFLOW'] = True

    config_path = Path(os.environ.get("MD_WORD_CONFIG", "").strip() or str(Path(app.instance_path) / "word_config.json")).expanduser().resolve()
    app.config['WORD_CONFIG_PATH'] = str(config_path)
    app.config['WORD_CONFIG_LOADED'] = False
    app.config['WORD_CONFIG_ERROR'] = ''
    app.config['WORD_CONFIG_ENV_OVERRIDE'] = bool(os.environ.get('MD_WORD_CONFIG'))
    if "WORD_TEMPLATE_PATHS" not in app.config:
        from .services.word_packages import load_word_config
        try:
            app.config["WORD_TEMPLATE_PATHS"] = load_word_config(config_path)
            app.config['WORD_CONFIG_LOADED'] = config_path.is_file()
        except ValueError as exc:
            app.config["WORD_TEMPLATE_PATHS"] = {}
            app.config['WORD_CONFIG_ERROR'] = str(exc)
            app.logger.warning('%s', exc)

    validate_organisation(app.config)
    from .services.setup_settings import default_handoff_root, prepare_handoff
    if not app.config.get("DOSSIER_HANDOFF_ROOT"):
        app.config["DOSSIER_HANDOFF_ROOT"] = default_handoff_root(app.config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["STORAGE_ROOT"]).mkdir(parents=True, exist_ok=True)
    Path(app.config["BACKUP_ROOT"]).mkdir(parents=True, exist_ok=True)
    from .services.operations import backup_keep
    app.config["BACKUP_KEEP"] = backup_keep(app.config.get("BACKUP_KEEP"))
    # The robot input is an external integration, not the app's data store.
    # Keep its configured destination and let each handoff report its result.
    if not prepare_handoff(app.config):
        app.logger.warning('Roboterablage beim Start nicht erreichbar (%s): %s',
                           app.config['DOSSIER_HANDOFF_ROOT'], app.config['DOSSIER_HANDOFF_STARTUP_ERROR'])

    db.init_app(app)

    from .auth import bp as auth_bp, load_logged_in_user
    from .routes import bp

    from . import case_links, formatting, navigation
    formatting.register(app)
    app.jinja_env.globals.update(nav_areas=navigation.AREAS, nav_area=navigation.area, area_crumb=navigation.area_crumb, person_file_url=case_links.person_file)
    app.before_request(load_logged_in_user)
    app.register_blueprint(auth_bp)
    app.register_blueprint(bp)
    from .goal_routes import bp as goal_bp
    app.register_blueprint(goal_bp)
    from .part_routes import bp as part_bp
    app.register_blueprint(part_bp)
    from .case_decision_routes import bp as case_decision_bp
    app.register_blueprint(case_decision_bp)
    from .dispatch_stage_routes import bp as dispatch_stage_bp
    app.register_blueprint(dispatch_stage_bp)
    from .probation_request_routes import bp as probation_request_bp
    app.register_blueprint(probation_request_bp)
    from .year_end_routes import bp as year_end_bp
    app.register_blueprint(year_end_bp)
    from .export_routes import bp as export_bp
    app.register_blueprint(export_bp)
    from .sap_routes import bp as sap_bp
    app.register_blueprint(sap_bp)
    from .return_routes import bp as return_bp
    app.register_blueprint(return_bp)
    from .hr_routes import bp as hr_bp
    app.register_blueprint(hr_bp)
    from .redelivery_routes import bp as redelivery_bp
    app.register_blueprint(redelivery_bp)
    from .return_rule_routes import bp as return_rules_bp
    app.register_blueprint(return_rules_bp)
    from .reminder_batch_routes import bp as reminder_batches_bp
    app.register_blueprint(reminder_batches_bp)
    from .setup_routes import bp as setup_bp
    app.register_blueprint(setup_bp)

    @app.after_request
    def retain_action_filters(response):
        if request.method == 'POST' and response.status_code in (302,303) and request.referrer:
            from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
            source=urlsplit(request.referrer); target=urlsplit(response.headers.get('Location',''))
            if source.netloc == request.host and (not target.netloc or target.netloc==request.host) and source.path==target.path:
                params=dict(parse_qsl(target.query,keep_blank_values=True))
                allowed={'cycle_id','org_unit','event_type','status','q','kind','mail_q','mail_status','mail_page','pdf_q','pdf_status','pdf_page','page','workflow','unassigned'}
                for key,value in parse_qsl(source.query,keep_blank_values=True):
                    if key in allowed and key not in params:params[key]=value
                response.headers['Location']=urlunsplit((target.scheme,target.netloc,target.path,urlencode(params),target.fragment))
        return response

    @app.after_request
    def add_security_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; img-src 'self' data:; "
            "script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        if request.endpoint == 'goal_work.original':
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'
            response.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'self'"
        return response

    @app.context_processor
    def workflow_visibility():
        if app.config.get('HR_GOAL_WORKFLOW'):
            session.setdefault('goal_csrf',secrets.token_urlsafe(32))
        return {'goal_csrf_token':session.get('goal_csrf',''),
                'return_review_enabled':bool(app.config.get('HR_GOAL_WORKFLOW'))}

    from .services.mail_schedule import start_worker
    start_worker(app)

    return app
