# 系统 IO 原理：VFS · FD · Page Cache · 文件/网络 IO

> 定位：按原提纲（系统 IO 原理 → VFS/FD → page cache → 文件 IO → 内存与 IO → 网络 IO）展开，作为 IO 域的"主干索引"。
> 展开阅读：`io/IOModel.md`（五大 IO 模型）、`io/Select,Poll,Epoll.md`（多路复用内核实现）、`io/Reactor&Proactor.md`（事件驱动模式）、`linux/OS.md`（进程与内存管理）。

## 目录

- 一、一次 `read()` 到底发生了什么
- 二、VFS：所有文件系统的统一门面
- 三、文件描述符：进程与内核的契约
- 四、Page Cache：读写性能的真正来源
- 五、文件系统 IO：从 inode 到块设备
- 六、内存与 IO 的关系：mmap、零拷贝、Direct IO
- 七、网络 IO：socket 也是文件
- 八、五种 IO 模型速览（索引）
- 九、面试题（分级）
- 十、速查表

## 一、一次 `read()` 到底发生了什么

```c
ssize_t n = read(fd, buf, 4096);
```

用户态一次调用，内核里是四步：

1. **陷入内核**（`sys_read`），按 `fd` 找到 `struct file`；
2. **VFS 分发**到具体文件系统（ext4/xfs/overlayfs…）的 `read_iter`；
3. **查 page cache**：命中就直接从内核页拷贝到用户 buffer；未命中则发起块设备 IO（DMA 读入 page cache），进程睡眠等待；
4. **返回**：把数据从内核页拷到用户态，返回值是字节数。

**关键结论：普通文件 IO 至少一次内存拷贝（内核 → 用户），未命中时还多一次磁盘读与一次上下文切换。** 后面所有优化（mmap、sendfile、Direct IO）都是在削减这两项成本。

## 二、VFS：所有文件系统的统一门面

VFS（Virtual File System）不是文件系统，而是一层**抽象接口**：把 ext4、xfs、nfs、proc、sysfs、socket、pipe 全部抽象成"文件"，让上层只面对 `file_operations`。

四个核心对象：

| 对象 | 含义 | 生命周期 |
|---|---|---|
| `super_block` | 一个已挂载的文件系统实例 | mount → umount |
| `inode` | 一个文件/目录的元数据（权限、大小、块指针），**不含文件名** | 文件存在期间 |
| `dentry` | 目录项，把"名字"映射到 inode，带 dcache 缓存 | 缓存，可回收 |
| `file` | 一个"已打开的文件"，含偏移量与读写模式 | open → close |

这解释了三个常见疑问：

- **硬链接为什么能存在**：多个 dentry 指向同一 inode，`ls -l` 的第二列就是 inode 的链接计数。
- **`/proc`、`/sys` 为什么"是文件"**：它们实现了 VFS 接口，读写触发内核函数，不落磁盘。
- **重命名同一文件系统内很快**：只改 dentry，不动数据块；跨文件系统就必须复制（`mv` 变慢的原因）。

## 三、文件描述符：进程与内核的契约

FD 是**进程内**的一个小整数，指向内核的 `struct file`。三张表的经典模型：

```
进程 task_struct → files_struct → fdtable[fd] → struct file → inode → 数据
```

由此得出四条硬知识：

1. **FD 是进程私有的**，子进程 fork 后继承同一份 fd 表（同一 `struct file`，共享偏移量）——这是 `fork` 后父子同时写同一文件会互相踩偏移的根因。
2. **0/1/2 是 stdin/stdout/stderr**，新 fd 总是取"最小可用整数"，所以关掉一个 fd 再 open 会复用编号（bug 常见于"关了 fd 还在用"）。
3. **ulimit -n 限制的是单进程 fd 数**，高并发服务器（每连接一个 fd）容易撞到默认 1024，需调 `nofile`。
4. **`close` 只是减引用计数**，真正释放要等所有指向该 `struct file` 的引用都关闭（`dup` 出来的 fd 也算）。

## 四、Page Cache：读写性能的真正来源

