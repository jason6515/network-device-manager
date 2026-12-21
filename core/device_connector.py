# -*- coding: utf-8 -*-
import socket
import time
import traceback
from typing import Tuple

try:
    from netmiko import ConnectHandler
    from netmiko.ssh_exception import NetmikoTimeoutException, NetmikoAuthenticationException
    NETMIKO_AVAILABLE = True
except ImportError:
    NETMIKO_AVAILABLE = False
    ConnectHandler = None
    NetmikoTimeoutException = Exception
    NetmikoAuthenticationException = Exception

from .logger import setup_logger

logger = setup_logger()

# 厂商到netmiko device_type映射
VENDOR_DEVICE_TYPE_MAP = {
    'cisco': 'cisco_ios',
    'cisco_ios': 'cisco_ios',
    'cisco_nxos': 'cisco_nxos',
    'cisco_asa': 'cisco_asa',
    'cisco_xe': 'cisco_ios',
    'huawei': 'huawei',
    'huawei_vrp': 'huawei',
    'huawei_vrpv8': 'huawei_vrpv8',
    'h3c': 'hp_comware',
    'h3c_comware': 'hp_comware',
    'hp': 'hp_comware',
    'ruijie': 'cisco_ios',
    'ruijie_os': 'cisco_ios',
    'zte': 'zte_zxros',
    'juniper': 'juniper_junos',
    'fortinet': 'fortinet',
    'dell': 'dell_os9',
    'mikrotik': 'mikrotik_routeros',
    'ubiquiti': 'ubiquiti_edgeswitch',
    'arista': 'arista_eos',
    'paloalto': 'paloalto_panos',
    'f5': 'f5_ltm',
    'hillstone': 'cisco_ios',
    'raisecom': 'cisco_ios',
    'maipu': 'cisco_ios',
    # 中文厂商名映射
    '华为': 'huawei',
    '华三': 'hp_comware',
    '思科': 'cisco_ios',
    '锐捷': 'cisco_ios',
    '中兴': 'zte_zxros',
    '瞻博': 'juniper_junos',
    '飞塔': 'fortinet',
    '戴尔': 'dell_os9',
    '山石': 'cisco_ios',
    '迈普': 'cisco_ios',
    '瑞斯康达': 'cisco_ios',
}

# 各厂商配置备份命令
CONFIG_COMMANDS = {
    'cisco': 'show running-config',
    'cisco_ios': 'show running-config',
    'cisco_nxos': 'show running-config',
    'cisco_asa': 'show running-config',
    'huawei': 'display current-configuration',
    'huawei_vrp': 'display current-configuration',
    'huawei_vrpv8': 'display current-configuration',
    'h3c': 'display current-configuration',
    'h3c_comware': 'display current-configuration',
    'hp_comware': 'display current-configuration',
    'ruijie': 'show running-config',
    'ruijie_os': 'show running-config',
    'zte': 'show running-config',
    'juniper': 'show configuration | display set',
    'fortinet': 'show full-configuration',
    'dell': 'show running-config',
    'mikrotik': '/export',
    'ubiquiti': 'show running-config',
    'arista': 'show running-config',
    'paloalto': 'show config running',
    'f5': 'tmsh -c "list"',
    'hillstone': 'show configuration',
    'raisecom': 'show running-config',
    'maipu': 'show running-config',
}


def resolve_device_type(vendor: str) -> str:
    vendor_lower = vendor.lower().strip()
    # 先尝试精确匹配
    if vendor_lower in VENDOR_DEVICE_TYPE_MAP:
        return VENDOR_DEVICE_TYPE_MAP[vendor_lower]
    # 尝试模糊匹配（包含关键字）
    for key, val in VENDOR_DEVICE_TYPE_MAP.items():
        if key in vendor_lower or vendor_lower in key:
            return val
    # 默认回退到 cisco_ios（最通用）
    return 'cisco_ios'


