"""Rule-based CI failure diagnosis (Slice B).

Pure stdlib. ``diagnose(parsed, context)`` takes Worker A's ParsedLog dict
``{steps, error_lines, annotations, raw_tail}`` and an optional context dict
``{repo, files: {path: content}}`` and returns a Diagnosis dict::

    {failure_class, confidence, evidence, summary, proposed_fix, details}

``details`` carries machine-readable facts the fix generator needs (module /
package name, action ref, bad python-version, ...). Evidence is always
actual log lines, never invented text.
"""
from __future__ import annotations

import os
import re

# Common import-module -> PyPI distribution name mappings.
MODULE_TO_PACKAGE = {
    "yaml": "PyYAML",
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "sklearn": "scikit-learn",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "jwt": "PyJWT",
    "Crypto": "pycryptodome",
    "OpenSSL": "pyOpenSSL",
    "dateutil": "python-dateutil",
    "serial": "pyserial",
    "usb": "pyusb",
    "attr": "attrs",
    "attrs": "attrs",
    "google.protobuf": "protobuf",
    "protobuf": "protobuf",
    "grpc": "grpcio",
    "flask_cors": "Flask-Cors",
    "rest_framework": "djangorestframework",
    "psycopg2": "psycopg2-binary",
    "MySQLdb": "mysqlclient",
    "lxml": "lxml",
    "numpy": "numpy",
    "pandas": "pandas",
    "requests": "requests",
    "pytest": "pytest",
    "click": "click",
    "rich": "rich",
    "tqdm": "tqdm",
    "httpx": "httpx",
    "aiohttp": "aiohttp",
    "pydantic": "pydantic",
    "fastapi": "fastapi",
    "django": "Django",
    "flask": "Flask",
    "sqlalchemy": "SQLAlchemy",
    "matplotlib": "matplotlib",
    "scipy": "scipy",
    "torch": "torch",
    "tensorflow": "tensorflow",
    "selenium": "selenium",
    "playwright": "playwright",
    "toml": "toml",
    "tomli": "tomli",
    "jinja2": "Jinja2",
    "werkzeug": "Werkzeug",
    "PIL.Image": "Pillow",
}

# Known module renames for the narrow import-error fix.
MODULE_RENAMES = {
    "sklearn.externals.joblib": "joblib",
    "collections.Mapping": "collections.abc.Mapping",
    "collections.Sequence": "collections.abc.Sequence",
    "collections.Iterable": "collections.abc.Iterable",
    "collections.Callable": "collections.abc.Callable",
    "imp": "importlib",
    "ConfigParser": "configparser",
    "StringIO": "io",
    "urllib2": "urllib.request",
    "Queue": "queue",
}


def _all_lines(parsed):
    """Collect candidate log lines from a ParsedLog, defensively."""
    lines = []
    if not isinstance(parsed, dict):
        return lines
    for err in parsed.get("error_lines") or []:
        if isinstance(err, dict):
            if err.get("text"):
                lines.append(str(err["text"]))
            for ctx in err.get("context") or []:
                lines.append(str(ctx))
        elif err:
            lines.append(str(err))
    for ann in parsed.get("annotations") or []:
        lines.append(str(ann))
    for step in parsed.get("steps") or []:
        if isinstance(step, dict):
            for ln in step.get("lines") or []:
                lines.append(str(ln))
    tail = parsed.get("raw_tail") or ""
    if tail:
        lines.extend(str(tail).splitlines())
    # De-duplicate, preserve order, drop blanks.
    seen, out = set(), []
    for ln in lines:
        ln = ln.rstrip()
        if ln.strip() and ln not in seen:
            seen.add(ln)
            out.append(ln)
    return out


def _find(lines, pattern, flags=0):
    """Return (line, match) for the first line matching pattern, else (None, None)."""
    rx = re.compile(pattern, flags)
    for ln in lines:
        m = rx.search(ln)
        if m:
            return ln, m
    return None, None


