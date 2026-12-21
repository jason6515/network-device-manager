# -*- coding: utf-8 -*-
"""
网络探测：自动 ping + TCP 端口探测，识别网络设备类型，填充网络信息
"""
import os
import re
import socket
import platform
import subprocess
import ipaddress
import time
import concurrent.futures
from typing import Dict, List, Optional, Tuple

try:
    from netmiko import ConnectHandler
    from netmiko import BaseConnection
    NETMIKO_OK = True
except ImportError:
    NETMIKO_OK = False


def ping_device(ip: str, timeout: int = 2) -> Dict:
    """公开的设备 ping 检测接口"""
    return _run_ping(ip, timeout)


def _run_ping(ip: str, timeout: int = 2) -> Dict:
    """Ping 一个 IP，返回结果
    注意：中文 Windows 的 ping.exe 输出 GBK 编码，系统开启 UTF-8 区域时
    用 text=True 会因解码失败导致 stdout 为空、误判不可达。
    因此一律捕获字节流，用 GBK 宽松解码（ASCII 字符兼容，TTL= 判定不受影响）。
    """
    system = platform.system().lower()
    try:
        if system == "windows":
            # 使用 -n 1 减少往返次数，使用 -w 短超时
            cmd = ["ping", "-n", "1", "-w", str(timeout * 1000), ip]
            # Windows 下隐藏子进程窗口 + 关闭子进程句柄加速退出
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            result = subprocess.run(
                cmd, capture_output=True, timeout=timeout + 1,
                creationflags=creationflags, startupinfo=startupinfo
            )
        else:
            cmd = ["ping", "-c", "1", "-W", str(timeout), ip]
            result = subprocess.run(
                cmd, capture_output=True, timeout=timeout + 1
            )
        reachable = result.returncode == 0
        raw = result.stdout or b""
        # GBK 兼容 ASCII；无法解码的字节直接忽略（我们只关心 TTL=/time= 等标记）
        output = raw.decode("gbk", errors="ignore") if isinstance(raw, bytes) else str(raw)
        output_l = output.lower()
        # Windows 下"目的地不可达/传输失败"时 returncode 仍可能为 0，
        # 必须同时校验响应中包含 ttl= 才判定为真实存活
        if reachable and "ttl=" not in output_l:
            reachable = False
        # 解析延迟 - 中英文兼容
        latency = None
        m = (
            re.search(r"时间[<=](\d+)\s*ms", output)
            or re.search(r"time[<=](\d+(?:\.\d+)?)\s*ms", output)
            or re.search(r"平均[=](\d+)\s*ms", output)
            or re.search(r"average[=](\d+)\s*ms", output.lower())
        )
        if m:
            try:
                latency = float(m.group(1))
            except (ValueError, IndexError):
                pass
        if reachable:
            error = None
        elif "无法访问" in output or "不可达" in output or "unreachable" in output_l:
            error = "主机不可达"
        elif "超时" in output or "timed out" in output_l:
            error = "ping 超时"
        else:
            error = "主机不可达"
        return {
            "ip": ip,
            "reachable": reachable,
            "latency_ms": latency,
            "error": error,
        }
    except subprocess.TimeoutExpired:
        return {"ip": ip, "reachable": False, "latency_ms": None, "error": "ping 超时"}
    except Exception as e:
        return {"ip": ip, "reachable": False, "latency_ms": None, "error": str(e)}


def ping_host(ip: str, timeout: int = 2) -> Dict:
    """ping 单个 IP"""
    return _run_ping(ip, timeout)


