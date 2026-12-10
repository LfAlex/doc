# Servlet 规范与 Tomcat 容器：从生命周期到一次请求的完整路径

> 定位：Java Web 的"地基"。Spring MVC 是建在 Servlet 之上的框架，不懂 Servlet 就解释不清 DispatcherServlet、Filter 顺序、异步请求、会话与线程池。
> 前置：`io/IOModel.md`（阻塞/非阻塞）、`thread/Java线程池底层原理与大厂面试题全解.md`（线程池语义）。

## 目录

- 第 1 章 Servlet 是什么：规范而不是实现
- 第 2 章 生命周期：从一个实例说起
- 第 3 章 为什么 Servlet 是单实例多线程：线程安全的所有坑
- 第 4 章 三大组件：Servlet / Filter / Listener
- 第 5 章 请求与响应：一次 HTTP 的完整旅程
- 第 6 章 会话管理：Cookie、URL 重写与分布式 Session
- 第 7 章 异步与非阻塞（3.0 / 3.1 的分水岭）
- 第 8 章 Tomcat 内部：Connector 与 Container
- 第 9 章 与 Spring MVC 的关系
- 第 10 章 面试题库（分级）
- 第 11 章 速查表与常见误区

## 第 1 章 Servlet 是什么：规范而不是实现

Servlet 是 **Jakarta EE（原 Java EE）的一套接口规范**，定义"容器如何调用你的代码"，不定义"容器怎么实现"。Tomcat、Jetty、Undertow、WebLogic 都是实现者。

规范给的是四件事：

1. 生命周期契约（谁 new、谁 init、谁 destroy）；
2. 请求/响应抽象（`HttpServletRequest` / `HttpServletResponse`）；
3. 组件装配（`web.xml` 与注解两种方式）；
4. 会话、过滤、监听、异步等横切能力。

**版本演进（选错版本会编译不过）**：

| 版本 | 年份 | 关键变化 | 包名 |
|---|---|---|---|
| Servlet 2.5 | 2006 | 注解尚未引入 | `javax.servlet` |
| Servlet 3.0 | 2009 | 注解配置、`ServletContainerInitializer`、异步 `AsyncContext`、可插拔（SPI） | `javax.servlet` |
| Servlet 3.1 | 2013 | 非阻塞 IO（`ReadListener`/`WriteListener`）、`changeSessionId` | `javax.servlet` |
| Servlet 4.0 | 2017 | HTTP/2、`PushBuilder`、`Mapping` 精确匹配 | `javax.servlet` |
| Servlet 5.0 | 2020 | **命名空间迁移到 `jakarta.servlet`**（Jakarta EE 9），API 本身几乎未变 | `jakarta.servlet` |
| Servlet 6.0 | 2022 | 移除部分过时 API、Cookie 属性增强（Jakarta EE 10） | `jakarta.servlet` |

**迁移最大的坑不是功能，是包名**：Spring Boot 3 / Tomcat 10 起全部用 `jakarta.*`，一个 `javax.servlet.Filter` 的旧依赖会导致 Filter 静默不生效（类型不匹配，容器根本不认）。

## 第 2 章 生命周期：从一个实例说起

```
容器启动
  → 加载 Servlet 类（ClassLoader）
  → 反射 new 一个实例（默认只 new 一次）
  → 调用 init(ServletConfig)（只一次）
  → 就绪，等待请求
请求到达
  → 为每个请求分配（或复用）线程
  → 调用 service(req, resp)
       → 按 method 分发到 doGet/doPost/doPut/doDelete
  → 写响应
容器关闭 / 应用卸载
  → destroy()（只一次）
  → 实例可被 GC
```

`init` 的时机由 `load-on-startup` 决定：

- 未配置或负数：**第一次请求时才初始化**（首次请求慢，且初始化异常会返回 404/500）；
- ≥ 0：容器启动时初始化，数值越小越早。生产上关键 Servlet 建议显式设为 1，把"首次请求抖动"提前到启动阶段。

