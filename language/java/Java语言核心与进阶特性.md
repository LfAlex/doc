# Java 语言核心与进阶特性：语义 · 陷阱 · 面试口径

> **定位**：`language/java/` 下原有两份——`JVM底层原理` 讲"字节码怎么跑"，`Java集合框架` 讲"容器怎么实现"。**语言本身**（泛型、反射、代理、注解、字符串、equals 契约、序列化、异常、Stream、新特性）一直没有成篇的文档，而这一层恰恰是"写代码时每天都在用、面试一问就露怯"的部分。
> **边界**：本文只讲**语言语义与 API 行为**，不重复 JVM 的类加载/GC/内存模型，不重复集合的扩容与红黑树，不重复 JUC 的 AQS。
> **约定**：所有行为以 **Java 17 + HotSpot** 为准，涉及版本差异处会明确标注。

## 目录

1. 对象与引用：语言层的内存语义
2. String：不可变、常量池与拼接的真实开销
3. equals / hashCode 契约：一个错误能让 HashMap 彻底失效
4. 泛型：类型擦除的四个证据与 PECS
5. 反射：能力边界、性能与"框架为什么离不开它"
6. 动态代理：JDK Proxy 与 CGLIB 的分水岭
7. 注解：保留策略、APT 与 Lombok 的真相
8. 枚举：本质是一个 final 类
9. 异常：checked 之争、try-with-resources 与 finally 的坑
10. 序列化：serialVersionUID、transient 与反序列化漏洞
11. 深浅拷贝：clone 的契约与三种深拷贝
12. NIO：Buffer 三属性与 Selector
13. Lambda 与 Stream：惰性求值、并行流的陷阱
14. Optional：正确用法与四种反模式
15. Java 8 → 21：必须知道的语言演进
16. 面试高频 20 问 + 速查表

## 0. 与已有文档的分工

| 问题 | 去哪看 |
|---|---|
| `new Object()` 在堆里怎么布局、对象头 Mark Word | `JVM底层原理` |
| `HashMap` 扩容、树化阈值 8/64 | `Java集合框架` |
| `synchronized` 锁升级、`volatile` 内存屏障 | `synchronized` / `volatile` 两篇 |
| 线程池参数、AQS | `Java线程池` / `JUC` |
| `epoll`、零拷贝、page cache | `base/IO.md`、`io/` 目录 |
| **泛型擦除、反射、代理、注解、String、equals、序列化** | **本文** |

---

# 第 1 章 对象与引用：语言层的内存语义

## 1.1 四种引用：不是"强弱"的形容词，是 GC 的四种处理策略

| 引用类型 | 回收时机 | 典型用途 | 代码 |
|---|---|---|---|
| **强引用** | 只要可达就不回收 | 默认 | `Object o = new Object()` |
| **软引用** | 内存不足时回收 | 本地缓存（图片/大对象） | `new SoftReference<>(obj)` |
| **弱引用** | 下次 GC 必回收 | `ThreadLocalMap` 的 key、`WeakHashMap` | `new WeakReference<>(obj)` |
| **虚引用** | 回收时收到通知 | 直接内存回收（`Cleaner`）、资源释放 | `new PhantomReference<>(obj, queue)` |

```java
// 软引用的标准用法：缓存 + 引用队列清理
SoftReference<byte[]> ref = new SoftReference<>(new byte[1024]);
byte[] data = ref.get();          // 可能为 null（已被回收）
if (data == null) { data = reload(); ref = new SoftReference<>(data); }
```

> **面试口径**："软引用适合做内存敏感缓存，但现代工程更常用 Caffeine 的 `softValues()` 或直接上 Redis——软引用的问题是回收时机由 GC 决定，不可控。"

## 1.2 final 的三个位置，三种语义

| 修饰对象 | 语义 | 关键点 |
|---|---|---|
| final 类 | 不可被继承 | `String`、`Integer` 都是 final |
| final 方法 | 不可被重写 | 早期利于内联，现代 JIT 靠"去虚化"已不依赖它 |
| final 字段 | 只能赋值一次 | **`final` + 安全发布才能保证其他线程看到正确值**（JMM 语义） |

```java
// final 字段的 JMM 保证：构造器内写 final 字段，不会重排序到构造器之外
class Safe {
    private final int x;
    Safe(int x) { this.x = x; }   // 别的线程拿到引用时，x 一定已可见
}
```

> **易错点**：`final` 只保证"引用不变"，不保证"对象内容不变"——`final List<String> list` 仍可 `add`。

## 1.3 不可变对象：四条纪律

```java
public final class Money {                 // ① 类 final，禁止子类破坏
    private final long cents;              // ② 字段 final
    private final String currency;
    public Money(long cents, String currency) {
        this.cents = cents;
        this.currency = Objects.requireNonNull(currency);   // ③ 构造时校验
    }
    public Money plus(Money o) { return new Money(cents + o.cents, currency); }  // ④ 返回新对象
    // 不含任何 setter
}
```

不可变带来的三个好处：**天然线程安全、可安全做 HashMap 的 key、可自由缓存/共享**。`String`、`Integer`、`LocalDate`、`BigDecimal` 都是这个范式。

> **坑**：`BigDecimal` 不可变但 `equals` 比较**标度**——`new BigDecimal("1.0").equals(new BigDecimal("1.00"))` 是 `false`，要用 `compareTo`。

