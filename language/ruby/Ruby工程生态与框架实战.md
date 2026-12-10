# Ruby 工程生态与框架实战

> **定位**：语言层（对象模型、GVL、YARV、GC、YJIT）在 `Ruby底层原理与大厂面试题库.md`；本文只讲**生态层**——从 Rack 协议到 Rails 8 的新默认栈，再到 Puma / Kamal 的部署链路，以及 ActiveRecord、任务队列、缓存、Hotwire、测试与诊断里那些"文档不写、上线才炸"的地方。
>
> **版本基准**：Ruby 3.5 / 4.0（4.0 于 2025-12-25 发布）、Rails 8.0 / 8.1（8.1 于 2025-10 发布）。凡涉及版本差异的地方都会标出年份，避免把 Rails 7 时代的"标配"当成今天的默认。
>
> **读法**：第 1 部分是全局地图，先读；第 2–3 部分是协议与框架，是后面所有"为什么"的来源；第 4–7 部分是四个最容易出事故的域；第 8–10 部分是上线前后；第 11 部分是题库。

## 目录

- 第一部分 生态地图：Ruby 后端到底由什么组成
- 第二部分 Rack：所有 Ruby Web 框架的共同底座
- 第三部分 Rails 框架层：路由、控制器、参数、视图
- 第四部分 ActiveRecord 深水区
- 第五部分 后台任务与异步
- 第六部分 缓存与实时推送
- 第七部分 前端与资产（NOBUILD 路线）
- 第八部分 部署与运维：Puma / Thruster / Kamal
- 第九部分 测试与质量
- 第十部分 安全与性能诊断
- 第十一部分 面试题库（36 题）
- 速查表 / 学习路径 / 免责

---

## 第一部分 生态地图：Ruby 后端到底由什么组成

### 1.1 六层结构

```mermaid
flowchart TB
    A["应用层：Rails / Sinatra / Grape / Hanami / Roda"] --> B["框架层：ActionPack / ActiveRecord / ActiveJob / ActionCable"]
    B --> C["协议层：Rack（call(env) → [status, headers, body]）"]
    C --> D["服务器层：Puma / Falcon / Unicorn / Passenger"]
    D --> E["运行时：MRI（GVL + YJIT/ZJIT） / JRuby / TruffleRuby"]
    E --> F["依赖与部署：RubyGems + Bundler / Kamal / Docker / Thruster"]
```

这张图的关键含义：**Rails 不是"Ruby 后端"，只是协议层之上的一个框架**。Rack 才是分界线——只要实现了 `call`，换框架、换服务器、混挂（一个进程里同时挂 Rails 和一个轻量 API）都不需要改协议。

### 1.2 Rails 8 的一次结构性转向

Rails 7 时代的"标准生产栈"是社区拼出来的：Redis（缓存 + Sidekiq + Action Cable）+ Sprockets/Webpacker + Capistrano。Rails 8 把它们收进了框架默认值：

| 能力 | Rails 7 的常见做法 | Rails 8 的默认 |
|---|---|---|
| 后台任务 | Sidekiq（+ Redis） | **Solid Queue**（数据库表，`FOR UPDATE SKIP LOCKED`） |
| 缓存 | Redis / Memcached | **Solid Cache**（磁盘/DB） |
| WebSocket 广播 | Redis pub/sub | **Solid Cable**（消息落库，默认保留 1 天） |
| 资产管道 | Sprockets（或 Webpacker） | **Propshaft**（只做 load path + digest） |
| 部署 | Capistrano / 自建脚本 | **Kamal 2**（容器 + kamal-proxy） |
| 前置代理 | Nginx | **Thruster**（X-Sendfile、资产缓存/压缩，放在 Puma 前） |
| 登录 | Devise | 内置 **authentication generator**（`bin/rails generate authentication`） |

Rails 8.1（2025-10）在这套默认值上继续加：

- **Active Job Continuations**：长任务可切成 `step`，重启后从上一个完成的 step 续跑；
- **结构化事件**：`Rails.event.notify(...)`，给日志管道喂机器可读事件，而不是解析人读日志；
- **Local CI**：`config/ci.rb` + `bin/ci`，让开发机当 CI runner；
- **Markdown 渲染**：控制器里 `render markdown: @doc`；
- **弃用关联**：`has_many :x, deprecated: true`，可配 warn/raise/notify；
- **免 registry 的 Kamal 部署**。

**这条转向的代价**（面试要能主动说）：数据库从"业务存储"变成"业务 + 队列 + 缓存 + 广播"四个角色，写放大和连接数都会上升；SQLite 单机很香，但多节点部署时必须换 PG/MySQL。所以"Rails 8 不需要 Redis"是**对新项目、单库、中小流量成立**的结论，不是普适真理。

### 1.3 与 Go / Python 后端的结构性差异

| 维度 | Ruby（Rails） | Go | Python（Django/FastAPI） |
|---|---|---|---|
| 并发单元 | 进程（Puma workers）× 线程（受 GVL 限制） | goroutine（M:N 调度） | 进程（gunicorn workers）× 线程/协程 |
| 单机并发上限 | 几十到几百（线程 + 内存） | 数千到数万 | 几十到几百（同步）/ 数千（异步） |
| 冷启动 | 慢（加载框架 + 路由 + 常量，秒级） | 毫秒级 | 中（数百 ms 到秒） |
| 部署单元 | 容器 + 代理 + 数据库队列 | 单二进制 | 容器 + ASGI/WSGI 服务器 |
| 框架哲学 | 全家桶、约定优于配置 | 标准库 + 组合 | 半全家桶（Django）/ 微框架（FastAPI） |
| 典型瓶颈 | 数据库往返、N+1、GC | 内存与调度、GC 停顿 | GIL、同步阻塞调用 |

一句话总结差异的根源：**Ruby 用"表达力换吞吐"**，所以它的工程实践高度集中在"减少数据库往返"和"减少对象分配"上；Go 用"显式并发换吞吐"，问题集中在调度与内存；Python 卡在 GIL 上，只能靠多进程或异步绕开。

### 1.4 什么时候不该用 Rails

- **极低延迟 / 高吞吐网关**：Rails 的中间件栈与 GC 都会增加尾延迟，用 Go 或 Rust 更合适。
- **纯计算密集型服务**：GVL 让你只能靠多进程，横向扩展成本高。
- **需要长期维护的极小服务**：Rails 的升级节奏（每年一个大版本）对小团队是负担，Sinatra/Roda 更轻。
- **团队没有 Ruby 经验**：Rails 的"魔法"对不熟悉约定的人是负资产，调试成本高于收益。

反过来，Rails 最适合：**业务规则复杂、CRUD 密集、要快速迭代、团队 3–20 人**的产品型后端。这也是它在电商、SaaS、内容平台长期占位的原因。

### 1.5 框架选型速查

| 框架 | 定位 | 适合 |
|---|---|---|
| Rails | 全栈全家桶 | 产品型 Web 应用、后台、API + 管理端 |
| Rails API mode | 去掉视图与资产 | 前后端分离的 API |
| Sinatra | 极简 DSL | 单文件服务、webhook 接收、内部工具 |
| Grape | REST API DSL | 对外 API、需要严格版本与参数校验 |
| Hanami | 干净架构、显式依赖 | 想避免 Rails 魔法、追求可维护性 |
| Roda | 路由树 + 高性能 | 中等复杂度、追求性能与可组合 |

---

## 第二部分 Rack：所有 Ruby Web 框架的共同底座

### 2.1 协议本身只有三条

一个 Rack 应用就是**能响应 `call` 的对象**：

```ruby
class App
  def call(env)
    [200, { "content-type" => "text/plain" }, ["hello"]]
  end
end
```

返回三元组：

| 元素 | 要求 | 常见错误 |
|---|---|---|
| status | 整数（`200`），不是字符串 | 返回 `"200"` 导致服务器报错 |
| headers | 键小写、值为字符串；同名字段用换行合并 | 值写成数组/整数 |
| body | 响应 `each` 的对象；若响应 `close`，服务器会调用 | 返回字符串（Ruby 3 的 String 不响应 `each`） |

