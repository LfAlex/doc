# Python 工程生态 · 框架与周边组件实战（选型 · 落地 · 面试）

> 定位：`Python底层原理与大厂面试题精讲.md` 讲的是**语言与运行时**（对象模型、引用计数与分代 GC、字节码与求值循环、GIL、dict/list 内核、描述符与 MRO、生成器与协程对象）。本篇讲**拿 Python 去干活的那一层**：WSGI/ASGI 两代网关协议、Flask/Django/FastAPI、SQLAlchemy 与迁移、任务队列、打包与依赖、测试与类型检查、性能诊断、部署模型。
>
> 两篇的边界是硬边界：本篇**不重复**引用计数、分代阈值、`ceval` 求值循环、GIL 切换机制，遇到这些给指针。被追问"底层"去那篇，被追问"你们项目怎么搭、坑在哪"看这篇。
>
> **版本基线**：CPython **3.11 – 3.15**（3.14 于 2025-10 发布，自由线程转正；3.15 于 2026-10 发布）。版本相关的结论都标注了出处（PEP 编号）。

## 目录

- 第一部分 生态地图：Python 在后端的位置
- 第二部分 WSGI 与 ASGI：两代网关协议决定一切
- 第三部分 三大 Web 框架：Flask / Django / FastAPI
- 第四部分 数据访问：SQLAlchemy 2.0、Django ORM、Alembic
- 第五部分 异步与任务队列：asyncio 边界、Celery / ARQ
- 第六部分 工程化：虚拟环境、依赖、打包、发布
- 第七部分 测试、类型与静态检查
- 第八部分 性能诊断与并发模型（含 3.14 自由线程）
- 第九部分 部署：gunicorn / uvicorn 的进程与协程模型
- 第十部分 生态向面试题库（36 题）
- 第十一部分 速查表与 7 天路径

---

# 第一部分 生态地图：Python 在后端的位置

## 1.1 Python 的三个战场

| 战场 | 代表 | Python 的优势 | 代价 |
|---|---|---|---|
| Web / API 服务 | Django、Flask、FastAPI | 开发速度、生态完整、AI 集成天然 | 单机吞吐低于 Go/Java，需靠多进程 |
| 数据 / AI | numpy、pandas、PyTorch | 事实标准，无替代 | 计算靠 C/Rust 扩展，纯 Python 循环很慢 |
| 运维 / 脚本 | Ansible、airflow、内部工具 | 胶水能力强 | 分发与依赖管理曾是痛点（uv 正在解决） |

**一句话结论**：Python 后端不是"性能选手"，是"**交付速度 + 生态密度**"选手。它的横向扩展靠**多进程 + 无状态**，纵向靠**把热路径下沉到 C 扩展**。

## 1.2 与 Go 生态的结构性差异（面试常被拿来对比）

| 维度 | Go | Python |
|---|---|---|
| 并发模型 | goroutine + netpoller（语言级） | 线程 + GIL / asyncio 单线程事件循环 |
| Web 协议 | net/http 一套 | **WSGI 与 ASGI 两套并存**，选错等于选错整个技术栈 |
| 部署单元 | 单二进制 | 解释器 + 虚拟环境 + 依赖树，镜像通常 300MB–1GB |
| 依赖管理 | go.mod（MVS） | 历史混乱，pyproject + lock 才刚统一 |
| 热路径优化 | 逃逸分析、内联 | C 扩展 / numpy 向量化 / Cython / Rust 扩展 |

**面试要点**：Python 的"生态问题"一半来自**历史包袱**（WSGI 时代的设计），一半来自**动态类型 + 运行时校验**（需要 pydantic 这类库补）。回答"Python 为什么慢"如果只说 GIL，是初级答案。

## 1.3 本篇知识地图

```
请求进来
  ├─ 网关协议：WSGI（同步）/ ASGI（异步）        （第二部分）
  ├─ 框架：Flask / Django / FastAPI              （第三部分）
  ├─ 数据层：SQLAlchemy 2.0 / Django ORM / Alembic（第四部分）
  ├─ 异步与队列：asyncio / Celery / ARQ          （第五部分）
  ├─ 交付层：venv / uv / poetry / pyproject       （第六部分）
  ├─ 质量层：pytest / mypy / pyright / ruff       （第七部分）
  └─ 运行层：py-spy / 多进程 / gunicorn / uvicorn （第八、九部分）
```

---

# 第二部分 WSGI 与 ASGI：两代网关协议决定一切

## 2.1 WSGI：一个函数签名统治了十五年

WSGI（PEP 3333）的接口只有一行：

```python
def application(environ: dict, start_response) -> Iterable[bytes]:
    start_response("200 OK", [("Content-Type", "text/plain")])
    return [b"hello"]
```

它规定了三件事，也限制了三件事：

| 规定 | 后果 |
|---|---|
| 应用是**同步可调用对象** | 一个请求必须占住一个线程/进程直到返回，无法在等待 IO 时让出 |
| 响应是**字节可迭代对象** | 支持流式，但**没有 WebSocket、没有服务端推送的标准位** |
| 每个请求一个 `environ` 字典 | 上下文靠 dict 传递，框架只能自己发明"请求上下文"（Flask 的 `request` 代理就是这么来的） |

**由此推出一条铁律**：WSGI 下想做"高并发 IO"，只有两条路——**多进程**（吃内存）或 **monkey patch 协程库**（gevent/eventlet，把 socket 换成非阻塞，靠 greenlet 切换）。后者是很多老项目的做法，也是坑的来源（C 扩展里的阻塞调用 patch 不到）。

## 2.2 ASGI：把"应用"改成协程 + 三个消息通道

```python
async def app(scope: dict, receive, send):
    # scope["type"] ∈ {"http", "websocket", "lifespan"}
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"hello"})
```

三个关键设计：

1. **`scope`**：连接级信息（method、path、headers、client），一次连接只解析一次；
2. **`receive` / `send`**：请求体与响应体都是**协程消息**，所以能"边收边发"，天然支持流式与 WebSocket；
3. **`lifespan`**：应用启动/关闭钩子，连接池、模型加载、后台任务的初始化和优雅退出都挂这里（这是 WSGI 完全没有的能力）。

| 能力 | WSGI | ASGI |
|---|---|---|
| 单进程并发 IO | 不行（除非 gevent） | 原生（事件循环） |
| WebSocket / SSE | 无标准 | `scope["type"]=="websocket"` |
| 流式响应 | 有，但会占住 worker | 原生 |
| 生命周期钩子 | 无（靠 atexit/信号） | `lifespan` |
| 生态成熟度 | 极成熟（Django 老版本、Flask、gunicorn sync） | 成熟（FastAPI、Django 4.1+、Starlette） |

## 2.3 最容易挂的一道题：ASGI 里调同步阻塞代码

```python
# 错误：async def 里调用同步 requests / 同步 DB 驱动
@app.get("/bad")
async def bad():
    r = requests.get("http://slow/api")   # 阻塞整个事件循环，所有并发请求一起卡住
    return r.json()

# 正确一：路由声明成 def，交给线程池
@app.get("/ok1")
def ok1():                                # FastAPI 会把 def 路由丢进 anyio 线程池
    return requests.get("http://slow/api").json()

# 正确二：保持 async，但换成异步客户端
@app.get("/ok2")
async def ok2():
    async with httpx.AsyncClient() as c:
        r = await c.get("http://slow/api")
    return r.json()
```