---

# 第 2 章 String：不可变、常量池与拼接的真实开销

## 2.1 为什么 String 必须不可变

四个理由，面试按顺序说：

1. **字符串常量池可以安全共享**：若可变，`String a = "abc"; String b = "abc";` 两个变量指向同一对象，改 `a` 就改了 `b`。
2. **hashCode 可以缓存**：`String` 内部有 `hash` 字段，首次计算后缓存；可变则每次都要重算，且作为 key 会失效。
3. **线程安全**：不可变对象天然可并发读。
4. **安全性**：类名、URL、SQL、文件路径都以 String 传递；可变就能被中途篡改（典型：`Class.forName` 前改类名）。

## 2.2 常量池与 intern

```java
String a = "abc";              // 常量池（JDK 7 起在堆中）
String b = "abc";              // 复用常量池对象
String c = new String("abc");  // 堆上新对象（若池中已有 "abc"，只创建 1 个对象）
System.out.println(a == b);    // true
System.out.println(a == c);    // false
System.out.println(a == c.intern());  // true —— intern 返回池中引用
```

**对象个数题**：`new String("abc")` 创建几个对象？——若池中已有 `"abc"`，只创建 **1 个**（堆上的 String）；若没有，创建 **2 个**（池中字面量 + 堆对象）。这是面试爱考的"半对半错"题，答案要带条件。

## 2.3 拼接：三种写法，三种代价

```java
// ① 编译期常量折叠：直接变成一个常量 "ab"
String s1 = "a" + "b";

// ② 循环内 + ：javac 会优化为 StringBuilder（JDK 8），但每次循环仍新建
String s2 = "";
for (int i = 0; i < n; i++) s2 += i;      // O(n²)

// ③ 显式 StringBuilder：O(n)
StringBuilder sb = new StringBuilder();
for (int i = 0; i < n; i++) sb.append(i);
```

| 版本 | `+` 的实现 |
|---|---|
| JDK 8 | 每次拼接 `new StringBuilder().append(a).append(b).toString()` |
| JDK 9+ | `invokedynamic` + `StringConcatFactory`，按参数类型生成最优拼接（可能用 `String.join` 或直接数组拷贝），**循环内仍是 O(n²)** |

> **结论**：单次拼接用 `+` 可读性最好；**循环内必须 `StringBuilder`**。JDK 9 的优化只降低了常数，没改变复杂度。

## 2.4 substring 的内存泄漏（历史坑，但要会说）

- **JDK 6**：`substring` 共享原 `char[]`，只改 `offset/count`。截取一个超长字符串的前 2 个字符，仍持有整个数组 → 泄漏。
- **JDK 7+**：`substring` 会 `Arrays.copyOfRange` 复制，不再共享。
- **现代答案**："JDK 7 已修复；若在老系统上遇到，用 `new String(s.substring(...))` 强制复制。"

## 2.5 编码：`char` 不是"一个字符"

Java 的 `char` 是 **UTF-16 code unit**，占 2 字节；一个 emoji（如 😀，U+1F600）需要**两个 char**（代理对）。

```java
String emoji = "😀";
System.out.println(emoji.length());              // 2 —— 不是 1
System.out.println(emoji.codePointCount(0, emoji.length()));  // 1 —— 这才是"字符数"
```

> **工程结论**：做字数限制/截断时必须用 `codePointCount` / `offsetByCodePoints`，否则会把 emoji 截成半个（出现乱码方块）。

---

# 第 3 章 equals / hashCode 契约

## 3.1 五条契约

1. 自反：`x.equals(x)` 为 true。
2. 对称：`x.equals(y)` ⟺ `y.equals(x)`。
3. 传递：`x=y`、`y=z` → `x=z`。
4. 一致：对象未变时，多次调用结果不变。
5. **`equals` 相等 → `hashCode` 必须相等**；`hashCode` 相等不要求 `equals` 相等（哈希冲突）。

## 3.2 为什么必须成对重写

`HashMap` 的查找是两步：**先按 `hashCode` 定位桶，再在桶内用 `equals` 比较**。只重写 `equals` 不重写 `hashCode`：

```java
class User {
    String name;
    User(String name) { this.name = name; }
    @Override public boolean equals(Object o) {
        return o instanceof User && Objects.equals(name, ((User) o).name);
    }
    // 忘记重写 hashCode → 两个 "张三" 落进不同桶
}
Map<User, Integer> map = new HashMap<>();
map.put(new User("张三"), 1);
System.out.println(map.get(new User("张三")));   // null，不是 1
```

## 3.3 标准写法

```java
@Override
public boolean equals(Object o) {
    if (this == o) return true;                       // ① 快速路径
    if (o == null || getClass() != o.getClass()) return false;   // ② 类型（instanceof 会在子类场景破坏对称性）
    User u = (User) o;
    return Objects.equals(name, u.name) && age == u.age;
}
@Override
public int hashCode() {
    return Objects.hash(name, age);   // 内部：31 * result + (e == null ? 0 : e.hashCode())
}
```

**为什么是 31**：奇质数（减少碰撞）、`31 * i == (i << 5) - i` 可被 JIT 优化成移位减法、经验值（JDK 作者在 Effective Java 中说明过）。