def resolve_config_command(vendor: str) -> str:
    """解析厂商对应的配置备份命令"""
    vendor_lower = vendor.lower().strip()
    return CONFIG_COMMANDS.get(vendor_lower, 'show running-config')


def check_host_reachable(ip: str, port: int = 22, timeout: int = 5) -> Tuple[bool, str]:
    try:
        sock = socket.create_connection((ip, port), timeout=timeout)
        sock.close()
        return True, ""
    except socket.timeout:
        return False, f"连接超时: {ip}:{port} 无法访问（网络不通或防火墙拦截）"
    except socket.gaierror:
        return False, f"DNS解析失败: 无法解析主机 {ip}"
    except ConnectionRefusedError:
        return False, f"连接被拒绝: {ip}:{port} 端口未开放"
    except OSError as e:
        return False, f"网络错误: {str(e)}"
    except Exception as e:
        return False, f"未知网络错误: {str(e)}"


def connect_and_get_config(device: dict) -> Tuple[str, str, str]:
    """
    连接设备并获取配置
    Returns: (status, config_or_error, error_type)
    status: 'success' | 'failed'
    """
    ip = device.get('ip')
    port = device.get('port', 22)
    username = device.get('username')
    password = device.get('password')
    enable_password = device.get('enable_password')
    vendor = device.get('vendor', 'cisco')

    # 1. 网络连通性检查
    reachable, err_msg = check_host_reachable(ip, port)
    if not reachable:
        logger.error(f"[{ip}] 网络不可达: {err_msg}")
        return 'failed', err_msg, 'network_unreachable'

    if not NETMIKO_AVAILABLE:
        logger.error("netmiko未安装，无法连接设备")
        return 'failed', 'netmiko库未安装', 'module_missing'

    device_type = resolve_device_type(vendor)
    cmd = resolve_config_command(vendor)

    conn_params = {
        'device_type': device_type,
        'host': ip,
        'port': port,
        'username': username,
        'password': password,
        'timeout': 30,
        'conn_timeout': 15,
        'banner_timeout': 20,
        'fast_cli': False,
    }
    if enable_password:
        conn_params['secret'] = enable_password

    connection = None
    try:
        logger.info(f"[{ip}] 正在连接设备 ({device_type})...")
        start = time.time()
        connection = ConnectHandler(**conn_params)

        # 进入特权模式（如果需要）
        if enable_password:
            connection.enable()

        logger.info(f"[{ip}] 发送配置备份命令: {cmd}")
        output = connection.send_command(cmd, read_timeout=60)
        elapsed = time.time() - start
        logger.info(f"[{ip}] 配置获取成功，耗时 {elapsed:.2f}s，长度 {len(output)} 字符")

        connection.disconnect()
        return 'success', output, ''

    except NetmikoTimeoutException as e:
        err = f"SSH连接超时: 设备响应超时或网络不稳定 ({str(e)})"
        logger.error(f"[{ip}] {err}\n{traceback.format_exc()}")
        return 'failed', err, 'connection_timeout'

    except NetmikoAuthenticationException as e:
        err = f"认证失败: 用户名或密码错误 ({str(e)})"
        logger.error(f"[{ip}] {err}")
        return 'failed', err, 'auth_failure'

    except Exception as e:
        err = f"连接异常: {str(e)}"
        logger.error(f"[{ip}] {err}\n{traceback.format_exc()}")
        # 分类常见错误
        error_type = 'connection_error'
        err_lower = str(e).lower()
        if 'refused' in err_lower:
            error_type = 'connection_refused'
        elif 'timeout' in err_lower:
            error_type = 'connection_timeout'
        elif 'authentication' in err_lower or 'auth' in err_lower:
            error_type = 'auth_failure'
        elif 'pattern' in err_lower or 'prompt' in err_lower:
            error_type = 'prompt_mismatch'
        return 'failed', err, error_type

    finally:
        if connection and hasattr(connection, 'is_alive') and connection.is_alive():
            try:
                connection.disconnect()
            except Exception:
                pass
