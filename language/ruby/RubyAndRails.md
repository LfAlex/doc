# Rails 提纲（Rails 8 版）

> 这是早期的 Rails 学习提纲，原文写于 Rails 4/5 时代。**已按 Rails 8.0/8.1 校正**：删掉了已被移除的 API（`before_filter`）、过时的资产管道（Sprockets/CoffeeScript）与"必须配 Redis"的默认假设。
>
> 深度内容看 `Ruby工程生态与框架实战.md`（Rack 生命周期、ActiveRecord 深水区、Solid 三件套、Hotwire、Puma/Kamal/Thruster、测试与诊断）。本文只保留"骨架 + 一张对照表"。

## 一、心智模型：约定优于配置

Rails 的三条默认约定，决定了 80% 的"魔法"：

1. **命名映射**：`UserProfile` → 表 `user_profiles`、控制器 `UserProfilesController`、视图目录 `app/views/user_profiles/`、路由 helper `user_profiles_path`。
2. **目录即职责**：`app/models` 持久化与领域、`app/controllers` 收请求、`app/views` 渲染、`app/jobs` 异步、`app/services` 社区惯例（非 Rails 原生）。
3. **配置后置**：能靠约定推断的绝不写配置；要改就改 `config/`，不要改框架。

## 二、请求链路（一张表看完）

| 阶段 | 组件 | Rails 8 的注意点 |
|---|---|---|
| 接入 | Puma（多进程 × 多线程） | 线程数读 `RAILS_MAX_THREADS`；DB `pool` 必须 ≥ 线程数 |
| 前置代理 | Thruster（新项目自带） | 负责 X-Sendfile、资产缓存/压缩；生产也可换 Nginx |
| 协议层 | Rack（`call(env)` → `[status, headers, body]`） | 所有 Ruby 框架的共同底座，中间件即 Rack 应用 |
| 中间件 | `ActionDispatch::HostAuthorization`、`SSL`、`Executor`、`Cookies/Session/Flash`、`CheckPending`… | 顺序即语义：`CheckPending` 在有未跑迁移时直接拒请求 |
| 路由 | `config/routes.rb` | `resources` 七个动作；`namespace/scope` 控制 URL 与模块 |
| 控制器 | `ApplicationController` | `before_action`（**不是 `before_filter`**，Rails 4 改名、5.0 删除旧名） |
| 参数 | Strong Parameters | `params.require(...).permit(...)`；漏 permit 就是"参数静默丢失" |
| 业务 | Model / Service | 回调、事务、锁都在这一层，坑最多 |
| 渲染 | ERB / Turbo / JSON | 8.1 支持 `render markdown:` |
| 异步 | Active Job | **Rails 8 默认后端是 Solid Queue**（数据库队列），不再默认 Sidekiq/Redis |

## 三、ActiveRecord 速览（只列"必须知道"）

```ruby
User.find(2)
User.find_by(email: "a@b.com")            # 找不到返回 nil，不抛异常
User.where(active: true).order(id: :desc).limit(10)
User.where("created_at > ?", 1.week.ago)  # 占位符，别用字符串插值
User.includes(:posts)                     # 预加载，治 N+1
User.find_each(batch_size: 1000)          # 注意：会忽略你写的 order
```

四个"看起来没事、实际出事"的点：

- `update_all` **跳过校验与回调**，也不会自动更新 `updated_at`；
- `after_save` 里发消息/入队，可能**事务还没提交**，消费方读到旧数据 → 用 `after_commit`；
- `includes` 在条件里引用了关联表时会退化成 `eager_load`（LEFT JOIN），数据量会放大；
- `save` 返回 `false` 而不是抛异常，`save!` 才会抛 `ActiveRecord::RecordInvalid`。

## 四、资产与前端（Rails 8 已换掉整套）

| 旧写法（Rails 4/5） | Rails 8 现状 |
|---|---|
| Sprockets + `//= require` 指令 | **Propshaft**（默认）：只做 load path + digest，不再做合并/转译 |
| CoffeeScript / Babel 由 Asset Pipeline 处理 | 用 `jsbundling-rails`（esbuild/rollup/webpack）或 `importmap-rails`（免构建） |
| 前端靠 jQuery + UJS | **Hotwire**：Turbo Drive / Frames / Streams + Stimulus |
| `rake assets:precompile` 是唯一路径 | 仍可用，但 Rails 8 推荐配合 Kamal/Thruster 的静态缓存 |

## 五、测试

- 框架：Minitest（Rails 自带）或 RSpec（社区主流）；工厂用 FactoryBot。
- 分层：model 单测、request 测（覆盖控制器与路由）、system 测（Capybara + 真实浏览器）。
- 8.1 新增 **Local CI**：`config/ci.rb` 声明步骤，`bin/ci` 跑，小项目可以不再依赖远端 CI。
- 静态检查：RuboCop / Standard、Brakeman（安全扫描）。
- 类型：RBS（Ruby 3.0+ 官方签名格式）或 Sorbet（`srb tc` 真检查），**RBS 只是签名，需要 Steep/TypeProf 才检查**。

## 六、部署与命令

```bash
bin/rails server            # 开发
bin/rails console           # 控制台
bin/rails generate model X  # 生成器
bin/rails db:migrate        # 迁移
bin/rails routes            # 看路由表
bin/rails credentials:show  # 看加密配置（8.1 支持命令行取单项）
bin/ci                      # 8.1 的本地 CI
kamal setup                 # 首次部署（Rails 8 自带 Kamal 2）
kamal deploy                # 后续发布
```

## 七、和另外三篇的分工

| 想知道 | 看 |
|---|---|
| Ruby 对象模型、GVL、YARV、GC、YJIT | `Ruby底层原理与大厂面试题库.md` |
| Rack/中间件/AR/任务/缓存/部署/诊断 | `Ruby工程生态与框架实战.md` |
| 语法速查、十个坑、深入路线 | `Ruby.md` |
| Go / Python 的同类生态怎么做的 | `language/go/Go工程生态与框架实战.md`、`language/python/Python工程生态与框架实战.md` |