**用 record 可以免写**：`record User(String name, int age) {}` 自动生成 `equals/hashCode/toString`，且语义正确。

## 3.4 三个高频陷阱

1. **可变对象做 key**：`map.put(user, 1)` 之后改了 `user.name` → `hashCode` 变了 → 再也 `get` 不到（连 `remove` 都删不掉）。**key 必须不可变**。
2. **`instanceof` vs `getClass`**：用 `instanceof` 时，子类可能与父类"相等"，破坏对称性；`getClass` 更严格，但会破坏"父类集合里放子类"的多态语义。**优先 `getClass`**（Effective Java 建议）。
3. **`Objects.equals` 的坑**：`Objects.equals(1, 1L)` 为 false（`Integer.equals(Long)` 直接返回 false），自动装箱下的类型不一致会导致"明明相等却不相等"。

---

# 第 4 章 泛型：类型擦除的四个证据与 PECS

## 4.1 擦除的证据（面试先给证据，再讲结论）

```java
List<String> a = new ArrayList<>();
List<Integer> b = new ArrayList<>();
System.out.println(a.getClass() == b.getClass());   // true —— 运行时都是 ArrayList

// 证据 2：不能 new T[]
class Box<T> { T[] arr = new T[10]; }               // 编译错误：generic array creation

// 证据 3：不能对泛型做 instanceof
if (o instanceof List<String>) {}                   // 编译错误

// 证据 4：静态成员不能用类级类型参数
class Box<T> { static T value; }                    // 编译错误
```

擦除规则：`T`（无界）→ `Object`；`T extends Number` → `Number`；`List<T>` → `List`（原始类型）。**泛型是编译期的类型检查 + 编译期插入的强制转换**，运行时不存在。

## 4.2 桥方法：擦除后多态的补丁

```java
class Node<T> { public void set(T t) {} }
class MyNode extends Node<Integer> {
    @Override public void set(Integer t) {}   // 源码里的重写
}
```

擦除后父类方法是 `set(Object)`，子类是 `set(Integer)` —— 参数不同，**根本不是重写**，多态会失效。javac 于是自动生成一个桥方法：

```java
// 编译器生成的桥方法（javap 可见）
public void set(Object t) { this.set((Integer) t); }
```

> **面试加分**：桥方法也是"泛型擦除导致的 `ClassCastException` 出现在你没写强转的地方"的原因。

## 4.3 通配符与 PECS

```java
List<? extends Number> producer = new ArrayList<Integer>();  // 上界：只能读
Number n = producer.get(0);        // ✅ 读出来是 Number
// producer.add(1);                 // ❌ 编译错误：不知道具体是 Integer 还是 Double

List<? super Integer> consumer = new ArrayList<Number>();    // 下界：只能写
consumer.add(1);                   // ✅ 写入 Integer 安全
// Integer i = consumer.get(0);     // ❌ 只能读成 Object
```

**PECS = Producer Extends, Consumer Super**：

| 场景 | 写法 | 例子 |
|---|---|---|
| 只读取（生产者） | `? extends T` | `Collections.max(Collection<? extends T>)` |
| 只写入（消费者） | `? super T` | `List<? super T>.add()`、`Collections.copy` |
| 既读又写 | 不要用通配符 | 直接用 `T` |

## 4.4 泛型不变性：`List<Object>` 不是 `List<String>` 的父类

```java
List<Object> lo = new ArrayList<String>();   // 编译错误
Object[] arr = new String[1];                // ✅ 数组协变
arr[0] = 1;                                  // 运行时 ArrayStoreException
```

**为什么数组协变而泛型不变**：数组在运行时知道自己的元素类型（`String[]` 的 `getClass()` 是 `String[]`），可以检查；泛型被擦除后运行时不知道元素类型，只能在编译期禁止，否则 `lo.add(1)` 会污染 `List<String>`。

## 4.5 反射绕过擦除（框架的常用手段）

```java
List<Integer> list = new ArrayList<>();
list.getClass().getMethod("add", Object.class).invoke(list, "我不是 Integer");
System.out.println(list);       // [我不是 Integer] —— 擦除后运行时完全不检查
```

> 这正是 Gson/Jackson 反序列化时"泛型信息丢失"的根源：`TypeReference`/`ParameterizedType` 通过**匿名子类的签名**在编译期把类型信息留在 class 文件里，运行时再读回来。

## 4.6 易错点

1. **不能 `new T()`**：擦除后不知道构造器。替代：传 `Supplier<T>` 或 `Class<T>` + `newInstance`。
2. **泛型数组**：`(T[]) new Object[n]` 能编译但会埋下 `ClassCastException`，必须 `@SuppressWarnings("unchecked")` 并注释原因。
3. **静态上下文不能用 T**：静态成员属于类，而 T 属于实例化后的类型。
4. **基本类型不能作类型参数**：`List<int>` 不合法，必须 `List<Integer>`（自动装箱）。
5. **重载冲突**：`void f(List<String>)` 与 `void f(List<Integer>)` 擦除后签名相同，编译报"name clash"。

---

# 第 5 章 反射：能力边界、性能与框架依赖

## 5.1 三种获取 Class 的方式

