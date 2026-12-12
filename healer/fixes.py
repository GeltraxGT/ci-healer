"""Allowlisted fix generation (Slice B) with hard safety rails.

``generate_fix(diagnosis, repo_path)`` -> FixPlan | Refusal::

    FixPlan = {summary, files: [{path, new_content}], diff_lines: int}
    Refusal = {reason, failure_class}

Only four narrow fixes exist. Everything else is refused with a reason.
Rails: max 60 changed lines; never touch secret/credential paths; never
touch workflow ``permissions:`` blocks.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

MAX_DIFF_LINES = 60

# Known-good action versions for the action-version fix.
KNOWN_GOOD_ACTIONS = {
    "actions/checkout": "v4",
    "actions/setup-python": "v5",
    "actions/setup-node": "v4",
    "actions/cache": "v4",
    "actions/upload-artifact": "v4",
    "actions/download-artifact": "v4",
    "actions/setup-go": "v5",
    "actions/setup-java": "v4",
}

REFUSED_CLASSES = {
    "permission-scope": (
        "Permission-scope failures are diagnose-only: CI Healer never edits "
        "workflow permissions or token scopes. A human must review the "
        "`permissions:` block / token scopes."
    ),
    "network-flake": (
        "Network failures are diagnose-only and usually transient; re-run "
        "the workflow instead of changing code."
    ),
    "test-assertion": (
        "Failing tests mean the code or the test is wrong. CI Healer never "
        "edits source or tests to make CI green."
    ),
    "syntax-error": (
        "Syntax errors need a human/code fix; CI Healer does not guess at "
        "source edits."
    ),
    "unknown": (
        "No known failure pattern matched, so no fix is proposed. Refusing "
        "to guess."
    ),
}

_SECRET_PATTERNS = [
    re.compile(r"(^|/)\.env($|\.)", re.IGNORECASE),
    re.compile(r"secret", re.IGNORECASE),
    re.compile(r"credential", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx)$", re.IGNORECASE),
    re.compile(r"(^|/)id_rsa", re.IGNORECASE),
]


def _is_secret_path(path: str) -> bool:
    return any(p.search(path) for p in _SECRET_PATTERNS)


def _refusal(reason, failure_class):
    return {"reason": reason, "failure_class": failure_class}


def count_diff_lines(old: str, new: str) -> int:
    """Changed lines (added + removed, excluding diff headers)."""
    n = 0
    for line in difflib.unified_diff(
        old.splitlines(), new.splitlines(), lineterm=""
    ):
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            n += 1
    return n


def _finalise(summary, files, repo_path, failure_class):
    """Apply safety rails to a candidate plan; return FixPlan or Refusal.

    ``files`` is [{path, new_content}]; old content is read from repo_path
    (absent file = creation, old content "").
    """
    total = 0
    for f in files:
        path = f["path"]
        if _is_secret_path(path):
            return _refusal(
                f"Refusing to touch secret/credential path: {path}", failure_class
            )
        if path.startswith("/") or ".." in Path(path).parts:
            return _refusal(f"Refusing unsafe path: {path}", failure_class)
        old_path = Path(repo_path) / path
        old = old_path.read_text(encoding="utf-8", errors="replace") if old_path.is_file() else ""
        # Never modify a workflow permissions: block. If the old file has one
        # and the new content differs inside/around it, refuse. Simple and
        # strict: if either version contains a permissions: block and the
        # block text differs, refuse.
        def _perm_block(text):
            m = re.search(r"(?ms)^[ \t]*permissions:[^\n]*\n(?:[ \t]+[^\n]*\n?)*", text)
            return m.group(0) if m else None

        if _perm_block(old) != _perm_block(f["new_content"]):
            return _refusal(
                "Refusing: fix would modify a workflow `permissions:` block.",
                failure_class,
            )
        total += count_diff_lines(old, f["new_content"])
    if total == 0:
        return _refusal("Proposed fix produces no change.", failure_class)
    if total > MAX_DIFF_LINES:
        return _refusal(
            f"Refusing: fix changes {total} lines, over the {MAX_DIFF_LINES}-line cap.",
            failure_class,
        )
    return {"summary": summary, "files": files, "diff_lines": total}


def _read(repo_path, rel):
    p = Path(repo_path) / rel
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


def _workflow_files(repo_path):
    base = Path(repo_path) / ".github" / "workflows"
    if not base.is_dir():
        return []
    return sorted(
        str(p.relative_to(repo_path))
        for p in list(base.glob("*.yml")) + list(base.glob("*.yaml"))
    )


# --------------------------------------------------------------------------
# Individual allowlisted fixes
# --------------------------------------------------------------------------

def _fix_missing_dependency(diagnosis, repo_path):
    details = diagnosis.get("details") or {}
    package = details.get("package")
    if not package:
        return _refusal("Diagnosis did not name a package to add.", "missing-dependency")
    # Package names only — no flags, URLs, or shell-ish input from logs.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", package):
        return _refusal(f"Refusing unsafe package name from log: {package!r}",
                        "missing-dependency")
    rel = "requirements.txt"
    old = _read(repo_path, rel)
    if old is None:
        new = f"{package}\n"
        return _finalise(
            f"Create requirements.txt with {package} (was missing; "
            f"import of '{details.get('module', package)}' failed).",
            [{"path": rel, "new_content": new}], repo_path, "missing-dependency",
        )
    # Don't duplicate (case-insensitive, ignoring extras/pins/comments).
    for line in old.splitlines():
        name = re.split(r"[\s\[<>=!~;#]", line.strip(), 1)[0]
        if name.lower() == package.lower():
            return _refusal(
                f"{package} is already in requirements.txt; the failure is "
                "not a missing requirement line (maybe the install step "
                "didn't run).",
                "missing-dependency",
            )
    new = old if old.endswith("\n") or not old else old + "\n"
    new += f"{package}\n"
    return _finalise(
        f"Add {package} to requirements.txt (import of "
        f"'{details.get('module', package)}' failed with ModuleNotFoundError).",
        [{"path": rel, "new_content": new}], repo_path, "missing-dependency",
    )


def _fix_action_version(diagnosis, repo_path):
    details = diagnosis.get("details") or {}
    action = details.get("action")
    if not action or action not in KNOWN_GOOD_ACTIONS:
        return _refusal(
            f"No known-good version mapping for action {action!r}; refusing "
            "to guess a version.",
            "action-version",
        )
    good = KNOWN_GOOD_ACTIONS[action]
    requested = details.get("requested_version")
    files = []
    for rel in _workflow_files(repo_path):
        old = _read(repo_path, rel) or ""
        # Replace only this action's ref, preserving surrounding formatting.
        pattern = re.compile(
            r"(uses:\s*['\"]?)" + re.escape(action) + r"@[^\s'\"]+(['\"]?)"
        )
        new, n = pattern.subn(r"\g<1>" + f"{action}@{good}" + r"\g<2>", old)
        if n and new != old:
            files.append({"path": rel, "new_content": new})
    if not files:
        return _refusal(
            f"Could not find '{action}@...' in any workflow file under "
            ".github/workflows/ to update.",
            "action-version",
        )
    return _finalise(
        f"Bump {action}@{requested or '?'} to {action}@{good} "
        "(requested ref could not be resolved).",
        files, repo_path, "action-version",
    )


def _fix_workflow_config(diagnosis, repo_path):
    details = diagnosis.get("details") or {}
    bad = details.get("bad_python_version")
    good = details.get("good_python_version") or "3.12"
    if not bad:
        return _refusal(
            "Workflow-config errors other than an invalid python-version "
            "need manual review; no automatic fix is allowlisted.",
            "workflow-config",
        )
    files = []
    for rel in _workflow_files(repo_path):
        old = _read(repo_path, rel) or ""
        # Targeted replacement of the bad version only where it is a
        # python-version value or a matrix python entry; preserve quoting.
        patterns = [
            re.compile(r"(python-version:\s*['\"]?)" + re.escape(bad) + r"(['\"]?)"),
            re.compile(r"(python:\s*\[?[^\n\]]*?['\"])" + re.escape(bad) + r"(['\"])"),
        ]
        new = old
        for pat in patterns:
            new = pat.sub(r"\g<1>" + good + r"\g<2>", new)
        if new != old:
            files.append({"path": rel, "new_content": new})
    if not files:
        return _refusal(
            f"Could not find python-version '{bad}' in any workflow file "
            "under .github/workflows/ to correct.",
            "workflow-config",
        )
    return _finalise(
        f"Fix invalid python-version {bad} -> {good} in workflow YAML "
        f"({bad} does not exist).",
        files, repo_path, "workflow-config",
    )


def _fix_import_error(diagnosis, repo_path):
    """Only the narrow known-rename case, and only in .py files present in
    the materialised repo copy. Anything else is refused."""
    details = diagnosis.get("details") or {}
    rename_to = details.get("rename_to")
    name = details.get("import_name")
    src = details.get("from_module")
    if not rename_to or not name:
        return _refusal(
            "Import errors are only auto-fixed for known module renames; "
            "this one needs manual review.",
            "import-error",
        )
    old_ref = f"{src}.{name}" if src else name
    files = []
    for py in sorted(Path(repo_path).rglob("*.py")):
        rel = str(py.relative_to(repo_path))
        if _is_secret_path(rel):
            continue
        old = py.read_text(encoding="utf-8", errors="replace")
        new = old
        if src:
            # from <src> import <name>  ->  from <rename parent> import <rename leaf>
            # Only when rename is dotted; otherwise refuse below via no-change.
            if "." in rename_to:
                parent, leaf = rename_to.rsplit(".", 1)
                new = re.sub(
                    r"(from\s+)" + re.escape(src) + r"(\s+import\s+)" + re.escape(name) + r"\b",
                    r"\g<1>" + parent + r"\g<2>" + leaf, new,
                )
        else:
            new = re.sub(r"(^|\n)(\s*import\s+)" + re.escape(name) + r"\b",
                         r"\g<1>\g<2>" + rename_to, new)
            new = re.sub(r"(^|\n)(\s*from\s+)" + re.escape(name) + r"(\s+import\b)",
                         r"\g<1>\g<2>" + rename_to + r"\g<3>", new)
        if new != old:
            files.append({"path": rel, "new_content": new})
    if not files:
        return _refusal(
            f"Known rename {old_ref} -> {rename_to}, but no matching import "
            "was found in the materialised .py files.",
            "import-error",
        )
    return _finalise(
        f"Update renamed import {old_ref} -> {rename_to}.",
        files, repo_path, "import-error",
    )


_FIXERS = {
    "missing-dependency": _fix_missing_dependency,
    "action-version": _fix_action_version,
    "workflow-config": _fix_workflow_config,
    "import-error": _fix_import_error,
}


def generate_fix(diagnosis, repo_path):
    """Return a FixPlan dict or a Refusal dict. Never raises on bad input."""
    if not isinstance(diagnosis, dict):
        return _refusal("Invalid diagnosis.", "unknown")
    cls = diagnosis.get("failure_class") or "unknown"
    if cls in REFUSED_CLASSES:
        return _refusal(REFUSED_CLASSES[cls], cls)
    fixer = _FIXERS.get(cls)
    if fixer is None:
        return _refusal(f"No allowlisted fix for failure class {cls!r}.", cls)
    repo_path = Path(repo_path)
    if not repo_path.is_dir():
        return _refusal(f"Repo path is not a directory: {repo_path}", cls)
    try:
        return fixer(diagnosis, repo_path)
    except Exception as exc:  # safety: a fixer bug must refuse, not crash
        return _refusal(f"Fix generation failed safely: {exc}", cls)


def is_refusal(result) -> bool:
    return isinstance(result, dict) and "reason" in result and "files" not in result
