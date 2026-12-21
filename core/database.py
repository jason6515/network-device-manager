# -*- coding: utf-8 -*-
import sqlite3
import json
import os
from datetime import datetime
from contextlib import contextmanager

# 数据库存储在持久化目录 DATA_DIR（由 app.py 设置），不受重新打包影响
# 回退兼容：如果 DATA_DIR 未设置，使用 APP_DIR
DATA_DIR = os.environ.get('DATA_DIR') or os.environ.get('APP_DIR') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(DATA_DIR, 'data', 'network_manager.db')


# ============================================================
# 角色默认权限（按角色预定义的权限集）
# 用户在此基础上可以设置自定义权限覆盖（仅细粒度，不能突破角色基线）
# ============================================================
ROLE_PERMISSIONS = {
    # 超级管理员：拥有所有权限
    'super_admin': {
        'dashboard': True, 'devices': True, 'configs': True, 'schedules': True,
        'logs': True, 'settings': True, 'users': True, 'probe': True,
        'terminal': True, 'audit': True
    },
    # 管理员：拥有所有业务权限，不能管理用户
    'admin': {
        'dashboard': True, 'devices': True, 'configs': True, 'schedules': True,
        'logs': True, 'settings': True, 'users': False, 'probe': True,
        'terminal': True, 'audit': True
    },
    # 网络管理员：设备+配置+定时任务+探测+终端
    'network_admin': {
        'dashboard': True, 'devices': True, 'configs': True, 'schedules': True,
        'logs': False, 'settings': False, 'users': False, 'probe': True,
        'terminal': True, 'audit': False
    },
    # 操作员：日常运维操作
    'operator': {
        'dashboard': True, 'devices': True, 'configs': True, 'schedules': False,
        'logs': False, 'settings': False, 'users': False, 'probe': True,
        'terminal': True, 'audit': False
    },
    # 安全审计员：只读 + 审计
    'auditor': {
        'dashboard': True, 'devices': True, 'configs': False, 'schedules': False,
        'logs': True, 'settings': False, 'users': False, 'probe': False,
        'terminal': False, 'audit': True
    },
    # 只读用户
    'viewer': {
        'dashboard': True, 'devices': True, 'configs': False, 'schedules': False,
        'logs': False, 'settings': False, 'users': False, 'probe': False,
        'terminal': False, 'audit': False
    },
    # 访客：仅看大屏
    'guest': {
        'dashboard': True, 'devices': False, 'configs': False, 'schedules': False,
        'logs': False, 'settings': False, 'users': False, 'probe': False,
        'terminal': False, 'audit': False
    },
}


# 所有可用模块（前端勾选用）
ALL_MODULES = [
    ('dashboard', '网络大屏'),
    ('devices', '设备管理'),
    ('configs', '配置备份'),
    ('schedules', '定时任务'),
    ('probe', '网络探测'),
    ('terminal', '远程终端'),
    ('logs', '系统日志'),
    ('audit', '审计日志'),
    ('settings', '系统设置'),
    ('users', '用户管理'),
]


def get_role_default_permissions(role: str) -> dict:
    """获取角色默认权限（不可变的副本）"""
    return dict(ROLE_PERMISSIONS.get(role or 'operator', ROLE_PERMISSIONS['operator']))


def merge_user_permissions(role: str, current: dict) -> dict:
    """
    兼容旧函数：将用户当前权限与角色默认权限合并展示，返回并集（用于权限差异显示）
    注意：实际生效的权限直接是 user.permissions，无需合并。
    此函数保留以便调用方显示完整可用权限列表。
    """
    base = get_role_default_permissions(role)
    if not isinstance(current, dict):
        return base
    result = dict(base)
    for k, v in current.items():
        if isinstance(v, bool):
            result[k] = v
    return result


def ensure_db_dir():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)


def get_db():
    ensure_db_dir()
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA wal_autocheckpoint=1000")
    return conn


@contextmanager
def db_cursor():
    conn = get_db()
    try:
        yield conn.cursor()
        conn.commit()
    finally:
        conn.close()


