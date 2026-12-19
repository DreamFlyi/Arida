# Arida Windows MCP 实施计划

日期：2026-11-07。状态：已完成首版代码、Windows 构建及本机自动化验证；按要求暂不进行手机实测。本文保留完整设计目标，当前实际交付范围和接入方式以 README.md 为准。

## 1. 目标与范围

构建在 Windows 原生运行的统一 MCP Server，使 MCP 客户端能够通过 ADB 和 Frida 管理、操作和分析 Android 设备。已确认的目标设备为 **Android 16 及以上、已 root 的设备**，同时支持 **USB 有线连接和 Wi-Fi 无线连接**。

- 主机优先支持 Windows 11 x64，兼容性测试覆盖 Windows 10 x64；Windows ARM64 单独评估，不作为首版必达项。
- 手机优先覆盖 arm64 真机；x86_64 模拟器用于自动化回归。32 位进程按设备实际支持能力启用。
- Android 16 作为首个完整认证版本；后续 Android 版本逐版本认证，使用能力探测处理差异，不能预先承诺所有未来版本兼容。
- 首版交付可直接运行的 Windows 发行包、MCP 接入配置、诊断工具、中文文档及测试报告。桌面 GUI 可后续增加。
- “全量能力”定义为：完整覆盖约定的 ADB/Frida 能力矩阵，提供常用操作的结构化接口，以及 ADB shell、自定义 Frida 脚本/RPC 扩展入口。它不等于突破 Android、内核或目标进程的所有限制。
- root、adbd root、su 授权、SELinux 规则和目标进程可注入性分别检测。已 root 不代表所有接口一定可用。

## 2. 参考项目结论

参考项目均为 Python，使用官方 MCP Python SDK，许可证均为 MIT。建议在根目录建立独立的 `arida` 产品包，参考现有工具参数和行为，逐项迁移验证；保留所复用代码的版权声明。

| 证据 | 当前实现 | 对新项目的影响 |
| --- | --- | --- |
| `adb-mcp/TOOLS_OVERVIEW.md` | 文档列出 19 个常用工具 | 适合做基础功能清单，还需补充无线连接、端口映射、任务和高级操作 |
| `adb-mcp/src/utils/adb_helper.py:9` | 统一调用 `subprocess.run`，完整缓存文本输出 | 需要支持异步执行、二进制流、取消、输出上限及 Windows 子进程清理 |
| `adb-mcp/src/utils/adb_helper.py:36` | 命令失败返回空设备列表 | 需要区分无设备、缺少 adb、服务异常和权限问题 |
| `adb-mcp/fastmcp_server.py:580` | 启动提示直接 `print` 到 stdout | stdio 模式必须保证 stdout 仅输出 MCP 协议数据 |
| `frida-mcp/src/frida_mcp/cli.py:137` | attach 返回结果但未注册可继续操作的 session handle | 所有会话需要明确所有权、标识、状态和销毁路径 |
| `frida-mcp/src/frida_mcp/cli.py:248` | 会话 ID 使用 PID 和秒级时间戳 | 多设备、同秒重复 attach 存在冲突风险，改用独立 ID 和设备关联 |
| `frida-mcp/src/frida_mcp/cli.py:290` | 每次执行创建脚本，以固定 0.2 秒等待获取结果 | 改用请求 ID、完成事件和明确超时，覆盖 Promise 与异步 Java 操作 |
| `frida-mcp/src/frida_mcp/cli.py:360` | 消息持续追加到列表 | 高频 hook 需要有界队列、批量传输、丢弃计数和磁盘配额 |
| `frida-mcp/src/frida_mcp/cli.py:441` | 读取消息后清空列表 | 多次读取和多消费者需要基于游标的消息接口 |

当前文件检索及 CodeGraph 查询未发现测试文件。这些结论来自静态检查，尚未安装或启动参考项目验证运行效果。

## 3. 推荐架构

技术栈建议为 **Python 3.12 + 官方 MCP Python SDK + Pydantic + asyncio + 官方 adb.exe + Frida Python bindings**。版本在兼容性验证后精确锁定。JavaScript/TypeScript Agent 使用单独的可复现构建流程，并锁定 bridge 与构建工具版本。