Page Cache 是内核用空闲内存缓存**文件内容**的机制，以页（4KB）为单位，索引是 `(inode, offset)`。

三条行为必须理解：

- **写是"回写"（write-back）**：`write()` 返回只代表数据进了 page cache（脏页），不代表落盘。落盘由内核线程（`kworker`/`flush`）或 `fsync` 触发。这就是"机器掉电丢数据"的机制来源。
- **读是"预读"（readahead）**：顺序读时内核会提前把后续页读进来（默认窗口随访问模式自适应），所以"顺序读比随机读快一个数量级"，除了磁盘物理特性，预读也是重要原因。
- **内存不足时 page cache 被回收**，但脏页必须先回写；`free` 里 `buff/cache` 高不是内存泄漏，是缓存，`available` 才是可用量。

观测：`/proc/meminfo` 的 `Cached`/`Dirty`/`Writeback`；`vmtouch` 可查某文件有多少页在缓存里。

**`fsync` 与 `fdatasync` 的区别**：前者同步数据 + 元数据（mtime、size），后者只同步数据（size 变化时仍需元数据）。数据库日志常用 `fdatasync` 省一次元数据写。

## 五、文件系统 IO：从 inode 到块设备

一次未命中缓存的读，路径是：

```
VFS → ext4/xfs → 块层（bio/request）→ 调度器（mq-deadline/bfq/none）→ 设备驱动 → DMA
```

三个对应用层有直接影响的知识点：

- **块大小与对齐**：4K 对齐的读写不触发"读-改-写"；`O_DIRECT` 要求 buffer 地址、长度、偏移都按块大小对齐，否则 `EINVAL`。
- **日志模式**（ext4）：`data=ordered`（默认，数据先于元数据落盘）、`data=writeback`（快但可能读到旧数据）、`data=journal`（最安全最慢）。数据库一般建议 `data=ordered` + 自己的 WAL。
- **`O_SYNC` 与 `fsync` 的代价**：每次写都等设备确认，机械盘上单次可达毫秒级；SSD 上仍受写放大与 FTL 影响。

## 六、内存与 IO 的关系：mmap、零拷贝、Direct IO

| 机制 | 省掉了什么 | 适用 | 代价 |
|---|---|---|---|
| **mmap** | 用户态拷贝（直接映射 page cache） | 大文件随机读、只读共享 | 缺页中断；文件被截断会 `SIGBUS`；难控回写时机 |
| **sendfile** | 内核态到用户态的两次拷贝 | 静态文件服务（Nginx） | 只能发文件，不能改内容 |
| **splice** | 页框在管道/fd 间移动，不拷贝 | 代理转发 | 需一端是管道 |
| **Direct IO** | page cache（绕开缓存） | 数据库自管缓存（如 InnoDB） | 必须对齐；失去预读与缓存收益 |
| **io_uring** | 系统调用次数（批量提交/完成） | 高 IOPS 场景 | 内核 ≥ 5.1；编程模型复杂 |

**零拷贝的准确含义**：不是"没有拷贝"，而是"消除 CPU 参与的冗余拷贝"。`sendfile` 仍需 DMA 把数据从磁盘搬到内存、再从内存搬到网卡。

## 七、网络 IO：socket 也是文件

`socket` 在 Linux 里也是 fd，走 VFS 接口，所以 `read/write` 能用于网络——这是"一切皆文件"的直接体现。

一次网络收包的路径：

```
网卡 → DMA 写入 ring buffer → 硬中断 → 软中断（NAPI poll，budget 默认 64）
   → 协议栈（IP → TCP，重组、校验、按序）
   → socket 接收缓冲区（sk_receive_queue）
   → 唤醒等待的进程 → read() 拷贝到用户态
```

三个关键点：

1. **内核收包与进程读取是解耦的**：数据先到 socket buffer，进程什么时候读是另一回事。所以"服务端处理慢"会表现为 `Recv-Q` 堆积，而不是网卡丢包。
2. **`SO_RCVBUF`/`SO_SNDBUF` 决定窗口与吞吐上限**：带宽时延积（BDP）大的链路上，缓冲区太小会限制吞吐（经典"长肥管道"问题）。
3. **阻塞/非阻塞的差别只在"没数据时怎么办"**：阻塞则睡眠等待，非阻塞立即返回 `EAGAIN`。真正的并发能力来自"同时监视多个 fd"（select/poll/epoll）。

