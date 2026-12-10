# Spring 架构总览与启动链路

> 定位：源码阅读的入口页。图在下面，链路在文中；IoC/AOP/事务/MVC 的逐行源码在 `freamwork/Spring底层原理与面试题精讲.md`（506KB）。
> 方法参考：`SourceCode/Read Source.md` 的"问题域 → 模型 → 架构 → 实现 → 改进"范式。

## 一、架构图

![](spring架构图.png)

读图抓四个分层：

| 层 | 组成 | 承担什么 |
|---|---|---|
| **Core Container** | `Beans`、`Core`、`Context`、`Expression(SpEL)` | Bean 的定义、创建、装配、生命周期 |
| **AOP & Instrumentation** | `AOP`、`Aspects`、`Instrument` | 横切逻辑织入（代理）、类加载期增强 |
| **Data Access** | `JDBC`、`ORM`、`OXM`、`JMS`、`Transaction` | 事务抽象、模板方法、异常转译 |
| **Web** | `Web`、`WebMVC`、`WebFlux`、`WebSocket` | 前端控制器、参数绑定、视图/响应式栈 |

一句话：**Spring 的核心不是"功能多"，而是"用一套 Bean 生命周期把所有横切能力（事务、AOP、MVC、缓存、异步）挂到同一个扩展点上"**。

## 二、IoC 容器启动的十二步

`AbstractApplicationContext#refresh()` 是整个框架的心脏，顺序不能乱：

| # | 方法 | 作用（出错时的症状） |
|---|---|---|
| 1 | `prepareRefresh` | 记录启动时间、校验必需属性（启动即失败，通常是占位符未解析） |
| 2 | `obtainFreshBeanFactory` | 创建/获取 `DefaultListableBeanFactory`，加载 BeanDefinition（XML/注解） |
| 3 | `prepareBeanFactory` | 注册 `ApplicationContextAwareProcessor` 等内置依赖 |
| 4 | `postProcessBeanFactory` | 子类扩展点（Web 容器在此注册 request/session 作用域） |
| 5 | `invokeBeanFactoryPostProcessors` | 执行 `BeanFactoryPostProcessor`，**`ConfigurationClassPostProcessor` 在这里解析 `@Configuration/@ComponentScan/@Bean`** |
| 6 | `registerBeanPostProcessors` | 注册 `BeanPostProcessor`（AOP 自动代理、`@Autowired` 注入都靠它） |
| 7 | `initMessageSource` | 国际化 |
| 8 | `initApplicationEventMulticaster` | 事件广播器 |
| 9 | `onRefresh` | 子类初始化特殊 Bean（`WebSocket`、Tomcat 内嵌容器在此启动） |
| 10 | `registerListeners` | 注册监听器并发出早期事件 |
| 11 | `finishBeanFactoryInitialization` | **实例化所有非懒加载单例**（最耗时的一步） |
| 12 | `finishRefresh` | 发布 `ContextRefreshedEvent`、启动 `LifecycleProcessor` |

**第 5 步与第 6 步的区别是最高频的面试点**：`BeanFactoryPostProcessor` 操作的是**BeanDefinition（图纸）**，此时 Bean 还没创建；`BeanPostProcessor` 操作的是**Bean 实例**，在创建过程中回调。搞反了就会出现"想在 BFPP 里拿 Bean 却拿到 null"。

## 三、单个 Bean 的生命周期

```
BeanDefinition
  → 推断构造器 → 实例化（反射 / Supplier / 工厂方法）
  → 属性填充（populateBean，处理 @Autowired/@Value）
  → Aware 回调（BeanNameAware → BeanFactoryAware → ApplicationContextAware）
  → BeanPostProcessor#postProcessBeforeInitialization
  → @PostConstruct → InitializingBean#afterPropertiesSet → init-method
  → BeanPostProcessor#postProcessAfterInitialization   ← AOP 代理在这里生成
  → 使用
  → @PreDestroy → DisposableBean#destroy → destroy-method
```

**AOP 代理为什么在 `postProcessAfterInitialization`**：必须在原始对象完成初始化后再包一层，否则代理对象拿不到初始化后的状态；同时保证"注入到别处的就是这个代理"。

## 四、循环依赖与三级缓存

只有**单例 + 字段/Setter 注入**能解决，构造器注入的循环依赖必然报错。

| 缓存 | 内容 | 作用 |
|---|---|---|
| `singletonObjects`（一级） | 完整 Bean | 正常获取 |
| `earlySingletonObjects`（二级） | 提前暴露的"半成品" | 避免重复创建代理 |
| `singletonFactories`（三级） | `ObjectFactory`（可产出早期引用/代理） | 让 AOP 与循环依赖共存 |

