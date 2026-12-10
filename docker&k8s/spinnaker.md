# Spinnaker 持续交付平台：微服务架构 · 部署策略 · 与 Argo 的取舍

> 定位：Netflix 开源的持续交付（CD）平台。本文讲清三件事：它由哪些微服务组成、一次"金丝雀发布"在内部怎么走、以及 2026 年还该不该选它。
> 前置：`docker&k8s/容器框架设计与Kubernetes底层原理详解.md`（Deployment/Service 语义）、`helm.md`（制品与模板）。

## 目录

- 第 1 章 CD 与 CI 的边界：Spinnaker 到底管什么
- 第 2 章 十一个微服务与数据流
- 第 3 章 核心对象模型：Application / Cluster / Server Group / Instance
- 第 4 章 Pipeline：Stage、Trigger、Artifact
- 第 5 章 五种部署策略的实现差异
- 第 6 章 金丝雀分析：Kayenta 的统计判定
- 第 7 章 部署与运维实践
- 第 8 章 现状与竞品：Argo CD / Argo Rollouts / Flux
- 第 9 章 面试题库（分级）
- 第 10 章 速查表

## 第 1 章 CD 与 CI 的边界

- **CI**：代码 → 编译 → 测试 → 制品（Jenkins、GitHub Actions）。产出是"可部署的镜像/包"。
- **CD**：制品 → 环境 → 灰度 → 验证 → 全量/回滚（Spinnaker、Argo CD）。产出是"线上状态"。

Spinnaker 站在 CD 侧，它的独特价值不在"能部署"，而在 **部署策略的可编排 + 自动判定（Kayenta）+ 多云一致**。这三件事在 2015–2020 年是稀缺能力，也是它当年被 Netflix、Google、微软采用的原因。

## 第 2 章 十一个微服务与数据流

| 服务 | 职责 | 存储 |
|---|---|---|
| **Deck** | 前端 UI（React） | 无状态 |
| **Gate** | API 网关，所有外部请求入口，做认证（OAuth2/SAML/LDAP） | 无状态 |
| **Orca** | 编排引擎，执行 Pipeline 的 Stage 状态机 | Redis（队列 + 执行状态） |
| **Clouddriver** | 云资源抽象层：部署/查询/销毁，缓存所有资源 | Redis（缓存）+ 各云 API |
| **Front50** | 应用与 Pipeline 定义的持久化 | S3/GCS/MySQL |
| **Echo** | 事件总线：接收 webhook/CI 事件，触发 Pipeline，发通知 | 内存 + 可选队列 |
| **Igor** | CI 集成（Jenkins/Travis/CodeBuild），把构建事件转成 artifact | 无状态 |
| **Rosco** | 镜像烘焙（用 Packer 把基础镜像 + 配置打成 AMI/镜像） | 无状态 |
| **Fiat** | 授权服务，把用户组映射成 Spinnaker 权限 | 无状态 |
| **Kayenta** | 金丝雀自动分析，对接 Prometheus/Datadog/Stackdriver | 对象存储（指标快照） |
| **Halyard** | 配置管理 CLI（已进入维护状态，新版本转向 Operator） | 本地文件 |

一次"提交代码 → 上线"的链路：

```
Git push → Jenkins 构建镜像 → Igor 感知 → Echo 收到事件
   → 触发 Orca Pipeline
   → Clouddriver 创建新 Server Group（Replica Set）
   → 按策略扩流量（Service selector 切换 / 副本比例）
   → Kayenta 拉两组的指标做统计判定
   → 通过 → 全量；不通过 → 自动回滚（销毁新组）
```

**理解这条链的关键**：Spinnaker 的"策略"不是配置项，而是 **Pipeline 里的 Stage 序列**。所以"能不能做渐进式发布"取决于你怎么编排，而不是打开某个开关。

## 第 3 章 核心对象模型

| 对象 | 含义 | 与 k8s 的对应 |
|---|---|---|
| **Application** | 一组相关服务的集合（含所有 Pipeline 与集群） | 相当于"业务域"，无直接对应 |
| **Cluster** | 同一应用在同一账号/区域下的 Server Group 集合 | 一组同 label 的 Deployment |
| **Server Group** | 一次部署产生的不可变副本集 | ReplicaSet（带版本标签） |
| **Instance** | 单个 Pod/VM | Pod |

