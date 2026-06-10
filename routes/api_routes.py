import json
from datetime import datetime
from flask import Blueprint, request, jsonify

from models import db, Task, TaskExecution, TaskDependency, EnvironmentVariable
from scheduler_manager import SchedulerManager

api_bp = Blueprint('api', __name__)

scheduler = None


def init_scheduler(sched):
    global scheduler
    scheduler = sched


def success_response(data=None, message='Success', status_code=200):
    return jsonify({'success': True, 'message': message, 'data': data}), status_code


def error_response(message='Error', status_code=400, errors=None):
    resp = {'success': False, 'message': message}
    if errors:
        resp['errors'] = errors
    return jsonify(resp), status_code


@api_bp.route('/status', methods=['GET'])
def get_status():
    status = scheduler.get_status() if scheduler else {'scheduler_running': False, 'total_jobs': 0}
    return success_response(status)


@api_bp.route('/tasks', methods=['GET'])
def list_tasks():
    tasks = Task.query.order_by(Task.created_at.desc()).all()
    data = [t.to_dict(include_executions=True) for t in tasks]
    return success_response(data)


@api_bp.route('/tasks/<int:task_id>', methods=['GET'])
def get_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)
    return success_response(task.to_dict(include_executions=True))


@api_bp.route('/tasks', methods=['POST'])
def create_task():
    data = request.get_json(silent=True) or {}
    required = ['name', 'code']
    missing = [f for f in required if not data.get(f)]
    if missing:
        return error_response(f'缺少必要字段: {", ".join(missing)}')

    name = data['name'].strip()
    if Task.query.filter_by(name=name).first():
        return error_response(f'任务名称「{name}」已存在')

    trigger_type = data.get('trigger_type', 'cron')
    if trigger_type == 'cron' and not data.get('cron_expression'):
        return error_response('Cron 触发方式需要提供 cron_expression')
    if trigger_type == 'interval' and not (data.get('interval_seconds') and int(data['interval_seconds']) > 0):
        return error_response('间隔触发方式需要提供有效的 interval_seconds (> 0)')

    try:
        task = Task(
            name=name,
            description=data.get('description', ''),
            task_type=data.get('task_type', 'expression'),
            code=data['code'],
            trigger_type=trigger_type,
            cron_expression=data.get('cron_expression', '') or '',
            interval_seconds=int(data.get('interval_seconds', 0) or 0),
            is_paused=bool(data.get('is_paused', False)),
            is_active=bool(data.get('is_active', True)),
            retry_count=int(data.get('retry_count', 0) or 0),
            retry_delay_seconds=int(data.get('retry_delay_seconds', 60) or 60),
            notify_on_success=bool(data.get('notify_on_success', False)),
            notify_on_failure=bool(data.get('notify_on_failure', True)),
            notification_emails=data.get('notification_emails', '') or '',
        )
        db.session.add(task)
        db.session.flush()

        dep_ids = data.get('dependencies', []) or []
        for dep_id in dep_ids:
            if dep_id == task.id:
                continue
            if Task.query.get(dep_id):
                exists = TaskDependency.query.filter_by(
                    task_id=task.id, depends_on_id=dep_id
                ).first()
                if not exists:
                    db.session.add(TaskDependency(
                        task_id=task.id, depends_on_id=dep_id
                    ))

        db.session.commit()
        scheduler.add_task(task)
        return success_response(task.to_dict(), '任务创建成功', 201)

    except Exception as e:
        db.session.rollback()
        return error_response(f'创建任务失败: {str(e)}', 500)


@api_bp.route('/tasks/<int:task_id>', methods=['PUT'])
def update_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)

    data = request.get_json(silent=True) or {}

    if 'name' in data and data['name']:
        new_name = data['name'].strip()
        existing = Task.query.filter_by(name=new_name).first()
        if existing and existing.id != task_id:
            return error_response(f'任务名称「{new_name}」已存在')
        task.name = new_name

    if 'description' in data:
        task.description = data.get('description', '')
    if 'task_type' in data:
        task.task_type = data['task_type']
    if 'code' in data:
        task.code = data['code']
    if 'trigger_type' in data:
        task.trigger_type = data['trigger_type']
    if 'cron_expression' in data:
        task.cron_expression = data.get('cron_expression', '') or ''
    if 'interval_seconds' in data:
        task.interval_seconds = int(data.get('interval_seconds', 0) or 0)
    if 'is_paused' in data:
        task.is_paused = bool(data['is_paused'])
    if 'is_active' in data:
        task.is_active = bool(data['is_active'])
    if 'retry_count' in data:
        task.retry_count = int(data.get('retry_count', 0) or 0)
    if 'retry_delay_seconds' in data:
        task.retry_delay_seconds = int(data.get('retry_delay_seconds', 60) or 60)
    if 'notify_on_success' in data:
        task.notify_on_success = bool(data['notify_on_success'])
    if 'notify_on_failure' in data:
        task.notify_on_failure = bool(data['notify_on_failure'])
    if 'notification_emails' in data:
        task.notification_emails = data.get('notification_emails', '') or ''

    task.updated_at = datetime.utcnow()

    if 'dependencies' in data:
        TaskDependency.query.filter_by(task_id=task.id).delete()
        dep_ids = data.get('dependencies', []) or []
        for dep_id in dep_ids:
            try:
                dep_id_int = int(dep_id)
            except (ValueError, TypeError):
                continue
            if dep_id_int == task.id:
                continue
            if Task.query.get(dep_id_int):
                exists = TaskDependency.query.filter_by(
                    task_id=task.id, depends_on_id=dep_id_int
                ).first()
                if not exists:
                    db.session.add(TaskDependency(
                        task_id=task.id, depends_on_id=dep_id_int
                    ))

    try:
        db.session.commit()
        scheduler.update_task(task)
        return success_response(task.to_dict(), '任务更新成功')
    except Exception as e:
        db.session.rollback()
        return error_response(f'更新任务失败: {str(e)}', 500)