def _evidence(lines, *needles, limit=5):
    ev = []
    for ln in lines:
        if any(n in ln for n in needles if n):
            ev.append(ln.strip())
            if len(ev) >= limit:
                break
    return ev


def _diag(cls, confidence, evidence, summary, proposed_fix, details=None):
    return {
        "failure_class": cls,
        "confidence": round(float(confidence), 3),
        "evidence": [e for e in evidence if e][:6],
        "summary": summary,
        "proposed_fix": proposed_fix,
        "details": details or {},
        "source": "rules",
    }


def diagnose(parsed, context=None):
    """Classify a parsed CI log. Never raises on malformed input."""
    context = context if isinstance(context, dict) else {}
    lines = _all_lines(parsed)
    text = "\n".join(lines)
    if not lines:
        return _diag("unknown", 0.1, [], "Empty or unparseable log; nothing to diagnose.",
                     None, {"reason": "empty-log"})

    # --- action-version: Unable to resolve action X@vN -------------------
    ln, m = _find(lines, r"Unable to resolve action\s+([^\s,]+)")
    if m:
        ref = m.group(1).strip("`'\"")
        action, _, version = ref.partition("@")
        return _diag(
            "action-version", 0.95, _evidence(lines, "Unable to resolve action", ref),
            f"GitHub could not resolve action '{ref}'.",
            f"Bump {action} to a known-good released version.",
            {"action": action, "requested_version": version or None, "ref": ref},
        )
    ln, m = _find(lines, r"Can't find 'action\.ya?ml'.*?(?:for action\s+)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[^\s]+)?")
    if m and ("action" in text.lower()):
        ref = (m.group(1) or "").strip()
        action, _, version = ref.partition("@")
        return _diag(
            "action-version", 0.8, _evidence(lines, "action.yml", "action.yaml"),
            "Action definition not found for the requested ref.",
            "Bump the action to a known-good released version." if action else None,
            {"action": action or None, "requested_version": version or None, "ref": ref or None},
        )

    # --- workflow-config: bad python-version -----------------------------
    # e.g. "Version 3.99 was not found in the local cache" /
    # "The version '3.99' with architecture 'x64' was not found for Ubuntu"
    ln, m = _find(
        lines,
        r"(?:[Vv]ersion\s+['\"]?(\d+\.\d+(?:\.\d+)?)['\"]?\s+(?:was\s+)?not found"
        r"|Unable to find Python version\s+['\"]?(\d+\.\d+)['\"]?"
        r"|python-version[:\s]+['\"]?(\d+\.\d+)['\"]?.{0,60}not found)",
    )
    if m:
        bad = next(g for g in m.groups() if g)
        return _diag(
            "workflow-config", 0.93, _evidence(lines, bad, "not found"),
            f"Requested Python version {bad} does not exist / was not found.",
            "Set python-version to 3.12 in the workflow YAML.",
            {"bad_python_version": bad, "good_python_version": "3.12",
             "config_key": "python-version"},
        )

    # --- workflow-config: YAML / workflow parse errors --------------------
    ln, m = _find(
        lines,
        r"(Invalid workflow file|workflow.*(?:parse|syntax) error|"
        r"yaml\.parser\.ParserError|yaml\.scanner\.ScannerError|"
        r"mapping values are not allowed|did not find expected key|"
        r"Unrecognized named-value|Unexpected value '[^']+'|"
        r"unknown key|Invalid input\(s\)|Unexpected input\(s\))",
        re.IGNORECASE,
    )
    if m:
        key_m = re.search(r"(?:unknown key|Unexpected value|Invalid input\(s\)|Unexpected input\(s\))[:\s]*'?([A-Za-z0-9_-]+)?", ln, re.IGNORECASE)
        return _diag(
            "workflow-config", 0.85, _evidence(lines, m.group(1)[:40]),
            f"Workflow configuration error: {ln.strip()[:160]}",
            "Correct the workflow YAML (manual review of the exact key).",
            {"config_error": ln.strip(), "config_key": key_m.group(1) if key_m else None},
        )

    # --- permission-scope (diagnose only) ---------------------------------
    ln, m = _find(
        lines,
        r"(Resource not accessible by integration|"
        r"HTTP 403|403 Forbidden|status code 403|"
        r"Permission denied \(publickey\)|"
        r"remote: Permission to .* denied|"
        r"write permission|not authorized to perform)",
        re.IGNORECASE,
    )
    if m:
        return _diag(
            "permission-scope", 0.9, _evidence(lines, m.group(1)[:40], "403"),
            "The workflow token lacks a permission this step needs (403 / not accessible).",
            None,
            {"diagnose_only": True,
             "hint": "A human must review workflow `permissions:` / token scopes; CI Healer never edits permission scopes."},
        )

    # --- network-flake (diagnose only) ------------------------------------
    # Require a network signal; stronger if during install/download.
    ln, m = _find(
        lines,
        r"(Connection reset by peer|Connection timed out|Read timed out|"
        r"ETIMEDOUT|ECONNRESET|ECONNREFUSED|Temporary failure in name resolution|"
        r"Name or service not known|Network is unreachable|"
        r"503 Service (?:Unavailable|Temporarily)|502 Bad Gateway|504 Gateway|"
        r"Could not fetch URL|Retrying \(Retry\(|"
        r"curl: \(\d+\)|Failed to download|socket\.timeout|TimeoutError)",
        re.IGNORECASE,
    )
    if m:
        during_install = bool(re.search(r"pip install|apt-get|npm (?:ci|install)|downloading|fetching", text, re.IGNORECASE))
        return _diag(
            "network-flake", 0.85 if during_install else 0.7,
            _evidence(lines, m.group(1)[:40]),
            "Network failure during the run (timeout / reset / 5xx) — likely transient.",
            None,
            {"diagnose_only": True, "during_install": during_install,
             "hint": "Re-run the workflow; no code change is proposed for transient network failures."},
        )

    # --- missing-dependency: ModuleNotFoundError / No module named -------
    ln, m = _find(lines, r"ModuleNotFoundError:\s*No module named\s+['\"]([A-Za-z0-9_.]+)['\"]")
    if not m:
        ln, m = _find(lines, r"No module named\s+['\"]([A-Za-z0-9_.]+)['\"]")
    if m:
        module = m.group(1)
        top = module.split(".")[0]
        package = MODULE_TO_PACKAGE.get(module) or MODULE_TO_PACKAGE.get(top) or top
        mapped = package.lower() != top.lower()
        return _diag(
            "missing-dependency", 0.95 if mapped or top in MODULE_TO_PACKAGE else 0.88,
            _evidence(lines, "No module named", module),
            f"ModuleNotFoundError: No module named '{module}' — package '{package}' is not installed.",
            f"Add '{package}' to requirements.txt.",
            {"module": module, "package": package, "module_mapped": mapped},
        )

    # --- import-error: cannot import name / circular ----------------------
    ln, m = _find(lines, r"ImportError:\s*cannot import name\s+['\"]([^'\"]+)['\"](?:\s+from\s+['\"]([^'\"]+)['\"])?")
    if m:
        name, src = m.group(1), m.group(2)
        full = f"{src}.{name}" if src else name
        rename = MODULE_RENAMES.get(full) or MODULE_RENAMES.get(name)
        return _diag(
            "import-error", 0.9, _evidence(lines, "cannot import name"),
            f"ImportError: cannot import name '{name}'" + (f" from '{src}'." if src else "."),
            (f"Update the import to '{rename}'." if rename
             else "Manual fix: the imported name moved, was renamed, or the installed version differs."),
            {"import_name": name, "from_module": src, "rename_to": rename},
        )
    ln, m = _find(lines, r"(circular import|partially initialized module)", re.IGNORECASE)
    if m:
        return _diag(
            "import-error", 0.85, _evidence(lines, "circular", "partially initialized"),
            "Circular import detected.",
            "Manual fix: break the import cycle (move shared code or defer the import).",
            {"circular": True},
        )
    ln, m = _find(lines, r"ImportError:\s*(.+)")
    if m:
        return _diag(
            "import-error", 0.75, _evidence(lines, "ImportError"),
            f"ImportError: {m.group(1).strip()[:160]}",
            "Manual review of the failing import.",
            {"import_error": m.group(1).strip()},
        )

    # --- syntax-error ------------------------------------------------------
    ln, m = _find(lines, r"(SyntaxError|IndentationError|TabError):\s*(.+)")
    if m:
        file_m = re.search(r'File "([^"]+)", line (\d+)', text)
        return _diag(
            "syntax-error", 0.95, _evidence(lines, m.group(1)),
            f"{m.group(1)}: {m.group(2).strip()[:160]}",
            None,
            {"error_type": m.group(1),
             "file": file_m.group(1) if file_m else None,
             "line": int(file_m.group(2)) if file_m else None,
             "hint": "Syntax errors need a human/code fix; CI Healer does not guess at source edits."},
        )

    # --- test-assertion ----------------------------------------------------
    ln, m = _find(lines, r"^(FAILED\s+\S+|AssertionError\b.*|assert .+==.+|E\s+assert .+)", re.MULTILINE)
    # _find is per-line; re-check without MULTILINE anchoring issues:
    if not m:
        ln, m = _find(lines, r"(FAILED\s+\S+::\S+|AssertionError|short test summary info)")
    if m and re.search(r"FAILED|AssertionError|assert", text):
        failed = re.findall(r"FAILED\s+(\S+)", text)
        return _diag(
            "test-assertion", 0.9 if failed else 0.8,
            _evidence(lines, "FAILED", "AssertionError", "assert"),
            ("Failing test(s): " + ", ".join(failed[:3])) if failed
            else "A test assertion failed.",
            None,
            {"failed_tests": failed[:10],
             "hint": "Failing tests mean the code or the test is wrong; CI Healer never edits tests/code to make CI green."},
        )

    # --- unknown: refuse ----------------------------------------------------
    return _diag(
        "unknown", 0.2, [ln.strip() for ln in lines[-3:]],
        "No known failure pattern matched; refusing to guess.",
        None, {"reason": "no-rule-matched"},
    )


