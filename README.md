# Arida

Arida 是面向 Windows 的 ADB 与 Frida MCP 服务，适用于通过 USB 或 Wi-Fi 调试 Android 设备。它提供交互控制台，也可作为 MCP 服务接入客户端。设备上的 Frida Server 需要 root 和可用的 `su`。

## 安装与启动

安装 Android SDK Platform Tools，将 `adb.exe` 放入 PATH，或设置环境变量 `ARIDA_ADB`。使用便携包时，保留 `arida.exe`、同目录的 `_internal` 和随包 Frida Server。

```powershell
.\dist\arida\arida.exe --doctor
.\dist\arida\arida.exe --cli
```

从源码运行需要 Python 3.12 或更高版本及 uv。

```powershell
uv sync --frozen
uv run --frozen arida --cli
```

`--doctor` 检查本机 ADB、Frida 版本与 Server 文件位置。连接设备的完整示例见 [快速上手](docs/QUICKSTART.zh-CN.md)。

## 连接 Android 并启动 Frida

1. USB 连接后，在手机上允许此电脑调试，然后运行 `devices`。
2. 无线首次连接时，开启手机的无线调试，运行 `pair IP:配对端口 配对码`。随后运行 `devices` 查看已连接和自动发现的设备。若状态为 `discovered`，用该条目中的连接地址执行 `connect IP:连接端口`。也可用 `discover` 单独查看 mDNS 广播。配对端口和连接端口通常不同。
3. 运行 `select DEVICE_ID` 选中状态为 `device` 的设备，再运行 `frida start`。用 `frida status` 查看状态，或用 `frida stop` 停止 Arida 管理的 Server。

`frida start` 会复用设备上与本机已知文件校验和匹配的 Arida Server。检测到匹配的 Server 已运行时，会直接建立 ADB 转发。设备缺少匹配文件时，Arida 才会上传并校验随包的 Android arm64 Server。其他 ABI 可用 `frida deploy DEVICE_ID FILE` 指定文件，或设置 `ARIDA_FRIDA_SERVER`。Server 的版本需与本项目的 Frida 绑定 **17.26.1** 一致。

## 接入 MCP

将示例中的路径替换为本机实际路径。源码启动配置见 [mcp.source.json](examples/mcp.source.json)。

```json
{
  "mcpServers": {
    "arida": {
      "command": "C:\\path\\to\\arida\\arida.exe",
      "args": ["--transport", "stdio"],
      "env": {
        "ARIDA_ADB": "C:\\Android\\platform-tools\\adb.exe"
      }
    }
  }
}
```

- 用 `device_list` 查看端点，用 `device_wireless` 发现、配对或连接无线设备。设备操作需要显式传入 `device_id`。同一设备有多条通道时，可用 `device_bind` 绑定别名并设定优先顺序。
- 用 `frida_server(device_id, action="start")` 启动或复用 Server，再调用 `frida_processes` 或 Frida 会话工具。[Agent API](src/arida/agents/API.md) 也可通过 MCP 资源 `arida://agent/api` 读取。
- 安装、传输、录屏和日志采集等长操作返回任务 ID。用 `task_get` 查看进度，用 `task_cancel` 取消。用 `event_read` 读取事件，用 `artifact_read` 分块读取产物。

如需本机 HTTP 客户端，可运行 `uv run --frozen arida --transport streamable-http --port 8765`，连接到 `http://127.0.0.1:8765/mcp`。HTTP 模式面向同一台机器上的可信客户端。

默认数据目录为 `%LOCALAPPDATA%\Arida`，可通过 `ARIDA_DATA_DIR` 更改。Arida 退出时会释放自己的会话与转发，设备上的 Server 继续运行。Frida 会话与脚本句柄随断线或 Worker 退出失效，重连后需要重新建立会话。

## 开发与打包

```powershell
uv sync --frozen --group dev
npm ci
npm run build
uv run --frozen ruff check src tests scripts
uv run --frozen pytest -q
powershell -ExecutionPolicy Bypass -File scripts/build.ps1
uv run --frozen python scripts/smoke_package.py
```

构建输出位于 `dist/arida/`。服务入口与 MCP 工具在 `src/arida/server.py`，ADB 调用和 mDNS 解析分别在 `src/arida/adb.py` 与 `src/arida/mdns.py`，Frida Server 生命周期在 `src/arida/service.py`，本机 Worker 管理在 `src/arida/frida.py`。

测试覆盖 MCP stdio、设备发现与路由、Frida Server 复用与部署恢复、任务管理和 Windows 子进程回收。[验证记录](docs/VALIDATION.md) 标明了已验证范围。第三方依赖见 [THIRD_PARTY.md](THIRD_PARTY.md)。
