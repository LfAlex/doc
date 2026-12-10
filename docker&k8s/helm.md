# Helm 深度笔记：Chart · 模板引擎 · Release 管理 · 生产实践

> 定位：k8s 的包管理器。本文补齐"会用 `helm install` 但说不清 `upgrade` 为什么安全、`values` 到底谁的优先级高"的认知缺口。
> 前置：`容器框架设计与Kubernetes底层原理详解.md` 第 3–8 章（对象模型、Deployment、Service、PV）。

## 目录

- 第 1 章 Helm 解决的是什么问题
- 第 2 章 三个核心概念：Chart / Release / Revision
- 第 3 章 Chart 目录结构与 Chart.yaml
- 第 4 章 模板引擎：Go template + Sprig 的真实规则
- 第 5 章 values 的五层优先级（面试必考）
- 第 6 章 Release 存在哪里：Secret 与 3-way merge
- 第 7 章 Hooks、测试与依赖管理
- 第 8 章 生产实践清单
- 第 9 章 面试题库（分级）
- 第 10 章 速查表

## 第 1 章 Helm 解决的是什么问题

裸 yaml 部署有四个绕不开的痛点：**同一套清单多环境参数不同**、**多个资源要作为一个整体交付**、**升级要能回滚**、**依赖关系要能表达**。

Helm 的对应答案依次是：模板 + values、Chart（一个可安装单元）、Release + Revision 历史、`dependencies` / `Chart.lock`。

一句话：**Helm = k8s 的"参数化清单 + 包版本管理 + 发布记录"**。

## 第 2 章 三个核心概念

| 概念 | 定义 | 关键性质 |
|---|---|---|
| **Chart** | 模板 + 默认值 + 元数据的目录（或 tgz 包） | 可版本化、可推到 OCI 仓库（`helm push` 到 registry） |
| **Release** | Chart 的一次安装实例，`namespace + name` 唯一 | 同一 Chart 可装多次，互相独立 |
| **Revision** | Release 的每个版本快照（1,2,3…） | `rollback` 就是切到某个 revision 的渲染结果 |

注意：**Release 是命名空间级的**。同名 Chart 在 `dev` 和 `prod` 两个 ns 里可以各装一个 `myapp`。

## 第 3 章 Chart 目录结构与 Chart.yaml

```
mychart/
├── Chart.yaml            # 元数据：name/version/appVersion/type/dependencies
├── Chart.lock            # 依赖锁定（含 digest），类似 package-lock.json
├── values.yaml           # 默认值
├── values.schema.json    # 可选：JSON Schema 校验 values（强烈建议加）
├── .helmignore
├── charts/               # 依赖子 chart（helm dependency update 后产生）
├── crds/                 # CRD，安装时先应用、不参与模板渲染、不随 uninstall 删除
└── templates/
    ├── _helpers.tpl      # 命名模板（define），不产出资源
    ├── NOTES.txt         # 安装后打印的提示（可模板化）
    ├── deployment.yaml
    ├── service.yaml
    └── tests/test-connection.yaml
```

`Chart.yaml` 关键字段：

```yaml
apiVersion: v2          # Helm 3 必须是 v2；v1 是 Helm 2 遗留
name: mychart
version: 0.3.1          # Chart 版本（打包/仓库维度）
appVersion: "2.4.0"     # 业务版本（镜像 tag 维度），两者不要混用
type: application       # application | library（library 不渲染资源，只提供模板）
dependencies:
  - name: redis
    version: "17.11.x"  # 支持语义化范围
    repository: https://charts.bitnami.com/bitnami
    condition: redis.enabled      # 由 values 开关控制
    alias: cache                  # 同一 chart 装多次必须用 alias
```

`crds/` 的行为常被误解：**只在 install 时安装，upgrade 时不会更新，uninstall 时不会删除**。生产上升级 CRD 要单独 `kubectl apply`。

## 第 4 章 模板引擎：Go template + Sprig

内置对象只有几个，但覆盖 90% 场景：

| 对象 | 内容 |
|---|---|
| `.Values` | 合并后的 values |
| `.Release` | `Name` `Namespace` `Revision` `IsInstall` `IsUpgrade` `Service` |
| `.Chart` | Chart.yaml 内容（`Name` `Version` `AppVersion`） |
| `.Capabilities` | `KubeVersion`、`APIVersions.Has "apps/v1"` |
| `.Files` | 读 chart 内非模板文件（`Get` / `Glob` / `AsConfig`） |
| `.Template` | 当前模板的 `Name` / `BasePath` |

