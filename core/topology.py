# -*- coding: utf-8 -*-
"""
网络拓扑自动发现模块
- 通过 LLDP / CDP 协议发现邻居设备
- 构建网络拓扑图（节点 + 边）
- 支持多种厂商命令
"""
import os
import re
import time
import sqlite3
import json
import threading
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    from netmiko import ConnectHandler
    NETMIKO_OK = True
except ImportError:
    NETMIKO_OK = False

from .database import get_db, get_device, list_devices
from .logger import setup_logger

logger = setup_logger()

# LLDP/CDP 邻居发现命令
NEIGHBOR_COMMANDS = {
    'cisco': 'show cdp neighbors detail',
    'cisco_ios': 'show cdp neighbors detail',
    'cisco_nxos': 'show cdp neighbors detail',
    'cisco_asa': 'show cdp neighbors detail',
    'huawei': 'display lldp neighbor detail',
    'huawei_vrp': 'display lldp neighbor detail',
    'huawei_vrpv8': 'display lldp neighbor detail',
    'h3c': 'display lldp neighbor detail',
    'h3c_comware': 'display lldp neighbor detail',
    'hp_comware': 'display lldp neighbor detail',
    'ruijie': 'show cdp neighbors detail',
    'ruijie_os': 'show cdp neighbors detail',
    'zte': 'show cdp neighbors detail',
    'juniper': 'show lldp neighbors',
    'juniper_junos': 'show lldp neighbors',
    'fortinet': 'get system lldp neighbor-summary',
    'dell': 'show lldp neighbors detail',
    'arista': 'show lldp neighbors detail',
    'paloalto': 'show lldp neighbors',
    'f5': 'show lldp neighbors',
    'hillstone': 'show lldp neighbor',
    'raisecom': 'show lldp neighbors',
    'maipu': 'show lldp neighbor',
    'mikrotik': 'ip neighbor print',
    'ubiquiti': 'show lldp neighbors',
}

FALLBACK_COMMANDS = [
    'show cdp neighbors detail',
    'show lldp neighbors detail',
    'display lldp neighbor',
    'show lldp neighbors',
]


def _resolve_device_type(vendor: str, protocol: str = 'ssh') -> str:
    """根据厂商解析 netmiko device_type"""
    v = (vendor or '').lower().strip()
    if protocol == 'telnet':
        telnet_map = {
            'cisco_ios': 'cisco_ios_telnet',
            'cisco_asa': 'cisco_asa_telnet',
            'hp_comware': 'hp_comware_telnet',
            'huawei': 'huawei_telnet',
            'huawei_vrpv8': 'huawei_telnet',
            'ruijie_os': 'cisco_ios_telnet',
            'juniper_junos': 'juniper_junos_telnet',
        }
        if v in telnet_map:
            return telnet_map[v]
    default_map = {
        'cisco': 'cisco_ios', 'cisco_ios': 'cisco_ios', 'cisco_nxos': 'cisco_nxos',
        'cisco_asa': 'cisco_asa', 'huawei': 'huawei', 'huawei_vrp': 'huawei',
        'huawei_vrpv8': 'huawei', 'h3c': 'hp_comware', 'h3c_comware': 'hp_comware',
        'hp_comware': 'hp_comware', 'ruijie': 'cisco_ios', 'ruijie_os': 'cisco_ios',
        'zte': 'cisco_ios', 'juniper': 'juniper_junos', 'juniper_junos': 'juniper_junos',
        'fortinet': 'fortinet', 'dell': 'dell_force10', 'arista': 'arista_eos',
        'paloalto': 'paloalto_panos', 'f5': 'f5_ltm', 'hillstone': 'hillstone_stoneos',
        'raisecom': 'cisco_ios', 'maipu': 'cisco_ios', 'mikrotik': 'mikrotik_routeros',
        'ubiquiti': 'ubiquiti_edge',
    }
    return default_map.get(v, 'cisco_ios')


