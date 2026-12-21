# 网络设备管理系统

基于 Flask + SQLite 的局域网网络设备管理桌面应用：设备台账、网络探测、配置备份、定时任务、远程终端与可视化大屏，支持打包为 Windows 可执行程序。

## 主要功能

- **设备管理**：设备增删改查、批量导入/导出 Excel、启用/禁用、设备在线状态检测
- **网络探测**：单机 ping、IP 段并发扫描（SSE 实时流式返回）、TCP 端口探测、深度探测（协议连接 + 认证）
- **配置备份**：通过 SSH/Telnet 采集设备配置，记录备份历史与统计（成功/失败/时长分布）
- **定时任务**：基于 cron 表达式定时执行配置备份，支持运行状态追踪与手动立即执行
- **远程终端**：Web 端连接设备执行命令，支持启动外部终端工具
- **拓扑发现**：通过邻居发现协议获取链路关系
- **用户与权限**：用户管理、角色权限（`/api/roles`）、会话管理、审计日志
- **告警通知**：SMTP 邮件告警，支持测试发送
- **可视化大屏**：ECharts 展示设备在线率、备份成功率、趋势、时长分布、桑基图等，支持全屏
- **系统设置**：登录页自定义背景图上传、系统配置管理、日志分类型查看
- **桌面集成**：系统托盘（启动/停止服务、打开界面、退出），退出时自动刷盘

## 技术栈

Python 3.8+ / Flask 3.0 / SQLite (WAL) / APScheduler / netmiko 4.x / ECharts / pystray / PyInstaller

## 快速开始

```bash
pip install -r requirements.txt
python app.py
```

启动后访问 <http://127.0.0.1:5000>，默认账号 `admin` / `admin123`（首次登录后请修改密码）。

## 目录结构

```
app.py                    程序入口：托盘、服务启停、数据迁移
网络设备管理系统.spec      PyInstaller 打包配置
core/
  database.py             SQLite 数据访问、表结构、初始化
  network_probe.py        ping / TCP 探测 / 深度探测 / 厂商识别
  device_connector.py     netmiko 连接与配置采集
  config_engine.py        配置备份编排（单台 / 全部）
  scheduler.py            APScheduler 定时任务
  topology.py             邻居发现与链路解析
  notifier.py             SMTP 邮件告警
  logger.py               分类型日志（system/operation/alert/audit/network）
  excel_importer.py       Excel 导入导出
web/
  app.py                  Flask 路由与全部 API
  templates/              index.html（管理台）、dashboard.html（大屏）、login.html
```

## 数据持久化

打包运行后数据保存在 `%APPDATA%\网络设备管理系统\`（开发模式在项目目录），重新打包或升级不受影响：

- `data/network_manager.db` — SQLite 数据库（WAL 模式，退出/停止服务时自动 checkpoint 落盘）
- `logs/` — 运行日志
- `static/backgrounds/` — 上传的背景图
- `data/.secret_key` — 会话密钥

启动时会自动把旧版位于程序目录下的数据迁移到该目录。

## 打包为 exe

```bash
pyinstaller 网络设备管理系统.spec --noconfirm --clean
```

产物位于 `dist/网络设备管理系统/`，运行其中的 `网络设备管理系统.exe` 即可。

## 注意事项

- 本工具会通过 SSH/Telnet 连接网络设备，请仅在授权范围内使用。
- 生产环境请务必修改默认管理员密码，并妥善保管设备凭据。
