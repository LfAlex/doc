# Docker 存储与网络方案：Storage Driver / Network Driver 底层拆解

> 定位：本文补 `Docker.md`（架构图）与 `容器框架设计与Kubernetes底层原理详解.md`（namespace/cgroup 原理）之间的空白——**镜像怎么落到磁盘、容器怎么连上网**。
> 阅读前置：已经知道"容器是带 namespace + cgroup 的进程"。若还不清楚，先读 `容器框架设计与Kubernetes底层原理详解.md` 第 1 章。

## 目录

- 第 1 章 镜像分层的物理形态：从 layer 到 overlay2 目录
- 第 2 章 Storage Driver 对比与选型
- 第 3 章 写时复制、whiteout 与三个必踩的坑
- 第 4 章 容器网络：docker0、veth、iptables 三段式
- 第 5 章 五种 Network Driver 与典型拓扑
- 第 6 章 端口映射到底是谁在做转发
- 第 7 章 面试题库（分级）
- 第 8 章 速查表

## 第 1 章 镜像分层的物理形态

一条 `docker pull nginx:1.25` 之后，磁盘上多了两类东西：

```
/var/lib/docker/
├── image/overlay2/
│   ├── layerdb/sha256/<chain-id>/     # 层元数据：parent、diff、size
│   └── imagedb/content/sha256/<id>    # 镜像配置（config json）+ manifest
└── overlay2/
    ├── l/<short-id>                   # 短链（symlink），给 lowerdir 用，规避路径长度上限
    └── <cache-id>/
        ├── diff/                      # 本层新增/修改的文件（只读层的真实内容）
        ├── link                       # 记录自己的短链名
        ├── lower                        # 父层短链
        └── work/  merged/             # 仅容器层有 merged
```

**关键点：layer（逻辑层）不等于 cache-id（物理目录）**。多个镜像共享同一层时，`diff/` 只存一份——这就是"拉 10 个基于 `debian:12` 的镜像只占一份基础层"的原因。

容器启动时，Docker 在 `overlay2/<id>/` 下建一个空 `diff/`（可写层），然后把镜像各层按顺序拼成 `lowerdir`，用 overlayfs 挂到 `merged/`：

```
mount -t overlay overlay \
  -o lowerdir=l/A:l/B:l/C,upperdir=<id>/diff,workdir=<id>/work \
  <id>/merged
```

`lowerdir` 支持多层（内核上限 500 层，Docker 默认限制 `overlay2.size` 相关的层数在 128 以内），**顺序是从上到下**：A 比 B 新，同名文件 A 覆盖 B。

## 第 2 章 Storage Driver 对比与选型

| Driver | 原理 | 适用 | 硬伤 |
|---|---|---|---|
| `overlay2` | Union Mount（内核 overlayfs） | **默认，绝大多数 Linux 生产环境** | 需内核 ≥ 4.0；xfs 必须 `ftype=1`；inode 消耗大 |
| `fuse-overlayfs` | 用户态 overlayfs | rootless 模式 | 性能损耗 |
| `btrfs` / `zfs` | 子卷 + 快照 | 已有 btrfs/zfs 存储池 | 内存占用高，快照多时性能衰减 |
| `devicemapper` | 块设备 thin pool | 老 CentOS 7 | 已废弃（Docker 24 起移除） |
| `vfs` | 每层完整复制 | 测试/调试 | 无 COW，磁盘爆炸 |

**为什么默认是 overlay2 而不是 aufs**：aufs 从未进入 Linux 主线（只在 Ubuntu 打过补丁），overlayfs 自 3.18 进主线、4.0 后稳定，且 page cache 可共享——多个容器读同一基础层文件时只占一份页缓存。

`ftype=1` 的作用：xfs 的目录项需要带文件类型（d_type），overlayfs 依赖它判断 whiteout，缺失时报 `overlayfs: upper fs does not support xattr`。

## 第 3 章 写时复制、whiteout 与三个必踩的坑

**COW 三步**：读文件 → 命中 lowerdir 直接读；写文件 → 把整个文件**复制**到 upperdir（不是只复制改动块），再改；删文件 → 在 upperdir 建 `whiteout` 字符设备（`.wh.<name>`），遮蔽下层同名文件。

由此产生三个真实坑：

1. **改大文件的第一笔写很贵**。容器里 `echo x >> /app/big.log`，会把整个 `big.log` 从下层复制上来（第一次）。日志、数据库文件必须挂 volume，不能留在可写层。
2. **删除不释放空间**。删镜像层里的文件只是加 whiteout，镜像体积不变；要真正瘦身必须重建镜像。
3. **inode 耗尽**。每层都是独立目录树，`df -i` 常见于 overlay2 + 小文件（node_modules、jar 依赖）场景；缓解：合并 RUN 层、`.dockerignore`、生产用 xfs + `prjquota` 限制单容器可写层大小（`--storage-opt size=10G`）。

## 第 4 章 容器网络：docker0、veth、iptables 三段式

默认 `bridge` 网络的创建过程：

1. 建网桥 `docker0`（默认 `172.17.0.1/16`），起一个"网关"角色；
2. 每启动一个容器，创建一对 veth：一头插进容器 netns 改名 `eth0`，另一头挂到 `docker0`；
3. 从 `172.17.0.0/16` 分配 IP，容器内默认路由指向 `172.17.0.1`；
4. 出方向做 SNAT（`MASQUERADE`），入方向靠 `-p` 的 DNAT 规则。

实际 iptables 链（nat 表）：

```
POSTROUTING  -s 172.17.0.0/16 ! -o docker0 -j MASQUERADE     # 容器访问外网
DOCKER       -d 172.17.0.2 -p tcp --dport 80 -j DNAT --to 172.17.0.2:80  # 端口映射
DOCKER       ! -i docker0 -o docker0 -j ACCEPT                # 已建立连接的回包
FORWARD      -o docker0 -j DOCKER                             # filter 表跳转
```

