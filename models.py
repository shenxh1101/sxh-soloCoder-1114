from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Text

db = SQLAlchemy()


class Task(db.Model):
    __tablename__ = 'tasks'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False, unique=True)
    description = db.Column(db.String(500), default='')
    task_type = db.Column(db.String(20), nullable=False, default='expression')
    code = db.Column(Text, nullable=False)
    trigger_type = db.Column(db.String(20), nullable=False, default='cron')
    cron_expression = db.Column(db.String(100), default='')
    interval_seconds = db.Column(db.Integer, default=0)
    is_paused = db.Column(db.Boolean, default=False)
    is_active = db.Column(db.Boolean, default=True)
    retry_count = db.Column(db.Integer, default=0)
    retry_delay_seconds = db.Column(db.Integer, default=60)
    notify_on_success = db.Column(db.Boolean, default=False)
    notify_on_failure = db.Column(db.Boolean, default=True)
    notification_emails = db.Column(db.String(500), default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    executions = db.relationship('TaskExecution', backref='task',
                                 cascade='all, delete-orphan', lazy='dynamic')
    dependencies = db.relationship('TaskDependency',
                                   foreign_keys='TaskDependency.task_id',
                                   backref='task', cascade='all, delete-orphan', lazy='dynamic')
    dependents = db.relationship('TaskDependency',
                                 foreign_keys='TaskDependency.depends_on_id',
                                 backref='depends_on_task', cascade='all, delete-orphan', lazy='dynamic')

    def to_dict(self, include_executions=False):
        data = {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'task_type': self.task_type,
            'code': self.code,
            'trigger_type': self.trigger_type,
            'cron_expression': self.cron_expression,
            'interval_seconds': self.interval_seconds,
            'is_paused': self.is_paused,
            'is_active': self.is_active,
            'retry_count': self.retry_count,
            'retry_delay_seconds': self.retry_delay_seconds,
            'notify_on_success': self.notify_on_success,
            'notify_on_failure': self.notify_on_failure,
            'notification_emails': self.notification_emails,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'dependencies': [d.depends_on_id for d in self.dependencies],
        }
        if include_executions:
            data['last_executions'] = [e.to_dict() for e in
                                       self.executions.order_by(TaskExecution.start_time.desc()).limit(10)]
        return data

    def to_backup_dict(self):
        return {
            'name': self.name,
            'description': self.description,
            'task_type': self.task_type,
            'code': self.code,
            'trigger_type': self.trigger_type,
            'cron_expression': self.cron_expression,
            'interval_seconds': self.interval_seconds,
            'is_paused': self.is_paused,
            'is_active': self.is_active,
            'retry_count': self.retry_count,
            'retry_delay_seconds': self.retry_delay_seconds,
            'notify_on_success': self.notify_on_success,
            'notify_on_failure': self.notify_on_failure,
            'notification_emails': self.notification_emails,
            'dependencies': [dep.depends_on_task.name for dep in self.dependencies],
        }


class TaskExecution(db.Model):
    __tablename__ = 'task_executions'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('tasks.id'), nullable=False)
    start_time = db.Column(db.DateTime, default=datetime.utcnow)
    end_time = db.Column(db.DateTime)
    status = db.Column(db.String(20), default='running')
    output = db.Column(Text, default='')
    retry_attempt = db.Column(db.Integer, default=0)
    triggered_by = db.Column(db.String(50), default='scheduler')

    def to_dict(self):
        duration = None
        if self.start_time and self.end_time:
            duration = (self.end_time - self.start_time).total_seconds()
        output_preview = self.output
        if output_preview and len(output_preview) > 1000:
            output_preview = output_preview[:1000] + '... (truncated)'
        return {
            'id': self.id,
            'task_id': self.task_id,
            'task_name': self.task.name if self.task else '',
            'start_time': self.start_time.isoformat() if self.start_time else None,
            'end_time': self.end_time.isoformat() if self.end_time else None,
            'duration_seconds': duration,
            'status': self.status,
            'output': output_preview,
            'output_full': self.output,
            'retry_attempt': self.retry_attempt,
            'triggered_by': self.triggered_by,
        }


class TaskDependency(db.Model):
    __tablename__ = 'task_dependencies'

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('tasks.id'), nullable=False)
    depends_on_id = db.Column(db.Integer, db.ForeignKey('tasks.id'), nullable=False)

    __table_args__ = (
        db.UniqueConstraint('task_id', 'depends_on_id', name='_task_dependency_uc'),
    )


class EnvironmentVariable(db.Model):
    __tablename__ = 'environment_variables'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(200), nullable=False, unique=True)
    value = db.Column(db.String(1000), default='')
    description = db.Column(db.String(500), default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'key': self.key,
            'value': self.value,
            'description': self.description,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }

    def to_backup_dict(self):
        return {
            'key': self.key,
            'value': self.value,
            'description': self.description,
        }
