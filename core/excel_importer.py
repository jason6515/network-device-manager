# -*- coding: utf-8 -*-
"""
设备信息 Excel 批量导入导出
"""
import io
import os
import re
import socket
import json
import platform
import subprocess
import time
import concurrent.futures
from typing import List, Dict, Tuple, Optional

try:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    OPENPYXL_OK = True
except ImportError:
    OPENPYXL_OK = False

# Excel 字段定义（顺序固定，与模板一致）
EXCEL_FIELDS = [
    "name",            # 设备名称 *
    "ip",              # IP地址 *
    "port",            # SSH端口
    "protocol",        # 协议 ssh/telnet
    "vendor",          # 厂商 *
    "device_type",     # 设备型号
    "username",        # 登录用户名 *
    "password",        # 登录密码 *
    "enable_password", # enable 密码
    "location",        # 位置
    "datacenter",      # 机房
    "rack",            # 机架
    "description",     # 备注
    "config_path",     # 配置保存路径
    "config_name_format",  # 配置文件命名格式
    "is_enabled",      # 是否启用
]

# 字段中文名
FIELD_LABELS = {
    "name": "设备名称*",
    "ip": "IP地址*",
    "port": "端口",
    "protocol": "协议",
    "vendor": "厂商*",
    "device_type": "设备型号",
    "username": "用户名*",
    "password": "密码*",
    "enable_password": "Enable密码",
    "location": "位置",
    "datacenter": "机房",
    "rack": "机架",
    "description": "备注",
    "config_path": "配置路径",
    "config_name_format": "命名格式",
    "is_enabled": "启用",
}

# 必填字段
REQUIRED_FIELDS = ["name", "ip", "vendor", "username", "password"]


def check_openpyxl() -> bool:
    return OPENPYXL_OK


def _build_template_workbook() -> "Workbook":
    """生成默认模板 Workbook"""
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"

    # 表头样式
    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    required_fill = PatternFill(start_color="FFE6E6", end_color="FFE6E6", fill_type="solid")
    thin = Side(border_style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # 写表头
    for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=FIELD_LABELS.get(field, field))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = border

    # 写示例行
    sample = {
        "name": "示例-核心交换机-01",
        "ip": "192.168.1.1",
        "port": 22,
        "protocol": "ssh",
        "vendor": "huawei",
        "device_type": "CE6850",
        "username": "admin",
        "password": "Admin@123",
        "enable_password": "",
        "location": "一楼办公区",
        "datacenter": "总部机房",
        "rack": "A01",
        "description": "核心交换",
        "config_path": "",
        "config_name_format": "",
        "is_enabled": "是",
    }
    for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
        cell = ws.cell(row=2, column=col_idx, value=sample.get(field, ""))
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        cell.border = border
        if field in REQUIRED_FIELDS:
            cell.fill = required_fill

    # 写第三行多个示例（常见厂商）
    more_samples = [
        {"name": "示例-H3C路由器-01", "ip": "192.168.1.2", "port": 22, "protocol": "ssh",
         "vendor": "h3c", "device_type": "MSR3640", "username": "admin", "password": "Admin@123",
         "enable_password": "", "location": "二楼", "datacenter": "总部机房", "rack": "A02",
         "description": "", "config_path": "", "config_name_format": "", "is_enabled": "是"},
        {"name": "示例-Cisco交换机-01", "ip": "192.168.1.3", "port": 22, "protocol": "ssh",
         "vendor": "cisco", "device_type": "Catalyst 9300", "username": "admin", "password": "Admin@123",
         "enable_password": "", "location": "三楼", "datacenter": "总部机房", "rack": "A03",
         "description": "", "config_path": "", "config_name_format": "", "is_enabled": "是"},
        {"name": "示例-Ruijie交换机-01", "ip": "192.168.1.4", "port": 22, "protocol": "ssh",
         "vendor": "ruijie", "device_type": "RG-S6510", "username": "admin", "password": "Admin@123",
         "enable_password": "", "location": "四楼", "datacenter": "总部机房", "rack": "A04",
         "description": "", "config_path": "", "config_name_format": "", "is_enabled": "是"},
    ]
    for r, s in enumerate(more_samples, start=3):
        for c, field in enumerate(EXCEL_FIELDS, start=1):
            cell = ws.cell(row=r, column=c, value=s.get(field, ""))
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            cell.border = border
            if field in REQUIRED_FIELDS:
                cell.fill = required_fill

    # 设置列宽
    widths = {
        "name": 22, "ip": 16, "port": 8, "protocol": 10, "vendor": 12, "device_type": 18,
        "username": 14, "password": 16, "enable_password": 14, "location": 14, "datacenter": 14,
        "rack": 8, "description": 20, "config_path": 18, "config_name_format": 26, "is_enabled": 8,
    }
    for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = widths.get(field, 14)

    ws.row_dimensions[1].height = 26
    ws.freeze_panes = "A2"

    # 添加说明 sheet
    ws2 = wb.create_sheet("使用说明")
    notes = [
        "1. 红色背景列为必填项：设备名称、IP地址、厂商、用户名、密码",
        "2. 厂商建议填写: huawei / h3c / cisco / ruijie / juniper / hp / dell / zte / other",
        "3. 协议支持: ssh / telnet",
        "4. 启用列填 是 / 否 （留空默认为 是）",
        "5. 示例行可以删除后填入真实设备信息",
        "6. 配置保存路径、命名格式留空则使用系统默认配置",
        "7. IP地址重复时系统会跳过并提示",
    ]
    for i, note in enumerate(notes, start=1):
        ws2.cell(row=i, column=1, value=note).font = Font(size=11)
    ws2.column_dimensions["A"].width = 80
    return wb