**一个常被忽略的点**：`docker0` 是二层网桥，同网桥内容器互通**不经过** iptables 的 FORWARD 规则（走 `-i docker0 -o docker0 -j ACCEPT` 或 bridge-nf-call 开关），所以"同网桥容器能通、跨主机不能通"是设计使然，不是网络故障。

## 第 5 章 五种 Network Driver 与典型拓扑

| Driver | 隔离性 | 典型用途 | 要点 |
|---|---|---|---|
| `bridge` | 单机，NAT 出网 | 默认场景 | 跨主机不通；容器 IP 重启可能变 |
| `host` | 无网络隔离 | 高性能/需真实客户端 IP | 与宿主机抢端口，`-p` 失效 |
| `none` | 只有 lo | 离线计算、自定义网络 | 常配合手工 `ip link` 注入 |
| `container:<id>` | 共享他容器 netns | Sidecar（如日志采集） | 与 k8s Pod 内多容器同构 |
| `overlay` | 跨主机 VXLAN | Swarm 集群 | 需 4789/udp + 2377/tcp；生产多用 k8s CNI 替代 |
| `macvlan` / `ipvlan` | 二层直通，独立 MAC/IP | 需要"像物理机一样"接入现有 VLAN | 交换机需允许混杂；父网卡不能与 macvlan 直接通信 |

**跨主机方案的选择逻辑**：Swarm → overlay；k8s → CNI（Calico BGP、Cilium eBPF、Flannel VXLAN）；裸 Docker 要跨主机 → 老老实实上 macvlan 或换编排系统。

## 第 6 章 端口映射到底是谁在做转发

很多人以为 `-p 8080:80` 是 `docker-proxy` 在转发。准确说法：

- **主要路径是 iptables DNAT**：外部流量到宿主 8080，nat 表 DNAT 到容器 172.17.0.2:80，回包由 conntrack 反向还原。
- **`docker-proxy`（userland proxy）默认仍开启**，作用是兜住 DNAT 覆盖不到的场景——典型是**从宿主机自身访问 `127.0.0.1:8080`** 以及 hairpin NAT 场景。
- 因此 `--userland-proxy=false` 能省一个进程，但可能让"容器访问自身映射端口"失败。
- 老内核（< 3.7）没有 hairpin NAT，才必须依赖 proxy；现代内核上它更多是兼容性开关。

这也解释了一个经典现象：`ss -lntp` 看到 `docker-proxy` 监听 8080，但真实转发不一定经过它。

## 第 7 章 面试题库（分级）

**★ 基础**

1. 镜像分层的好处是什么？
   → 共享与复用（存储 + 页缓存）、增量分发（只拉缺失层）、构建缓存（未变层直接命中）。代价是层数过多会拖慢挂载与 inode 消耗。

2. 容器里的文件写在哪？
   → 写在上层 `upperdir`（可写层），首次写触发 COW 复制；容器删除后可写层一并删除，所以数据必须落 volume。

**★★ 进阶**

3. `docker commit` 为什么在生产被禁用？
   → 产出不可复现（无法从 Dockerfile 重建）、体积膨胀（把临时文件固化）、层数失控、无法审计变更。

4. 为什么 xfs 要 `ftype=1`？
   → overlayfs 依赖目录项的 d_type 识别 whiteout 与合并语义；`ftype=0` 的 xfs 上 overlay2 直接不可用。

5. `-p 8080:80` 在容器内 `curl 127.0.0.1:8080` 会通吗？
   → 通常不通。容器 netns 里没有 8080 监听，DNAT 规则也不处理"容器自身出流量回到自身"的 hairpin 路径；需要 `host.docker.internal` 或改用 `--network host`。

**★★★ 深度**

6. overlay2 下两个容器同时写同一文件会互相影响吗？
   → 不会。每个容器有独立 upperdir，COW 各自复制一份，天然隔离；但若把宿主目录 bind mount 进去，则共享同一 inode，需自行加锁。

7. 为什么 k8s 不用 Docker 的 bridge 而用 CNI？
   → Docker bridge 是单机 NAT 模型，Pod 需要"每 Pod 一个可路由 IP、跨节点直通、与 NetworkPolicy 解耦"，CNI 提供插件化 IPAM + 路由/覆盖网络 + 策略执行点，Docker 网络模型无法满足（也无多租户策略语义）。

## 第 8 章 速查表

```bash
docker info | grep -i storage          # 当前 storage driver
docker system df -v                     # 镜像/容器/卷 空间明细
docker image history --no-trunc <img>   # 看每层命令与大小
nsenter -t <pid> -n ss -lntp            # 进容器 netns 看端口
iptables -t nat -L DOCKER -n -v        # 看端口映射规则
ip -d link show docker0                 # 网桥状态
docker network inspect bridge           # 网段/网关/已连容器
```

| 现象 | 常见根因 |
|---|---|
| 磁盘满但 `du` 不大 | 已删除容器仍被进程持有 fd；`lsof +L1` 查 deleted 文件 |
| 容器内 DNS 解析失败 | 宿主 `/etc/resolv.conf` 被覆盖；或 `dns` 配置与 systemd-resolved 冲突 |
| 跨主机容器不通 | bridge 网络本身不跨主机；需 overlay/CNI |
| 拉镜像极慢 | 未配镜像加速；或 layer 未命中（Dockerfile 顺序导致缓存失效） |

> 本文与 `Docker.md`（架构与命令速查）、`容器框架设计与Kubernetes底层原理详解.md`（隔离原理）构成 Docker 三件套，口径以本文的存储/网络描述为准。