**机制**：事件循环是单线程的，`await` 之外的一切都是阻塞。同步调用不会"稍微慢一点"，而是**把整个 worker 的所有并发连接一起冻住**，表现为"QPS 断崖 + 所有接口 P99 同时飙高"。这是 Python 异步服务最典型的线上事故。

## 2.4 部署模型对照（选错协议 = 选错 worker）

| 应用 | 协议 | 服务器 | worker 模型 |
|---|---|---|---|
| Flask / Django（传统） | WSGI | gunicorn sync | 每 worker 一个进程，一次处理一个请求 |
| Flask + gevent | WSGI | gunicorn gevent | 每 worker 内 N 个 greenlet 协程 |
| Django 4.1+（async view） | ASGI | uvicorn / daphne | 每 worker 一个事件循环 |
| FastAPI / Starlette | ASGI | uvicorn（或 gunicorn + UvicornWorker） | 每 worker 一个事件循环 |

**一条经验公式**：`worker 数 ≈ CPU 核数`（CPU 密集）或 `2×核数+1`（IO 密集、同步模型）；ASGI 下 worker 数不必很多，因为单 worker 已能撑大量并发连接。

---

# 第三部分 三大 Web 框架

## 3.1 Flask：微框架的"上下文魔法"

### 3.1.1 三个上下文与代理对象

```python
from flask import Flask, request, g, current_app

app = Flask(__name__)

@app.route("/users/<int:uid>")
def get_user(uid):
    # request / g / current_app 都是"代理"（LocalProxy），
    # 实际指向当前线程（或协程）绑定的上下文对象
    return {"uid": uid, "ua": request.headers.get("User-Agent")}
```

三个上下文的生命周期：

| 对象 | 作用域 | 典型用途 | 坑 |
|---|---|---|---|
| `request` | 单个请求 | 取参数、header、body | 在后台线程里访问会报 `Working outside of request context` |
| `g` | 单个请求 | 请求内传值（当前用户、DB 连接） | 请求结束即销毁，不能跨请求 |
| `current_app` | 应用 | 读配置、拿扩展 | 多应用（工厂模式）时不要用全局 `app` |

**实现要点**：Flask 2.x 起基于 `contextvars`（早期是 thread-local）做上下文隔离，所以**在 `async` 视图或后台任务里，上下文不会自动跟着传到新线程/新任务**——要显式传值或用 `contextvars.copy_context()`。

### 3.1.2 async 视图只是"语法糖"

```python
@app.get("/async-demo")
async def demo():
    return "ok"
```

Flask 仍是 **WSGI 应用**，async 视图是通过 `asgiref.async_to_sync` 在一个事件循环里跑完的——**它不会提升并发**，只是让你能 `await` 一些异步库。要真并发，必须换 ASGI 框架。这条经常被拿来"考是否真懂"。

### 3.1.3 部署与常见坑

```bash
gunicorn -w 4 -k sync -b 0.0.0.0:8000 --timeout 30 --max-requests 1000 app:app
```

- `-w` 是**进程数**，每个进程独立解释器、独立内存（模型加载会 ×N，这是 Flask + 大模型服务内存爆炸的原因）；
- `--max-requests` 用于缓解长期运行的内存碎片/泄漏；
- `--preload` 可以省内存（fork 共享），但**在 fork 前建立的连接池/线程会被子进程继承，导致连接串用**——这是经典事故。

## 3.2 Django："全家桶"的代价与回报

### 3.2.1 请求链路

```
WSGI/ASGI handler → Middleware（洋葱，自上而下 pre / 自下而上 post）
  → URLconf 解析 → View（函数/类视图）→ ORM / Template → Response
                    ↑
              Signals（pre_save/post_save 等）
```

**中间件顺序决定行为**：`process_request` 从上到下，`process_response` 从下到上。把"认证"放在"日志"之后，日志里就没有 user；把 "GZip" 放在 "Session" 之前，压缩会失效。这是 Django 面试最爱问的细节。

### 3.2.2 ORM 的 N+1 与三种解法

```python
# N+1：1 次查订单 + N 次查用户
for o in Order.objects.all():
    print(o.user.name)

# ① select_related：SQL JOIN，适合 FK / OneToOne（单值关系）
orders = Order.objects.select_related("user").all()

# ② prefetch_related：两条 SQL + Python 侧拼装，适合 M2M / 反向外键（多值关系）
orders = Order.objects.prefetch_related("items").all()

# ③ 只取需要的列
orders = Order.objects.only("id", "amount")
```

判定规则与 GORM 的 `Joins` vs `Preload` 完全同构：**单值用 JOIN，多值用二次查询**（多值 JOIN 会笛卡尔放大）。

### 3.2.3 事务与连接

```python
from django.db import transaction

with transaction.atomic():          # 保存点（可嵌套，内层用 SAVEPOINT）
    Order.objects.create(...)
    raise ValueError("回滚")        # 异常退出即回滚
```

- Django 默认 **autocommit**，`atomic()` 才开事务；
- `CONN_MAX_AGE` 默认 **0**（每个请求结束关连接）——高并发下这是"连接建立开销"的主要来源，务必调大并配合 `CONN_HEALTH_CHECKS`；
- `select_for_update()` 要放在 `atomic()` 内，否则立即释放锁（等于没加）。

### 3.2.4 异步支持的真实边界

Django 4.1 起支持 async 视图与 async 中间件，但 **ORM 仍是同步的**：在 async 视图里查库要走 `sync_to_async`（或 `aget`/`acreate` 等异步包装），否则报 `SynchronousOnlyOperation`。这意味着"Django 的异步"更多是"能接 ASGI"，不是"全链路异步"。

## 3.3 FastAPI：类型即契约

### 3.3.1 三件套的协作

```
FastAPI  =  Starlette（ASGI 路由/中间件/WebSocket）
          +  Pydantic v2（请求/响应校验，Rust 内核）
          +  类型注解（生成 OpenAPI 与文档）
```

```python
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel, Field

class CreateUser(BaseModel):
    name: str = Field(min_length=2, max_length=32)
    age: int = Field(ge=0, le=150)

app = FastAPI()

def get_db():
    db = SessionLocal()
    try:
        yield db          # yield 依赖：请求结束后自动关闭
    finally:
        db.close()

@app.post("/users", response_model=CreateUser)
def create_user(payload: CreateUser, db=Depends(get_db)):
    ...
    return payload
```

### 3.3.2 五个必须知道的机制

