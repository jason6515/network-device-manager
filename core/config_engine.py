# -*- coding: utf-8 -*-
import os
import time
from datetime import datetime
from .database import get_device, list_devices, add_config_sync_record, get_system_config
from .notifier import send_sync_failure_alert, send_sync_summary_alert
from .logger import setup_logger

logger = setup_logger()

# 延迟加载 device_connector（避免启动时连锁加载 netmiko）
_connect_and_get_config = None

def _get_connect_fn():
    global _connect_and_get_config
    if _connect_and_get_config is None:
        from .device_connector import connect_and_get_config
        _connect_and_get_config = connect_and_get_config
    return _connect_and_get_config

# 配置文件名可用变量
CONFIG_NAME_VARS = ['name', 'ip', 'vendor', 'datacenter', 'location', 'date', 'time', 'datetime']


def build_config_filename(device: dict, fmt: str = None) -> str:
    """根据设备信息和格式生成配置文件名"""
    if not fmt:
        cfg = get_system_config()
        fmt = cfg.get('default_name_format', '{name}_{ip}_{date}.cfg')
    now = datetime.now()
    variables = {
        'name': device.get('name', 'unknown'),
        'ip': device.get('ip', '0.0.0.0'),
        'vendor': device.get('vendor', 'unknown'),
        'datacenter': device.get('datacenter', 'unknown'),
        'location': device.get('location', 'unknown'),
        'date': now.strftime('%Y%m%d'),
        'time': now.strftime('%H%M%S'),
        'datetime': now.strftime('%Y%m%d_%H%M%S'),
    }
    try:
        filename = fmt.format(**variables)
    except Exception as e:
        logger.warning(f"配置文件名格式错误: {e}，使用默认格式")
        filename = f"{variables['name']}_{variables['ip']}_{variables['date']}.cfg"
    # 清理非法字符
    filename = ''.join(c for c in filename if c.isalnum() or c in '._-').strip()
    if not filename.endswith('.cfg'):
        filename += '.cfg'
    return filename


def build_config_path(device: dict) -> str:
    """构建设备配置保存目录（按日期分子目录）"""
    device_path = device.get('config_path')
    if device_path:
        path = device_path
    else:
        cfg = get_system_config()
        path = cfg.get('default_config_path', 'configs')

    # 支持相对路径或绝对路径
    if not os.path.isabs(path):
        data_dir = os.environ.get('DATA_DIR') or os.environ.get('APP_DIR') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(data_dir, path)

    # 按日期创建子目录
    today_str = datetime.now().strftime('%Y%m%d')
    path = os.path.join(path, today_str)
    os.makedirs(path, exist_ok=True)
    return path


def sync_single_device_config(device_id: int) -> dict:
    """同步单个设备的配置"""
    device = get_device(device_id)
    if not device:
        return {"status": "failed", "message": "设备不存在", "device_id": device_id}
    if not device.get('is_enabled'):
        return {"status": "skipped", "message": "设备已禁用", "device_id": device_id}

    logger.info(f"开始备份设备配置: {device['name']} ({device['ip']})")
    start = time.time()
    status, result, error_type = _get_connect_fn()(device)
    duration = time.time() - start

    record = {
        'device_id': device_id,
        'device_name': device.get('name'),
        'device_ip': device.get('ip'),
        'status': status,
        'message': result if status == 'failed' else '配置备份成功',
        'error_type': error_type if status == 'failed' else None,
        'duration_seconds': round(duration, 2),
        'config_file': None,
        'file_size': 0,
    }

    if status == 'success':
        config_dir = build_config_path(device)
        filename = build_config_filename(device, device.get('config_name_format'))
        filepath = os.path.join(config_dir, filename)
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(result)
            record['config_file'] = filepath
            record['file_size'] = os.path.getsize(filepath)
            logger.info(f"配置已保存: {filepath}")
        except Exception as e:
            status = 'failed'
            record['status'] = 'failed'
            record['message'] = f"文件保存失败: {str(e)}"
            record['error_type'] = 'file_save_error'
            logger.error(f"保存配置文件失败: {e}")

    add_config_sync_record(record)

    if status == 'failed':
        send_sync_failure_alert(device, record['error_type'], record['message'])

    return {
        "status": record['status'],
        "message": record['message'],
        "device_id": device_id,
        "config_file": record.get('config_file'),
        "error_type": record.get('error_type'),
        "duration": duration,
    }


def sync_all_devices_config(device_ids: list = None, filters: dict = None) -> dict:
    """同步所有设备的配置（并行）"""
    import threading

    if device_ids:
        devices = [get_device(did) for did in device_ids]
        devices = [d for d in devices if d]
    else:
        devices = list_devices(filters)
        devices = [d for d in devices if d.get('is_enabled')]

    if not devices:
        return {"total": 0, "success": 0, "failed": 0, "results": []}

    results = [None] * len(devices)
    lock = threading.Lock()

    def _sync_one(idx, device):
        res = sync_single_device_config(device['id'])
        with lock:
            results[idx] = (device, res)

    # 并行同步，最多10个线程
    threads = []
    max_threads = min(10, len(devices))
    for idx, device in enumerate(devices):
        t = threading.Thread(target=_sync_one, args=(idx, device))
        threads.append(t)
        t.start()
        # 控制并发数
        while sum(1 for t2 in threads if t2.is_alive()) >= max_threads:
            import time as _time
            _time.sleep(0.1)

    # 等待所有线程完成
    for t in threads:
        t.join(timeout=60)

    success_list = []
    failed_list = []
    final_results = []
    for item in results:
        if item is None:
            continue
        device, res = item
        final_results.append(res)
        if res['status'] == 'success':
            success_list.append({"name": device['name'], "ip": device['ip']})
        else:
            failed_list.append({
                "name": device['name'],
                "ip": device['ip'],
                "error": res.get('message', 'unknown')
            })

    # 发送汇总告警
    if failed_list:
        send_sync_summary_alert(success_list, failed_list)

    return {
        "total": len(devices),
        "success": len(success_list),
        "failed": len(failed_list),
        "results": final_results,
    }
