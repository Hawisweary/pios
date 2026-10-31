#!/usr/bin/env python3
"""PIOS 项目采集器 —— 把 ~/Projects 下的 git 仓库（及 EXTRA_DIRS 里的外部目录）自动同步成 project 实体。

纪律（见对话中的设计决定）：
- 只自动采「描述 + 活动信号」，给 Athena 当上下文；
- **不**从 commits 生成事件（提交数是噪音，不是 depth-4 证据）；
- **不**自动编「功能清单」（易漂移/幻觉）；
- 真正的里程碑（"上线了 X 功能"）由你手动 `pios log project --depth 4`；
- 保留手动编辑：每次只重写 ACTIVITY 块，其余（描述、备注）原样保留。

用法：python3 collectors/projects.py
输出：vault/projects/<name>.md（私有仓库）
"""
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

PROJECTS_DIR = Path.home() / "Projects"
ROOT = Path(__file__).resolve().parent.parent          # ~/Projects/pios
VAULT_PROJECTS = ROOT / "vault" / "projects"

TOOLING = {"pios", "hub"}   # 自建工具——单独归类，配合"≤15% 花在 PIOS 上"的元工作护栏
# 判定一个文件夹是不是"项目"：是 git 仓库，或含以下任一标志文件/目录
PROJECT_MARKERS = ("README.md", "package.json", "Justfile", "pyproject.toml",
                   "backend", "apps", "src-tauri", "requirements.txt")
# ~/Projects 之外的工作目录：实体名 → 路径。实体名与已有节点同名则只刷新其 ACTIVITY 块，不重复建档
EXTRA_DIRS = {
    "NBA_Analytics": Path.home() / "Desktop" / "NBA_Analytics",          # 与 GitHub 同步的工作副本
    "blockchain-dev-decal": Path.home() / "Desktop" / "Blockchain",     # DeCal 作业区（非 git，按文件改动计）
}
# 非 git 目录统计文件改动时跳过的构建产物/依赖
SKIP_DIRS = {".git", "lib", "out", "cache", "node_modules", "target", ".venv", "__pycache__"}
AUTO_START = "<!-- ACTIVITY:START (自动生成，勿手改此块) -->"
AUTO_END = "<!-- ACTIVITY:END -->"


def is_project(d):
    return (d / ".git").exists() or any((d / m).exists() for m in PROJECT_MARKERS)


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return r.stdout.strip()


def readme_desc(repo):
    for name in ("README.md", "readme.md", "Readme.md"):
        f = repo / name
        if not f.exists():
            continue
        for para in f.read_text(errors="ignore").split("\n\n"):
            lines = []
            for l in para.splitlines():
                s = l.strip().lstrip("> ").strip()          # 去引用符
                if not s or s.startswith(("#", "!", "[!", "<", "|", "-", "```")):
                    continue                                 # 跳过标题/徽章/图片/表格/列表
                lines.append(s)
            text = " ".join(lines).strip()
            if len(text) > 20:
                return text[:280]
    return ""


def file_activity(root):
    """非 git 目录的活动信号：近 30 天改过的文件数 + 最近改动日 + 改动集中的子目录。"""
    cutoff = (datetime.now() - timedelta(days=30)).timestamp()
    recent, last = Counter(), 0.0
    for f in root.rglob("*"):
        rel = f.relative_to(root)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts) or not f.is_file():
            continue
        m = f.stat().st_mtime
        last = max(last, m)
        if m >= cutoff:
            recent[rel.parts[1] if len(rel.parts) > 2 else rel.parts[0]] += 1
    return sum(recent.values()), last, ", ".join(d for d, _ in recent.most_common(4))


def activity_block(repo):
    if not (repo / ".git").exists():
        n, last, top = file_activity(repo)
        out = [AUTO_START,
               f"- 非 git 目录 · 近30天改动文件 **{n}** · 最近改动 "
               f"{datetime.fromtimestamp(last):%Y-%m-%d}" if last else "- 非 git 目录 · 暂无文件"]
        if top:
            out.append(f"- 近30天改动集中在：{top}")
        out.append(f"- 同步于 {datetime.now():%Y-%m-%d %H:%M}")
        out.append(AUTO_END)
        return "\n".join(out)
    since = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    total = git(repo, "rev-list", "--count", "HEAD") or "0"
    d30 = git(repo, "rev-list", "--count", f"--since={since}", "HEAD") or "0"
    last = git(repo, "log", "-1", "--format=%cd", "--date=short")
    files = git(repo, "log", f"--since={since}", "--name-only", "--format=").splitlines()
    dirs = Counter(f.split("/")[0] for f in files if f.strip())
    top = ", ".join(d for d, _ in dirs.most_common(4))
    out = [AUTO_START,
           f"- 总提交 **{total}** · 近30天 **{d30}** · 最近提交 {last or '—'}"]
    if top:
        out.append(f"- 近30天改动集中在：{top}")
    out.append(f"- 同步于 {datetime.now():%Y-%m-%d %H:%M}")
    out.append(AUTO_END)
    return "\n".join(out)


def upsert(name, repo):
    VAULT_PROJECTS.mkdir(parents=True, exist_ok=True)
    f = VAULT_PROJECTS / f"{name}.md"
    block = activity_block(repo)
    if f.exists():
        t = f.read_text()
        if AUTO_START in t and AUTO_END in t:
            t = re.sub(re.escape(AUTO_START) + ".*?" + re.escape(AUTO_END),
                       lambda _: block, t, flags=re.S)
        else:
            t = t.rstrip() + "\n\n" + block + "\n"
        f.write_text(t)
        return "updated"
    category = "tooling" if name in TOOLING else "project"
    desc = readme_desc(repo) or "（补一句这个项目是做什么的）"
    f.write_text(f"""---
type: project
id: project:{name}
name: {name}
repo: {str(repo).replace(str(Path.home()), '~')}
category: {category}
status: active
---

# {name}

{desc}

{block}

## 备注（手动：里程碑、想法、关联的技能/概念）
""")
    return "created"


def main():
    if not PROJECTS_DIR.exists():
        print("找不到 ~/Projects")
        return
    results = []
    for d in sorted(PROJECTS_DIR.iterdir()):
        if d.is_dir() and not d.name.startswith(".") and is_project(d):
            results.append((d.name, upsert(d.name, d)))
    for name, d in EXTRA_DIRS.items():
        if d.is_dir():
            results.append((name, upsert(name, d)))
        else:
            print(f"  ⚠ 找不到 {d}（EXTRA_DIRS.{name}），跳过")
    for name, action in results:
        print(f"  {action:8} project:{name}")
    print(f"同步 {len(results)} 个项目 → vault/projects/")


if __name__ == "__main__":
    main()
