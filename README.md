# Arida

Arida 是一个面向 Windows 的 MCP 服务，提供 ADB 和 Frida 操作，也可通过交互控制台调试 Android 设备。

## 快速开始

### 设置 ADB

安装 Android SDK Platform Tools，将 `adb.exe` 放入 PATH，或通过环境变量 `ARIDA_ADB` 指定 `adb.exe` 的完整路径。

### 设置 Frida

设备需要 root 和可用的 `su`。随包提供 Android arm64 版 `frida-server`，版本为 **17.26.1**，与 Arida 使用的 Frida 绑定一致。其他 ABI 可使用 `frida deploy DEVICE_ID FILE` 指定同版本、未压缩的二进制文件，也可用环境变量 `ARIDA_FRIDA_SERVER` 设置默认文件。

`frida start` 会复用设备上匹配的 Server，缺少匹配文件时才上传。

### 验证

使用便携包时，保留 `arida.exe`、`_internal` 和随包的 `frida-server`。在项目根目录运行以下命令检查本机依赖并打开控制台。

```powershell
.\dist\arida\arida.exe --doctor
.\dist\arida\arida.exe --cli
```

### 接入 MCP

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

### 从源码运行

需要 Python 3.12 或更高版本及 uv。

```powershell
uv sync --frozen
uv run --frozen arida --cli
```

更多用法见[快速上手](docs/QUICKSTART.zh-CN.md)。

### 使用

1. USB 连接后，在手机上允许此电脑调试，然后运行 `devices`。
2. 无线首次连接时，开启手机的无线调试，运行 `pair IP:配对端口 配对码`。随后运行 `devices` 查看已连接和自动发现的设备。若状态为 `discovered`，用该条目中的地址执行 `connect IP:连接端口`。配对和连接使用不同端口，可用 `discover` 查看 mDNS 广播。
3. 运行 `select DEVICE_ID` 选中状态为 `device` 的设备，再运行 `frida start`。用 `frida status` 查看状态，或用 `frida stop` 停止 Arida 管理的 Server。

### 其他

如需本机 HTTP 客户端，可运行 `uv run --frozen arida --transport streamable-http --port 8765`，连接到 `http://127.0.0.1:8765/mcp`。HTTP 模式面向同一台机器上的可信客户端。

默认数据目录为 `%LOCALAPPDATA%\Arida`，可通过 `ARIDA_DATA_DIR` 更改。

Arida 退出时会释放自己的会话与转发，设备上的 Server 继续运行。Frida 会话与脚本句柄随断线或 Worker 退出失效，重连后需要重新建立会话。

## 构建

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

测试覆盖 MCP stdio、设备发现与路由、Frida Server 复用与部署恢复、任务管理和 Windows 子进程回收。[验证记录](docs/VALIDATION.md) 标明了已验证范围。

## 许可

项目使用 [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) 许可证。第三方组件的许可见 [THIRD_PARTY.md](THIRD_PARTY.md)。
