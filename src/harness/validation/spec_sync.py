"""実装変更と仕様書・画面仕様書・DB/API契約の同期漏れ検出モジュール。

@file src/harness/validation/spec_sync.py
@description 実装・UI変更に対して、客観的な仕様乖離（未定義 CHK-XXX、OpenAPI 未定義 API、
    data-mapping.yaml 定義済みカラムの DB INSERT 保存漏れ、画面仕様記載 UI 要素/制約との矛盾）を
    機械的に FAIL 検出するとともに、条件分岐・入力チェック・表示変更に対して独立レビュー向けの
    仕様同期確認候補を抽出する。

Why:
    実装のみを書き換えて仕様書や画面仕様書を更新しない漏れや、SQLite への保存カラム欠落を
    プログラムで検出しつつ、仕様変更を伴わないバグ修正やリファクタリングを過剰に止めないよう
    「機械的矛盾の即時検出」と「独立レビュアーによる意味上の確認」を組み合わせるため。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from harness.approval.guard import split_diff_by_file
from harness.core.config import load_project_profile
from harness.core.git_ops import (
    collect_changed_entries,
    get_head_commit,
    is_git_repo,
    read_file_at_ref,
)
from harness.core.paths import normalize_rel_path
from harness.validation.contract_validator import ContractMatrix, contract_matrix_rel
from harness.validation.spec_validator import CHECK_ID_RE, check_specs

UI_EXTS = {".html", ".htm", ".css", ".scss", ".jsx", ".tsx", ".vue", ".svelte"}
ROUTE_DEF_RE = re.compile(
    r"""(?:req\.url\s*===?\s*|@(?:app|router)\.\w+\s*\(\s*|(?:app|router)\.(?:get|post|put|patch|delete)\s*\(\s*)["'](/api/[^"'?\s]+)["']"""
)
INSERT_SQL_RE = re.compile(
    r"""INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]+)\)""",
    re.IGNORECASE | re.DOTALL,
)
INSERT_ANY_RE = re.compile(r"""INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\b""", re.IGNORECASE)
# バッククォート囲みの `#id`（`#task-title` 等）のみを対象とし、カラーコードや Markdown 見出しリンクを除外する
SCREEN_ELEM_LINE_RE = re.compile(r"""`#([A-Za-z_][A-Za-z0-9_-]*)`""")
HEX_COLOR_RE = re.compile(r"^[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}(?:[0-9a-fA-F]{2})?)?$")

BEHAVIOR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("validation_check", re.compile(r"\b(?:validate|Number\.isInteger|maxlength|raise\s+ValueError|status\s*\(\s*400|400\b)")),
    ("conditional_branch", re.compile(r"\b(?:if|elif|else\s+if|switch|case)\b|<=|>=|!==|===")),
    ("db_api", re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE)\b|/api/|writeHead")),
    ("ui_display", re.compile(r"<(?:input|button|form|select|textarea|h[1-3])\b|\b(?:maxlength|min=|max=)")),
]


@dataclass
class SpecSyncFinding:
    """仕様同期検査で検出された機械的エラーまたは要レビュー項目。"""

    code: str
    severity: Literal["error", "review_required"]
    path: str
    message: str
    related_specs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "message": self.message,
            "related_specs": self.related_specs,
        }


@dataclass
class SpecSyncReport:
    """仕様・画面・DB契約と実装の同期検査結果。"""

    ok: bool
    applicable: bool = True
    hard_errors: list[SpecSyncFinding] = field(default_factory=list)
    review_candidates: list[SpecSyncFinding] = field(default_factory=list)
    checked_impl_files: list[str] = field(default_factory=list)
    updated_spec_files: list[str] = field(default_factory=list)
    updated_screen_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "applicable": self.applicable,
            "hard_errors_count": len(self.hard_errors),
            "review_candidates_count": len(self.review_candidates),
            "checked_impl_files": self.checked_impl_files,
            "updated_spec_files": self.updated_spec_files,
            "updated_screen_files": self.updated_screen_files,
            "hard_errors": [f.to_dict() for f in self.hard_errors],
            "review_candidates": [f.to_dict() for f in self.review_candidates],
        }


# === 契約・画面仕様メタデータ読込ヘルパー ===


def _load_openapi_paths(repo_root: Path, contracts_dir: str) -> set[str]:
    paths: set[str] = set()
    cdir = repo_root / normalize_rel_path(contracts_dir)
    if not cdir.is_dir():
        return paths
    for p in sorted(cdir.glob("openapi*")):
        if not p.is_file() or p.suffix.lower() not in {".yaml", ".yml", ".json"}:
            continue
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
            data = json.loads(raw) if p.suffix.lower() == ".json" else yaml.safe_load(raw)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and isinstance(data.get("paths"), dict):
            paths.update(str(ep) for ep in data["paths"])
    return paths


def _load_table_mapped_columns(repo_root: Path, contracts_dir: str) -> dict[str, set[str]]:
    matrix_path = repo_root / contract_matrix_rel(contracts_dir)
    if not matrix_path.is_file():
        return {}
    try:
        matrix = ContractMatrix.model_validate(yaml.safe_load(matrix_path.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return {}
    table_cols: dict[str, set[str]] = {}
    for op in matrix.operations:
        if op.target.table:
            table_cols.setdefault(op.target.table, set()).update(op.fields.values())
    return table_cols


def _extract_screen_doc_expectations(
    repo_root: Path,
    screens_dir_rel: str,
) -> dict[str, list[tuple[str, str, int | None, int | None, int | None]]]:
    """画面仕様書 `scr-*.md` から記載要素ID (`#id`) と入力制約（最大文字数・min/max）を抽出する。"""
    screens_dir = repo_root / normalize_rel_path(screens_dir_rel)
    expectations: dict[str, list[tuple[str, str, int | None, int | None, int | None]]] = {}
    if not screens_dir.is_dir():
        return expectations
    for scr_md in sorted(screens_dir.glob("scr-*.md")):
        rel = scr_md.relative_to(repo_root).as_posix()
        items: list[tuple[str, str, int | None, int | None, int | None]] = []
        for line in scr_md.read_text(encoding="utf-8", errors="replace").splitlines():
            m_id = SCREEN_ELEM_LINE_RE.search(line)
            if not m_id:
                continue
            elem_id = m_id.group(1)
            if HEX_COLOR_RE.fullmatch(elem_id):
                continue
            max_len: int | None = None
            min_v: int | None = None
            max_v: int | None = None
            if m_len := re.search(r"最大\s*(\d+)\s*文字", line):
                max_len = int(m_len.group(1))
            if m_rng := re.search(r"(?<![\d-])(\d+)\s*[〜~]\s*(\d+)(?!\s*(?:px|em|rem|%))", line):
                min_v = int(m_rng.group(1))
                max_v = int(m_rng.group(2))
            items.append((elem_id, scr_md.stem.upper(), max_len, min_v, max_v))
        if items:
            expectations[rel] = items
    return expectations


def _normalize_route_for_compare(route: str) -> str:
    return re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", r"{\1}", route.rstrip("/")) or "/"


# === メイン同期検証 ===


def check_spec_sync(
    repo_root: Path,
    *,
    base_ref: str | None = None,
    head_ref: str | None = None,
) -> SpecSyncReport:
    """実装ファイル・UIファイルの変更と仕様書・画面仕様・DB/API契約の整合性を検証する。"""
    profile = load_project_profile(repo_root)
    if not is_git_repo(repo_root):
        return SpecSyncReport(ok=True, applicable=False)

    try:
        changed_entries, diff_text = collect_changed_entries(
            repo_root, base_commit=base_ref, head_ref=head_ref
        )
    except Exception:  # noqa: BLE001
        return SpecSyncReport(ok=True, applicable=False)

    diff_by_file = split_diff_by_file(diff_text)
    specs_prefix = normalize_rel_path(profile.paths.specs_dir).rstrip("/") + "/"
    screens_prefix = normalize_rel_path(profile.paths.screens_dir).rstrip("/") + "/"
    contracts_prefix = normalize_rel_path(profile.paths.contracts_dir).rstrip("/") + "/"
    artifacts_prefix = normalize_rel_path(profile.paths.artifacts_dir).rstrip("/") + "/"
    src_prefixes = tuple(normalize_rel_path(s).rstrip("/") + "/" for s in profile.paths.source_roots)
    test_prefixes = tuple(normalize_rel_path(t).rstrip("/") + "/" for t in profile.paths.test_roots)

    updated_spec_files = sorted(
        p for p in changed_entries if p.startswith(specs_prefix) and p.endswith(".md")
    )
    updated_screen_files = sorted(
        p for p in changed_entries if p.startswith(screens_prefix) and p.endswith(".md")
    )
    updated_contract_files = sorted(
        p for p in changed_entries if p.startswith((contracts_prefix, "db/migrations/"))
    )

    impl_files: list[str] = []
    for rel_path in sorted(changed_entries):
        if rel_path.startswith((artifacts_prefix, *test_prefixes, "site/", ".harness/", ".agents/", ".github/")):
            continue
        is_src = rel_path.startswith(src_prefixes)
        is_ui = Path(rel_path).suffix.lower() in UI_EXTS
        if is_src or is_ui:
            impl_files.append(rel_path)

    _, docs = check_specs(repo_root, run_openspec_cli=False)
    table_cols = _load_table_mapped_columns(repo_root, profile.paths.contracts_dir)
    openapi_paths = _load_openapi_paths(repo_root, profile.paths.contracts_dir)
    screen_expectations = _extract_screen_doc_expectations(repo_root, profile.paths.screens_dir)

    if not impl_files or (not docs and not table_cols and not openapi_paths and not screen_expectations):
        return SpecSyncReport(
            ok=True,
            applicable=bool(docs or table_cols or openapi_paths or screen_expectations) and bool(impl_files),
            checked_impl_files=impl_files,
            updated_spec_files=updated_spec_files,
            updated_screen_files=updated_screen_files,
        )

    defined_check_ids = {cid for d in docs for cid in d.check_ids}
    evidence_map: dict[str, list[str]] = {}
    for d in docs:
        if d.frontmatter:
            for ev in d.frontmatter.evidence:
                ev_file = normalize_rel_path(ev.rsplit(":", 1)[0])
                evidence_map.setdefault(ev_file, []).append(d.frontmatter.spec_id)

    norm_openapi = {_normalize_route_for_compare(ep) for ep in openapi_paths}
    hard_errors: list[SpecSyncFinding] = []
    review_candidates: list[SpecSyncFinding] = []

    for rel_path in impl_files:
        op_code = changed_entries[rel_path]
        if op_code == "D":
            continue
        target = repo_root / rel_path
        if not target.is_file():
            continue

        text = target.read_text(encoding="utf-8", errors="replace")
        file_diff = diff_by_file.get(rel_path, [])
        added_lines = [ln[1:] for ln in file_diff if ln.startswith("+") and not ln.startswith("+++")]
        removed_lines = [ln[1:] for ln in file_diff if ln.startswith("-") and not ln.startswith("---")]
        scan_lines = added_lines if op_code == "M" else (text.splitlines() if op_code == "A" else [])
        scan_text = "\n".join(scan_lines)

        # 1. コード内の未定義 CHK-XXX 検出
        if docs or defined_check_ids:
            for cid in sorted(set(CHECK_ID_RE.findall(scan_text)) - defined_check_ids):
                hard_errors.append(
                    SpecSyncFinding(
                        code="UNDECLARED_CHECK_ID_IN_CODE",
                        severity="error",
                        path=rel_path,
                        message=f"コード内のチェックID '{cid}' が正式仕様（{profile.paths.specs_dir}/）に定義されていません。",
                    )
                )

        # 2. OpenAPI 未定義の API エンドポイント検出
        if profile.project.has_api and norm_openapi and rel_path.startswith(src_prefixes):
            for match in ROUTE_DEF_RE.finditer(scan_text):
                ep = _normalize_route_for_compare(match.group(1))
                if ep not in norm_openapi:
                    hard_errors.append(
                        SpecSyncFinding(
                            code="UNDECLARED_API_ENDPOINT",
                            severity="error",
                            path=rel_path,
                            message=f"実装された API エンドポイント '{match.group(1)}' が OpenAPI 契約に未登録です。",
                        )
                    )

        # 3. DB INSERT における契約定義カラムの保存漏れ・INSERT 削除検出
        if table_cols and rel_path.startswith(src_prefixes):
            present_insert_tables: set[str] = set()
            for ins_match in INSERT_SQL_RE.finditer(text):
                tbl = ins_match.group(1)
                if tbl not in table_cols:
                    continue
                present_insert_tables.add(tbl)
                cols = {c.strip().strip('`"[]') for c in ins_match.group(2).split(",") if c.strip()}
                missing_cols = sorted(table_cols[tbl] - cols)
                if missing_cols:
                    hard_errors.append(
                        SpecSyncFinding(
                            code="DB_PERSISTENCE_FIELD_OMITTED",
                            severity="error",
                            path=rel_path,
                            message=(
                                f"テーブル '{tbl}' への INSERT 文で契約定義済みカラムが保存対象から欠落しています: "
                                f"{', '.join(missing_cols)}"
                            ),
                        )
                    )
            for rem_match in INSERT_ANY_RE.finditer("\n".join(removed_lines)):
                rem_tbl = rem_match.group(1)
                if rem_tbl in table_cols and rem_tbl not in present_insert_tables:
                    # 他ファイルへのリファクタ移動かどうかを確認し、ソース全体で INSERT が消滅した場合のみ失敗とする
                    still_exists_elsewhere = False
                    for src_root in profile.paths.source_roots:
                        sdir = repo_root / normalize_rel_path(src_root)
                        if not sdir.is_dir():
                            continue
                        for sp in sdir.rglob("*"):
                            if sp.is_file() and sp != target and re.search(
                                rf"INSERT\s+INTO\s+{re.escape(rem_tbl)}\b",
                                sp.read_text(encoding="utf-8", errors="replace"),
                                re.IGNORECASE,
                            ):
                                still_exists_elsewhere = True
                                break
                        if still_exists_elsewhere:
                            break
                    if not still_exists_elsewhere:
                        hard_errors.append(
                            SpecSyncFinding(
                                code="DB_PERSISTENCE_WRITE_REMOVED",
                                severity="error",
                                path=rel_path,
                                message=f"テーブル '{rem_tbl}' への INSERT 永続化処理が削除されています。",
                            )
                        )

        # 4. 画面仕様書に記載された UI 要素・制約との矛盾検出（当該 UI ファイルに関係する要素のみ検査）
        if profile.project.has_ui and Path(rel_path).suffix.lower() in {".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte"}:
            eff_base = base_ref or get_head_commit(repo_root)
            old_ui_text = ""
            if eff_base:
                try:
                    old_ui_text = read_file_at_ref(repo_root, eff_base, rel_path) or ""
                except Exception:  # noqa: BLE001
                    old_ui_text = ""
            for scr_md_rel, items in screen_expectations.items():
                if scr_md_rel in updated_screen_files:
                    continue
                scr_text = (repo_root / scr_md_rel).read_text(encoding="utf-8", errors="replace")
                scr_mentions_file = rel_path in scr_text or Path(rel_path).name in scr_text
                for elem_id, scr_id, max_len, min_v, max_v in items:
                    elem_tag_re = re.compile(
                        rf"""<[^>]*\bid\s*=\s*["']{re.escape(elem_id)}["'][^>]*>""",
                        re.IGNORECASE,
                    )
                    tag_match = elem_tag_re.search(text)
                    existed_before = bool(elem_tag_re.search(old_ui_text))
                    if not tag_match:
                        if existed_before or scr_mentions_file:
                            hard_errors.append(
                                SpecSyncFinding(
                                    code="SCREEN_SPEC_DRIFT",
                                    severity="error",
                                    path=rel_path,
                                    message=(
                                        f"画面仕様書 '{scr_md_rel}' ({scr_id}) に記載された要素 '#{elem_id}' が UI に存在しません。"
                                    ),
                                    related_specs=[scr_id],
                                )
                            )
                        continue
                    tag_str = tag_match.group(0)
                    if (
                        max_len is not None
                        and (m_ml := re.search(r"""maxlength\s*=\s*["']?(\d+)["']?""", tag_str, re.I))
                        and int(m_ml.group(1)) != max_len
                    ):
                        hard_errors.append(
                            SpecSyncFinding(
                                code="SCREEN_SPEC_DRIFT",
                                severity="error",
                                path=rel_path,
                                message=(
                                    f"要素 '#{elem_id}' の maxlength={m_ml.group(1)} が画面仕様書 '{scr_md_rel}' "
                                    f"(最大{max_len}文字) と一致しません。"
                                ),
                                related_specs=[scr_id],
                            )
                        )
                    if (
                        min_v is not None
                        and (m_min := re.search(r"""\bmin\s*=\s*["']?(\d+)["']?""", tag_str, re.I))
                        and int(m_min.group(1)) != min_v
                    ):
                        hard_errors.append(
                            SpecSyncFinding(
                                code="SCREEN_SPEC_DRIFT",
                                severity="error",
                                path=rel_path,
                                message=(
                                    f"要素 '#{elem_id}' の min={m_min.group(1)} が画面仕様書 '{scr_md_rel}' "
                                    f"({min_v}〜{max_v}) と一致しません。"
                                ),
                                related_specs=[scr_id],
                            )
                        )
                    if (
                        max_v is not None
                        and (m_max := re.search(r"""\bmax\s*=\s*["']?(\d+)["']?""", tag_str, re.I))
                        and int(m_max.group(1)) != max_v
                    ):
                        hard_errors.append(
                            SpecSyncFinding(
                                code="SCREEN_SPEC_DRIFT",
                                severity="error",
                                path=rel_path,
                                message=(
                                    f"要素 '#{elem_id}' の max={m_max.group(1)} が画面仕様書 '{scr_md_rel}' "
                                    f"({min_v}〜{max_v}) と一致しません。"
                                ),
                                related_specs=[scr_id],
                            )
                        )

        # 5. 意味上のレビュー候補抽出（振る舞い変更シグナルがあるのに仕様/画面/契約が未更新）
        linked_specs = evidence_map.get(rel_path, [])
        diff_signals_text = "\n".join([*added_lines, *removed_lines])
        matched_cats = [
            cat for cat, pat in BEHAVIOR_PATTERNS if pat.search(diff_signals_text or scan_text)
        ]
        if (linked_specs or matched_cats) and not (updated_spec_files or updated_screen_files or updated_contract_files):
            review_candidates.append(
                SpecSyncFinding(
                    code="POSSIBLE_SPEC_SYNC_OMISSION",
                    severity="review_required",
                    path=rel_path,
                    message=(
                        f"実装/UIファイル '{rel_path}' に振る舞い・表示変更シグナル ({', '.join(matched_cats) or 'evidence_linked'}) "
                        "がありますが、仕様書・画面仕様書・契約の更新が含まれていません。独立レビューで仕様更新要否を確認してください。"
                    ),
                    related_specs=linked_specs,
                )
            )

    return SpecSyncReport(
        ok=len(hard_errors) == 0,
        applicable=True,
        hard_errors=hard_errors,
        review_candidates=review_candidates,
        checked_impl_files=impl_files,
        updated_spec_files=updated_spec_files,
        updated_screen_files=updated_screen_files,
    )