`ServletConfig` 是"每个 Servlet 一份"（含 init-param），`ServletContext` 是"每个 Web 应用一份"（全局共享，可 `getAttribute` 传值、可动态注册 Servlet/Filter——这就是 Spring Boot 内嵌容器的注册路径）。

## 第 3 章 为什么 Servlet 是单实例多线程

规范要求容器**每个 Servlet 声明只维护一个实例**（`SingleThreadModel` 已被废弃，因为它靠"每请求一个实例"或"串行化"实现，代价是性能崩塌）。

于是所有成员变量都是共享状态，五类典型错误：

| 错误写法 | 后果 | 正确做法 |
|---|---|---|
| 成员变量 `int count++` | 丢失更新（非原子） | 用 `AtomicInteger`，或改局部变量 |
| 成员变量存 `request`/`user` | 用户 A 看到用户 B 的数据（最严重的安全事故） | 一律用方法参数或 `ThreadLocal`（并在 finally 里 remove） |
| 成员变量 `SimpleDateFormat` | 格式化结果错乱/异常（非线程安全） | `DateTimeFormatter`（不可变） |
| 成员变量缓存 `List` 并 `add` | `ConcurrentModificationException` | 用并发容器或加锁 |
| 静态可变状态 | 跨应用/热部署残留 | 避免静态可变字段 |

**判断口诀**：Servlet 里的成员变量只能是"初始化后不再变的配置"或"线程安全对象"，其余一切都必须是方法内局部变量。

## 第 4 章 三大组件：Servlet / Filter / Listener

**Filter**：在 Servlet 之前/之后插入处理链（`chain.doFilter` 前后各一段），常用于编码、鉴权、日志、压缩、XSS 过滤。

```java
public class AuthFilter implements Filter {
    @Override
    public void doFilter(ServletRequest req, ServletResponse resp, FilterChain chain)
            throws IOException, ServletException {
        HttpServletRequest r = (HttpServletRequest) req;
        if (r.getHeader("Authorization") == null) {
            ((HttpServletResponse) resp).sendError(401);
            return;                        // 不调 chain 即中断
        }
        chain.doFilter(req, resp);         // 放行
    }
}
```

**顺序问题**：`web.xml` 中按 `<filter-mapping>` 声明顺序执行；用 `@WebFilter` 注解时**顺序不确定**（取决于类扫描顺序），需要严格控制顺序就必须用 `web.xml` 或 Spring 的 `FilterRegistrationBean#setOrder`。

**Listener**：八类事件监听，最常用的三个：

| 监听器 | 时机 | 典型用途 |
|---|---|---|
| `ServletContextListener` | 应用启停 | 初始化连接池、加载配置、注册定时任务 |
| `HttpSessionListener` | 会话创建/销毁 | 在线人数统计、清理会话资源 |
| `ServletRequestListener` | 请求进入/结束 | 请求级上下文（traceId 绑定/解绑） |

## 第 5 章 请求与响应：一次 HTTP 的完整旅程

以 Tomcat 为例：

```
浏览器 TCP 连接
  → Connector（Acceptor 接收 → Poller 注册 → Worker 线程池处理）
  → 解析 HTTP 报文 → 构造 Request/Response 对象（门面模式）
  → Mapper 根据 URL 找到 Host → Context → Wrapper（Servlet）
  → 构建 FilterChain（按匹配顺序）
  → Filter... → Servlet.service()
  → 写 OutputBuffer → SocketChannel
  → 连接回收（keep-alive）或关闭
```

**请求参数的编码陷阱**：`request.setCharacterEncoding("UTF-8")` 必须在**第一次读取参数之前**调用，否则无效（参数解析后编码已固定）。GET 的 query string 编码由 Connector 的 `URIEncoding`（Tomcat 8 起默认 UTF-8）决定。

**响应提交（commit）语义**：一旦缓冲区被 flush（或超过 `bufferSize`），响应头就固定了，此时再 `sendRedirect` 会抛 `IllegalStateException`。这是"过滤器里后置改 header 失效"的根因。

## 第 6 章 会话管理