| 机制 | 说明 | 坑 |
|---|---|---|
| `def` vs `async def` 路由 | `def` 会被丢进 **anyio 线程池**（默认 40 个令牌） | 线程池打满后，所有 `def` 路由一起排队，表现为"莫名其妙的延迟" |
| `Depends` 缓存 | 同一请求内相同依赖默认**只执行一次**（`use_cache=True`） | 想要每次新建要显式 `use_cache=False` |
| `yield` 依赖 | 请求结束执行 `finally`，用于关连接/回滚 | 依赖里 `raise` 的清理顺序与异常传播要测 |
| `response_model` | 出参二次校验 + 序列化 | 大响应体这里能吃掉 20%–30% 时间，可用 `response_model_exclude_unset` 或直接返回 `ORJSONResponse` |
| 中间件顺序 | `add_middleware` 是**后加的先执行**（栈） | CORS 必须在鉴权之前，否则 401 没有 CORS 头，前端只看到网络错误 |

### 3.3.3 Pydantic v2 的关键变化

- 核心用 **Rust** 实现（pydantic-core），校验比 v1 快数倍；
- `Config` 类 → `model_config = ConfigDict(...)`；
- `parse_obj` → `model_validate`；`.dict()` → `.model_dump()`；
- **v2 的 `BaseModel` 默认严格度更高**：`"123"` 转 `int` 仍允许（lax 模式），但 datetime/枚举的行为有变化，升级必须跑回归。

**延伸**：Python 3.14 起注解**默认延迟求值**（PEP 649/749），这对依赖"运行时读 `__annotations__`"的框架影响很大——Pydantic/FastAPI 已适配，但自研的"注解驱动"代码要检查是否假设了注解在定义时就已求值。

## 3.4 三框架选型表

| 维度 | Flask | Django | FastAPI |
|---|---|---|---|
| 协议 | WSGI（可 ASGI 适配） | WSGI + ASGI（4.1+） | ASGI |
| 自带能力 | 极少（路由 + 模板） | 全（ORM/Admin/迁移/认证/表单） | 中（校验/文档/DI，无 ORM） |
| 学习曲线 | 低 | 中（概念多） | 低（但要懂 async） |
| 适合 | 小服务、内部工具、ML 模型包装 | 内容型/后台型业务系统，CRUD 密集 | 高并发 API、AI 服务网关、对外 OpenAPI |
| 主要代价 | 生态要自己拼 | 重，异步不彻底 | 异步纪律要求高（一个阻塞调用毁全部） |
| 典型事故 | 上下文跨线程丢失 | N+1、连接不复用 | 事件循环被同步库阻塞 |

---

# 第四部分 数据访问

## 4.1 DB-API 与连接池：所有框架的底座

Python 的数据库访问都走 **PEP 249（DB-API 2.0）**：`connect() → cursor() → execute() → fetch*()`。框架只是在其上做封装。

**连接池的三个旋钮**（SQLAlchemy / Django 都有对应项）：

| 参数 | 含义 | 经验值 |
|---|---|---|
| `pool_size` | 常驻连接数 | 与 worker 数匹配，总连接数 < DB `max_connections` |
| `max_overflow` | 峰值可超出的临时连接 | 小一些，防止打爆 DB |
| `pool_recycle` | 连接最长存活（秒） | **必须小于 DB/中间件的 `wait_timeout`**，否则拿到死连接 |
| `pool_pre_ping` | 取连接前 ping 一次 | 生产建议开，代价是每取连接多一次往返 |

**最经典的坑**：`pool_size=5`、`max_overflow=10`（默认）、`workers=8`，**每 worker 峰值 15 条，合计 120 条**——已经超过 DB 上限 100，再来一个实例就彻底爆。注意：只按 `pool_size × workers = 40` 估算会**低估三倍**，因为 `max_overflow` 在高峰期是会被用满的。**连接数是"进程数 × (pool_size + max_overflow)"的乘积**，这是 Python 多进程模型下特有的算术，Go 单进程里不会遇到。

## 4.2 SQLAlchemy 2.0：Core 与 ORM 是两层

```python
from sqlalchemy import select, create_engine
from sqlalchemy.orm import Session, sessionmaker, selectinload

engine = create_engine(
    "postgresql+psycopg://user:pwd@host/db",
    pool_size=10, max_overflow=5, pool_recycle=1800, pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

# Core 风格（2.0 的统一写法）
with SessionLocal() as s:
    stmt = select(User).where(User.age > 18).order_by(User.id).limit(10)
    users = s.scalars(stmt).all()          # 不再用 session.query()
```

### 4.2.1 六个必知点

1. **`Session` 不是线程安全的**，一个请求一个 Session，绝不跨线程/跨协程共享；
2. **`expire_on_commit=False`**：默认提交后对象属性会过期，下次访问触发额外 SELECT（"提交后 N+1"），API 返回前序列化时最容易踩；
3. **懒加载 = N+1**：`user.orders` 在循环里访问就是 N 次查询，用 `selectinload`（多值）或 `joinedload`（单值）显式预加载；
4. **`autobegin`**：2.0 起首次执行语句即开启事务，`commit()` 才结束；长时间不提交会持锁；
5. **异步引擎**：`create_async_engine("postgresql+asyncpg://...")` + `AsyncSession`，**驱动必须是 async 的**（asyncpg/aiomysql），否则是"假异步"；
6. **`text()` 才写原生 SQL**，且必须用绑定参数（`:name`），字符串拼接等于 SQL 注入。

### 4.2.2 三种加载策略对照

| 策略 | SQL 条数 | 适用 | 风险 |
|---|---|---|---|
| 默认（lazy） | 1 + N | 单条记录详情 | 列表页必炸 |
| `joinedload` | 1（LEFT JOIN） | 单值关系（FK/O2O） | 多值关系会笛卡尔放大 |
| `selectinload` | 2（IN 批量） | 多值关系（1:N、M:N） | 数据量极大时 IN 列表过长 |

**与 Go 篇的对应关系**：`joinedload` ≈ GORM `Joins`，`selectinload` ≈ `Preload`。这个"单值 JOIN、多值二次查"的判据是跨语言的通用知识，面试答出来说明你真的调过 ORM。

## 4.3 Django ORM 与 SQLAlchemy 的取舍

| 维度 | Django ORM | SQLAlchemy |
|---|---|---|
| 绑定 | 只能在 Django 里用 | 独立，任何项目可用 |
| 迁移 | 内置 `makemigrations/migrate` | Alembic（独立） |
| 查询表达力 | 够用，复杂 SQL 要 `extra`/`RawSQL` | 强（CTE、窗口函数、`lateral` 都能表达） |
| 学习曲线 | 低 | 高（Core/ORM 两层概念） |
| 异步 | 4.1+ 部分支持 | 2.0 原生 async |

**结论**：整站用 Django 就吃它的 ORM（省迁移和 Admin）；只要 API、要复杂 SQL 或要跨框架复用，用 SQLAlchemy。

## 4.4 Alembic：自动生成只能当草稿

```bash
alembic revision --autogenerate -m "add user.email"
alembic upgrade head
```

`--autogenerate` **不可靠的四件事**（必须人工 review）：

1. **表/列改名**：会被识别成"删旧建新"，直接丢数据；
2. **类型变更**：部分类型（如 `VARCHAR` 长度）不检测；
3. **索引/约束的隐式变化**：命名约定不一致会反复生成 drop/create；
4. **数据迁移**：autogenerate 只生成 DDL，数据回填要手写 `op.execute`。

**生产纪律**：迁移文件进 Code Review；大表加索引用 `CREATE INDEX CONCURRENTLY`（PostgreSQL）；上线顺序是"先加列（可空）→ 回填 → 加约束"。

