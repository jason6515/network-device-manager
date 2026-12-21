# -*- coding: utf-8 -*-
"""
网络设备管理系统 - Web 应用主文件
优化版：重型模块延迟加载
"""
import os
import sys
import time
import json
import hashlib
import threading
from functools import wraps

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from flask import Flask, request, jsonify, render_template, send_file, session, redirect, url_for, Response, stream_with_context, make_response
from flask_cors import CORS
from core.database import (
    init_db, add_device, update_device, delete_device, get_device, list_devices,
    add_schedule, update_schedule, delete_schedule, get_schedule, list_schedules,
    get_system_config, update_system_config,
    list_config_sync_records, get_config_sync_stats,
    get_user_by_username, get_user, list_users, add_user, update_user, delete_user,
    add_audit_log, list_audit_logs,
    get_device_status_cache, list_device_status_cache, upsert_device_status_cache,
    merge_user_permissions, get_role_default_permissions, ALL_MODULES, ROLE_PERMISSIONS
)
from core.logger import get_log_files, read_log_file
from core.logger import log_operation, log_alert, log_system, log_network, get_logs_by_type
from core.notifier import send_email_alert

# 确定模板和静态文件目录（兼容 PyInstaller 打包和开发模式）
def _get_web_paths():
    """获取 web 目录下的 templates 和 static 绝对路径"""
    if getattr(sys, 'frozen', False):
        # PyInstaller 打包模式
        base = os.path.dirname(sys.executable)
        candidates = []
        
        # 1. 优先使用 _MEIPASS（PyInstaller 运行时解压目录）
        if hasattr(sys, '_MEIPASS'):
            candidates.append(os.path.join(sys._MEIPASS, 'web', 'templates'))
            candidates.append(os.path.join(sys._MEIPASS, 'templates'))
            candidates.append(os.path.join(sys._MEIPASS, '_internal', 'web', 'templates'))
        
        # 2. PyInstaller 6.x onedir 模式：_internal 子目录
        candidates.append(os.path.join(base, '_internal', 'web', 'templates'))
        candidates.append(os.path.join(base, '_internal', 'templates'))
        
        # 3. 打包后同级目录
        candidates.append(os.path.join(base, 'web', 'templates'))
        candidates.append(os.path.join(base, 'templates'))
        
        # 4. 当前工作目录
        cwd = os.getcwd()
        candidates.append(os.path.join(cwd, 'web', 'templates'))
        candidates.append(os.path.join(cwd, 'templates'))
        
        # 记录所有候选路径用于调试
        try:
            log_dir = os.path.join(base, 'logs')
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, 'path_debug.log'), 'w', encoding='utf-8') as f:
                f.write(f"base={base}\n")
                f.write(f"exec={sys.executable}\n")
                f.write(f"cwd={cwd}\n")
                if hasattr(sys, '_MEIPASS'):
                    f.write(f"MEIPASS={sys._MEIPASS}\n")
                f.write("Candidates:\n")
                for p in candidates:
                    f.write(f"  {p} -> exists={os.path.isdir(p)}\n")
        except Exception:
            pass
        
        for path in candidates:
            if os.path.isdir(path):
                static_path = os.path.join(os.path.dirname(path), 'static')
                if not os.path.isdir(static_path):
                    static_path = os.path.join(base, 'static')
                return path, static_path
        
        # 默认回退
        return candidates[0], os.path.join(base, 'static')
    else:
        # 开发模式
        web_dir = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(web_dir, 'templates'), os.path.join(web_dir, 'static')

_template_dir, _static_dir = _get_web_paths()
# static_folder=None：禁用 Flask 自带的默认 /static 路由，
# 避免它优先匹配并遮蔽下方自定义的 /static 路由（用户上传文件存在 DATA_DIR/static）
app = Flask(__name__, template_folder=_template_dir, static_folder=None)
# 使用稳定的 secret_key：优先从文件读取，避免每次重启导致 session 失效
# 密钥文件存储在持久化 DATA_DIR 中，不受重新打包影响
_data_dir = os.environ.get('DATA_DIR') or os.environ.get('APP_DIR') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_secret_key_file = os.path.join(_data_dir, 'data', '.secret_key')
if os.path.exists(_secret_key_file):
    with open(_secret_key_file, 'r', encoding='utf-8') as f:
        app.secret_key = f.read().strip()
else:
    import secrets as _secrets
    _key = _secrets.token_hex(32)
    os.makedirs(os.path.dirname(_secret_key_file), exist_ok=True)
    with open(_secret_key_file, 'w', encoding='utf-8') as f:
        f.write(_key)
    app.secret_key = _key
app.config['PERMANENT_SESSION_LIFETIME'] = 7200  # session 有效期 2 小时
CORS(app)


# 静态文件路由：支持 DATA_DIR/static（打包后用户上传文件的持久化存储位置）
# 注意：Flask 3.x 已移除 flask.safe_join，需从 werkzeug.utils 导入
@app.route('/static/<path:filename>')
def _serve_app_static(filename):
    """按优先级提供静态文件：DATA_DIR/static → 打包内置 static → 开发目录 web/static"""
    import os as _os
    from flask import send_from_directory, abort
    from werkzeug.utils import safe_join

    candidate_dirs = []
    # 1. 用户上传目录（持久化，不受重新打包影响）
    _dd = _os.environ.get('DATA_DIR') or _os.environ.get('APP_DIR') or _os.getcwd()
    candidate_dirs.append(_os.path.join(_dd, 'static'))
    # 2. 打包时收集的 static 目录（旧版上传文件可能在这里）
    if _os.path.isdir(_static_dir):
        candidate_dirs.append(_static_dir)
    # 3. 开发模式 web/static
    candidate_dirs.append(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'static'))

    for static_root in candidate_dirs:
        if not _os.path.isdir(static_root):
            continue
        fullpath = safe_join(static_root, filename)
        if fullpath and _os.path.isfile(fullpath):
            try:
                return send_from_directory(_os.path.dirname(fullpath), _os.path.basename(fullpath))
            except Exception:
                continue
    abort(404)

# 远程终端会话存储
_terminal_sessions = {}
_terminal_lock = threading.Lock()
_next_session_id = 1

# 延迟加载缓存
_netmiko = None
_paramiko = None
_deep_detect_device = None
_ping_device = None
_scan_network = None
_parse_ip_range = None
_sync_single_device_config = None
_sync_all_devices_config = None
_start_scheduler_fn = None
_stop_scheduler_fn = None
_reload_schedules_fn = None
_add_schedule_job_fn = None
_remove_schedule_job_fn = None
_run_schedule_job_fn = None
_reload_scheduler_fn = None
_check_openpyxl = None
_generate_template_bytes = None
_export_devices_to_bytes = None
_parse_excel_file = None


def _ensure_netmiko():
    """延迟加载 netmiko 和 paramiko"""
    global _netmiko, _paramiko
    if _netmiko is not None:
        return
    try:
        import netmiko as _netmiko_mod
        _netmiko = _netmiko_mod
    except ImportError:
        _netmiko = False
    try:
        import paramiko as _paramiko_mod
        _paramiko = _paramiko_mod
    except ImportError:
        _paramiko = False


def _ensure_probe():
    """延迟加载网络探测模块"""
    global _deep_detect_device, _ping_device, _scan_network, _parse_ip_range
    if _deep_detect_device is not None:
        return
    from core.network_probe import (
        deep_detect_device as _ddd,
        ping_device as _pd,
        scan_network as _sn,
        parse_ip_range as _pir,
    )
    _deep_detect_device = _ddd
    _ping_device = _pd
    _scan_network = _sn
    _parse_ip_range = _pir


