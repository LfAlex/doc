# Ruby 语言速查与学习索引

> 定位：Ruby 的"入口页"。完整原理（对象模型、方法缓存、YARV 字节码、GC、GVL）在 `Ruby底层原理与大厂面试题库.md`（204KB），**框架与生态**在 `Ruby工程生态与框架实战.md`（Rack、ActiveRecord、Solid 三件套、Hotwire、Puma/Kamal 部署、测试与诊断）。本文只解决两件事：**30 分钟捡回语法**、**知道深水区在哪**。
> 版本基准：**Ruby 3.5 / 4.0**（4.0 于 2025-12-25 发布，带 Ruby::Box 与 ZJIT）、**Rails 8.0 / 8.1**（8.1 于 2025-10 发布）。旧资料里的 "Ruby 3.3 / Rails 7" 已属两个大版本之前。

## 目录

- 一、五分钟建立心智模型
- 二、语法速查（与现代语言对比）
- 三、对象模型与方法查找
- 四、块 / Proc / Lambda
- 五、模块与元编程
- 六、内存与 GC
- 七、并发：线程、GVL、Fiber、Ractor
- 八、工具链：Gem / Bundler / Rake
- 九、Rails 要点（速览）
- 十、十个高频坑
- 十一、深入路线

## 一、五分钟建立心智模型

Ruby 的设计哲学是"**最小惊讶 + 一切皆对象 + 程序员快乐优先**"，三个直接后果：

1. **没有基本类型**：`1.class` 是 `Integer`，`nil.class` 是 `NilClass`，连 `nil` 都能收到方法（如 `nil.to_a`）。
2. **动态到极致**：类可以在运行时打开、方法可以动态定义、任何对象都能被替换方法（monkey patch）。
3. **约定优于配置**：命名约定（`?` 结尾返回布尔、`!` 结尾表示"危险/原地修改"）承载语义，Rails 把这套约定推到框架层。

## 二、语法速查

| 场景 | Ruby | 对照（Java/现代语言） |
|---|---|---|
| 变量 | `x = 1`（局部）、`@x`（实例）、`@@x`（类变量）、`$x`（全局）、`X`（常量） | 作用域由**命名前缀**而不是声明关键字决定 |
| 字符串插值 | `"hi #{name}"` | 模板字符串 |
| 符号 | `:name` | 类似 interned string / enum key，作 Hash 键更省内存 |
| 条件 | `x = cond ? a : b`；`puts "y" if ok` | 语句修饰符（`if/unless/while` 可后置） |
| 安全导航 | `user&.profile&.name` | `?.` |
| 空值合并 | `a ||= 1`（仅当 nil/false 时赋值） | `??=` |
| 区间 | `1..5`（含）、`1...5`（不含） | range |
| Hash | `{name: "a", age: 1}`；`h[:name]` | map/dict |
| 方法默认参 | `def f(a, b = 2, *rest, k: 1, **opts, &blk)` | 参数种类最多的一门语言之一 |
| 解构 | `a, b = [1, 2]` | 元组解包 |
| 迭代 | `arr.each { |x| }`；`arr.map(&:to_s)` | 集合管道 |
| 异常 | `begin ... rescue X => e ... ensure ... end` | try/catch/finally |

`&:to_s` 是 `{ |x| x.to_s }` 的简写（`&` 把 Symbol 转成 Proc，内部调用 `to_proc`）。

## 三、对象模型与方法查找

三条事实决定了 Ruby 的一切"魔法"：

1. **每个对象都有一个单例类（singleton class）**，只属于它自己；`def obj.foo` 实际是往单例类里加方法。
2. **类也是对象**，类对象的类是 `Class`，`Class` 的父类是 `Module`，`Module` 的父类是 `Object`。
3. **`include` 把模块插到"类与父类之间"**，`prepend` 插到"类之前"（优先级更高），`extend` 把模块方法加到对象的单例类（即变成类方法）。

方法查找顺序：

```
obj 的单例类
  → prepend 的模块（后 prepend 的优先）
  → 自身类中定义的方法
  → include 的模块（后 include 的优先）
  → 父类（重复上述）
  → ... → Object → Object include 的 Kernel（模块）→ BasicObject
  → method_missing（最后兜底）
```

这条链解释了三个常见现象：

