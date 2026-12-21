# -*- coding: utf-8 -*-
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header
from .database import get_system_config
from .logger import setup_logger

logger = setup_logger()


def send_email_alert(subject: str, body: str, html: bool = False) -> bool:
    cfg = get_system_config()
    smtp_server = cfg.get('smtp_server')
    smtp_port = cfg.get('smtp_port', 25)
    smtp_username = cfg.get('smtp_username')
    smtp_password = cfg.get('smtp_password')
    smtp_tls = cfg.get('smtp_tls', False)
    notify_emails = cfg.get('notify_emails', '')

    if not smtp_server or not notify_emails:
        logger.warning("邮件通知未配置，跳过发送告警")
        return False

    recipients = [e.strip() for e in notify_emails.split(',') if e.strip()]
    if not recipients:
        return False

    msg = MIMEMultipart('alternative')
    msg['Subject'] = Header(subject, 'utf-8')
    msg['From'] = smtp_username or 'network-manager@local'
    msg['To'] = ', '.join(recipients)

    if html:
        msg.attach(MIMEText(body, 'html', 'utf-8'))
    else:
        msg.attach(MIMEText(body, 'plain', 'utf-8'))

    try:
        context = ssl.create_default_context()
        if smtp_tls:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=10)
            server.starttls(context=context)
        else:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=10)

        if smtp_username and smtp_password:
            server.login(smtp_username, smtp_password)

        server.sendmail(msg['From'], recipients, msg.as_string())
        server.quit()
        logger.info(f"邮件告警已发送: {subject} -> {recipients}")
        return True
    except Exception as e:
        logger.error(f"邮件发送失败: {e}")
        return False


def send_sync_failure_alert(device: dict, error_type: str, error_message: str):
    """发送设备配置备份失败告警"""
    subject = f"【配置备份告警】设备 {device.get('name', 'Unknown')}({device.get('ip')}) 备份失败"
    body = f"""设备配置备份失败通知

设备名称: {device.get('name', 'Unknown')}
设备IP: {device.get('ip')}
设备厂商: {device.get('vendor', 'Unknown')}
所在机房: {device.get('datacenter', '-')}
所在位置: {device.get('location', '-')}

错误类型: {error_type}
错误详情: {error_message}

请尽快检查设备状态及网络连接。
"""
    send_email_alert(subject, body)


def send_sync_summary_alert(success_list: list, failed_list: list):
    """发送配置备份汇总告警"""
    total = len(success_list) + len(failed_list)
    if total == 0:
        return
    subject = f"【配置备份日报】共 {total} 台设备，成功 {len(success_list)} 台，失败 {len(failed_list)} 台"
    body_lines = [f"配置备份任务汇总:\n", f"总计: {total} 台", f"成功: {len(success_list)} 台", f"失败: {len(failed_list)} 台\n"]
    if failed_list:
        body_lines.append("失败设备列表:")
        for item in failed_list:
            body_lines.append(f"  - {item['name']}({item['ip']}): {item['error']}")
    body = '\n'.join(body_lines)
    send_email_alert(subject, body)
