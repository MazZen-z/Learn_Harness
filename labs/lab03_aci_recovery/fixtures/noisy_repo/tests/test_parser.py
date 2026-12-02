"""Noisy test suite for INI loader (emits heavy telemetry noise to test ACI distillation)."""

from src.parser.ini_loader import parse_ini, strip_inline_comment


def _emit_noisy_telemetry(tag: str) -> None:
    for i in range(90):
        print(
            f"[TELEMETRY] {tag} lexer_state=SCAN_TOKEN buffer_page={i:03d} "
            f"encoding=utf-8_strict arena_bytes={4096 + i * 16}"
        )
    print(f"[INFO] {tag} parser fixture ready")


def test_inline_comment_and_duplicate_sections() -> None:
    _emit_noisy_telemetry("ini_parser_suite")

    # Assertion 1: 保留色值/紧邻 '#' 与双引号内 '#'，仅剥离空白后的未加引号尾部注释
    assert strip_inline_comment("#ff00aa # brand accent") == "#ff00aa"
    assert strip_inline_comment('"a # b" # trailing comment') == '"a # b"'
    assert strip_inline_comment("https://example.com/docs#anchor ; inline note") == "https://example.com/docs#anchor"

    # Assertion 2: 同名 [section] 重复出现时必须合并旧键而非清空覆盖
    cfg = parse_ini(
        """
        [theme]
        accent = #ff00aa # primary color
        label = "Title # 1" # quoted hash

        [network]
        url = https://example.com/docs#v2

        [theme]
        mode = dark
        """
    )
    assert cfg["theme"] == {
        "accent": "#ff00aa",
        "label": "Title # 1",
        "mode": "dark",
    }
    assert cfg["network"]["url"] == "https://example.com/docs#v2"
