"""Permission enforcement outside the model's control: workspace boundaries and command policy."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class PathZone(str, Enum):
    WORKSPACE = "workspace"
    OUTSIDE = "outside"
    PROTECTED = "protected"


SENSITIVE_NAMES = {
    ".env", "id_rsa", "id_ed25519", "id_ecdsa", "credentials", "credentials.json",
    ".netrc", ".pypirc", ".npmrc", "secrets.json", "known_hosts",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".kdbx", ".ppk"}


def _norm(p: Path) -> str:
    return os.path.normcase(str(p))


def is_within(child: Path, parent: Path) -> bool:
    c, p = _norm(child), _norm(parent).rstrip("\\/")
    return c == p or c.startswith(p + os.sep)


def default_protected_paths(data_dir: Path | None = None) -> list[Path]:
    home = Path.home()
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    paths = [
        windir,
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("ProgramData", r"C:\ProgramData")),
        home / ".ssh", home / ".aws", home / ".gnupg", home / ".azure", home / ".kube",
        home / "AppData" / "Roaming" / "Microsoft" / "Credentials",
        home / "AppData" / "Local" / "Microsoft" / "Credentials",
        home / "AppData" / "Roaming" / "Microsoft" / "Protect",
        home / "AppData" / "Local" / "Google" / "Chrome" / "User Data",
        home / "AppData" / "Local" / "Microsoft" / "Edge" / "User Data",
        home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles",
    ]
    if data_dir is not None:
        paths.append(data_dir)
    return [p.resolve() for p in paths]


class PathAccessError(Exception):
    pass


@dataclass
class ResolvedPath:
    path: Path
    zone: PathZone
    sensitive: bool


class WorkspaceGuard:
    """Resolves model-supplied paths and classifies them against workspace boundaries."""

    def __init__(self, roots: list[str | Path], protected: list[Path] | None = None) -> None:
        self.roots = [Path(r).expanduser().resolve() for r in roots if str(r).strip()]
        self.protected = protected if protected is not None else default_protected_paths()

    def default_base(self, preferred: Path | None = None) -> Path | None:
        if preferred is not None:
            return preferred
        return self.roots[0] if self.roots else None

    def resolve(self, raw: str | None, base: Path | None = None) -> ResolvedPath:
        if raw is None or not str(raw).strip():
            raw = "."
        raw = str(raw).strip().strip('"')
        if "\x00" in raw:
            raise PathAccessError("Invalid path.")
        if raw.startswith("\\\\") or raw.startswith("//"):
            raise PathAccessError("Network (UNC) paths are not allowed.")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            anchor = self.default_base(base)
            if anchor is None:
                raise PathAccessError(
                    "No workspace is configured. Relative paths need a workspace folder (Settings > Workspace)."
                )
            candidate = anchor / candidate
        resolved = candidate.resolve(strict=False)
        return ResolvedPath(resolved, self.zone_of(resolved), self.is_sensitive(resolved))

    def zone_of(self, path: Path) -> PathZone:
        if any(is_within(path, p) for p in self.protected):
            return PathZone.PROTECTED
        if any(is_within(path, r) for r in self.roots):
            return PathZone.WORKSPACE
        return PathZone.OUTSIDE

    @staticmethod
    def is_sensitive(path: Path) -> bool:
        name = path.name.lower()
        return name in SENSITIVE_NAMES or path.suffix.lower() in SENSITIVE_SUFFIXES or name.startswith(".env.")

    def is_drive_root_or_home(self, path: Path) -> bool:
        return path.parent == path or _norm(path) == _norm(Path.home().resolve())


# ---------------------------------------------------------------- command policy

class CommandLevel(str, Enum):
    SAFE = "safe"   # read-only, runs without asking
    ASK = "ask"     # requires explicit approval
    DENY = "deny"   # never executed


@dataclass
class CommandVerdict:
    level: CommandLevel
    reasons: list[str] = field(default_factory=list)


_DENY_RULES: list[tuple[str, str]] = [
    (r"\bformat(\.com)?\s+[a-z]:", "Formats a disk"),
    (r"\bdiskpart\b", "Disk partitioning"),
    (r"\bbcdedit\b", "Changes boot configuration"),
    (r"\bcipher\s+/w", "Wipes free disk space"),
    (r"\bvssadmin\b|\bwbadmin\b", "Modifies shadow copies/backups"),
    (r"shadowcopy", "Modifies shadow copies"),
    (r"\bshutdown(\.exe)?\b|\bRestart-Computer\b|\bStop-Computer\b", "Shuts down or restarts the computer"),
    (r"\brunas\b|-Verb\s+RunAs|\bsudo\b|\bgsudo\b", "Requests elevated (administrator) privileges"),
    (r"\bSet-MpPreference\b|\bAdd-MpPreference\b", "Changes antivirus configuration"),
    (r"\bnetsh\s+(advfirewall|firewall)\b", "Changes firewall configuration"),
    (r"-e(nc(odedcommand)?)?\s+[A-Za-z0-9+/=]{16,}", "Runs an encoded (obfuscated) command"),
    (r"\b(iex|Invoke-Expression)\b.*\b(DownloadString|iwr|Invoke-WebRequest|irm|Invoke-RestMethod)\b",
     "Downloads and executes remote code"),
    (r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^|]*\|\s*(iex|Invoke-Expression|sh|bash|python)\b",
     "Downloads and executes remote code"),
    (r"\breg(\.exe)?\s+(add|delete|import|restore)\b", "Modifies the Windows registry"),
    (r"\b(Remove-Item|rm|del|erase|rmdir|rd)\b[^\n]*\s(['\"]?)([a-z]:\\?|\\|/|~|\$env:USERPROFILE|%USERPROFILE%)\2(\s|$)",
     "Deletes a drive root or home directory"),
    (r"\brm\s+-[a-z]*r[a-z]*f?\s+/(\s|$)", "Deletes the filesystem root"),
    (r"\btakeown\b|\bicacls\b.*\/grant", "Changes file ownership/permissions"),
    (r"\bsc(\.exe)?\s+(delete|config)\b", "Modifies Windows services"),
    (r"\bSet-ExecutionPolicy\b", "Changes PowerShell security policy"),
    (r"\bmimikatz\b|\bsekurlsa\b|\bprocdump\b.*lsass", "Credential dumping"),
]

_ASK_RULES: list[tuple[str, str]] = [
    (r"\b(Remove-Item|ri|rm|del|erase|rmdir|rd|rimraf|unlink)\b|\bgit\s+clean\b", "Deletes files or folders"),
    (r"\bgit\s+(reset\s+--hard|checkout\s+--|restore)\b", "Discards changes in a git repository"),
    (r"\b(pip|pip3|uv|poetry|conda|pipx)\s+(install|uninstall|add|remove)\b", "Installs or removes Python packages"),
    (r"\b(npm|pnpm|yarn|bun)\s+(i|install|add|remove|uninstall|ci)\b", "Installs or removes Node packages"),
    (r"\b(winget|choco|scoop|msiexec)\b|setup\.exe|\.msi\b", "Installs software"),
    (r"\b(curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod|ssh|scp|sftp|ftp)\b", "Makes network requests"),
    (r"\bgit\s+(push|pull|fetch|clone)\b", "Communicates with a remote git server"),
    (r"\bgit\s+(commit|merge|rebase|checkout|switch|tag|branch\s+-[dD])\b", "Changes git history or branches"),
    (r"\b(setx|Set-ItemProperty|New-ItemProperty|schtasks|Set-Service|Start-Service|Stop-Service)\b",
     "Changes system configuration"),
    (r"\b(taskkill|Stop-Process|kill|pkill)\b", "Terminates processes"),
    (r"\b(mv|move|ren|rename|Move-Item|Rename-Item|Copy-Item|cp|copy|xcopy|robocopy)\b", "Moves or copies files"),
    (r"(?<![<>2])>(?!&)|\bOut-File\b|\bSet-Content\b|\bAdd-Content\b", "Writes to files"),
    (r"\bStart-Process\b|\bstart\s", "Launches another program"),
]

_SAFE_COMMANDS = [
    r"(dir|ls|gci|Get-ChildItem|tree)(\s+[^;&|<>`$]*)?",
    r"(type|cat|Get-Content|gc)\s+[^;&|<>`$]+",
    r"(where|where\.exe|Get-Command|whoami|hostname|pwd|Get-Location|ver|date\s*/t|time\s*/t)(\s+[^;&|<>`$]*)?",
    r"echo\s+[^;&|<>`$]*",
    r"git\s+(status|log|diff|show|branch|rev-parse|remote\s+-v|ls-files|blame)(\s+[^;&|<>`$]*)?",
    r"(python|python3|py|node|npm|pip|git|dotnet|java|go|cargo|rustc)\s+(--version|-V|version)",
    r"(pip|python\s+-m\s+pip)\s+(list|show|freeze)(\s+[^;&|<>`$]*)?",
    r"npm\s+(ls|list)(\s+[^;&|<>`$]*)?",
]

_CHAINING = re.compile(r"[;&|<>`]|\$\(")


class CommandPolicy:
    """Classifies a shell command. Enforced by application code, never by the model."""

    def classify(self, command: str) -> CommandVerdict:
        cmd = command.strip()
        if not cmd:
            return CommandVerdict(CommandLevel.DENY, ["Empty command"])
        deny = [why for pat, why in _DENY_RULES if re.search(pat, cmd, re.IGNORECASE)]
        if deny:
            return CommandVerdict(CommandLevel.DENY, sorted(set(deny)))
        reasons = [why for pat, why in _ASK_RULES if re.search(pat, cmd, re.IGNORECASE)]
        if reasons:
            return CommandVerdict(CommandLevel.ASK, sorted(set(reasons)))
        if not _CHAINING.search(cmd) and any(re.fullmatch(p, cmd, re.IGNORECASE) for p in _SAFE_COMMANDS):
            return CommandVerdict(CommandLevel.SAFE, ["Read-only command"])
        return CommandVerdict(CommandLevel.ASK, ["Runs a program on your computer"])