`env` 里必须知道的键：

| 键 | 含义 |
|---|---|
| `REQUEST_METHOD` / `PATH_INFO` / `QUERY_STRING` | 方法、路径、查询串（**未解析**） |
| `rack.input` | 请求体 IO，**只能顺序读一次** |
| `rack.errors` | 错误输出流 |
| `rack.url_scheme` | `http` / `https`（反向代理后要靠 `X-Forwarded-Proto` 修正） |
| `HTTP_*` | 请求头，如 `HTTP_AUTHORIZATION` |
| `rack.session` | 由 session 中间件注入 |

### 2.2 中间件就是"包一层"

```ruby
class Timer
  def initialize(app) = @app = app

  def call(env)
    t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    status, headers, body = @app.call(env)
    headers["x-runtime-ms"] = ((Process.clock_gettime(Process::CLOCK_MONOTONIC) - t0) * 1000).round.to_s
    [status, headers, body]
  end
end
```

**顺序即语义**，这是中间件最容易考的点：

- 认证在日志**之后**，日志里就拿不到 `current_user`；
- 事务中间件在渲染**之内**，渲染期间的查询也算在事务里；
- `ActionDispatch::HostAuthorization` 必须在静态文件之前，否则恶意 Host 头能命中缓存；
- `ActiveRecord::Migration::CheckPending` 在请求链路里，有未执行迁移时直接 500——这是"部署先迁移"的强制保障；
- `Rack::TempfileReaper` 必须在最后，负责清理上传产生的临时文件。

查看真实顺序：

```bash
bin/rails middleware
```

### 2.3 请求生命周期（一张图）

```mermaid
sequenceDiagram
    participant C as 客户端
    participant P as Puma
    participant M as 中间件栈
    participant R as 路由
    participant Ctrl as 控制器
    participant DB as 数据库
    C->>P: HTTP 请求
    P->>M: env
    M->>M: Host/SSL/Session/Executor
    M->>R: PATH_INFO
    R->>Ctrl: params + action
    Ctrl->>DB: 查询/事务
    Ctrl-->>M: status/headers/body
    M-->>P: 三元组
    P-->>C: 响应（chunked 或定长）
```

### 2.4 Body 的三个真实坑

1. **不 close 会泄漏**：如果 body 是 `File` 或临时文件，服务器调用 `close` 才会释放；自己写 Rack 应用时要确保 `close` 能传导。
2. **`rack.input` 只能读一次**：中间件读了请求体（比如验签），后续控制器就读到空。读完要 `env["rack.input"].rewind`。
3. **流式响应不能用 `Content-Length`**：分块发送时不要自己写长度头，交给服务器；否则客户端会截断。

### 2.5 Rack 3 的变化（要知道，不用背）

- header 键**必须小写**（Rack 3 起强制），大写键在部分服务器上直接被拒；
- body 必须响应 `each`，字符串不再被接受；
- 引入了 `rack.response_finished` 之类的钩子，用于流式响应结束后的清理。

从 Rack 2 升 Rack 3 的典型事故：老中间件还在写 `"Content-Type"`，本地 Puma 能跑，换服务器就 500。

### 2.6 Falcon / Async：Fiber 服务器

Falcon 用 `Fiber::Scheduler` 把阻塞 IO 变成可让出的操作，单线程可挂上万连接。代价与前提：

- **代码里不能有阻塞的 C 扩展调用**（老版本 `mysql2`、`nokogiri` 的部分路径会卡住整个 reactor）；
- Rails 的 `ActiveSupport::CurrentAttributes` 默认是 fiber-local，多数场景没问题，但**自己用 `Thread.current` 存请求上下文的地方会串号**；
- 与 Puma 的取舍：Puma 的线程池对"每个请求都要查几次库"的典型 Rails 应用更稳；Falcon 适合 IO 等待占比极高、且依赖都能异步的场景。

---

## 第三部分 Rails 框架层：路由、控制器、参数、视图

### 3.1 路由：先看优先级，再看写法

```ruby
Rails.application.routes.draw do
  root "home#index"

  resources :orders, only: [:index, :show, :create] do
    member { post :cancel }        # POST /orders/:id/cancel
    collection { get :export }     # GET  /orders/export
  end

  namespace :admin do
    resources :users                # /admin/users，控制器 Admin::UsersController
  end

  scope :api, module: :api do
    resources :items                # /api/items，控制器 Api::ItemsController
  end

  get "/health", to: "health#show", as: :health
end
```

必须知道的四条：

- **路由按定义顺序匹配**，`get "/orders/:id"` 写在 `get "/orders/export"` 前面，`export` 会被当成 id；
- `resources` 生成 7 个动作（index/show/new/create/edit/update/destroy），API 模式常用 `only/except` 砍掉视图相关动作；
- `namespace` 同时改 URL 前缀、控制器模块、helper 前缀；`scope` 只改 URL，`module:` 才改控制器；
- `defaults: { format: :json }` 可以给一组路由设默认格式，比在每个 action 里 `render json:` 干净。

调试：

```bash
bin/rails routes | grep orders
bin/rails routes -g cancel
```

### 3.2 控制器：三种钩子与一个顺序问题

```ruby
class OrdersController < ApplicationController
  before_action :authenticate_user!
  before_action :set_order, only: [:show, :cancel]
  around_action :with_locale

  rescue_from ActiveRecord::RecordNotFound, with: :not_found

  def cancel
    @order.cancel!
    respond_to do |format|
      format.html { redirect_to @order, notice: "已取消" }
      format.turbo_stream
      format.json { render json: { ok: true } }
    end
  end

  private

  def set_order = @order = current_user.orders.find(params[:id])

  def with_locale(&block) = I18n.with_locale(current_user.locale, &block)

  def not_found = head :not_found
end
```

- `before_action`：**Rails 4 由 `before_filter` 改名，5.0 删除旧名**。老项目里还能看到 `before_filter`，说明没升到 Rails 5+（或用了兼容 gem）。
- `around_action`：必须在块里 `yield`，忘了 `yield` 就是"接口返回空、日志无异常"的经典事故。
- `rescue_from`：只处理控制器内的异常，**后台任务的异常它管不到**；`RecordNotFound` 建议统一转 404，避免把表结构暴露成 500。

### 3.3 Strong Parameters：能防什么，防不住什么

```ruby
params.require(:order).permit(:amount, :note, items: [:sku, :qty])
```

| 能防 | 防不住 |
|---|---|
| 意外把 `admin`、`role` 之类字段批量赋值 | 业务层没有校验的越权（比如 `amount` 允许用户随意改） |
| 参数结构错误导致的 500（`require` 会抛 400） | 数组/嵌套结构写错导致的"静默丢弃" |

两个真实坑：

- **`permit` 漏了嵌套键，参数会静默消失**，不报错。表现是"前端传了、后端收不到"，排查时先打 `params.to_unsafe_h` 对比。
- **`permit!` 等于关掉白名单**，只在"完全可信的内部参数"上用；一旦这个 action 对外，就是批量赋值漏洞。

### 3.4 视图与 Hotwire

```erb
<%# app/views/orders/index.html.erb %>
<%= turbo_frame_tag "orders" do %>
  <%= render partial: "order", collection: @orders, cached: true %>
<% end %>
```

Hotwire 三件套的分工：

| 组件 | 解决什么 | 关键点 |
|---|---|---|
| Turbo Drive | 全站把链接/表单变成局部替换 | 页面级拦截，`data-turbo="false"` 可退出 |
| Turbo Frames | 局部刷新（一个区块一个 frame） | frame 的 `id` 必须与响应里的 frame 对上 |
| Turbo Streams | 服务端主动推多个片段（append/replace/remove） | 可走 WebSocket（Action Cable），也可随表单响应返回 |
| Stimulus | 少量前端交互（下拉、拖拽、输入联想） | `data-controller` / `data-action` / `data-target` |

