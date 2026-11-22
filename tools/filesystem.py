"""Filesystem tools confined to workspace boundaries."""
from __future__ import annotations

import asyncio
import difflib
import fnmatch
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from services.permissions import PathZone
from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult, path_decision, safe_resolve

MAX_READ_BYTES = 2_000_000
TEXT_SNIFF = 4096


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\x00" in fh.read(TEXT_SNIFF)
    except OSError:
        return False


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8", "utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _short(path: Path) -> str:
    return path.name or str(path)


def _diff(old: str, new: str, name: str, limit: int = 12_000) -> str:
    diff = "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile=f"a/{name}", tofile=f"b/{name}"))
    return diff[:limit] + ("\n... (diff truncated)" if len(diff) > limit else "")


def backup_file(ctx: ToolContext, path: Path) -> Path | None:
    if not path.is_file():
        return None
    dest_dir = ctx.data_dir / "backups" / "files" / ctx.state.id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{int(time.time() * 1000)}_{path.name}"
    shutil.copy2(path, dest)
    return dest


# ----------------------------------------------------------------- read tools

class ListDirectoryArgs(BaseModel):
    path: str = Field(".", description="Directory path (absolute, or relative to the active project/workspace).")
    show_hidden: bool = False
    max_entries: int = Field(150, ge=1, le=1000)