---

# 第五部分 异步与任务队列

## 5.1 asyncio 的边界（语言篇讲机制，这里讲用法纪律）

```python
import asyncio, httpx

async def fetch_all(urls):
    async with httpx.AsyncClient(timeout=5) as client:
        return await asyncio.gather(*(client.get(u) for u in urls))
```

四条纪律：

1. **不要在协程里做同步 IO/CPU 密集**——CPU 密集用 `asyncio.to_thread`（会释放 GIL 的 C 扩展）或 `ProcessPoolExecutor`；
2. **`gather` 默认不取消其他任务**：任一任务抛异常，其他继续跑；要"全有或全无"用 `TaskGroup`（3.11+），它会自动取消兄弟任务；
3. **`asyncio.run()` 一个进程只能在一个线程里调一次**，不要在 Celery task 里反复 `asyncio.run`；
4. **超时要显式设**：`asyncio.timeout(5)`（3.11+）包住整段，而不是只给单个请求设。

```python
# 3.11+ 的结构化并发
async with asyncio.TaskGroup() as tg:
    t1 = tg.create_task(fetch(a))
    t2 = tg.create_task(fetch(b))
# 任一失败 → 其余自动取消，异常以 ExceptionGroup 抛出
```

## 5.2 Celery：最常被"用错语义"的组件

```python
@app.task(bind=True, max_retries=3, acks_late=True)
def send_mail(self, uid):
    try:
        ...
    except Exception as exc:
        raise self.retry(exc=exc, countdown=2 ** self.request.retries)
```

| 概念 | 含义 | 坑 |
|---|---|---|
| broker / backend | 队列（Redis/RabbitMQ）/ 结果存储 | 用 Redis 当 broker 时，**可见性超时**（visibility_timeout）到了消息会重投 → 重复执行 |
| `acks_late=True` | 任务执行完才 ack | 提升可靠性，但**崩溃会重复执行**，必须幂等 |
| prefork pool | 多进程，每进程一个任务 | 内存不释放 → `--max-tasks-per-child` 定期回收 |
| `beat` | 定时调度 | 多实例只能起**一个** beat，否则重复触发 |
| 结果 backend | 存返回值 | 大多数场景不需要，存了反而积压内存 |

**核心认知**：Celery 是 **at-least-once**，不是 exactly-once。所有"发钱、发货、发券"的任务都必须带**幂等键**（唯一索引或去重表），这跟 Kafka 消费端是同一套工程纪律。

## 5.3 轻量替代：ARQ / RQ / Dramatiq

| 方案 | 特点 | 适合 |
|---|---|---|
| **ARQ** | 原生 asyncio，Redis 后端，轻 | FastAPI 项目、异步任务 |
| RQ | 简单，Redis，同步 | 小项目、脚本型任务 |
| Dramatiq | 中间件式，支持重试/限流 | 需要精细控制的中型项目 |
| Celery | 功能全、生态大、重 | 复杂编排（chord/chain/group）、已有体系 |

**选型建议**：新项目如果是全异步栈，优先 ARQ（心智负担小）；需要复杂工作流才上 Celery。

---

# 第六部分 工程化：环境、依赖、打包

## 6.1 虚拟环境：为什么必须有

```bash
python -m venv .venv && source .venv/bin/activate    # Linux/macOS
.\.venv\Scripts\Activate.ps1                          # Windows PowerShell
```

- 隔离的是 **site-packages**，不是解释器；
- **不要**在容器里再套一层 venv（镜像里直接装到系统 site-packages 更简单），但**要固定基础镜像的 Python 版本**；
- `python -m venv` 优于 `virtualenv` 的场景：无额外依赖；`virtualenv` 更快、支持老 Python。

## 6.2 依赖管理四代演进

| 代 | 工具 | 解决的问题 | 遗留问题 |
|---|---|---|---|
| 1 | `requirements.txt` + `pip freeze` | 能装 | 无锁文件语义、无依赖分组、解析慢 |
| 2 | pip-tools（`pip-compile`） | 生成完全固定的锁 | 需要两步、体验割裂 |
| 3 | Poetry / PDM | `pyproject.toml` + lock + 分组 | 解析慢、虚拟环境管理各自一套 |
| 4 | **uv**（Rust，Astral） | 极快的解析与安装、锁文件、Python 版本管理、pip 兼容接口 | 生态仍在迁移中，团队需要统一 |

**`pyproject.toml` 是现在的唯一入口**（PEP 518/621）：