为什么 Rails 8 敢"不上前端框架"：**绝大多数后台与内容型页面，交互是"提交表单 → 局部更新"**，Turbo 覆盖这 80%；剩下 20% 用 Stimulus 写几十行 JS，比引入 React 全家桶便宜。

8.1 的 `render markdown:` 值得单独记：`format.md { render markdown: @doc }`，适合文档、AI 输出、内部知识库这类"内容是 Markdown"的场景。

### 3.5 Active Job 的接口与后端不是一回事

```ruby
class SendReceiptJob < ApplicationJob
  queue_as :default
  retry_on Net::ReadTimeout, wait: :polynomially_longer, attempts: 5
  discard_on ActiveJob::DeserializationError

  def perform(order_id)
    order = Order.find(order_id)   # 传 id，不传对象
    ReceiptMailer.with(order: order).send_receipt.deliver_later
  end
end

SendReceiptJob.perform_later(order.id)
```

- `perform_later` 的参数要能被**序列化成 JSON**：ActiveRecord 对象会被转成 GlobalID（`gid://app/Order/1`），自定义对象基本都会失败；
- `queue_as` 只是逻辑队列，真正的并发/优先级由后端决定；
- `retry_on` 的 `wait: :polynomially_longer` 是指数退避（旧写法 `:exponentially_longer` 已改名），不要自己写 `sleep`。

### 3.6 配置与初始化顺序

```
config/application.rb        # 全局配置、require 框架
config/environments/*.rb     # 按环境覆盖
config/initializers/*.rb     # 按文件名字母序执行
config/credentials.yml.enc   # 加密配置，密钥在 master.key / RAILS_MASTER_KEY
```

三个常被忽略的点：

- `config.load_defaults 8.0` 决定了一大批"新默认行为"是否开启；升级 Rails 时**先升版本、再改 load_defaults**，两件事分开做才容易定位问题；
- initializer 按字母序执行，`01_`、`02_` 前缀就是为控制顺序；依赖别的 initializer 的结果是脆弱设计；
- `RAILS_MASTER_KEY` 走环境变量，**不要进镜像**；8.1 支持命令行取单项凭据，适合部署脚本里取一个密钥。

---

## 第四部分 ActiveRecord 深水区

### 4.1 查询接口：先分清"返回关系"还是"触发查询"

| 写法 | 返回 | 是否立即查库 |
|---|---|---|
| `User.where(active: true)` | `ActiveRecord::Relation` | 否（惰性） |
| `User.find(1)` | 对象 | 是 |
| `User.find_by(email: x)` | 对象或 `nil` | 是 |
| `User.where(email: x).first` | 对象或 `nil` | 是（带 `ORDER BY id LIMIT 1`） |
| `User.pluck(:id)` | 数组 | 是（只取指定列） |
| `User.find_each` | 分批枚举 | 是（每批一次） |

`find_by` 与 `where(...).first` 的差异在语义：前者明确"取一条，可能没有"，后者容易被误读成"一定有"。团队规范里建议：**单条用 `find_by`，列表用 `where`**。

### 4.2 N+1 与三种预加载

```ruby
# N+1：1 次查订单 + N 次查用户
Order.limit(20).each { |o| puts o.user.name }

# 三种写法
Order.includes(:user).limit(20)    # 由 Rails 决定 preload 还是 eager_load
Order.preload(:user).limit(20)     # 固定两条查询
Order.eager_load(:user).limit(20)  # 一条 LEFT JOIN
```

| 方式 | SQL | 优点 | 代价 |
|---|---|---|---|
| `preload` | 2 条（主表 + `WHERE id IN (...)`） | 不会放大行数 | 不能在被预加载表上加条件过滤主表 |
| `eager_load` | 1 条 LEFT JOIN | 可以在关联表上 `where` | 一对多会放大行数，`limit` 语义会变 |
| `includes` | 自动选 | 省心 | **条件里引用了关联表就会退化成 JOIN**，行为和 `eager_load` 一样，容易踩"分页数量不对" |

强制暴露 N+1：

```ruby
# 全局严格模式（Rails 6.1+）
config.active_record.strict_loading_by_default = true

# 单处
Order.strict_loading.find(1).user   # 抛 StrictLoadingViolationError
```

配套工具：`bullet`（开发环境检测 N+1 与未使用预加载），比上线后看 APM 便宜得多。

### 4.3 事务：三个必须分清的概念

```ruby
Order.transaction do
  order.update!(status: "paid")
  Inventory.reserve!(order)          # 抛异常 → 整体回滚
  AuditLog.create!(order: order)
end
```

1. **嵌套事务默认是"假嵌套"**：内层 `transaction` 不写 `requires_new: true` 时不会开 savepoint，内层抛异常会连外层一起回滚。

```ruby
Order.transaction do
  order.update!(status: "paid")
  begin
    Order.transaction(requires_new: true) do   # savepoint
      raise "inner"
    end
  rescue => e
    # 只回滚 savepoint，外层 order 的修改仍在
  end
end
```

2. **`after_save` 在事务内，`after_commit` 在提交后**：在 `after_save` 里发消息/入队，消费者可能在提交前就跑，读到旧数据（脏读的变种）。**跨进程副作用一律放 `after_commit`**。
3. **`after_commit` 里抛异常不会回滚**（已经提交了），所以要自己保证幂等或补偿。

### 4.4 锁：乐观锁与悲观锁

```ruby
# 乐观锁：表加 lock_version:integer，冲突抛 StaleObjectError
order = Order.find(1)
order.update!(note: "a")     # 提交时 WHERE lock_version = 0
# 另一个进程先改了 → 这里抛 ActiveRecord::StaleObjectError

# 悲观锁：SELECT ... FOR UPDATE
Order.transaction do
  order = Order.lock.find(1)   # 行锁，直到事务结束
  order.update!(stock: order.stock - 1)
end

# 更常用的简写
order.with_lock { order.update!(stock: order.stock - 1) }
```

| | 乐观锁 | 悲观锁 |
|---|---|---|
| 加锁 | 无 | 数据库行锁 |
| 冲突表现 | 抛 `StaleObjectError`，需重试 | 阻塞等待，可能超时/死锁 |
| 适合 | 冲突少、读多写少 | 冲突多、扣库存这类强一致场景 |

死锁的成因几乎都是**两个事务以相反顺序锁两行**。工程做法：统一加锁顺序（先锁 id 小的）、缩短事务、给数据库设 `lock_timeout` 并捕获重试。

### 4.5 连接池：Rails 最容易被算错的一道乘法

```
单机连接数 = Puma workers × 每 worker 线程数（= pool 上限）
```

三个必然结论：

- **`pool` 必须 ≥ 线程数**，否则线程拿不到连接，抛 `ActiveRecord::ConnectionTimeoutError`；
- **总连接数 = 实例数 × workers × pool**，要小于数据库 `max_connections` 的安全水位（通常留 20% 余量）；
- **`preload_app!` 之后必须在 `on_worker_boot` 里重建连接**，否则 fork 出来的子进程共享同一个 socket，出现"随机查询错乱/协议错位"——这类 bug 极难复现。

排查顺序：

```ruby
ActiveRecord::Base.connection_pool.stat
# => { size: 5, connections: 5, busy: 5, dead: 0, idle: 0, waiting: 3, checkout_timeout: 5 }
```

`waiting > 0` 且 `busy == size` 就是池子打满：要么加 pool（同时要加 DB 上限），要么查慢查询（往往是 N+1 或缺失索引）。

### 4.6 迁移：不停机改表

| 操作 | 风险 | 安全做法 |
|---|---|---|
| 加索引 | 大表锁表（MySQL） | PG 用 `algorithm: :concurrently`；MySQL 8 用 online DDL |
| 加 `NOT NULL` 列 | 全表重写 | 先加可空列 → 回填 → 再加约束 |
| 改列类型 | 重写表 + 锁 | 加新列双写 → 回填 → 切读 → 删旧列 |
| 重命名列 | 旧代码立刻崩 | 加新列 + 双写 → 全量切换 → 删旧列 |
| 加外键 | 校验全表 | 先加 `NOT VALID`，再 `VALIDATE CONSTRAINT` |