## 八、五种 IO 模型速览（索引）

| 模型 | 阻塞点 | 单线程并发 | 详见 |
|---|---|---|---|
| 阻塞 IO | read 全程 | 否 | `io/IOModel.md` |
| 非阻塞 IO | 轮询 | 差（空转） | 同上 |
| IO 多路复用 | select/poll/epoll | 是 | `io/Select,Poll,Epoll.md` |
| 信号驱动 | 等待 SIGIO | 少用 | `io/IOModel.md` |
| 异步 IO（AIO/io_uring） | 提交后即可做别的 | 是，真异步 | `io/Reactor&Proactor.md` |

**同步/异步 vs 阻塞/非阻塞的区别**（最常被混淆）：前者看"数据拷贝阶段谁来完成"（应用 vs 内核），后者看"调用未就绪时是否让出 CPU"。所以 epoll 是"同步非阻塞多路复用"，不是异步 IO。

## 九、面试题（分级）

**★ 基础**

1. `write()` 返回成功，数据一定落盘了吗？
   → 不一定。只保证进入 page cache（脏页），落盘时机由内核回写策略决定。要保证持久化必须 `fsync`/`fdatasync`（或 `O_SYNC`）。

2. 为什么顺序读比随机读快？
   → 三层原因叠加：磁盘/闪存的物理特性（寻道、擦除块）、内核预读（readahead）、page cache 命中率更高（顺序访问的局部性好）。

**★★ 进阶**

3. `mmap` 一定比 `read` 快吗？
   → 不一定。`mmap` 省掉用户态拷贝，但引入缺页中断与 TLB 压力；小文件、顺序读场景下 `read` + page cache 反而更简单更快。大文件随机访问、多进程共享只读时 `mmap` 优势明显。

4. 为什么 `fork` 后父子进程写同一文件会互相影响？
   → 共享同一 `struct file`，文件偏移量是共享的；要各自独立需重新 `open`。

5. page cache 会不会导致数据不一致（多进程/多机）？
   → 单机内通过 page cache 统一，天然一致；多机（NFS、分布式文件系统）需要一致性协议，缓存失效策略是核心难题。

**★★★ 深度**

6. 数据库为什么倾向 Direct IO 或自管缓存？
   → 双重缓存浪费内存（page cache + buffer pool 存同一份数据），且内核回收策略不可控，会造成"明明有缓存却要读盘"的抖动。InnoDB 用 `O_DIRECT`（可配）+ 自己的 LRU，把缓存控制权收回应用层。

7. `sendfile` 之下还需要用户态参与吗？
   → 不需要拷贝到用户态，但仍有 DMA 拷贝与协议栈处理；若目标是"加密/改写内容"，`sendfile` 就无能为力，需要 kTLS 或回退到用户态处理。

## 十、速查表

```bash
# 观察 IO
iostat -x 1                 # %util、await、aqu-sz
pidstat -d 1                # 进程级读写
cat /proc/meminfo | egrep 'Cached|Dirty|Writeback'
vmtouch -v bigfile          # 文件有多少在 page cache
lsof -p <pid> | wc -l       # fd 数量
cat /proc/<pid>/limits | grep files
strace -e trace=read,write,openat -p <pid>   # 系统调用级
```

| 现象 | 常见根因 |
|---|---|
| 磁盘 %util 100% 但吞吐低 | 小随机 IO（队列深度不足）；考虑合并写、批量提交 |
| 应用"卡住"但 CPU 空闲 | 阻塞在 IO（`iowait` 高）或等待锁；看 `wchan` |
| `Too many open files` | `ulimit -n` 太小或 fd 泄漏（未 close） |
| 写入后立刻断电丢数据 | 未 `fsync`，数据还在 page cache |
| 内存"越用越少" | page cache 增长属正常，看 `MemAvailable` 而非 `MemFree` |