**Server Group 不可变**是整套设计的基石：每次部署新建一个组，而不是原地改。带来的好处是回滚 = 切回旧组（秒级），坏处是资源双倍占用（灰度期间）。

## 第 4 章 Pipeline：Stage、Trigger、Artifact

- **Trigger**：`cron`、`jenkins`（job 完成）、`docker`（镜像推送）、`webhook`、`pipeline`（上游流水线）。
- **Stage**：`Deploy`、`Bake`（Rosco）、`Manual Judgment`（人工卡点）、`Canary Analysis`（Kayenta）、`Wait`、`Webhook`、`Run Job`（k8s Job）、`Scale`、`Destroy`。
- **Artifact**：镜像、S3 对象、Helm chart、GCS 文件。Artifact 是"跨 Stage 传递的数据"，也是"可追溯性"的载体——每个部署都能回答"用的是哪个 commit 的镜像"。

**约束表达式（Constraint）** 是最容易被忽略的能力：可以给 Stage 加"仅在 `us-east-1` 部署"或"仅当分支为 `release/*` 时执行"的门禁，避免为多环境复制多份 Pipeline。

## 第 5 章 五种部署策略的实现差异

| 策略 | 行为 | 风险 | 适用 |
|---|---|---|---|
| **Highlander** | 新组起来后**销毁所有旧组** | 全量切换，回滚窗口短 | 开发/测试环境 |
| **Red/Black（蓝绿）** | 新组起来 → 禁旧组 → 观察 → 销毁旧组 | 资源双倍；切流量是瞬时 | 有状态兼容、需快速回滚 |
| **Rolling Red/Black** | 按比例逐批把旧组缩容、新组扩容 | 中间态两组混跑 | 大集群，控制资源峰值 |
| **Canary** | 新组小比例（如 5%）→ 分析 → 逐步放大 | 需要指标与判定 | 核心服务 |
| **Custom** | 用 Stage 自由编排（如"先 1 个 Pod 探活再放量"） | 复杂度高 | 特殊拓扑 |

**Red/Black 与 k8s 原生 RollingUpdate 的本质区别**：RollingUpdate 是"同一 ReplicaSet 内替换 Pod"，旧版本很快消失；Red/Black 是"两套完整副本并存"，旧版本随时可接管。前者省资源，后者省回滚时间。

## 第 6 章 金丝雀分析：Kayenta 的统计判定

Kayenta 的判定流程（这是 Spinnaker 最有技术含量的部分）：

1. **对照组（baseline）与实验组（canary）** 各自采集指标序列；
2. 对每个指标做 **Mann-Whitney U 检验**（非参数，不假设正态），判断两组分布是否有显著差异；
3. 与"历史基线"比较，计算效应量，映射为 `Pass / Marginal / Fail`；
4. 多个指标加权汇总（可配置每个指标的权重与方向：越高越好 / 越低越好）；
5. 综合分数低于阈值 → Stage 失败 → 触发回滚。

**两个必须知道的坑**：

- **样本量与时间窗**：指标点太少时 U 检验没有统计功效，会出现"明明劣化却判 Pass"。实践上至少 30 个采样点、窗口 ≥ 10 分钟。
- **指标选择**：只看 CPU/内存会漏掉业务指标（下单成功率、P99 延迟）；只放业务指标又会被流量波动干扰。**结构指标 + 业务指标一起上，权重偏向业务**。

## 第 7 章 部署与运维实践

- **安装**：官方推荐 Halyard（`hal`）生成配置并部署到 k8s；新环境可考虑 Spinnaker Operator（CRD 方式），Halyard 已进入维护状态。
- **存储**：Front50 必须有持久化对象存储（S3/GCS/MinIO）；Orca 依赖 Redis，**Redis 丢数据会丢执行中的 Pipeline**（可重跑，但会有悬挂状态）。
- **权限**：Fiat 把 OAuth 组映射为 `application` 级读写权限；**默认配置下任何登录用户可见所有应用**，必须显式开 `fiat.auth`。
- **规模**：Clouddriver 缓存全量资源，集群大时内存是瓶颈，需要按账号拆分多个 Clouddriver 实例。
- **升级**：Spinnaker 版本跨度大时不要跳版，按 minor 逐级升；Pipeline JSON 有 schema 变更。

## 第 8 章 现状与竞品：Argo CD / Argo Rollouts / Flux

2026 年的现实：