def _parse_neighbors(output: str, vendor: str) -> List[Dict]:
    """
    解析邻居输出，提取邻居 IP / 名称 / 接口
    返回列表: [{'name': '...', 'ip': '...', 'local_intf': '...', 'remote_intf': '...'}]
    """
    neighbors = []
    if not output:
        return neighbors

    # Cisco CDP detail 格式
    # Device ID: SW-01
    # IP address: 10.1.1.1
    # Interface: GigabitEthernet0/1,  Port ID (outgoing port): GigabitEthernet0/2
    if 'Device ID:' in output or 'System Name:' in output:
        blocks = re.split(r'(?:^|\n)-{3,}', output)
        for block in blocks:
            m_name = re.search(r'(?:Device ID|System Name):\s*(\S+)', block)
            m_ip = re.search(r'(?:IP address|Management Address|IP:\s*)\s*[:=]?\s*(\d{1,3}(?:\.\d{1,3}){3})', block)
            m_local = re.search(r'(?:Local Intrf|Interface):\s*(\S+(?:\s\S+)?)', block)
            m_remote = re.search(r'(?:Port ID|Remote Port):\s*(\S+(?:\s\S+)?)', block)
            if m_name or m_ip:
                neighbors.append({
                    'name': m_name.group(1) if m_name else '',
                    'ip': m_ip.group(1) if m_ip else '',
                    'local_intf': m_local.group(1) if m_local else '',
                    'remote_intf': m_remote.group(1) if m_remote else '',
                })

    # Huawei LLDP neighbor detail 格式
    # LLDP neighbor-information of port GigabitEthernet0/0/1:
    #   Neighbor index : 1
    #   Update time    : ...
    #   System name    : SW-01
    #   Management address : 10.1.1.1
    elif 'LLDP neighbor-information' in output or 'Management address' in output:
        blocks = re.split(r'LLDP neighbor-information of port', output)
        for block in blocks[1:]:
            m_name = re.search(r'System name\s*:\s*(\S+)', block)
            m_ip = re.search(r'Management address\s*:\s*\S+\s+(\d{1,3}(?:\.\d{1,3}){3})', block)
            if not m_ip:
                m_ip = re.search(r'Management address\s*:\s*(\d{1,3}(?:\.\d{1,3}){3})', block)
            m_local = re.search(r'port\s+(\S+)', block)
            if m_name or m_ip:
                neighbors.append({
                    'name': m_name.group(1) if m_name else '',
                    'ip': m_ip.group(1) if m_ip else '',
                    'local_intf': m_local.group(1) if m_local else '',
                    'remote_intf': '',
                })

    # 通用表格解析（fallback）
    if not neighbors:
        # Cisco CDP 简表
        for line in output.split('\n'):
            if 'Gi' in line or 'Eth' in line or 'GE' in line or 'Te' in line or 'Fa' in line:
                parts = line.split()
                for p in parts:
                    if re.match(r'^\d{1,3}(\.\d{1,3}){3}$', p):
                        neighbors.append({'name': parts[0] if parts else '', 'ip': p, 'local_intf': '', 'remote_intf': ''})
                        break

    return neighbors


def discover_neighbors(device: dict) -> List[Dict]:
    """登录设备并发现邻居"""
    if not NETMIKO_OK:
        return []

    device_type = _resolve_device_type(device.get('vendor', ''), device.get('protocol', 'ssh'))
    params = {
        'device_type': device_type,
        'host': device['ip'],
        'port': device.get('port', 22 if device.get('protocol', 'ssh') == 'ssh' else 23),
        'username': device.get('username'),
        'password': device.get('password'),
        'timeout': 15,
        'conn_timeout': 15,
        'banner_timeout': 15,
        'fast_cli': False,
    }
    if device.get('enable_password'):
        params['secret'] = device.get('enable_password')

    commands = [NEIGHBOR_COMMANDS.get(device.get('vendor', '').lower(), 'show lldp neighbors')]
    commands.extend(FALLBACK_COMMANDS)

    result = []
    try:
        conn = ConnectHandler(**params)
        try:
            if device.get('enable_password'):
                conn.enable()
        except Exception:
            pass

        for cmd in commands:
            try:
                output = conn.send_command(cmd, read_timeout=20)
                if not output:
                    continue
                parsed = _parse_neighbors(output, device.get('vendor', ''))
                if parsed:
                    # 标记每条邻居记录是通过哪个命令发现的
                    result = [{**n, 'via_command': cmd} for n in parsed]
                    break
            except Exception as e:
                logger.debug(f"命令 [{cmd}] 执行失败: {e}")
                continue
        conn.disconnect()
    except Exception as e:
        logger.warning("发现设备 [%s] 邻居失败: %s", device.get('name') or device.get('ip', ''), e)
    return result


