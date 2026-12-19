# 本机验证记录

日期：2026-11-07。

- 环境：Windows 10 x64 19045、Python 3.12.10。
- 绑定：MCP 1.30.0、Frida 17.26.1、Java bridge 7.0.13。
- `uv run pytest -q`：18 项通过。
- `uv run ruff check src tests scripts`：通过。
- Agent bridge 构建：通过。
- PyInstaller 便携目录构建：入口为 `dist/arida/arida.exe`。
- 发行版 smoke test：通过，初始化后列出 46 个工具，doctor、Agent resource 与 native Worker 加载正常。

测试包含真实 MCP stdio 客户端、输出截断与二进制完整性、超时和取消、任务重启语义、事件游标、设备别名、Shell 引用、下载完整性、Frida 会话和脚本管理。

Frida 功能验证在测试创建的临时 Windows Python 进程中执行，覆盖 Agent 加载、异步 Promise RPC、持久全局变量、内存读写/扫描和模块枚举。Frida Worker 的连接错误和退出另有回归测试；Windows Job Object 回收继承管道的后台辅助进程。

`scripts/smoke_package.py` 用于验证发行版 MCP 初始化、工具列表、doctor、Agent 文档和 native Worker 加载。它仅访问回环地址的关闭端口验证失败路径，不访问手机。

交互 CLI 在 Windows 伪终端中验证可启动并显示帮助；`pair` 会调用 `adb pair HOST:PORT CODE`，但未连接真实设备完成配对。重复启动时，额外实例自动使用独立的 `instances/<pid-id>` 数据目录。打包步骤将项目根目录的 `frida-server-17.26.1-android-arm64` 原样复制到发行目录，并可由 `doctor` 报告其路径和文件大小。

未执行：Android 真机、root ROM、USB/Wi-Fi 通信、ART Java Hook、16 KB 页、设备端 server 部署、UI 辅助输入法、长时间压力测试。这里的通过结果不代表上述硬件兼容性或性能目标已经认证。
