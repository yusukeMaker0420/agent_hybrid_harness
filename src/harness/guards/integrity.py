"""Create and verify a SHA-256 inventory of project controls."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from string import hexdigits

from harness.core.config import load_project_profile
from harness.core.paths import ensure_within_repo, matches_any_glob, sha256_file

MANIFEST_REL_PATH = Path(".harness/config/integrity-manifest.sha256")
_SKIP_ROOTS = frozenset(
    ["build", "dist", ".venv", ".git", "__pycache__", ".pytest_cache", "node_modules"]
)


@dataclass
class IntegrityResult:
    ok: bool
    verified_count: int
    errors: list[str]
    manifest_digest: str | None = None


def _raise_walk_error(error: OSError) -> None:
    raise error


def collect_integrity_targets(repo_root: Path) -> list[Path]:
    rules = load_project_profile(repo_root).protected_paths
    include = rules.screenshots + rules.guard_system + rules.gates_and_runners
    selected = []
    for folder, dirs, names in os.walk(repo_root, onerror=_raise_walk_error):
        parent = Path(folder)
        if parent == repo_root:
            dirs[:] = [name for name in dirs if name not in _SKIP_ROOTS]
        for name in names:
            file = parent / name
            key = file.relative_to(repo_root)
            if key == MANIFEST_REL_PATH or not matches_any_glob(key.as_posix(), include):
                continue
            if not matches_any_glob(key.as_posix(), rules.generated_excluded):
                selected.append(file)
    return sorted(selected)


def _resolve(root: Path, name: str) -> Path:
    key = PurePosixPath(name)
    if (
        key == MANIFEST_REL_PATH
        or name != key.as_posix()
        or not key.name
        or any(char in name for char in "\\:\r\n")
        or name != name.strip()
    ):
        raise ValueError(f"マニフェストに使用できないパス {name!r}")
    return ensure_within_repo(root, name)


def _checksum(root: Path, name: str) -> str:
    file = _resolve(root, name)
    if not file.is_file():
        raise ValueError(f"保護ファイルが見つかりません ({name})")
    return sha256_file(file)


def generate_integrity_manifest(repo_root: Path) -> tuple[Path, int, str]:
    output = ensure_within_repo(repo_root, MANIFEST_REL_PATH)
    keys = [file.relative_to(repo_root).as_posix() for file in collect_integrity_targets(repo_root)]
    if not keys:
        raise RuntimeError("登録できる保護ファイルがありません。")
    content = "".join(f"{_checksum(repo_root, key)}  {key}\n" for key in keys)
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_bytes(content.encode())
    return output, len(keys), sha256_file(output)


def _parse_inventory(content: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for index, record in enumerate(content.splitlines(), 1):
        row = record.strip()
        if not row or row.startswith("#"):
            continue
        fields = row.split(maxsplit=1)
        if len(fields) != 2 or len(fields[0]) != 64 or set(fields[0]).difference(hexdigits):
            raise ValueError(f"マニフェスト {index} 行目の書式が不正です。")
        key = fields[1].removeprefix("*")
        if key in entries:
            raise ValueError(f"保護ファイルが重複しています ({key})")
        entries[key] = fields[0].lower()
    if not entries:
        raise ValueError("マニフェストに検証可能な項目がありません。")
    return entries


def verify_integrity_manifest(repo_root: Path) -> IntegrityResult:
    try:
        source = ensure_within_repo(repo_root, MANIFEST_REL_PATH, must_exist=True)
        raw = source.read_bytes()
        expected = _parse_inventory(raw.decode())
        required = {
            file.relative_to(repo_root).as_posix() for file in collect_integrity_targets(repo_root)
        }
    except (OSError, ValueError) as error:
        return IntegrityResult(False, 0, [str(error)])

    problems = [
        f"マニフェスト未登録の保護ファイル ({key})" for key in sorted(required - expected.keys())
    ]
    matches = 0
    for name, saved in expected.items():
        try:
            actual = _checksum(repo_root, name)
        except (OSError, ValueError) as error:
            problems.append(str(error))
            continue
        if actual == saved:
            matches += 1
        else:
            problems.append(f"SHA-256 不一致 ({name})")
    return IntegrityResult(not problems, matches, problems, hashlib.sha256(raw).hexdigest())