Python 与现有项目和 Frida 绑定契合。主要性能成本来自设备通信、进程启动和 hook 事件量，先优化这些路径；只有实测发现主机端热点，才考虑引入原生扩展。

```mermaid
flowchart TD
    Client[MCP 客户端] --> Gateway[MCP 网关: stdio / 可选 Streamable HTTP]
    Gateway --> Core[设备注册表 / 任务调度 / 能力探测 / 资源所有权]
    Core --> ADB[ADB 适配器: 官方 adb.exe]
    Core --> Worker[按设备隔离的 Frida Worker]
    Core --> Store[SQLite 元数据 / 有界事件队列 / 文件产物]
    ADB --> USB[USB 通道]
    ADB --> WiFi[无线 ADB 通道]
    USB --> Phone[Android 16+ root 设备]
    WiFi --> Phone
    Worker --> Tunnel[ADB forward / 已验证的 Frida USB 通道]
    Tunnel --> Server[设备端 frida-server / Agent]
    Server --> Phone
```

设计要点：

1. MCP 层只负责协议、参数校验和结果映射，设备逻辑通过服务层调用，便于测试和 CLI 复用。
2. ADB 使用官方客户端与 ADB Server；先保证协议兼容，再通过批量查询、缓存和长连接监控降低开销。是否增加 ADB socket 优化由基准测试决定。
3. Frida 按设备隔离到 Worker 进程，按需启动。Frida native 调用卡死或崩溃时，可以终止对应 Worker，主服务和其他设备继续工作。
4. 同设备上的会话变更串行化，独立设备并发；只读查询有受限并发，安装、重启、切换连接等操作使用资源锁。
5. 默认单实例管理设备资源。多个 MCP 客户端通过同一服务的可选 HTTP 模式共享；独立 stdio 实例用资源租约检测冲突，不能同时抢占会话或端口。
6. SQLite 保存任务与产物索引，不序列化 Frida 对象。进程重启后将遗留会话标记失效，重新探测设备和端口状态。

建议代码目录：

```text
src/arida/
  server/             MCP transport、工具注册、resources
  core/               配置、错误、任务、调度、能力、资源租约
  devices/            设备身份、USB/Wi-Fi 通道、连接状态
  adb/                命令执行、系统/应用/文件/UI 操作
  frida/              Worker、server 管理、session、script、RPC
  agents/             JS/TS Agent 源码与构建产物
  events/             消息游标、限流、过滤与订阅
  artifacts/          文件、截图、日志、导出和配额
  diagnostics/        doctor、自检、指标和诊断包
tests/                契约、模拟后端、Windows 集成、真机回归
benchmarks/           相对 ADB/Frida 原生调用的性能基线
docs/                 能力矩阵、接入指南、故障恢复、发布记录
```

## 4. 功能矩阵

P0 是可用闭环与可靠性底座；P1 是完整首版；P2 是依据实际使用需求追加的增强项。工具数量由操作语义决定，以能力矩阵验收，避免仅靠大量工具名衡量覆盖率。