- **`prepend` 能覆盖本类方法**（做装饰器、埋点最干净的方式）；
- **`extend self`** 让模块方法同时可作为"模块方法"和"混入后的实例方法"调用；
- **父类方法被子类同名方法遮蔽**，想调父类必须 `super`（`super` 无括号表示透传全部参数，`super()` 表示不传参，这个区别是真 bug 来源）。

## 四、块 / Proc / Lambda

| | 块（block） | Proc | Lambda |
|---|---|---|---|
| 创建 | `{ }` / `do end` | `Proc.new {}` / `proc {}` | `lambda {}` / `->(){}` |
| 参数个数检查 | 宽松（多余丢弃、缺失为 nil） | 宽松 | **严格**（像方法） |
| `return` 语义 | 返回**所在方法** | 返回**所在方法**（在外层方法已返回后调用会 `LocalJumpError`） | 只返回 lambda 自身 |
| `arity` | — | 不严格 | 严格 |

两个易混点：

- `{}` 绑定到**最近的参数**，`do...end` 绑定到**最外层方法调用**：`foo bar { }` 与 `foo bar do end` 语义不同。
- 块是"隐式参数"（`yield` 调用），不是对象；要传递必须 `&blk` 显式转成 Proc。

## 五、模块与元编程

```ruby
module Trackable
  def self.included(base)
    base.extend(ClassMethods)     # 混入时同时加类方法
  end
  module ClassMethods
    def tracked; @tracked = true; end
  end
  def track; puts "#{self.class} tracked"; end
end

class Order
  include Trackable
  tracked
end
```

常用元编程手段（按"危险度"排序）：`define_method`（安全，能拿到闭包）→ `class_eval`/`instance_eval`（中）→ `method_missing` + `respond_to_missing?`（高，必须成对实现，否则 `respond_to?` 会撒谎）→ `Module#const_set` / `remove_method`（很高）。

## 六、内存与 GC

- **GC 算法**：标记-清除为主，2.1 起分代（minor/major），2.2 起增量标记，2.7 起可压缩（`GC.compact`）；3.4 起有**模块化 GC 接口**（MMTk 可选、实验）。
- **对象分配**：小对象在堆（heap page）上分配，`ObjectSpace` 可观测；字符串字面量每次求值都新建对象，除非文件头写 `# frozen_string_literal: true`（3.4 起未加 magic comment 的字面量是 chilled string：可变但一改就告警；全局默认冻结仍未开）。
- **常见泄漏源**：全局常量持有大对象、`Thread` 局部变量、闭包捕获、符号（2.2 起可被 GC，但 `to_sym` 滥用仍会撑大符号表）。
- **观测**：`GC.stat`、`ObjectSpace.count_objects`、`memory_profiler` gem。

## 七、并发：线程、GVL、Fiber、Ractor

| 机制 | 并行? | 适用 |
|---|---|---|
| Thread | MRI 下受 **GVL** 限制，CPU 密集**不并行**；IO 密集有效 | IO 并发（HTTP、DB） |
| Fiber | 协作式，需 `Fiber.yield`/`resume` 或 Fiber Scheduler | 高并发 IO（Falcon 等） |
| Ractor（3.0 实验，4.0 换 Port API） | 真并行，对象需可共享/拷贝 | CPU 密集（生态仍不成熟；4.0 删了 `yield`/`take`，改用 `Ractor::Port`） |
| 进程（fork / Puma workers） | 真并行 | Web 服务横向扩展的主流做法 |

**GVL 的准确定义**：MRI 用一个全局锁保证"同一时刻只有一个线程执行 Ruby 字节码"，但**在阻塞 IO、C 扩展释放 GVL 时会切走**。所以"Ruby 多线程没用"是错的，正确的是"Ruby 线程不能并行跑 CPU"。

JRuby、TruffleRuby 没有 GVL，能真并行——这也是选型时的分水岭。

## 八、工具链：Gem / Bundler / Rake

```bash
gem install rails                 # 装到当前 Ruby 的 gem 目录
bundle init                       # 生成 Gemfile
bundle add sidekiq                # 加依赖并写 Gemfile
bundle install                    # 按 Gemfile.lock 安装
bundle exec rails s               # 在依赖约束下运行（关键：隔离全局 gem）
bundle outdated                   # 看可升级项
rake -T                           # 列出任务
```

`Bundler` 解决的是"多项目依赖版本冲突"，等价于 Node 的 npm + lock、Python 的 poetry。**永远用 `bundle exec` 启动**，否则可能加载到全局 gem 的另一个版本。Ruby 4.0 随包带的是 **Bundler 4 / RubyGems 4**（4.0.3），`bundle` 的默认行为与 3.x 有差异（如 `bundle install` 默认走 frozen 检查的方向），迁移时要看 4.0 升级说明。