工具：`strong_migrations` gem 会在开发期直接拦下危险迁移，比 code review 可靠。

`schema.rb` 与 `structure.sql` 的取舍：前者可读、跨库通用；后者保留触发器、函数、部分索引等 PG 特性。**用了数据库高级特性就必须切 `structure.sql`**，否则 `db:schema:load` 会丢东西。

### 4.7 8.1 的弃用关联

```ruby
class User < ApplicationRecord
  has_many :legacy_orders, deprecated: true
end

# 用 warn（默认）/ raise / notify 三档
config.active_record.deprecated_associations = :raise
```

用途：把"这个关联即将删除"变成运行时可观测的告警，而不是靠注释和口头约定。适合大重构前的过渡期。

### 4.8 八个高频坑

1. `update_all` / `insert_all` 跳过校验与回调，`updated_at` 也不会自动更新；
2. `save` 返回 `false`（校验失败），不抛异常；`save!` 才抛；
3. `find_each` 会忽略你写的 `order`（强制按主键分批），需要顺序就自己写 `in_batches`；
4. `where("name = '#{x}'")` 是 SQL 注入，永远用占位符 `where("name = ?", x)`；
5. `Time.now` 受进程时区影响，业务统一 `Time.zone.now` + 数据库存 UTC；
6. `counter_cache` 在 `delete`（绕过回调）时不会减，要用 `destroy`；
7. 关联对象的 `size` / `length` / `count` 语义不同：已加载用 `size`（不查库），未加载 `count` 会发 `COUNT(*)`；
8. 事务里调用外部 HTTP，会把数据库连接持有到超时——外部调用一律移出事务。

---

## 第五部分 后台任务与异步

### 5.1 Solid Queue：没有 Redis 怎么保证不重复消费

Rails 8 默认后端。核心是数据库行锁 + 跳过已锁行：

```sql
-- 简化示意：抢一条待执行任务
SELECT * FROM solid_queue_ready_executions
ORDER BY priority, job_id
LIMIT 1
FOR UPDATE SKIP LOCKED;
```

`FOR UPDATE SKIP LOCKED` 的语义：**锁住选中的行，同时跳过已被别人锁住的行**，于是多个 worker 可以并发抢任务而不会互相阻塞。版本要求：PostgreSQL 9.5+、MySQL 8.0+；SQLite 没有行锁，靠"单写者"串行化，单机够用。

新项目默认是四个数据库连接配置（`primary` / `cache` / `queue` / `cable`），任务表在 `queue` 库。**好处**：任务表的写入压力不打业务库；**代价**：跨库不能用一个事务，业务提交与任务入队之间要接受"最终一致"。

### 5.2 at-least-once 与幂等

所有主流队列（Solid Queue、Sidekiq、SQS）都是 **at-least-once**：任务可能被执行两次（worker 崩在"执行完、标记完成"之间）。所以：

```ruby
class ChargeJob < ApplicationJob
  def perform(order_id, idempotency_key)
    return if ProcessedCharge.exists?(key: idempotency_key)

    ActiveRecord::Base.transaction do
      ProcessedCharge.create!(key: idempotency_key)
      Gateway.charge!(order_id)
    end
  end
end
```

三条纪律：

- **幂等键落库 + 唯一索引**，不要只靠内存去重；
- 外部调用（支付、短信）必须带幂等键给对端；
- 任务里不要假设"只执行一次"，副作用要么可重复，要么可检测。

### 5.3 重试、丢弃与死信

```ruby
retry_on Net::OpenTimeout, wait: 5.seconds, attempts: 3
retry_on Custom::RateLimited, wait: ->(n) { (n**4) + 15 }, attempts: 10
discard_on ActiveJob::DeserializationError   # 记录已删，重试无意义
```

`discard_on` 与 `retry_on` 的区别是**语义**：前者"这类错误重试也不会好"，后者"这类错误值得退避重试"。生产上必须配**失败任务的观测**（Solid Queue 有 `failed_executions` 表，Sidekiq 有 dead set），否则失败会静默堆积。

### 5.4 8.1 的 Active Job Continuations

```ruby
class ProcessImportJob < ApplicationJob
  include ActiveJob::Continuable

  def perform(import_id)
    @import = Import.find(import_id)

    step :download do
      @import.download!
    end

    step :process do |step|
      @import.rows.find_each(start: step.cursor) do |row|
        row.process!
        step.advance! from: row.id
      end
    end

    step(:finish) { @import.finish! }
  end
end
```

解决的痛点：**部署时任务容器只有 30 秒优雅停机**（Kamal 默认），长任务被中断后要么重跑整段，要么自己写 checkpoint。Continuations 把"步骤 + 游标"做进框架，重启后从上次完成的 step 继续。

注意：它保的是"步骤级"进度，**不保证步骤内部幂等**；`step.advance!` 之后的副作用仍需自己设计成可重复。

### 5.5 Sidekiq 还有什么不可替代

| 维度 | Solid Queue | Sidekiq |
|---|---|---|
| 依赖 | 数据库 | Redis |
| 吞吐 | 中（受 DB 写限制） | 高（Redis 内存操作） |
| 延迟任务 | 支持 | 支持 |
| 限流/并发控制 | 支持（concurrency controls） | 企业版有，开源版需插件 |
| 运维 | 无需额外组件 | 需维护 Redis（持久化、内存） |
| 生态 | Rails 原生 | 成熟的面板、插件、云托管 |

结论：**中小流量 + 想少一个组件 → Solid Queue；高吞吐/已有 Redis/要成熟面板 → Sidekiq**。迁移时注意两者的重试语义与序列化限制不完全一致。

### 5.6 五个坑

1. 任务里用 `Current.user`：入队时是请求上下文，执行时是另一个进程，**必然为空**，要把 id 显式传进去；
2. 队列积压没人发现：监控"就绪任务数"和"最老任务延迟"，只看失败数会漏；
3. 长任务 + 部署窗口：没做 Continuations 也没做幂等，滚动发布时会重复执行；
4. 定时任务重复触发：多实例都跑 cron，必须加分布式锁或只让一个实例跑；
5. 任务里 `sleep` 等外部状态：占用 worker，正确做法是重新入队并带延迟。

---

## 第六部分 缓存与实时推送

### 6.1 四层缓存，先分清在哪一层

| 层 | 手段 | 失效方式 |
|---|---|---|
| 浏览器/CDN | `Cache-Control`、`ETag`、`Last-Modified` | 版本化 URL、`no-store` |
| 反向代理 | Thruster/Nginx 静态缓存 | digest 文件名 |
| 应用片段 | `cache [record, ...]` 视图缓存 | `touch` 更新 `updated_at` |
| 数据缓存 | `Rails.cache.fetch` | 显式 `delete` / TTL |

Rails 早已移除页面缓存与动作缓存（`caches_page`/`caches_action`），现在只有**片段缓存**和**HTTP 缓存**两条路。老资料里还在讲页面缓存，说明至少是 Rails 4 之前的内容。

### 6.2 Russian doll caching 与 `touch`

```erb
<%# 列表层面包一层，单条再包一层 %>
<% cache [@project, @project.updated_at] do %>
  <% @project.tasks.each do |task| %>
    <% cache task do %>
      <%= render task %>
    <% end %>
  <% end %>
<% end %>
```

关键机制：缓存键里带 `updated_at`，**子记录变更时要让父记录的 `updated_at` 变**，否则外层缓存永远命中旧内容。

```ruby
class Task < ApplicationRecord
  belongs_to :project, touch: true   # 子记录保存时更新父的 updated_at
end
```

三个坑：

- 缓存键漏了 `current_user` / `locale` / 权限维度 → 串号（A 用户看到 B 的数据）；
- 部署后模板变了但缓存键没变 → 旧 HTML 继续输出。解决：缓存键里带 `Rails.application.config.assets.version` 或模板 digest；
- `Rails.cache.fetch` 在并发下会"多个请求同时回源"（无锁），热点键要用 `race_condition_ttl` 或外部锁。

