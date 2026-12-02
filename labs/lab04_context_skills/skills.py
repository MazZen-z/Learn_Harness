"""
Lab 04 · Module 4: Agent Skills 三层渐进式披露引擎（Progressive Disclosure）

C++ / 游戏引擎类比：Soft Object Path + Streaming + Native Offload
  - Level 1 (元数据常驻): 启动仅解析每个 SKILL.md 顶部的 name + description，
    注入极简索引进静态 system prompt（省 ~85% 前缀 Token，避免规则打架）。
  - Level 2 (按需载入指令): 任务命中时，模型调用 load_skill(name) 动态读取完整 SOP。
  - Level 3 (确定性脚本卸载): 精确计算/格式校验等 LLM 易幻觉步骤，调用
    run_skill_script(skill, script, args) 直接跑 Skill 自带的 Python 脚本返回精确 JSON。
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from labs.lab04_context_skills.projections import estimate_text_tokens


@dataclass(frozen=True)
class SkillDescriptor:
    name: str
    description: str
    triggers: tuple[str, ...]
    skill_md_path: Path
    scripts_dir: Path
    available_scripts: tuple[str, ...]


def _parse_frontmatter(raw_md: str) -> tuple[dict[str, str], str]:
    """零第三方 YAML 依赖的极简 Frontmatter 解析器（支持 key: value 与逗号分隔 triggers）。"""
    lines = raw_md.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw_md

    meta: dict[str, str] = {}
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
        if ":" in lines[i]:
            k, v = lines[i].split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")

    if end_idx == -1:
        return {}, raw_md
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


class SkillRegistry:
    def __init__(self, skills_root: Path) -> None:
        self.skills_root = skills_root.resolve()
        self._skills: dict[str, SkillDescriptor] = {}
        self._discover()

    def _discover(self) -> None:
        if not self.skills_root.is_dir():
            return
        for skill_md in sorted(self.skills_root.glob("*/SKILL.md")):
            raw = skill_md.read_text(encoding="utf-8")
            meta, _ = _parse_frontmatter(raw)
            name = meta.get("name") or skill_md.parent.name
            desc = meta.get("description") or "(no description)"
            triggers = tuple(
                t.strip() for t in meta.get("triggers", "").split(",") if t.strip()
            )
            scripts_dir = skill_md.parent / "scripts"
            scripts = (
                tuple(sorted(p.name for p in scripts_dir.glob("*.py")))
                if scripts_dir.is_dir()
                else ()
            )
            self._skills[name] = SkillDescriptor(
                name=name,
                description=desc,
                triggers=triggers,
                skill_md_path=skill_md,
                scripts_dir=scripts_dir,
                available_scripts=scripts,
            )

    @property
    def skill_names(self) -> list[str]:
        return list(self._skills.keys())

    def render_level1_index(self) -> str:
        """Level 1：极省 Token 的常驻元数据目录（拼进静态 System Prompt）。"""
        if not self._skills:
            return "(No skills registered)"
        lines = [
            "Available Skills (Level-1 Metadata Index — call load_skill(name) ONLY when relevant):"
        ]
        for s in self._skills.values():
            trig = f" | triggers: {', '.join(s.triggers)}" if s.triggers else ""
            lines.append(f"- {s.name}: {s.description}{trig}")
        return "\n".join(lines)

    def render_bloated_all_in_system(self) -> str:
        """反面对照：把所有 SKILL.md 全文硬塞进 System Prompt（用于量化对比 Level 1 省了多少 Token）。"""
        chunks = [
            s.skill_md_path.read_text(encoding="utf-8")
            for s in self._skills.values()
        ]
        return "\n\n---\n\n".join(chunks)

    def measure_level1_savings(self) -> dict[str, float | int]:
        l1_text = self.render_level1_index()
        bloated_text = self.render_bloated_all_in_system()
        l1_tok = estimate_text_tokens(l1_text)
        bloated_tok = estimate_text_tokens(bloated_text)
        saved_pct = round((1.0 - l1_tok / bloated_tok) * 100.0, 1) if bloated_tok > 0 else 0.0
        return {
            "skills_count": len(self._skills),
            "level1_est_tokens": l1_tok,
            "bloated_all_est_tokens": bloated_tok,
            "prefix_token_savings_pct": saved_pct,
        }

    def load_level2(self, skill_name: str) -> tuple[str, bool]:
        """Level 2：按需读取指定 SKILL.md 完整 SOP 与附带脚本清单。"""
        desc = self._skills.get(skill_name)
        if desc is None:
            return (
                f"ERROR: Unknown skill '{skill_name}'. Available skills: {self.skill_names}",
                True,
            )
        raw = desc.skill_md_path.read_text(encoding="utf-8")
        _, body = _parse_frontmatter(raw)
        scripts_note = (
            f"\n\nAvailable Level-3 Scripts (invoke via run_skill_script): {list(desc.available_scripts)}"
            if desc.available_scripts
            else "\n\n(No Level-3 scripts attached)"
        )
        return f"# SKILL [{desc.name}] (Level-2 Instructions)\n\n{body}{scripts_note}", False

    def run_level3_script(
        self,
        skill_name: str,
        script_name: str,
        script_args: list[str],
        workspace_root: Path,
    ) -> tuple[str, bool]:
        """Level 3：在沙箱工作目录内执行 Skill 附带的确定性脚本，避免 LLM 硬算出错。"""
        desc = self._skills.get(skill_name)
        if desc is None:
            return f"ERROR: Unknown skill '{skill_name}'. Available: {self.skill_names}", True
        if script_name not in desc.available_scripts:
            return (
                f"ERROR: Script '{script_name}' not found in skill '{skill_name}'. "
                f"Available scripts: {list(desc.available_scripts)}",
                True,
            )

        script_path = (desc.scripts_dir / script_name).resolve()
        if not script_path.is_relative_to(desc.scripts_dir.resolve()):
            return f"ERROR: Illegal script path '{script_name}'.", True

        cmd = [sys.executable, str(script_path), *script_args]
        try:
            proc = subprocess.run(
                cmd,
                cwd=workspace_root.resolve(),
                capture_output=True,
                text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            return f"ERROR: Skill script '{script_name}' timed out after 30s.", True

        combined = (proc.stdout + "\n" + proc.stderr).strip()
        if len(combined) > 3500:
            combined = combined[:3500] + "\n... [truncated]"
        if proc.returncode != 0:
            return f"ERROR: Script '{script_name}' exited {proc.returncode}:\n{combined}", True
        return combined or "OK (empty stdout)", False