def _init_topology_table():
    """初始化拓扑表"""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS topology_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                local_device_id INTEGER NOT NULL,
                local_device_name TEXT,
                local_device_ip TEXT,
                local_intf TEXT,
                remote_device_name TEXT,
                remote_device_ip TEXT,
                remote_intf TEXT,
                protocol TEXT,
                discovered_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(local_device_id, local_intf, remote_device_ip),
                FOREIGN KEY (local_device_id) REFERENCES devices(id) ON DELETE CASCADE
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_topo_local ON topology_links(local_device_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_topo_remote_ip ON topology_links(remote_device_ip)')
        conn.commit()


def save_link(local_device_id: int, local_device_name: str, local_device_ip: str,
              local_intf: str, remote_device_name: str, remote_device_ip: str,
              remote_intf: str, protocol: str = 'LLDP'):
    """保存一条链路信息"""
    _init_topology_table()
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO topology_links
            (local_device_id, local_device_name, local_device_ip, local_intf,
             remote_device_name, remote_device_ip, remote_intf, protocol, discovered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ''', (local_device_id, local_device_name, local_device_ip, local_intf,
              remote_device_name, remote_device_ip, remote_intf, protocol))
        conn.commit()


def clear_links(local_device_id: int = None):
    """清除链路"""
    _init_topology_table()
    with get_db() as conn:
        cursor = conn.cursor()
        if local_device_id is not None:
            cursor.execute('DELETE FROM topology_links WHERE local_device_id = ?', (local_device_id,))
        else:
            cursor.execute('DELETE FROM topology_links')
        conn.commit()


def list_links() -> List[dict]:
    """获取所有链路"""
    _init_topology_table()
    with get_db() as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM topology_links ORDER BY id')
        rows = cursor.fetchall()
        return [dict(r) for r in rows]


def build_topology_graph() -> Dict:
    """构建拓扑图（合并双向链路为一条边）"""
    devices = list_devices()
    device_by_ip = {d['ip']: d for d in devices if d.get('ip')}
    device_by_name = {d['name']: d for d in devices if d.get('name')}
    links = list_links()

    # 邻接表
    adjacency = {}
    for d in devices:
        adjacency[d['id']] = set()

    edges = set()
    for link in links:
        local_id = link['local_device_id']
        remote_ip = link.get('remote_device_ip', '')
        remote_name = link.get('remote_device_name', '')

        # 匹配远端设备
        remote_dev = None
        if remote_ip and remote_ip in device_by_ip:
            remote_dev = device_by_ip[remote_ip]
        elif remote_name and remote_name in device_by_name:
            remote_dev = device_by_name[remote_name]

        if remote_dev:
            a, b = sorted([local_id, remote_dev['id']])
            edge_key = (a, b, link.get('local_intf', ''), link.get('remote_intf', ''))
            if edge_key not in edges:
                edges.add(edge_key)
                adjacency[local_id].add(remote_dev['id'])

    return {
        'devices': devices,
        'links': [
            {'source': a, 'target': b, 'local_intf': li, 'remote_intf': ri}
            for a, b, li, ri in edges
        ],
        'adjacency': {k: list(v) for k, v in adjacency.items()},
    }


def discover_single_device_neighbors(device_id: int) -> Dict:
    """发现单个设备的邻居"""
    device = get_device(device_id)
    if not device:
        return {'status': 'failed', 'message': '设备不存在', 'neighbors': []}

    if not device.get('is_enabled'):
        return {'status': 'skipped', 'message': '设备已禁用', 'neighbors': []}

    # 前置可达性检查：设备不在线时不进行邻居发现
    from .network_probe import deep_detect_device
    probe_res = deep_detect_device(
        device['ip'],
        protocol=device.get('protocol', 'ssh'),
        port=device.get('port', 22 if device.get('protocol', 'ssh') == 'ssh' else 23),
        username=device.get('username'),
        password=device.get('password'),
        enable_password=device.get('enable_password'),
        vendor=device.get('vendor', 'cisco'),
        timeout=8,
    )
    if probe_res['status'] != 'online':
        return {
            'status': 'failed',
            'device_id': device_id,
            'device_name': device.get('name'),
            'message': f"设备不可达: {probe_res.get('sub_status', probe_res['status'])}",
            'neighbors': [],
        }

    logger.info(f"开始发现设备邻居: {device['name']} ({device['ip']})")
    start = time.time()
    neighbors = discover_neighbors(device)
    duration = time.time() - start

    # 清除旧链路
    clear_links(device_id)
    # 保存新链路
    for n in neighbors:
        save_link(
            local_device_id=device_id,
            local_device_name=device.get('name'),
            local_device_ip=device.get('ip'),
            local_intf=n.get('local_intf', ''),
            remote_device_name=n.get('name', ''),
            remote_device_ip=n.get('ip', ''),
            remote_intf=n.get('remote_intf', ''),
            protocol=n.get('via_command', '').split()[0].upper() if n.get('via_command') else 'LLDP',
        )

    return {
        'status': 'success',
        'device_id': device_id,
        'device_name': device.get('name'),
        'neighbors': neighbors,
        'count': len(neighbors),
        'duration': round(duration, 2),
    }


def discover_all_devices_neighbors(device_ids: List[int] = None, max_workers: int = 8) -> Dict:
    """并发发现所有（或指定）设备的邻居"""
    if device_ids:
        devices = [get_device(did) for did in device_ids]
        devices = [d for d in devices if d]
    else:
        devices = list_devices(filters={'is_enabled': True})

    if not devices:
        return {'total': 0, 'success': 0, 'failed': 0, 'results': []}

    if not device_ids:
        clear_links()

    results = []
    success_count = 0
    failed_count = 0
    lock = threading.Lock()

    def _discover_one(d):
        nonlocal success_count, failed_count
        r = discover_single_device_neighbors(d['id'])
        with lock:
            results.append(r)
            if r['status'] == 'success':
                success_count += 1
            else:
                failed_count += 1

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_discover_one, d) for d in devices]
        for f in as_completed(futures):
            try:
                f.result()
            except Exception as e:
                logger.error(f"邻居发现异常: {e}")

    return {
        'total': len(devices),
        'success': success_count,
        'failed': failed_count,
        'results': results,
    }
