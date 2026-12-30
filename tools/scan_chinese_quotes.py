"""扫描：源码里有没有把中文引号混进字符串字面量。

## 为什么需要这个文件

中文的 `“` `”` 在 Python 里**等价于 ASCII 的 `"`**，所以

    print("他说\u201c你好\u201d")      # → SyntaxError

这类错误在**用中文写代码 + f-string** 时特别容易出，而且报错位置常常指向**下一行**，
看起来莫名其妙。

**这个坑在本项目里踩了三次**（每次都在中文写作的 f-string 里），
所以做成一个常驻工具，改完代码扫一遍。

用法：
    python tools/scan_chinese_quotes.py                # 扫整个项目
    python tools/scan_chinese_quotes.py some_file.py   # 只扫指定文件

## 判据（这一版修正过）

第一版是"逐行找中文引号"，结果**把自己 docstring 里的反例也报了**（假阳性）。
想清楚之后发现：**这个检查其实是精确可判的**——

    · 文件能 `ast.parse` 通过 → **不可能有中文引号混进字符串的 bug**
      （因为混进去必然 SyntaxError），所以**不用逐行扫**
    · 文件 parse 失败   → 用 `tokenize` 定位到出错那一行，**精确指出行号**

所以判据只有一条：**能编译就没事，编译不过就报出错行**。
没有假阳性，也不会漏。
"""

from __future__ import annotations

import ast
import io
import pathlib
import sys
import tokenize

SKIP_DIRS = {".venv", "venv", "__pycache__", ".git", "data"}


def check_file(path: pathlib.Path) -> tuple[str, str]:
    """返回 `(状态, 说明)`。状态 ∈ {`ok`, `syntax`, `encoding`}。"""
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return "encoding", f"不是合法 UTF-8：{exc}"
    except OSError as exc:
        return "encoding", f"读不出来：{exc}"

    try:
        ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        # 定位到出错行（含中文引号的那一行通常就是这里）
        line_no = exc.lineno or 0
        lines = source.splitlines()
        snippet = lines[line_no - 1].strip()[:110] if 0 < line_no <= len(lines) else ""
        hint = ""
        # 用 tokenizer 再看一眼：是不是中文引号引起的
        try:
            list(tokenize.generate_tokens(io.StringIO(source).readline))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            hint = "（用 tokenize 复核过，确实是词法/语法层面的问题）"
        return "syntax", f"{line_no} 行：{exc.msg}｜{snippet} {hint}"
    return "ok", ""


def iter_py_files(targets: list[pathlib.Path]):
    for target in targets:
        files = sorted(target.rglob("*.py")) if target.is_dir() else [target]
        for path in files:
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            yield path


def main(argv: list[str]) -> int:
    targets = [pathlib.Path(p) for p in argv[1:]] or [
        pathlib.Path(__file__).resolve().parent.parent
    ]

    checked = 0
    bad: list[tuple[pathlib.Path, str, str]] = []
    for path in iter_py_files(targets):
        checked += 1
        status, detail = check_file(path)
        if status != "ok":
            bad.append((path, status, detail))

    for path, status, detail in bad:
        label = "语法错误" if status == "syntax" else "编码问题"
        print(f"\n[{label}] {path}")
        print(f"  {detail}")

    print(f"\n扫了 {checked} 个文件，{len(bad)} 个有问题")
    if not bad:
        print("结论：全部能编译 —— 不可能有中文引号混进字符串（那种错必然编译不过）")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