```toml
[project]
name = "order-service"
requires-python = ">=3.11"
dependencies = ["fastapi>=0.115", "sqlalchemy>=2.0", "pydantic>=2.7"]

[project.optional-dependencies]
dev = ["pytest", "pytest-asyncio", "ruff", "mypy"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

三个必须知道的点：

1. **`requires-python` 决定解析结果**：同一份依赖在 3.11 与 3.13 下可能装出不同版本（因为 marker 与 wheel 可用性不同）；
2. **锁文件必须提交**，且要在 CI 里用 `--frozen`/`--locked` 安装，否则"本地能跑、线上装出另一个版本"；
3. **wheel 与 sdist 的区别**：有 C 扩展的包如果没有对应平台的 wheel，会在安装时现场编译（需要 gcc、头文件），这是"本地装不上/镜像构建失败"的头号原因。

## 6.3 打包与发布

```bash
python -m build                 # 生成 dist/*.whl 与 *.tar.gz
twine upload dist/*             # 发布到 PyPI
pip install -e .                # 可编辑安装（开发用）
```

- 包名（PyPI 上）与 import 名可以不同（`pip install python-dateutil` → `import dateutil`），这是新人最容易困惑的点；
- 内部包用私有 index（`--index-url`）或 `[tool.uv.sources]` 指向 git/本地路径。

## 6.4 容器化：镜像瘦身的三招

```dockerfile
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["gunicorn", "-w", "4", "-k", "uvicorn.workers.UvicornWorker", "app:app", "-b", "0.0.0.0:8000"]
```

1. **`PYTHONUNBUFFERED=1`**：否则日志被缓冲，容器里看不到实时输出（排查事故时的第一坑）；
2. **多阶段构建**：编译 C 扩展的 gcc/头文件留在 builder 阶段，运行时镜像只拷 `site-packages`；
3. **不要把 `.venv` 拷进镜像**：路径写死会导致 `ImportError`，在目标镜像里重装。

---

# 第七部分 测试、类型与静态检查

## 7.1 pytest：fixture 的作用域是核心考点

```python
import pytest

@pytest.fixture(scope="session")
def engine():
    eng = create_engine(TEST_DSN)
    yield eng
    eng.dispose()                      # 会话级清理只跑一次

@pytest.fixture
def session(engine):
    with Session(engine) as s:
        yield s
        s.rollback()                   # 每个用例回滚，保证隔离

@pytest.mark.parametrize("age,ok", [(0, True), (18, True), (151, False)])
def test_age(age, ok):
    assert validate_age(age) is ok
```

| 概念 | 要点 |
|---|---|
| `scope` | `function`（默认）/`class`/`module`/`session`，**作用域越大越要注意状态污染** |
| `conftest.py` | 就近生效的共享 fixture，不要做成"全局大杂烩" |
| `monkeypatch` | 改环境变量、改属性，自动回滚 |
| `tmp_path` | 临时目录，自动清理 |
| `pytest-asyncio` | `asyncio_mode = "auto"` 后 async 测试不用逐个加 marker |
| `pytest-xdist` | `-n auto` 并行；**要求测试彼此独立**，共享 DB 会互相踩 |

**mock 的黄金法则**：`patch` 的是"**被使用的位置**"，不是"定义的位置"。

```python
# app/service.py 里是 from app.client import fetch
# 所以要 patch app.service.fetch，而不是 app.client.fetch
with patch("app.service.fetch", return_value={"ok": 1}):
    ...
```

## 7.2 类型系统：mypy 与 pyright 的分工

| | mypy | pyright（Pylance 内核） |
|---|---|---|
| 实现 | Python | TypeScript/Node |
| 速度 | 慢 | 快 |
| 严格度 | 可配置，`--strict` | 默认更严，`strict` 模式 |
| 生态 | 老牌，插件多（Django/SQLAlchemy） | VS Code 默认，CI 可用 `pyright` |

```python
from typing import Protocol, TypeVar, ParamSpec

class Repo(Protocol):                 # 结构化子类型：不需要继承
    def get(self, uid: int) -> dict: ...

P = ParamSpec("P")
R = TypeVar("R")

def retry(fn: Callable[P, R]) -> Callable[P, R]:   # 保留原函数签名
    ...
```

三个高频考点：

1. **`Protocol` vs 抽象基类**：Protocol 是"鸭子类型的静态版"，不要求显式继承；
2. **`ParamSpec` 解决装饰器丢签名**的问题（`*args, **kwargs` 会丢掉类型）；
3. **运行时不做类型检查**：注解只是元数据，`isinstance` 不能用于 `list[int]`（要用 `list` 或 `typing.get_origin`）。

**3.14 的变化**：PEP 649/749 让注解**延迟求值**，解决了前向引用与循环导入的老问题，但也意味着"定义时读 `__annotations__`"的代码行为会变。

## 7.3 ruff：一个工具替掉四个

```toml
[tool.ruff]
line-length = 100
[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM", "RUF"]
```

- Rust 实现，比 flake8 + isort + 部分 black 快一到两个数量级；
- `I` = import 排序，`UP` = pyupgrade（自动升级老写法），`B` = bugbear（常见陷阱）；
- 格式化用 `ruff format`（black 兼容风格），团队不要再同时挂 black + isort + flake8。

---

# 第八部分 性能诊断与并发模型

## 8.1 三种 profiler，各管一段

| 工具 | 原理 | 适合 | 代价 |
|---|---|---|---|
| `cProfile` | 函数级插桩 | 本地定位热点函数 | 2–5 倍开销，改变时序 |
| `py-spy` | 采样（读进程栈，**无需改代码**） | **生产环境** attach | 需 ptrace 权限（容器要 `SYS_PTRACE`） |
| `scalene` | 采样，CPU+内存+GPU | 找"内存暴涨 + CPU 热点" | 依赖较多 |
| `tracemalloc` | 分配点追踪 | 定位内存增长来源 | 开销大，短时开启 |

```bash
py-spy top --pid 1234                 # 实时看哪个函数在烧 CPU
py-spy record -o profile.svg --pid 1234 --duration 30
python -X importtime app.py           # 启动慢？看 import 耗时排名
```

**启动慢的三大原因**（Python 特有，Go 没有）：import 链过长、`pkg_resources` 类元数据扫描、模型/配置在模块顶层加载。3.15 的 PEP 810 显式惰性导入就是冲这个来的。

## 8.2 并发模型选择表（面试必问）

| 场景 | 方案 | 原因 |
|---|---|---|
| IO 密集（HTTP/DB） | asyncio 或线程池 | 等待时释放 GIL / 切换协程 |
| CPU 密集（纯 Python） | **多进程** | GIL 限制，线程无收益 |
| CPU 密集（numpy/科学计算） | 线程即可 | C 扩展内部释放 GIL |
| 混合 | 进程池 + 每进程内协程 | 两层并行，注意连接数乘积 |
| 3.14+ 自由线程 | 线程（需 `cp314t` 生态） | 真正的多核并行，但要评估 5–10% 单线程损失 |

## 8.3 自由线程（PEP 703 / 779）：现状与影响

| 版本 | 状态 | 关键数据 |
|---|---|---|
| 3.13 | 实验（`--disable-gil` 构建） | 单线程开销 25%–40% |
| **3.14** | **官方支持（PEP 779）** | 单线程开销降到 **5%–10%**（特化解释器在自由线程下也启用了） |
| 3.15 | 自由线程构建有了 **stable ABI（abi3t，PEP 803）** | 一个 wheel 可服务自由线程解释器，减少 `cpXYZ` + `cpXYZt` 双发 |

**生态现实**：能不能用，取决于你的依赖有没有发布 `cp314t`/`cp315t` wheel。用 `pip download --only-binary :all:` 试一下就知道。**面试答法**：方向明确，但"改一行配置就多核并行"是错的——C 扩展要重编译、性能特征要重测、第三方库的线程安全假设要重新审视。

## 8.4 子解释器（3.12 PEP 684 / 3.14 PEP 734）

- 每个子解释器有**独立的 GIL**（3.12+），可在同进程内真正并行；
- **3.14 起进入标准库**（`concurrent.interpreters`），不再需要用 C API 手搓；
- 限制：跨解释器共享对象必须可序列化，C 扩展要支持"多阶段初始化"。

这是"比多进程省内存、比线程更隔离"的第三条路，云函数/多租户场景值得关注。

---

# 第九部分 部署：进程与协程的两种世界观

## 9.1 gunicorn worker 类型

| worker | 模型 | 单 worker 并发 | 适合 |
|---|---|---|---|
| `sync` | 一请求一线程（阻塞） | 1 | 简单、稳定、Django/Flask 默认 |
| `gevent` / `eventlet` | greenlet 协程 | 数百（受连接数限制） | 老项目 IO 密集，但 monkey patch 有雷 |
| `uvicorn.workers.UvicornWorker` | asyncio 事件循环 | 数百–数千 | ASGI 应用（FastAPI/Django ASGI） |
| `gthread` | 线程池 | 线程数 | 少量并发 + 同步代码 |

## 9.2 uvicorn 自己跑多进程

```bash
uvicorn app:app --host 0.0.0.0 --port 8000 --workers 4
```

- `--workers` 用**进程派生**，每个 worker 一个事件循环；
- `--reload` 只用于开发（会额外起 watcher 进程，性能差且不稳定）；
- 生产上 gunicorn + UvicornWorker 与 uvicorn `--workers` 二选一，**不要叠加**（否则进程数翻倍，连接数乘积爆炸）。

## 9.3 优雅退出与健康检查

```python
@app.on_event("shutdown")          # 老写法；新写法用 lifespan
async def _shutdown():
    await engine.dispose()          # 关连接池，避免 DB 侧残留
```

三个必做项（与 Go 篇的 `Shutdown` 三不管同构）：

1. **接 SIGTERM**：gunicorn/uvicorn 会先停止接收新连接，再等在途请求，超时后强杀（`--graceful-timeout`）；
2. **关资源**：连接池、Kafka consumer、定时任务；
3. **健康检查分两种**：`/healthz`（进程活着）与 `/readyz`（依赖可用），K8s 的 liveness 用前者、readiness 用后者——把 liveness 做成"查 DB"，DB 抖动会把整个 Pod 全杀掉重启，这是最经典的自伤配置。

## 9.4 容器里的 Python 三件事

- **PID 1 与信号**：`CMD ["gunicorn", ...]` 用 exec 形式，否则信号到不了应用，优雅退出失效；
- **内存**：Python 进程 RSS 只涨不落是常态（arena/碎片），`--max-requests` 或定期重启是工程手段；
- **时区与编码**：`TZ` 环境变量 + `PYTHONUTF8=1`（3.15 起 UTF-8 已是默认，PEP 686）。

---

# 第十部分 生态向面试题库（36 题）

> 只覆盖"框架与工程"维度。语言运行时（引用计数、分代 GC、字节码、GIL 切换、描述符、MRO）在 `Python底层原理与大厂面试题精讲.md`，不重复。

## 10.1 协议与 Web（Q1–Q6）

### Q1 WSGI 和 ASGI 的本质区别？★★★

WSGI 是**同步可调用对象**协议（`app(environ, start_response) -> iterable[bytes]`），一个请求独占一个线程/进程直到返回，且没有 WebSocket 与生命周期钩子的标准位。ASGI 是**协程 + 三个消息通道**（`scope`/`receive`/`send`），支持 WebSocket、流式、`lifespan`，单进程可并发大量 IO。选型上：WSGI 生态成熟、调试简单；ASGI 并发高但对"不能有阻塞调用"的纪律要求极高。

### Q2 为什么 ASGI 里一个同步 `requests.get` 会让整个服务卡住？★★★

事件循环是单线程的，`await` 之外的一切都是阻塞。同步 HTTP 调用会把该 worker 的所有并发连接一起冻住，现象是"所有接口 P99 同时飙高、QPS 断崖"，而不是"这个接口慢一点"。解法：路由声明成 `def`（交给线程池）、换 `httpx.AsyncClient`、或用 `asyncio.to_thread` 包一层。Go 里没有这个问题，因为每个请求一个 goroutine。

### Q3 Flask 的 `request` 为什么在后台线程里会报 `Working outside of request context`？★★☆

`request` 是 `LocalProxy`，指向当前上下文绑定的对象，上下文存在 `contextvars`（早期 thread-local）里。新起线程/任务不会继承上下文，所以代理找不到目标。要传值就显式传参，或用 `contextvars.copy_context().run(...)`。这也是 Flask 不适合"请求内起后台线程"的原因。

### Q4 Flask 的 `async def` 视图能提升并发吗？★★☆

不能。Flask 是 WSGI 应用，async 视图通过 `asgiref.async_to_sync` 在内部事件循环里跑完再返回，本质仍是"一个请求占一个 worker"。它只让你能调用异步库，不改变并发模型。要真并发必须换成 ASGI 框架（FastAPI/Starlette/Django ASGI）。

### Q5 gunicorn 的 `--preload` 有什么风险？★★☆

preload 让 master 先加载应用再 fork，能共享内存、加快启动。但如果应用在**模块顶层**建立了连接池、线程、文件句柄或事件循环，fork 后所有子进程会**共享同一批 socket/连接**，导致请求串包、事务互相污染。规则：preload 时只加载只读资源（常量、模型权重），连接类资源必须在 worker 启动钩子里建。

### Q6 健康检查为什么要分 liveness 和 readiness？★★☆

liveness 判断"进程是否需要重启"，只应检查进程自身（能响应 HTTP 即可）；readiness 判断"能否接流量"，才去检查 DB/Redis/下游。把 DB 检查放进 liveness，DB 抖动会让 K8s 杀掉所有 Pod 并同时重启，形成雪崩。这是跨语言通用的运维常识，但 Python 项目（尤其用现成模板）踩得最多。

## 10.2 框架（Q7–Q12）

### Q7 Django 中间件的执行顺序？★★☆

请求阶段从上到下（`process_request`/`__call__` 的 pre 部分），响应阶段从下到上（post 部分），异常阶段也是从下到上。所以：认证中间件要放在需要 user 的逻辑**之前**；GZip 要放在 session/cookie 处理**之后**；CORS 要放在最外层（否则错误响应没有 CORS 头，前端只看到网络错误）。

### Q8 `select_related` 和 `prefetch_related` 怎么选？★★★

`select_related` 用 SQL JOIN，只能用于**单值关系**（FK/OneToOne）；`prefetch_related` 用第二条 SQL + Python 侧拼装，适合**多值关系**（M2M、反向外键），因为 JOIN 会把主表行数放大（笛卡尔积），`limit` 语义也会错。判据：**单值 JOIN、多值二次查**，与 SQLAlchemy 的 `joinedload`/`selectinload`、GORM 的 `Joins`/`Preload` 完全一致。

### Q9 Django 的 `CONN_MAX_AGE` 默认值有什么问题？★★☆

默认 0，意味着每个请求结束就关闭数据库连接，高并发下连接建立（TCP + 认证）开销占比很高。生产应设成几分钟（小于 DB `wait_timeout`），并开启连接健康检查；同时注意"进程数 × 池大小"不要超过 DB 的 `max_connections`。

### Q10 FastAPI 里 `def` 和 `async def` 路由有什么区别？★★★

`async def` 直接在事件循环里执行，任何阻塞调用都会卡死整个 worker；`def` 会被丢进 anyio 线程池（默认约 40 个令牌）执行，阻塞只占用一个线程。选择标准：**能全异步（异步驱动 + 异步客户端）就用 `async def`；有一处同步依赖（同步 DB 驱动、`requests`、本地文件大 IO）就用 `def`**，混用会产生"线程池打满后所有 def 路由排队"的隐蔽故障。

### Q11 `Depends` 的缓存机制是什么？★★☆

同一个请求内，相同的依赖（同一 callable + 相同参数）默认只执行一次（`use_cache=True`），结果复用——这让"取当前用户"这类依赖不会重复查库。需要每次新建（如每次开新 Session）时显式 `use_cache=False`。另外用 `yield` 的依赖，`finally` 里的清理一定会在响应后执行。

### Q12 Pydantic v1 升 v2 要注意什么？★★☆

`Config` → `model_config = ConfigDict(...)`；`parse_obj`/`.dict()` → `model_validate`/`.model_dump()`；`validator` → `field_validator`；核心换成 Rust，**校验失败的报错结构与文案都变了**（前端如果解析错误信息要同步改）；部分宽松转换变严（枚举、datetime）。升级必须跑全量接口回归，不能只看单测。

## 10.3 数据（Q13–Q18）

### Q13 ORM 的 N+1 是怎么产生的？怎么系统性避免？★★★

懒加载：访问关联属性时才发 SQL，循环里访问就是 N 次。系统性避免：①列表接口一律显式预加载（`selectinload`/`prefetch_related`）；②在测试里断言 SQL 条数（SQLAlchemy 的 `before_cursor_execute` 事件、Django 的 `assertNumQueries`）；③慢查询日志里看到"同一条 SQL 执行几百次"就是这个。**这是 ORM 性能问题的第一大类，跨语言通用。**

### Q14 `Session` 为什么不能跨线程/跨协程共享？★★☆

`Session` 持有 identity map、事务状态、连接，本身**不是线程安全的**；跨线程共享会出现"一个线程 commit 了另一个线程的对象"这类脏状态。规则：一个请求一个 Session，用依赖注入管理生命周期；异步下用 `AsyncSession` 且**同一 Session 不能并发使用**（要并发就开多个 Session）。

### Q15 `expire_on_commit=True`（默认）会带来什么？★★☆

commit 后对象属性过期，下次访问会**再发一次 SELECT**（"提交后 N+1"）。API 序列化响应时最容易踩：提交完返回对象，序列化每个字段都触发查询。常见做法是 `expire_on_commit=False`，或 commit 后用 `refresh()` 显式刷新需要的字段。

### Q16 Alembic autogenerate 有哪些识别不了的情况？★★☆

表/列**改名**（会被当成删+建，丢数据）、部分**类型变更**、索引/约束的命名变化（导致反复 drop/create）、以及**数据迁移**（autogenerate 只生成 DDL）。所以它只能当草稿：迁移文件必须人工 review，数据回填手写 `op.execute`，大表加索引用 `CONCURRENTLY`。

### Q17 连接池大小怎么算？★★★

先算总连接数：`实例数 × worker 进程数 × (pool_size + max_overflow)`，必须小于 DB `max_connections` 并留 20% 余量。再看单查询耗时：`需要的连接数 ≈ QPS × 平均查询耗时(s)`。最后设 `pool_recycle` 小于 DB/中间件的空闲断连时间，开 `pool_pre_ping`。Python 的多进程模型让这个乘法比 Go 更容易算错。

### Q18 SQLAlchemy 的 `joinedload` 用在多值关系上会怎样？★★☆

生成一条带 JOIN 的 SQL，主表行被**笛卡尔放大**：一个订单 10 个明细，订单字段重复 10 次；`limit 10` 变成"10 行明细"而不是"10 个订单"，分页直接错。多值关系必须用 `selectinload`（第二条 IN 查询）。这是 ORM 分页错误的经典来源。

## 10.4 异步与任务队列（Q19–Q24）

### Q19 `asyncio.gather` 和 `TaskGroup` 有什么区别？★★☆

`gather` 默认"一个失败不影响其他"（`return_exceptions=False` 时抛出第一个异常，但其余任务仍在跑）；`TaskGroup`（3.11+）是结构化并发：任一任务失败会**自动取消兄弟任务**，并以 `ExceptionGroup` 汇总抛出。需要"要么全成功要么全取消"时用 TaskGroup；需要"尽最大努力全部执行"用 gather。

### Q20 Celery 为什么保证不了"只执行一次"？★★★

Celery 的语义是 **at-least-once**：worker 执行完但 ack 前崩溃，消息会被重投（`acks_late=True` 时更明显）；Redis 作为 broker 时 `visibility_timeout` 到期也会重投。所以"发钱/发货"类任务必须**幂等**：唯一业务键 + 数据库唯一索引/去重表，或状态机（只允许 `pending → paid` 单向流转）。

### Q21 同一个 Celery 任务为什么会重复执行两遍（不是重试）？★★☆

常见原因：①`visibility_timeout` 小于任务执行时间（Redis broker），消息被认为丢失而重投；②开启了多个 `beat` 实例，定时任务被触发多次；③worker 被 OOM 杀掉，未 ack 的消息重投。排查看 broker 里的 `unacked` 与任务执行时长分布。

### Q22 在 Celery task 里调用 `asyncio.run()` 有什么问题？★★☆

`asyncio.run()` 每次创建并销毁一个新事件循环，**同一线程不能嵌套/重复创建**（在已有循环的上下文里会报错）；且大量短命循环会拖慢性能、破坏连接池复用。正确做法：为 task 维护一个常驻循环（或改用 ARQ 这类原生异步队列）。

### Q23 ARQ 和 Celery 怎么选？★★☆

ARQ 是 asyncio 原生、Redis 后端、代码量小，适合 FastAPI 这类全异步栈的"发邮件/跑异步任务"场景；Celery 胜在编排能力（chain/group/chord）、多 broker 支持、生态与运维经验。**判断标准**：需要复杂工作流或已有 Celery 体系就用 Celery，否则 ARQ 心智负担低得多。

### Q24 为什么"异步服务里用同步 DB 驱动"是最坏组合？★★★

异步框架的并发全靠事件循环，同步驱动会阻塞循环；如果为了绕开又用线程池（`def` 路由 + `sync_to_async`），并发上限就退化成线程池大小（默认 40），且线程切换有开销。要么全异步（asyncpg/aiomysql + AsyncSession），要么老实做多进程 + 同步栈，**不要"半异步"**——这是最容易被性能测试打脸的结构。

## 10.5 工程化（Q25–Q30）

### Q25 `pyproject.toml` 和 `requirements.txt` 的关系？★★☆

`pyproject.toml` 是**项目元数据与依赖声明**（PEP 621），`requirements.txt` 是**具体环境的固定清单**（pip 的锁）。现代做法：`pyproject.toml` 声明直接依赖 + 生成锁文件（uv.lock/poetry.lock/pip-compile 输出），CI 用 `--locked/--frozen` 安装，保证"本地=线上"。

### Q26 为什么 `pip install` 有时会现场编译半小时？★★★

因为目标平台没有匹配的 **wheel**（PyPI 上只有源码包），pip 只能下载 sdist 现场编译，需要编译器与头文件（如 `python3-dev`、`libpq-dev`）。表现：镜像构建慢、CI 偶发失败、`error: command 'gcc' failed`。解法：固定 `--only-binary=:all:` 提前暴露问题、用 `slim` 之外的 builder 阶段装编译依赖、或选纯 Python 的替代库。

### Q27 虚拟环境隔离的是什么？容器里还需要 venv 吗？★★☆

隔离的是 `site-packages` 与入口脚本，**不隔离解释器本身**。容器里通常不需要 venv（镜像本身就是隔离边界），直接装到系统路径更简单；但**基础镜像的 Python 版本必须固定**（`python:3.12-slim` 而不是 `python:slim`），否则重建镜像可能换大版本。

### Q28 `uv` 相比 Poetry 解决了什么？★★☆

主要是**速度与统一**：Rust 实现的解析/下载/安装快一到两个数量级；同时管 Python 版本、虚拟环境、锁文件、pip 兼容接口，一个工具替代 pyenv + poetry + pip-tools 的组合。代价是生态仍在迁移，团队要统一（否则"你用 uv 我用 poetry"会生成两份锁文件，互相打脸）。

### Q29 为什么必须提交锁文件？★★★

依赖解析是**非确定性**的：同一份声明在不同时间、不同 Python 版本、不同平台可能解析出不同版本（新版本发布、yanked、marker 差异）。不锁就会出现"本地能跑、线上 ImportError"。锁文件 + CI 里 `--locked` 是唯一可靠的做法，和 Go 的 `go.sum`、Node 的 lockfile 是同一个道理。

### Q30 内部包怎么分发？★★☆

三条路：私有 index（devpi/Artifactory/Nexus，`--index-url`）、git 依赖（`pip install git+ssh://...@tag`，必须锁 tag/commit）、本地路径（`[tool.uv.sources]` 或 `-e ./pkg`）。**不要**用"拷贝目录 + sys.path"的方式，那是技术债的起点。

## 10.6 性能与部署（Q31–Q36）

### Q31 线上 CPU 100%，怎么定位到函数？★★★

`py-spy top --pid <pid>`（采样，无需改代码、可 attach 生产进程）先看热点函数；需要火焰图就 `py-spy record -o out.svg`。容器里 attach 需要 `SYS_PTRACE` 权限。不要在线上跑 `cProfile`（2–5 倍开销，会直接把服务压垮）。若怀疑是启动/import 问题，用 `python -X importtime`。

### Q32 Python 服务内存只涨不落，是泄漏吗？★★☆

不一定是。CPython 的内存分配器（pymalloc arena）与对象碎片会让 RSS 长期不回落，即使对象已释放。判断方法：`tracemalloc` 看 Python 层分配是否持续增长；若 Python 层稳定而 RSS 涨，多为碎片/C 扩展缓存；若两者都涨，才是真泄漏（常见于全局缓存无上限、`lru_cache` 无 `maxsize`、循环引用带 `__del__`）。工程手段：`--max-requests` 定期回收 worker。

### Q33 多进程 + 连接池，最容易算错什么？★★★

**连接数乘积**：`实例数 × worker 数 × (pool_size + max_overflow)`。Python 的多进程模型下，进程数往往被设成 `2×CPU+1`，连接数很容易翻十倍，把 DB 打满（报 `too many connections`），然后所有服务一起雪崩。正确做法：先定 DB 的连接预算，再倒推每个 worker 的池大小，并给 `max_overflow` 留小值。

### Q34 3.14 的自由线程意味着"Python 能多核并行了"吗？★★★

方向对，但不是免费的。3.14（PEP 779）把自由线程从"实验"变成"官方支持"，单线程开销从 3.13 的 25%–40% 降到 **5%–10%**，但：①要用自由线程构建（`cp314t`），②所有 C 扩展必须重新编译并提供该 ABI 的 wheel，③线程安全假设要重新审视，④GIL 时代的"原子性直觉"（如 `list.append`）不再成立。所以它是"新增一种选择"，不是"替换 GIL"。

### Q35 gunicorn 的 worker 数怎么定？★★☆

同步模型：CPU 密集用 `核数`，IO 密集用 `2×核数+1`（经验值，因为同步 worker 一次只能处理一个请求）。ASGI 模型：单 worker 已能撑大量并发连接，worker 数接近核数即可，主要目的是"利用多核 + 故障隔离"。**极限是内存**：每个 worker 都是独立进程，加载模型的服务要按内存倒推 worker 数。

### Q36 为什么 Python 服务"重启一次就好了"，反复出现？★★☆

典型是**进程内状态累积**：内存碎片、全局缓存增长、连接/文件描述符泄漏、C 扩展内部缓存。治标：`--max-requests` / `--max-tasks-per-child` 定期回收；治本：给缓存设上限（`lru_cache(maxsize=...)`）、确保连接/文件用 `with` 关闭、用 `tracemalloc` + `py-spy` 找到增长源。**"重启解决"是信号，不是方案。**

---

# 第十一部分 速查表与 7 天路径

## 11.1 一页速查

| 场景 | 首选 | 关键动作 |
|---|---|---|
| 内部工具 / 小 API | Flask | 别用 async 视图，worker 数按内存定 |
| 内容型业务系统 | Django | `select_related`/`prefetch_related`、`CONN_MAX_AGE` |
| 对外高并发 API | FastAPI | 全异步链路，禁同步库；`def` 路由只用于同步依赖 |
| ORM | SQLAlchemy 2.0（独立）/ Django ORM（整站） | `select()` 新风格、`selectinload`、`expire_on_commit=False` |
| 迁移 | Alembic | autogenerate 只当草稿，必须 review |
| 任务队列 | 全异步栈 ARQ；复杂编排 Celery | 幂等键是硬要求 |
| 依赖 | uv / Poetry + lock | lock 提交，CI `--locked` |
| 测试 | pytest + pytest-asyncio | fixture scope、SQL 条数断言 |
| 类型 | mypy 或 pyright（二选一，别两个都挂） | `Protocol`、`ParamSpec` |
| Lint/Format | ruff（lint + format） | 替掉 flake8/isort/black |
| 生产诊断 | py-spy（CPU）、tracemalloc（内存） | 容器需 `SYS_PTRACE` |
| 部署 | gunicorn（WSGI）/ uvicorn（ASGI） | 二选一，别叠加；exec 形式启动 |

## 11.2 七天路径

| 天 | 内容 | 自检标准 |
|---|---|---|
| D1 | WSGI vs ASGI、worker 模型 | 能说清"为什么 ASGI 里同步调用会卡死整个 worker" |
| D2 | Flask 上下文 + Django 中间件顺序 | 能画出请求链路与上下文生命周期 |
| D3 | FastAPI 三件套 + `def`/`async def` | 能解释线程池打满的现象与修法 |
| D4 | ORM N+1 + 加载策略 + 连接池算术 | 能算"实例×worker×pool"并说明为何会打爆 DB |
| D5 | Celery 语义 + ARQ 选型 | 能说清 at-least-once 与幂等设计 |
| D6 | 打包/依赖/镜像 | 能解释"现场编译"与"锁文件"两件事 |
| D7 | 性能诊断 + 3.14 自由线程 | 能答 Q31、Q34、Q36 三题 |

## 11.3 用项目讲生态的三句话

> "服务用 FastAPI，全链路异步，同步库一律丢线程池或换异步客户端，因为一个阻塞调用会把整个 worker 冻住；数据层 SQLAlchemy 2.0 + asyncpg，列表接口全部 `selectinload`，并在测试里断言 SQL 条数，避免 N+1；任务用 ARQ，所有消费逻辑带幂等键，因为队列语义是 at-least-once；部署 4 个 uvicorn worker，连接池按'实例×worker×pool'倒推，确保不超 DB 上限。"

---

## 附：本篇与其他文档的边界

| 想查 | 去哪 |
|---|---|
| 引用计数、分代 GC、`ceval`、GIL 切换、字节码特化 | `Python底层原理与大厂面试题精讲.md` |
| dict/list 内核实现、描述符、MRO、生成器对象 | 同上（第 6、8、9 章） |
| Redis 缓存三大问题、分布式锁 | `repo/nosql/redis` 第 8 章 |
| 分布式事务、消息语义、一致性 | `freamwork/分布式系统知识全景…` |
| Django/Flask 之外的容器与编排 | `docker&k8s/` |
| Go 侧的等价知识（做对比用） | `language/go/Go工程生态与框架实战.md` |