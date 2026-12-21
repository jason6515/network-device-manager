# -*- coding: utf-8 -*-
"""
网络设备管理系统 - 桌面应用入口
优化版：延迟加载、多线程并行、可停止的服务器、完善的托盘功能
"""
import os
import sys
import threading
import webbrowser
import time
import traceback
import signal
import socket

# ====== 第一阶段：快速启动（只加载轻量模块）======

# 确定应用目录（代码/模板所在目录，打包后可能被覆盖）
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

os.chdir(APP_DIR)
sys.path.insert(0, APP_DIR)
os.environ['APP_DIR'] = APP_DIR

# ====== 数据持久化目录（独立于应用目录，不受重新打包影响）======
# Windows: %APPDATA%/网络设备管理系统/
# Linux/Mac: ~/.network_manager/
if sys.platform == 'win32':
    _appdata = os.environ.get('APPDATA') or os.path.expanduser('~')
    DATA_DIR = os.path.join(_appdata, '网络设备管理系统')
else:
    DATA_DIR = os.path.join(os.path.expanduser('~'), '.network_manager')
os.makedirs(DATA_DIR, exist_ok=True)
os.environ['DATA_DIR'] = DATA_DIR

# 日志目录（放在持久化数据目录下）
LOG_DIR = os.path.join(DATA_DIR, 'logs')
os.makedirs(LOG_DIR, exist_ok=True)


def _migrate_old_data():
    """启动时自动迁移旧数据（从 APP_DIR 迁移到 DATA_DIR）"""
    import shutil
    old_data_dir = os.path.join(APP_DIR, 'data')
    old_logs_dir = os.path.join(APP_DIR, 'logs')
    old_static_dir = os.path.join(APP_DIR, 'static')
    new_data_dir = os.path.join(DATA_DIR, 'data')
    new_logs_dir = LOG_DIR
    new_static_dir = os.path.join(DATA_DIR, 'static')
    os.makedirs(new_data_dir, exist_ok=True)
    os.makedirs(new_logs_dir, exist_ok=True)

    # 迁移数据库
    old_db = os.path.join(old_data_dir, 'network_manager.db')
    new_db = os.path.join(new_data_dir, 'network_manager.db')
    if os.path.isfile(old_db) and not os.path.isfile(new_db):
        try:
            shutil.copy2(old_db, new_db)
            # 同时迁移 WAL 和 SHM 文件
            for ext in ['-wal', '-shm']:
                src = old_db + ext
                if os.path.isfile(src):
                    shutil.copy2(src, new_db + ext)
        except Exception:
            pass

    # 迁移密钥文件
    old_key = os.path.join(old_data_dir, '.secret_key')
    new_key = os.path.join(new_data_dir, '.secret_key')
    if os.path.isfile(old_key) and not os.path.isfile(new_key):
        try:
            shutil.copy2(old_key, new_key)
        except Exception:
            pass

    # 迁移日志文件
    if os.path.isdir(old_logs_dir):
        for fname in os.listdir(old_logs_dir):
            src = os.path.join(old_logs_dir, fname)
            dst = os.path.join(new_logs_dir, fname)
            if os.path.isfile(src) and not os.path.isfile(dst):
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass

    # 迁移静态文件（上传的背景图等）
    if os.path.isdir(old_static_dir):
        os.makedirs(new_static_dir, exist_ok=True)
        for item in os.listdir(old_static_dir):
            src = os.path.join(old_static_dir, item)
            dst = os.path.join(new_static_dir, item)
            if os.path.isdir(src) and not os.path.isdir(dst):
                try:
                    shutil.copytree(src, dst)
                except Exception:
                    pass
            elif os.path.isfile(src) and not os.path.isfile(dst):
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass

    # 迁移配置文件目录
    old_configs = os.path.join(APP_DIR, 'configs')
    new_configs = os.path.join(DATA_DIR, 'configs')
    if os.path.isdir(old_configs) and not os.path.isdir(new_configs):
        try:
            shutil.copytree(old_configs, new_configs)
        except Exception:
            pass

# 执行数据迁移
_migrate_old_data()


def log(msg):
    """写入日志文件"""
    today = time.strftime('%Y%m%d')
    log_path = os.path.join(LOG_DIR, f'network_manager_{today}.log')
    try:
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] {msg}\n')
    except Exception:
        pass