def generate_template_bytes() -> bytes:
    """生成 Excel 模板二进制数据"""
    if not OPENPYXL_OK:
        raise RuntimeError("openpyxl 未安装")
    wb = _build_template_workbook()
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generate_template_to_file(filepath: str) -> str:
    """生成 Excel 模板到文件"""
    if not OPENPYXL_OK:
        raise RuntimeError("openpyxl 未安装")
    wb = _build_template_workbook()
    wb.save(filepath)
    return filepath


def _device_to_row(device: dict) -> list:
    """将设备字典转为 Excel 行"""
    row = []
    for field in EXCEL_FIELDS:
        val = device.get(field)
        if field == "is_enabled":
            row.append("是" if val else "否")
        else:
            row.append("" if val is None else val)
    return row


def export_devices_to_bytes(devices: List[dict]) -> bytes:
    """导出设备列表到 Excel 字节流"""
    if not OPENPYXL_OK:
        raise RuntimeError("openpyxl 未安装")
    wb = Workbook()
    ws = wb.active
    ws.title = "设备清单"

    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    thin = Side(border_style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=FIELD_LABELS.get(field, field))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = border

    for row_idx, dev in enumerate(devices, start=2):
        for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
            value = dev.get(field)
            if field == "is_enabled":
                value = "是" if value else "否"
            if value is None:
                value = ""
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            cell.border = border

    widths = {
        "name": 22, "ip": 16, "port": 8, "protocol": 10, "vendor": 12, "device_type": 18,
        "username": 14, "password": 16, "enable_password": 14, "location": 14, "datacenter": 14,
        "rack": 8, "description": 20, "config_path": 18, "config_name_format": 26, "is_enabled": 8,
    }
    for col_idx, field in enumerate(EXCEL_FIELDS, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = widths.get(field, 14)
    ws.row_dimensions[1].height = 26
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_bool(value) -> bool:
    """将 Excel 中的是/否等文本转为 bool"""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("是", "yes", "y", "true", "1", "启用", "enable", "on"):
        return True
    if s in ("否", "no", "n", "false", "0", "禁用", "disable", "off", ""):
        return False
    return True


def _ip_is_valid(ip: str) -> bool:
    """校验 IP 格式"""
    if not ip:
        return False
    pattern = r"^(\d{1,3}\.){3}\d{1,3}$"
    if not re.match(pattern, ip.strip()):
        return False
    try:
        parts = [int(p) for p in ip.split(".")]
        return all(0 <= p <= 255 for p in parts)
    except Exception:
        return False


def _cell_value_to_str(val) -> str:
    if val is None:
        return ""
    return str(val).strip()


def parse_excel_file(filepath: str) -> Tuple[List[dict], List[str]]:
    """解析 Excel 文件，返回 (有效设备列表, 错误信息列表)"""
    if not OPENPYXL_OK:
        raise RuntimeError("openpyxl 未安装")
    wb = load_workbook(filepath, data_only=True, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], ["Excel 文件为空"]

    # 解析表头：表头可能是中文标签或英文字段名
    header = [(_cell_value_to_str(c)) for c in rows[0]]
    field_map = {}  # 列索引 -> 字段名
    for idx, col_name in enumerate(header):
        col_name_clean = col_name.replace("*", "").strip()
        # 匹配中文标签
        matched = None
        for f, label in FIELD_LABELS.items():
            if label == col_name_clean or label.replace("*", "") == col_name_clean:
                matched = f
                break
        if not matched and col_name_clean in EXCEL_FIELDS:
            matched = col_name_clean
        if matched:
            field_map[idx] = matched

    if not field_map:
        return [], ["无法识别表头，请使用系统默认模板"]

    devices = []
    errors = []
    seen_ips = set()

    for r_idx, row in enumerate(rows[1:], start=2):
        if not row or all(_cell_value_to_str(c) == "" for c in row):
            continue
        device = {}
        for col_idx, field in field_map.items():
            if col_idx >= len(row):
                continue
            value = row[col_idx]
            if field in ("port",):
                try:
                    device[field] = int(value) if value not in (None, "") else 22
                except (ValueError, TypeError):
                    device[field] = 22
            elif field == "is_enabled":
                device[field] = _parse_bool(value)
            elif field == "custom_params":
                # 不从Excel导入
                continue
            else:
                device[field] = _cell_value_to_str(value)

        # 校验必填
        for f in REQUIRED_FIELDS:
            if not device.get(f):
                errors.append(f"第 {r_idx} 行: 缺少必填字段 {FIELD_LABELS.get(f, f)}")
                device = None
                break
        if not device:
            continue

        # 校验 IP
        if not _ip_is_valid(device.get("ip", "")):
            errors.append(f"第 {r_idx} 行: IP 地址格式无效 ({device.get('ip')})")
            continue

        # 默认值
        device.setdefault("port", 22)
        device.setdefault("protocol", "ssh")
        device.setdefault("is_enabled", True)

        # IP 去重
        if device["ip"] in seen_ips:
            errors.append(f"第 {r_idx} 行: IP 重复 ({device['ip']})")
            continue
        seen_ips.add(device["ip"])

        devices.append(device)

    wb.close()
    return devices, errors