```java
Class<?> c1 = String.class;               // 类字面量，不触发初始化（但会加载）
Class<?> c2 = "abc".getClass();            // 实例
Class<?> c3 = Class.forName("java.lang.String");  // 会触发静态初始化
```

`Class.forName` 与 `ClassLoader.loadClass` 的差别：前者默认 `initialize=true`（执行 `<clinit>`），后者只加载不初始化——**JDBC 驱动注册就是靠 `Class.forName` 触发静态块**。

## 5.2 核心 API

```java
Class<?> c = User.class;
Object o = c.getDeclaredConstructor(String.class).newInstance("张三");  // 构造
Method m = c.getDeclaredMethod("setName", String.class);
m.setAccessible(true);      // 突破 private（模块化后需 opens）
m.invoke(o, "李四");
Field f = c.getDeclaredField("name");
f.setAccessible(true);
Object v = f.get(o);
```

| 方法 | 范围 |
|---|---|
| `getMethod` / `getField` | 仅 public，**含继承** |
| `getDeclaredMethod` / `getDeclaredField` | 本类全部（含 private），**不含继承** |

## 5.3 性能：三档，量级差别

| 方式 | 相对开销 | 说明 |
|---|---|---|
| 直接调用 | 1× | 可被 JIT 内联 |
| 反射 `invoke` | 约 10–50× | 参数装箱、访问检查、无法内联；调用超过阈值（默认 15 次）后生成字节码，会快一些 |
| `MethodHandle` / `LambdaMetafactory` | 接近 1× | 可内联，是"高性能反射"的正解（`LambdaMetafactory` 可把方法引用编译成函数式接口） |

> **面试口径**："反射慢不在'查找'，在'每次调用都过一遍访问检查和参数适配、且阻断内联'；框架用缓存 `Method` + `setAccessible`，再进一步用 MethodHandle/LambdaMetafactory 把开销摊平。"

## 5.4 框架为什么离不开它

- **Spring**：扫包找 `@Component`、构造器注入、`@Autowired` 字段注入、读 `@RequestMapping`、调 `@Transactional` 代理。
- **MyBatis**：结果集映射到 POJO 的 setter（或字段直接 set）。
- **Jackson**：序列化/反序列化靠 getter/setter 或字段。
- **JUnit**：`@Test` 方法靠反射调用。

## 5.5 边界

1. **模块化（JPMS）**：JDK 9+ 对 `java.base` 内部类反射会报 `InaccessibleObjectException`，需要 `--add-opens`。
2. **`setAccessible(true)` 不是万能的**：`final` 字段在 JDK 12+ 对 `static final` 的修改受限；`record` 的字段不可写。
3. **安全**：反射可绕过 private，是很多漏洞链的起点（配合反序列化）。

---

# 第 6 章 动态代理：JDK Proxy 与 CGLIB 的分水岭

## 6.1 JDK 动态代理：必须有接口

```java
interface UserService { String hello(String name); }

UserService target = name -> "hello " + name;

UserService proxy = (UserService) Proxy.newProxyInstance(
    UserService.class.getClassLoader(),
    new Class<?>[]{UserService.class},
    (p, method, args) -> {                       // InvocationHandler
        System.out.println("before " + method.getName());
        Object r = method.invoke(target, args);  // 反射调用目标
        System.out.println("after");
        return r;
    });
```

原理：运行时生成 `$Proxy0 implements UserService`，每个方法体都是 `h.invoke(this, m3, args)`。**所以必须有接口**——生成类要"实现"它。

## 6.2 CGLIB：继承目标类

原理：用 ASM 生成 `目标类$$EnhancerByCGLIB` **子类**，重写方法并在其中调用 `MethodInterceptor`。

**限制**：`final` 类不能继承、`final` 方法不能重写、`private` 方法不可见 → 都无法代理。

## 6.3 对比表（面试必答）

| 维度 | JDK 动态代理 | CGLIB |
|---|---|---|
| 前提 | 目标**必须实现接口** | 目标**不能是 final 类** |
| 原理 | 生成实现接口的 `$Proxy` 类 | 生成目标类的子类 |
| 方法覆盖 | 接口方法 | 非 final 的 public/protected 方法 |
| 性能 | 创建快，调用经反射（现代 JDK 已优化） | 创建慢（生成字节码），调用快（近似直接调用） |
| 依赖 | JDK 内置 | 第三方（Spring 已内嵌 repackage） |

## 6.4 Spring AOP 的选择规则（版本相关，别答错）

- **Spring Framework 默认**：有接口用 JDK Proxy，无接口用 CGLIB。
- **Spring Boot 2.x 起**：`spring.aop.proxy-target-class` 默认 **true** → **一律 CGLIB**。
- **Spring Boot 3.x**：同样默认 CGLIB。

> **追问**："为什么 Boot 改成默认 CGLIB？"——避免"注入了接口但运行时是代理类"的类型困惑，且 CGLIB 能代理无接口的类；代价是 final 类无法代理。

## 6.5 AOP 失效的四种场景（工程里最常踩）

1. **自调用**：`this.methodB()` 不经过代理对象，事务/缓存注解失效。
2. **private / final 方法**：代理无法重写。
3. **同类内部调用 + `@Transactional`**：同上，解法是注入自身代理或拆类。
4. **异常被吞**：`@Transactional` 默认只对 `RuntimeException` 回滚，`catch` 住不抛就不回滚。

