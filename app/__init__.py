import os

from flask import Flask

from .db import init_app


def _fmt_num(value, digits=None):
    """Format numbers for option labels; pass typed strings through.

    A 400 echo can feed a non-numeric draft (e.g. "abc") into the template,
    where ``'%.2f'|format(...)`` would raise; labels just show the raw draft.
    """
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if digits is not None:
        return f"{number:.{digits}f}"
    return f"{number:g}"


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        DATABASE=os.environ.get("WINDCHIME_DB", os.path.join(app.instance_path, "windchime.sqlite3")),
        SECRET_KEY=os.environ.get("WINDCHIME_SECRET", "dev-only-secret"),
    )
    if test_config:
        app.config.update(test_config)

    app.jinja_env.filters["fmt_num"] = _fmt_num

    os.makedirs(app.instance_path, exist_ok=True)
    init_app(app)

    from .routes import bp

    app.register_blueprint(bp)
    return app
