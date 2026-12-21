# -*- coding: utf-8 -*-
import json
import threading
import time
from datetime import datetime
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from .database import list_schedules, get_schedule, update_schedule
from .logger import setup_logger, log_system, log_operation, log_alert

logger = setup_logger()

scheduler = BackgroundScheduler(timezone='Asia/Shanghai')

# 定时任务运行状态追踪
_schedule_running_status = {}  # {schedule_id: {'running': bool, 'started_at': str, 'last_result': str, 'run_count': int}}
_schedule_lock = threading.Lock()

# 延迟加载配置引擎（避免启动时连锁加载 netmiko）
_sync_all_devices_config = None

def _get_sync_all_devices():
    global _sync_all_devices_config
    if _sync_all_devices_config is None:
        from .config_engine import sync_all_devices_config as _sadc
        _sync_all_devices_config = _sadc
    return _sync_all_devices_config


def start_scheduler():
    if not scheduler.running:
        scheduler.start()
        log_system('scheduler_start', '定时调度器已启动')
    load_schedules_from_db()


def stop_scheduler():
    if scheduler.running:
        scheduler.shutdown(wait=False)
        log_system('scheduler_stop', '定时调度器已停止')


def reload_schedules():
    # 移除所有自定义任务（保留默认）
    for job in scheduler.get_jobs():
        if job.id.startswith('schedule_'):
            job.remove()
    load_schedules_from_db()


def load_schedules_from_db():
    schedules = list_schedules()
    for s in schedules:
        if not s.get('is_enabled'):
            continue
        job_id = f"schedule_{s['id']}"
        if scheduler.get_job(job_id):
            continue
        try:
            trigger = CronTrigger.from_crontab(s['cron_expression'])
            scheduler.add_job(
                func=run_scheduled_sync,
                trigger=trigger,
                id=job_id,
                args=[s['id']],
                replace_existing=True,
                max_instances=1,
            )
            log_system('schedule_loaded', f"已加载定时任务 [{s['id']}] {s['name']} -> {s['cron_expression']}")
        except Exception as e:
            log_alert('schedule_load_fail', f"加载定时任务失败 [{s['id']}]: {e}")


def run_scheduled_sync(schedule_id: int):
    """执行定时配置备份任务（定时触发或手动立即执行均走这里）"""
    s = get_schedule(schedule_id)
    if not s:
        log_alert('schedule_invalid', f"定时任务 {schedule_id} 不存在")
        return

    # 标记为运行中（手动立即执行时，若已在运行则跳过避免并发）
    with _schedule_lock:
        prev = _schedule_running_status.get(schedule_id, {})
        if prev.get('running'):
            log_system('schedule_skip', f"任务 [{schedule_id}] 正在运行，跳过本次触发")
            return
        _schedule_running_status[schedule_id] = {
            'running': True,
            'started_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'last_result': prev.get('last_result', ''),
            'run_count': prev.get('run_count', 0) + 1,
            'processing_count': 0,  # 运行中时已处理设备数
            'total_count': 0,       # 运行中时总设备数
            'last_run_at': prev.get('last_run_at', ''),
        }

    try:
        if not s.get('is_enabled'):
            log_system('schedule_skip_disabled', f"任务 [{schedule_id}] 已禁用，但手动执行仍继续")
        log_system('schedule_start', f"执行配置备份任务 [{schedule_id}] {s['name']}")
        target_type = s.get('target_type', 'all')
        target_devices = s.get('target_devices', [])
        # 先预估设备总数（快速查询，不触发真正同步）以显示进度
        try:
            from .database import list_devices, get_device
            if target_type == 'selected' and target_devices:
                devices = [get_device(did) for did in target_devices]
                devices = [d for d in devices if d]
            else:
                devices = list_devices(filters={'is_enabled': True})
            with _schedule_lock:
                if _schedule_running_status.get(schedule_id):
                    _schedule_running_status[schedule_id]['total_count'] = len(devices)
        except Exception:
            pass
        fn = _get_sync_all_devices()
        if target_type == 'all':
            result = fn(filters={'is_enabled': True})
        elif target_type == 'selected' and target_devices:
            result = fn(device_ids=target_devices)
        else:
            result = fn(filters={'is_enabled': True})
        total_n = result.get('total', 0)
        msg = (f"success: 总计 {total_n} 台, 成功 {result['success']}, 失败 {result['failed']}"
               if result.get('failed', 0) == 0
               else f"failed: 总计 {total_n} 台, 成功 {result['success']}, 失败 {result['failed']}")
        log_system('schedule_done', f"[{schedule_id}] {msg}")
        if result.get('failed', 0) > 0:
            log_alert('schedule_partial_fail', f"[{schedule_id}] {msg}")

        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with _schedule_lock:
            status = _schedule_running_status.get(schedule_id, {})
            status['running'] = False
            status['last_result'] = msg
            status['last_run_at'] = now_str
            status['processing_count'] = total_n
            _schedule_running_status[schedule_id] = status
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        log_alert('schedule_error', f"任务执行异常 [{schedule_id}]: {e}\n{tb}", level='ERROR')
        now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with _schedule_lock:
            status = _schedule_running_status.get(schedule_id, {})
            status['running'] = False
            status['last_result'] = f"failed: 异常 - {str(e)}"
            status['last_run_at'] = now_str
            _schedule_running_status[schedule_id] = status


def run_schedule_job(schedule_id: int):
    """对外暴露的立即执行入口（供 Web 层调用），保证状态追踪一致"""
    import threading as _th
    # 开新线程避免阻塞 Web 请求；run_scheduled_sync 内部自带「防并发」锁
    t = _th.Thread(target=run_scheduled_sync, args=(schedule_id,), daemon=True, name=f"sch_manual_{schedule_id}")
    t.start()
    return True


def add_schedule_job(schedule_id: int, cron_expression: str):
    job_id = f"schedule_{schedule_id}"
    try:
        trigger = CronTrigger.from_crontab(cron_expression)
        scheduler.add_job(
            func=run_scheduled_sync,
            trigger=trigger,
            id=job_id,
            args=[schedule_id],
            replace_existing=True,
            max_instances=1,
        )
        log_system('schedule_add', f"已添加定时任务 [{schedule_id}] -> {cron_expression}")
        return True
    except Exception as e:
        log_alert('schedule_add_fail', f"添加定时任务失败 [{schedule_id}]: {e}")
        return False


def remove_schedule_job(schedule_id: int):
    job_id = f"schedule_{schedule_id}"
    job = scheduler.get_job(job_id)
    if job:
        job.remove()
        log_system('schedule_remove', f"已移除定时任务 [{schedule_id}]")


def get_schedule_running_status(schedule_id: int = None) -> dict:
    """获取定时任务运行状态"""
    with _schedule_lock:
        if schedule_id:
            return _schedule_running_status.get(schedule_id, {'running': False, 'run_count': 0})
        return dict(_schedule_running_status)


def get_scheduler_status() -> dict:
    """获取调度器整体状态"""
    jobs = scheduler.get_jobs()
    return {
        'running': scheduler.running,
        'job_count': len(jobs),
        'jobs': [{'id': j.id, 'next_run': str(j.next_run_time) if j.next_run_time else None} for j in jobs],
    }