| 方案 | 模型 | 优势 | 劣势 |
|---|---|---|---|
| **Spinnaker** | 命令式 Pipeline（推） | 多云、策略编排强、Kayenta 自动判定成熟 | 组件多（11 个微服务）、运维重、社区活跃度下降 |
| **Argo CD** | 声明式 GitOps（拉） | 集群状态与 Git 自动收敛、上手快、生态好 | 灰度需配 Rollouts；多云抽象弱 |
| **Argo Rollouts** | CRD 定义渐进式发布 | 与 k8s 原生贴合、支持 AnalysisTemplate | 只覆盖 k8s |
| **Flux** | GitOps + 控制器组合 | 轻量、模块化（Helm/Image Automation） | 策略编排不如 Spinnaker 直观 |

**判断标准**：如果团队全在 k8s 上、追求"Git 是唯一事实源"，选 Argo CD + Rollouts；如果是多云/混合（VM + k8s + 自建机房）、需要复杂审批与自动金丝雀判定，Spinnaker 仍有价值，但要有专人维护。

**趋势说明**：Netflix 自身在 2020 年代逐步把部分发布能力迁向内部平台，Spinnaker 社区提交量明显下降；新项目从零自建 Spinnaker 的性价比已不高。

## 第 9 章 面试题库（分级）

**★ 基础**

1. Spinnaker 和 Jenkins 的区别？
   → Jenkins 是 CI（构建、测试、产出制品），Spinnaker 是 CD（把制品按策略部署到多环境并验证）。二者通过 Igor/Echo 的 webhook 事件衔接，不是替代关系。

2. 什么是 Server Group？为什么不原地更新？
   → 一次部署的不可变副本集。不可变使得"回滚 = 切回旧组"，无需反向执行变更脚本；代价是灰度期间资源翻倍。

**★★ 进阶**

3. Red/Black 和 k8s RollingUpdate 的取舍？
   → RollingUpdate 省资源但旧版本消失快、回滚要重新拉镜像启动；Red/Black 双份资源换秒级回滚与真实流量对比。核心服务倾向 Red/Black，边缘服务用 RollingUpdate。

4. Kayenta 为什么用 Mann-Whitney U 而不是 t 检验？
   → 延迟、错误率这类指标分布严重右偏、不满足正态假设，t 检验会失真；U 检验只依赖秩，对分布形状不敏感，且对异常值稳健。

**★★★ 深度**

5. 金丝雀"通过了"但线上仍出事，可能的原因？
   → ① 流量不具代表性（金丝雀只接内网流量）；② 指标选错（没覆盖真正的失败模式）；③ 样本量不足导致统计功效低；④ 依赖侧问题（DB 连接池是全局的，金丝雀不影响但全量后打满）；⑤ 时间窗太短，慢故障（内存泄漏）没暴露。

6. 如何用 Spinnaker 做"数据库变更 + 应用发布"的协同？
   → 把迁移做成独立 Stage（k8s Job / Run Job），并用"扩展-收缩（expand-contract）"模式保证兼容：先加字段（旧代码可跑）→ 发布新代码 → 再删旧字段。人工卡点放在"删旧字段"之前，绝不把不可逆变更放进自动流水线。

## 第 10 章 速查表

```bash
# Halyard（维护模式）
hal config provider kubernetes enable
hal config provider kubernetes account add my-k8s --context $(kubectl config current-context)
hal deploy apply

# 常用 API（经 Gate）
curl -s localhost:8084/applications | jq '.[].name'
curl -s localhost:8084/applications/myapp/pipelines | jq
curl -X POST localhost:8084/pipelines/myapp/configure   # 触发 pipeline
curl -s localhost:8084/tasks/<taskId> | jq '.status'    # 查执行状态
```

| 现象 | 根因 |
|---|---|
| Pipeline 卡在 `RUNNING` 不动 | Orca 队列/Redis 异常；查 orca 日志与 Redis 连接 |
| 部署成功但流量没切 | Service selector 未匹配新组标签（`moniker` 配置错误） |
| Kayenta 一直 `Marginal` | 指标点不足或 baseline 选取错误（应选同版本历史，而非上一个版本） |
| UI 看不到应用 | Fiat 权限未授权；或 Front50 与 Deck 的 `services.fiat` 配置不一致 |

> 与 `helm.md` 分工作用：Helm 管"一个服务的清单怎么生成"，Spinnaker/Argo 管"多服务、多环境、按什么顺序与策略上线"。