def checkpoint_db():
    """将 WAL 数据刷入主数据库文件，确保数据持久化（关闭服务/关机前调用）"""
    try:
        conn = get_db()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def init_db():
    ensure_db_dir()
    with db_cursor() as cursor:
        # 设备表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                ip TEXT NOT NULL UNIQUE,
                port INTEGER DEFAULT 22,
                protocol TEXT DEFAULT 'ssh',
                vendor TEXT NOT NULL,
                device_type TEXT,
                username TEXT NOT NULL,
                password TEXT NOT NULL,
                enable_password TEXT,
                location TEXT,
                datacenter TEXT,
                rack TEXT,
                description TEXT,
                custom_params TEXT,
                config_path TEXT,
                config_name_format TEXT,
                is_enabled INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # 配置备份记录表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS config_sync_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id INTEGER NOT NULL,
                device_name TEXT,
                device_ip TEXT,
                status TEXT NOT NULL,
                message TEXT,
                config_file TEXT,
                file_size INTEGER,
                error_type TEXT,
                duration_seconds REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
            )
        ''')

        # 定时任务表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                cron_expression TEXT NOT NULL,
                target_type TEXT DEFAULT 'all',
                target_devices TEXT,
                is_enabled INTEGER DEFAULT 1,
                description TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # 系统配置表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS system_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                smtp_server TEXT,
                smtp_port INTEGER DEFAULT 25,
                smtp_username TEXT,
                smtp_password TEXT,
                smtp_tls INTEGER DEFAULT 0,
                notify_emails TEXT,
                default_config_path TEXT DEFAULT 'configs',
                default_name_format TEXT DEFAULT '{name}_{ip}_{date}.cfg',
                log_level TEXT DEFAULT 'INFO',
                probe_default_user TEXT DEFAULT 'admin',
                probe_default_pass TEXT,
                probe_default_ports TEXT DEFAULT '22,23,80,443,161,8080',
                login_background TEXT
            )
        ''')
        # 兼容旧数据库，添加缺失字段
        try:
            cursor.execute("ALTER TABLE system_config ADD COLUMN probe_default_user TEXT DEFAULT 'admin'")
        except Exception:
            pass
        try:
            cursor.execute("ALTER TABLE system_config ADD COLUMN probe_default_pass TEXT")
        except Exception:
            pass
        try:
            cursor.execute("ALTER TABLE system_config ADD COLUMN probe_default_ports TEXT DEFAULT '22,23,80,443,161,8080'")
        except Exception:
            pass
        try:
            cursor.execute("ALTER TABLE system_config ADD COLUMN login_background TEXT")
        except Exception:
            pass

        # 用户表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT,
                role TEXT DEFAULT 'operator',
                permissions TEXT DEFAULT '{}',
                custom_permissions TEXT DEFAULT '{}',
                is_enabled INTEGER DEFAULT 1,
                last_login_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # 兼容旧数据库，添加 custom_permissions 列
        try:
            cursor.execute("ALTER TABLE users ADD COLUMN custom_permissions TEXT DEFAULT '{}'")
        except Exception:
            pass
        # 操作审计日志表
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                action TEXT NOT NULL,
                module TEXT,
                target_type TEXT,
                target_id INTEGER,
                detail TEXT,
                ip_address TEXT,
                result TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # 设备状态缓存表（检测状态快照）
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS device_status_cache (
                device_id INTEGER PRIMARY KEY,
                status TEXT DEFAULT 'unknown',
                sub_status TEXT,
                ping_reachable INTEGER DEFAULT 0,
                protocol_reachable INTEGER DEFAULT 0,
                auth_success INTEGER DEFAULT 0,
                latency_ms REAL,
                error_info TEXT,
                detected_at TEXT,
                FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
            )
        ''')
        # 索引
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_audit_logs_user ON audit_logs(user_id)''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_audit_logs_action ON audit_logs(action)''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at)''')

        # 插入默认管理员
        import hashlib
        default_hash = hashlib.sha256('admin123'.encode()).hexdigest()
        cursor.execute('''
            INSERT OR IGNORE INTO users (id, username, password_hash, display_name, role, permissions)
            VALUES (1, 'admin', ?, '系统管理员', 'admin', ?)
        ''', (default_hash, json.dumps({
            'dashboard': True, 'devices': True, 'configs': True, 'schedules': True,
            'logs': True, 'settings': True, 'users': True, 'probe': True, 'terminal': True, 'audit': True
        })))

        cursor.execute('''
            INSERT OR IGNORE INTO system_config (id) VALUES (1)
        ''')

        # 索引
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_config_sync_records_device_id ON config_sync_records(device_id)
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_config_sync_records_created_at ON config_sync_records(created_at)
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_config_sync_records_status ON config_sync_records(status)
        ''')


# ==================== 设备操作 ====================

def add_device(data: dict) -> int:
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO devices (name, ip, port, protocol, vendor, device_type, username, password,
                enable_password, location, datacenter, rack, description, custom_params,
                config_path, config_name_format, is_enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('name'), data.get('ip'), data.get('port', 22), data.get('protocol', 'ssh'),
            data.get('vendor'), data.get('device_type'), data.get('username'), data.get('password'),
            data.get('enable_password'), data.get('location'), data.get('datacenter'), data.get('rack'),
            data.get('description'), json.dumps(data.get('custom_params', {}), ensure_ascii=False),
            data.get('config_path'), data.get('config_name_format'), 1 if data.get('is_enabled', True) else 0
        ))
        return cursor.lastrowid


def update_device(device_id: int, data: dict):
    allowed = ['name', 'ip', 'port', 'protocol', 'vendor', 'device_type', 'username',
               'password', 'enable_password', 'location', 'datacenter', 'rack',
               'description', 'custom_params', 'config_path', 'config_name_format', 'is_enabled']
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return
    if 'custom_params' in updates:
        updates['custom_params'] = json.dumps(updates['custom_params'], ensure_ascii=False)
    if 'is_enabled' in updates:
        updates['is_enabled'] = 1 if updates['is_enabled'] else 0
    updates['updated_at'] = datetime.now().isoformat()

    with db_cursor() as cursor:
        set_clause = ', '.join([f"{k} = ?" for k in updates.keys()])
        values = list(updates.values()) + [device_id]
        cursor.execute(f"UPDATE devices SET {set_clause} WHERE id = ?", values)


def delete_device(device_id: int):
    with db_cursor() as cursor:
        cursor.execute("DELETE FROM devices WHERE id = ?", (device_id,))


def get_device(device_id: int) -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM devices WHERE id = ?", (device_id,))
        row = cursor.fetchone()
        return _row_to_dict(row) if row else None


def list_devices(filters: dict = None) -> list:
    with db_cursor() as cursor:
        where = []
        values = []
        if filters:
            if 'is_enabled' in filters:
                where.append("is_enabled = ?")
                values.append(1 if filters['is_enabled'] else 0)
            if 'vendor' in filters:
                where.append("vendor = ?")
                values.append(filters['vendor'])
            if 'datacenter' in filters:
                where.append("datacenter = ?")
                values.append(filters['datacenter'])
        sql = "SELECT * FROM devices"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        cursor.execute(sql, values)
        return [_row_to_dict(row) for row in cursor.fetchall()]


# ==================== 配置备份记录操作 ====================

def add_config_sync_record(data: dict) -> int:
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO config_sync_records (device_id, device_name, device_ip, status, message,
                config_file, file_size, error_type, duration_seconds)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('device_id'), data.get('device_name'), data.get('device_ip'),
            data.get('status'), data.get('message'), data.get('config_file'),
            data.get('file_size'), data.get('error_type'), data.get('duration_seconds')
        ))
        return cursor.lastrowid


def list_config_sync_records(limit: int = 100, offset: int = 0, filters: dict = None) -> list:
    with db_cursor() as cursor:
        where = []
        values = []
        if filters:
            if 'device_id' in filters:
                where.append("device_id = ?")
                values.append(filters['device_id'])
            if 'status' in filters:
                where.append("status = ?")
                values.append(filters['status'])
            if 'error_type' in filters:
                where.append("error_type = ?")
                values.append(filters['error_type'])
        sql = "SELECT * FROM config_sync_records"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        cursor.execute(sql, values + [limit, offset])
        return [_row_to_dict(row) for row in cursor.fetchall()]


def get_config_sync_stats() -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT COUNT(*) as total FROM config_sync_records")
        total = cursor.fetchone()['total']
        cursor.execute("SELECT COUNT(*) as success FROM config_sync_records WHERE status = 'success'")
        success = cursor.fetchone()['success']
        cursor.execute("SELECT COUNT(*) as failed FROM config_sync_records WHERE status = 'failed'")
        failed = cursor.fetchone()['failed']
        cursor.execute('''
            SELECT error_type, COUNT(*) as cnt FROM config_sync_records
            WHERE status = 'failed' AND error_type IS NOT NULL
            GROUP BY error_type ORDER BY cnt DESC
        ''')
        error_stats = [{"type": r['error_type'], "count": r['cnt']} for r in cursor.fetchall()]
        return {"total": total, "success": success, "failed": failed, "error_stats": error_stats}


# ==================== 定时任务操作 ====================

def add_schedule(data: dict) -> int:
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO schedules (name, cron_expression, target_type, target_devices, description, is_enabled)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            data.get('name'), data.get('cron_expression'), data.get('target_type', 'all'),
            json.dumps(data.get('target_devices', []), ensure_ascii=False),
            data.get('description'), 1 if data.get('is_enabled', True) else 0
        ))
        return cursor.lastrowid


def update_schedule(schedule_id: int, data: dict):
    allowed = ['name', 'cron_expression', 'target_type', 'target_devices', 'description', 'is_enabled']
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return
    if 'target_devices' in updates:
        updates['target_devices'] = json.dumps(updates['target_devices'], ensure_ascii=False)
    if 'is_enabled' in updates:
        updates['is_enabled'] = 1 if updates['is_enabled'] else 0
    updates['updated_at'] = datetime.now().isoformat()

    with db_cursor() as cursor:
        set_clause = ', '.join([f"{k} = ?" for k in updates.keys()])
        values = list(updates.values()) + [schedule_id]
        cursor.execute(f"UPDATE schedules SET {set_clause} WHERE id = ?", values)


def delete_schedule(schedule_id: int):
    with db_cursor() as cursor:
        cursor.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))


def get_schedule(schedule_id: int) -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        row = cursor.fetchone()
        return _row_to_dict(row) if row else None


def list_schedules() -> list:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM schedules ORDER BY id DESC")
        return [_row_to_dict(row) for row in cursor.fetchall()]


# ==================== 系统配置操作 ====================

def get_system_config() -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM system_config WHERE id = 1")
        row = cursor.fetchone()
        return _row_to_dict(row) if row else {}


def update_system_config(data: dict):
    allowed = ['smtp_server', 'smtp_port', 'smtp_username', 'smtp_password',
               'smtp_tls', 'notify_emails', 'default_config_path', 'default_name_format', 'log_level',
               'probe_default_user', 'probe_default_pass', 'probe_default_ports',
               'login_background']
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return
    if 'smtp_tls' in updates:
        updates['smtp_tls'] = 1 if updates['smtp_tls'] else 0

    with db_cursor() as cursor:
        set_clause = ', '.join([f"{k} = ?" for k in updates.keys()])
        values = list(updates.values()) + [1]
        cursor.execute(f"UPDATE system_config SET {set_clause} WHERE id = ?", values)


# ==================== 用户操作 ====================

def get_user_by_username(username: str) -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        return _row_to_dict(row) if row else None


def get_user(user_id: int) -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return _row_to_dict(row) if row else None


def list_users() -> list:
    with db_cursor() as cursor:
        cursor.execute("SELECT id, username, display_name, role, permissions, custom_permissions, is_enabled, last_login_at, created_at FROM users ORDER BY id")
        rows = [_row_to_dict(row) for row in cursor.fetchall()]
        # 为每个用户补充：角色默认权限、自定义权限、合并后的有效权限
        for r in rows:
            role = r.get('role') or 'operator'
            custom = r.get('custom_permissions') or {}
            r['role_default_permissions'] = get_role_default_permissions(role)
            r['custom_permissions'] = custom
            r['effective_permissions'] = merge_user_permissions(role, r.get('permissions') or {})
            # 兼容字段
            r['permissions'] = r['effective_permissions']
        return rows


def add_user(data: dict) -> int:
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO users (username, password_hash, display_name, role, permissions, custom_permissions, is_enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('username'), data.get('password_hash'), data.get('display_name'),
            data.get('role', 'operator'),
            json.dumps(data.get('permissions', {}), ensure_ascii=False),
            json.dumps(data.get('custom_permissions', {}), ensure_ascii=False),
            1 if data.get('is_enabled', True) else 0
        ))
        return cursor.lastrowid


def update_user(user_id: int, data: dict):
    allowed = ['username', 'password_hash', 'display_name', 'role', 'permissions', 'custom_permissions', 'is_enabled', 'last_login_at']
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return
    if 'permissions' in updates:
        updates['permissions'] = json.dumps(updates['permissions'], ensure_ascii=False)
    if 'custom_permissions' in updates:
        updates['custom_permissions'] = json.dumps(updates['custom_permissions'], ensure_ascii=False)
    if 'is_enabled' in updates:
        updates['is_enabled'] = 1 if updates['is_enabled'] else 0
    updates['updated_at'] = datetime.now().isoformat()
    with db_cursor() as cursor:
        set_clause = ', '.join([f"{k} = ?" for k in updates.keys()])
        values = list(updates.values()) + [user_id]
        cursor.execute(f"UPDATE users SET {set_clause} WHERE id = ?", values)


def delete_user(user_id: int):
    with db_cursor() as cursor:
        cursor.execute("DELETE FROM users WHERE id = ?", (user_id,))


# ==================== 审计日志操作 ====================

def add_audit_log(data: dict) -> int:
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO audit_logs (user_id, username, action, module, target_type, target_id, detail, ip_address, result)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            data.get('user_id'), data.get('username'), data.get('action'),
            data.get('module'), data.get('target_type'), data.get('target_id'),
            data.get('detail'), data.get('ip_address'), data.get('result')
        ))
        return cursor.lastrowid


def list_audit_logs(limit: int = 200, offset: int = 0, filters: dict = None) -> list:
    with db_cursor() as cursor:
        where = []
        values = []
        if filters:
            if filters.get('username'):
                where.append("username LIKE ?")
                values.append(f"%{filters['username']}%")
            if filters.get('action'):
                where.append("action = ?")
                values.append(filters['action'])
            if filters.get('module'):
                where.append("module = ?")
                values.append(filters['module'])
        sql = "SELECT * FROM audit_logs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        cursor.execute(sql, values + [limit, offset])
        return [_row_to_dict(row) for row in cursor.fetchall()]


# ==================== 设备状态缓存操作 ====================

def get_device_status_cache(device_id: int) -> dict:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM device_status_cache WHERE device_id = ?", (device_id,))
        row = cursor.fetchone()
        return _row_to_dict(row) if row else None


def list_device_status_cache() -> list:
    with db_cursor() as cursor:
        cursor.execute("SELECT * FROM device_status_cache")
        return [_row_to_dict(row) for row in cursor.fetchall()]


def upsert_device_status_cache(device_id: int, data: dict):
    with db_cursor() as cursor:
        cursor.execute('''
            INSERT INTO device_status_cache (device_id, status, sub_status, ping_reachable, protocol_reachable, auth_success, latency_ms, error_info, detected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(device_id) DO UPDATE SET
                status=excluded.status, sub_status=excluded.sub_status, ping_reachable=excluded.ping_reachable,
                protocol_reachable=excluded.protocol_reachable, auth_success=excluded.auth_success,
                latency_ms=excluded.latency_ms, error_info=excluded.error_info, detected_at=excluded.detected_at
        ''', (
            device_id, data.get('status'), data.get('sub_status'),
            1 if data.get('ping_reachable') else 0, 1 if data.get('protocol_reachable') else 0,
            1 if data.get('auth_success') else 0, data.get('latency_ms'),
            data.get('error_info'), datetime.now().isoformat()
        ))


# ==================== 辅助函数 ====================

def _row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    # JSON反序列化
    for key in ['custom_params', 'target_devices', 'permissions']:
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key])
            except Exception:
                d[key] = {}
    # 布尔值转换
    for key in ['is_enabled', 'smtp_tls', 'ping_reachable', 'protocol_reachable', 'auth_success']:
        if key in d:
            d[key] = bool(d[key])
    return d
