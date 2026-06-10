import io
import json
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response, send_file

from models import db, Task, TaskExecution, TaskDependency, EnvironmentVariable
from scheduler_manager import SchedulerManager

web_bp = Blueprint('web', __name__)

scheduler = None


def init_scheduler(sched):
    global scheduler
    scheduler = sched


@web_bp.route('/')
def dashboard():
    scheduler_status = scheduler.get_status() if scheduler else {'scheduler_running': False, 'total_jobs': 0, 'active_jobs': 0, 'paused_jobs': 0, 'job_details': []}

    total_tasks = Task.query.count()
    active_count = Task.query.filter_by(is_active=True, is_paused=False).count()
    paused_count = Task.query.filter(Task.is_active == True, Task.is_paused == True).count()

    since = datetime.utcnow() - timedelta(hours=24)
    failed_recent = TaskExecution.query.filter(
        TaskExecution.status == 'failed',
        TaskExecution.start_time >= since
    ).count()

    status = {
        'total_tasks': total_tasks,
        'active_jobs': active_count,
        'paused_jobs': paused_count,
        'failed_recent': failed_recent,
    }

    recent_executions = TaskExecution.query.order_by(
        TaskExecution.start_time.desc()
    ).limit(20).all()

    return render_template('dashboard.html',
                           scheduler_status=scheduler_status,
                           status=status,
                           recent_executions=recent_executions)


@web_bp.route('/tasks')
def tasks():
    tasks = Task.query.order_by(Task.created_at.desc()).all()
    all_tasks_list = Task.query.order_by(Task.name).all()
    return render_template('tasks.html', tasks=tasks, all_tasks_list=all_tasks_list)


@web_bp.route('/executions')
def executions():
    page = request.args.get('page', 1, type=int)
    per_page = 30
    task_id = request.args.get('task_id', type=int)
    status_filter = request.args.get('status', '')

    query = TaskExecution.query
    selected_task_name = ''

    if task_id:
        query = query.filter_by(task_id=task_id)
        task = Task.query.get(task_id)
        if task:
            selected_task_name = task.name

    if status_filter:
        query = query.filter_by(status=status_filter)

    pagination = query.order_by(TaskExecution.start_time.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return render_template('executions.html',
                           executions=pagination.items,
                           pagination=pagination,
                           selected_task_id=task_id,
                           selected_task_name=selected_task_name,
                           status_filter=status_filter)


@web_bp.route('/env')
def env_vars():
    env_vars = EnvironmentVariable.query.order_by(EnvironmentVariable.key).all()
    return render_template('env.html', env_vars=env_vars)


@web_bp.route('/backup')
def backup():
    tasks_data = []
    for task in Task.query.order_by(Task.name).all():
        tasks_data.append(task.to_backup_dict())
    envs_data = []
    for env in EnvironmentVariable.query.order_by(EnvironmentVariable.key).all():
        envs_data.append(env.to_backup_dict())
    backup_data = {
        'version': '1.0',
        'exported_at': datetime.utcnow().isoformat(),
        'tasks': tasks_data,
        'environment_variables': envs_data,
    }
    preview_json = json.dumps(backup_data, indent=2, ensure_ascii=False)
    return render_template('backup.html', preview_json=preview_json)


@web_bp.route('/backup/export', methods=['POST'])
def backup_export():
    include_tasks = 'include_tasks' in request.form
    include_env = 'include_env' in request.form

    backup_data = {
        'version': '1.0',
        'exported_at': datetime.utcnow().isoformat(),
    }

    if include_tasks:
        tasks_data = []
        for task in Task.query.order_by(Task.name).all():
            tasks_data.append(task.to_backup_dict())
        backup_data['tasks'] = tasks_data

    if include_env:
        envs_data = []
        for env in EnvironmentVariable.query.order_by(EnvironmentVariable.key).all():
            envs_data.append(env.to_backup_dict())
        backup_data['environment_variables'] = envs_data

    json_str = json.dumps(backup_data, indent=2, ensure_ascii=False)
    filename = f"scheduler_backup_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.json"

    buf = io.BytesIO(json_str.encode('utf-8'))
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=filename,
        mimetype='application/json'
    )