四个必须掌握的写法：

1. **命名模板**：`{{- define "mychart.fullname" -}} ... {{- end }}`，用 `{{ include "mychart.fullname" . }}` 调用。
   `include` 与 `template` 的区别：`include` 返回字符串，可以继续管道处理（`| trunc 63 | trimSuffix "-"`），`template` 直接输出、不可管道。**永远用 include**。
2. **缩进与空白**：`{{-` 吃掉左侧空白、`-}}` 吃掉右侧。yaml 渲染错位 90% 是空白控制没写对。
3. **默认值**：`{{ .Values.replicaCount | default 2 }}`；嵌套值用 `dig`：`{{ dig "resources" "limits" "cpu" "500m" .Values }}`。
4. **必填校验**：`{{ required "必须设置 image.tag" .Values.image.tag }}`，配合 `values.schema.json` 做类型与枚举校验。

常用 Sprig 函数（记这 8 个够用）：`default` `quote` `toYaml` `nindent` `trunc` `trimSuffix` `b64enc` `sha256sum`。

`tpl` 用于"值本身含模板"的场景（如把 configmap 内容做成可模板化字符串）：`{{ tpl .Values.config . }}`。

## 第 5 章 values 的五层优先级

从低到高（后者覆盖前者）：

1. Chart 的 `values.yaml`
2. 父 Chart 传给子 Chart 的 `values`（在父 values 里按子 chart 名/alias 嵌套）
3. `helm install -f a.yaml -f b.yaml`（**多个 -f 时后面的覆盖前面的，是递归合并**）
4. `--set` / `--set-string` / `--set-file`
5. 全局值 `.Values.global`（对所有子 chart 可见，优先级贯穿各层）

三个高频坑：

- **`-f` 覆盖是按 key 递归合并，但 list 是整体替换**。数组里只改一个元素，必须给完整数组。
- **`--set` 的逗号会被当分隔符**，值里含 `,` 要用 `--set-string` 并转义 `\,`。
- **null 能删 key**：`--set redis.enabled=null` 会把该 key 从合并结果里移除，而不是设为空值。

调试三件套：`helm template`（本地渲染）、`helm lint`、`helm install --dry-run --debug`。`helm get values <release> --all` 能看到最终生效值。

## 第 6 章 Release 存在哪里：Secret 与 3-way merge

Helm 3 去掉了 Tiller（安全与多租户问题的根源），Release 记录直接存 k8s 对象：

- 默认 `HELM_DRIVER=secret`：`sh.helm.release.v1.<release>.v<revision>`，放在 release 所在 ns。
- 可选 `configmap`（Helm 2 兼容）、`memory`（`helm template` 用，不落盘）、`sql`。
- 每条记录内含 base64 再 gzip 的 release 对象，**超过 1MB 会失败**（k8s Secret 上限），大 chart 需注意。

**`helm upgrade` 为什么不会把手工改动冲掉？** 因为它是 **3-way strategic merge patch**：比较"旧 Chart 渲染结果"、"新 Chart 渲染结果"、"集群当前实际状态"三者，只把"新旧模板的差异"合入"集群现状"。所以：

- 你手工 `kubectl edit` 加的字段，只要新模板没写，通常**保留**；
- 但模板里写了 `replicas: 2`，你手工改成 5，下次 upgrade 会**被改回 2**（因为模板声明了该字段）。

真正危险的是 `--force`（先删后建，会丢手工改动并造成中断）和 `--recreate-pods`（全量重启）。

## 第 7 章 Hooks、测试与依赖管理

**Hooks** 通过注解声明，按权重排序执行：

```yaml
metadata:
  annotations:
    "helm.sh/hook": pre-install,pre-upgrade
    "helm.sh/hook-weight": "-5"          # 同阶段内排序，小的先执行
    "helm.sh/hook-delete-policy": before-hook-creation,hook-succeeded
```

九种 hook：`pre-install` `post-install` `pre-delete` `post-delete` `pre-upgrade` `post-upgrade` `pre-rollback` `post-rollback` `test`。

典型用途：pre-upgrade 跑 DB 迁移 Job；post-install 起 smoke test Pod（`helm test <release>` 触发）。

**依赖管理**：`helm dependency update`（拉取并生成 Chart.lock）、`helm dependency build`（严格按 lock 拉取，CI 用这个）、`helm dependency list`。

## 第 8 章 生产实践清单

