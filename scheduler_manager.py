import os
import io
import sys
import json
import time
import traceback
import subprocess
import smtplib
import logging
from datetime import datetime
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from contextlib import redirect_stdout, redirect_stderr

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.job import Job
from sqlalchemy import and_

from models import db, Task, TaskExecution, TaskDependency, EnvironmentVariable

logger = logging.getLogger(__name__)


class OutputCapture:
    def __init__(self):
        self.lines = []

    def write(self, text):
        if text and text.strip():
            self.lines.append(text)

    def flush(self):
        pass

    def getvalue(self):
        return ''.join(self.lines)


class SchedulerManager:
    def __init__(self, app=None):
        self.app = app
        self.scheduler = None
        self._job_map = {}
        if app is not None:
            self.init_app(app)

    def init_app(self, app, load_tasks=True):
        self.app = app
        self.scheduler = BackgroundScheduler(timezone='UTC')
        self.scheduler.start()
        if load_tasks:
            with app.app_context():
                self._load_all_tasks()

    def load_all_tasks(self):
        with self.app.app_context():
            self._load_all_tasks()

    def _get_env_dict(self):
        result = {}
        try:
            envs = EnvironmentVariable.query.all()
            for env in envs:
                result[env.key] = env.value
        except Exception as e:
            logger.error(f"Error loading env vars: {e}")
        result.update(os.environ.copy())
        return result

    def _load_all_tasks(self):
        try:
            tasks = Task.query.filter_by(is_active=True).all()
            for task in tasks:
                if not task.is_paused:
                    self._add_job(task)
        except Exception as e:
            logger.error(f"Error loading tasks: {e}")

    def _get_job_id(self, task_id):
        return f"task_{task_id}"

    def _parse_cron_expression(self, expr):
        parts = expr.strip().split()
        if len(parts) < 5:
            raise ValueError(f"Invalid cron expression: {expr}. Need at least 5 fields.")
        mapping = {}
        field_names = ['minute', 'hour', 'day', 'month', 'day_of_week']
        for i, name in enumerate(field_names):
            if i < len(parts):
                mapping[name] = parts[i]
        if len(parts) >= 6:
            mapping['second'] = parts[5]
        return mapping

    def _add_job(self, task):
        job_id = self._get_job_id(task.id)
        if job_id in self._job_map:
            try:
                self.scheduler.remove_job(job_id)
            except Exception:
                pass

        try:
            if task.trigger_type == 'cron':
                if not task.cron_expression:
                    logger.warning(f"Task {task.name} has no cron expression, skipping")
                    return
                cron_params = self._parse_cron_expression(task.cron_expression)
                trigger = CronTrigger(**cron_params, timezone='UTC')
            elif task.trigger_type == 'interval':
                if not task.interval_seconds or task.interval_seconds <= 0:
                    logger.warning(f"Task {task.name} has invalid interval, skipping")
                    return
                trigger = IntervalTrigger(seconds=task.interval_seconds, timezone='UTC')
            else:
                logger.warning(f"Task {task.name} has unknown trigger type: {task.trigger_type}")
                return

            job = self.scheduler.add_job(
                self._execute_job_wrapper,
                trigger=trigger,
                id=job_id,
                args=[task.id, 'scheduler'],
                replace_existing=True,
                misfire_grace_time=3600,
                coalesce=True,
            )
            self._job_map[job_id] = job
            logger.info(f"Added job for task {task.name} ({job_id})")
        except Exception as e:
            logger.error(f"Failed to add job for task {task.name}: {e}")

    def add_task(self, task):
        if task.is_active and not task.is_paused:
            with self.app.app_context():
                self._add_job(task)

    def update_task(self, task):
        job_id = self._get_job_id(task.id)
        if job_id in self._job_map:
            try:
                self.scheduler.remove_job(job_id)
            except Exception:
                pass
            del self._job_map[job_id]
        if task.is_active and not task.is_paused:
            with self.app.app_context():
                self._add_job(task)

    def remove_task(self, task_id):
        job_id = self._get_job_id(task_id)
        if job_id in self._job_map:
            try:
                self.scheduler.remove_job(job_id)
            except Exception:
                pass
            del self._job_map[job_id]

    def pause_task(self, task_id):
        job_id = self._get_job_id(task_id)
        if job_id in self._job_map:
            try:
                self.scheduler.pause_job(job_id)
            except Exception:
                pass

    def resume_task(self, task_id):
        job_id = self._get_job_id(task_id)
        if job_id in self._job_map:
            try:
                self.scheduler.resume_job(job_id)
            except Exception:
                pass
        else:
            with self.app.app_context():
                task = db.session.get(Task, task_id)
                if task:
                    self._add_job(task)

    def trigger_task(self, task_id, triggered_by='manual'):
        with self.app.app_context():
            task = db.session.get(Task, task_id)
            if not task:
                raise ValueError(f"Task {task_id} not found")
            self._execute_job_wrapper(task_id, triggered_by)

    def _execute_job_wrapper(self, task_id, triggered_by='scheduler'):
        with self.app.app_context():
            try:
                task = db.session.get(Task, task_id)
                if not task:
                    logger.error(f"Task {task_id} not found during execution")
                    return

                execution = TaskExecution(
                    task_id=task_id,
                    start_time=datetime.utcnow(),
                    status='running',
                    triggered_by=triggered_by,
                )
                db.session.add(execution)
                db.session.commit()

                success = False
                output = ''
                retry_attempt = 0
                max_retries = task.retry_count or 0

                while retry_attempt <= max_retries:
                    if retry_attempt > 0:
                        time.sleep(task.retry_delay_seconds or 60)
                        execution = TaskExecution(
                            task_id=task_id,
                            start_time=datetime.utcnow(),
                            status='running',
                            triggered_by=triggered_by,
                            retry_attempt=retry_attempt,
                        )
                        db.session.add(execution)
                        db.session.commit()

                    try:
                        output = self._execute_task_code(task)
                        execution.status = 'success'
                        success = True
                        break
                    except Exception as e:
                        output = f"Error: {str(e)}\n{traceback.format_exc()}"
                        execution.status = 'failed'
                        logger.error(f"Task {task.name} attempt {retry_attempt} failed: {e}")
                        retry_attempt += 1

                execution.end_time = datetime.utcnow()
                execution.output = output
                db.session.commit()

                if success and task.notify_on_success:
                    self._send_notification(task, execution, True)
                if not success and task.notify_on_failure:
                    self._send_notification(task, execution, False)

                if success:
                    self._trigger_dependent_tasks(task_id)

            except Exception as e:
                logger.error(f"Critical error executing task {task_id}: {e}")
                try:
                    execution.status = 'failed'
                    execution.end_time = datetime.utcnow()
                    execution.output = f"Critical error: {str(e)}\n{traceback.format_exc()}"
                    db.session.commit()
                except Exception:
                    db.session.rollback()

    def _execute_task_code(self, task):
        env_vars = self._get_env_dict()
        output_capture = OutputCapture()

        if task.task_type == 'expression':
            stdout_backup = sys.stdout
            stderr_backup = sys.stderr
            old_env = os.environ.copy()
            try:
                os.environ.update(env_vars)
                sys.stdout = output_capture
                sys.stderr = output_capture
                exec_globals = {
                    '__builtins__': __builtins__,
                    'os': os,
                    'sys': sys,
                    'json': json,
                    'datetime': datetime,
                    'print': print,
                }
                code = task.code.strip()
                if not code:
                    pass
                elif '\n' not in code and ';' not in code and '=' not in code and not code.startswith(('def ', 'class ', 'import ', 'from ')):
                    try:
                        result = eval(code, exec_globals)
                        if result is not None:
                            print(result)
                    except SyntaxError:
                        exec(code, exec_globals)
                else:
                    exec(code, exec_globals)
            finally:
                sys.stdout = stdout_backup
                sys.stderr = stderr_backup
                os.environ.clear()
                os.environ.update(old_env)

        elif task.task_type == 'command':
            try:
                completed = subprocess.run(
                    task.code,
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=3600,
                    env={**os.environ.copy(), **env_vars},
                )
                if completed.stdout:
                    output_capture.write(completed.stdout)
                if completed.stderr:
                    output_capture.write(completed.stderr)
                if completed.returncode != 0:
                    raise RuntimeError(f"Command failed with exit code {completed.returncode}")
            except subprocess.TimeoutExpired:
                raise RuntimeError("Command timed out after 3600 seconds")
        else:
            raise ValueError(f"Unknown task type: {task.task_type}")

        return output_capture.getvalue()

    def _trigger_dependent_tasks(self, completed_task_id):
        try:
            dependents = TaskDependency.query.filter_by(depends_on_id=completed_task_id).all()
            for dep in dependents:
                task = db.session.get(Task, dep.task_id)
                if task and task.is_active and not task.is_paused:
                    all_deps_met = True
                    deps = TaskDependency.query.filter_by(task_id=task.id).all()
                    for d in deps:
                        last_exec = TaskExecution.query.filter_by(
                            task_id=d.depends_on_id,
                            status='success'
                        ).order_by(TaskExecution.end_time.desc()).first()
                        if not last_exec:
                            all_deps_met = False
                            break
                        dep_task = db.session.get(Task, completed_task_id)
                        this_exec = TaskExecution.query.filter_by(
                            task_id=completed_task_id,
                            status='success'
                        ).order_by(TaskExecution.end_time.desc()).first()
                        if last_exec.end_time < (this_exec.end_time if this_exec else datetime.min):
                            all_deps_met = False
                            break
                    if all_deps_met:
                        logger.info(f"Triggering dependent task {task.name} after dependency success")
                        self.scheduler.add_job(
                            self._execute_job_wrapper,
                            trigger=DateTrigger(run_date=datetime.utcnow()),
                            args=[task.id, f'dependency_of_task_{completed_task_id}'],
                            misfire_grace_time=3600,
                        )
        except Exception as e:
            logger.error(f"Error triggering dependent tasks: {e}")

    def _send_notification(self, task, execution, success):
        if not task.notification_emails:
            return

        emails = [e.strip() for e in task.notification_emails.split(',') if e.strip()]
        if not emails:
            return

        subject = f"[Task {'SUCCESS' if success else 'FAILED'}] {task.name}"
        status_text = 'succeeded' if success else 'failed'
        body = f"""
Task Execution Report
=====================

Task Name: {task.name}
Task ID: {task.id}
Status: {'SUCCESS' if success else 'FAILED'}
Start Time: {execution.start_time.isoformat() if execution.start_time else 'N/A'} UTC
End Time: {execution.end_time.isoformat() if execution.end_time else 'N/A'} UTC
Duration: {((execution.end_time - execution.start_time).total_seconds() if execution.start_time and execution.end_time else 0):.2f} seconds
Retry Attempt: {execution.retry_attempt}
Triggered By: {execution.triggered_by}

Output Log:
{execution.output[:2000]}
{'... (truncated)' if len(execution.output) > 2000 else ''}
"""

        for email in emails:
            try:
                self._send_email(email, subject, body)
            except Exception as e:
                logger.error(f"Failed to send notification to {email}: {e}")

    def _send_email(self, to_email, subject, body):
        config = self.app.config
        server = config.get('MAIL_SERVER')
        port = config.get('MAIL_PORT', 587)
        username = config.get('MAIL_USERNAME')
        password = config.get('MAIL_PASSWORD')
        sender = config.get('MAIL_DEFAULT_SENDER', 'noreply@example.com')

        if not server or not username:
            logger.warning(f"Mail not configured, skipping email to {to_email}. Subject: {subject}")
            return

        msg = MIMEMultipart()
        msg['From'] = sender
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))

        try:
            with smtplib.SMTP(server, port, timeout=30) as smtp:
                if config.get('MAIL_USE_TLS', True):
                    smtp.starttls()
                if username and password:
                    smtp.login(username, password)
                smtp.sendmail(sender, [to_email], msg.as_string())
            logger.info(f"Notification email sent to {to_email}")
        except Exception as e:
            logger.error(f"SMTP error sending to {to_email}: {e}")
            raise

    def get_status(self):
        jobs = self.scheduler.get_jobs()
        running_jobs = [j for j in jobs if j.next_run_time is not None]
        paused_jobs = []
        for j in jobs:
            if j.next_run_time is None:
                paused_jobs.append(j)
        return {
            'scheduler_running': self.scheduler.running,
            'total_jobs': len(jobs),
            'active_jobs': len(running_jobs),
            'paused_jobs': len(paused_jobs),
            'job_details': [
                {
                    'id': j.id,
                    'name': j.name,
                    'next_run_time': j.next_run_time.isoformat() if j.next_run_time else None,
                    'trigger': str(j.trigger),
                }
                for j in jobs
            ]
        }