- 默认机制：容器生成 `JSESSIONID`，通过 `Set-Cookie: JSESSIONID=...; HttpOnly` 下发；
- 客户端禁用 Cookie 时容器回退到 **URL 重写**（`response.encodeURL()`），把 `;jsessionid=xxx` 拼进 URL——现代前端几乎不用，但排障时会看到；
- `HttpSession` 存的是**服务端对象**，集群下必须解决共享：粘性会话（简单但扩容不均衡）、`spring-session`（Redis 集中存）、会话复制（Tomcat Cluster，规模大时不可用）；
- 安全三件套：登录后 `changeSessionId()`（防会话固定）、`HttpOnly + Secure + SameSite`、设置 idle timeout。

## 第 7 章 异步与非阻塞（3.0 / 3.1 的分水岭）

**问题**：同步 Servlet 一个请求占一个线程直到响应完成。慢下游（调外部 API 3 秒）会把 Tomcat 的 200 个线程全部占满，新请求排队 → 超时雪崩。

**Servlet 3.0 异步**：

```java
AsyncContext ctx = request.startAsync();
ctx.setTimeout(30_000);
executor.submit(() -> {                  // 业务线程池（需自己提供）
    try {
        resp.getWriter().write(service.call());
    } finally {
        ctx.complete();                  // 必须调用，否则连接悬挂
    }
});
```

关键认知：**`startAsync` 只是把"容器线程"还给容器，不减少总并发压力**。真正的吞吐提升来自"业务线程池 + 下游异步客户端"的整体改造；如果业务线程池仍是阻塞的，只是把瓶颈从 Tomcat 线程挪到了自己的池。

**Servlet 3.1 非阻塞 IO**：`ServletInputStream.setReadListener` / `OutputStream.setWriteListener`，在**数据可读/可写**时才回调，一个线程可服务多个连接（真正的事件驱动）。代价是编程模型复杂（状态机），实际项目里多由 Netty/WebFlux 承担。

**选型判断**：IO 密集且下游支持异步 → WebFlux/Netty；遗留同步栈 + 少量慢接口 → Servlet 异步足够；CPU 密集 → 加线程没用，要加机器。

## 第 8 章 Tomcat 内部：Connector 与 Container

**两层结构**：

- **Connector**：负责网络（协议、编解码、线程池）。Tomcat 8.5+ 默认 `NIO`，可选 `NIO2`（真 AIO）、`APR`（本地库）。
- **Container**：负责"处理请求"的层级结构 `Engine → Host → Context → Wrapper`，`Wrapper` 就是单个 Servlet。

**线程池三个关键参数**（`server.xml` 的 Connector）：

| 参数 | 默认（Tomcat 8.5/9 NIO） | 含义 |
|---|---|---|
| `maxThreads` | 200 | 处理请求的最大工作线程数 |
| `acceptCount` | 100 | 全忙时等待队列长度（超过则拒绝连接） |
| `maxConnections` | 10000 | 同一时刻最大连接数（NIO 下连接可多于线程，靠 Poller 复用） |

**为什么 maxConnections 能远大于 maxThreads**：NIO 的 Poller 只把"有数据可读"的连接交给 Worker 线程，空闲 keep-alive 连接不占线程。这也解释了"连接数很高但 CPU 不高"是正常现象，不是泄漏。

`maxThreads` 的调优起点不是拍 500，而是：`线程数 ≈ 目标QPS × 平均响应时间(s)`。200 线程 × 平均 50ms → 理论 4000 QPS；若实际 RT 到 500ms，200 线程只能撑 400 QPS——这时该优化的是下游，不是加线程。

## 第 9 章 与 Spring MVC 的关系

**Spring MVC 就是把"一个 Servlet"用到极致**：`DispatcherServlet` 是唯一的 Servlet（前端控制器模式），其余都是普通 Bean。

一次请求在 Spring MVC 内部的路径：

```
DispatcherServlet.doDispatch()
  → HandlerMapping（找 handler + 拦截器链）
  → HandlerAdapter（适配调用，如 RequestMappingHandlerAdapter）
  → 参数解析（HandlerMethodArgumentResolver）
  → 业务方法
  → 返回值处理（HandlerMethodReturnValueHandler，@ResponseBody → HttpMessageConverter）
  → 异常解析（HandlerExceptionResolver）
  → ViewResolver（页面）或直接写响应（REST）
```