1. **一定要写 `values.schema.json`**，把"必填、类型、枚举"交给 Helm 校验，而不是等 k8s 报错。
2. **镜像 tag 不要用 `latest`**，用 `appVersion` 或 digest；`imagePullPolicy: IfNotPresent` 配合固定 tag。
3. **`--atomic` + `--wait --timeout 10m`**：失败自动回滚，避免半成品 Release。
4. **`--history-max 10`**：默认保留 10 条 revision，Secret 会堆积，长生命周期服务建议显式设置。
5. **chart 用 OCI 仓库**（`oci://registry/repo/chart`），与镜像同源鉴权，少维护一套 chartmuseum。
6. **别用 Helm 管 CRD 升级**（见第 3 章），CRD 走独立流水线。
7. **values 分环境用目录而非分支**：`values/dev.yaml`、`values/prod.yaml`，公共部分抽 `values/common.yaml`，用多个 `-f` 叠加。

## 第 9 章 面试题库（分级）

**★ 基础**

1. Helm 3 和 Helm 2 的最大区别？
   → 移除 Tiller。Helm 2 的 Tiller 是集群内的高权限服务端，所有 release 由它渲染与提交，存在"谁能连 Tiller 谁就是 cluster-admin"的问题；Helm 3 改为客户端直连 apiserver + 用 Secret 存 release，权限收敛到执行者自身的 kubeconfig。

2. `helm rollback` 做了什么？
   → 取出目标 revision 的渲染清单，作为一次**新的 upgrade**（生成新 revision，而不是删除中间 revision），再走 3-way merge 应用。所以回滚不是"时间倒流"，历史是线性的。

**★★ 进阶**

3. `helm upgrade` 会覆盖我用 kubectl 手工改的配置吗？
   → 取决于字段是否被模板声明。3-way merge 只合入"模板差异"，未被模板管理的字段保留；被模板声明的字段会被拉回模板值。HPA 管理的 `replicas` 是典型冲突点（模板写死会与 HPA 打架）。

4. 多个 `-f` 文件里同一个数组怎么合并？
   → 整体替换，不按索引合并。要"追加"只能靠模板里的 `concat`/`append` 逻辑，或把数组拆成 map。

5. Release Secret 超过 1MB 怎么办？
   → 拆 chart（把大 ConfigMap 外置）、改用 `HELM_DRIVER=sql`（需自建库，已较少用）、或把大文件放到对象存储由 initContainer 拉取。

**★★★ 深度**

6. 如何保证 `helm upgrade` 失败后集群回到干净状态？
   → `--atomic`（失败自动 rollback）+ `--wait`（等资源 Ready 才判成功）+ hook 的 `before-hook-creation` 清理策略。注意 `--atomic` 的回滚本身也可能失败（如 CRD 不兼容），所以 DB 迁移类 hook 要设计成"向前兼容 + 可重入"。

7. 为什么 `helm template` 的结果和集群里跑的不一致？
   → `.Capabilities` 依赖目标集群版本（`helm template --kube-version` 才能对齐）；`.Files` 受 `.helmignore` 影响；`lookup` 函数在 template 模式下返回空。CI 里做 diff 要显式传 kube-version。

## 第 10 章 速查表

```bash
helm create mychart                       # 生成脚手架
helm lint ./mychart --values prod.yaml    # 静态检查
helm template myrel ./mychart -f p.yaml   # 本地渲染（不上集群）
helm install myrel ./mychart -n app --create-namespace --atomic --wait
helm upgrade --install myrel ./mychart -n app -f p.yaml --history-max 10
helm list -A                              # 所有 release
helm history myrel -n app                 # revision 历史
helm rollback myrel 3 -n app              # 回滚到 revision 3
helm get values myrel -n app --all        # 最终生效 values
helm get manifest myrel -n app            # 实际提交的清单
helm diff upgrade myrel ./mychart -f p.yaml   # 需 helm-diff 插件
```

| 报错 | 根因 |
|---|---|
| `rendered manifests contain a resource that already exists` | 资源已存在且无 Helm 元数据；`--take-ownership`（Helm 3.17+）或删后重装 |
| `UPGRADE FAILED: another operation is in progress` | 上次 release 处于 `pending-*`，`helm rollback` 或删 Secret 解锁 |
| `Error: chart requires kubeVersion` | `.Capabilities.KubeVersion` 与目标集群不符 |
| yaml 渲染缩进错 | `nindent`/`indent` 误用，或 `-}}` 吃掉了换行 |

> 与 `interview/系统设计篇` 的"发布体系"一节配合看：Helm 解决"打包与版本"，灰度/回滚策略属于发布流水线层（见 `spinnaker.md` 与 Argo Rollouts）。