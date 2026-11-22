"""Project discovery, analysis and active-project management."""
from __future__ import annotations

import asyncio
import json
import os
import re
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field

from memory.manager import MemoryManager
from memory.models import Project
from services.permissions import PathZone
from tools.base import Decision, Risk, Tool, ToolContext, ToolResult, path_decision, safe_resolve

LANG_BY_EXT = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".cs": "C#", ".java": "Java", ".kt": "Kotlin", ".go": "Go", ".rs": "Rust", ".cpp": "C++", ".cc": "C++",
    ".c": "C", ".h": "C/C++", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".html": "HTML", ".css": "CSS",
    ".scss": "CSS", ".sql": "SQL", ".ps1": "PowerShell", ".sh": "Shell", ".lua": "Lua", ".dart": "Dart",
    ".vue": "Vue", ".svelte": "Svelte", ".ipynb": "Jupyter",
}
MARKERS = ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile", "package.json", "Cargo.toml",
           "go.mod", "pom.xml", "build.gradle", "composer.json", "Gemfile", ".git"]
PY_FRAMEWORKS = ["fastapi", "django", "flask", "pyside6", "pyqt5", "pyqt6", "tkinter", "streamlit", "pytest",
                 "pandas", "numpy", "torch", "tensorflow", "sqlalchemy", "pydantic", "celery", "scrapy", "kivy",
                 "pygame", "aiohttp", "typer", "click"]
JS_FRAMEWORKS = ["react", "next", "vue", "nuxt", "svelte", "angular", "express", "electron", "vite", "jest",
                 "tailwindcss", "nestjs"]


def _walk_limited(root: Path, excluded: set[str], max_files: int = 5000):
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in excluded and not d.startswith(".")]
        for f in filenames:
            yield Path(dirpath) / f
            count += 1
            if count >= max_files:
                return


def analyze_project(root: Path, excluded: list[str]) -> dict:
    excl = {e.lower() for e in excluded}
    langs: Counter[str] = Counter()
    frameworks: set[str] = set()
    tests = 0
    entry_points = []
    for f in _walk_limited(root, excl):
        lang = LANG_BY_EXT.get(f.suffix.lower())
        if lang:
            langs[lang] += 1
        name = f.name.lower()
        if name.startswith("test_") or name.endswith("_test.py") or ".test." in name or ".spec." in name:
            tests += 1
        if name in ("main.py", "app.py", "manage.py", "__main__.py", "index.js", "main.ts", "server.js") and \
                len(f.relative_to(root).parts) <= 2:
            entry_points.append(str(f.relative_to(root)))
    deps_text = ""
    for dep_file in ("requirements.txt", "pyproject.toml", "setup.py", "Pipfile"):
        p = root / dep_file
        if p.is_file():
            try:
                deps_text += p.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                pass
    for fw in PY_FRAMEWORKS:
        if re.search(rf"(^|[\s\"'\[,]){re.escape(fw)}([\s\"'<>=~!\],;]|$)", deps_text, re.MULTILINE):
            frameworks.add(fw)
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
            for fw in JS_FRAMEWORKS:
                if fw in deps or f"@{fw}/core" in deps:
                    frameworks.add(fw)
        except (OSError, json.JSONDecodeError):
            pass
    tree = []
    try:
        for entry in sorted(root.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:60]:
            if entry.name.lower() in excl or entry.name.startswith("."):
                continue
            if entry.is_dir():
                kids = [c.name for c in sorted(entry.iterdir())[:12] if not c.name.startswith(".")]
                tree.append(f"{entry.name}/  " + ", ".join(kids))
            else:
                tree.append(entry.name)
    except OSError:
        pass
    return {
        "name": root.name,
        "path": str(root),
        "languages": [l for l, _ in langs.most_common(6)],
        "language_counts": dict(langs.most_common(10)),
        "frameworks": sorted(frameworks),
        "test_files": tests,
        "entry_points": entry_points[:10],
        "has_git": (root / ".git").exists(),
        "has_venv": any((root / v / "Scripts" / "python.exe").exists() for v in (".venv", "venv", "env")),
        "structure": "\n".join(tree),
    }