| 模块 | P0 | P1 | P2 |
| --- | --- | --- | --- |
| 环境诊断 | ADB/Frida/ABI/Android/root/SELinux/页大小检测 | 依赖安装与离线导入、版本切换和诊断包 | 更多 OEM/系统版本认证 |
| 设备通信 | USB 枚举、状态监控、无线 pair/connect/disconnect、明确设备选择 | mDNS 发现、重连、双通道关联、forward/reverse 与租约 | 更多模拟器和远程设备实验室适配 |
| Shell 与系统 | shell、exec-out、su、getprop、进程、基础 dumpsys、重启 | settings、权限、appops、用户、服务、广播、存储与网络诊断 | 厂商专有命令扩展 |
| 应用管理 | 列表、APK 安装/卸载、启动/停止、包信息 | split APK、安装会话、清数据、启停组件、提取 APK、应用数据导入导出 | 专用应用部署工作流 |
| 文件管理 | push/pull、列目录、stat、读写、mkdir、移动、删除 | 大文件进度、取消、校验和、批量同步、root 路径、归档导出 | 经验证的专用断点续传协议 |
| UI 与屏幕 | 截图、点按、滑动、按键、基础文本输入 | 录屏任务、UI 树/选择器/等待、中文输入辅助组件 | 实时屏幕流、复杂手势、OCR 定位 |
| 日志与性能 | logcat 查询及持续采集、CPU/内存/电池快照 | crash/tombstone、bugreport、Perfetto 任务与产物、采样记录 | 深度性能分析和报告模板 |
| Frida 环境 | 匹配版本/ABI 的 server 部署、状态、启停、连接 | 升级/回滚、健康探测、端口冲突处理 | 自定义构建和更多运行环境 |
| Frida 生命周期 | 进程/应用枚举、spawn/attach/resume/detach/kill | spawn/child gating、子进程追踪、挂起超时回收 | 大规模进程编排 |
| 脚本与消息 | load/unload、JS 执行、RPC、post/send、消息读取 | 持久上下文、异步结果、二进制数据、脚本热替换、错误栈 | 脚本调试与工具链扩展 |
| Java 分析 | 自定义 Agent 支持 Java bridge | 类/方法/重载/ClassLoader 查询、实例与方法调用、hook 管理 | 专用分析脚本包 |
| Native 分析 | 自定义 Agent 支持完整可用 Frida API | 模块/导出/符号/线程、内存读写/扫描、Interceptor、调用栈、NativeFunction | Stalker、CModule 等专用高阶工具 |
| 批量工作流 | 任务状态、取消、超时、清理 | 安装后启动并 hook、多设备批次、日志与截图联合采集 | 可视化编排 |

边界说明：

- 专用高阶工具进入 P2，不妨碍 P0/P1 使用自定义 Frida 脚本调用底层已有 API；每个接口仍受 Frida 版本与设备实际能力约束。
- UI 自动化采用成熟实现，例如先验证 uiautomator2 对 Android 16 的兼容性。中文输入使用可管理的输入法/辅助组件，提供安装、状态和恢复原输入法的完整流程。
- 应用数据导入导出需要明确 UID、权限、SELinux 标签、进程停止和数据一致性规则，不能把文件复制直接等同于可靠备份恢复。
- 普通 ADB push/pull 不宣称支持可靠断点续传；先实现任务重试与校验，需要续传时另行设计协议。
- 实时视频不走 MCP JSON 消息；MCP 仅控制会话并返回媒体访问方式和状态。
- Fastboot 属于另一套协议与设备状态，不纳入 ADB/Frida 首版覆盖承诺。

## 5. Android 16+、root 与双通道专项

### 5.1 兼容性先行

- 记录 Android API、build fingerprint、内核、CPU ABI、进程位数、实际内存页大小、root 实现、su 执行结果和 SELinux 状态。
- 使用真实 4 KB 与 16 KB 页配置验证 server 启动、注入、Java/Native hook；只在 4 KB 设备上通过不能视为完成 16 KB 支持。
- 将 Frida Python bindings、设备端 server、Agent bridge 和脚本运行时作为一组版本测试，默认绑定与 server 使用同一发行版本。
- 对 Java bridge 显式构建和加载，不假定所有 Frida 版本都默认注入全局 `Java`。Android 新版本的 ART 差异需要独立 smoke test。
- 对 PAC/BTI/MTE 等影响 Native hook 的机制按实际硬件覆盖；未测组合标注为未认证。
- root 探测使用有超时的非交互流程，识别尚待设备端授权的状态。不能让 su 提示永久挂起 MCP 调用。
- 支持在常见设备限制下选择可行的 server 启动方式；不把全局关闭 SELinux 作为正常部署步骤。

### 5.2 统一身份与连接

