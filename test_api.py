import urllib.request
import json
import time

def api(method, path, data=None):
    url = f'http://127.0.0.1:5000{path}'
    headers = {'Content-Type': 'application/json'} if data else {}
    body = json.dumps(data, ensure_ascii=False).encode() if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read().decode())

print("=" * 60)
print("1. 测试创建任务")
print("=" * 60)
task1 = api('POST', '/api/tasks', {
    'name': '测试任务-打印时间',
    'description': '每10秒打印一次当前时间',
    'task_type': 'expression',
    'code': "import datetime, os; print('执行时间:', datetime.datetime.now().isoformat()); print('ENV TEST_VAR:', os.environ.get('TEST_VAR', 'not set'))",
    'trigger_type': 'interval',
    'interval_seconds': 10,
    'retry_count': 2,
    'retry_delay_seconds': 5,
    'notify_on_failure': True,
    'notification_emails': ''
})
print(json.dumps(task1, indent=2, ensure_ascii=False))

print("\n" + "=" * 60)
print("2. 测试创建失败重试任务")
print("=" * 60)
task2 = api('POST', '/api/tasks', {
    'name': '测试失败任务-故意报错',
    'description': '每次执行故意抛出异常',
    'task_type': 'expression',
    'code': "raise RuntimeError('这是故意触发的错误，用于测试重试机制')",
    'trigger_type': 'cron',
    'cron_expression': '*/15 * * * *',
    'retry_count': 1,
    'retry_delay_seconds': 2,
    'notify_on_failure': False,
})
print(json.dumps(task2, indent=2, ensure_ascii=False))

print("\n" + "=" * 60)
print("3. 测试创建环境变量")
print("=" * 60)
env = api('POST', '/api/env', {
    'key': 'TEST_VAR',
    'value': 'HelloFromEnv',
    'description': '测试用的环境变量'
})
print(json.dumps(env, indent=2, ensure_ascii=False))

print("\n" + "=" * 60)
print("4. 测试立即触发任务")
print("=" * 60)
trigger = api('POST', f'/api/tasks/{task1["data"]["id"]}/trigger', {'triggered_by': 'api_test'})
print(json.dumps(trigger, indent=2, ensure_ascii=False))

print("\n" + "=" * 60)
print("5. 等待5秒后查看执行历史")
print("=" * 60)
time.sleep(5)
execs = api('GET', '/api/executions')
print(f"总执行记录数: {execs['data']['total']}")
for e in execs['data']['items'][:3]:
    print(f"  - [{e['status']}] {e['task_name']} - {e['start_time']}")
    if e['output']:
        print(f"    输出: {e['output'][:100]}")

print("\n" + "=" * 60)
print("6. 测试暂停/恢复任务")
print("=" * 60)
pause = api('POST', f'/api/tasks/{task1["data"]["id"]}/pause')
print(f"暂停: {pause['message']}")
resume = api('POST', f'/api/tasks/{task1["data"]["id"]}/resume')
print(f"恢复: {resume['message']}")

print("\n" + "=" * 60)
print("7. 查看调度器状态")
print("=" * 60)
status = api('GET', '/api/status')
print(f"调度器运行: {status['data']['scheduler_running']}")
print(f"活跃任务数: {status['data']['active_jobs']}")
for j in status['data']['job_details']:
    print(f"  - {j['id']} -> 下次执行: {j['next_run_time']}")

print("\n" + "=" * 60)
print("所有API测试完成！打开 http://127.0.0.1:5000/ 查看Web界面")
print("=" * 60)