# ====== 修复 console=False 时 stdout/stderr 为 None 的问题 ======
class _LogWriter:
    """将 stdout/stderr 输出重定向到日志文件（兼容 click/Flask 的完整文件对象接口）"""
    def __init__(self, log_name):
        self.log_name = log_name
        self._buffer = ''
        self.encoding = 'utf-8'
        self.errors = 'replace'
        self.mode = 'w'
        self.newlines = None
        self.closed = False
        self.name = f'<{log_name}_log_writer>'
        self._line_count = 0

    def write(self, s):
        if not s:
            return 0
        if isinstance(s, bytes):
            try:
                s = s.decode(self.encoding, self.errors)
            except Exception:
                s = repr(s)
        try:
            written = len(s)
        except Exception:
            written = 0
        self._buffer += s
        while '\n' in self._buffer:
            line, self._buffer = self._buffer.split('\n', 1)
            self._line_count += 1
            log(f"[{self.log_name}] {line.rstrip()}")
        return written

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        if self._buffer:
            self._line_count += 1
            log(f"[{self.log_name}] {self._buffer.rstrip()}")
            self._buffer = ''

    def isatty(self):
        return False

    def readable(self):
        return False

    def writable(self):
        return True

    def seekable(self):
        return False

    def fileno(self):
        return -1

    def tell(self):
        return self._line_count

    def truncate(self, size=None):
        return 0

    def close(self):
        self.flush()
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False


def _patch_std_streams():
    """修复所有标准输出流，确保 click/Flask 等库在 console=False 时仍能正常工作"""
    def _needs_patch(stream):
        if stream is None:
            return True
        if not hasattr(stream, 'write'):
            return True
        if stream.write is None:
            return True
        try:
            if hasattr(stream, 'fileno') and callable(stream.fileno):
                fn = stream.fileno()
                if fn < 0 and not isinstance(stream, _LogWriter):
                    return True
        except Exception:
            return True
        return False

    # 修补 sys.stdout / sys.__stdout__
    if _needs_patch(sys.stdout):
        _out = _LogWriter('STDOUT')
        sys.stdout = _out
    if not hasattr(sys, '__stdout__') or _needs_patch(sys.__stdout__):
        sys.__stdout__ = sys.stdout

    # 修补 sys.stderr / sys.__stderr__
    if _needs_patch(sys.stderr):
        _err = _LogWriter('STDERR')
        sys.stderr = _err
    if not hasattr(sys, '__stderr__') or _needs_patch(sys.__stderr__):
        sys.__stderr__ = sys.stderr

    # 防止 Flask/click 在其他地方引用空的流
    try:
        import click.utils
        if hasattr(click.utils, '_default_text_stdout'):
            try:
                _orig_out = click.utils._default_text_stdout()
                if _orig_out is None or (hasattr(_orig_out, 'write') and _orig_out.write is None):
                    click.utils._default_text_stdout = lambda: sys.stdout
            except Exception:
                click.utils._default_text_stdout = lambda: sys.stdout
        if hasattr(click.utils, '_default_text_stderr'):
            try:
                _orig_err = click.utils._default_text_stderr()
                if _orig_err is None or (hasattr(_orig_err, 'write') and _orig_err.write is None):
                    click.utils._default_text_stderr = lambda: sys.stderr
            except Exception:
                click.utils._default_text_stderr = lambda: sys.stderr
    except Exception:
        pass

    return True


# 在任何重型模块（尤其是 Flask/click）被导入之前，先执行补丁
_patch_std_streams()

# 额外的安全网
os.environ.setdefault('FLASK_SKIP_DOTENV', '1')
os.environ.pop('WERKZEUG_RUN_MAIN', None)


# ============ 全局状态 ============
server_thread = None
server_running = False
server_starting = False
server_stopping = False
http_server = None  # 保存 HTTP 服务器引用，用于停止
host = '127.0.0.1'
port = 5000
tray_icon = None

# 延迟加载的模块引用
_web_app = None
_web_init_db = None
_web_start_scheduler = None
_web_stop_scheduler = None


def write_crash_log(exc_type, exc_value, exc_tb):
    """写入崩溃日志"""
    crash_path = os.path.join(LOG_DIR, 'crash.log')
    try:
        with open(crash_path, 'a', encoding='utf-8') as f:
            f.write(f'\n{"="*60}\n')
            f.write(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] 程序崩溃\n')
            f.write(f'{"="*60}\n')
            traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
    except Exception:
        pass


def _excepthook(exc_type, exc_value, exc_tb):
    write_crash_log(exc_type, exc_value, exc_tb)
    sys.__excepthook__(exc_type, exc_value, exc_tb)

sys.excepthook = _excepthook


