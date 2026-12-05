"""Flask 应用工厂。"""
from __future__ import annotations

import json
import logging
import os

from flask import Flask, g, jsonify, render_template, request

from . import config, db
from .services import question_bank

log = logging.getLogger("toefl")


def get_conn():
    if "conn" not in g:
        g.conn = db.connect()
    return g.conn


def json_error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def ok(payload=None, **extra):
    body = {"ok": True}
    if payload is not None:
        body.update(payload if isinstance(payload, dict) else {"data": payload})
    body.update(extra)
    return jsonify(body)


def create_app(init_bank: bool = True) -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["JSON_AS_ASCII"] = False
    app.json.ensure_ascii = False

    db.ensure_dirs()

    if init_bank:
        conn = db.connect()
        try:
            db.init_db(conn)
            stats = question_bank.import_bank(conn)
            log.info("题库就绪: %s", stats)
        finally:
            conn.close()

    from .routes import api, api_attempts, media, pages, recordings

    app.register_blueprint(pages.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(api_attempts.bp)
    app.register_blueprint(media.bp)
    app.register_blueprint(recordings.bp)

    @app.teardown_appcontext
    def _close_conn(exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    @app.context_processor
    def _inject():
        return {"app_version": "1.0.0"}

    @app.errorhandler(404)
    def _404(err):
        if request.path.startswith("/api/"):
            return json_error("资源不存在", 404)
        return render_template("error.html", code=404, message="页面不存在"), 404

    @app.errorhandler(500)
    def _500(err):  # pragma: no cover
        log.exception("server error")
        if request.path.startswith("/api/"):
            return json_error("服务器内部错误", 500)
        return render_template("error.html", code=500, message="服务器内部错误"), 500

    return app


def main() -> None:  # pragma: no cover - 由 start.sh / flask run 触发
    cfg = config.app_config()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = create_app()
    app.run(host=cfg.get("host", "127.0.0.1"), port=int(cfg.get("port", 8080)),
            debug=False, threaded=True, use_reloader=False)