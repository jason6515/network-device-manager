# -*- coding: utf-8 -*-
import logging
import os
import sys
from datetime import datetime

# 日志目录使用持久化 DATA_DIR，不受重新打包影响
DATA_DIR = os.environ.get('DATA_DIR') or os.environ.get('APP_DIR') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(DATA_DIR, 'logs')

# 日志类型定义
LOG_TYPES = {
    'system': 'system',       # 系统日志：启动、停止、配置变更
    'operation': 'operation',  # 操作日志：用户操作、设备管理
    'alert': 'alert',         # 告警日志：异常、错误、告警
    'audit': 'audit',         # 审计日志：安全相关事件
    'network': 'network',     # 网络日志：探测、检测、拓扑
}

_loggers = {}


def _get_log_dir():
    os.makedirs(LOG_DIR, exist_ok=True)
    return LOG_DIR


def setup_logger(name: str = 'network_manager', level: str = 'INFO') -> logging.Logger:
    """设置并获取日志记录器（兼容旧接口）"""
    return _get_logger('system', name, level)


def _get_logger(log_type: str, name: str = None, level: str = 'INFO') -> logging.Logger:
    """获取指定类型的日志记录器"""
    cache_key = f"{log_type}_{name or ''}"
    if cache_key in _loggers:
        return _loggers[cache_key]

    logger_name = name or f'network_{log_type}'
    logger = logging.getLogger(logger_name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    # 清除已有 handler 避免重复
    if logger.handlers:
        logger.handlers.clear()

    log_dir = _get_log_dir()
    today = datetime.now().strftime('%Y%m%d')

    # 文件：按类型分文件
    type_file_map = {
        'system': f'system_{today}.log',
        'operation': f'operation_{today}.log',
        'alert': f'alert_{today}.log',
        'audit': f'audit_{today}.log',
        'network': f'network_{today}.log',
    }
    filename = type_file_map.get(log_type, f'{log_type}_{today}.log')
    file_path = os.path.join(log_dir, filename)

    formatter = logging.Formatter(
        '[%(asctime)s] [%(levelname)-7s] [%(name)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    file_handler = logging.FileHandler(file_path, encoding='utf-8')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # 控制台输出
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    _loggers[cache_key] = logger
    return logger


def get_system_logger() -> logging.Logger:
    """系统日志"""
    return _get_logger('system', 'network_system')


def get_operation_logger() -> logging.Logger:
    """操作日志"""
    return _get_logger('operation', 'network_operation')


def get_alert_logger() -> logging.Logger:
    """告警日志"""
    return _get_logger('alert', 'network_alert')


def get_audit_logger() -> logging.Logger:
    """审计日志"""
    return _get_logger('audit', 'network_audit')


def get_network_logger() -> logging.Logger:
    """网络日志"""
    return _get_logger('network', 'network_probe')


def log_operation(action: str, detail: str = '', level: str = 'INFO'):
    """记录操作日志"""
    logger = get_operation_logger()
    getattr(logger, level.lower(), logger.info)(f"[OP] {action} | {detail}")


def log_alert(alert_type: str, message: str, level: str = 'WARNING'):
    """记录告警日志"""
    logger = get_alert_logger()
    getattr(logger, level.lower(), logger.warning)(f"[ALERT][{alert_type}] {message}")


def log_system(event: str, detail: str = '', level: str = 'INFO'):
    """记录系统日志"""
    logger = get_system_logger()
    getattr(logger, level.lower(), logger.info)(f"[SYS][{event}] {detail}")


def log_network(action: str, detail: str = '', level: str = 'INFO'):
    """记录网络日志"""
    logger = get_network_logger()
    getattr(logger, level.lower(), logger.info)(f"[NET][{action}] {detail}")


def get_log_files() -> list:
    """获取所有日志文件列表"""
    log_dir = _get_log_dir()
    files = []
    if not os.path.exists(log_dir):
        return files
    for f in sorted(os.listdir(log_dir), reverse=True):
        if f.endswith('.log'):
            path = os.path.join(log_dir, f)
            files.append({
                'name': f,
                'path': path,
                'size': os.path.getsize(path),
                'modified': datetime.fromtimestamp(os.path.getmtime(path)).isoformat()
            })
    return files


def get_logs_by_type(log_type: str, limit: int = 500) -> list:
    """按类型读取今日日志"""
    log_dir = _get_log_dir()
    today = datetime.now().strftime('%Y%m%d')
    type_file_map = {
        'system': f'system_{today}.log',
        'operation': f'operation_{today}.log',
        'alert': f'alert_{today}.log',
        'audit': f'audit_{today}.log',
        'network': f'network_{today}.log',
    }
    filename = type_file_map.get(log_type)
    if not filename:
        return []
    path = os.path.join(log_dir, filename)
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        lines = f.readlines()
    return [line.rstrip('\n') for line in lines[-limit:]]


def read_log_file(filename: str, limit: int = 500) -> list:
    """读取指定日志文件"""
    log_dir = _get_log_dir()
    path = os.path.join(log_dir, filename)
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        lines = f.readlines()
    return [line.rstrip('\n') for line in lines[-limit:]]
