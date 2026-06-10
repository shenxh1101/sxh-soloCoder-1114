import logging
from flask import Flask

from config import Config
from models import db
from scheduler_manager import SchedulerManager
from routes.web_routes import web_bp, init_scheduler as init_web_scheduler
from routes.api_routes import api_bp, init_scheduler as init_api_scheduler

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

scheduler = SchedulerManager()


def create_app(config_class=Config):
    app = Flask(__name__,
                template_folder='templates',
                static_folder='static')
    app.config.from_object(config_class)

    db.init_app(app)
    scheduler.init_app(app, load_tasks=False)

    init_web_scheduler(scheduler)
    init_api_scheduler(scheduler)

    app.register_blueprint(web_bp, url_prefix='/')
    app.register_blueprint(api_bp, url_prefix='/api')

    with app.app_context():
        db.create_all()
        scheduler.load_all_tasks()
        logger.info("Database tables initialized")

    @app.teardown_appcontext
    def shutdown_session(exception=None):
        db.session.remove()

    return app


app = create_app()

if __name__ == '__main__':
    logger.info("Starting Flask Task Scheduler Dashboard")
    logger.info("Web UI: http://127.0.0.1:5000/")
    logger.info("API Docs: http://127.0.0.1:5000/api/status")
    try:
        app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=False)
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down scheduler...")
        if scheduler.scheduler and scheduler.scheduler.running:
            scheduler.scheduler.shutdown()