def tcp_probe(ip: str, port: int, timeout: int = 3) -> Dict:
    """TCP 端口探测"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        start = time.time()
        sock.connect((ip, port))
        latency = (time.time() - start) * 1000
        sock.close()
        return {"ip": ip, "port": port, "open": True, "latency_ms": round(latency, 1), "error": None}
    except socket.timeout:
        return {"ip": ip, "port": port, "open": False, "latency_ms": None, "error": "端口超时"}
    except socket.error as e:
        return {"ip": ip, "port": port, "open": False, "latency_ms": None, "error": str(e)}
    except Exception as e:
        return {"ip": ip, "port": port, "open": False, "latency_ms": None, "error": str(e)}


def parse_ip_range(range_str: str) -> List[str]:
    """解析 IP 段
    支持:
      192.168.1.0/24
      192.168.1.1-192.168.1.254
      192.168.1.1,192.168.1.2,192.168.1.3
      192.168.1.10 (单个 IP)
    """
    range_str = range_str.strip()
    if not range_str:
        return []

    # 多个 IP（逗号分隔）
    if "," in range_str:
        result = []
        for p in range_str.split(","):
            result.extend(parse_ip_range(p))
        return result

    # CIDR
    if "/" in range_str:
        try:
            net = ipaddress.ip_network(range_str, strict=False)
            # 限制最多 1024 个 IP，防止扫描过大网段
            ips = [str(ip) for ip in net.hosts()]
            if len(ips) > 1024:
                ips = ips[:1024]
            return ips
        except ValueError as e:
            return []

    # 范围（支持 192.168.1.1-192.168.1.254）
    if "-" in range_str:
        try:
            start_ip, end_ip = range_str.split("-")
            start_ip = start_ip.strip()
            end_ip = end_ip.strip()
            # 仅当两侧均为合法 IPv4 时才按范围解析
            if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", start_ip) or not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", end_ip):
                return []
            start = ipaddress.IPv4Address(start_ip)
            end = ipaddress.IPv4Address(end_ip)
            if int(end) < int(start):
                start, end = end, start
            count = int(end) - int(start) + 1
            if count > 1024:
                end = ipaddress.IPv4Address(int(start) + 1023)
            return [str(ipaddress.IPv4Address(int(start) + i)) for i in range(int(end) - int(start) + 1)]
        except Exception:
            return []

    # 单个 IP
    if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", range_str):
        return [range_str]

    return []


def scan_network(range_str: str, common_ports: List[int] = None, max_workers: int = 256) -> Dict:
    """扫描 IP 段，返回存活主机和开放端口
    返回: {
        "total": 总数,
        "alive": 存活数,
        "results": [
            {"ip": "x.x.x.x", "reachable": True, "open_ports": [22, 80], "latency_ms": 1.2, "error": null}
        ]
    }
    """
    if common_ports is None:
        common_ports = [22, 23, 80, 443, 161, 8080]

    ips = parse_ip_range(range_str)
    if not ips:
        return {"total": 0, "alive": 0, "results": [], "error": "IP 段解析失败"}

    # 阶段 1：并发 ping（线程数上限 100，避免大量 ping.exe 子进程拖垮机器）
    pw = min(max_workers, 100, len(ips) * 4 or 32)
    ping_results: Dict[str, Dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=pw) as executor:
        future_map = {executor.submit(_run_ping, ip, 1): ip for ip in ips}
        for future in concurrent.futures.as_completed(future_map):
            ip = future_map[future]
            try:
                ping_results[ip] = future.result()
            except Exception as e:
                ping_results[ip] = {"ip": ip, "reachable": False, "latency_ms": None, "error": str(e)}

    # 阶段 2：构建结果列表 + 收集存活 IP
    results = []
    alive_ips = []
    for ip in ips:
        pr = ping_results.get(ip) or {"ip": ip, "reachable": False, "latency_ms": None, "error": None}
        item = {
            "ip": ip,
            "reachable": pr.get("reachable", False),
            "latency_ms": pr.get("latency_ms"),
            "open_ports": [],
            "error": pr.get("error"),
        }
        if item["reachable"]:
            alive_ips.append(ip)
        results.append(item)

    # 阶段 3：并发 TCP 端口扫描 - 每个 (ip, port) 一个任务，彻底并行
    port_w = min(64, max(16, len(alive_ips) * len(common_ports) // 8))
    results_by_ip = {r["ip"]: r for r in results}

    def _probe_one(ip: str, port: int) -> Tuple[str, int, bool]:
        r = tcp_probe(ip, port, timeout=1)
        return ip, port, bool(r.get("open"))

    with concurrent.futures.ThreadPoolExecutor(max_workers=port_w) as executor:
        futures = [
            executor.submit(_probe_one, ip, port)
            for ip in alive_ips
            for port in common_ports
        ]
        for future in concurrent.futures.as_completed(futures):
            try:
                ip, port, is_open = future.result()
                if is_open and ip in results_by_ip:
                    results_by_ip[ip]["open_ports"].append(port)
            except Exception:
                pass

    # 按 IP 排序
    def _ip_key(r):
        try:
            return [int(p) for p in r["ip"].split(".")]
        except Exception:
            return [999, 999, 999, 999]
    results.sort(key=_ip_key)

    return {
        "total": len(ips),
        "alive": len(alive_ips),
        "results": results,
        "error": None,
    }


def _detect_vendor_by_ports(open_ports: List[int]) -> str:
    """根据开放端口推测厂商（简单启发式）"""
    if 22 in open_ports and 23 not in open_ports:
        return "huawei"  # 多数华为设备默认关闭 telnet
    if 23 in open_ports and 22 not in open_ports:
        return "other"  # 仅 telnet，多为老旧设备
    if 22 in open_ports and 161 in open_ports:
        return "cisco"
    return "other"


def _get_banner(ip: str, port: int, timeout: int = 3) -> Optional[str]:
    """尝试读取 TCP banner（用于识别设备）"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((ip, port))
        # 主动发个空行
        try:
            sock.send(b"\r\n")
        except Exception:
            pass
        time.sleep(0.5)
        sock.settimeout(1)
        data = b""
        try:
            while True:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                data += chunk
                if len(data) > 4096:
                    break
        except socket.timeout:
            pass
        sock.close()
        if not data:
            return None
        # 尝试解码
        for enc in ("utf-8", "gbk", "latin-1"):
            try:
                text = data.decode(enc, errors="ignore")
                # 提取可打印
                printable = re.sub(r"[^\x20-\x7e\u4e00-\u9fff\n\r]+", "", text)
                if len(printable) > 3:
                    return printable.strip()[:200]
            except Exception:
                continue
        return None
    except Exception:
        return None