对应关系：Servlet 的 `Filter` ↔ Spring 的 `HandlerInterceptor`（前者在 Servlet 层，后者在 DispatcherServlet 内，**Filter 能改 request/response，Interceptor 只能看**）；`ServletContext` ↔ `WebApplicationContext` 的 Servlet 作用域。

## 第 10 章 面试题库（分级）

**★ 基础**

1. Servlet 生命周期？
   → 实例化（一次）→ `init`（一次）→ 多线程 `service` → `destroy`（一次）。默认首次请求才初始化，`load-on-startup` 可提前。

2. `forward` 与 `redirect` 的区别？
   → forward 是服务端内部转发，一次请求、URL 不变、可共享 request 属性；redirect 是返回 302 让浏览器重新请求，两次请求、URL 变、request 属性丢失。

**★★ 进阶**

3. Servlet 是线程安全的吗？
   → Servlet 实例本身不是线程安全的（单实例多线程）。安全性取决于是否使用共享可变状态；局部变量与不可变对象安全，成员变量必须加锁或用线程安全容器。

4. Filter 和 Interceptor 的区别，什么时候必须用 Filter？
   → Filter 属于 Servlet 规范，能包装/替换 request 和 response（改 body、改 header、统一编码），在 DispatcherServlet 之前执行；Interceptor 是 Spring MVC 的，能拿到 handler 信息但改不了请求对象。需要"改写请求体/响应体"（如 XSS 过滤、请求日志脱敏）必须用 Filter。

5. 为什么 `setCharacterEncoding` 有时不生效？
   → 必须在读取任何参数之前调用。一旦 `getParameter` 触发参数解析，编码就固化了。

**★★★ 深度**

6. Tomcat 的 200 线程被打满，怎么定位是不是线程泄漏？
   → `jstack` 看线程状态分布：大量 `WAITING` 在同一处（如 DB 连接池 `getConnection`）说明是下游阻塞而非泄漏；线程数持续增长不回落才是泄漏（看是否有未关闭的 `ExecutorService` 或 `AsyncContext.complete()` 漏调）。再配合 `ss -s` 看连接数与 TIME_WAIT。

7. Servlet 异步能提升吞吐吗？
   → 只有当"业务线程池 + 下游客户端"整体异步化时才提升。仅 `startAsync` 后仍在业务线程里阻塞调用，只是把瓶颈从容器线程池搬到自建池，总吞吐不变，还多了线程切换与上下文管理成本。

8. `javax.servlet` 换 `jakarta.servlet` 后 Filter 不生效，为什么？
   → Spring Boot 3 / Tomcat 10 用 `jakarta.servlet.Filter`。若自定义 Filter 仍 `implements javax.servlet.Filter`，它不满足容器的类型契约，注册时被忽略（或编译期就因依赖冲突报错），表现为"日志里没有任何该 Filter 的记录"。

## 第 11 章 速查表与常见误区

```java
// web.xml 与注解的等价写法
@WebServlet(urlPatterns = "/hello", loadOnStartup = 1)
public class HelloServlet extends HttpServlet {
    @Override protected void doGet(HttpServletRequest req, HttpServletResponse resp)
            throws IOException {
        resp.setContentType("text/plain;charset=UTF-8");
        resp.getWriter().write("hello");
    }
}
```

| 误区 | 纠正 |
|---|---|
| "Servlet 每个请求 new 一个" | 默认单实例；`SingleThreadModel` 才多实例，且已废弃 |
| "Filter 一定按注解顺序执行" | `@WebFilter` 无序，需 `web.xml` 或 `FilterRegistrationBean#setOrder` |
| "异步 Servlet 就不用线程池了" | 必须自备业务线程池；容器只负责"归还线程" |
| "maxThreads 越大越好" | 线程多了上下文切换与内存开销上升，且受下游容量约束 |
| "session 存大对象没关系" | 会话常被复制/序列化（Redis 存储），大对象直接拖垮性能 |