```java
@Service
public class OrderService {
    @Transactional
    public void a() { b(); }          // ❌ b 的注解不生效
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void b() {}
}
```

---

# 第 7 章 注解：保留策略、APT 与 Lombok 的真相

## 7.1 三个保留级别决定了"能不能在运行时看到"

| `@Retention` | 存在于 | 典型用途 |
|---|---|---|
| `SOURCE` | 仅源码，编译后丢弃 | `@Override`、`@SuppressWarnings`、Lombok |
| `CLASS` | class 文件，**运行时不可见** | 大部分编译期检查 |
| `RUNTIME` | class 文件 + 运行时可反射读取 | `@Autowired`、`@RequestMapping`、`@Test` |

```java
@Retention(RetentionPolicy.RUNTIME)
@Target({ElementType.TYPE, ElementType.METHOD})
@Inherited                                  // 只对"类注解"生效，且子类继承
public @interface Log { String value() default ""; }
```

> **坑**：`@Inherited` 对**接口上的注解不生效**——实现类不会继承接口的注解。Spring 的 `@Transactional` 在接口上标注时，某些场景（CGLIB 代理）读不到，官方建议标在实现类上。

## 7.2 注解处理器（APT）与 Lombok

- **APT（JSR 269）**：编译期扫描注解、生成新源码（如 MapStruct、Dagger、ButterKnife）。
- **Lombok 不是 APT 的常规用法**：它通过 `AnnotationProcessor` 在编译早期**直接修改 AST**（`javac` 内部 API），给类插入 getter/setter/构造器。所以 IDE 需要装插件，否则"源码里看不到但能编译"。
- **代价**：Lombok 依赖 javac 内部实现，JDK 大版本升级偶发不兼容；`@Data` 会生成 `equals/hashCode`，在继承场景下容易出错（应用 `@EqualsAndHashCode(callSuper = true)`）。

## 7.3 自定义注解 + 反射：一个极简的"迷你框架"

```java
@Retention(RetentionPolicy.RUNTIME) @Target(ElementType.METHOD)
@interface RateLimit { int qps() default 10; }

// 使用时扫描并注册
for (Method m : handler.getClass().getDeclaredMethods()) {
    RateLimit rl = m.getAnnotation(RateLimit.class);
    if (rl != null) registry.put(m, new TokenBucket(rl.qps()));
}
```

这十行就是"注解驱动"的全部本质：**注解负责声明，反射/字节码负责执行**。

---

# 第 8 章 枚举：本质是一个 final 类

## 8.1 编译产物

```java
public enum Color { RED, GREEN }
```

等价于：

```java
public final class Color extends Enum<Color> {
    public static final Color RED = new Color("RED", 0);
    public static final Color GREEN = new Color("GREEN", 1);
    private Color(String name, int ordinal) { super(name, ordinal); }
    private static final Color[] $VALUES = {RED, GREEN};
    public static Color[] values() { return $VALUES.clone(); }
    public static Color valueOf(String n) { return Enum.valueOf(Color.class, n); }
}
```

由此可推出四个结论：**不能被继承**（final）、**天然单例**（常量是 static final 实例）、**`values()` 每次返回克隆**（别在循环里调）、**`ordinal` 不要持久化**（顺序一变数据就错）。

## 8.2 枚举单例：最安全的单例写法

```java
public enum Singleton {
    INSTANCE;
    public void doSomething() {}
}
```

三重保证：① JVM 保证类初始化只执行一次（线程安全）；② 反射调用私有构造器会抛 `IllegalArgumentException`（`Enum` 的构造器有检查）；③ 反序列化走 `readResolve` 返回同一实例（`Enum` 已实现）。

> **面试**：`Effective Java` 作者推荐枚举单例，但它在"需要延迟加载"或"需要继承"的场景不适用。

## 8.3 EnumMap / EnumSet：被低估的性能工具

- `EnumMap` 内部是**数组**（下标 = `ordinal`），比 `HashMap` 快且省内存。
- `EnumSet` 内部是**位向量**（`long`，64 个以内用一个 long），集合运算极快。

```java
Map<Color, Integer> m = new EnumMap<>(Color.class);
Set<Color> s = EnumSet.of(Color.RED, Color.GREEN);
```

---

# 第 9 章 异常：checked 之争与两个致命坑

## 9.1 体系

```
Throwable
├── Error（OOM、StackOverflowError）—— 不该 catch
└── Exception
    ├── RuntimeException（unchecked：NPE、下标越界、IllegalArgument）
    └── 其他（checked：IOException、SQLException）
```

## 9.2 checked 异常的争议

Java 是少数强制 checked 异常的主流语言。好处：编译器强迫处理 IO/网络失败；坏处：污染函数签名、导致 `try-catch` 空实现、Lambda 里无法直接抛 checked 异常（要包一层）。

> **面试口径**："业务代码里我更倾向用 unchecked + 全局异常处理器（`@RestControllerAdvice`）；checked 异常留给'调用方确实能恢复'的场景，比如重试。"

## 9.3 坑一：finally 里的 return 会吞掉异常

```java
static int f() {
    try { throw new RuntimeException("boom"); }
    finally { return 1; }        // 异常被丢弃，返回 1
}
```