def _identify_device(ip: str, port: int = 22) -> Dict:
    """尝试通过 SSH 识别设备（hostname/vendor）
    只做轻量探测：连接 + 简单命令，不做实际登录
    """
    info = {"ip": ip, "hostname": None, "vendor": None, "model": None, "error": None}
    if not NETMIKO_OK:
        info["error"] = "netmiko 未安装"
        return info
    try:
        # 仅探测 SSH banner
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3)
        sock.connect((ip, port))
        time.sleep(0.3)
        sock.settimeout(1)
        banner = b""
        try:
            banner = sock.recv(1024)
        except socket.timeout:
            pass
        sock.close()
        if banner:
            text = banner.decode("utf-8", errors="ignore")
            # SSH banner 一般以 SSH- 开头
            if text.startswith("SSH-"):
                # OpenSSH 9.x 常见，设备多为 Linux-based
                info["vendor"] = "other"
            else:
                # 部分设备会直接发提示符
                info["vendor"] = _detect_vendor_from_banner(text)
        return info
    except Exception as e:
        info["error"] = str(e)
        return info


def _detect_vendor_from_banner(text: str) -> str:
    """根据 banner 文本推测厂商"""
    text_l = text.lower()
    if "huawei" in text_l or "hwtac" in text_l:
        return "huawei"
    if "h3c" in text_l or "new h3c" in text_l:
        return "h3c"
    if "cisco" in text_l or "ios" in text_l:
        return "cisco"
    if "ruijie" in text_l or "rgos" in text_l:
        return "ruijie"
    if "juniper" in text_l or "junos" in text_l:
        return "juniper"
    if "hp" in text_l or "comware" in text_l:
        return "h3c"
    if "zte" in text_l:
        return "zte"
    return "other"


