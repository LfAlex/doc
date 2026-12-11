"""AI 研究子系统的参考实现（骨架）。

对应文档：
- 《设计文档.md》4.1-4.10 动作协议
- 《因子请求与解析.md》prompt 语法与解析链路

模块：
    errors   统一错误码与异常
    dsl      声明式因子 AST 的校验、回看估计、规范化
    parsing  模型输出 -> ActionReceipt 的七步流水线
    prompt   四段式 prompt 组装与上下文裁剪
"""

from .errors import ActionError, Code
from .parsing import Receipt, RequestContext, handle_response, spec_hash
from .dsl import AstStats, ast_lookback, canonical, validate_ast

__all__ = [
    "ActionError",
    "Code",
    "Receipt",
    "RequestContext",
    "handle_response",
    "spec_hash",
    "AstStats",
    "ast_lookback",
    "canonical",
    "validate_ast",
]