## 九、Rails 要点（速览）

完整内容见 `Ruby工程生态与框架实战.md`，这里只给结构：

```
app/
├── controllers/    # 接收请求，薄
├── models/         # ActiveRecord，业务与持久化
├── views/          # ERB/Slim 模板
├── jobs/           # ActiveJob（Rails 8 默认后端是 Solid Queue，不再是 Sidekiq）
└── services/       # 复杂业务（Rails 原生没有，社区惯例）
config/
├── routes.rb       # 路由（RESTful resources）
└── database.yml
db/migrate/         # 迁移，schema.rb 是最终真相
```

三条 Rails 心智：**约定优于配置**（表名 = 类名下划线复数）、**Fat Model 有上限**（复杂逻辑抽 Service/Object）、**N+1 是性能第一杀手**（`includes`/`preload`/`eager_load` 三选一，语义不同）。

Rails 8 的一条重要转向：**"NOBUILD + 自带全家桶"**——Solid Queue（任务）、Solid Cache（缓存）、Solid Cable（WebSocket）三者都走数据库，新项目默认不需要 Redis；资产管道默认换成 Propshaft；部署自带 Kamal 2 + Thruster。选型讨论要先知道这件事，否则容易按 Rails 7 的"必须配 Redis + Sidekiq + Webpacker"来讲。

## 十、十个高频坑

1. `super` 与 `super()` 的区别（透传全部参数 vs 不传参）。
2. `String#[]=`、`Array#sort!` 等"原地修改"方法没有 `!` 的版本也存在（`sort` 返回新数组），别假设 `!` 一定表示原地。
3. `nil.to_a == []`、`nil.to_s == ""`，导致"空值判断"经常被隐式吞掉。**4.0 起 `*nil` 不再隐式调 `nil.to_a`**（对齐 `**nil` 不调 `to_hash`），所以 `[*maybe_nil]` 这类写法新旧行为不同。
4. `Hash#each` 顺序在 1.9+ 是插入序，但不要依赖它做业务逻辑。
5. **裸 `rescue` 只捕获 `StandardError`**（不是"捕获一切"）：它会把 `NoMethodError`、`TypeError` 这类**代码 bug 一起吞掉**，所以真正的问题是"吞得太隐蔽"，不是"捕得太宽"。要拦信号/退出得显式写 `rescue Exception`（几乎总是错的）；正确做法是 rescue 具体异常类 + 记日志 + 视情况重抛。
6. 符号与字符串混用做 Hash 键（`{"a": 1}` vs `{a: 1}`），Rails 的 `HashWithIndifferentAccess` 只是缓解。
7. `Time.now` 受服务器时区影响，跨时区业务统一用 `Time.zone` / UTC 存储。
8. 类变量 `@@x` 在继承链上共享，子类改会污染父类——用 `class_attribute`。
9. 全局 `$LOAD_PATH` 污染导致加载了错误版本（用 Bundler 隔离）。
10. `method_missing` 未配 `respond_to_missing?`，导致 `respond_to?` 与行为不一致。

## 十一、深入路线

1. **原理**：`Ruby底层原理与大厂面试题库.md` —— 对象模型细节、IC（inline cache）与方法缓存、YARV 字节码、Fiber 调度、GC 调优、YJIT/ZJIT。
2. **框架与生态**：`Ruby工程生态与框架实战.md` —— Rack 生命周期、中间件、ActiveRecord 深水区、Solid 三件套与 Sidekiq、Hotwire/Propshaft、Puma/Kamal/Thruster 部署、RSpec 与诊断工具。
3. **旧笔记**：`RubyAndRails.md` —— 早期 Rails 提纲，已按 Rails 8 纠偏（`before_filter` 等 Rails 5 前的写法已标注）。
4. **对比阅读**：与 `language/python/Python底层原理与大厂面试题精讲.md` 对照看"动态语言的 GIL/GVL 与对象模型"两条不同路线；与 `language/java/JVM底层原理与国内大厂面试题库.md` 对照看"托管运行时的 GC 与 JIT"；与 `language/go/Go工程生态与框架实战.md` 对照看"Web 框架与部署模型的两种哲学"（Ruby 的线程池 vs Go 的 goroutine）。