- 将“设备”与“连接端点”分开建模。同一手机可能同时具有 USB serial、无线地址和 Frida endpoint，这些字符串不能直接视为相同 ID。
- 首次关联使用经过验证的设备标识与设备侧探测信息；存在冲突时返回待绑定状态。不能仅凭型号或 IP 自动合并设备。
- 查询显式指定 `device_id`；多设备时缺失选择立即返回歧义错误。任务开始后固定解析结果，不能随设备列表变化改目标。
- USB 默认优先，可显式选择 Wi-Fi。无线优先使用系统无线调试配对机制；兼容已有 tcpip 模式，但不会自动打开未配置的监听端口。
- 配对涉及设备显示的配对码和端口，过期、未授权、mDNS 不可用、Windows 防火墙阻断分别报告；支持手工地址连接。
- Frida server 默认通过设备本地监听及 ADB forward 访问，避免要求将 Frida 监听端口暴露到局域网。
- 设备重启、进程重启、通道重建均更新 generation。PID、session、script 和端口租约关联 generation，防止旧 handle 操作新进程。
- 通道恢复后可重试只读操作。已有 Frida 会话可能失效，不能承诺 USB/Wi-Fi 切换后无损延续；重新 attach 和恢复脚本受显式策略控制。

## 6. MCP 接口与数据约定

- 默认 stdio；可选 Streamable HTTP。传输层共用业务逻辑，HTTP 的远程访问必须配置认证、访问控制和加密入口。
- 常用工具使用稳定、明确的名称，例如 `device_list`、`adb_shell`、`frida_attach`、`frida_script_load`、`frida_rpc_call`、`task_get`、`event_read`。
- 使用结构化输入/输出 Schema。正常结果、失败结果和未确定结果分开表示，不要求模型从自然语言字符串识别成功与否。
- 结果包含 `request_id`、目标设备、耗时、数据、产物和警告；错误包含稳定的错误码、可重试性、原始原因与恢复建议。按 MCP 规范映射 `isError` 和结构化结果。
- 常见错误码覆盖 `DEVICE_OFFLINE`、`DEVICE_UNAUTHORIZED`、`ROOT_DENIED`、`FRIDA_VERSION_MISMATCH`、`SESSION_LOST`、`TIMEOUT`、`OUTPUT_TRUNCATED`、`RESOURCE_BUSY`、`RESULT_UNKNOWN`。
- 安装、录屏、长日志采集、内存扫描等返回 `task_id`，通过独立查询/取消工具管理。MCP 进度通知作为增强，不依赖客户端支持某个实验性任务扩展。
- 事件读取采用 `cursor + limit + wait_ms`，返回 `next_cursor`、截断与丢弃计数，支持多个消费者独立读取。通知只负责提示变化，高频事件不逐条推送 MCP。
- 截图可返回受限大小的图像内容；完整图片、视频、二进制内存和大日志保存为产物，通过 resource URI、路径或受控下载方式访问。
- 列表分页、文本限长、二进制单独传输；工具集按启动配置选择，保持本次客户端连接内的工具 Schema 稳定。
- 能力探测返回“支持、缺少前提、不支持、未知”及原因。设备环境变化后重新探测，不以工具是否注册来代表设备一定支持。
- 自定义 shell 与 Frida 脚本提供完整扩展能力，同时沿用设备绑定、超时、资源配额和审计，不能绕开调度底座。

## 7. 稳定性设计

### 7.1 生命周期与失败语义

- 设备状态至少区分 discovered、unauthorized、ready、offline、reconnecting、removed；Frida 会话区分 attaching、active、detached、failed、closed。
- 每项操作都有开始条件、超时、取消行为和清理路径。远程进程可能已执行而主机未收到结果，此时返回 `RESULT_UNKNOWN` 并通过状态查询确认，不能盲目再次执行。
- 重试仅适用于明确幂等的步骤。重启、方法调用、内存写入、应用清数据等不自动重复；批次失败返回逐项结果，补偿操作单独记录。
- 为 spawn/gating 设置所有权和超时，避免客户端断开后应用永久挂起。释放、恢复或终止的策略在创建任务时确定。
- Worker 崩溃只重启对应 Worker，其会话标记失效。主服务重启后遗留任务标记 interrupted/unknown，先核实设备状态再允许继续。
- 仅回收本服务创建并持有租约的进程、端口和临时文件。不能以全局 `adb kill-server`、关闭所有转发或杀死所有 frida-server 作为默认恢复措施。

### 7.2 Windows 执行可靠性

