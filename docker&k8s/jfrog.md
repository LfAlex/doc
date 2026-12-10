# JFrog Artifactory 制品仓库：仓库模型 · 权限 · 清理 · 与 CI 集成

> 定位：把"制品仓库"从"一个存 jar 的服务器"讲到"供应链的一等公民"——为什么它决定构建可复现性、为什么它的权限模型和 Git 完全不同。
> 与 `tools/Jenkins.md`、`SonarQube.md` 同属工程效率域；权限设计可对照 `freamwork/注册中心` 的鉴权思路。

## 目录

- 第 1 章 制品仓库要解决的四个问题
- 第 2 章 三层仓库模型：local / remote / virtual
- 第 3 章 存储与去重：checksum 是主键
- 第 4 章 各包管理器的接入（Maven / npm / Docker / Helm / PyPI）
- 第 5 章 权限模型：target + 用户组 + 四类动作 + 通配表达式
- 第 6 章 元数据、AQL 与保留策略
- 第 7 章 CI/CD 集成范式
- 第 8 章 高可用、灾备与迁移
- 第 9 章 与 Nexus 的取舍
- 第 10 章 面试题库（分级）
- 第 11 章 速查表

## 第 1 章 制品仓库要解决的四个问题

1. **依赖不可达**：公网 Maven Central / npm 抖动或限速，构建直接失败。
2. **不可复现**：同一个 `1.2.3` 版本被上游覆盖（snapshot、`latest` tag），今天的构建和三个月前不是同一份代码。
3. **合规与审计**：谁在什么时候部署了哪个包、有没有高危 CVE、许可证是否允许商用。
4. **内网隔离**：金融/政企环境无法直连公网，必须"代理 + 缓存 + 白名单"。

Artifactory 的定位是这四件事的统一入口——**所有构建工具的依赖都指向它，而不是直接指向公网**。

## 第 2 章 三层仓库模型

| 类型 | 行为 | 典型例子 |
|---|---|---|
| **Local** | 自己产出的制品，可读写 | `libs-release-local`、`docker-local` |
| **Remote** | 上游仓库的代理 + 缓存，只读（首次拉取时回源并缓存） | `maven-central`、`npmjs-remote` |
| **Virtual** | 多个 local/remote 的聚合视图，一个 URL 访问全部 | `libs-virtual`（= libs-release-local + maven-central） |

关键设计：**业务只暴露 virtual 仓库地址**。这样"新增一个上游源"不影响任何项目的 `settings.xml`，只改 virtual 的聚合成员。

`remote` 的两个重要参数：**Offline（离线模式）** 用于上游不可达时只读本地缓存；**Hard Fail / Soft Fail** 决定下载 404 时是否直接失败（默认软失败，会继续尝试其它源）。

## 第 3 章 存储与去重：checksum 是主键

Artifactory 的 filestore 以 **SHA-256（校验和）为唯一标识**存储二进制：

```
<data-dir>/sha256/ab/cd/abcd....    # 实际文件
```

三个直接推论：

1. **同一份二进制上传 N 次只占一份空间**（跨仓库、跨路径都去重），数据库里只多几条"路径 → checksum"的映射。
2. **同 checksum 不同内容 = 不可能**；反过来说，**上传同名不同内容的包会被拒绝**（除非开 `allow-overwrite`），这是防止"上游偷偷换包"的天然防线。
3. **备份要连 filestore 和 DB 一起做**，只备 DB 会得到一堆指向不存在文件的记录。

## 第 4 章 各包管理器的接入

**Maven**（`settings.xml`）：

```xml
<mirror>
  <id>artifactory</id>
  <mirrorOf>*</mirrorOf>                     <!-- 全部请求走 virtual -->
  <url>https://art.example.com/artifactory/libs-virtual</url>
</mirror>
```

发布走 `distributionManagement` 指向 `libs-release-local`；snapshot 单独用 `libs-snapshot-local`（策略不同：允许覆盖、保留期短）。

**npm**：`.npmrc` 里 `registry=https://art.example.com/artifactory/api/npm/npm-virtual/`，认证用 `_authToken`。作用域包可分流：`@corp:registry=.../api/npm/npm-local/`。