class ListDirectoryTool(Tool):
    name = "list_directory"
    description = "List files and folders in a directory with sizes and modification times."
    Args = ListDirectoryArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: ListDirectoryArgs) -> str:
        return f"Listing {args.path}"

    async def authorize(self, args: ListDirectoryArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        return path_decision(self, ctx, target, write=False, action=f"List directory {target.path}")

    async def run(self, args: ListDirectoryArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        if not target.is_dir():
            return ToolResult.fail(f"Not a directory: {target}")
        entries = []
        excluded = {d.lower() for d in ctx.settings.excluded_dirs}
        for entry in sorted(os.scandir(target), key=lambda e: (not e.is_dir(), e.name.lower())):
            if not args.show_hidden and entry.name.startswith("."):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            is_dir = entry.is_dir()
            note = " (excluded from search)" if is_dir and entry.name.lower() in excluded else ""
            size = "" if is_dir else f"{st.st_size:>10,} B"
            entries.append(f"{'[DIR] ' if is_dir else '      '}{entry.name}{'/' if is_dir else ''}  {size}  "
                           f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}{note}")
            if len(entries) >= args.max_entries:
                entries.append(f"... (stopped at {args.max_entries} entries)")
                break
        body = "\n".join(entries) or "(empty directory)"
        return ToolResult(ok=True, output=f"Directory: {target}\n{body}", data={"count": len(entries)})


class SearchFilesArgs(BaseModel):
    pattern: str = Field("*", description="Glob for file names, e.g. '*.py' or 'README*'.")
    root: str | None = Field(None, description="Directory to search. Defaults to the active project or each workspace root.")
    contains: str | None = Field(None, description="Optional case-insensitive text the file content must contain.")
    max_results: int = Field(100, ge=1, le=1000)
    max_depth: int = Field(12, ge=1, le=40)


class SearchFilesTool(Tool):
    name = "search_files"
    description = ("Recursively search for files by name glob and optional content text. Skips excluded folders "
                   "(.git, node_modules, virtualenvs, caches). Never scans the whole computer: searches the given root "
                   "or the configured workspace roots.")
    Args = SearchFilesArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: SearchFilesArgs) -> str:
        what = f"'{args.contains}' in " if args.contains else ""
        return f"Searching {what}{args.pattern} files"

    def _roots(self, args: SearchFilesArgs, ctx: ToolContext):
        if args.root:
            return [safe_resolve(ctx, args.root)]
        if ctx.project_path:
            return [safe_resolve(ctx, str(ctx.project_path))]
        return [safe_resolve(ctx, str(r)) for r in ctx.guard.roots]

    async def authorize(self, args: SearchFilesArgs, ctx: ToolContext) -> Decision:
        roots = self._roots(args, ctx)
        if not roots:
            return Decision.deny("No workspace folder is configured and no search root was given.")
        for r in roots:
            if isinstance(r, Decision):
                return r
            if ctx.guard.is_drive_root_or_home(r.path) and r.zone is not PathZone.WORKSPACE:
                return Decision.deny(f"Refusing to scan {r.path} entirely. Choose a more specific folder.")
            d = path_decision(self, ctx, r, write=False, action=f"Search files in {r.path}")
            if d.kind != "allow":
                return d
        return Decision.allow()

    async def run(self, args: SearchFilesArgs, ctx: ToolContext) -> ToolResult:
        roots = [r.path for r in self._roots(args, ctx)]  # type: ignore[union-attr]
        return await asyncio.to_thread(self._search, roots, args, ctx)

    def _search(self, roots: list[Path], args: SearchFilesArgs, ctx: ToolContext) -> ToolResult:
        excluded = {d.lower() for d in ctx.settings.excluded_dirs}
        needle = args.contains.lower() if args.contains else None
        results: list[str] = []
        scanned = 0
        deadline = time.monotonic() + max(5, ctx.settings.tool_timeout_seconds - 5)
        truncated = False
        for root in roots:
            if not root.is_dir():
                continue
            base_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                current = Path(dirpath)
                if len(current.parts) - base_depth >= args.max_depth:
                    dirnames[:] = []
                dirnames[:] = [d for d in dirnames if d.lower() not in excluded and not d.startswith(".")
                               and ctx.guard.zone_of(current / d) is not PathZone.PROTECTED]
                for fname in filenames:
                    if not fnmatch.fnmatch(fname.lower(), args.pattern.lower()):
                        continue
                    fpath = current / fname
                    scanned += 1
                    if needle:
                        try:
                            if fpath.stat().st_size > MAX_READ_BYTES or _is_binary(fpath):
                                continue
                            if needle not in _read_text(fpath).lower():
                                continue
                        except OSError:
                            continue
                    results.append(str(fpath))
                    if len(results) >= args.max_results:
                        truncated = True
                        break
                if truncated or time.monotonic() > deadline:
                    truncated = True
                    break
            if truncated:
                break
        header = f"Found {len(results)} file(s) matching '{args.pattern}'" + (f" containing '{args.contains}'" if needle else "")
        header += f" under {', '.join(map(str, roots))}"
        if truncated:
            header += " (results truncated; narrow the search)"
        return ToolResult(ok=True, output=header + ("\n" + "\n".join(results) if results else ""),
                          data={"count": len(results), "files": results[:50]})


class ReadFileArgs(BaseModel):
    path: str
    start_line: int = Field(1, ge=1)
    max_lines: int = Field(250, ge=1, le=2000)


class ReadFileTool(Tool):
    name = "read_file"
    description = "Read a text file. Returns numbered lines. Use start_line/max_lines for large files."
    Args = ReadFileArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: ReadFileArgs) -> str:
        return f"Reading {Path(args.path).name}"

    async def authorize(self, args: ReadFileArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        return path_decision(self, ctx, target, write=False, action=f"Read file {target.path}")

    async def run(self, args: ReadFileArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        if not target.is_file():
            return ToolResult.fail(f"File not found: {target}")
        if target.stat().st_size > MAX_READ_BYTES:
            return ToolResult.fail(f"File is too large to read ({target.stat().st_size:,} bytes).")
        if _is_binary(target):
            return ToolResult.fail(f"{target} appears to be a binary file.")
        lines = _read_text(target).splitlines()
        start = args.start_line - 1
        chunk = lines[start:start + args.max_lines]
        numbered = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(chunk, start=args.start_line))
        more = len(lines) - (start + len(chunk))
        footer = f"\n... ({more} more lines; continue with start_line={start + len(chunk) + 1})" if more > 0 else ""
        return ToolResult(ok=True, output=f"File: {target} ({len(lines)} lines)\n{numbered}{footer}",
                          data={"lines": len(lines)})


class FileInfoArgs(BaseModel):
    path: str


class FileInfoTool(Tool):
    name = "file_info"
    description = "Get metadata for a file or folder: type, size, created/modified times, line count for text files."
    Args = FileInfoArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: FileInfoArgs) -> str:
        return f"Inspecting {Path(args.path).name}"

    async def authorize(self, args: FileInfoArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        return path_decision(self, ctx, target, write=False, action=f"Inspect {target.path}")

    async def run(self, args: FileInfoArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        if not target.exists():
            return ToolResult(ok=True, output=f"{target} does not exist.", data={"exists": False})
        st = target.stat()
        info = {
            "path": str(target), "exists": True, "type": "directory" if target.is_dir() else "file",
            "size_bytes": st.st_size, "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "created": datetime.fromtimestamp(st.st_ctime).isoformat(timespec="seconds"),
        }
        if target.is_file() and st.st_size <= MAX_READ_BYTES and not _is_binary(target):
            info["lines"] = len(_read_text(target).splitlines())
        return ToolResult(ok=True, output="\n".join(f"{k}: {v}" for k, v in info.items()), data=info)


# ---------------------------------------------------------------- write tools

class CreateDirectoryArgs(BaseModel):
    path: str


class CreateDirectoryTool(Tool):
    name = "create_directory"
    description = "Create a directory (and missing parents)."
    Args = CreateDirectoryArgs
    risk = Risk.WRITE

    def label(self, args: CreateDirectoryArgs) -> str:
        return f"Creating folder {Path(args.path).name}"

    async def authorize(self, args: CreateDirectoryArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        return path_decision(self, ctx, target, write=True, action=f"Create directory {target.path}")

    async def run(self, args: CreateDirectoryArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        if target.exists() and not target.is_dir():
            return ToolResult.fail(f"A file already exists at {target}.")
        existed = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        return ToolResult(ok=True, output=f"{'Directory already existed' if existed else 'Created directory'}: {target}",
                          files_changed=[] if existed else [str(target)])


class WriteFileArgs(BaseModel):
    path: str
    content: str
    overwrite: bool = Field(False, description="Must be true to replace an existing file (requires user approval).")


class WriteFileTool(Tool):
    name = "write_file"
    description = ("Create a new text file with the given content (parent folders are created). Replacing an existing "
                   "file requires overwrite=true and user approval; prefer edit_file for changes to existing files.")
    Args = WriteFileArgs
    risk = Risk.WRITE

    def label(self, args: WriteFileArgs) -> str:
        return f"Writing {Path(args.path).name}"

    async def authorize(self, args: WriteFileArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        exists = target.path.exists()
        if exists and target.path.is_dir():
            return Decision.deny(f"{target.path} is a directory.")
        if exists and not args.overwrite:
            return Decision.deny(f"{target.path} already exists. Use edit_file, or set overwrite=true to replace it.")
        preview = None
        if exists:
            try:
                preview = _diff(_read_text(target.path), args.content, target.path.name)
            except OSError:
                preview = None
        else:
            preview = args.content[:4000]
        overwriting = exists and target.zone is PathZone.WORKSPACE and not ctx.settings.auto_approve_workspace_edits
        return path_decision(self, ctx, target, write=True, preview=preview, always_ask=overwriting,
                             action=f"{'Overwrite' if exists else 'Create'} file {target.path}")

    async def run(self, args: WriteFileArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = backup_file(ctx, target)
        target.write_text(args.content, encoding="utf-8", newline="")
        verb = "Overwrote" if backup else "Created"
        extra = f" (previous version backed up to {backup})" if backup else ""
        lines = args.content.count("\n") + (0 if args.content.endswith("\n") or not args.content else 1)
        return ToolResult(ok=True, output=f"{verb} {target} ({lines} lines){extra}", files_changed=[str(target)])


class EditFileArgs(BaseModel):
    path: str
    old_text: str = Field(..., description="Exact text to replace. Must match the file exactly, including indentation.")
    new_text: str
    replace_all: bool = False


class EditFileTool(Tool):
    name = "edit_file"
    description = ("Edit an existing file by replacing an exact text snippet. old_text must occur exactly once unless "
                   "replace_all=true. Read the file first. Shows the user a diff when approval is needed.")
    Args = EditFileArgs
    risk = Risk.WRITE

    def label(self, args: EditFileArgs) -> str:
        return f"Editing {Path(args.path).name}"

    def _apply(self, text: str, args: EditFileArgs) -> tuple[str | None, str]:
        count = text.count(args.old_text)
        if not args.old_text:
            return None, "old_text is empty."
        if count == 0:
            return None, "old_text was not found in the file. Re-read the file and copy the text exactly."
        if count > 1 and not args.replace_all:
            return None, f"old_text occurs {count} times. Add surrounding context or set replace_all=true."
        return text.replace(args.old_text, args.new_text) if args.replace_all else text.replace(args.old_text, args.new_text, 1), ""

    async def authorize(self, args: EditFileArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        if not target.path.is_file():
            return Decision.deny(f"File not found: {target.path}")
        original = _read_text(target.path)
        updated, err = self._apply(original, args)
        if updated is None:
            return Decision.deny(err)
        ask = target.zone is PathZone.WORKSPACE and not ctx.settings.auto_approve_workspace_edits
        return path_decision(self, ctx, target, write=True, always_ask=ask,
                             preview=_diff(original, updated, target.path.name),
                             action=f"Edit file {target.path}")

    async def run(self, args: EditFileArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        original = _read_text(target)
        updated, err = self._apply(original, args)
        if updated is None:
            return ToolResult.fail(err)
        backup = backup_file(ctx, target)
        target.write_text(updated, encoding="utf-8", newline="")
        diff = _diff(original, updated, target.name, limit=4000)
        return ToolResult(ok=True, output=f"Edited {target} (backup: {backup})\n{diff}", files_changed=[str(target)])


class MovePathArgs(BaseModel):
    source: str
    destination: str = Field(..., description="Destination path. Existing files are never overwritten.")


class MovePathTool(Tool):
    name = "move_path"
    description = "Move or rename a file or folder. Never overwrites an existing destination. Requires approval."
    Args = MovePathArgs
    risk = Risk.WRITE

    def label(self, args: MovePathArgs) -> str:
        return f"Moving {Path(args.source).name}"

    async def authorize(self, args: MovePathArgs, ctx: ToolContext) -> Decision:
        src, dst = safe_resolve(ctx, args.source), safe_resolve(ctx, args.destination)
        for t in (src, dst):
            if isinstance(t, Decision):
                return t
        if not src.path.exists():
            return Decision.deny(f"Source does not exist: {src.path}")
        final = dst.path / src.path.name if dst.path.is_dir() else dst.path
        if final.exists():
            return Decision.deny(f"Destination already exists: {final}")
        for t in (src, dst):
            if t.zone is PathZone.PROTECTED:
                return Decision.deny(f"{t.path} is protected.")
        if src.zone is PathZone.OUTSIDE or dst.zone is PathZone.OUTSIDE or not ctx.settings.auto_approve_workspace_edits:
            if ctx.state.has_grant("move_path:task"):
                return Decision.allow()
            return Decision.ask(PermissionRequest(
                tool=self.name, action=f"Move {src.path} -> {final}", risk=self.risk,
                resources=[str(src.path), str(final)], reason="Moving files changes where your data lives.",
                grant_key="move_path:task"))
        return Decision.allow()

    async def run(self, args: MovePathArgs, ctx: ToolContext) -> ToolResult:
        src, dst = ctx.resolve(args.source).path, ctx.resolve(args.destination).path
        final = dst / src.name if dst.is_dir() else dst
        if final.exists():
            return ToolResult.fail(f"Destination already exists: {final}")
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(final))
        return ToolResult(ok=True, output=f"Moved {src} -> {final}", files_changed=[str(src), str(final)])


class DeletePathArgs(BaseModel):
    path: str
    reason: str = Field(..., description="Why this deletion is needed (shown to the user).")


class DeletePathTool(Tool):
    name = "delete_path"
    description = ("Delete a file or folder. ALWAYS requires explicit user confirmation. Items are moved to ORBIT's "
                   "recovery folder rather than permanently erased. Never delete via run_command.")
    Args = DeletePathArgs
    risk = Risk.DESTRUCTIVE

    def label(self, args: DeletePathArgs) -> str:
        return f"Deleting {Path(args.path).name}"

    async def authorize(self, args: DeletePathArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        p = target.path
        if target.zone is PathZone.PROTECTED:
            return Decision.deny(f"{p} is protected.")
        if ctx.guard.is_drive_root_or_home(p) or any(p == r for r in ctx.guard.roots):
            return Decision.deny(f"Refusing to delete {p}: it is a drive root, your home folder, or a workspace root. "
                                 "Delete specific items inside it instead.")
        if not p.exists():
            return Decision.deny(f"Nothing to delete: {p} does not exist.")
        files, dirs, size, sample = 0, 0, 0, []
        if p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p):
                dirs += len(dirnames)
                for f in filenames:
                    files += 1
                    try:
                        size += (Path(dirpath) / f).stat().st_size
                    except OSError:
                        pass
                    if len(sample) < 25:
                        sample.append(str(Path(dirpath, f).relative_to(p)))
        else:
            files, size = 1, p.stat().st_size
        summary = f"{files} file(s), {dirs} folder(s), {size / 1_048_576:.2f} MB"
        preview = f"Affected: {summary}\n" + "\n".join(sample) + ("\n..." if files > len(sample) else "")
        return Decision.ask(PermissionRequest(
            tool=self.name, action=f"Delete {p}", risk=self.risk, resources=[str(p)], preview=preview,
            reason=f"{args.reason}\nThe items will be moved to ORBIT's recovery folder ({summary}).",
        ))

    async def run(self, args: DeletePathArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        trash = ctx.data_dir / "trash" / f"{datetime.now():%Y%m%d-%H%M%S}-{ctx.state.id}"
        trash.mkdir(parents=True, exist_ok=True)
        dest = trash / target.name
        shutil.move(str(target), str(dest))
        return ToolResult(ok=True, output=f"Deleted {target} (recoverable copy at {dest})", files_changed=[str(target)])


FILESYSTEM_TOOLS: list[type[Tool]] = [
    ListDirectoryTool, SearchFilesTool, ReadFileTool, FileInfoTool,
    CreateDirectoryTool, WriteFileTool, EditFileTool, MovePathTool, DeletePathTool,
]