def create_icon_image():
    """创建托盘图标"""
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGB', (64, 64), color=(66, 126, 234))
        dc = ImageDraw.Draw(img)
        dc.rectangle([10, 10, 54, 54], outline='white', width=3)
        dc.rectangle([18, 18, 46, 46], outline='white', width=2)
        dc.line([22, 32, 42, 32], fill='white', width=2)
        dc.line([32, 22, 32, 42], fill='white', width=2)
        return img
    except Exception as e:
        log(f"创建图标失败: {e}")
        return None


def _create_running_icon():
    """创建运行状态图标（绿色）"""
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGB', (64, 64), color=(34, 197, 94))
        dc = ImageDraw.Draw(img)
        dc.rectangle([10, 10, 54, 54], outline='white', width=3)
        dc.rectangle([18, 18, 46, 46], outline='white', width=2)
        dc.line([22, 32, 42, 32], fill='white', width=2)
        dc.line([32, 22, 32, 42], fill='white', width=2)
        return img
    except Exception:
        return None


def _create_stopped_icon():
    """创建停止状态图标（灰色）"""
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGB', (64, 64), color=(107, 114, 128))
        dc = ImageDraw.Draw(img)
        dc.rectangle([10, 10, 54, 54], outline='white', width=3)
        dc.rectangle([18, 18, 46, 46], outline='white', width=2)
        # 停止图标 - 方块
        dc.rectangle([24, 24, 40, 40], fill='white')
        return img
    except Exception:
        return None


def _lazy_load_web_app():
    """延迟加载 web.app（包含 Flask 等模块）"""
    global _web_app, _web_init_db, _web_start_scheduler, _web_stop_scheduler
    if _web_app is not None:
        return _web_app
    log("延迟加载 Web 模块...")
    from web.app import app, init_db, start_scheduler, stop_scheduler
    _web_app = app
    _web_init_db = init_db
    _web_start_scheduler = start_scheduler
    _web_stop_scheduler = stop_scheduler
    log("Web 模块加载完成")
    return _web_app


def _update_tray_status(status="stopped"):
    """更新托盘图标状态"""
    global tray_icon
    if not tray_icon:
        return
    try:
        if status == "running":
            tray_icon.title = "网络设备管理系统 - 运行中"
            img = _create_running_icon()
            if img:
                tray_icon.icon = img
        elif status == "starting":
            tray_icon.title = "网络设备管理系统 - 启动中..."
        elif status == "stopping":
            tray_icon.title = "网络设备管理系统 - 停止中..."
        else:
            tray_icon.title = "网络设备管理系统 - 已停止"
            img = _create_stopped_icon()
            if img:
                tray_icon.icon = img
    except Exception as e:
        log(f"更新托盘状态失败: {e}")


def _safe_echo_patch():
    """安全的 echo 补丁"""
    try:
        import click
        import click.utils
        def _safe_echo(message=None, file=None, nl=True, err=False, color=None, **kwargs):
            if file is None:
                file = sys.stderr if err else sys.stdout
            if file is None:
                file = sys.stderr if err else sys.stdout
            if file is not None and hasattr(file, 'write'):
                try:
                    if message is not None:
                        file.write(str(message))
                    if nl:
                        file.write('\n')
                    try:
                        file.flush()
                    except Exception:
                        pass
                except Exception:
                    pass
        try:
            click.echo = _safe_echo
            click.utils.echo = _safe_echo
        except Exception:
            pass
    except Exception:
        pass


def start_server():
    """启动后端服务（在子线程中运行）"""
    global server_running, server_starting, http_server
    server_starting = True
    server_stopping = False
    _update_tray_status("starting")
    
    try:
        app = _lazy_load_web_app()

        # === 二次安全补丁：Flask/click 已被导入，再次强制修补其内部流引用 ===
        _safe_echo_patch()

        log("初始化数据库 ...")
        _web_init_db()
        log("启动定时调度器 ...")
        _web_start_scheduler()
        
        # 确保 HTTP 服务器可用
        if http_server is not None:
            try:
                http_server.shutdown()
                http_server.server_close()
            except Exception:
                pass
            http_server = None

        # 在调用 app.run 前再检查一遍 stdout/stderr
        try:
            if sys.stdout is None or not hasattr(sys.stdout, 'write'):
                sys.stdout = _LogWriter('STDOUT')
            if sys.stderr is None or not hasattr(sys.stderr, 'write'):
                sys.stderr = _LogWriter('STDERR')
        except Exception:
            pass

        log(f"启动 Web 服务: http://{host}:{port}")
        
        # 使用自定义服务器以便支持停止
        from werkzeug.serving import make_server
        http_server = make_server(host, port, app, threaded=True)
        
        server_running = True
        server_starting = False
        _update_tray_status("running")
        log(f"Web服务已启动: http://{host}:{port}")
        
        # 启动服务器
        http_server.serve_forever()
        
    except Exception as e:
        server_running = False
        server_starting = False
        http_server = None
        log(f"服务启动失败: {e}")
        log(traceback.format_exc())
        _update_tray_status("stopped")