@web_bp.route('/backup/import', methods=['POST'])
def backup_import():
    clear_existing = 'clear_existing' in request.form
    skip_errors = 'skip_errors' in request.form

    if 'file' not in request.files:
        flash('未选择文件', 'error')
        return redirect(url_for('web.backup'))

    file = request.files['file']
    if not file.filename:
        flash('未选择文件', 'error')
        return redirect(url_for('web.backup'))

    try:
        content = file.read().decode('utf-8')
        data = json.loads(content)
    except Exception as e:
        flash(f'文件解析失败: {str(e)}', 'error')
        return redirect(url_for('web.backup'))

    imported_tasks = 0
    imported_envs = 0
    errors = []

    try:
        if clear_existing:
            TaskDependency.query.delete()
            TaskExecution.query.delete()
            EnvironmentVariable.query.delete()
            Task.query.delete()
            db.session.commit()
            for job_id in list(scheduler._job_map.keys()):
                try:
                    scheduler.scheduler.remove_job(job_id)
                except Exception:
                    pass
            scheduler._job_map.clear()

        task_name_to_id = {}
        for t in Task.query.all():
            task_name_to_id[t.name] = t.id

        if 'tasks' in data:
            dep_map = {}
            for task_data in data['tasks']:
                try:
                    name = task_data.get('name', '').strip()
                    if not name:
                        continue

                    existing = Task.query.filter_by(name=name).first()
                    deps = task_data.get('dependencies', []) or []

                    if existing:
                        task = existing
                        task.description = task_data.get('description', '')
                        task.task_type = task_data.get('task_type', 'expression')
                        task.code = task_data.get('code', '')
                        task.trigger_type = task_data.get('trigger_type', 'cron')
                        task.cron_expression = task_data.get('cron_expression', '')
                        task.interval_seconds = task_data.get('interval_seconds', 0)
                        task.is_paused = task_data.get('is_paused', False)
                        task.is_active = task_data.get('is_active', True)
                        task.retry_count = task_data.get('retry_count', 0)
                        task.retry_delay_seconds = task_data.get('retry_delay_seconds', 60)
                        task.notify_on_success = task_data.get('notify_on_success', False)
                        task.notify_on_failure = task_data.get('notify_on_failure', True)
                        task.notification_emails = task_data.get('notification_emails', '')
                    else:
                        task = Task(
                            name=name,
                            description=task_data.get('description', ''),
                            task_type=task_data.get('task_type', 'expression'),
                            code=task_data.get('code', ''),
                            trigger_type=task_data.get('trigger_type', 'cron'),
                            cron_expression=task_data.get('cron_expression', ''),
                            interval_seconds=task_data.get('interval_seconds', 0),
                            is_paused=task_data.get('is_paused', False),
                            is_active=task_data.get('is_active', True),
                            retry_count=task_data.get('retry_count', 0),
                            retry_delay_seconds=task_data.get('retry_delay_seconds', 60),
                            notify_on_success=task_data.get('notify_on_success', False),
                            notify_on_failure=task_data.get('notify_on_failure', True),
                            notification_emails=task_data.get('notification_emails', ''),
                        )
                        db.session.add(task)
                    db.session.flush()
                    task_name_to_id[name] = task.id
                    dep_map[task.id] = deps
                    imported_tasks += 1

                    scheduler.remove_task(task.id)
                    scheduler.update_task(task)

                except Exception as e:
                    errors.append(f"任务 [{task_data.get('name', '?')}]: {str(e)}")
                    if not skip_errors:
                        db.session.rollback()
                        flash(f'导入失败: {errors[-1]}', 'error')
                        return redirect(url_for('web.backup'))

            db.session.commit()

            for task_id, dep_names in dep_map.items():
                TaskDependency.query.filter_by(task_id=task_id).delete()
                for dep_name in dep_names:
                    if dep_name in task_name_to_id:
                        dep_id = task_name_to_id[dep_name]
                        if dep_id != task_id:
                            exists = TaskDependency.query.filter_by(
                                task_id=task_id, depends_on_id=dep_id
                            ).first()
                            if not exists:
                                db.session.add(TaskDependency(
                                    task_id=task_id, depends_on_id=dep_id
                                ))
            db.session.commit()

        if 'environment_variables' in data:
            for env_data in data['environment_variables']:
                try:
                    key = env_data.get('key', '').strip()
                    if not key:
                        continue
                    existing = EnvironmentVariable.query.filter_by(key=key).first()
                    if existing:
                        existing.value = env_data.get('value', '')
                        existing.description = env_data.get('description', '')
                    else:
                        db.session.add(EnvironmentVariable(
                            key=key,
                            value=env_data.get('value', ''),
                            description=env_data.get('description', ''),
                        ))
                    imported_envs += 1
                except Exception as e:
                    errors.append(f"环境变量 [{env_data.get('key', '?')}]: {str(e)}")
                    if not skip_errors:
                        db.session.rollback()
                        flash(f'导入失败: {errors[-1]}', 'error')
                        return redirect(url_for('web.backup'))
            db.session.commit()

        msg = f"导入成功: {imported_tasks} 个任务, {imported_envs} 个环境变量"
        if errors:
            msg += f" (跳过 {len(errors)} 个错误)"
        flash(msg, 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'导入失败: {str(e)}', 'error')

    return redirect(url_for('web.backup'))