def _ensure_config_sync():
    """延迟加载配置备份引擎"""
    global _sync_single_device_config, _sync_all_devices_config
    if _sync_single_device_config is not None:
        return
    from core.config_engine import sync_single_device_config as _ssdc, sync_all_devices_config as _sadc
    _sync_single_device_config = _ssdc
    _sync_all_devices_config = _sadc


def _ensure_scheduler():
    """延迟加载调度器"""
    global _start_scheduler_fn, _stop_scheduler_fn, _reload_schedules_fn, _add_schedule_job_fn, _remove_schedule_job_fn, _run_schedule_job_fn, _reload_scheduler_fn
    if _start_scheduler_fn is not None:
        return
    from core.scheduler import (
        start_scheduler as _ss,
        stop_scheduler as _st,
        reload_schedules as _rs,
        add_schedule_job as _asj,
        remove_schedule_job as _rsj,
    )
    _start_scheduler_fn = _ss
    _stop_scheduler_fn = _st
    _reload_schedules_fn = _rs
    _add_schedule_job_fn = _asj
    _remove_schedule_job_fn = _rsj
    # 可选导入：立即执行任务、重载调度器
    try:
        from core.scheduler import run_schedule_job as _runsj
        _run_schedule_job_fn = _runsj
    except ImportError:
        pass
    try:
        from core.scheduler import reload_scheduler as _rsc
        _reload_scheduler_fn = _rsc
    except ImportError:
        # 如果没有单独的 reload_scheduler，使用 reload_schedules
        _reload_scheduler_fn = _rs


def _ensure_excel():
    """延迟加载 Excel 导入导出模块"""
    global _check_openpyxl, _generate_template_bytes, _export_devices_to_bytes, _parse_excel_file
    if _check_openpyxl is not None:
        return
    from core.excel_importer import (
        check_openpyxl as _co,
        generate_template_bytes as _gtb,
        export_devices_to_bytes as _edtb,
        parse_excel_file as _pef,
    )
    _check_openpyxl = _co
    _generate_template_bytes = _gtb
    _export_devices_to_bytes = _edtb
    _parse_excel_file = _pef


# 为外部调用提供的接口（app.py 使用）
def start_scheduler():
    _ensure_scheduler()
    if _start_scheduler_fn:
        return _start_scheduler_fn()


def stop_scheduler():
    _ensure_scheduler()
    if _stop_scheduler_fn:
        return _stop_scheduler_fn()


def reload_schedules():
    _ensure_scheduler()
    if _reload_schedules_fn:
        return _reload_schedules_fn()


def _get_terminal_session():
    """获取当前终端会话（简化版：单会话）"""
    global _next_session_id
    sid = 1
    with _terminal_lock:
        if sid not in _terminal_sessions:
            _terminal_sessions[sid] = {'conn': None, 'output': '', 'vendor': ''}
        return _terminal_sessions[sid]