def register_project(memory: MemoryManager, root: Path, excluded: list[str], instructions: str | None = None) -> Project:
    info = analyze_project(root, excluded)
    return memory.projects.upsert(info["name"], str(root), info["languages"], info["frameworks"], info["structure"],
                                  instructions)


def format_analysis(info: dict) -> str:
    return "\n".join([
        f"Project: {info['name']}", f"Path: {info['path']}",
        f"Languages: {', '.join(info['languages']) or 'unknown'} {info['language_counts']}",
        f"Frameworks/libraries: {', '.join(info['frameworks']) or 'none detected'}",
        f"Entry points: {', '.join(info['entry_points']) or 'none detected'}",
        f"Test files: {info['test_files']}  Git: {info['has_git']}  Virtualenv: {info['has_venv']}",
        "Top-level structure:", info["structure"] or "(empty)",
    ])


class AnalyzeProjectArgs(BaseModel):
    path: str | None = Field(None, description="Project folder. Defaults to the active project.")


class AnalyzeProjectTool(Tool):
    name = "analyze_project"
    description = "Analyze a project folder: languages, frameworks, entry points, tests and top-level structure."
    Args = AnalyzeProjectArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: AnalyzeProjectArgs) -> str:
        return "Analyzing project structure"

    async def authorize(self, args: AnalyzeProjectArgs, ctx: ToolContext) -> Decision:
        if not args.path and not ctx.project_path:
            return Decision.deny("No path given and no active project is set.")
        target = safe_resolve(ctx, args.path or str(ctx.project_path))
        if isinstance(target, Decision):
            return target
        return path_decision(self, ctx, target, write=False, action=f"Analyze project {target.path}")

    async def run(self, args: AnalyzeProjectArgs, ctx: ToolContext) -> ToolResult:
        root = ctx.resolve(args.path or str(ctx.project_path)).path
        if not root.is_dir():
            return ToolResult.fail(f"Not a directory: {root}")
        info = await asyncio.to_thread(analyze_project, root, ctx.settings.excluded_dirs)
        return ToolResult(ok=True, output=format_analysis(info), data=info)


class FindProjectsArgs(BaseModel):
    root: str | None = Field(None, description="Folder to search. Defaults to all workspace roots.")
    language: str | None = Field(None, description="Optional language filter, e.g. 'Python'.")
    max_depth: int = Field(4, ge=1, le=8)


class FindProjectsTool(Tool):
    name = "find_projects"
    description = ("Find software projects (folders with pyproject.toml, requirements.txt, package.json, .git, etc.) "
                   "inside the workspace or a given folder, optionally filtered by language.")
    Args = FindProjectsArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: FindProjectsArgs) -> str:
        return f"Looking for {args.language + ' ' if args.language else ''}projects"

    async def authorize(self, args: FindProjectsArgs, ctx: ToolContext) -> Decision:
        if not args.root:
            return Decision.allow() if ctx.guard.roots else Decision.deny("No workspace folder is configured.")
        target = safe_resolve(ctx, args.root)
        if isinstance(target, Decision):
            return target
        if ctx.guard.is_drive_root_or_home(target.path) and target.zone is not PathZone.WORKSPACE:
            return Decision.deny("Choose a more specific folder than a drive root or your whole home folder.")
        return path_decision(self, ctx, target, write=False, action=f"Search for projects in {target.path}")

    async def run(self, args: FindProjectsArgs, ctx: ToolContext) -> ToolResult:
        roots = [ctx.resolve(args.root).path] if args.root else list(ctx.guard.roots)
        return await asyncio.to_thread(self._find, roots, args, ctx)

    def _find(self, roots: list[Path], args: FindProjectsArgs, ctx: ToolContext) -> ToolResult:
        excl = {e.lower() for e in ctx.settings.excluded_dirs}
        found: list[dict] = []
        for root in roots:
            base = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                names = set(filenames) | set(dirnames)
                dirnames[:] = [d for d in dirnames if d.lower() not in excl and not d.startswith(".")]
                markers = [m for m in MARKERS if m in names]
                if markers:
                    info = analyze_project(cur, ctx.settings.excluded_dirs) if args.language else None
                    if info is None or args.language.lower() in [l.lower() for l in info["languages"]]:
                        found.append({"path": str(cur), "markers": markers,
                                      "languages": info["languages"] if info else []})
                    dirnames[:] = []  # don't descend into a project's subfolders
                if len(cur.parts) - base >= args.max_depth:
                    dirnames[:] = []
                if len(found) >= 200:
                    break
        lines = [f"{f['path']}  [{', '.join(f['markers'])}]" + (f"  {', '.join(f['languages'])}" if f["languages"] else "")
                 for f in found]
        header = f"Found {len(found)} project(s) under {', '.join(map(str, roots))}"
        return ToolResult(ok=True, output=header + ("\n" + "\n".join(lines) if lines else ""), data={"projects": found})