### 6.3 Solid Cache 与 Redis 的取舍

| | Solid Cache | Redis |
|---|---|---|
| 存储 | 磁盘（DB 表） | 内存 |
| 容量 | 大（几百 GB 可行） | 受内存限制 |
| 延迟 | 毫秒级（有 DB 往返） | 亚毫秒 |
| 淘汰 | 基于年龄/大小的修剪 | LRU/LFU 策略 |
| 运维 | 无新组件 | 持久化、内存、主从 |

Rails 8 的判断是：**Rails 的缓存命中一次也就省几毫秒到几十毫秒，磁盘缓存足够；而"少一个 Redis"对运维是净收益**。反过来说，如果你的缓存 QPS 极高或需要 sub-ms 延迟，Redis 仍然是对的选择。

### 6.4 Action Cable + Solid Cable

```ruby
class OrderChannel < ApplicationCable::Channel
  def subscribed
    stream_for Order.find(params[:id])
  end
end

OrderChannel.broadcast_to(order, { status: "paid" })
```

- 连接层是 WebSocket，Rails 用 `ActionCable.server`；
- 广播的跨进程传播需要 pub/sub：过去是 Redis，Rails 8 默认是 **Solid Cable**，**消息落库并默认保留 1 天**（便于排查，也意味着表会增长，要配清理）；
- 鉴权在 `ApplicationCable::Connection#connect` 里做（cookie/session），不要在 channel 里才做，否则连接已经建立。

### 6.5 Turbo Streams over WebSocket

```erb
<%= turbo_stream_from @order %>
```

三种广播姿势：

1. **随响应返回**：表单提交后 `format.turbo_stream`，只影响发起者；
2. **模型广播**：`broadcasts_to` / `broadcast_replace_to`，所有订阅者都更新；
3. **手动广播**：`Turbo::StreamsChannel.broadcast_replace_to(...)`，适合后台任务完成后推送。

坑：广播的 target id 必须与页面里的 DOM id 完全一致；渲染用的 partial 必须能在 **job 进程**里渲染（不能依赖 request 上下文，比如 `current_user`）。

### 6.6 缓存与实时的共同纪律

- **键要包含所有影响输出的维度**（用户、语言、权限、版本）；
- **TTL 是兜底，不是策略**：靠 TTL 兜正确性，说明失效逻辑没设计好；
- **缓存穿透/击穿/雪崩**在 Rails 里同样存在：空值缓存、互斥重建、随机 TTL。

---

## 第七部分 前端与资产（NOBUILD 路线）

### 7.1 Propshaft 只做两件事

1. 维护 `config.assets.paths` 里的**加载路径**；
2. 给文件算 **digest**，生成带指纹的文件名，让 `Cache-Control: immutable` 安全可用。

它**不做**：合并、压缩、Sass 编译、ES 转译、CoffeeScript。所以"Rails 8 的项目里 SCSS 不生效"通常不是 Propshaft 坏了，而是没人编译 SCSS。

### 7.2 三种组合，选一种到底

| 组合 | 组成 | 适合 |
|---|---|---|
| 纯 importmap | `importmap-rails` + Propshaft | 小项目、少量 JS、想彻底免构建 |
| jsbundling | `jsbundling-rails`（esbuild/rollup/webpack）+ Propshaft | 用了 npm 包、需要 TS/JSX |
| cssbundling | `cssbundling-rails`（sass/tailwind/postcss） | 需要 Sass/Tailwind |

**不要混用**：同一项目里既 importmap 又 jsbundling，会出现"两个入口、两份依赖、版本不一致"。

### 7.3 从 Sprockets 迁移的检查清单

- `//= require` 指令要改成 `link`/`script` 显式引用或 importmap pin；
- `asset_path` helper 仍在，但 `asset_data_uri` 之类的小工具可能没有；
- 老的 `app/assets/javascripts` 里的全局脚本要改成模块；
- 预编译产物目录 `public/assets` 要清理，避免旧 digest 残留。

### 7.4 Hotwire 与前端框架的取舍

| 场景 | 建议 |
|---|---|
| 后台管理、表单密集型 | Turbo + Stimulus，足够 |
| 内容/电商列表、局部刷新 | Turbo Frames |
| 实时协作、复杂状态机（编辑器、看板） | 前端框架 + Rails 只做 API |
| 需要离线/强交互 | 前端框架或 Hotwire Native |

判断标准不是"技术先进性"，而是**状态复杂度**：状态主要在服务端 → Hotwire；状态主要在客户端 → 前端框架。

### 7.5 资产的四个坑

1. digest 文件名变了但 CDN 没刷新：确认 `config.assets.digest` 与部署顺序（先发资产再切流）；
2. 开发环境残留 `public/assets`：导致改了 CSS 不生效，`bin/rails assets:clobber`；
3. `javascript_include_tag` 忘了 `defer`：脚本阻塞首屏；
4. 图片/字体放在 `app/assets` 但没进 `config.assets.paths`：生产 404，开发正常（因为开发走的是即时编译）。

---

## 第八部分 部署与运维：Puma / Thruster / Kamal

### 8.1 Puma 的并发模型

```
Puma master
 ├── worker 1 (fork) ── thread pool（N 个线程）
 ├── worker 2 (fork) ── thread pool
 └── ...
```

- **worker 是进程**，隔离内存、可并行 CPU；数量一般取 CPU 核数；
- **thread 是线程**，受 GVL 限制，只有 IO 等待时才真正并发；数量取"IO 等待占比"的估计值；
- `preload_app!` 让 master 先加载应用再 fork，**省内存（COW）但要求 fork 后重建连接**。

### 8.2 线程数与连接池怎么定

一个可用的估算：

```
并发处理能力 ≈ 线程数 / 平均请求耗时（秒）
```

例：平均 100ms、每 worker 10 线程 → 单 worker 约 100 QPS；4 worker ≈ 400 QPS（假设无共享瓶颈）。

约束条件：

- `pool ≥ threads`（否则 `ConnectionTimeoutError`）；
- `实例数 × workers × pool < DB max_connections × 0.8`；
- 线程不是越多越好：GVL 切换、内存（每线程栈）、DB 连接都会反噬。

### 8.3 Thruster：为什么放在 Puma 前面

Thruster 是 Rails 8 自带的轻量代理，做四件事：

1. **X-Sendfile 加速**：大文件由代理直接从磁盘发，Puma 线程立刻释放；
2. **资产缓存**：带 digest 的静态文件直接返回，不进 Ruby；
3. **压缩**：gzip/brotli；
4. **HTTP/2**（配合 TLS）。

它替代的是"Nginx 做的那一层"，但**不替代 TLS 终止与 WAF**——需要这些时仍然前面挂 Nginx/云负载均衡。

### 8.4 Kamal 2 的部署链路

```
本地/CI ── build image ── push（或 8.1 的免 registry 直传）
        └─ kamal deploy
              ├─ 拉镜像 / 传镜像到目标机
              ├─ 启动新容器（kamal-proxy 接管流量）
              ├─ 健康检查通过后切流
              └─ 停旧容器（默认 30 秒优雅停机）
```

必须知道的三个默认值/行为：

- 代理是 **kamal-proxy**（Kamal 1 用 Traefik）；
- **停机窗口 30 秒**：长任务、长请求会被硬切，这也是 8.1 推 Continuations 的直接原因；
- 附件、日志、数据库都在"accessories"里声明，Kamal 只管容器生命周期，**不做备份**。

### 8.5 镜像与构建

Rails 8 生成的多阶段 Dockerfile 结构：

| 阶段 | 做什么 |
|---|---|
| base | 装运行时依赖（jemalloc、libvips、数据库客户端） |
| build | 装 gem、编译原生扩展、预编译资产 |
| runtime | 只拷贝产物，非 root 用户运行 |

三个优化点：