def hash_password(password):
    return hashlib.sha256(password.encode('utf-8')).hexdigest()


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            if request.path.startswith('/api/'):
                return jsonify({"code": 401, "message": "未登录"}), 401
            return redirect(url_for('login_page'))
        # 检查 session 是否过期
        login_time = session.get('login_time')
        if login_time and (time.time() - login_time > 7200):
            session.clear()
            if request.path.startswith('/api/'):
                return jsonify({"code": 401, "message": "登录已过期，请重新登录"}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated


def require_permission(module):
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if 'user_id' not in session:
                return jsonify({"code": 401, "message": "未登录"}), 401
            user = get_user(session['user_id'])
            if not user:
                return jsonify({"code": 401, "message": "用户不存在"}), 401
            role = user.get('role') or 'operator'
            # 超级管理员放行
            if role == 'super_admin':
                return f(*args, **kwargs)
            # 用户的 permissions 字段直接存储最终生效的完整权限集（不再需要角色合并逻辑）
            # 向后兼容：若 DB 中 permissions 是旧的"差异"格式，则用 merge_user_permissions 合并展示
            stored_perms = user.get('permissions') or {}
            if isinstance(stored_perms, str):
                try:
                    stored_perms = json.loads(stored_perms)
                except Exception:
                    stored_perms = {}
            if not stored_perms.get(module, False):
                return jsonify({"code": 403, "message": f"无权限访问 [{module}] 模块，请联系管理员"}), 403
            return f(*args, **kwargs)
        return decorated
    return decorator


def log_audit(action, module, target_type=None, target_id=None, detail=None, result='success', user_id_override=None):
    try:
        user_id = user_id_override or session.get('user_id')
        username = None
        if user_id:
            user = get_user(user_id)
            if user:
                username = user.get('username')
        # 如果还是没有username，尝试从detail或target推断
        if not username and detail:
            # 从detail中提取username
            if 'username=' in str(detail):
                import re
                m = re.search(r'username=(\S+)', str(detail))
                if m:
                    username = m.group(1)
        add_audit_log({
            'user_id': user_id,
            'username': username,
            'action': action,
            'module': module,
            'target_type': target_type,
            'target_id': target_id,
            'detail': detail,
            'result': result,
            'ip_address': request.remote_addr if request else None,
        })
    except Exception:
        pass


_app_initialized = False
_init_lock = threading.Lock()

@app.before_request
def ensure_initialized():
    global _app_initialized
    if _app_initialized:
        return
    with _init_lock:
        if _app_initialized:
            return
        init_db()
        try:
            admin = get_user_by_username('admin')
            if not admin:
                add_user({
                    'username': 'admin',
                    'password_hash': hash_password('admin123'),
                    'display_name': '系统管理员',
                    'role': 'super_admin',
                    'permissions': get_role_default_permissions('super_admin'),
                    'custom_permissions': get_role_default_permissions('super_admin'),
                    'is_enabled': True,
                })
                log_system('admin_init', '默认超级管理员账号已创建 (admin/admin123)')
            else:
                # 数据迁移：超级管理员若权限不完整，补齐
                if admin.get('role') == 'super_admin':
                    cur_perms = admin.get('permissions') or {}
                    if isinstance(cur_perms, str):
                        try: cur_perms = json.loads(cur_perms)
                        except Exception: cur_perms = {}
                    expected = get_role_default_permissions('super_admin')
                    if not cur_perms or len(cur_perms) < len(expected):
                        update_user(admin['id'], {'permissions': expected, 'custom_permissions': expected})
                        log_system('admin_migration', '超级管理员权限补齐')
            # 数据迁移：所有非超级管理员用户，确保 permissions 包含角色默认项
            try:
                for u in list_users():
                    if u.get('role') == 'super_admin':
                        continue
                    cur = u.get('permissions') or {}
                    if isinstance(cur, str):
                        try: cur = json.loads(cur)
                        except Exception: cur = {}
                    role = u.get('role') or 'operator'
                    default = get_role_default_permissions(role)
                    # 缺失默认项 → 自动补全
                    if not cur:
                        update_user(u['id'], {'permissions': default, 'custom_permissions': default})
                    else:
                        merged = dict(default)
                        if isinstance(cur, dict):
                            for k, v in cur.items():
                                if isinstance(v, bool):
                                    merged[k] = v
                        # 仅在不一致时才更新
                        if any(default.get(k) and not cur.get(k) for k in default):
                            update_user(u['id'], {'permissions': merged, 'custom_permissions': merged})
            except Exception as e:
                log_system('perm_migration_warn', str(e))
        except Exception:
            pass
        _app_initialized = True


# ==================== 页面路由 ====================

@app.route('/')
@require_auth
def index():
    resp = make_response(render_template('index.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


@app.route('/login')
def login_page():
    if 'user_id' in session:
        return redirect(url_for('index'))
    return render_template('login.html')


@app.route('/dashboard')
@require_auth
def dashboard():
    resp = make_response(render_template('dashboard.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


# ==================== 认证 API ====================

@app.route('/api/auth/login', methods=['POST'])
def api_login():
    data = request.get_json() or {}
    username = data.get('username', '').strip()
    password = data.get('password', '')
    if not username or not password:
        return jsonify({"code": 400, "message": "用户名和密码必填"}), 400
    user = get_user_by_username(username)
    if not user or not user.get('is_enabled', True):
        log_audit('login', 'auth', detail=f"username={username}", result='fail')
        return jsonify({"code": 401, "message": "用户名或密码错误"}), 401
    if user.get('password_hash') != hash_password(password):
        log_audit('login', 'auth', detail=f"username={username}", result='fail')
        return jsonify({"code": 401, "message": "用户名或密码错误"}), 401
    session['user_id'] = user['id']
    session['login_time'] = time.time()
    session.permanent = True
    log_audit('login', 'auth', detail=f"username={username}", result='success')
    log_operation('login', f"用户 {username} 登录成功")
    role = user.get('role') or 'operator'
    stored_perms = user.get('permissions') or {}
    if isinstance(stored_perms, str):
        try:
            stored_perms = json.loads(stored_perms)
        except Exception:
            stored_perms = {}
    # 实际生效权限直接是 user.permissions（前端 form 已存完整勾选状态）
    effective = dict(stored_perms) if isinstance(stored_perms, dict) else {}
    return jsonify({
        "code": 0,
        "data": {
            "id": user['id'],
            "username": user['username'],
            "display_name": user.get('display_name'),
            "role": role,
            "permissions": effective,                  # 实际生效的权限（直接来自DB）
            "role_default_permissions": get_role_default_permissions(role),  # 角色默认（仅供参考）
            "custom_permissions": effective,          # 同permissions（前端期望字段）
        },
        "message": "登录成功"
    })


@app.route('/api/auth/logout', methods=['POST'])
def api_logout():
    user_id = session.get('user_id')
    username = None
    if user_id:
        user = get_user(user_id)
        if user:
            username = user['username']
    session.clear()
    log_audit('logout', 'auth', detail=f"username={username}", result='success')
    return jsonify({"code": 0, "message": "已退出登录"})


@app.route('/api/auth/me', methods=['GET'])
@require_auth
def api_me():
    user = get_user(session['user_id'])
    if not user:
        return jsonify({"code": 401, "message": "用户不存在"}), 401
    role = user.get('role') or 'operator'
    stored_perms = user.get('permissions') or {}
    if isinstance(stored_perms, str):
        try:
            stored_perms = json.loads(stored_perms)
        except Exception:
            stored_perms = {}
    effective = merge_user_permissions(role, stored_perms)
    return jsonify({
        "code": 0,
        "data": {
            "id": user['id'],
            "username": user['username'],
            "display_name": user.get('display_name'),
            "role": role,
            "permissions": effective,
            "role_default_permissions": get_role_default_permissions(role),
            "custom_permissions": user.get('custom_permissions') or {},
        }
    })


# ==================== 角色权限元数据 API ====================
@app.route('/api/roles', methods=['GET'])
@require_auth
def api_list_roles():
    """返回所有角色及其默认权限，前端用户管理界面用"""
    return jsonify({
        "code": 0,
        "data": {
            "roles": list(ROLE_PERMISSIONS.keys()),
            "permissions": ROLE_PERMISSIONS,
            "modules": [{'key': k, 'name': n} for k, n in ALL_MODULES],
        }
    })


# ==================== 用户管理 API ====================

@app.route('/api/users', methods=['GET'])
@require_auth
@require_permission('users')
def api_list_users():
    return jsonify({"code": 0, "data": list_users()})


@app.route('/api/users', methods=['POST'])
@require_auth
@require_permission('users')
def api_add_user():
    data = request.get_json() or {}
    required = ['username', 'password']
    for field in required:
        if not data.get(field):
            return jsonify({"code": 400, "message": f"缺少必填字段: {field}"}), 400
    # 检查用户名重复
    if get_user_by_username(data['username']):
        return jsonify({"code": 400, "message": "用户名已存在"}), 400
    data['password_hash'] = hash_password(data.pop('password'))
    role = data.get('role', 'operator')
    # permissions 存为自定义覆盖项（与角色默认合并后生效）
    custom = data.get('custom_permissions')
    if custom is None:
        custom = data.get('permissions') or {}
    data['custom_permissions'] = custom if isinstance(custom, dict) else {}
    # permissions 字段保持存原始自定义覆盖
    data['permissions'] = data['custom_permissions']
    data['role'] = role
    data['is_enabled'] = data.get('is_enabled', True)
    user_id = add_user(data)
    log_audit('create', 'users', target_type='user', target_id=user_id, detail=f"create user {data.get('username')}")
    return jsonify({"code": 0, "data": {"id": user_id}, "message": "添加成功"})


@app.route('/api/users/<int:user_id>', methods=['PUT'])
@require_auth
@require_permission('users')
def api_update_user(user_id):
    data = request.get_json() or {}
    if 'password' in data:
        if not data['password']:
            data.pop('password')
        else:
            data['password_hash'] = hash_password(data.pop('password'))
    # custom_permissions 是细粒度覆盖；permissions 字段视为同样的覆盖
    if 'custom_permissions' in data and isinstance(data['custom_permissions'], dict):
        data['permissions'] = data['custom_permissions']
    elif 'permissions' in data and isinstance(data['permissions'], dict) and 'custom_permissions' not in data:
        # 兼容老接口
        data['custom_permissions'] = data['permissions']
    update_user(user_id, data)
    log_audit('update', 'users', target_type='user', target_id=user_id, detail=f"update user {user_id}")
    return jsonify({"code": 0, "message": "更新成功"})


@app.route('/api/users/<int:user_id>', methods=['DELETE'])
@require_auth
@require_permission('users')
def api_delete_user(user_id):
    if session.get('user_id') == user_id:
        return jsonify({"code": 400, "message": "不能删除当前登录用户"}), 400
    # 保护：至少保留一个超级管理员
    target = get_user(user_id)
    if target and target.get('role') == 'super_admin':
        sup_count = sum(1 for u in list_users() if u.get('role') == 'super_admin' and u.get('is_enabled'))
        if sup_count <= 1:
            return jsonify({"code": 400, "message": "系统至少保留一个启用的超级管理员"}), 400
    delete_user(user_id)
    log_audit('delete', 'users', target_type='user', target_id=user_id, detail=f"delete user {user_id}")
    return jsonify({"code": 0, "message": "删除成功"})


@app.route('/api/users/<int:user_id>/reset_password', methods=['POST'])
@require_auth
@require_permission('users')
def api_reset_password(user_id):
    data = request.get_json() or {}
    new_password = data.get('password')
    if not new_password:
        return jsonify({"code": 400, "message": "新密码必填"}), 400
    update_user(user_id, {'password_hash': hash_password(new_password)})
    log_audit('reset_password', 'users', target_type='user', target_id=user_id, detail=f"reset password for user {user_id}")
    return jsonify({"code": 0, "message": "密码重置成功"})


# ==================== 审计日志 API ====================

@app.route('/api/audit_logs', methods=['GET'])
@require_auth
@require_permission('audit')
def api_audit_logs():
    filters = {}
    if request.args.get('username'):
        filters['username'] = request.args.get('username')
    if request.args.get('action'):
        filters['action'] = request.args.get('action')
    if request.args.get('module'):
        filters['module'] = request.args.get('module')
    limit = min(int(request.args.get('limit', 500)), 2000)
    return jsonify({"code": 0, "data": list_audit_logs(limit=limit, filters=filters)})


# ==================== 设备管理 API ====================

@app.route('/api/devices', methods=['GET'])
@require_auth
def api_list_devices():
    filters = {}
    if request.args.get('is_enabled') is not None:
        filters['is_enabled'] = request.args.get('is_enabled') == '1'
    if request.args.get('vendor'):
        filters['vendor'] = request.args.get('vendor')
    if request.args.get('datacenter'):
        filters['datacenter'] = request.args.get('datacenter')
    return jsonify({"code": 0, "data": list_devices(filters)})


@app.route('/api/devices/<int:device_id>', methods=['GET'])
@require_auth
def api_get_device(device_id):
    dev = get_device(device_id)
    if not dev:
        return jsonify({"code": 404, "message": "设备不存在"}), 404
    return jsonify({"code": 0, "data": dev})


@app.route('/api/devices', methods=['POST'])
@require_auth
def api_add_device():
    data = request.get_json() or {}
    required = ['name', 'ip', 'vendor', 'username', 'password']
    for field in required:
        if not data.get(field):
            return jsonify({"code": 400, "message": f"缺少必填字段: {field}"}), 400
    device_id = add_device(data)
    log_audit('create', 'devices', target_type='device', target_id=device_id, detail=f"add device {data.get('name')}")
    log_operation('add_device', f"添加设备 {data.get('name')} ({data.get('ip')})")
    return jsonify({"code": 0, "data": {"id": device_id}, "message": "添加成功"})


@app.route('/api/devices/<int:device_id>', methods=['PUT'])
@require_auth
def api_update_device(device_id):
    data = request.get_json() or {}
    update_device(device_id, data)
    log_audit('update', 'devices', target_type='device', target_id=device_id, detail=f"update device {device_id}")
    return jsonify({"code": 0, "message": "更新成功"})


@app.route('/api/devices/<int:device_id>', methods=['DELETE'])
@require_auth
def api_delete_device(device_id):
    delete_device(device_id)
    log_audit('delete', 'devices', target_type='device', target_id=device_id, detail=f"delete device {device_id}")
    log_operation('delete_device', f"删除设备 ID={device_id}")
    return jsonify({"code": 0, "message": "删除成功"})


# ==================== 设备检测 API ====================

@app.route('/api/devices/<int:device_id>/detect', methods=['POST'])
@require_auth
def api_detect_device(device_id):
    dev = get_device(device_id)
    if not dev:
        return jsonify({"code": 404, "message": "设备不存在"}), 404
    _ensure_probe()
    result = _deep_detect_device(
        ip=dev['ip'],
        protocol=dev.get('protocol', 'ssh'),
        port=dev.get('port', 22),
        username=dev.get('username'),
        password=dev.get('password'),
        enable_password=dev.get('enable_password'),
        vendor=dev.get('vendor')
    )
    try:
        upsert_device_status_cache(device_id, result)
    except Exception:
        pass
    log_audit('detect', 'devices', target_type='device', target_id=device_id, detail=f"deep detect {dev['ip']}", result='success' if result.get('auth_success') else 'fail')
    return jsonify({"code": 0, "data": {"id": device_id, "name": dev['name'], "ip": dev['ip'], **result}})


@app.route('/api/devices/detect_batch', methods=['POST'])
@require_auth
def api_detect_devices_batch():
    data = request.get_json(silent=True) or {}
    device_ids = data.get('device_ids')
    devices = list_devices()
    if device_ids:
        devices = [d for d in devices if d['id'] in device_ids]

    _ensure_probe()
    results = []
    lock = threading.Lock()

    def _detect_one(d):
        if not d.get('is_enabled', True):
            r = {"id": d['id'], "name": d['name'], "ip": d['ip'], "reachable": False, "error": "设备已禁用", "latency_ms": None}
            with lock:
                results.append(r)
            return
        r = _deep_detect_device(
            ip=d['ip'],
            protocol=d.get('protocol', 'ssh'),
            port=d.get('port', 22),
            username=d.get('username'),
            password=d.get('password'),
            enable_password=d.get('enable_password'),
            vendor=d.get('vendor')
        )
        full = {"id": d['id'], "name": d['name'], "ip": d['ip'], **r}
        with lock:
            results.append(full)
        try:
            upsert_device_status_cache(d['id'], r)
        except Exception:
            pass

    from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
    max_workers = min(20, len(devices)) if devices else 1
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_detect_one, d): d for d in devices}
        try:
            for future in as_completed(futures, timeout=30):
                pass
        except FuturesTimeoutError:
            pass  # 部分超时，返回已获取的结果

    results.sort(key=lambda x: x['id'])
    log_audit('detect_batch', 'devices', detail=f"batch detect {len(devices)} devices")
    return jsonify({"code": 0, "data": results})


# ==================== 拓扑发现 API ====================

@app.route('/api/devices/<int:device_id>/discover_neighbors', methods=['POST'])
@require_auth
def api_discover_neighbors(device_id):
    """登录单台设备并发现 LLDP/CDP 邻居"""
    from core.topology import discover_single_device_neighbors
    result = discover_single_device_neighbors(device_id)
    log_audit('discover_neighbors', 'topology', target_type='device', target_id=device_id,
              detail=f"discover neighbors for device {device_id}",
              result='success' if result['status'] == 'success' else 'fail')
    return jsonify({"code": 0, "data": result})


@app.route('/api/topology/discover_all', methods=['POST'])
@require_auth
def api_discover_all_neighbors():
    """并发发现所有设备的邻居，构建全网拓扑"""
    data = request.get_json() or {}
    device_ids = data.get('device_ids')
    from core.topology import discover_all_devices_neighbors
    result = discover_all_devices_neighbors(device_ids=device_ids)
    log_audit('discover_all_neighbors', 'topology',
              detail=f"discover neighbors for {result['total']} devices, success={result['success']}, failed={result['failed']}",
              result='success' if result['failed'] == 0 else 'fail')
    return jsonify({"code": 0, "data": result})


@app.route('/api/topology', methods=['GET'])
@require_auth
def api_get_topology():
    """获取当前拓扑图数据（节点 + 边）"""
    from core.topology import build_topology_graph
    return jsonify({"code": 0, "data": build_topology_graph()})


@app.route('/api/topology/links', methods=['GET'])
@require_auth
def api_list_topology_links():
    """列出所有已发现的链路"""
    from core.topology import list_links
    return jsonify({"code": 0, "data": list_links()})


@app.route('/api/topology/clear', methods=['POST'])
@require_auth
def api_clear_topology():
    """清空拓扑数据"""
    from core.topology import clear_links
    data = request.get_json() or {}
    device_id = data.get('device_id')
    clear_links(device_id)
    return jsonify({"code": 0, "message": "已清空"})


# ==================== 设备状态缓存 API ====================

@app.route('/api/devices/status_cache', methods=['GET'])
@require_auth
def api_device_status_cache():
    return jsonify({"code": 0, "data": list_device_status_cache()})


# ==================== 配置备份操作 API ====================

@app.route('/api/config/<int:device_id>', methods=['POST'])
@require_auth
def api_config_sync_single(device_id):
    _ensure_config_sync()
    result = _sync_single_device_config(device_id)
    log_audit('config_sync', 'config', target_type='device', target_id=device_id,
              detail=f"sync device {device_id}", result='success' if result['status'] == 'success' else 'fail')
    log_network('config_sync', f"备份设备 {device_id}: {result.get('status', 'unknown')}")
    if result.get('status') != 'success':
        log_alert('config_sync_fail', f"设备 {device_id} 备份失败: {result.get('error_message', '未知错误')}")
    return jsonify({"code": 0 if result['status'] == 'success' else 500, "data": result})


@app.route('/api/config/all', methods=['POST'])
@require_auth
def api_config_sync_all():
    data = request.get_json() or {}
    device_ids = data.get('device_ids')
    _ensure_config_sync()
    result = _sync_all_devices_config(device_ids=device_ids)
    log_audit('config_sync_all', 'config', detail=f"sync all devices {device_ids or 'all'}", result='success')
    return jsonify({"code": 0, "data": result})


# ==================== 配置备份记录 API ====================

@app.route('/api/config_records', methods=['GET'])
@require_auth
def api_list_records():
    limit = int(request.args.get('limit', 100))
    offset = int(request.args.get('offset', 0))
    filters = {}
    if request.args.get('device_id'):
        filters['device_id'] = int(request.args.get('device_id'))
    if request.args.get('status'):
        filters['status'] = request.args.get('status')
    if request.args.get('error_type'):
        filters['error_type'] = request.args.get('error_type')
    return jsonify({"code": 0, "data": list_config_sync_records(limit, offset, filters)})


@app.route('/api/config_stats', methods=['GET'])
@require_auth
def api_config_stats():
    return jsonify({"code": 0, "data": get_config_sync_stats()})


# ==================== 定时任务 API ====================

@app.route('/api/schedules', methods=['GET'])
@require_auth
def api_list_schedules():
    from core.scheduler import get_schedule_running_status, get_scheduler_status
    schedules = list_schedules()
    running_status = get_schedule_running_status()
    scheduler_status = get_scheduler_status()
    for s in schedules:
        sid = s['id']
        srs = running_status.get(sid, {})
        s['is_running'] = srs.get('running', False)
        s['run_count'] = srs.get('run_count', 0)
        s['last_result'] = srs.get('last_result', '')
        s['started_at'] = srs.get('started_at', '')
        # 查找下次运行时间
        job_id = f"schedule_{sid}"
        job_info = next((j for j in scheduler_status.get('jobs', []) if j['id'] == job_id), None)
        s['next_run'] = job_info['next_run'] if job_info else None
    return jsonify({"code": 0, "data": schedules, "scheduler_running": scheduler_status['running']})


@app.route('/api/schedules', methods=['POST'])
@require_auth
def api_add_schedule():
    data = request.get_json() or {}
    if not data.get('name') or not data.get('cron_expression'):
        return jsonify({"code": 400, "message": "名称和Cron表达式必填"}), 400
    schedule_id = add_schedule(data)
    if data.get('is_enabled', True):
        _ensure_scheduler()
        # 检查调度器是否正在运行，只有运行中才添加任务
        from core.scheduler import get_scheduler_status
        sched_status = get_scheduler_status()
        if sched_status.get('running') and _add_schedule_job_fn:
            _add_schedule_job_fn(schedule_id, data['cron_expression'])
    log_audit('create', 'schedules', target_type='schedule', target_id=schedule_id, detail=f"add schedule {data.get('name')}")
    return jsonify({"code": 0, "data": {"id": schedule_id}, "message": "添加成功"})


@app.route('/api/schedules/<int:schedule_id>', methods=['PUT'])
@require_auth
def api_update_schedule(schedule_id):
    data = request.get_json() or {}
    update_schedule(schedule_id, data)
    _ensure_scheduler()
    if _remove_schedule_job_fn:
        _remove_schedule_job_fn(schedule_id)
    s = get_schedule(schedule_id)
    if s and s.get('is_enabled'):
        # 检查调度器是否正在运行，只有运行中才添加任务
        from core.scheduler import get_scheduler_status
        sched_status = get_scheduler_status()
        if sched_status.get('running') and _add_schedule_job_fn:
            _add_schedule_job_fn(schedule_id, s['cron_expression'])
    log_audit('update', 'schedules', target_type='schedule', target_id=schedule_id, detail=f"update schedule {schedule_id}")
    return jsonify({"code": 0, "message": "更新成功"})


@app.route('/api/schedules/<int:schedule_id>', methods=['DELETE'])
@require_auth
def api_delete_schedule(schedule_id):
    _ensure_scheduler()
    if _remove_schedule_job_fn:
        _remove_schedule_job_fn(schedule_id)
    delete_schedule(schedule_id)
    log_audit('delete', 'schedules', target_type='schedule', target_id=schedule_id, detail=f"delete schedule {schedule_id}")
    return jsonify({"code": 0, "message": "删除成功"})


@app.route('/api/schedules/<int:schedule_id>/run', methods=['POST'])
@require_auth
def api_run_schedule_now(schedule_id):
    """立即执行配置备份任务"""
    try:
        from core.database import get_schedule
        sched = get_schedule(schedule_id)
        if not sched:
            return jsonify({"code": 404, "message": "任务不存在"}), 404
        _ensure_scheduler()
        # 优先使用 scheduler.run_schedule_job（自带线程 + 状态追踪 + 防并发）
        if _run_schedule_job_fn:
            ok = _run_schedule_job_fn(schedule_id)
            if not ok:
                return jsonify({"code": 409, "message": "任务正在运行中，请勿重复触发"}), 409
        else:
            # 降级兼容
            import threading
            def _run_job():
                try:
                    if _run_schedule_job_fn:
                        _run_schedule_job_fn(schedule_id)
                except Exception as e:
                    import traceback
                    print(f"[ERROR] 立即执行任务 {schedule_id} 失败: {e}\n{traceback.format_exc()}")
            t = threading.Thread(target=_run_job, daemon=True)
            t.start()
        log_audit('run', 'schedules', target_type='schedule', target_id=schedule_id, detail=f"手动触发配置备份任务 {schedule_id}")
        return jsonify({"code": 0, "message": "任务已触发执行，可在【定时任务】页面或【配置记录】查看进度与结果"})
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/schedules/running_status', methods=['GET'])
@require_auth
def api_schedules_running_status():
    """获取所有备份任务的实时运行状态（轻量接口，供前端轮询）"""
    try:
        from core.scheduler import get_schedule_running_status, get_scheduler_status
        _ensure_scheduler()
        running = get_schedule_running_status()
        scheduler_status = get_scheduler_status()
        # 构造 history（最近一次运行的总结 + 下次运行时间）
        history = {}
        schedules = list_schedules()
        for s in schedules:
            sid = s['id']
            r = running.get(sid, {})
            # 下次运行时间
            job_id = f"schedule_{sid}"
            job_info = next((j for j in scheduler_status.get('jobs', []) if j['id'] == job_id), None)
            # 最近一次的结果：running 状态里如果有 last_run_at / last_result 优先用
            last_run_at = r.get('last_run_at', '')
            last_result = r.get('last_result', '')
            # 若没有，去数据库查这个任务关联的最近配置记录（按 schedule_id 无法直接过滤，先查最近 50 条 config_records 按 created_at desc 取第一个设备的 created_at 和 status）
            if not last_run_at:
                try:
                    from core.database import db_cursor
                    with db_cursor() as cursor:
                        cursor.execute("SELECT created_at, status, message FROM config_sync_records ORDER BY created_at DESC LIMIT 1")
                        row = cursor.fetchone()
                        if row:
                            # 这是全部记录的最近一条，不能精确对应 schedule_id，但可以作为兜底
                            if not last_result:
                                last_result = 'success' if row['status'] == 'success' else f"failed: {row['message'] or row['status']}"
                                last_run_at = row['created_at']
                except Exception:
                    pass
            history[sid] = {
                'next_run_at': job_info['next_run'] if job_info and job_info.get('next_run') else '',
                'last_run_at': last_run_at,
                'last_result': last_result,
                'run_count': r.get('run_count', 0),
            }
        return jsonify({"code": 0, "data": {
            "scheduler_running": scheduler_status.get('running', False),
            "running": running,  # {schedule_id: {running, started_at, processing_count/total_count?, ...}}
            "history": history,  # {schedule_id: {next_run_at, last_run_at, last_result, run_count}}
        }})
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/scheduler/start', methods=['POST'])
@require_auth
def api_start_scheduler():
    """启动定时调度器"""
    try:
        _ensure_scheduler()
        if _start_scheduler_fn:
            _start_scheduler_fn()
        log_audit('start', 'scheduler', detail="start scheduler")
        return jsonify({"code": 0, "message": "调度器已启动"})
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/scheduler/stop', methods=['POST'])
@require_auth
def api_stop_scheduler():
    """停止定时调度器"""
    try:
        _ensure_scheduler()
        if _stop_scheduler_fn:
            _stop_scheduler_fn()
        log_audit('stop', 'scheduler', detail="stop scheduler")
        return jsonify({"code": 0, "message": "调度器已停止"})
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/scheduler/reload', methods=['POST'])
@require_auth
def api_reload_scheduler():
    """重载定时调度器"""
    try:
        if _reload_scheduler_fn:
            _reload_scheduler_fn()
        log_audit('reload', 'scheduler', detail="reload scheduler")
        return jsonify({"code": 0, "message": "调度器已重载"})
    except Exception as e:
        return jsonify({"code": 500, "message": str(e)}), 500


# ==================== 系统配置 API ====================

@app.route('/api/public/login_background', methods=['GET'])
def api_public_login_background():
    """公开接口：获取登录背景（无需认证）"""
    cfg = get_system_config()
    bg = cfg.get('login_background', '')
    return jsonify({"code": 0, "data": {"login_background": bg}})

@app.route('/api/system_config', methods=['GET'])
@require_auth
def api_get_config():
    return jsonify({"code": 0, "data": get_system_config()})


@app.route('/api/system_config', methods=['PUT'])
@require_auth
def api_update_config():
    data = request.get_json() or {}
    update_system_config(data)
    log_audit('update', 'system', detail="update system config")
    return jsonify({"code": 0, "message": "配置已更新"})


@app.route('/api/system_config/test_email', methods=['POST'])
@require_auth
def api_test_email():
    data = request.get_json() or {}
    ok = send_email_alert(
        subject=data.get('subject', '测试邮件 - 网络设备管理系统'),
        body=data.get('body', '这是一封测试邮件，说明邮件配置正确。')
    )
    log_audit('test_email', 'system', detail="test email", result='success' if ok else 'fail')
    return jsonify({"code": 0 if ok else 500, "message": "发送成功" if ok else "发送失败，请检查日志"})


@app.route('/api/system_config/upload_background', methods=['POST'])
@require_auth
def api_upload_background():
    """上传登录背景图片"""
    if 'file' not in request.files:
        return jsonify({"code": 400, "message": "请上传图片文件"}), 400
    file = request.files['file']
    if not file.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp')):
        return jsonify({"code": 400, "message": "只支持图片文件（png/jpg/gif/bmp/webp）"}), 400

    app_dir = os.environ.get('DATA_DIR') or os.environ.get('APP_DIR') or os.getcwd()
    bg_dir = os.path.join(app_dir, 'static', 'backgrounds')
    os.makedirs(bg_dir, exist_ok=True)

    # 生成唯一文件名
    ext = os.path.splitext(file.filename)[1]
    import time as time_mod
    fname = f"login_bg_{int(time_mod.time())}{ext}"
    fpath = os.path.join(bg_dir, fname)
    file.save(fpath)

    # 更新数据库配置
    bg_url = f"/static/backgrounds/{fname}"
    update_system_config({'login_background': bg_url})
    log_audit('upload_background', 'system', detail=f"upload login background: {fname}")
    log_system('bg_upload', f"登录背景已更新: {fname}")
    return jsonify({"code": 0, "data": {"url": bg_url, "filename": fname}})


# ==================== 日志 API ====================

@app.route('/api/logs', methods=['GET'])
@require_auth
def api_list_logs():
    return jsonify({"code": 0, "data": get_log_files()})


@app.route('/api/logs/<filename>', methods=['GET'])
@require_auth
def api_read_log(filename):
    limit = int(request.args.get('limit', 500))
    return jsonify({"code": 0, "data": read_log_file(filename, limit)})


@app.route('/api/logs/type/<log_type>', methods=['GET'])
@require_auth
def api_read_log_by_type(log_type):
    """按类型读取今日日志：system/operation/alert/audit/network"""
    from core.logger import get_logs_by_type
    limit = int(request.args.get('limit', 500))
    return jsonify({"code": 0, "data": get_logs_by_type(log_type, limit)})


# ==================== Excel 导入导出 API ====================

@app.route('/api/devices/template', methods=['GET'])
@require_auth
def api_download_template():
    _ensure_excel()
    if not _check_openpyxl():
        return jsonify({"code": 500, "message": "openpyxl 未安装"}), 500
    try:
        data = _generate_template_bytes()
        from io import BytesIO
        return send_file(
            BytesIO(data),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name='设备导入模板.xlsx',
        )
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/devices/export', methods=['GET'])
@require_auth
def api_export_devices():
    _ensure_excel()
    if not _check_openpyxl():
        return jsonify({"code": 500, "message": "openpyxl 未安装"}), 500
    try:
        devices = list_devices()
        data = _export_devices_to_bytes(devices)
        from io import BytesIO
        return send_file(
            BytesIO(data),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name='设备列表.xlsx',
        )
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


@app.route('/api/devices/import', methods=['POST'])
@require_auth
def api_import_devices():
    _ensure_excel()
    if not _check_openpyxl():
        return jsonify({"code": 500, "message": "openpyxl 未安装"}), 500
    if 'file' not in request.files:
        return jsonify({"code": 400, "message": "请上传文件"}), 400
    file = request.files['file']
    if not file.filename.endswith('.xlsx'):
        return jsonify({"code": 400, "message": "只支持 .xlsx 文件"}), 400
    tmp_path = None
    try:
        import tempfile
        # parse_excel_file 接收的是文件路径，将 bytes 写入临时文件
        content = file.read()
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as tmp:
            tmp.write(content)
            tmp_path = tmp.name
        devices, parse_errors = _parse_excel_file(tmp_path)
        if parse_errors:
            logger_msg = "; ".join(parse_errors[:5])
        imported = 0
        failed = 0
        for d in devices:
            try:
                add_device(d)
                imported += 1
            except Exception:
                failed += 1
        log_audit('import', 'devices', detail=f"import {imported} devices, failed={failed}, parse_errors={len(parse_errors)}")
        log_operation('import_devices', f"批量导入设备 {imported} 台成功，失败 {failed} 台，解析错误 {len(parse_errors)} 条")
        return jsonify({"code": 0, "data": {"imported": imported, "failed": failed, "parse_errors": parse_errors[:20]}})
    except Exception as e:
        import traceback
        log_alert('import_devices_fail', f"批量导入设备失败: {str(e)[:100]}")
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500
    finally:
        # 清理临时文件
        if tmp_path:
            try:
                import os as _os
                if _os.path.isfile(tmp_path):
                    _os.unlink(tmp_path)
            except Exception:
                pass


@app.route('/api/devices/template_to_file', methods=['GET'])
@require_auth
def api_download_template_to_file():
    """下载模板到文件"""
    _ensure_excel()
    if not _check_openpyxl():
        return jsonify({"code": 500, "message": "openpyxl 未安装"}), 500
    try:
        import tempfile
        import os
        tmpdir = os.environ.get('APP_DIR') or tempfile.gettempdir()
        path = os.path.join(tmpdir, '设备导入模板.xlsx')
        from core.excel_importer import generate_template_to_file
        result_path = generate_template_to_file(path)
        return send_file(
            result_path,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name='设备导入模板.xlsx',
        )
    except Exception as e:
        import traceback
        return jsonify({"code": 500, "message": str(e), "detail": traceback.format_exc()}), 500


# ==================== 网络探测 API ====================

@app.route('/api/probe/ping', methods=['POST'])
@require_auth
def api_probe_ping():
    data = request.get_json() or {}
    ip = data.get('ip')
    if not ip:
        return jsonify({"code": 400, "message": "IP 必填"}), 400
    _ensure_probe()
    result = _ping_device(ip)
    return jsonify({"code": 0, "data": result})


@app.route('/api/probe/scan', methods=['POST'])
@require_auth
def api_probe_scan():
    data = request.get_json() or {}
    # 兼容前端传 range 或 ip_range
    ip_range = data.get('range') or data.get('ip_range')
    if not ip_range:
        return jsonify({"code": 400, "message": "IP范围必填"}), 400
    _ensure_probe()

    # 预览模式：只解析IP段，不执行扫描
    if data.get('preview_only'):
        try:
            ips = _parse_ip_range(ip_range)
            return jsonify({"code": 0, "data": {
                "ips": ips, "count": len(ips), "truncated": False
            }})
        except Exception as e:
            return jsonify({"code": 400, "message": f"IP段解析失败: {str(e)}"}), 400

    # 深度模式：先解析IP，再返回IP列表（前端会再调 batch 接口逐个探测）
    if data.get('deep'):
        try:
            ips = _parse_ip_range(ip_range)
            return jsonify({"code": 0, "data": {
                "ips": ips, "count": len(ips), "truncated": False
            }})
        except Exception as e:
            return jsonify({"code": 400, "message": f"IP段解析失败: {str(e)}"}), 400

    # 正常 ping 扫描模式
    result = _scan_network(ip_range)
    return jsonify({"code": 0, "data": result})


@app.route('/api/probe/stream_scan', methods=['POST'])
@require_auth
def api_probe_stream_scan():
    """SSE 流式探测 - 实时返回结果，探测到一个显示一个"""
    data = request.get_json() or {}
    ip_range = data.get('range') or data.get('ip_range')
    if not ip_range:
        return jsonify({"code": 400, "message": "IP范围必填"}), 400
    _ensure_probe()

    deep = data.get('deep', False)
    username = data.get('username')
    password = data.get('password')
    protocol = data.get('protocol', 'ssh')

    try:
        ips = _parse_ip_range(ip_range)
    except Exception as e:
        return jsonify({"code": 400, "message": f"IP段解析失败: {str(e)}"}), 400

    def generate():
        yield f"data: {json.dumps({'type': 'start', 'total': len(ips)})}\n\n"
        alive_count = 0
        reachable_ips = []

        if not deep:
            # 纯Ping扫描 - 逐个ping并流式返回
            from core.network_probe import _run_ping, tcp_probe
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as executor:
                future_map = {executor.submit(_run_ping, ip, 1): ip for ip in ips}
                for future in concurrent.futures.as_completed(future_map):
                    ip = future_map[future]
                    try:
                        ping_res = future.result()
                        item = {
                            "ip": ip,
                            "reachable": ping_res.get("reachable", False),
                            "latency_ms": ping_res.get("latency_ms"),
                            "open_ports": [],
                            "error": ping_res.get("error"),
                        }
                        if item["reachable"]:
                            alive_count += 1
                            reachable_ips.append(ip)
                        yield f"data: {json.dumps({'type': 'result', 'data': item})}\n\n"
                    except Exception as e:
                        yield f"data: {json.dumps({'type': 'result', 'data': {'ip': ip, 'reachable': False, 'error': str(e)}})}\n\n"

            # 对存活IP进行端口扫描 - 并发模式
            common_ports = [22, 23, 80, 443, 161, 8080]
            if reachable_ips:
                port_worker = min(64, max(16, len(reachable_ips) * len(common_ports) // 8))

                def _scan_one_port(ip: str, port: int) -> Tuple[str, int, bool]:
                    try:
                        r = tcp_probe(ip, port, timeout=1)
                        return ip, port, bool(r.get("open"))
                    except Exception:
                        return ip, port, False

                port_map: Dict[str, List[int]] = {ip: [] for ip in reachable_ips}
                with concurrent.futures.ThreadPoolExecutor(max_workers=port_worker) as executor:
                    futures = [
                        executor.submit(_scan_one_port, ip, port)
                        for ip in reachable_ips
                        for port in common_ports
                    ]
                    for f in concurrent.futures.as_completed(futures):
                        try:
                            ip, port, is_open = f.result()
                            if is_open:
                                port_map[ip].append(port)
                        except Exception:
                            pass

                for ip in reachable_ips:
                    item = {"ip": ip, "open_ports": sorted(port_map.get(ip, []))}
                    yield f"data: {json.dumps({'type': 'ports', 'data': item})}\n\n"

        else:
            # 深度探测 - 并发+逐个流式返回
            from core.network_probe import deep_detect_device
            import concurrent.futures

            def _probe_one(ip: str):
                try:
                    if username and password:
                        r = deep_detect_device(ip, protocol=protocol, username=username, password=password)
                    else:
                        r = deep_detect_device(ip, protocol=protocol)
                    return ip, r
                except Exception as e:
                    return ip, {"ip": ip, "reachable": False, "error": str(e)}

            workers = min(16, max(2, len(ips)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                future_map = {executor.submit(_probe_one, ip): ip for ip in ips}
                for future in concurrent.futures.as_completed(future_map):
                    try:
                        ip, r = future.result()
                        if r.get('ping_reachable'):
                            alive_count += 1
                        yield f"data: {json.dumps({'type': 'result', 'data': r})}\n\n"
                    except Exception as e:
                        ip = future_map[future]
                        yield f"data: {json.dumps({'type': 'result', 'data': {'ip': ip, 'reachable': False, 'error': str(e)}})}\n\n"

        yield f"data: {json.dumps({'type': 'done', 'total': len(ips), 'alive': alive_count})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        }
    )


@app.route('/api/probe/auto_detect', methods=['POST'])
@require_auth
def api_auto_detect():
    data = request.get_json() or {}
    ip = data.get('ip')
    if not ip:
        return jsonify({"code": 400, "message": "IP 必填"}), 400
    _ensure_probe()
    from core.network_probe import auto_detect_device
    result = auto_detect_device(ip)
    return jsonify({"code": 0, "data": result})


@app.route('/api/probe/batch', methods=['POST'])
@require_auth
def api_batch_probe():
    data = request.get_json() or {}
    # 兼容前端传 ips 或 ip_list
    ip_list = data.get('ips') or data.get('ip_list', [])
    if not ip_list:
        return jsonify({"code": 400, "message": "IP列表必填"}), 400
    _ensure_probe()

    # 深度探测模式：带用户名/密码/协议
    username = data.get('username')
    password = data.get('password')
    protocol = data.get('protocol', 'ssh')

    results = []
    lock = threading.Lock()
    from core.network_probe import deep_detect_device

    def _probe_one(ip):
        try:
            if username and password:
                r = deep_detect_device(ip, protocol=protocol, username=username, password=password)
            else:
                r = deep_detect_device(ip, protocol=protocol)
            with lock:
                results.append(r)
        except Exception as e:
            with lock:
                results.append({"ip": ip, "error": str(e), "reachable": False})

    # 并行探测，使用线程池控制并发
    from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
    max_workers = min(20, len(ip_list))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_probe_one, ip): ip for ip in ip_list}
        try:
            for future in as_completed(futures, timeout=60):
                pass
        except FuturesTimeoutError:
            pass  # 部分超时，返回已获取的结果

    return jsonify({"code": 0, "data": results})


# ==================== 远程终端 API ====================

@app.route('/api/terminal/connect', methods=['POST'])
@require_auth
def api_terminal_connect():
    data = request.get_json() or {}
    device_id = data.get('device_id')
    if not device_id:
        return jsonify({"code": 400, "message": "设备ID必填"}), 400
    dev = get_device(device_id)
    if not dev:
        return jsonify({"code": 404, "message": "设备不存在"}), 404

    _ensure_netmiko()
    if not _netmiko:
        return jsonify({"code": 500, "message": "netmiko 未安装"}), 500

    try:
        from core.device_connector import resolve_device_type
        device_type = resolve_device_type(dev.get('vendor'))

        protocol = dev.get('protocol', 'ssh')
        if protocol == 'telnet':
            telnet_map = {
                'cisco_ios': 'cisco_ios_telnet',
                'cisco_asa': 'cisco_asa_telnet',
                'hp_comware': 'hp_comware_telnet',
                'huawei': 'huawei_telnet',
                'huawei_vrpv8': 'huawei_telnet',
                'ruijie_os': 'cisco_ios_telnet',
                'zte_zxros': 'zte_zxros_telnet',
                'juniper_junos': 'juniper_junos_telnet',
            }
            device_type = telnet_map.get(device_type, 'cisco_ios_telnet')

        params = {
            'device_type': device_type,
            'host': dev['ip'],
            'port': dev.get('port', 22 if protocol == 'ssh' else 23),
            'username': dev.get('username'),
            'password': dev.get('password'),
            'timeout': 30,
            'conn_timeout': 30,
            'banner_timeout': 30,
            'fast_cli': False,
        }
        if dev.get('enable_password'):
            params['secret'] = dev.get('enable_password')

        from netmiko import ConnectHandler
        conn = ConnectHandler(**params)
        try:
            if dev.get('enable_password'):
                conn.enable()
        except Exception:
            pass

        session = _get_terminal_session()
        session['conn'] = conn
        session['vendor'] = dev.get('vendor', '')
        session['output'] = ''

        prompt = ''
        try:
            prompt = conn.find_prompt()
        except Exception:
            pass

        log_audit('terminal_connect', 'terminal', target_type='device', target_id=device_id, detail=f"connect to {dev['ip']}")
        return jsonify({"code": 0, "data": {"prompt": prompt, "vendor": dev.get('vendor', '')}})
    except Exception as e:
        error = str(e).lower()
        err_type = "连接失败"
        if 'authentication' in error or 'auth' in error or 'password' in error:
            err_type = "认证失败：用户名或密码错误"
        elif 'refused' in error:
            err_type = "连接被拒绝：端口未开放"
        elif 'timeout' in error:
            err_type = "连接超时：设备不可达或响应慢"
        elif 'unreachable' in error:
            err_type = "网络不可达"
        log_audit('terminal_connect', 'terminal', target_type='device', target_id=device_id, detail=f"connect failed: {err_type}", result='fail')
        return jsonify({"code": 500, "message": f"{err_type} ({str(e)[:100]})"}), 500


@app.route('/api/terminal/send', methods=['POST'])
@require_auth
def api_terminal_send():
    data = request.get_json() or {}
    command = data.get('command', '')
    session = _get_terminal_session()
    if not session['conn']:
        return jsonify({"code": 400, "message": "未连接"}), 400
    try:
        output = session['conn'].send_command(command)
        return jsonify({"code": 0, "data": {"output": output}})
    except Exception as e:
        return jsonify({"code": 500, "message": str(e)}), 500


@app.route('/api/terminal/close', methods=['POST'])
@require_auth
def api_terminal_close():
    session = _get_terminal_session()
    if session['conn']:
        try:
            session['conn'].disconnect()
        except Exception:
            pass
        session['conn'] = None
        session['output'] = ''
        session['vendor'] = ''
    return jsonify({"code": 0, "message": "已断开"})


@app.route('/api/terminal/launch_external', methods=['POST'])
@require_auth
def api_terminal_launch_external():
    """启动外部终端工具"""
    data = request.get_json() or {}
    tool = data.get('tool', 'cmd')
    ip = data.get('ip', '')
    port = data.get('port', 22)
    protocol = data.get('protocol', 'ssh')
    username = data.get('username', '')

    import subprocess
    import os

    tool_names = {
        'cmd': 'CMD命令行',
        'putty': 'PuTTY',
        'xshell': 'Xshell',
        'moba': 'MobaXterm',
    }

    try:
        if tool == 'cmd':
            subprocess.Popen(['cmd', '/c', 'start', '', 'telnet', ip, str(port)])
        elif tool == 'putty':
            path = 'putty.exe'
            if not os.path.isfile(path):
                for p in [r'C:\Program Files\PuTTY\putty.exe', r'C:\PuTTY\putty.exe']:
                    if os.path.isfile(p):
                        path = p
                        break
            if not os.path.isfile(path):
                return jsonify({"code": 404, "message": "未找到 PuTTY，请确认已安装"}), 404
            cmd = [path, f'-{protocol}', ip, '-P', str(port)]
            if username:
                cmd.extend(['-l', username])
            subprocess.Popen(cmd)
        elif tool == 'xshell':
            path = 'Xshell.exe'
            if not os.path.isfile(path):
                for p in [r'C:\Program Files\NetSarang\Xshell 7\Xshell.exe', r'C:\Program Files (x86)\NetSarang\Xshell\Xshell.exe']:
                    if os.path.isfile(p):
                        path = p
                        break
            if not os.path.isfile(path):
                return jsonify({"code": 404, "message": "未找到 Xshell，请确认已安装"}), 404
            subprocess.Popen([path, f'{protocol}://{username}@{ip}:{port}'])
        elif tool == 'moba':
            path = 'MobaXterm.exe'
            if not os.path.isfile(path):
                for p in [r'C:\Program Files (x86)\Mobatek\MobaXterm\MobaXterm.exe', r'C:\Program Files\Mobatek\MobaXterm\MobaXterm.exe']:
                    if os.path.isfile(p):
                        path = p
                        break
            if not os.path.isfile(path):
                return jsonify({"code": 404, "message": "未找到 MobaXterm，请确认已安装"}), 404
            subprocess.Popen([path, '-new', f'session:{protocol}://{username}@{ip}:{port}'])
        else:
            return jsonify({"code": 400, "message": f"不支持的工具: {tool}"}), 400

        log_audit('launch_external', 'terminal', detail=f"launch {tool} for {ip}:{port}")
        log_operation('launch_external_tool', f"启动外部工具 {tool_names.get(tool, tool)} 连接 {ip}:{port}")
        return jsonify({"code": 0, "data": {"tool_name": tool_names.get(tool, tool)}})
    except Exception as e:
        log_alert('launch_external_fail', f"启动外部工具失败: {str(e)[:100]}")
        return jsonify({"code": 500, "message": f"启动失败: {str(e)}"}), 500


@app.route('/api/terminal/status', methods=['GET'])
@require_auth
def api_terminal_status():
    session = _get_terminal_session()
    return jsonify({"code": 0, "data": {"connected": session['conn'] is not None, "vendor": session['vendor']}})


# ==================== 系统信息 API ====================

@app.route('/api/system/info', methods=['GET'])
def api_system_info():
    import platform
    return jsonify({
        "code": 0,
        "data": {
            "python_version": sys.version,
            "platform": platform.platform(),
            "frozen": getattr(sys, 'frozen', False),
            "app_dir": os.environ.get('APP_DIR', os.getcwd()),
            "data_dir": os.environ.get('DATA_DIR', ''),
        }
    })


if __name__ == '__main__':
    init_db()
    app.run(host='127.0.0.1', port=5000, debug=False, use_reloader=False)