def stop_server():
    """停止后端服务"""
    global server_running, server_stopping, http_server
    
    if not server_running and not server_starting:
        log("服务未在运行")
        return True
    
    server_stopping = True
    _update_tray_status("stopping")
    
    log("正在停止服务...")
    
    try:
        # 先停止调度器
        if _web_stop_scheduler:
            try:
                _web_stop_scheduler()
                log("调度器已停止")
            except Exception as e:
                log(f"停止调度器异常: {e}")
        
        # 停止 HTTP 服务器
        if http_server is not None:
            try:
                http_server.shutdown()
                http_server.server_close()
                log("HTTP服务器已停止")
            except Exception as e:
                log(f"停止HTTP服务器异常: {e}")
            finally:
                http_server = None
        
        # 刷入数据库 WAL 数据，确保持久化
        try:
            from core.database import checkpoint_db
            checkpoint_db()
            log("数据库已刷入磁盘")
        except Exception as e:
            log(f"数据库刷入异常: {e}")
        
        server_running = False
        server_starting = False
        server_stopping = False
        _update_tray_status("stopped")
        log("服务已停止")
        return True
        
    except Exception as e:
        log(f"停止服务异常: {e}")
        log(traceback.format_exc())
        server_running = False
        server_starting = False
        server_stopping = False
        http_server = None
        _update_tray_status("stopped")
        return False


def is_server_running():
    """检查服务器是否正在运行"""
    global server_running, server_starting
    return server_running or server_starting


def on_start(icon, item):
    """菜单：启动服务"""
    global server_thread, server_running, server_starting
    
    if server_running or server_starting:
        log("服务已在运行中")
        toast_notification("网络设备管理系统", "服务已在运行中", icon)
        return
    
    log("用户请求启动服务")
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    toast_notification("网络设备管理系统", "服务启动中...", icon)


def on_stop(icon, item):
    """菜单：停止服务"""
    if not is_server_running():
        log("服务未在运行")
        toast_notification("网络设备管理系统", "服务未在运行", icon)
        return
    
    log("用户请求停止服务")
    toast_notification("网络设备管理系统", "服务停止中...", icon)
    
    # 在新线程中停止服务
    threading.Thread(target=stop_server, daemon=True).start()


def on_open_browser(icon, item):
    """菜单：打开管理界面"""
    url = f"http://{host}:{port}"
    log(f"打开浏览器: {url}")
    try:
        webbrowser.open(url)
        toast_notification("网络设备管理系统", f"已打开管理界面 {url}", icon)
    except Exception as e:
        log(f"打开浏览器失败: {e}")
        toast_notification("网络设备管理系统", f"打开浏览器失败: {e}", icon)


def on_restart(icon, item):
    """菜单：重启服务"""
    if server_starting or server_stopping:
        toast_notification("网络设备管理系统", "服务正在启动或停止中，请稍候", icon)
        return
    
    log("用户请求重启服务")
    toast_notification("网络设备管理系统", "正在重启服务...", icon)
    
    def _restart():
        # 先停止
        if server_running:
            stop_server()
            time.sleep(1)
        
        # 再启动
        global server_thread
        server_thread = threading.Thread(target=start_server, daemon=True)
        server_thread.start()
    
    threading.Thread(target=_restart, daemon=True).start()


def on_exit(icon, item):
    """菜单：退出"""
    log("用户请求退出程序")
    
    # 停止服务（stop_server 内部会执行数据库 checkpoint）
    if is_server_running():
        stop_server()
        time.sleep(0.5)
    
    # 额外确保数据库已刷入磁盘
    try:
        from core.database import checkpoint_db
        checkpoint_db()
    except Exception:
        pass
    
    # 停止托盘
    if tray_icon:
        try:
            tray_icon.stop()
        except Exception:
            pass
    
    log("程序已退出")
    os._exit(0)


def toast_notification(title, message, icon=None):
    """显示提示通知（如果可能）"""
    if icon:
        try:
            icon.notify(message, title)
        except Exception:
            pass


