# Kata on macOS 本地实验

以 Kata 的内核、客体镜像和 agent API 为基线。Pi 的 `pi-env` 是测试负载。目标是先得到一个能在 Mac 上反复运行的 Kata 客体，作为后续 Dragonball/HVF 移植的对照。

[Pi 与其他 harness 调研](./pi-harness-research.md) · [Kata Containers 4.5.0](https://github.com/kata-containers/kata-containers/releases/tag/4.5.0) · [Kata Substrate 构建与测试](https://github.com/kata-containers/kata-containers/blob/4.5.0/tests/integration/substrate/README.md)

## 已验证的链路

1. M1 Pro 上的签名 Swift launcher 用 Apple Virtualization.framework 启动 Kata 4.5.0 发布的 ARM64 `vmlinux.container` 和 Substrate rootfs。guest 内核为 `6.18.62-216`，`kata-agent` 是 PID 1。
2. launcher 通过 virtio-vsock 连 guest 端口 1024，并将连接交给宿主 Python 客户端。`grpc.Health/Check` 返回 `SERVING`，`Version` 返回 agent `4.5.0` 和 API `0.0.1`。
3. 客户端以 Kata ttRPC 创建 sandbox，用 `CopyFile` 分块送入静态 `pi-env` 和合成文件。它提交最小 OCI spec，调用 `CreateContainer` 和 `StartContainer`。容器在 `/workspace` 启动 `pi-env serve`。
4. 客户端通过 Kata `WriteStdin` / `ReadStdout` 交换 `pi-env` 二进制帧，检查客体架构和 cwd，读取宿主导入的二进制文件，在容器写入并回读另一份文件，再通过 `exec` 跑子进程并解析输出。最后关闭 stdin，等待退出并调用 `RemoveContainer`。

整个测试未配置网卡、宿主目录挂载、模型调用或真实凭据。工具通道仍走 vsock。此处使用 Substrate 版 agent，保留 guest seccomp 构建支持，其构建配置省略 agent policy 和 init-data。本实验未给这个 OCI spec 加 seccomp profile。复现只使用合成负载与临时可写磁盘。 [Kata agent 构建配置](https://github.com/kata-containers/kata-containers/blob/4.5.0/tools/packaging/static-build/agent/README.md) · [Kata agent RPC](https://github.com/kata-containers/kata-containers/blob/4.5.0/src/libs/protocols/protos/agent.proto) · [Apple virtio socket](https://developer.apple.com/documentation/virtualization/vzvirtiosocketdevice)

## 两个容易误判的启动条件

- Kata 的 ARM64 runtime 参数包含 `cgroup_no_v1=all systemd.unified_cgroup_hierarchy=1`。首次只给根盘和 console，kernel 已挂载 ext4 并进入 `/sbin/init`，但到宿主 deadline 时还没有 health 响应。加这两个参数后，原样的 guest 走通了 health 和容器启动。
- 极简 OCI spec 要给显式的 capabilities 对象，即使权限集合全空。Kata 的 rustjail 还要能在容器根下建立 `/dev` 链接和设备。本实验挂载 `/proc`、`/dev` tmpfs 和 `/dev/pts`，避免依赖未复制的完整发行版 rootfs。 [Kata ARM64 参数](https://github.com/kata-containers/kata-containers/blob/4.5.0/src/runtime-rs/arch/aarch64-options.mk) · [rustjail rootfs](https://github.com/kata-containers/kata-containers/blob/4.5.0/src/agent/rustjail/src/mount.rs)

## 复现

在本目录把下面的命令保存为临时脚本，用 Bash 运行。需要 Apple Silicon、支持 Virtualization.framework 的 macOS、Xcode Command Line Tools、Python 3、zstd。宿主 helper 签 ad-hoc 并带 `com.apple.security.virtualization` entitlement。下载和编译产物都在临时目录。

```sh
set -eu
lab_source="$PWD"
lab_dir="$(mktemp -d /tmp/kata-vz-lab.XXXXXX)"
cd "$lab_dir"

curl -fsSL --max-time 600 -o substrate.tar.zst \
  https://github.com/kata-containers/kata-containers/releases/download/4.5.0/kata-static-substrate-4.5.0-arm64.tar.zst
curl -fsSL --max-time 600 -o pi-env.tgz \
  https://registry.npmjs.org/@earendil-works/pi-env/-/pi-env-1.11.0.tgz

printf '%s\n' \
  '0d4f6e60f176226dc3419d0bfbf5670da596055a85f2009abaad424807f80ef6  substrate.tar.zst' \
  'a82313c983760138d8c6b9ae7af4ef70092a4a6da773c8df8d2b9e4010bc6400  pi-env.tgz' |
  shasum -a 256 -c

mkdir release
zstd -dc substrate.tar.zst | tar -xf - -C release
tar -xzf pi-env.tgz package/bin/pi-env-linux-arm64/pi-env

xcrun swiftc -parse-as-library "$lab_source/KataVM.swift" "$lab_source/VSockProbe.swift" -o kata-vm
codesign --force --sign - --entitlements "$lab_source/vz.entitlements" kata-vm

kata_assets="$lab_dir/release/opt/kata/share/kata-containers"
cp "$kata_assets/kata-containers-substrate.img" writable.img
python3 -c 'import subprocess, sys; subprocess.run(sys.argv[1:], timeout=30, check=True)' \
  ./kata-vm "$kata_assets/vmlinux.container" "$lab_dir/writable.img" \
  "$lab_dir/serial.log" "$(command -v python3)" "$lab_source/kata_probe.py" \
  "$lab_dir/package/bin/pi-env-linux-arm64/pi-env"
```

预期输出

```text
Kata grpc.Health: SERVING 4.5.0 0.0.1
pi-env hello: 1.11.0 linux aarch64 /workspace
Kata CopyFile and pi-env binary write/read: passed
pi-env exec over Kata stdin/stdout: passed
Kata container exited and was removed
```

用新的磁盘副本复跑。`serial.log` 用于查 guest 启动问题，成功的进程退出会停止 VM。Kata 的发布磁盘没有修改。客户端只实现本次需要的一元 ttRPC、Protobuf 字段和顺序 `pi-env` 请求。后续通用接入需要复用上游协议客户端，验证双向流控、并发和超时传播。

## 独立 vsock 数据通道

仍使用同一 Kata 4.5.0 guest。`1024` 运行 Kata ttRPC 控制面，数据通道由容器测试程序和宿主 VZ 直接建立。容器进程是 UID 65534，OCI capabilities 为空，拥有独立的网络命名空间。容器检查没有非 loopback 网卡。

| 方向 | 验证 |
|---|---|
| 容器 → macOS | 容器用 Linux `AF_VSOCK` 连接宿主 CID `2` 的 `18080`。宿主收到含 NUL 与 `0xff` 的二进制数据和 EOF，沿原连接回包。容器校验了回包和 EOF。 |
| macOS → 容器 | 容器先监听 `18081`。宿主用 VZ socket device 连接，发送相反方向的二进制样本，再半关闭写端。容器读取到 EOF 后回包，宿主校验回包和 EOF。容器看到的对端 CID 为 `2`。 |
| 未注册端口 | 容器连宿主 `18082`，本次得到 `ECONNRESET`。探针接受 `ECONNRESET` 或 `ECONNREFUSED`。 |
| 并发 VM | 同时启动两个 VM，复用相同的两个端口号。每个 VM 的数据包含各自的随机测试标识，两边均正确验证。原 `pi-env` 探针在另一台同时启动的 VM 上也通过。 |

网络隔离仍需单独控制 vsock。未配置网卡和容器网络命名空间都没有阻止这次 guest 发起 AF_VSOCK 连接。宿主应显式注册可用端口，将监听器绑定到 VM 和任务，校验每项应用操作。可以保留 Kata 控制面用途的 `1024`，把文件交换或 harness RPC 放在另外的数据通道上。观察范围为上述端口、短二进制消息和两台并行 VM。 [Apple VZ socket listener](https://developer.apple.com/documentation/virtualization/vzvirtiosocketlistener) · [Linux vsock(7)](https://man7.org/linux/man-pages/man7/vsock.7.html)

要复跑独立数据通道，将下面的命令追加到前面的 Bash 脚本。额外需要 Go 1.24 或更新版。探针静态交叉编译为 Linux ARM64，沿 Kata `CopyFile` 进入容器。可用新磁盘副本重复运行 `--vsock`，端口号无需改动。

```sh
(
  cd "$lab_source/vsock-guest"
  GOOS=linux GOARCH=arm64 CGO_ENABLED=0 \
    go build -mod=readonly -o "$lab_dir/vsock-guest" .
)
cp "$kata_assets/kata-containers-substrate.img" vsock.img
python3 -c 'import subprocess, sys; subprocess.run(sys.argv[1:], timeout=30, check=True)' \
  ./kata-vm --vsock "$kata_assets/vmlinux.container" "$lab_dir/vsock.img" \
  "$lab_dir/vsock-serial.log" "$(command -v python3)" "$lab_source/kata_probe.py" \
  --vsock "$lab_dir/vsock-guest"
```

Dragonball 4.5.0 把用户态 virtio-vsock 挂到 MMIO 设备层。它有 Unix socket、TCP 和内部连接器后端，设备管理器也直接接 epoll。Kata runtime-rs 的 hybrid-vsock 客户端则通过 Unix socket 发 `connect <port>`。移植时先固定 guest 侧 AF_VSOCK 和 Kata ttRPC 的行为，宿主侧分别适配 VZ 的 connect/listen API 或 Dragonball/HVF 自带的 Unix socket 后端。上表用例可以作为两条路径的共同验收。 [Dragonball vsock 设备管理](https://github.com/kata-containers/kata-containers/blob/4.5.0/src/dragonball/src/device_manager/vsock_dev_mgr.rs) · [Kata hybrid-vsock](https://github.com/kata-containers/kata-containers/blob/4.5.0/src/runtime-rs/crates/agent/src/sock/hybrid_vsock.rs)

## 接下来做 Dragonball

完整 `cargo check -p dragonball --target aarch64-apple-darwin` 在限时内仍在拉 workspace 依赖。另用独立的最小 Cargo 项目锁定 Kata 使用的 `kvm-ioctls 0.24.0`，同一目标实际编译报 `vmm_sys_util::ioctl` 和 `vmm_sys_util::eventfd` 在 Darwin 不可用。该结果定位到了首个直接依赖障碍。 [Kata 依赖声明](https://github.com/kata-containers/kata-containers/blob/4.5.0/Cargo.toml) · [kvm-ioctls 0.24.0](https://docs.rs/kvm-ioctls/0.24.0/kvm_ioctls/)

- **第一个交付点是用 Rust/HVF 启动同一份 Kata 资产。** Apple VZ 实验已经提供可工作的对照。移植初期只做 ARM64 单核、内存映射、串口、ARM Generic Timer、中断及 vCPU exit。先让同一 Kata kernel 吐出稳定的早期启动日志，再接块设备与 vsock，以本实验的 `Health.Check` 作为客体就绪判据。
- **先厘清宿主依赖界面。** Kata 4.5.0 的 Dragonball manifest 把 `kvm-bindings`、`kvm-ioctls`、`procfs`、`seccompiler` 和 `vmm-sys-util` 作为无宿主目标条件的依赖。应优先拆开 `KvmContext`、内存槽映射和 ARM vCPU/中断，检查队列通知依赖。Rust 侧可以参考 libkrun 的 HVF 实现，再判断哪些 Dragonball 启动与设备逻辑可原样复用。
- **Kata agent 留在核心路径。** 等自研后端能跑同一 guest，重用这里的 `CreateSandbox → CreateContainer → StartContainer` 与文件/工具探针。下一轮再单独量 virtio-fs 或块设备交换、网络策略和 agent policy。Kata 的 Linux host shim、containerd 整合和跨平台镜像管理各自有验收条件。 [Dragonball 4.5.0](https://github.com/kata-containers/kata-containers/tree/4.5.0/src/dragonball) · [Hypervisor.framework](https://developer.apple.com/documentation/hypervisor) · [libkrun HVF 源码](https://github.com/containers/libkrun/tree/main/src/hvf)

本实验验证了 Kata guest 与 Kata container 在 Mac 上可用，宿主 VM 后端为 Apple VZ。仍待验证的是原生 Dragonball 启动、完整 Kata runtime/shim、真实 Pi 会话和生产安全策略。