- **按 lock 文件分层**：先拷 `Gemfile/Gemfile.lock` 再 `bundle install`，改业务代码不触发重装；
- **资产预编译用假密钥**：`SECRET_KEY_BASE_DUMMY=1` 可以在没有 master key 的构建环境预编译；
- **镜像瘦身**：`BUNDLE_WITHOUT=development:test`、清 apt 缓存、别把 `.git` 和 `node_modules` 打进去。

### 8.6 零停机发布与迁移顺序

正确顺序：

1. 迁移**向后兼容**（只加不删、只放宽不收紧）；
2. 发布新代码；
3. 观察一段时间；
4. 再发一次"清理型"迁移（删旧列/旧索引）。

健康检查：

- `/up` 只检查"进程活着 + 能响应"，**不要在里面查数据库**——数据库抖动会让所有实例同时被判死，触发集体重启（自伤）；
- readiness 与 liveness 分开：readiness 可以查依赖，liveness 只查自身。

### 8.7 观测指标

| 层 | 指标 |
|---|---|
| Web | P95/P99 延迟、5xx 率、Puma 队列等待（`requests_count` / `backlog`） |
| DB | 慢查询、连接数、锁等待、复制延迟 |
| 队列 | 就绪数、最老任务延迟、失败数 |
| 运行时 | GC 次数/停顿、RSS、`RubyVM::YJIT.runtime_stats`（开启 YJIT 后） |
| 业务 | 关键转化漏斗、外部依赖错误率 |

8.1 的结构化事件（`Rails.event.notify`）就是为"把上面这些变成可查询的字段"准备的，比正则解析日志可靠。

---

## 第九部分 测试与质量

### 9.1 RSpec 的四个必知语义

```ruby
RSpec.describe Order do
  let(:order) { create(:order) }        # 惰性：第一次用到才执行
  let!(:paid) { create(:order, :paid) } # 立即执行（before 钩子）

  subject(:total) { order.total }

  before(:each) { allow(Clock).to receive(:now).and_return(t) }
end
```

- `let` 惰性、`let!` 急切；用错会导致"测试通过但顺序一换就挂"；
- `before(:all)` 里的数据**不会随每个用例回滚**，是脏数据与顺序依赖的主要来源，除非有明确理由否则不用；
- `subject` 让断言可读（`is_expected.to eq(3)`），但过度使用会让失败信息变难读；
- `allow` 默认不打桩不存在的方法，`verify_partial_doubles = true` 时拼错方法名会直接报错（建议开启）。

### 9.2 FactoryBot：别让工厂变成性能瓶颈

| 方法 | 是否落库 | 用途 |
|---|---|---|
| `build` | 否 | 纯逻辑测试 |
| `create` | 是 | 需要持久化 |
| `build_stubbed` | 否（假装有 id） | 视图/序列化测试，最快 |
| `create_list` | 是（N 次） | 列表测试，注意 N 次的插入成本 |

工厂的三条纪律：**用 trait 表达状态**、**关联默认用 `build` 减少级联落库**、**不要在工厂里写业务逻辑**（否则测试与实现一起错）。

### 9.3 测试分层

| 层 | 测什么 | 成本 |
|---|---|---|
| model/unit | 校验、计算、scope | 低 |
| request | 路由、控制器、参数、状态码、鉴权 | 中 |
| system | 真实浏览器 + JS | 高、易 flaky |
| job/mailer | 入队、渲染 | 低 |

金字塔原则：**大量 unit + 适量 request + 少量 system**。Rails 的反模式是把所有逻辑塞进 controller 然后用 system test 覆盖，慢且脆。

并行测试：

```ruby
class ActiveSupport::TestCase
  parallelize(workers: :number_of_processors)
end
```

并行会分库（`test-0`、`test-1`…），注意**不要共享外部资源**（同一个 Redis key、同一个上传目录）。

### 9.4 Local CI（8.1）

```ruby
# config/ci.rb
CI.run do
  step "Setup", "bin/setup --skip-server"
  step "Style", "bin/rubocop"
  step "Security", "bin/brakeman --quiet"
  step "Tests", "bin/rails test"
end
```

```bash
bin/ci
```

适用：中小项目、想少一个 CI 服务、或要在提交前跑同一套检查。**它不是远端 CI 的替代**（没有并行、没有制品、没有跨机器缓存），但能显著减少"推上去才发现 lint 挂了"。

### 9.5 静态检查与类型

| 工具 | 作用 | 注意 |
|---|---|---|
| RuboCop / Standard | 风格 + 部分缺陷 | 规则太多会淹没真实问题，先开安全相关 |
| Brakeman | 安全静态扫描 | 对动态拼接的 SQL/命令识别有限 |
| RBS | 官方类型签名格式 | **只是签名**，需 Steep/TypeProf 才检查 |
| Sorbet | 真类型检查（`srb tc`） | 引入成本高，适合核心域模型 |

### 9.6 五个坑

1. 时间：用 `travel_to`，不要 `Timecop` 混用；
2. 外部 HTTP：WebMock/VCR 必须开，否则测试会真的发请求（慢且不稳）；
3. DB 清理：`use_transactional_tests` 对 `system test` 无效（另一个进程），要配 truncation；
4. `sleep` 等异步：用 `perform_enqueued_jobs` / `have_enqueued_job`，不要 sleep；
5. flaky system test：多半是没等元素出现就断言，用 Capybara 的等待型查找而不是 `sleep`。

---

## 第十部分 安全与性能诊断

### 10.1 六个真实漏洞面

| 类型 | 长什么样 | 防法 |
|---|---|---|
| 批量赋值 | `User.create(params[:user])` | Strong Parameters 白名单 |
| SQL 注入 | `where("name = '#{name}'")` | 占位符 / 哈希条件 |
| XSS | `<%= raw @post.body %>`、`html_safe` | 默认转义；富文本用 `sanitize` 白名单 |
| CSRF | 关掉 `protect_from_forgery` | 保持默认，API 用 token/同源校验 |
| 开放重定向 | `redirect_to params[:return_to]` | 白名单域名或只允许相对路径 |
| SSRF | 用户传 URL，服务端 `Net::HTTP.get` | 禁内网网段、解析后校验 IP、限制协议 |

文件上传要单独说：Active Storage 的历史漏洞（2026 年的 8.1.4.1 / 8.0.5.2 修了 21 个安全问题，其中一个是普通上传即可触达的 CVSS 9.8）说明"上传"是高危面——**限制类型、限制大小、别用原始文件名做路径、图片走 libvips 而不是 ImageMagick 命令行**。

### 10.2 凭据管理

```bash
bin/rails credentials:edit            # 编辑加密凭据
bin/rails credentials:show            # 查看
RAILS_MASTER_KEY=... bin/rails s      # 部署时注入
```

三条纪律：`master.key` 不进仓库、不进镜像；不同环境用不同凭据；轮换密钥要有"双密钥并存"的过渡方案。

### 10.3 性能诊断工具链

| 工具 | 看什么 |
|---|---|
| `rack-mini-profiler` | 单请求的 SQL/渲染耗时分布 |
| `bullet` | N+1、未使用预加载、缺索引提示 |
| `stackprof` | 采样火焰图（CPU） |
| `memory_profiler` | 单次操作的对象分配 |
| `rbspy` | **attach 到运行中进程**采样，不用改代码 |
| `derailed bench` | 内存/启动基准 |

### 10.4 Rails 慢在哪：一张排查顺序表

1. **N+1**（最常见，看 SQL 条数）；
2. **缺索引 / 全表扫**（看慢查询日志）；
3. **序列化大对象**（`to_json` 一个几百条关联的树）；
4. **视图渲染**（partial 太多、每行都查库）；
5. **GC 压力**（大量临时对象、字符串拼接）；
6. **Puma 排队**（线程不够或 DB 池不够，表现为"应用不忙但延迟高"）；
7. **外部依赖**（HTTP 超时没设，线程被拖死）。

### 10.5 容量估算：Little's Law

```
并发数 = 到达率 × 平均停留时间
```

反过来用：已知线程数 N 与平均延迟 L，则

```
最大吞吐 ≈ N / L
```