- 使用参数数组启动绝对路径的可执行文件，不经过 cmd/PowerShell 拼接执行。Android shell 参数另做正确编码，因为主机无 shell 不代表设备端没有 shell 解析。
- 专门覆盖中文/空格/长路径、引号、特殊字符、二进制零字节与不同代码页。二进制通道不做文本解码和 `.strip()`。
- 管理的短命子进程使用 Windows Job Object 或等价的进程树清理方式；共享 ADB Server 与客户端进程生命周期分开处理。
- 本地 adb 客户端退出不代表手机上的录屏或 shell 作业终止；远程长任务保存 PID/会话标识，提供可验证的停止流程。
- 所有诊断日志写 stderr 或日志文件。以协议解析测试保证启动、运行、异常和退出时 stdout 均无非 MCP 内容。
- 普通使用不要求 Windows 管理员运行；驱动安装等系统配置单独说明。

### 7.3 消息与资源上限

- 为任务、并发、单次响应、会话、脚本、事件缓存、产物磁盘空间分别设置配额。
- Frida 回调只进行轻量入队，不在回调里阻塞等待磁盘或网络；Agent 侧过滤、采样和批量发送降低手机进程负担。
- 对事件洪峰采用明确策略：采样、丢弃最旧事件、限量落盘或结束采集，并返回计数。不能承诺无限速率、零丢失和固定资源占用同时成立。
- 认证信息与配对码不写普通日志；任意脚本和 shell 的审计可记录摘要及目标，完整内容按配置保存。
- 不可逆操作在 API 层要求明确目标与对应操作参数；是否需要额外确认由客户端策略配置，不影响常规读写操作效率。

## 8. 性能策略与验收目标

以下为拟定目标，必须在 P0 用固定硬件和版本测量后校准，不代表当前已经达到。分别统计冷启动、热运行、USB 和 Wi-Fi，记录 p50/p95/p99 与失败率。

| 项目 | 拟定目标 | 测量条件 |
| --- | --- | --- |
| MCP 额外延迟 | 热运行简单查询 p95 额外开销不超过 50 ms | 相对同机直接 ADB/Frida 调用，排除模型推理时间 |
| 大文件吞吐 | 不低于直接 adb 基线的 90% | 同一 1 GiB 文件、同一设备/通道；校验耗时另报 |
| 热 RPC 开销 | p95 额外开销不超过 30 ms | 相对已 attach 的 Frida Python 直接 RPC，小型固定返回值 |
| 设备并发 | 8 台设备各一个持续采集任务时仍可查询和取消任务 | 先使用模拟后端压测，再按实际硬件补做 8 台验证 |
| 事件吞吐 | 主机管道承受合计 10,000 条/秒、每条不超过 512 B 的结构化事件 | 批处理且有配额；设备端 hook 上限和目标应用开销另测 |
| 稳态内存 | 预热后 24 小时净增长小于 50 MiB，队列遵守配额 | 固定任务数与缓存配置，统计主服务与所有 Worker |
| 稳态运行 | 24 小时无服务崩溃、无失控句柄/子进程增长 | 混合查询、RPC、采集和定期任务释放 |
| 失败恢复 | 授权和链路恢复后 15 秒内重新发现设备；100 次断连循环不串设备 | USB/Wi-Fi 分别测试；不包含等待人工授权或配对时间 |
| 功能成功率 | 健康设备上的已认证确定性操作至少 99.9%，不少于 10,000 次样本 | 外部故障单独注入与统计，不能用总平均掩盖失败模块 |

优先优化设备属性批量获取、状态短期缓存、`track-devices` 持续监控、脚本/RPC 复用和事件批量传输。大文件采用流式管道，避免全文进内存或转成 JSON。CPU 密集解析在必要时放入独立执行单元。

恢复成功指设备重新可用，不代表旧 Frida session、RPC 或未完成写操作被无损恢复。故障注入的验收重点是错误状态准确、资源可回收和其他设备不受牵连。

## 9. 测试与发布

