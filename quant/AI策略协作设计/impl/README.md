# research_ai 参考实现

这是《设计文档.md》《因子请求与解析.md》里"AI 只能提交动作、不能写代码"这条约定的最小可运行实现：
把模型返回的一段文本，变成一条带 `spec_hash` 的、可入库的动作记录。

不是成品，是**契约的代码化**。数据库、任务队列、回测全部没有，那些在《落地设计.md》里。

## 目录

```
impl/
├─ research_ai/
│  ├─ errors.py    统一错误码（21 个）+ ActionError.to_feedback()
│  ├─ dsl.py       因子 AST：算子签名表、静态校验、回看估计、规范化
│  ├─ parsing.py   七步流水线 extract→decode→schema→semantic→normalize→hash
│  └─ prompt.py    SYS/CTX/TASK/OUT 四段组装、上下文裁剪、prompt 冻结哈希
└─ tests/
   └─ test_parsing.py   27 条用例，纯 assert
```

## 运行

```bash
python impl/tests/test_parsing.py     # 27/27 passed
```

无第三方依赖（不用 pydantic / pytest），Python 3.10+。

## 三个关键决策

**1. 截断与坏 JSON 分开报。** `{"dsl": {` 这种未闭合文本若走"补括号"修复，会被当成"模型说错了"而重试，
实际是 `max_tokens` 不够。`_unbalanced()` 先判数量，未闭合直接 `OUTPUT_TRUNCATED` 并提示扩预算。

**2. 不做单引号替换。** 字符串里可能真含单引号，替换会污染合法内容。宁可 `OUTPUT_NOT_JSON` 让模型重试。
只修中文标点与尾逗号，且 `repaired=True` 记账——修复率是 prompt 质量指标。

**3. 哈希只吃规范化后的 payload。** `30` 与 `30.0`、键序不同、空白差异都不影响 `spec_hash`，
所以"重复提交同一动作"能被稳定识别为无效迭代，而不是被当成新试验消耗 `N_trial`。

## 与文档的对应

| 文档位置 | 代码 |
| --- | --- |
| 《因子请求与解析.md》§2 四段式 prompt | `prompt.build_messages` |
| §3 七动作 TASK 骨架 | `prompt.TASK_BODIES` |
| §4 输出契约 | `parsing.PAYLOAD_SPECS` |
| §5 DSL 语法与算子签名 | `dsl.OP_SIGNATURES` |
| §6 七步流水线 | `parsing.handle_response` |
| §7 错误码表 | `errors.Code` |
| §8 19 条用例 | `tests/test_parsing.py` case_01–19 |

## 接到真实项目时要补的

- `semantic` 步的 `fields` 目前由调用方传入，需换成 `factor_registry` + 数据字典的真实字段集；
- `existing_canonical` 需从 `research_factor_spec` 表按 `owner_id` 查重（不是全库查，否则会误杀）；
- `handle_response` 之后应有 `persist`：`(action, spec_hash)` 唯一约束挡住重放；
- 权重增量上限（单轮 ±0.15）目前只在 prompt 里约束，需在 `validate_semantics` 里硬卡。