**Docker**：仓库路径是 `仓库名/镜像名`，即 `docker push art.example.com/docker-local/app:1.0`。必须先在 Artifactory 建 `docker` 类型仓库；k8s 拉取用 imagePullSecret。Docker V2 的 manifest 与 layer 分开存储，`docker-local` 里能直接看到 layer 层。

**Helm**：`helm repo add` 指向 `.../api/helm/charts-local`（或 OCI：`oci://art.example.com/helm-local`）。

**PyPI**：`pip config set global.index-url .../api/pypi/pypi-virtual/simple`。

共同点：**认证统一走同一个 token（用户 profile 里的 API Key 或 access token）**，不是每个包管理器一套账号。

## 第 5 章 权限模型：target + 用户组 + 四类动作 + 通配表达式

一条权限规则由四元组决定：

```
<权限目标(仓库或路径)> + <用户/组> + <动作> + <include/exclude 通配>
```

**动作分四档**（不可跨越）：`Read` ⊂ `Annotate` ⊂ `Deploy` ⊂ `Delete` ⊂ `Manage`。
常见误配：给 CI 机器人 `Delete` 权限，导致误删线上制品——正确做法是 CI 只给 `Deploy`，删除交给保留策略自动做。

**通配表达式**支持 `**`（任意层级）与 `*`（单层）：`com/corp/**` 表示整个子树；`com/corp/*/release/**` 表示特定分组。exclude 优先于 include。

**匿名访问**默认关闭，但很多团队为了"内网免登录"打开——等于把制品库变成公开可读，务必确认合规要求。

一个可落地的权限矩阵：

| 角色 | 目标 | 动作 |
|---|---|---|
| 开发者 | `*-virtual`（读） | Read |
| CI 机器人 | `*-local` 的 `com/corp/**` | Deploy |
| 发布经理 | `*-release-local` | Deploy + Delete |
| 审计 | 全库 | Read + Annotate |

## 第 6 章 元数据、AQL 与保留策略

**Properties**：给任意文件挂键值对（`build.name`、`build.number`、`vcs.revision`），是"制品 ↔ 构建"的可追溯链路。Jenkins 的 Artifactory 插件会自动写入。

**AQL（Artifactory Query Language）**：以类 SQL 语法检索，是自动化清理和审计的核心能力：

```
items.find(
  {"repo":"libs-release-local","type":"file"}
).include("name","created","stat.downloads")
 .sort({"$desc":["created"]})
```

**保留策略**（需 Pro 及以上）：按"最多保留 N 个 / 最多保留 N 天 / 排除最近 N 个版本"组合，配合 AQL 做定时清理。开源版只能靠脚本 + REST 删除。

**注意**：清理策略一定要先 `dry-run`（列出待删清单），并且**永远不要删 `*-local` 里被生产引用的版本**——先看 `stat.downloads` 与依赖分析结果。

## 第 7 章 CI/CD 集成范式

标准流水线（与 `tools/Jenkins.md` 对应）：

1. **构建**：拉依赖（走 virtual）→ 编译 → 单测。
2. **发布制品**：`mvn deploy` / `docker push`，同时写入 `build.name`+`build.number` 属性。
3. **打构建信息（Build Info）**：把依赖清单（含传递依赖）一并上报，Artifactory 生成 `build-info.json`。
4. **Xray 扫描**：对 Build Info 做漏洞与许可证扫描，高危阻断。
5. **晋级（Promote）**：`libs-staging-local` → `libs-release-local`，用 **copy + 属性标记**而不是重新构建——保证"测过的就是发布的"。
6. **部署**：k8s 拉取固定 digest。

**晋级而不是重建**是这条流水线的灵魂：同一 checksum 从 staging 复制到 release，可证明"制品未变"。

## 第 8 章 高可用、灾备与迁移

- **HA**：多节点共享 DB（PostgreSQL 推荐）+ 共享 filestore（NFS 或 S3 兼容对象存储）+ 前置 LB。节点无状态，session 走 DB。
- **灾备**：`Replication`（推/拉模式，跨站点异步）或 `Export/Import`（全量）；**必须验证 filestore 与 DB 的一致性**。
- **迁移到新实例**：`Export System`（含元数据）→ `Import System`，或用 `JFrog CLI` 的 `rt transfer-files`。迁移前先算清 filestore 体积，二进制搬运占 90% 时间。
- **不要**用 `rsync` 直接同步 live 目录（DB 与文件会不一致）。