流程：A 实例化后先把 `ObjectFactory` 放进三级缓存 → 填充属性时发现依赖 B → 创建 B → B 依赖 A，从三级缓存取到 A 的早期引用（若 A 需要 AOP，此处就生成代理）→ B 完成 → A 完成。

**为什么需要三级而不是两级**：若只有两级，就必须在实例化后立刻决定"是否生成代理"，但此时还没走到 `postProcessAfterInitialization`，无法确定是否需要代理；用工厂延迟到"真的被依赖"时才决定，既保证代理唯一，又避免所有 Bean 都提前代理。

Spring Boot 2.6 起默认 `spring.main.allow-circular-references=false`，这是官方态度：**循环依赖是设计问题，不要靠容器兜底**。

## 五、AOP：两种代理与失效场景

| 代理 | 条件 | 机制 |
|---|---|---|
| JDK 动态代理 | 目标实现了接口（默认） | `Proxy.newProxyInstance`，基于接口生成 |
| CGLIB | 无接口，或 `proxyTargetClass=true` | 生成子类字节码，**无法代理 final 方法与 private 方法** |

**自调用失效**：`this.method()` 不走代理，切面不生效。三种解法：注入自身（`@Lazy` 打破循环）、`AopContext.currentProxy()`（需 `exposeProxy=true`）、拆分到另一个 Bean。

同类问题在 `@Transactional`、`@Async`、`@Cacheable` 上完全一致——它们都是代理驱动的。

## 六、Spring MVC 的九大组件

`DispatcherServlet#doDispatch` 的调用链：

```
HandlerMapping（找 handler + 拦截器）
  → HandlerAdapter（适配调用）
  → HandlerMethodArgumentResolver（参数解析，@RequestBody → HttpMessageConverter）
  → 业务方法
  → HandlerMethodReturnValueHandler（@ResponseBody → 写响应）
  → HandlerExceptionResolver（异常 → 响应）
  → ViewResolver（视图名 → View）
```

九大组件：`MultipartResolver`、`LocaleResolver`、`ThemeResolver`、`HandlerMapping`、`HandlerAdapter`、`HandlerExceptionResolver`、`RequestToViewNameTranslator`、`ViewResolver`、`FlashMapManager`。

## 七、Spring Boot 的三块拼图

1. **自动配置**：`@SpringBootApplication` = `@SpringBootConfiguration` + `@EnableAutoConfiguration` + `@ComponentScan`；`@EnableAutoConfiguration` 通过 `AutoConfigurationImportSelector` 读取 `META-INF/spring/org.springframework.boot.autoconfigure.AutoConfiguration.imports`（Boot 2.7+ 取代 `spring.factories`），再按 `@ConditionalOnClass/@ConditionalOnMissingBean` 过滤。
2. **起步依赖**：`spring-boot-starter-*` 只是依赖聚合，不含代码。
3. **内嵌容器**：`ServletWebServerFactory` 在 `onRefresh` 阶段创建 Tomcat/Jetty/Undertow，`DispatcherServlet` 由 `DispatcherServletAutoConfiguration` 注册。

**自动配置的覆盖规则**：用户定义的 Bean 优先（`@ConditionalOnMissingBean`），所以"自定义一个 `DataSource` 就能顶掉默认的"。

## 八、阅读源码的四条建议

1. **先跑起来再读**：开 `logging.level.org.springframework=debug`，看 Bean 定义与代理生成的真实日志。
2. **抓住 refresh 十二步**：任何"Bean 什么时候被创建/代理/初始化"的问题，都能在这张表里定位。
3. **按扩展点反向读**：想知道事务怎么做，就从 `@EnableTransactionManagement` 导入的 `ProxyTransactionManagementConfiguration` 反查，而不是从 `refresh` 顺读。
4. **看版本差异**：Spring 5→6 的 `jakarta.*` 迁移、Boot 2.6 的循环依赖默认关闭、Boot 3 的 AOT/GraalVM 支持，都会让老笔记失效。

## 九、面试速答

1. **BeanFactory 与 ApplicationContext 的区别** → 前者是"Bean 工厂"（懒加载、基础 DI），后者是"容器"（预实例化单例、事件、国际化、资源加载、AOP 集成）。`ApplicationContext` 内部持有一个 `BeanFactory`。
2. **`@Autowired` 与 `@Resource` 的区别** → 前者按类型（Spring 提供，`required=false` 可空），后者按名称（JSR-250，名称找不到再按类型）。
3. **单例 Bean 线程安全吗** → 容器不保证。无状态 Bean 安全；有状态必须自行同步或用原型/ThreadLocal。
4. **`@Transactional` 什么情况下失效** → 自调用、非 public 方法（CGLIB 代理限制）、异常被 catch 未抛出、异常类型不在 `rollbackFor` 内（默认只回滚 `RuntimeException`/`Error`）、多数据源未指定事务管理器。