class SetActiveProjectArgs(BaseModel):
    path: str = Field(..., description="Project folder to make the active project.")
    instructions: str | None = Field(None, description="Optional project-specific instructions to remember.")


class SetActiveProjectTool(Tool):
    name = "set_active_project"
    description = ("Register a folder as a project (analyzing it) and make it ORBIT's active project, persisted "
                   "across sessions. Use when the user says which project they are working on.")
    Args = SetActiveProjectArgs
    risk = Risk.WRITE

    def label(self, args: SetActiveProjectArgs) -> str:
        return f"Setting active project to {Path(args.path).name}"

    async def authorize(self, args: SetActiveProjectArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        if not target.path.is_dir():
            return Decision.deny(f"Not a directory: {target.path}")
        return path_decision(self, ctx, target, write=False, action=f"Use {target.path} as the active project")

    async def run(self, args: SetActiveProjectArgs, ctx: ToolContext) -> ToolResult:
        root = ctx.resolve(args.path).path
        project = await asyncio.to_thread(register_project, ctx.memory, root, ctx.settings.excluded_dirs,
                                          args.instructions)
        ctx.memory.set_active_project(project)
        ctx.emit("project_changed", {"project": project.model_dump()})
        return ToolResult(ok=True, output=f"Active project is now '{project.name}' ({project.path}). "
                          f"Languages: {', '.join(project.languages) or 'unknown'}; "
                          f"frameworks: {', '.join(project.frameworks) or 'none detected'}.",
                          data={"project_id": project.id})


class ProjectContextArgs(BaseModel):
    pass


class GetProjectContextTool(Tool):
    name = "get_project_context"
    description = "Get the active project's stored metadata, instructions and recent task summaries."
    Args = ProjectContextArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args) -> str:
        return "Recalling project context"

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()

    async def run(self, args, ctx: ToolContext) -> ToolResult:
        project = ctx.memory.active_project()
        if not project:
            known = ctx.memory.projects.list()
            names = "; ".join(f"{p.name} ({p.path})" for p in known[:10]) or "none"
            return ToolResult(ok=True, output=f"No active project is set. Known projects: {names}")
        tasks = ctx.memory.recent_task_summaries(project.id, limit=8)
        notes = [m.content for m in ctx.memory.memories.list(project_id=project.id, include_global=False, limit=20)]
        out = [f"Active project: {project.name}", f"Path: {project.path}",
               f"Languages: {', '.join(project.languages)}", f"Frameworks: {', '.join(project.frameworks)}",
               f"Instructions: {project.instructions or '(none)'}", "Structure:", project.structure,
               "Project notes:", *(notes or ["(none)"]), "Recent tasks:", *(tasks or ["(none)"])]
        return ToolResult(ok=True, output="\n".join(out))


PROJECT_TOOLS: list[type[Tool]] = [AnalyzeProjectTool, FindProjectsTool, SetActiveProjectTool, GetProjectContextTool]