def llm_diagnose(parsed, context=None):
    """Optional BYO-key LLM hook. Returns None unless a key env var is set.

    Never required, never called by ``diagnose()`` itself, and untested-path
    safe: any failure returns None instead of raising. Results are labelled
    ``source: "llm"``. Uses stdlib urllib only.
    """
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    try:  # pragma: no cover - network path, deliberately not exercised in tests
        import json
        import urllib.request

        lines = _all_lines(parsed)
        prompt = (
            "Classify this CI failure into one of: missing-dependency, "
            "import-error, syntax-error, test-assertion, workflow-config, "
            "action-version, permission-scope, network-flake, unknown. "
            "Reply with JSON {failure_class, confidence, summary}.\n\n"
            + "\n".join(lines[-80:])
        )
        if os.environ.get("OPENAI_API_KEY"):
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({
                    "model": os.environ.get("CI_HEALER_LLM_MODEL", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                }).encode(),
                headers={"Authorization": f"Bearer {api_key}",
                         "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                content = json.load(resp)["choices"][0]["message"]["content"]
        else:
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=json.dumps({
                    "model": os.environ.get("CI_HEALER_LLM_MODEL", "claude-3-5-haiku-latest"),
                    "max_tokens": 512,
                    "messages": [{"role": "user", "content": prompt}],
                }).encode(),
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                         "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                content = json.load(resp)["content"][0]["text"]
        data = json.loads(content)
        return {
            "failure_class": data.get("failure_class", "unknown"),
            "confidence": float(data.get("confidence", 0.5)),
            "evidence": [],
            "summary": str(data.get("summary", "")) + " (LLM-sourced diagnosis)",
            "proposed_fix": None,
            "details": {},
            "source": "llm",
        }
    except Exception:
        return None
