# -*- coding: utf-8 -*-
"""doc 知识库自动核验脚本（可重复执行）

用法：
    python audit/verify_docs.py

输出五段结果：
    1) 规模统计        2) 候选断言计数        3) 空文件 / stub
    4) 失效图片引用    5) 跨文件关键常量一致性
只读，不修改任何文件。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PATTERNS = {
    "数值常量": r"(2的?\s?\d{1,2}\s?次方|2\^\d{1,2}|4294967296|2147483647|2147483648|1024\s?(\*|×)?\s?1024|64\s?字节|64B|16KB|16\s?KB|16384|16777216|65536|65535)",
    "默认值": r"(默认|default)[^。\n]{0,30}\d+[^。\n]{0,10}(个|条|秒|ms|MB|GB|KB|槽|分区|线程|连接)",
    "近似计算": r"≈",
    "LeetCode题号": r"LC\s?-?\d{1,4}",
}

CONSTANTS = {
    "缓存行 64B": r"(缓存行|cache line)[^。\n]{0,20}64\s*(字节|B)",
    "InnoDB 页 16KB": r"(页|Page)[^。\n]{0,15}16\s?KB",
    "Redis 槽 16384": r"16384",
    "HashMap 装载因子 0.75": r"0\.75",
}

IMG = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")


def md_files():
    for dirpath, _, names in os.walk(ROOT):
        for n in names:
            if n.lower().endswith(".md"):
                yield os.path.join(dirpath, n)


def read(p):
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        try:
            with open(p, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    return ""


def main():
    files = list(md_files())
    total_lines = total_chars = 0
    counts = {k: 0 for k in PATTERNS}
    const_hits = {k: 0 for k in CONSTANTS}
    empty, stubs, broken = [], [], []

    for p in files:
        text = read(p)
        total_lines += text.count("\n") + 1
        total_chars += len(text)
        for name, pat in PATTERNS.items():
            counts[name] += len(re.findall(pat, text))
        for name, pat in CONSTANTS.items():
            const_hits[name] += len(re.findall(pat, text))
        size = os.path.getsize(p)
        if size == 0:
            empty.append(os.path.relpath(p, ROOT))
        elif size < 700:
            stubs.append((os.path.relpath(p, ROOT), size))
        for m in IMG.finditer(text):
            ref = m.group(1).strip()
            if ref.startswith(("http://", "https://", "data:")):
                continue
            if not os.path.exists(os.path.join(os.path.dirname(p), ref.replace("/", os.sep))):
                broken.append((os.path.relpath(p, ROOT), ref))

    print("=" * 60)
    print(f"1) 规模：{len(files)} 篇 Markdown，{total_lines} 行，{total_chars} 字符")
    print("=" * 60)
    print("2) 候选断言计数：")
    for k, v in counts.items():
        print(f"   {k}: {v}")
    print(f"   合计: {sum(counts.values())}")
    print("=" * 60)
    print(f"3) 空文件 {len(empty)} 个：")
    for e in empty:
        print("   -", e)
    print(f"   极小文件(stub) {len(stubs)} 个：")
    for s, size in stubs:
        print(f"   - {s} ({size} B)")
    print("=" * 60)
    print(f"4) 失效图片引用 {len(broken)} 处：")
    for f, ref in broken:
        print(f"   - {f} -> {ref}")
    print("=" * 60)
    print("5) 跨文件关键常量出现次数（用于人工抽验口径是否一致）：")
    for k, v in const_hits.items():
        print(f"   {k}: {v}")

    xlsx = os.path.join(ROOT, "quant", "股票战法量化模板.xlsx")
    if os.path.exists(xlsx):
        print("=" * 60)
        print("6) 量化模板：")
        try:
            import openpyxl
            wb = openpyxl.load_workbook(xlsx, data_only=False)
            n = sum(
                1
                for ws in wb.worksheets
                for row in ws.iter_rows()
                for c in row
                if isinstance(c.value, str) and c.value.startswith("=")
            )
            print(f"   工作表 {len(wb.sheetnames)} 个，公式单元格 {n} 个")
            print(f"   仓位计算器 B14 = {wb['仓位计算器']['B14'].value}")
            print(f"   指标底表 AI20 = {wb['指标底表']['AI20'].value}")
        except Exception as e:  # noqa: BLE001
            print("   读取失败：", e)


if __name__ == "__main__":
    sys.exit(main())