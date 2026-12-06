"""オプション Unity YAML / .meta 静的整合性検査アダプター。

@file src/harness/adapters/unity/static_analyzer.py
@description Unity Editor を起動せずに `.unity` / `.prefab` の Missing Script
    （`m_Script: {fileID: 0}`）および指定ディレクトリ配下の `.meta` 欠落を静的検出する。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from harness.core.models import AdapterResult

GUID_META_RE = re.compile(r"^guid:\s*([0-9a-fA-F]{32})\s*$", re.MULTILINE)
SCRIPT_REF_RE = re.compile(r"m_Script:\s*\{fileID:\s*(-?\d+)(?:,\s*guid:\s*([0-9a-fA-F]{32}))?")


class UnityYamlStaticAnalyzer:
    """共通 StaticAnalyzer プロトコルを満たすオプション Unity 静的解析器。"""

    def __init__(self, required_meta_dirs: list[str] | None = None) -> None:
        self.required_meta_dirs = required_meta_dirs or ["Assets/Tests"]

    def run_static_analysis(self, repo_root: Path, output_dir: Path) -> AdapterResult:
        started = time.perf_counter()
        assets_dir = repo_root / "Assets"
        if not assets_dir.is_dir():
            return AdapterResult(
                adapter_type="StaticAnalyzer",
                adapter_name="unity-yaml-static",
                status="NOT_APPLICABLE",
                not_run_reason="Assets/ ディレクトリが存在しないため Unity 静的解析は適用対象外です。",
            )

        errors: list[dict[str, str]] = []
        scenes = sorted(assets_dir.rglob("*.unity"))
        prefabs = sorted(assets_dir.rglob("*.prefab"))

        for asset in [*scenes, *prefabs]:
            rel = asset.relative_to(repo_root).as_posix()
            for line_no, line in enumerate(asset.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                match = SCRIPT_REF_RE.search(line)
                if match and match.group(1) == "0":
                    errors.append(
                        {
                            "code": "MISSING_SCRIPT",
                            "path": f"{rel}:{line_no}",
                            "message": "Missing Script (m_Script fileID: 0) を検出しました。",
                        }
                    )

        for rel_dir in self.required_meta_dirs:
            target = repo_root / rel_dir
            if not target.is_dir():
                continue
            for item in sorted(target.rglob("*")):
                if item.name.startswith(".") or item.suffix == ".meta":
                    continue
                if not Path(f"{item}.meta").is_file():
                    errors.append(
                        {
                            "code": "MISSING_META",
                            "path": item.relative_to(repo_root).as_posix(),
                            "message": f".meta ファイルが欠落しています: {item.name}.meta",
                        }
                    )

        output_dir.mkdir(parents=True, exist_ok=True)
        out_json = output_dir / "unity-static.json"
        out_json.write_text(
            json.dumps(
                {"scenes_checked": len(scenes), "prefabs_checked": len(prefabs), "errors": errors},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        rel_out = (
            out_json.relative_to(repo_root).as_posix()
            if out_json.resolve().is_relative_to(repo_root.resolve())
            else str(out_json)
        )
        return AdapterResult(
            adapter_type="StaticAnalyzer",
            adapter_name="unity-yaml-static",
            status="PASS" if not errors else "FAIL",
            exit_code=0 if not errors else 1,
            duration_seconds=round(time.perf_counter() - started, 3),
            total_count=len(scenes) + len(prefabs),
            passed_count=(len(scenes) + len(prefabs)) if not errors else 0,
            failed_count=len(errors),
            evidence_paths=[rel_out],
            error_message="" if not errors else f"Unity 静的解析で {len(errors)} 件のエラーを検出しました。",
        )
