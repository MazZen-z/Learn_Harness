"""
INI Loader Fixture (Dual-Bug Multi-Region Module)
包含两处相距约 60 行的独立 Bug：
  - Bug 1 (顶部): strip_inline_comment 粗暴按 '#' 切分，破坏引号内或 URL/色值里的 '#'。
  - Bug 2 (底部): 遇到同名 [section] 重复出现时直接覆盖重建 dict，丢失前面已解析的键。
"""

from __future__ import annotations


def strip_inline_comment(value: str) -> str:
    """
    去除未加引号的尾部注释（规则：仅当 '#' 或 ';' 前面有空白字符且不在双引号内时视为行内注释）。
    示例：
      - 'hello # trailing note'   -> 'hello'
      - 'color=#ff00aa'           -> 'color=#ff00aa' (无前置空白，保留)
      - '"a # b" # comment'       -> '"a # b"' (引号内 '#' 保留)
    """
    # BUG 1: 直接 value.split("#")[0]，误伤引号内或紧贴字符的 '#'（如色值 #ff00aa）
    return value.split("#")[0].strip()


def unquote_value(raw: str) -> str:
    """辅助函数：若首尾成对双引号包裹，则剥去外层双引号。"""
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def normalize_key(key: str) -> str:
    """辅助函数：统一转为小写并去空白。"""
    cleaned = key.strip().lower()
    if not cleaned:
        raise ValueError("Empty INI key is not allowed")
    return cleaned


def is_section_header(line: str) -> bool:
    """辅助函数：判断是否为 [section] 头。"""
    s = line.strip()
    return len(s) >= 3 and s.startswith("[") and s.endswith("]")


def parse_ini(raw_text: str) -> dict[str, dict[str, str]]:
    """
    解析简易 INI 配置文本：
      - 忽略空行与整行注释（以 '#' 或 ';' 开头）
      - 支持 [section] 头；若同一 section 多次出现，应**合并**键值而非覆盖丢弃旧键
      - 键值对按首个 '=' 切分，调用 strip_inline_comment 与 unquote_value 处理值
    """
    sections: dict[str, dict[str, str]] = {}
    current_section = "default"

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if is_section_header(line):
            current_section = line[1:-1].strip().lower()
            # BUG 2: 直接重建空 dict，覆盖掉同名 section 此前已解析的所有键
            sections[current_section] = {}
            continue
        if "=" not in line:
            raise ValueError(f"Malformed INI line (missing '='): {line}")
        k_raw, v_raw = line.split("=", 1)
        key = normalize_key(k_raw)
        val = unquote_value(strip_inline_comment(v_raw))
        sections.setdefault(current_section, {})[key] = val

    return sections
