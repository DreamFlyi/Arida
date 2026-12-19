# Arida 快速上手

本教程带你在 Windows 上连接 Android 16+ root 设备，并通过命令行或 MCP 客户端管理 ADB 与 Frida。无需连接手机也可以先运行 `--doctor` 检查电脑端环境。

## 1. 准备电脑

1. 解压或复制完整的 `dist/arida` 文件夹；不要只复制 `arida.exe`，同目录的 `_internal` 和 `frida-server-17.26.1-android-arm64` 也需要保留。
2. 安装 Android SDK Platform Tools，并确认 `adb.exe` 在 `PATH` 中；或者记下它的完整路径。
3. 在 PowerShell 中检查 Arida：

```powershell
cd C:\path\to\arida
.\dist\arida\arida.exe --doctor
```

输出会显示 Arida/Frida 版本、ADB 检查结果和随包 Frida server 的位置。若提示找不到 ADB，可在当前 PowerShell 会话中设置：

```powershell
$env:ARIDA_ADB = 'C:\Android\platform-tools\adb.exe'
```

## 2. 连接手机

### USB

在手机开发者选项中开启 USB 调试，用数据线连接并在手机上允许此电脑调试。启动控制台：

```powershell
.\dist\arida\arida.exe
```

输入以下命令查看设备并确认 root：

```text
devices
select DEVICE_ID
info
root id
```

将 `DEVICE_ID` 替换为 `devices` 输出中的设备 ID。`info` 会报告 Android 属性、root 探测结果、SELinux 状态和页大小。root 探测失败时，先确认 ROM 的 `su` 可用以及当前授权状态。

### 无线 ADB

手机与电脑先连接同一局域网。在开发者选项中打开“无线调试”，进入“使用配对码配对设备”，记下配对页面显示的 IP、配对端口和配对码。在 Arida 控制台运行：

```text
pair 192.168.1.20:37123 123456
devices
select DEVICE_ID
info
```

将示例 IP、端口和配对码替换为手机显示的值。`devices` 会自动发现局域网内的无线 ADB 设备，优先使用状态为 `device` 的端点。如果设备显示为 `discovered`，先运行 `connect IP:连接端口`，再从 `devices` 中选择端点。也可以运行 `discover` 查看配对和连接服务。无线调试主页面也会显示连接端口。

## 3. 启动 Frida

保持设备已连接，在 Arida 控制台运行：

```text
frida start
frida status
```

`start` 会校验并复用设备上由 Arida 部署的 Server。设备缺少匹配文件时，`start` 会部署发行包附带的 arm64 Server 或 `ARIDA_FRIDA_SERVER` 指定的文件。需要为其他 ABI 指定文件时，运行 `frida deploy DEVICE_ID C:\path\to\frida-server`，再运行 `frida start`。文件版本须与 Arida 所用 Frida 17.26.1 一致。停止由 Arida 管理的 Server：

```text
frida stop
```

## 4. 接入 MCP 客户端

把下面配置加入支持 MCP stdio 的客户端设置。将 exe 和 ADB 路径替换为本机实际路径：

```json
{
  "mcpServers": {
    "arida": {
      "command": "C:\\path\\to\\arida\\dist\\arida\\arida.exe",
      "args": [],
      "env": {
        "ARIDA_ADB": "C:\\Android\\platform-tools\\adb.exe"
      }
    }
  }
}
```

保存客户端设置并重启/刷新 MCP 服务。客户端通过 stdio 启动 Arida，不会进入交互 CLI。连接手机后，可在 MCP 客户端依次调用：

1. `device_list`：查看设备；后续设备操作都传入返回的 `endpoint` 作为 `device_id`。
2. `device_info(device_id)`：检查 Android、root 和页大小。
3. `frida_server(device_id, action="start")`。需要自定义 Server 文件时，先用 `action="deploy"` 和 `local_path` 指定该文件。
4. `frida_processes(device_id)`：查看 Frida 可见的进程。
5. `workflow_instrument(device_id, package="应用包名")`：启动应用并建立 Frida 会话与内置 Agent。该工具返回任务 ID；用 `task_get(task_id)` 查询任务结果，并记下返回的 `session_id`、`script_id`。
6. `frida_rpc(device_id, script_id, method="modules")`：读取模块列表示例。Agent 支持的其他 RPC 见 `src/arida/agents/API.md`，MCP 客户端也可读取 `arida://agent/api`。

Frida 的 `session_id` 和 `script_id` 在服务退出、Worker 超时或断开连接后会失效。重新连接后需重新 attach 并加载 Agent。

## 常用命令

在 Arida 控制台输入 `help` 可查看命令列表。常用命令包括 `devices`、`pair`、`connect`、`select`、`info`、`shell`、`root`、`frida deploy/start/status/stop` 和 `quit`。也可以显式运行 `arida.exe --cli` 打开控制台；MCP 客户端应使用默认 stdio 启动方式。

详细工具能力与执行语义见 [README](../README.md)；本机验证范围见 [VALIDATION](VALIDATION.md)。本项目尚未进行 Android 真机验证，教程中的实际设备兼容性仍取决于设备、ROM、root 授权和网络环境。