## 第 9 章 与 Nexus 的取舍

| 维度 | Artifactory | Nexus Repository |
|---|---|---|
| 包类型覆盖 | 更全（含 Helm OCI、Conda、Conan、Terraform 等） | 主流类型齐全，小众类型滞后 |
| 高可用 | Pro 起原生 HA | 需 Pro 版，配置更重 |
| 查询能力 | AQL（强） | REST + 组件搜索（较弱） |
| 元数据/属性 | 一等公民 | 有限 |
| 免费版 | 功能受限（无 HA、无保留策略） | 免费版更实用 |
| 生态 | 与 Xray、Distribution 形成供应链套件 | 与 Sonatype IQ 配套 |

选型判断：**只要涉及多包类型 + 供应链安全 + 大规模，选 Artifactory；小团队纯 Maven/npm 代理，Nexus 更省事**。

## 第 10 章 面试题库（分级）

**★ 基础**

1. local / remote / virtual 的区别？
   → local 是自己产出的可写仓库；remote 是上游代理缓存（只读，首次回源）；virtual 是聚合视图，让业务只用一个 URL 就能同时访问内部制品与公网依赖。

2. 为什么业务方不应该直接配公网仓库？
   → 不可复现（上游可覆盖）、不可审计（不知道拉了什么）、不可用（网络抖动直接阻断构建）、不合规（无法做漏洞与许可证拦截）。

**★★ 进阶**

3. Artifactory 怎么做到同一份 jar 存多次只占一份空间？
   → filestore 以 SHA-256 为路径索引存储二进制，DB 里存"逻辑路径 → checksum"映射，多路径共享同一物理文件。

4. 怎么保证"测试环境和生产环境跑的是同一个包"？
   → 制品只构建一次，通过 copy/promote 在仓库间晋级，配合 Build Info 记录 checksum；部署时用 digest 而非 tag。

5. remote 仓库被上游删包了怎么办？
   → 本地缓存仍在（remote 是"拉过就留"），构建不会立刻失败；但**清理缓存前必须确认没有项目依赖该版本**，否则会变成"昨天能编，今天不能编"。

**★★★ 深度**

6. 如何设计一套"既能自动清理、又不会误删线上依赖"的策略？
   → 三层防护：① 用 AQL 按 `stat.downloads=0 && created < 180d` 圈定候选；② 先在 staging 仓库启用策略跑一个周期，观察告警；③ 生产仓库只删带 `retention=candidate` 属性的制品，且保留"每个 artifact 最近 N 个版本"。任何策略上线前先 dry-run 出清单评审。

7. Artifactory 的 DB 和 filestore 不一致会怎样？如何发现？
   → 表现为"文件存在但下载 404"或"DB 有记录但物理文件缺失"。发现手段：`Integrity Check`（Pro 功能）比对 checksum；或抽样 `curl -I` 校验 Content-Length。修复只能从备份恢复，不能手工补文件（checksum 必须匹配）。

## 第 11 章 速查表

```bash
# JFrog CLI 常用
jf config add myart --artifactory-url=https://art.example.com/artifactory --user=ci --password=***
jf rt upload "target/*.jar" libs-release-local/com/corp/app/1.0.0/
jf rt download libs-virtual/com/corp/app/1.0.0/app-1.0.0.jar
jf rt build-publish my-build 42          # 上报 build info
jf rt build-scan my-build 42             # 触发 Xray 扫描
jf rt copy libs-staging-local/x libs-release-local/x --props=stage=release
```

| 现象 | 根因 |
|---|---|
| `401 Unauthorized` 但密码正确 | 用了加密密码而非 API Key / access token；或该用户无目标仓库 Read |
| Maven 拉不到 snapshot | `mirrorOf` 未包含 snapshot 仓库，或 snapshot 仓库策略禁用了快照 |
| docker push 报 `blob unknown` | 仓库不是 docker 类型，或 `docker-local` 的 `maxUniqueTags` 触顶 |
| 磁盘增长异常 | 每夜构建都发 snapshot 且无清理策略；先看 `storage` 报表定位仓库 |

> 与 `tools/Jenkins.md` 的"插件安装"章节配合：Artifactory 插件需在 Jenkins 全局配置里填 URL + 凭据 ID，否则 Build Info 不会关联。