@api_bp.route('/tasks/<int:task_id>', methods=['DELETE'])
def delete_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)
    try:
        scheduler.remove_task(task_id)
        TaskDependency.query.filter(
            (TaskDependency.task_id == task_id) |
            (TaskDependency.depends_on_id == task_id)
        ).delete()
        db.session.delete(task)
        db.session.commit()
        return success_response(None, '任务删除成功')
    except Exception as e:
        db.session.rollback()
        return error_response(f'删除任务失败: {str(e)}', 500)


@api_bp.route('/tasks/<int:task_id>/trigger', methods=['POST'])
def trigger_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)
    try:
        data = request.get_json(silent=True) or {}
        triggered_by = data.get('triggered_by', 'api')
        scheduler.trigger_task(task_id, triggered_by=triggered_by)
        return success_response(None, f'任务「{task.name}」已触发执行')
    except Exception as e:
        return error_response(f'触发任务失败: {str(e)}', 500)


@api_bp.route('/tasks/<int:task_id>/pause', methods=['POST'])
def pause_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)
    try:
        task.is_paused = True
        task.updated_at = datetime.utcnow()
        db.session.commit()
        scheduler.pause_task(task_id)
        return success_response(task.to_dict(), '任务已暂停')
    except Exception as e:
        db.session.rollback()
        return error_response(f'暂停任务失败: {str(e)}', 500)


@api_bp.route('/tasks/<int:task_id>/resume', methods=['POST'])
def resume_task(task_id):
    task = Task.query.get(task_id)
    if not task:
        return error_response('任务不存在', 404)
    try:
        task.is_paused = False
        task.updated_at = datetime.utcnow()
        db.session.commit()
        scheduler.resume_task(task_id)
        return success_response(task.to_dict(), '任务已恢复')
    except Exception as e:
        db.session.rollback()
        return error_response(f'恢复任务失败: {str(e)}', 500)


@api_bp.route('/executions', methods=['GET'])
def list_executions():
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 50, type=int), 200)
    task_id = request.args.get('task_id', type=int)
    status = request.args.get('status')

    query = TaskExecution.query
    if task_id:
        query = query.filter_by(task_id=task_id)
    if status:
        query = query.filter_by(status=status)

    pagination = query.order_by(TaskExecution.start_time.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    data = [e.to_dict() for e in pagination.items]
    return success_response({
        'items': data,
        'page': pagination.page,
        'pages': pagination.pages,
        'per_page': per_page,
        'total': pagination.total,
    })


@api_bp.route('/executions/<int:exec_id>', methods=['GET'])
def get_execution(exec_id):
    execution = TaskExecution.query.get(exec_id)
    if not execution:
        return error_response('执行记录不存在', 404)
    return success_response(execution.to_dict())


@api_bp.route('/env', methods=['GET'])
def list_env():
    envs = EnvironmentVariable.query.order_by(EnvironmentVariable.key).all()
    data = [e.to_dict() for e in envs]
    return success_response(data)


@api_bp.route('/env/<int:env_id>', methods=['GET'])
def get_env(env_id):
    env = EnvironmentVariable.query.get(env_id)
    if not env:
        return error_response('环境变量不存在', 404)
    return success_response(env.to_dict())


@api_bp.route('/env', methods=['POST'])
def create_env():
    data = request.get_json(silent=True) or {}
    if not data.get('key'):
        return error_response('缺少 key 字段')

    key = data['key'].strip()
    if EnvironmentVariable.query.filter_by(key=key).first():
        return error_response(f'环境变量「{key}」已存在')

    try:
        env = EnvironmentVariable(
            key=key,
            value=data.get('value', '') or '',
            description=data.get('description', '') or '',
        )
        db.session.add(env)
        db.session.commit()
        return success_response(env.to_dict(), '环境变量创建成功', 201)
    except Exception as e:
        db.session.rollback()
        return error_response(f'创建环境变量失败: {str(e)}', 500)


@api_bp.route('/env/<int:env_id>', methods=['PUT'])
def update_env(env_id):
    env = EnvironmentVariable.query.get(env_id)
    if not env:
        return error_response('环境变量不存在', 404)

    data = request.get_json(silent=True) or {}
    if 'value' in data:
        env.value = data.get('value', '') or ''
    if 'description' in data:
        env.description = data.get('description', '') or ''
    env.updated_at = datetime.utcnow()

    try:
        db.session.commit()
        return success_response(env.to_dict(), '环境变量更新成功')
    except Exception as e:
        db.session.rollback()
        return error_response(f'更新环境变量失败: {str(e)}', 500)


@api_bp.route('/env/<int:env_id>', methods=['DELETE'])
def delete_env(env_id):
    env = EnvironmentVariable.query.get(env_id)
    if not env:
        return error_response('环境变量不存在', 404)
    try:
        db.session.delete(env)
        db.session.commit()
        return success_response(None, '环境变量删除成功')
    except Exception as e:
        db.session.rollback()
        return error_response(f'删除环境变量失败: {str(e)}', 500)