- 单元与契约测试：参数/输出 Schema、错误分类、设备绑定、状态机、重试边界、并发租约和消息游标。
- Windows 集成测试：实际子进程、取消/超时/进程树退出、stdio 纯净、UTF-8 与路径、打包后依赖加载、重复启动。
- 真机测试：Android 16 root 的至少两个厂商/ROM，4 KB 与 16 KB 页配置，USB 与无线配对，双通道同时连接，su 待授权/拒绝/通过。
- 每个后续 Android 大版本加入认证矩阵，测试 Java bridge、Native hook、spawn、后台进程和权限差异。
- Frida 专项：Promise 与 Java.perform 异步完成、脚本语法错误、RPC 超时、进程退出、PID 复用、server 版本不匹配、server/Worker 崩溃和消息洪峰。
- 故障注入：拔线、Wi-Fi 断开、IP/端口变化、ADB Server 重启、磁盘满、客户端断开、主机休眠唤醒、设备重启和残留任务恢复。
- 客户端联调：MCP Inspector 与至少两个真实目标客户端，覆盖初始化、工具调用、取消、resources、大结果和错误显示。
- 交付优先使用包含运行时的便携目录包；评估 PyInstaller onedir 的 Frida native 依赖加载后决定最终打包方式。
- ADB 与设备端 server 的获取方式记录版本、来源、校验和和许可证；支持指定已有二进制与离线导入，是否随包分发分别审查。
- 锁文件、可重复构建、第三方声明、发行校验和、依赖清单、升级/回滚与诊断日志构成发布必备产物。

## 10. 实施阶段与退出标准

按一名熟悉 Python、Windows 和 Android 调试的开发者、真机及时可用估算，完整首版约 **8-12 周**。这是工作量估算，不是未做兼容性验证前的固定交期；Android/Frida 上游兼容问题需要单列跟踪。

| 阶段 | 估算 | 主要产物 | 退出标准 |
| --- | --- | --- | --- |
| P0 兼容性验证 | 3-5 个工作日 | 版本矩阵、真机探针、最小 MCP 链路、性能基线 | USB 和 Wi-Fi 均完成 shell、截图、root、spawn/attach、Java/Native hook、RPC 和 detach；16 KB 有实测结论 |
| P1 运行底座 | 1-2 周 | 配置、结构化错误、进程执行器、设备注册表、任务、事件/产物、基础测试 | 超时/取消/子进程回收正确，多设备目标无歧义，stdio 协议纯净 |
| P2 ADB 完整模块 | 1-2 周 | 无线与转发、应用、文件、系统、屏幕和日志工具 | 约定 ADB 能力矩阵通过；中文路径、二进制、长任务和权限差异有回归 |
| P3 Frida 完整模块 | 约 2 周 | server 管理、隔离 Worker、session/script/RPC、异步消息 | Android 16 Java/Native 链路稳定，脚本可卸载，会话失效明确，Worker 故障不拖垮服务 |
| P4 联合操作与增强 | 1-2 周 | UI/中文输入、常用 Java/Native 高级工具、批量工作流、可选 HTTP | 安装到 hook 的端到端工作流和双通道恢复通过，权限/配额可配置 |
| P5 稳定化与发行 | 约 2 周 | 24 小时稳定性报告、故障与性能报告、Windows 包、接入文档 | 全部已承诺功能有验证结果，无未关闭的阻断性缺陷，干净 Windows 环境可运行 |

P0 未通过的核心兼容项先解决或明确收窄支持矩阵，不能把风险拖到发行阶段。阶段 P0-P5 是实施阶段编号，与功能矩阵中的 P0/P1/P2 优先级含义不同。

首个演示版本在兼容性验证后通常可于 2-3 周形成；完整首版以阶段退出标准验收。实时视频、复杂 Stalker 专用工作流、GUI 和未认证厂商扩展独立排期。

## 11. 开工顺序

第一步验证真实 Android 16 root 设备上的最短闭环：环境诊断 -> USB/无线识别 -> root shell -> 匹配 server 部署 -> spawn/attach -> Java/Native hook -> RPC/消息读取 -> 卸载与清理。同步采集延迟、内存页配置和失败原因。

第二步冻结第一批已验证版本和 API 契约，搭建运行底座，再按能力矩阵扩展工具。每新增一类操作，必须同时定义超时、取消、权限、产物、重试边界和验证方式。

开工时需要记录的环境信息：实际手机型号/ROM、root 实现、内存页大小、目标 Windows 版本、首批 MCP 客户端、预计同时连接设备数，以及是否需要远程 HTTP。暂按本机使用、8 台并发验收目标规划；这些信息用于调整矩阵和验收资源，不阻碍先做最小闭环。
