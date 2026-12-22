# Pi 与 macOS sandbox 调研

本篇保留 Pi 与其他 harness 的接入调研。Kata 主线、实测和 Dragonball 移植顺序见 [Kata on macOS 本地实验](./README.md)。

调研基线为 Pi checkout `44c44ee2188c2ff9de33e815408415327e336918`，Gondolin 发布版 `0.14.0`、`0.15.0` 及上游 `aa075db`，以及 Kata Containers 上游 `ec00c4d`。本机验证环境为 Apple M1 Pro、macOS 27.2.1、Node 24.24.0、Homebrew QEMU 11.1.4。下文区分源码行为、本机实测和建议设计。 [Pi 基线](https://github.com/earendil-works/pi/tree/44c44ee2188c2ff9de33e815408415327e336918) · [Gondolin 基线](https://github.com/earendil-works/gondolin/tree/aa075db96ebf566e120e5611fc2905532c5ee8e1) · [Kata 基线](https://github.com/kata-containers/kata-containers/tree/ec00c4dc48d58c8755c8db391068f1636dfdcd2b)

## 1. 结论

- **优先把 sandbox 做成独立服务。** Mac 宿主管 VM、工作目录授权、网络及凭据。ARM64 Linux guest 运行命令、文件操作和交互终端。Pi 可复用 `pi-env` 协议，其他 harness 可用通用接口，或作为完整进程在 guest 内运行。两种入口共享同一份 guest 文件视图。QEMU/HVF 和 libkrun/HVF 两条路径均在本机跑通了文件、搜索、PTY、取消及二进制流。
- **优先确定执行边界，再选 VMM。** 工具在 guest 内执行时，宿主扩展、项目资源加载、MCP、模型调用和会话分享仍各有权限。guest 断网后，宿主 harness 仍然可能把读出的源码发给模型。要分别控制工具执行、数据流向和谁能调用接口。
- **Dragonball 原生移植是 VMM 项目。** 当需求是复用特定 Dragonball 设备或维护统一的 KVM/HVF 实现时才做。只需要可靠的 Mac 后端时，现成的 Gondolin 有最多可直接复用的策略设施。需要自己发布嵌入式后端时，评估 Apple Virtualization.framework 和 libkrun。 [Gondolin 架构](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/architecture.md) · [Pi 隔离说明](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/containerization.md) · [Dragonball 依赖](https://github.com/kata-containers/kata-containers/blob/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/src/dragonball/Cargo.toml)

## 2. Pi 怎么解析本地目录和分发工具

| 层 | 当前行为 | 接入时要覆盖的地方 |
|---|---|---|
| CLI 启动与项目资源 | SDK 从指定的 `cwd`、现有会话的目录或 `process.cwd()` 取工作路径。它用于 settings、项目资源发现、会话目录和默认工具参数。上下文从全局 agent 目录加当前目录的祖先向下收集。Project trust 管项目 settings、MCP、扩展、技能等的加载，`AGENTS.md` 等上下文仍可能读取，且初始 `sessionDir` 查找早于信任决策。 | 如果宿主目录和 guest 工作树分开，得指定从哪里读项目指令、附件和配置，也得限制宿主自动加载项目可执行代码。 [SDK](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/src/core/sdk.ts#L191) · [资源加载](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/src/core/resource-loader.ts#L262) · [Project trust](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/security.md#L25) |
| CLI 默认工具与交互 | 默认开启 `read/bash/edit/write`，可选 `grep/find/ls`。工具以宿主账号权限访问路径，`cwd` 只是路径基准。`!` 有独立的用户命令入口。交互 `@` 补全默认用会话目录和宿主 `fd`。 | 单独换 `bash` 会造成 guest 运行测试、宿主执行 `edit` 的双视图。要一起接文件工具、`!`、`@`、附件及任何使用宿主文件或子进程的扩展。 [工具入口](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/src/core/tools/index.ts#L163) · [补全](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/src/modes/interactive/interactive-mode.ts#L968) |
| Gondolin 扩展示例 | 以 `process.cwd()` 作宿主挂载根，把它可写导出到 `/workspace`，替换七个工具和 `user_bash`，并修改系统提示里的工作目录。示例用 `vm.fs` 与 `vm.exec`，grep 通过逐文件读取实现。`vm.fs` 对部分挂载可直接操作宿主 provider。示例把工具收到的环境变量转给 guest。 | 可复用工具注册和路径映射思路。生产版应统一走 guest 路径、在 guest 内批量搜索，并显式构造 guest 环境。项目发现和其他宿主扩展仍要另外处理。 [扩展源码](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/examples/extensions/gondolin/index.ts#L308) · [Gondolin VFS 路径分发](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/vfs.md#which-paths-go-where) |
| Code mode | 模型生成的 JS 在 QuickJS 中跑，由宿主注入可调用的工具和模型。脚本看到什么取决于注入的能力，被调用的工具仍在各自的环境执行。 | 应同时约束工具注册、直接工具调用以及 Code mode 的可达工具。 [Code mode 文档](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/codemode.md) |
| p2 | 位置是 `{env,cwd}`。worker 保持在 p2 机器，远端使用 `RemoteExecutionEnv`。launcher 在 Linux SSH 宿主起 Gondolin、装 guest daemon，再转发 `pi-env serve` 的 stdin/stdout。终端、文件索引、上传、项目指令等使用指定环境。远端掉线时工具报错。标记为 sandbox 的环境还限制会话、子 agent 和终端迁出，宿主 MCP、端口、会话等另受会话工具策略控制。 | 接同样的协议可以复用数据路径。当前 p2 launcher 的 Linux、KVM、QEMU 检查及 qcow2 管理都得适配，注册一个普通远端环境也不会自动得到 sandbox 的会话迁出规则。 [p2 环境](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/docs/remote-envs.md) · [宿主检查](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/plugins/envs/sandbox/p2-sandbox.sh#L36) · [guest 进程桥](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/plugins/envs/sandbox/p2-sandbox.mjs#L520) |
| Pi Roam | 机器类型由 `MachineEnvironment` 提供 `env/process/fetch/uploads`。本机模式可能是 Node、混合 daemon 或全 daemon，但仍是宿主的文件和权限。SSH 与 Radius 使用远端环境。 | 将 Mac VM 注册成一个机器类型，文件、进程、HTTP 和上传均指向同一 VM，避免只替换工具导致其他入口仍在宿主。 [Roam 机器接口](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/roam/plugins/environments/contract.worker.ts#L41) · [本机模式](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/roam/plugins/environments/local-mode.ts#L79) |

当前可用方式为在目标项目中安装并运行 CLI Gondolin 示例，或者把整个 Pi 放进 VM、Docker Sandboxes 或 OpenShell。示例和 p2 都锁 Gondolin `0.14.0`，其中 QEMU 默认，krun 是实验后端。上游 `0.15.0` 在 Apple Silicon runner 与镜像资产匹配时通常优先用 krun。直接升级 SDK 会改变默认后端，生产配置宜固定版本与后端。 [Pi 操作说明](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/containerization.md) · [CLI 示例依赖](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/examples/extensions/gondolin/package.json) · [p2 launcher 依赖](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/plugins/envs/sandbox/host-package.json) · [Gondolin 0.14](https://github.com/earendil-works/gondolin/blob/v0.14.0/docs/backends.md) · [Gondolin 0.15](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/backends.md)

## 3. 虚拟环境怎么选

| 方案 | 适合的任务 | 要补的能力或限制 |
|---|---|---|
| **Gondolin + QEMU/HVF** | Mac 上验证工具协议、文件交换和真正不挂网卡的 guest。Linux 侧也有 QEMU/KVM。 | 带 QEMU 发布或要求本机安装。Homebrew QEMU 下本机实测共享目录走 `fuse.sandboxfs`。不同客体架构要使用对应 QEMU，跨 CPU 架构时通常要软件模拟。 [Gondolin QEMU](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/qemu.md) |
| **Gondolin + libkrun/HVF** | Apple Silicon 分发，无需单独 QEMU 做默认 VMM。现有 Gondolin 管文件、HTTP 策略和命令。 | 需要签名 runner、兼容的 ARM64 guest kernel/镜像，功能依赖 SDK、daemon、runner 和 guest 资产四方版本。严格断网要看 `no-tsi`，见第 6 节。 [Gondolin 后端能力](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/backends.md) |
| **自写 Virtualization.framework runner** | 要自己控制 Mac 发布、设备配置、进程生命周期，愿意维护 Swift/ObjC helper。VZ 已提供 virtio 块设备、目录共享和 vsock。 | 用 `com.apple.security.virtualization` entitlement。文件和网络策略、执行 RPC 与认证仍由产品实现。系统版本与配置影响保存状态等能力。Apple 的 `container` 在 Apple Silicon 上用每容器一 VM，能复用 OCI 镜像和 `vminitd` 的 vsock 模式，作为对照。 [Apple VZ](https://developer.apple.com/documentation/virtualization) · [Apple Containerization](https://github.com/apple/containerization) · [Apple container 技术概览](https://github.com/apple/container/blob/1.8.0/docs/technical-overview.md) |
| **Lima / 普通容器环境** | 给开发者提供熟悉、长期运行的 Linux 环境。Lima 提供 VZ/QEMU、目录挂载、网络和来宾进程，但实际权限取决于配置。 | 每任务身份、最小共享、出站策略、终端和会话生命周期要另设计。普通 OCI 容器在 Mac 上通常位于 Linux VM 内，要明确多个任务是否共享所挂的目录、VM 或容器 daemon。 [Lima VM 类型](https://lima-vm.io/docs/config/vmtype/) · [Lima 挂载](https://lima-vm.io/docs/config/mount/) |
| **Docker Sandboxes / OpenShell** | 优先运行完整 harness 并复用已有的凭据、网络和管理能力。Docker Sandboxes 文档给出本机 microVM 与宿主凭据代理。OpenShell 有 gateway、sandbox supervisor、文件和网络策略及推理路由。 | Docker 还提供原仓库只读、私有克隆可写的工作区模式。检查共享目录方向、不同平台的运行后端、组织控制面和数据留存责任。OpenShell 当前代码迁到 `ai-openshell/openshell`，应按实际部署模式核对权限。 [Docker 文件交换](https://docs.docker.com/sandboxes/workspaces/) · [Docker 架构](https://docs.docker.com/sandboxes/architecture/) · [Docker 凭据注入](https://docs.docker.com/sandboxes/credentials/injection/) · [OpenShell 源码](https://github.com/ai-openshell/openshell) · [OpenShell 支持矩阵](https://docs.nvidia.com/openshell/latest/about/support-matrix) |
| **远端 Linux/KVM / E2B 式服务** | 需要统一镜像、更多并发、团队共享算力或 x86-64 Linux 工作负载时。亦可直接把 p2 现有 SSH sandbox 当对照。Kata 上游已有在 workload container 启动 E2B `envd` 的设计。 | 源码、附件和工具输出跨机器，必须确定传输身份、出口、数据驻留、磁盘和日志保留策略。VM 的管理协议、客体进程 API 和云服务政策分别评估。 [p2 SSH sandbox](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/docs/remote-envs.md#L40) · [E2B 出网配置](https://e2b.dev/docs/sandbox/internet-access) · [E2B envd](https://github.com/e2b-dev/runtime/tree/main/packages/envd) · [Kata envd](https://github.com/kata-containers/kata-containers/blob/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/docs/design/envd.md) |

## 4. 工具 API、SSH、终端和 MCP

`pi-env` v1 的边界是字节流。`serve --token` 先发同步行，再交换带长度、请求 ID、JSON 元数据与二进制 payload 的帧。`Connection` 可以启动任意本地桥接命令，也能接受自定义 transport。p2 的 SSH/stdin 桥和 Radius 加认证的连接都是实例。同步 token 是帧定位用的握手，访问控制应来自 SSH、带权限的本地 socket 或外层经认证的连接。传输层要消费 stderr、传播 EOF、有界缓冲并保留二进制 stdout。 [协议](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/docs/protocol.md#L15) · [Connection 接口](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/src/connection.ts#L91) · [Radius agent](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/docs/agent.md#L168)

| 能力 | 接入设计 |
|---|---|
| 普通命令 | API 区分 `argv` 和显式 shell 字符串。尊重 guest 的工作目录、用户、环境、退出码和 timeout，流式分开 stdout/stderr。操作带 sandbox ID，断线后的新连接可以查询状态，具有副作用的请求由调用者决定是否重试。 |
| 文件、搜索与补全 | 所有路径解释交给 guest，避免 host cwd、波浪号展开和绝对路径被误用。大文件按块，限制遍历条目数、结果大小和耗时。`searchOpen` 是增量索引，第一条 query 允许空结果。`watch` 将 ready、变化和 overflow 区分，断线重连后应重新读取或建索引。 |
| PTY 与长期进程 | 普通 `exec` 在取消时结束进程组。交互程序使用 PTY 的输入、窗口大小和前台任务检测。`keep` 的终端可越过断线继续运行，需要会话归属、容量和显式销毁策略。仅中止客户端等待的实现会留下 guest 任务和占用。 |
| MCP | stdio 工具若需与工作区共享权限，通过 `openProcess` 在同一 guest 启动。HTTP MCP 可能从宿主发请求，也可以用 `pi-env http` 从 guest 发请求。两条路径使用的 loopback、DNS、OAuth 和能访问的目录不同。按 MCP server 分发授权，记录调用从哪个环境出去。 |
| UI 与全进程入口 | 宿主 Pi 保留 UI、模型和会话时，要接好 `!`、`@`、附件、终端与子会话。硬编码使用宿主文件系统和子进程的 harness 直接在 guest 内启动，再桥接 TTY 或该 harness 自带 RPC。Pi 的 `--mode rpc` 是 Pi 会话控制接口。`pi-env` 是通用客体执行接口。 |

[进程实现](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/src/process.ts) · [操作与可恢复 PTY](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/docs/protocol.md#L84) · [HTTP 模式](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/docs/http.md) · [Pi RPC](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/rpc.md) · [p2 MCP transport](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/plugins/mcp/transports.ts)

## 5. 跨系统文件交换

| 模式 | 典型使用 | 保证与成本 |
|---|---|---|
| **独立 guest 工作树 + 显式导入导出** | 不可信任务、批量任务、远端执行。用选定文件或提交创建 guest 工作树，记录输入基线。导出 diff、二进制或明确产物。 | 最容易界定读写权限。首次导入有 I/O，需支持未提交和未跟踪文件、删除、可执行位、symlink、二进制以及宿主并发编辑冲突。宿主导出应用时验证路径、类型、大小和基线，遇冲突保留可审阅产物。 |
| **只读共享 + guest 写层** | 大型资料、编译 inputs、依赖缓存。 | 保护宿主完整性，但共享内容仍可读。通过受控清单排除凭据和不需要的目录。guest 写层单独关联任务或镜像，给路径、容量和剩余空间定义行为。 |
| **实时可写共享** | 用户希望在 IDE 里即时看到变更。 | guest 的 rename、chmod 与写入可能改变宿主。限制到专门的工作树，尤其避开宿主凭据、socket、agent 配置和 Git 管理文件。并发宿主修改与 guest 编辑需要冲突语义。 |
| **选择性传输 / 对象文件视图** | 附件、日志、测试报告、训练数据或跨设备。 | 集中做 MIME/大小、内容与路径检查。传输支持校验和、分块及中断恢复。对象文件可按需加载，但缓存、写回、目录枚举、`close/fsync` 错误和本地 POSIX 文件系统的行为可能不同。 |

- **工作树和 Git。** 宿主的普通 Git worktree 的 `.git` 可以指向挂载外，submodule 和 LFS 也可能依赖工作树外的内容。首版以 guest 自己的仓库或输入快照为真源。导入前做清单和路径边界校验，导出用 guest 内的 Git 记录或显式文件清单。允许 guest 写共享 `.git` 时，宿主以后运行 Git 所信任的配置、hooks 和其他状态也进入风险范围。
- **跨 OS 语义。** 检查大小写冲突和 Unicode 文件名、模式位、UID/GID、ACL/xattr、LF/CRLF、硬链接、symlink、目录替换、文件锁和 fsync。Mac 的项目依赖缓存可能含 Darwin 原生二进制，`node_modules`、`.venv`、`target` 等应按 OS、架构、工具链和信任域分开。嵌套写入、大仓库索引和大量小文件往返尤其值得测。
- **实现差异。** Gondolin `RealFSProvider` 文档说明 Linux 用 `openat2(RESOLVE_BENEATH)`，其他宿主逐组件 `O_NOFOLLOW`，可叠加只读或隐藏路径策略。本机只验证一例只读和一例指向共享范围外的链接。Apple VZ virtio-fs、Gondolin 的 socket 转发 virtio-fs、QEMU 的 vhost-user virtio-fs 与 FUSE-over-virtio-serial 都要分别测。p2 的 qcow2 是客体磁盘写层，挂载到宿主的目录独立于 guest disk reset。 [Gondolin VFS](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/vfs.md) · [Gondolin 磁盘 checkpoint](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/snapshots.md) · [p2 磁盘与共享目录](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/docs/remote-envs.md#L62)

## 6. 网络连接和策略

| 通道 | 建议的策略 |
|---|---|
| **host ↔ guest 控制面** | 用 stdin/stdout over virtio-serial，或绑定每 VM 的 vsock（guest 端口经 host helper 暴露给授权调用者）。管理 socket 权限按账号并按任务校验能力。remote 用 SSH host key 或 TLS/relay 身份认证。guest 端控制点只提供该 guest 的能力。即使不挂网卡，主管理连接仍可使用。 |
| **guest 出网** | 将 `offline` 与 `managed-egress` 作为两种可验证配置。前者不挂网卡并确认没有隐含宿主代理。后者用宿主策略控制协议、域名、端口及解析后的地址。限制外部 DNS、私有地址、loopback、link-local、宿主服务，分别验证 IPv4/IPv6、重定向、长连接和 UDP。NAT 只处理网络可达性。 |
| **依赖与外部 API** | 给镜像构建、任务期下载、推理请求独立权限。默认无任务期原始 TCP。需要时按目的地和协议授权。HTTP 域名许可之后仍可上传数据，要求更严时限定请求方向、HTTP 方法、路径、响应体和具体仓库。使用私有 registry 镜像可以减少出网范围。 |
| **guest 服务入口** | 以显式映射开放所需端口，宿主默认绑定 loopback，预览或分享需要用户会话身份、限流和到期。Radius 的 private/public forward 有不同授权语义。检查 HTTP Upgrade/WebSocket 和长连接清理。 |
| **TLS 代理与凭据** | Gondolin 的 HTTP 策略代理可在 guest CA 下终结 TLS，宿主再连上游。证书固定、自带 trust store、mTLS 等应实际测试。代理现在属于明文数据的信任域。凭据从宿主存储注入精确授权的请求，禁止透传宿主环境、SSH agent 和 Docker socket，防止权限绕过 VM 文件边界。 |

**具体版本差异。** p2 在解析前用 `isRequestAllowed` 过滤非白名单目的地，降低被拒名称进入外部 DNS 的风险。Gondolin 默认策略与 p2 包装策略不同，Gondolin 的独立 SSH、TCP 映射、DNS 和 ingress 能力有自己的开关。`allowedHosts: []` 指经该 HTTP 策略的拒绝行为。`netEnabled: false` 的 krun runner 截至发布版 `0.15.0` 仍可能留下 libkrun TSI，把 guest socket 接到宿主网络。已读的上游 main 对缺少 `no-tsi` 的 runner 和缺少 `krun.no_tsi` 的 daemon 新增拒绝。做强离线承诺时应固定并检验后端与配套版本。本机 QEMU 验证了无网卡配置，krun 验证了有网卡时一条合成 HTTP 请求被拒绝。 [p2 policy 源码](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/apps/p2/plugins/envs/sandbox/p2-sandbox.mjs#L366) · [Gondolin 网络](https://github.com/earendil-works/gondolin/blob/aa075db96ebf566e120e5611fc2905532c5ee8e1/docs/network-access.md) · [Gondolin TSI 变更](https://github.com/earendil-works/gondolin/blob/aa075db96ebf566e120e5611fc2905532c5ee8e1/docs/upgrading.md) · [Docker sandbox 网络](https://docs.docker.com/sandboxes/network-access/)

## 7. 安全规则与隐私保护

假定 guest 会运行任意 Linux 用户态代码，项目文档、工具输出和 MCP 回应可以影响模型。VM 首先限制 guest 可触达的宿主资源，产品策略还需显式授权读、写、出网、取凭据、开端口、跨任务继承和导出。可信部分包括 VMM、宿主 bridge、文件服务、网络代理、镜像来源与构建环境。宿主以低权限运行 helper，分开任务账号/身份、限制目录和 fd，并设置 vCPU、内存、磁盘、输出、文件数、并发及运行时间配额。guest root 与宿主 root 分开。guest 任务本身也可用独立 Linux 用户运行。 [Gondolin 威胁模型](https://github.com/earendil-works/gondolin/blob/v0.15.0/docs/security.md) · [libkrun 安全模型](https://github.com/containers/libkrun/blob/main/docs/security-model.md) · [Pi 安全说明](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/security.md)

| 数据 | 可能到达的位置 | 产品需要的规则 |
|---|---|---|
| 源码、附件、命令输出和模型输入 | 宿主、guest、远端执行机、模型供应商、MCP | 在项目级指定哪些文件或工具结果可以进入模型、跨设备或进 MCP。对于受限项目使用允许的数据和模型端点。guest 离线与把上下文发往远端模型是独立选择。加密传输和存储，明确远端留存及删除责任。 |
| API key、GitHub/npm/SSH 凭据 | 宿主环境、Pi 的 `auth.json`、代理、guest shell、会话日志 | 保持真实凭据在宿主凭据库，使用短时、窄权限、绑定用途的令牌。p2 和 Docker 都有 guest placeholder、宿主代理替换的模式。即使 guest 读不到凭据值，也可能通过代理使用它的授权能力，故应同时限定目标与操作。必要时以独立用户隔开本机其他进程。 |
| 历史、审计、诊断 | Pi 的 JSONL、异常日志、工具输出 spill、PTY 重放、遥测、HTML/JSONL 导出、Radius 或 private gist | 默认审计记录主体、任务、能力、规则结果和字节数。正文和完整请求头按用途额外启用，明确访问权限、留存和删除。Pi 文档明确会话可含文件、命令输出与输入内容，`/share` 会跨出当前设备。诊断输出也应避免把绝对路径、环境值与远端响应体当日常遥测。 |
| 镜像和磁盘 | OCI registry、镜像缓存、qcow2、备份、宿主交换空间、guest 构建缓存 | 固定镜像内容标识、验证来源，任务盘单独管理。需要持续开发时按项目及信任域留盘，要求清理时一并处理导出、附件和宿主缓存。VM 退出会停掉客体，磁盘、宿主共享目录与云端记录遵循各自的删除策略。 |

[Pi 会话与分享](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/sessions.md#L72) · [Pi 环境变量](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/coding-agent/docs/environment-variables.md) · [pi-env 文件存放位置](https://github.com/earendil-works/pi/blob/44c44ee2188c2ff9de33e815408415327e336918/packages/env/docs/paths.md) · [Docker 凭据作用域](https://docs.docker.com/sandboxes/credentials/storage/)

## 8. 原生 Dragonball 移植路线

| 切面 | 先做什么 | 明确的局限 |
|---|---|---|
| VM/vCPU 与 guest boot | 在 `KvmContext`、地址空间和 vCPU 循环抽出平台边界。用 HVF 处理内存映射和 vCPU exit，接 ARM64 异常/MMIO、PSCI 和启动参数。实现一个独立的 ARM64 runner，先用单核引导，再验多核、中断与时钟。 | `hv_vm_create` 绑定进程，vCPU 有线程约束，运行器要签 `com.apple.security.hypervisor`。Apple 提供的 HVF GICv3 API 从 macOS 15 可用，若支持更旧系统需另实现或选择更高起点，并留意宿主内存对齐和客体设备布局。 [KVM context](https://github.com/kata-containers/kata-containers/blob/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/src/dragonball/src/kvm_context.rs) · [vCPU 实现](https://github.com/kata-containers/kata-containers/blob/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/src/dragonball/src/vcpu/vcpu_impl.rs) · [Apple HVF](https://developer.apple.com/documentation/hypervisor) · [Apple GIC](https://developer.apple.com/documentation/hypervisor/hv_gic_create(_:)) |
| 设备、宿主 I/O | 首版只接块设备、控制通道、必要时 RNG。复用能脱离 Linux 的队列与地址布局。为事件循环、队列通知、中断注入、定时、磁盘 flush 和共享文件分层，可参考 libkrun 的 macOS 事件通知及文件实现。 | KVM `ioeventfd/irqfd`、`epoll/eventfd/timerfd`、TAP、Linux 内核 vhost 与宿主 seccomp 都要换路径。Virtio 规范可以共享，设备实现的调用图里仍有 Linux 依赖。不同后端的热插拔、VFIO、快照和 KVM 性能特性先分开评估。 [Dragonball crates](https://github.com/kata-containers/kata-containers/tree/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/src/dragonball/crates) · [libkrun macOS 事件](https://github.com/containers/libkrun/tree/main/src/utils/src/macos) · [libkrun macOS 文件实现](https://github.com/containers/libkrun/tree/main/src/devices/src/virtio/fs/macos) |
| Kata 兼容层 | 如果必须兼容 Kata OCI/containerd 工作流，另梳理 shim、mount namespace、cgroups、网络、agent 协议及生命周期。只有 harness 工具时从简单 Linux init 启 `pi-env` 就够。 | 移植 Dragonball crate 只得到一个 VMM。Kata 宿主 runtime 的 Linux 抽象仍存在。保持原 Kata 更实际的路线是远端 Linux/KVM，或先探测是否能在 Mac 的 Linux VM 内嵌套虚拟化并提供 KVM。 [Kata Dragonball runtime](https://github.com/kata-containers/kata-containers/tree/ec00c4dc48d58c8755c8db391068f1636dfdcd2b/src/runtime-rs/crates/hypervisor/src/dragonball) · [VZ 嵌套虚拟化检测](https://developer.apple.com/documentation/virtualization/vzgenericplatformconfiguration/isnestedvirtualizationsupported) |
| 兼容、发布和运维 | 测最低 macOS、Apple Silicon 硬件差异和签名后的二进制。镜像、kernel、runner、daemon 和协议分别出版本，启动前检查兼容性。处理系统睡眠、VM 崩溃清理、磁盘回收及更新。 | ARM64 Linux 适合首发。Rosetta 可覆盖部分 x86-64 Linux 用户态程序，完整 x86-64 guest 需要其他宿主或 QEMU 软件仿真。Mac SDK、Xcode/模拟器、Darwin 签名和 Keychain 等任务需要不同环境。VM 状态文件也有主机、版本及设备兼容约束。 [Apple Containerization 平台](https://github.com/apple/containerization) · [Apple VM 状态 API](https://developer.apple.com/documentation/virtualization/vzvirtualmachine) |

如果用 Virtualization.framework，Apple 已经提供整台 VM 的设备和生命周期 API，可以写新的 Mac VM backend，共享 guest agent 和 harness 适配器。计划复用 Dragonball 的设备代码才需要选择更低的 HVF。可以同时保留 Linux/KVM 的 Dragonball 后端，避免让 Mac 产品依赖 Linux 专用功能的移植进度。

## 9. 本机验证与下一轮验收

测试使用隔离临时目录、发布版 Gondolin `0.15.0`、同版本的 native daemon/runner、发布版 Linux ARM64 `pi-env 1.11.0`、已缓存的 Alpine 镜像（build ID `54dcf475-f250-58af-9aec-79b62dab0ad1`）、2 vCPU 和 512 MiB。使用合成文件，没有发送模型请求。宿主 Node 客户端通过 Gondolin 的二进制 stdin/stdout 连接 guest daemon。测试只用小流量，正式桥接仍需处理有界输入队列和流控。

| 项目 | QEMU/HVF | libkrun/HVF |
|---|---|---|
| 启动及实际客体 | `Linux aarch64`，kernel `6.18.63-0-virt`。宿主进程参数显示 `-accel hvf`。 | `Linux aarch64`，kernel `6.12.68`。使用已发布的 macOS ARM64 runner。 |
| 共享目录 | `fuse.sandboxfs`。宿主文件可读、guest 写回宿主、只读目录拒绝写、一个跨共享范围的符号链接读取失败。 | `virtiofs`。相同读写和权限检查通过。 |
| 网络模式 | `netEnabled:false`，仅 `lo`。到文档保留地址的一次连接报 `Network unreachable`。 | `eth0` 和 `lo`，宿主配置 HTTP 拒绝策略后，`example.invalid` 得到 HTTP 403。未以 `0.15.0` 验证 krun 无网卡模式。 |
| `pi-env` | 协议握手、二进制分段读、目录列举、搜索、PTY 尺寸、stdin/stdout、取消及下一请求通过。在宿主改合成共享文件后，guest watch 以 polling 报变化。 | 同组测试通过，watch 保持 polling。 |

最近一轮单次首条命令约 327 ms / 293 ms。此前 libkrun 也出现过约 1.04 s。缓存已就绪，内核、文件传输和网络配置不同，样本不足以据此排名。本机 VZ 探测返回支持普通虚拟化、不支持嵌套虚拟化。未启动完整 Pi、p2、Roam 或其他 harness，未实测 VZ 后端启动、强离线 krun、长时间并发、完整网络审计和宿主崩溃恢复。

**下一轮实现顺序**

1. **先把路径走通。** Supervisor 最少提供创建、取消和销毁 sandbox，以及 `exec/PTY/import/export`。每个任务有独立身份和 guest 工作树。复用 `pi-env` 处理 guest 文件及进程协议。对宿主 Pi 先做工具和 `@` 补全接入，再做一条完整 harness guest 启动路径。
2. **加可测的默认策略。** QEMU/HVF 使用经过验证的离线配置作为基线。在线 profile 有单独网络策略、显式凭据转发和端口能力。构建阶段与任务期分别设权限。宿主状态机负责断线、终止、撤销、日志和残留磁盘。数据路径和策略 ID 随任务记录。
3. **用代表性项目验收。** 文件覆盖工作树、未提交修改、二进制、权限位、并发和掉电恢复。工具覆盖长输出、取消后无残留、断线不回退宿主、PTY 恢复、MCP 与子 agent。网络使用自有测试端点检查 DNS 和目标地址限制、凭据只在预期请求可用、端口超时撤销。性能统计首条指令 P50/P95、空载和峰值内存、并发任务、批量文件遍历及大文件吞吐。
4. **满足明确门槛后再决定自研后端。** 测量后如果瓶颈是文件交换和网络策略，优化现在的工作树与代理。如果限制来自 Mac 后端分发、VMM 资源或设备需求，再比较 VZ 与 libkrun。只有需要 Dragonball 设备或 Kata 集成时，启动原生移植的 ARM64 单核 boot spike。