同样，`finally` 里再抛异常会覆盖原异常。**规范：finally 只做资源释放，不 return、不 throw。**

## 9.4 坑二：try-with-resources 的 suppressed

```java
try (var in = new FileInputStream("a");
     var out = new FileOutputStream("b")) {
    // ...
}   // 自动调用 close()，且关闭顺序与声明相反
```

若 `try` 块抛异常、`close()` 也抛异常，**`close` 的异常会被 addSuppressed 到主异常上**（不丢失，但要 `getSuppressed()` 才看得到）。手写 `finally` 则会覆盖主异常——这就是 try-with-resources 的真正价值。

## 9.5 性能

`fillInStackTrace()` 要遍历栈帧，`new Exception()` 比普通对象慢一个量级。**不要用异常做流程控制**；高频路径可用无栈异常（重写 `fillInStackTrace` 返回 `this`）。

---

# 第 10 章 序列化：serialVersionUID、transient 与安全

## 10.1 基本规则

```java
public class User implements Serializable {
    private static final long serialVersionUID = 1L;   // 版本号
    private String name;
    private transient String password;                 // 不参与序列化
    private static int count;                          // static 不参与
}
```

| 规则 | 说明 |
|---|---|
| `serialVersionUID` 不一致 | 反序列化抛 `InvalidClassException`（不写则由编译器按结构生成，改一个字段就变） |
| `transient` / `static` | 不序列化；反序列化后是默认值 |
| 反序列化**不调用构造器** | 父类无参构造器会被调用（若父类不可序列化） |
| 自定义 | `writeObject/readObject`、`writeReplace/readResolve` |

## 10.2 反序列化漏洞（必须知道）

反序列化会"按字节流恢复对象图"，攻击者可以构造恶意字节流，让 `readObject` 链式调用（gadget chain）执行任意代码。Apache Commons Collections 系列漏洞即此。

**防护**：① 不反序列化不可信数据（这条最有效）；② `ObjectInputFilter` 白名单；③ 用 JSON/Protobuf 替代 Java 原生序列化。

## 10.3 为什么现代服务不用 Java 序列化

体积大（含类元信息）、跨语言差、版本兼容脆、有安全风险。RPC 用 Protobuf/Hessian/JSON，缓存用 JSON/Protobuf。

---

# 第 11 章 深浅拷贝

## 11.1 clone 的契约

```java
class Point implements Cloneable {          // 标记接口，不实现会抛 CloneNotSupportedException
    int x, y;
    @Override public Point clone() {
        try { return (Point) super.clone(); }   // Object.clone 是【浅拷贝】
        catch (CloneNotSupportedException e) { throw new AssertionError(); }
    }
}
```

`Object.clone()` 逐字段复制：基本类型复制值，**引用类型只复制引用**——所以数组/集合的 `clone()` 也是浅拷贝。

## 11.2 三种深拷贝

| 方式 | 代码 | 代价 |
|---|---|---|
| 手动递归 clone | 每层都 clone | 代码多，易漏 |
| 拷贝构造/工厂 | `new Order(o)` | 可控，推荐 |
| 序列化往返 | `SerializationUtils.clone(o)` | 慢，要求全部可序列化 |

```java
// 拷贝构造：最可控
public Order(Order o) {
    this.id = o.id;
    this.items = new ArrayList<>(o.items.size());
    for (Item i : o.items) this.items.add(new Item(i));   // 每层都新建
}
```

> **坑**：`Arrays.copyOf` 对对象数组也是浅拷贝；`List.copyOf` 返回**不可变列表**（浅拷贝，元素仍共享），不是深拷贝。

---

# 第 12 章 NIO：Buffer 三属性与 Selector

## 12.1 BIO / NIO / AIO

| 模型 | 线程与连接 | 适用 |
|---|---|---|
| BIO | 1 连接 1 线程 | 连接少、短请求 |
| NIO | 1 线程管多连接（Selector 轮询） | 高并发长连接（Netty） |
| AIO | 回调/ Future，内核完成后通知 | 连接多且操作耗时（Windows IOCP 成熟，Linux 支持较晚） |

> 细节见 `base/IO.md`（VFS/FD/page cache）与 `io/高性能IO模型分析`（Reactor/Proactor）。

## 12.2 Buffer 的三个属性

```
capacity = 10
position = 写到哪里 / 读到哪里
limit    = 可读/可写的边界
```

```java
ByteBuffer buf = ByteBuffer.allocate(1024);
buf.put(data);        // position 前移，limit = capacity
buf.flip();           // limit = position; position = 0  ← 切换读模式
while (buf.hasRemaining()) process(buf.get());
buf.clear();          // position = 0; limit = capacity  ← 清空（数据没删，只是指针复位）
// buf.compact();     // 保留未读数据并前移（半包场景用）
```

**三个必答点**：`flip` 是写→读的开关；`clear` 不擦数据只复位指针；`compact` 用于"还有半包没处理完"。

## 12.3 堆外内存与 DirectByteBuffer

`ByteBuffer.allocateDirect()` 分配在堆外：**减少一次内核↔用户态拷贝**（配合 `FileChannel` 可实现零拷贝），但分配/回收成本高，由 `Cleaner`（虚引用）在 GC 时释放。`-XX:MaxDirectMemorySize` 控制上限，超了 `OutOfMemoryError: Direct buffer memory`。