def auto_detect_device(ip: str, port: int = 22, username: str = None, password: str = None) -> Dict:
    """综合探测：根据端口、banner、可选登录获取设备信息
    返回: {
        "ip": "...",
        "reachable": bool,
        "open_ports": [...],
        "hostname": "...",
        "vendor": "huawei",
        "model": "...",
        "serial": "...",
        "version": "...",
        "latency_ms": float,
        "error": null/str
    }
    """
    info = {
        "ip": ip,
        "reachable": False,
        "open_ports": [],
        "hostname": None,
        "vendor": "other",
        "model": None,
        "serial": None,
        "version": None,
        "latency_ms": None,
        "error": None,
    }

    # ping
    ping_res = _run_ping(ip, 2)
    info["reachable"] = ping_res.get("reachable", False)
    info["latency_ms"] = ping_res.get("latency_ms")
    if not info["reachable"]:
        info["error"] = "主机不可达"
        return info

    # 端口扫描 - 并发
    common_ports = [22, 23, 80, 443, 161, 8080, 8443]

    def _tcp(p: int) -> int:
        try:
            r = tcp_probe(ip, p, timeout=2)
            return p if r.get("open") else 0
        except Exception:
            return 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(common_ports)) as executor:
        open_ports = sorted(p for p in executor.map(_tcp, common_ports) if p)
    info["open_ports"] = open_ports

    if not open_ports:
        info["error"] = "未发现常见网络端口"
        return info

    # SSH 端口
    ssh_port = port if port in open_ports else (22 if 22 in open_ports else None)
    if ssh_port:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3)
            sock.connect((ip, ssh_port))
            time.sleep(0.3)
            sock.settimeout(1)
            banner = b""
            try:
                banner = sock.recv(2048)
            except socket.timeout:
                pass
            sock.close()
            if banner:
                text = banner.decode("utf-8", errors="ignore")
                if not text.startswith("SSH-"):
                    info["vendor"] = _detect_vendor_from_banner(text)
                else:
                    info["vendor"] = _detect_vendor_by_ports(open_ports)
            else:
                info["vendor"] = _detect_vendor_by_ports(open_ports)
        except Exception:
            info["vendor"] = _detect_vendor_by_ports(open_ports)

        # 如果给了凭据，尝试登录并获取信息
        if username and password and NETMIKO_OK:
            conn = None
            detected_vendor = None
            try:
                # 优先使用 netmiko 自带的 SSHDetect 自动识别 device_type
                try:
                    from netmiko import SSHDetect
                    detect_params = {
                        'host': ip,
                        'port': ssh_port,
                        'username': username,
                        'password': password,
                        'timeout': 8,
                        'auth_timeout': 8,
                    }
                    guess = SSHDetect(**detect_params)
                    if guess and guess.device_type and guess.device_type != 'autodetect':
                        detected_vendor = guess.device_type
                        try:
                            guess.disconnect()
                        except Exception:
                            pass
                except Exception:
                    detected_vendor = None

                # SSHDetect 失败则逐个厂商尝试登录
                if not detected_vendor:
                    vendor_candidates = ["huawei", "h3c", "cisco_ios", "ruijie_os", "juniper_junos", "hp_comware", "zte_zxros"]
                    for v in vendor_candidates:
                        device = {
                            'device_type': v,
                            'host': ip,
                            'port': ssh_port,
                            'username': username,
                            'password': password,
                            'timeout': 8,
                            'auth_timeout': 8,
                            'session_log': None,
                        }
                        try:
                            conn = ConnectHandler(**device)
                            detected_vendor = v
                            break
                        except Exception:
                            conn = None
                            continue

                if not detected_vendor:
                    info['error'] = '登录失败（无法识别设备类型或凭据错误）'
                    return info

                # 用识别出的类型建立正式连接获取信息
                if conn is None:
                    device = {
                        'device_type': detected_vendor,
                        'host': ip,
                        'port': ssh_port,
                        'username': username,
                        'password': password,
                        'timeout': 8,
                        'auth_timeout': 8,
                        'session_log': None,
                    }
                    conn = ConnectHandler(**device)
                info['vendor'] = detected_vendor.split("_")[0]
                try:
                    out = conn.send_command("display version", read_timeout=10)
                    if not out:
                        out = conn.send_command("show version", read_timeout=10)
                    # 解析 hostname
                    m = re.search(r"(?:Huawei Versatile Routing Platform|Quidway|H3C|Comware|Cisco IOS|Junos|Ruijie)[^\n]*", out, re.IGNORECASE)
                    if m:
                        info["version"] = m.group(0).strip()[:200]
                    # 主机名
                    hostname_out = conn.send_command("display current-configuration | include sysname", read_timeout=5)
                    if not hostname_out:
                        hostname_out = conn.send_command("show running-config | include hostname", read_timeout=5)
                    m = re.search(r"(?:sysname|hostname)\s+(\S+)", hostname_out, re.IGNORECASE)
                    if m:
                        info["hostname"] = m.group(1).strip()
                    # 型号
                    m = re.search(r"(?:product model|device model|Model number|hardware version)[^\n]*", out, re.IGNORECASE)
                    if m:
                        info["model"] = re.sub(r"^[^\w]+", "", m.group(0)).strip()[:100]
                    else:
                        # 尝试更宽泛的匹配
                        m = re.search(r"([A-Z]{2,}[\w\-]+(?:\s*[\w\-]+)?)\s+(?:Router|Switch|Version)", out, re.IGNORECASE)
                        if m:
                            info["model"] = m.group(1).strip()[:100]
                    # 序列号
                    m = re.search(r"(?:Serial Number|serial number|device serial)[^\n]*", out, re.IGNORECASE)
                    if m:
                        sn = m.group(0).split(":", 1)[-1].strip()
                        if sn:
                            info["serial"] = sn[:50]
                except Exception as e:
                    info["error"] = f"已登录但获取信息失败: {e}"
                finally:
                    try:
                        conn.disconnect()
                    except Exception:
                        pass
            except Exception as e:
                info["error"] = f"登录失败: {e}"
    elif 23 in open_ports:
        info["vendor"] = "other"
    else:
        info["vendor"] = _detect_vendor_by_ports(open_ports)

    return info