例：N=20、L=0.2s → 100 QPS。这个公式的价值在于**把"加机器"变成"先降 L"**：L 从 200ms 降到 100ms，等于免费翻倍。

### 10.6 升级路径（7.2 → 8.0 → 8.1）

1. 先升到 7.2 并跑通测试；
2. 升 8.0：`bundle update rails`，跑 `rails app:update`，逐个确认配置差异；**先不改 `load_defaults`**；
3. 稳定后再把 `load_defaults` 调到 8.0，处理弃用告警；
4. 引入 Solid 三件套（可以先只上 Solid Queue，缓存仍用 Redis）；
5. 升 8.1 后启用 Continuations 与结构化事件；
6. 最后清理旧依赖（Redis、Sprockets、Capistrano）。

---

## 第十一部分 面试题库（36 题）

### A 组 · 协议与框架（6 题）

**A1. Rack 协议是什么？为什么所有 Ruby 框架都能混挂？**

Rack 规定应用是一个响应 `call(env)` 的对象，返回 `[status, headers, body]`。服务器只认这个协议，不认框架；框架只是"实现了 call 的一层中间件栈 + 路由"。所以同一进程里可以用 `Rack::URLMap` 把 `/api` 挂 Sinatra、`/` 挂 Rails，服务器完全不知道差别。Rack 3 起 header 键强制小写、body 必须响应 `each`。

**A2. Rails 中间件顺序为什么会影响正确性？**

因为中间件是"洋葱"：先进入的包住后进入的。`HostAuthorization` 在静态文件之前才能拦住恶意 Host；`CheckPending` 在请求链路里才能在漏跑迁移时拒绝服务；`TempfileReaper` 在最后才能保证上传临时文件被清理。顺序错了不是"性能差一点"，而是"功能不对"。

**A3. `before_action` 与 `around_action` 的差别？常见误用？**

`before_action` 只在前置执行；`around_action` 包住整个 action，必须在块里 `yield`，否则 action 不执行、响应为空。常见误用：`around_action` 忘了 `yield`；在 `before_action` 里 `render` 之后没 `return`，导致 action 继续执行并报 "double render"。

**A4. Strong Parameters 防住了什么？防不住什么？**

防住"意外批量赋值"（用户把 `admin: true` 塞进表单）。防不住业务层越权（`amount` 本身允许用户改）、也防不住嵌套键漏写导致的**静默丢参**。它是白名单工具，不是权限系统。

**A5. Rails 8 为什么敢把 Redis 从默认栈里拿掉？代价是什么？**

因为 Solid Queue/Cache/Cable 都用数据库实现了原本要 Redis 的能力，新项目少一个组件就少一套运维。代价：DB 承担队列/缓存/广播的写入，连接数与写放大上升；SQLite 只适合单机；高吞吐场景仍应上 Redis/Sidekiq。

**A6. Puma 线程模型与 Falcon 的 Fiber 模型怎么选？**

Puma 线程池对"每请求多次 DB 往返"的典型 Rails 应用更稳，生态兼容性最好；Falcon 用 Fiber 调度器把 IO 等待变成让出，单线程可挂大量连接，但要求依赖不阻塞（老 C 扩展会卡死 reactor），且要检查 `Thread.current` 存上下文的地方。判断依据：IO 等待占比 + 依赖是否异步安全。

### B 组 · ActiveRecord（8 题）

**B1. N+1 的三种解法有什么区别？**

`preload` 固定两条查询（主表 + `IN`），不放大行数；`eager_load` 一条 LEFT JOIN，能对关联表加条件但一对多会放大行数；`includes` 自动选，**一旦条件引用关联表就退化成 JOIN**，分页数量会变。治 N+1 首选 `includes` + `bullet` 检测，明确要 JOIN 时写 `eager_load`。

**B2. 为什么不能在 `after_save` 里发消息？**

`after_save` 仍在事务内，消息可能先于提交到达消费者，消费者读到旧数据；如果事务回滚，消息已经发出去了。跨进程副作用应放 `after_commit`，并且要考虑"提交后进程崩溃"的补偿（outbox 模式）。

**B3. 嵌套 `transaction` 会发生什么？**

默认不开 savepoint，内层就是外层的空操作；内层抛异常会连外层一起回滚。要"内层失败不影响外层"必须 `requires_new: true`，此时内层用 savepoint，回滚只到 savepoint。

**B4. 乐观锁与悲观锁怎么选？**

乐观锁用 `lock_version`，提交时校验版本，冲突抛 `StaleObjectError`，适合冲突少的场景（后台编辑）；悲观锁用 `SELECT ... FOR UPDATE`，适合冲突多、必须强一致的场景（扣库存、记账）。悲观锁要防死锁：统一加锁顺序、缩短事务、设 `lock_timeout` 并重试。

**B5. 线上报 `ConnectionTimeoutError`，怎么排查？**

先看 `connection_pool.stat`：`busy == size` 且 `waiting > 0` 说明池子打满。三个方向：慢查询（N+1/缺索引）占住连接、事务里做外部调用、`pool < threads` 配置错误。别第一反应就加 pool——总连接数 = 实例 × workers × pool，加之前先确认 DB 上限。

**B6. 大表加索引/改类型怎么不停机？**

加索引：PG 用 `algorithm: :concurrently`，MySQL 8 用 online DDL；加非空列：先可空 → 回填 → 加约束；改类型：加新列双写 → 回填 → 切读 → 删旧列；加外键：先 `NOT VALID` 再 `VALIDATE`。工具层面用 `strong_migrations` 拦截。

**B7. `update_all` 和 `insert_all` 的边界在哪？**

都绕过模型层：不跑校验、不跑回调、不更新 `updated_at`（`insert_all` 连主键都要自己给）。适合批量数据修复、导入；不适合需要业务钩子的场景。`insert_all` 还要注意唯一索引冲突策略（`unique_by`）。

**B8. 多数据库（primary/replica/queue/cache/cable）怎么落地读写分离？**

Rails 6+ 支持多库配置与自动切换（`connected_to(role: :reading)`）。关键点：**写完立刻读主库**（否则主从延迟导致"刚保存看不到"）、把只读查询显式包进 `reading` 角色、队列/缓存库独立连接池避免互相拖累。Rails 8 的新项目默认就是四库结构。

### C 组 · 任务与缓存（6 题）

**C1. Solid Queue 没有 Redis，怎么保证多个 worker 不抢同一条任务？**

`SELECT ... FOR UPDATE SKIP LOCKED`：选中一行并加行锁，其他 worker 直接跳过被锁的行，于是并发安全且不阻塞。要求 PG 9.5+/MySQL 8.0+；SQLite 靠单写者串行化。

**C2. 队列是 at-least-once，业务怎么做到幂等？**

幂等键 + 唯一索引落库，进入副作用前先"占位"；外部调用把幂等键传给对端；副作用设计成可重复执行（或可检测已执行）。不要用内存 Set 去重（多进程无效、重启丢失）。

**C3. ActiveJob 传参有什么限制？**

参数要能 JSON 序列化：ActiveRecord 对象会转 GlobalID，Symbol 会转字符串，自定义对象基本会失败。所以**传 id 不传对象**；需要复杂参数就传哈希并显式校验。

**C4. Continuations 解决什么问题？**

部署时容器只有 30 秒优雅停机，长任务被中断只能重跑。Continuations 把任务切成 `step` 并记录游标，重启后从上一个完成的 step 继续。它保证"步骤级"进度，不保证步骤内部幂等。

**C5. 什么情况下仍然选 Sidekiq 而不是 Solid Queue？**

吞吐要求高（Redis 内存操作远快于 DB 行锁）、已有 Redis 与成熟面板/插件生态、需要企业版的限流与批量能力。反过来，中小流量、想减少组件、单库部署，Solid Queue 更省心。

**C6. 视图缓存的键怎么设计？**

键要覆盖所有影响输出的维度：记录 + `updated_at` + 用户/权限 + locale + 资产版本。子记录变更用 `touch: true` 冒泡到父记录；否则外层缓存永远命中旧内容。TTL 只做兜底。