## 12.4 Selector 三件套

```java
Selector sel = Selector.open();
channel.configureBlocking(false);
channel.register(sel, SelectionKey.OP_READ);
while (true) {
    sel.select();                                   // 阻塞到有事件
    for (SelectionKey k : sel.selectedKeys()) {
        if (k.isReadable()) read(k);
        k.cancel();                                  // 处理完必须移除，否则重复处理
    }
    sel.selectedKeys().clear();
}
```

> 这就是 Netty `EventLoop` 的底层；`epoll` 的细节见 `io/浅析Select、Poll、Epoll机制.md`。

---

# 第 13 章 Lambda 与 Stream

## 13.1 函数式接口

只有一个抽象方法的接口。`@FunctionalInterface` 只是编译期检查。

| 接口 | 签名 | 用途 |
|---|---|---|
| `Function<T,R>` | `R apply(T)` | 转换 |
| `Consumer<T>` | `void accept(T)` | 消费 |
| `Supplier<T>` | `T get()` | 生产 |
| `Predicate<T>` | `boolean test(T)` | 判断 |
| `BiFunction<T,U,R>` | `R apply(T,U)` | 双参转换 |

Lambda 不是匿名内部类的语法糖：**不生成独立 class 文件**，用 `invokedynamic` 在首次调用时通过 `LambdaMetafactory` 生成实现类，因此启动更快、可被 JIT 优化。

## 13.2 Stream 的惰性

```java
list.stream()
    .filter(x -> { System.out.println("filter " + x); return x > 0; })
    .map(x -> x * 2);            // 到这里什么都不打印 —— 没有终止操作
```

只有 `collect/forEach/count/anyMatch` 等**终止操作**才触发执行；且是"逐元素垂直执行"（一个元素走完全链再下一个），不是"先全部 filter 再全部 map"。这决定了 `filter` 放在 `map` 前面更省。

## 13.3 并行流的三个坑

```java
list.parallelStream().map(this::remoteCall).collect(toList());   // ❌ IO 阻塞
```

1. **共用 `ForkJoinPool.commonPool()`**：默认并行度 = CPU 核数 - 1；阻塞任务会拖垮整个 JVM 里所有并行流。
2. **顺序不保证**：`forEach` 无序，要保序用 `forEachOrdered`（会牺牲并行）。
3. **有状态/共享可变**：`Collectors.toList()` 线程安全，但自己往 `ArrayList` 里 add 就不安全。

> **结论**：并行流适合"纯 CPU、数据量大、无共享状态"的场景；IO 密集请用线程池或异步。

## 13.4 Collectors 常用

```java
Map<String, List<User>> byCity = users.stream().collect(groupingBy(User::getCity));
Map<String, Long> cnt = users.stream().collect(groupingBy(User::getCity, counting()));
Map<String, User> map = users.stream().collect(toMap(User::getId, u -> u));  // key 重复会抛 IllegalStateException
String joined = users.stream().map(User::getName).collect(joining(", "));
```

**`toMap` 重复 key** 必须给 merge 函数：`toMap(User::getId, u -> u, (a, b) -> a)`——这是线上事故高发点。

---

# 第 14 章 Optional：正确用法与四种反模式

```java
// 推荐
String name = optional.map(User::getName).orElse("unknown");
User u = optional.orElseThrow(() -> new NotFoundException(id));
optional.ifPresent(this::send);

// 反模式
if (optional.isPresent()) { ... }        // ① 退化成 null 判断，白用
optional.get()                            // ② 没判空直接 get，等于 NPE
public Optional<User> findBy... (Optional<String> arg)   // ③ 当参数
class User { Optional<String> phone; }    // ④ 当字段（不可序列化，且应设计成"可以没有"）
```

**`orElse` vs `orElseGet`**：`orElse(maybeExpensive())` 无论是否为空都会求值；`orElseGet(() -> ...)` 只在为空时执行。

---

# 第 15 章 Java 8 → 21：必须知道的语言演进

| 版本 | 特性 | 一句话 |
|---|---|---|
| 8 | Lambda、Stream、默认方法、Optional、新日期 API | 函数式 + 接口演化能力 |
| 9 | 模块化（JPMS）、`List.of`、私有接口方法 | 解决 classpath 地狱，但生态迁移慢 |
| 10 | `var` 局部变量类型推断 | 只用于局部变量，编译期确定类型 |
| 11 | `HttpClient`、`String.strip/isBlank/repeat`、单文件源码运行 | LTS |
| 14/16 | **record** | 不可变数据载体，自动 equals/hashCode/toString（16 转正） |
| 15 | 文本块 `"""` | 多行字符串 |
| 17 | **sealed**（密封类） | 限制谁能继承，配合模式匹配做穷尽检查（17 转正） |
| 21 | **虚拟线程**、`switch` 模式匹配、`SequencedCollection` | 虚拟线程把"阻塞式写法"重新变得可扩展（LTS） |

```java
// record + sealed + 模式匹配：现代 Java 的"代数数据类型"
sealed interface Shape permits Circle, Square {}
record Circle(double r) implements Shape {}
record Square(double a) implements Shape {}

double area(Shape s) {
    return switch (s) {                 // 穷尽，无需 default
        case Circle c -> Math.PI * c.r() * c.r();
        case Square q -> q.a() * q.a();
    };
}
```