def deep_detect_device(ip: str, protocol: str = 'ssh', port: int = 22,
                        username: str = None, password: str = None,
                        enable_password: str = None, vendor: str = 'cisco',
                        timeout: int = 10) -> Dict:
    """
    深度检测设备状态：ping + 协议连接 + 认证
    返回: {
        'status': 'online' | 'network_reachable' | 'auth_failure' | 'port_closed' | 'offline',
        'sub_status': '在线' | '网络可达' | '认证失败' | '端口未开放' | '网络不可达',
        'ping_reachable': bool,
        'protocol_reachable': bool,
        'auth_success': bool,
        'latency_ms': float,
        'error_info': str,
        'protocol_used': 'ssh' | 'telnet'
    }
    """
    result = {
        'status': 'offline',
        'sub_status': '网络不可达',
        'ping_reachable': False,
        'protocol_reachable': False,
        'auth_success': False,
        'latency_ms': None,
        'error_info': '',
        'protocol_used': protocol
    }

    # 1. ping 检测
    ping_res = _run_ping(ip, timeout=2)
    result['ping_reachable'] = ping_res.get('reachable', False)
    result['latency_ms'] = ping_res.get('latency_ms')

    if not result['ping_reachable']:
        result['status'] = 'offline'
        result['sub_status'] = '网络不可达'
        result['error_info'] = ping_res.get('error') or '主机不可达'
        return result

    # 2. 端口检测
    port_res = tcp_probe(ip, port, timeout=3)
    if not port_res['open']:
        # 尝试另一个协议端口
        alt_port = 23 if protocol == 'ssh' else 22
        alt_protocol = 'telnet' if protocol == 'ssh' else 'ssh'
        alt_res = tcp_probe(ip, alt_port, timeout=3)
        if alt_res['open']:
            port = alt_port
            protocol = alt_protocol
            result['protocol_used'] = protocol
            port_res = alt_res
        else:
            result['status'] = 'port_closed'
            result['sub_status'] = '端口未开放'
            result['error_info'] = f'{protocol.upper()}端口({port})未开放'
            return result

    result['protocol_reachable'] = True

    # 3. 协议连接 + 认证检测
    if not NETMIKO_OK:
        result['status'] = 'network_reachable'
        result['sub_status'] = '网络可达'
        result['error_info'] = '缺少netmiko库，无法验证登录'
        return result

    if not username or not password:
        result['status'] = 'network_reachable'
        result['sub_status'] = '网络可达'
        result['error_info'] = '未配置登录凭据'
        return result

    from core.device_connector import resolve_device_type

    device_type = resolve_device_type(vendor)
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

    conn_params = {
        'device_type': device_type,
        'host': ip,
        'port': port,
        'username': username,
        'password': password,
        'timeout': timeout,
        'conn_timeout': timeout,
        'banner_timeout': timeout,
        'fast_cli': False,
    }
    if enable_password:
        conn_params['secret'] = enable_password

    conn = None
    try:
        conn = ConnectHandler(**conn_params)
        # 尝试进入特权模式
        try:
            if enable_password:
                conn.enable()
        except Exception:
            pass
        # 获取提示符确认登录成功
        prompt = conn.find_prompt()
        result['auth_success'] = True
        result['status'] = 'online'
        result['sub_status'] = '在线'
        result['error_info'] = ''
        if conn:
            try:
                conn.disconnect()
            except Exception:
                pass
        return result
    except Exception as e:
        err_str = str(e).lower()
        if conn:
            try:
                conn.disconnect()
            except Exception:
                pass
        if 'authentication' in err_str or 'auth' in err_str or 'password' in err_str:
            result['status'] = 'auth_failure'
            result['sub_status'] = '认证失败'
            result['error_info'] = '用户名或密码错误'
        elif 'refused' in err_str:
            result['status'] = 'port_closed'
            result['sub_status'] = '端口未开放'
            result['error_info'] = '连接被拒绝'
        elif 'timeout' in err_str:
            result['status'] = 'network_reachable'
            result['sub_status'] = '网络可达'
            result['error_info'] = '协议连接超时'
        else:
            result['status'] = 'network_reachable'
            result['sub_status'] = '网络可达'
            result['error_info'] = str(e)[:100]
        return result


def batch_probe(ips: List[str], username: str = None, password: str = None, max_workers: int = 16) -> List[Dict]:
    """批量探测多个 IP - 多线程并发"""
    if not ips:
        return []

    # 按 IP 排序保证输出稳定
    def _ip_key(ip: str):
        try:
            return [int(p) for p in ip.split(".")]
        except Exception:
            return [999, 999, 999, 999]
    ips_sorted = sorted(set(ips), key=_ip_key)

    # 探测带凭据较慢，开16线程；不带凭据可放到 32+
    workers = max(2, min(max_workers, 32))
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(auto_detect_device, ip, 22, username, password): ip
            for ip in ips_sorted
        }
        for future in concurrent.futures.as_completed(future_map):
            ip = future_map[future]
            try:
                results.append(future.result())
            except Exception as e:
                results.append({
                    "ip": ip,
                    "reachable": False,
                    "open_ports": [],
                    "hostname": None,
                    "vendor": "other",
                    "model": None,
                    "serial": None,
                    "version": None,
                    "latency_ms": None,
                    "error": str(e),
                })
    # 按 IP 排序
    results.sort(key=lambda r: ([int(p) for p in r["ip"].split(".")] if r.get("ip") else [999, 999, 999, 999]))
    return results
