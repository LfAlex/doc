# Docker 速查与体系索引

> 定位：Docker 三件套的入口页。远景架构图 + 核心对象 + 命令速查 + 三条深入路线。
> 本文只做"地图与速查"，原理请按第 5 章的路线进对应正文，避免同一事实两处口径。

## 一、架构总览

![](docker-architecture.png)

图中四个角色，一句话说清各自职责：

| 组件 | 职责 | 进程/形态 |
|---|---|---|
| **docker CLI** | 解析命令，通过 REST 调 daemon | 客户端进程，可远程连 `-H tcp://…` |
| **dockerd** | 镜像、容器、网络、卷的生命周期管理 | 常驻守护进程 |
| **containerd** | 容器运行时管理（镜像拉取、快照、任务） | 由 dockerd 拉起，dockerd 重启不影响容器运行 |
| **runc** | 真正调用 `clone()`/`unshare()` 创建 namespace + cgroup 并 `exec` 用户进程 | 一次性进程，创建完即退出 |

**为什么容器在 dockerd 重启后还在跑**：容器进程的父进程是 containerd 的 shim（`containerd-shim-runc-v2`），不是 dockerd。dockerd 只是控制面，挂了不影响数据面。这一点是面试常问的"dockerd 挂了容器会死吗"的标准答案。

## 二、核心对象

| 对象 | 本质 | 关键命令 |
|---|---|---|
| **Image** | 只读层栈 + 配置（entrypoint/cmd/env） | `docker pull/build/tag/push/save/load` |
| **Container** | Image + 可写层 + namespace/cgroup | `docker run/start/stop/exec/logs/rm` |
| **Volume** | 由 Docker 管理的宿主机目录（`/var/lib/docker/volumes`） | `docker volume create/ls/rm` |
| **Bind mount** | 直接映射宿主机任意路径 | `-v /host:/ctr` |
| **Network** | 独立的 netns + 虚拟网卡 + 转发规则 | `docker network create/inspect` |

三条容易混淆的边界：

1. `docker save` 保留分层（可 `load` 回镜像）；`docker export` 只导出容器文件系统（丢历史层、丢元数据）。**跨机器搬镜像用 save，做 rootfs 用 export**。
2. `-v` 在宿主路径不存在时会**自动创建目录**；`--mount` 不会，会直接报错。生产建议用 `--mount`（行为明确）。
3. `docker run --rm` 只删容器不删 volume（除非 `-v` 匿名卷配合 `--rm`，行为随版本有差异，别依赖）。

## 三、常用命令速查

```bash
# 运行
docker run -d --name app -p 8080:80 --restart=unless-stopped \
  -e TZ=Asia/Shanghai -v appdata:/data --memory=512m --cpus=1.5 myimg:1.0

# 观察
docker ps -a --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
docker stats --no-stream
docker logs -f --tail 200 app
docker inspect app | jq '.[0].State'
docker exec -it app sh
docker top app                       # 看容器内真实进程（宿主 PID）

# 镜像
docker build -t myimg:1.0 .          # BuildKit 默认
docker build --build-arg VERSION=1.0 --target runtime -t myimg:1.0 .
docker image prune -a                # 清理未使用镜像（危险，确认后再跑）

# 排查
docker system df -v                  # 空间分布
docker diff app                      # 容器可写层改了哪些文件
docker cp app:/var/log/app.log ./
```

**`--restart` 四档**：`no`（默认）、`on-failure[:max]`、`always`、`unless-stopped`。生产用 `unless-stopped`：机器重启后自动拉起，但人工 `stop` 后不会自己回来。

## 四、Dockerfile 关键实践

```dockerfile
# 1) 多阶段：编译环境不进最终镜像
FROM maven:3.9-eclipse-temurin-17 AS build
WORKDIR /src
COPY pom.xml .
RUN mvn -B dependency:go-offline        # 先只拷 pom，利用层缓存
COPY src ./src
RUN mvn -B package -DskipTests

# 2) 运行时最小化
FROM eclipse-temurin:17-jre-alpine
RUN addgroup -S app && adduser -S app -G app
WORKDIR /app
COPY --from=build /src/target/app.jar app.jar
USER app                                  # 非 root 运行
EXPOSE 8080
ENTRYPOINT ["java","-XX:MaxRAMPercentage=75","-jar","app.jar"]
```

四条判据（比"最佳实践清单"更有用）：

- **层缓存失效规则**：`COPY`/`ADD` 的输入内容变了才失效（按 checksum，不按 mtime）；所以"先拷依赖描述文件、再拷源码"能把依赖安装层固定住。
- **`ADD` vs `COPY`**：`ADD` 会自动解压 tar、支持 URL，副作用多；**一律用 COPY**。
- **`ENTRYPOINT` + `CMD`**：ENTRYPOINT 是程序，CMD 是默认参数，`docker run img xxx` 会替换 CMD 而不是 ENTRYPOINT。
- **镜像大小不是越小越好**：alpine 的 musl libc 会让某些 JNI/glibc 依赖炸掉；基础镜像选型优先看"兼容性"，其次看体积。

## 五、三条深入路线

1. **隔离原理**：namespace（8 种）、cgroup v1/v2、capabilities、seccomp → `容器框架设计与Kubernetes底层原理详解.md` 第 1 章，含"手工用 nsenter + unshare 造一个容器"的完整命令。
2. **存储与网络**：镜像分层落盘、overlay2 目录结构、COW/whiteout、docker0/veth/iptables、五种 network driver → `docker scheme.md`。
3. **编排与发布**：Pod/Deployment/Service/Ingress、调度、PV/PVC、RBAC → 同书第 3–8 章；包管理与发布策略 → `helm.md`、`spinnaker.md`。

## 六、常见误区

| 说法 | 纠正 |
|---|---|
| "容器是轻量级虚拟机" | 容器是**进程**，共享宿主内核；没有内核就意味着不能跑异构内核（Linux 上跑 Windows 容器需 Hyper-V 隔离） |
| "dockerd 挂了容器就停" | 不会，父进程是 containerd-shim |
| "`-p` 靠 docker-proxy 转发" | 主路径是 iptables DNAT，userland proxy 只兜本机访问等边缘场景（见 `docker scheme.md` 第 6 章） |
| "容器里 `ps` 只看到自己" | 默认 PID namespace 隔离；`--pid=host` 可看全部，这也是排查与逃逸风险点 |
| "镜像删了空间就回来了" | 若仍有容器/子镜像引用该层，层不会释放；`docker system df -v` 看真实占用 |