> **虚拟线程**：调度由 JVM 而非 OS 负责，`Thread.sleep`/阻塞 IO 时会卸载载体线程；**不适合 CPU 密集**，且 `synchronized` 块内阻塞会钉住载体线程（JDK 21 的限制，JDK 24 已改善）。细节见 `JVM底层原理`。

---

# 第 16 章 面试高频 20 问 + 速查表

## 16.1 高频 20 问（按被问频率排序）

| # | 问题 | 答题要点 | 权重 |
|---|---|---|---|
| 1 | `==` 与 `equals` 的区别 | 引用 vs 值；`String` 的常量池陷阱 | 5★ |
| 2 | 为什么重写 equals 必须重写 hashCode | HashMap 两步查找；只重写会导致 get 不到 | 5★ |
| 3 | String 为什么不可变 | 常量池共享、hash 缓存、线程安全、安全 | 5★ |
| 4 | `String s = new String("a")` 创建几个对象 | 池中有则 1 个，否则 2 个 | 4★ |
| 5 | 泛型擦除是什么，有什么后果 | 四个证据 + 桥方法 + 不能 new T[] | 5★ |
| 6 | `? extends` 与 `? super` 怎么选 | PECS，读用 extends 写用 super | 4★ |
| 7 | 反射为什么慢，怎么优化 | 访问检查 + 无法内联；缓存 + MethodHandle | 4★ |
| 8 | JDK 代理与 CGLIB 的区别 | 接口 vs 继承；final 不能代理 | 5★ |
| 9 | Spring AOP 什么时候失效 | 自调用、private/final、异常被吞 | 5★ |
| 10 | 注解的三种 Retention | SOURCE/CLASS/RUNTIME | 3★ |
| 11 | 枚举为什么能实现单例 | final 类 + 静态实例 + 反射/序列化保护 | 4★ |
| 12 | try-with-resources 比 finally 好在哪 | suppressed 不覆盖主异常 | 3★ |
| 13 | finally 里 return 会怎样 | 吞掉异常/覆盖返回值 | 3★ |
| 14 | serialVersionUID 的作用 | 版本兼容校验，不一致抛 InvalidClassException | 3★ |
| 15 | 深拷贝有几种实现 | 递归 clone、拷贝构造、序列化 | 3★ |
| 16 | Stream 惰性求值体现在哪 | 无终止操作不执行；垂直执行 | 4★ |
| 17 | 并行流有什么坑 | commonPool、阻塞、顺序 | 4★ |
| 18 | Optional 该怎么用 | 返回值；别做字段/参数；orElseGet | 3★ |
| 19 | record 与普通类的区别 | 不可变、自动生成、不能继承 | 3★ |
| 20 | 虚拟线程解决什么问题 | 阻塞式写法下的高并发，非 CPU 密集 | 4★ |

## 16.2 速查表

| 主题 | 必须记住的结论 |
|---|---|
| String | 不可变、常量池在堆、循环拼接用 StringBuilder、`char` ≠ 字符 |
| equals/hashCode | 成对重写；key 必须不可变；`Objects.hash` 用 31 |
| 泛型 | 编译期检查、运行时擦除、桥方法、PECS、数组协变泛型不变 |
| 反射 | `getDeclared*` 含私有不含继承；`Class.forName` 会初始化 |
| 代理 | JDK 要接口、CGLIB 要非 final；Boot 2.x 起默认 CGLIB |
| 注解 | RUNTIME 才能反射读到；`@Inherited` 不管接口 |
| 枚举 | 本质 final class；`values()` 返回克隆；`ordinal` 别持久化 |
| 异常 | try-with-resources 的 suppressed；finally 不 return |
| 序列化 | transient/static 不序列化；反序列化不调构造器；别反序列化不可信数据 |
| NIO | flip/clear/compact 的语义；DirectBuffer 走 Cleaner |
| Stream | 惰性 + 垂直执行；`toMap` 重复 key 必须给 merge |
| 新特性 | record(16)、sealed(17)、虚拟线程(21) 三个转正版本别记错 |

## 16.3 一页纸自测（合上文档，能答出 8 条以上算过关）

1. `new String("abc")` 在池中已有 `"abc"` 时创建几个对象？
2. 只重写 `equals` 不重写 `hashCode`，`HashMap.get` 会发生什么？
3. 泛型擦除后，`Node<T>.set(T)` 与 `Node<Integer>.set(Integer)` 为什么还能多态？
4. `List<? extends Number>` 为什么不能 `add`？
5. `getMethod` 与 `getDeclaredMethod` 差在哪两点？
6. Spring Boot 2.x 默认用哪种代理？为什么？
7. `@Transactional` 在同类方法自调用时为什么失效？
8. 枚举单例如何防反射破坏？
9. `finally` 里 `return` 会怎样？
10. `flip()` 之后 `limit` 等于什么？

---

*本文与 `JVM底层原理`、`Java集合框架`、`synchronized`/`volatile`、`JUC`、`Java线程池` 构成 Java 侧的六件套：语言语义 → 运行时 → 容器 → 并发原语 → 并发工具 → 并发执行器。*