### D 组 · 前端与部署（8 题）

**D1. Propshaft 与 Sprockets 的本质差别？**

Sprockets 是"编译器 + 打包器"（`//= require`、Sass、CoffeeScript）；Propshaft 只做两件事：维护加载路径、给文件加 digest。Rails 8 选它是因为 HTTP/2 + ES modules 让"合并"不再必要，而"少一层构建"能显著降低复杂度。

**D2. importmap 与 jsbundling 怎么选？**

依赖少、想免构建 → importmap（浏览器原生 ESM，靠 HTTP/2 多路复用）；用了 npm 包、需要 TS/JSX/Sass → jsbundling/cssbundling（esbuild 最快）。同一项目不要混用，否则两个入口、两份依赖。

**D3. Turbo Drive / Frames / Streams 各解决什么？**

Drive：把整站链接/表单变成 AJAX + 局部替换，页面级；Frames：页面内的一个区块独立导航/刷新；Streams：服务端主动推多个 DOM 操作（append/replace/remove），可随响应返回也可走 WebSocket。三者是"从大到小"的粒度。

**D4. Puma 的 workers 与 threads 怎么定？**

workers ≈ CPU 核数（进程级并行，绕开 GVL）；threads 取决于 IO 等待占比，常见 5–10。约束：`pool ≥ threads`、总连接数 < DB 上限的 80%、线程过多会带来内存与切换开销。

**D5. `preload_app!` 的代价是什么？**

master 预加载应用再 fork，省内存（COW），但 **fork 后子进程共享父进程的数据库连接 socket**，必须 `on_worker_boot` 里 `ActiveRecord::Base.establish_connection` 重建，否则出现随机协议错乱。另外预加载期间不能有后台线程/定时器启动。

**D6. Kamal 2 + Thruster 的部署链路是怎样的？**

本地/CI 构建镜像 → `kamal deploy` 传到目标机 → 启动新容器（kamal-proxy 接管）→ 健康检查通过切流 → 停旧容器（30 秒优雅停机）。Thruster 在 Puma 前面做 X-Sendfile、资产缓存、压缩。Kamal 只管容器，不管备份与数据库运维。

**D7. 零停机发布时迁移该怎么做？**

迁移必须向后兼容：只加不删、只放宽不收紧。顺序是"迁移 → 发布新代码 → 观察 → 清理型迁移"。反例：先删列再发代码，老代码立刻 500；先加非空列不给默认值，写入全失败。

**D8. 8.1 的 Local CI 与结构化事件分别解决什么？**

Local CI（`config/ci.rb` + `bin/ci`）让开发机跑与 CI 相同的检查，减少"推上去才发现挂"；结构化事件（`Rails.event.notify`）把日志从"人读字符串"变成"可查询字段"，便于接 APM/日志管道。两者都是"把运维反馈前移"的取向。

### E 组 · 测试、安全与性能（8 题）

**E1. `let` 与 `let!` 的区别？用错会怎样？**

`let` 惰性，第一次引用才执行；`let!` 在 `before` 钩子里立即执行。用错的表现是"单独跑通过、整体跑失败"（依赖了别的用例的执行顺序）或"本该存在的记录不存在"。

**E2. `create` 与 `build_stubbed` 怎么选？**

需要落库/查询用 `create`；纯展示、序列化、视图测试用 `build_stubbed`（不落库、有假 id、速度快一个量级）。工厂里默认用 `build`，只有确实需要持久化才 `create`。

**E3. request spec 与 system spec 的分工？**

request spec 测协议层：路由、状态码、重定向、鉴权、参数；system spec 测真实浏览器交互（JS、Turbo）。金字塔：大量 request + 少量 system。把所有逻辑塞 controller 再用 system test 覆盖，是慢且 flaky 的反模式。

**E4. Rails 里 SQL 注入与批量赋值分别怎么写出来？**

注入：`where("name = '#{params[:name]}'")`、`order(params[:sort])`；防法是占位符与白名单。批量赋值：`User.create(params[:user])` 或 `permit!`；防法是 Strong Parameters。两者都是"把外部输入当代码/字段名"的同一类错误。

**E5. XSS 在 Rails 里通常怎么发生？**

默认 ERB 会转义，问题出在 `raw`、`html_safe`、`sanitize` 白名单过宽、以及把用户内容拼进 `javascript` 内联。富文本要用 `sanitize` 的允许标签列表，不要用 `raw` 图省事。

**E6. 文件上传与 SSRF 的防线？**

上传：限制 MIME 与大小、重命名（别用原始文件名）、存到对象存储、图片用 libvips 处理、及时打安全补丁（Active Storage 有上传即可触达的高危漏洞）。SSRF：用户给的 URL 要解析后校验 IP（禁内网/元数据地址）、限协议、限重定向、最好走白名单出口代理。

**E7. 除了 N+1，Rails 还慢在哪？**

缺索引的全表扫、序列化大对象、视图 partial 过多、GC 压力（临时对象）、Puma 线程/DB 池排队、外部 HTTP 没超时。排查顺序：SQL 条数 → 慢查询 → 渲染耗时 → GC → 排队。

**E8. 怎么估算一个 Rails 服务的容量？**

Little's Law：并发 = 到达率 × 停留时间；反推吞吐 ≈ 线程数 / 平均延迟。例：20 线程、200ms → 100 QPS。指导意义：优化延迟比加机器更划算；同时要校验 DB 连接数与队列长度是否成为新瓶颈。

---

## 速查表

### 命令

```bash
bin/rails routes -g order        # 查路由
bin/rails middleware             # 看中间件栈
bin/rails db:migrate:status      # 迁移状态
bin/rails credentials:show       # 凭据
bin/rails assets:clobber         # 清资产
bin/ci                           # 8.1 本地 CI
kamal deploy                     # 发布
```

### 关键环境变量

| 变量 | 作用 |
|---|---|
| `RAILS_MAX_THREADS` | Puma 线程数 / DB pool 的依据 |
| `WEB_CONCURRENCY` | Puma worker 数 |
| `RAILS_MASTER_KEY` | 解凭据 |
| `RAILS_ENV` | 环境 |
| `RUBY_YJIT_ENABLE=1` | 开启 YJIT（默认关闭） |
| `DATABASE_URL` | 数据库连接 |

### 一页纸判断

| 问题 | 先看 |
|---|---|
| 接口慢 | SQL 条数 → 慢查询 → 渲染 → GC → 排队 |
| 连接超时 | `connection_pool.stat` → pool/threads 比例 |
| 数据串号 | 缓存键维度、`Thread.current`/`Current` 用法 |
| 任务重复 | 幂等键、可见性超时、部署窗口 |
| 部署失败 | 迁移兼容性 → 健康检查 → 停机窗口 |
| 升级踩坑 | `load_defaults` 是否与版本同步 |

## 学习路径（7 天）

| 天 | 内容 | 产出 |
|---|---|---|
| 1 | Rack 协议 + 中间件 | 手写一个带日志/认证的 Rack 中间件 |
| 2 | 路由与控制器 | 一个资源齐全的 CRUD + 权限钩子 |
| 3 | ActiveRecord 查询与 N+1 | 用 `bullet` 找出并修掉 5 个 N+1 |
| 4 | 事务、锁、连接池 | 写一个扣库存的并发安全实现 |
| 5 | Active Job + Solid Queue | 一个带重试与幂等的任务 |
| 6 | Hotwire + Propshaft | 一个 Turbo Frames 局部刷新页面 |
| 7 | Puma/Kamal 部署 | 用 Kamal 部署到一台空服务器 |

## 免责

- 本文的版本结论以 Ruby 3.5/4.0、Rails 8.0/8.1 为准；Rails 的默认值随版本变化，落到具体项目时以 `bin/rails app:update` 的 diff 与官方 release notes 为准。
- 文中性能数字均为量级示例，不是基准测试结论；容量规划必须用自己的真实请求画像压测。
- 安全建议是工程实践清单，不构成合规意见；上线前应结合依赖扫描（`bundler-audit`）与渗透测试。