def wait_and_open_browser():
    """等待服务启动后自动打开浏览器"""
    start_time = time.time()
    timeout = 30
    while time.time() - start_time < timeout:
        if server_running:
            time.sleep(0.5)
            try:
                url = f"http://{host}:{port}"
                webbrowser.open(url)
                log("服务已启动，已打开管理界面")
                toast_notification("网络设备管理系统", "服务已启动，已打开管理界面", tray_icon)
            except Exception as e:
                log(f"打开浏览器失败: {e}")
            return
        time.sleep(0.3)
    log("服务启动超时")
    toast_notification("网络设备管理系统", "服务启动超时，请检查日志", tray_icon)


def check_port():
    """检查端口是否可用，不可用则递增"""
    global port
    for p in [port, 5001, 5002, 5003, 5004, 5005]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((host, p))
            sock.close()
            if p != port:
                log(f"端口 {port} 被占用，使用端口 {p}")
                port = p
            else:
                log(f"端口 {port} 可用")
            return True
        except OSError:
            continue
    log("所有端口均被占用")
    return False


def run_without_tray():
    """无系统托盘模式：直接启动服务并打开浏览器"""
    log("系统托盘不可用，启动无托盘模式 ...")
    global server_thread
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    threading.Thread(target=wait_and_open_browser, daemon=True).start()

    log("进入无托盘运行模式，按 Ctrl+C 退出 ...")
    try:
        signal.signal(signal.SIGINT, lambda sig, frame: on_exit(None, None))
        signal.signal(signal.SIGTERM, lambda sig, frame: on_exit(None, None))
    except Exception:
        pass

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log("收到退出信号")
        stop_server()
        try:
            from core.database import checkpoint_db
            checkpoint_db()
        except Exception:
            pass


def main():
    global tray_icon
    log("========== 启动网络设备管理系统 ==========")
    log(f"应用目录: {APP_DIR}")
    log(f"日志目录: {LOG_DIR}")
    log(f"Python版本: {sys.version}")
    log(f"运行模式: {'打包模式' if getattr(sys, 'frozen', False) else '开发模式'}")

    # 检查端口
    port_available = check_port()
    if not port_available:
        log("警告：所有端口均被占用，可能无法正常启动")

    # 尝试加载 pystray（延迟，不阻塞启动）
    pystray_available = False
    try:
        import pystray
        from PIL import Image, ImageDraw
        pystray_available = True
        log("系统托盘模块加载成功")
    except Exception as e:
        log(f"系统托盘模块加载失败: {e}")
        pystray_available = False

    # 无论托盘是否可用，先启动服务（并行）
    log("启动后端服务 ...")
    global server_thread
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()

    # 等待服务启动后打开浏览器
    threading.Thread(target=wait_and_open_browser, daemon=True).start()

    if not pystray_available:
        log("降级到无托盘模式")
        run_without_tray()
        return

    # 创建托盘图标
    try:
        image = create_icon_image()
        if image is None:
            raise ImportError("图标创建失败")

        def _build_menu(enable_start, enable_stop, enable_restart, enable_open):
            return pystray.Menu(
                pystray.MenuItem("▶ 启动服务", on_start, enabled=lambda item: enable_start),
                pystray.MenuItem("■ 停止服务", on_stop, enabled=lambda item: enable_stop),
                pystray.MenuItem("🔄 重启服务", on_restart, enabled=lambda item: enable_restart),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("🌐 打开管理界面", on_open_browser, enabled=lambda item: enable_open),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("✖ 退出程序", on_exit),
            )

        def refresh_menu():
            return _build_menu(
                enable_start=not is_server_running(),
                enable_stop=is_server_running(),
                enable_restart=not server_starting and not server_stopping,
                enable_open=is_server_running(),
            )

        # 创建托盘图标
        tray_icon = pystray.Icon(
            "network_manager",
            image,
            "网络设备管理系统"
        )
        tray_icon.menu = refresh_menu()
        tray_icon.update_menu()
        log("系统托盘图标已创建")

        # 定时更新菜单和状态（每5秒）
        def update_menu_loop():
            while True:
                time.sleep(5)
                if tray_icon:
                    try:
                        tray_icon.menu = refresh_menu()
                        tray_icon.update_menu()
                    except Exception:
                        pass

        threading.Thread(target=update_menu_loop, daemon=True).start()

        log("进入系统托盘运行模式 ...")
        tray_icon.run()

    except Exception as e:
        log(f"系统托盘模式异常: {e}")
        log(traceback.format_exc())
        log("降级到无托盘模式 ...")
        run_without_tray()


if __name__ == '__main__':
    main()
