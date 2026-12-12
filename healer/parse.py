"""Parse a raw GitHub Actions job log into a structured ``ParsedLog``.

The parser is deliberately generic: it strips timestamps and ANSI colour
codes, splits the log into steps, and surfaces error-looking lines with a
little context. Deciding *what kind* of failure it is belongs to
:mod:`healer.diagnose` (Worker B), not here.
"""

from __future__ import annotations

import re

# ANSI escape sequences: CSI (colours, cursor moves) and OSC (hyperlinks).
_ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")

# GitHub prefixes every log line with an ISO-8601 timestamp, e.g.
# "2026-12-12T06:56:00.1234567Z ##[group]Run tests"
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?\s?"
)

_GROUP_RE = re.compile(r"^##\[group\](.*)$")
_ENDGROUP_RE = re.compile(r"^##\[endgroup\]")
# ##[error]message, ##[warning]message, ##[notice]message
_ANNOTATION_RE = re.compile(r"^##\[(error|warning|notice)\](.*)$")
# Workflow commands: ::error::message or ::error file=x,line=1::message
_WORKFLOW_COMMAND_RE = re.compile(r"^::(error|warning|notice)(?:\s[^:]*)?::(.*)$")

_TRACEBACK_START = "Traceback (most recent call last):"

# Generic "this line looks like an error" patterns. Classification of the
# failure is diagnose.py's job; here we only surface candidate lines.
_ERROR_PATTERNS = [
    re.compile(r"##\[error\]"),
    re.compile(r"^::error\b"),
    # Exception-style lines: ModuleNotFoundError: ..., ValueError: ...,
    # requests.exceptions.ConnectionError: ...
    re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception)\s*:"),
    re.compile(r"\bModuleNotFoundError\b"),
    # Exception name at line start without a colon, e.g. pytest's
    # "ImportError while importing test module ...".
    re.compile(r"^\s*[A-Za-z_][\w.]*(?:Error|Exception)\b"),
    re.compile(r"\bERROR\b"),
    re.compile(r"(?i)\berror\s*:"),
    re.compile(r"(?i)\bfatal\s*:"),
    re.compile(r"\bFAILED\b"),
    re.compile(r"\bUnable to resolve action\b"),
    re.compile(r"\bcommand not found\b"),
    re.compile(r"\bProcess completed with exit code [1-9]\d*\b"),
]

_CONTEXT_LINES = 2
_TAIL_LINES = 80


def _clean_line(line: str) -> str:
    """Strip ANSI codes and the leading GitHub timestamp from one line."""
    line = _ANSI_RE.sub("", line)
    line = _TIMESTAMP_RE.sub("", line, count=1)
    return line.rstrip()


def _split_steps(lines: list[str]) -> list[dict]:
    """Split cleaned lines into steps on ##[group] / ##[endgroup] markers.

    Lines outside any group go into ``(outside steps)`` segments. A log with
    no group markers at all becomes a single step named ``log``.
    """
    if not any(_GROUP_RE.match(line) for line in lines):
        return [{"name": "log", "lines": list(lines)}]

    steps: list[dict] = []
    current: dict | None = None
    for line in lines:
        group = _GROUP_RE.match(line)
        if group:
            current = {"name": group.group(1).strip() or "(unnamed step)", "lines": []}
            steps.append(current)
            continue
        if _ENDGROUP_RE.match(line):
            current = None
            continue
        if current is None:
            if not line.strip() and not steps:
                continue  # skip leading blank lines before the first step
            current = {"name": "(outside steps)", "lines": []}
            steps.append(current)
        current["lines"].append(line)
    return steps


def _annotations(lines: list[str]) -> list[str]:
    """Collect ##[error]/##[warning]/##[notice] and ::error:: style lines.

    Each annotation is returned as ``"<level>: <message>"``.
    """
    found = []
    for line in lines:
        match = _ANNOTATION_RE.match(line) or _WORKFLOW_COMMAND_RE.match(line)
        if match:
            found.append(f"{match.group(1)}: {match.group(2).strip()}")
    return found


def _traceback_error_lines(lines: list[str]) -> dict[int, list[str]]:
    """Map 0-based index of each traceback's final exception line to context.

    The context is the traceback block itself (header, ``File ...`` frames
    and source lines), which is the evidence a diagnosis needs. A truncated
    traceback with no final exception line maps its header line instead.
    """
    results: dict[int, list[str]] = {}
    index = 0
    while index < len(lines):
        if lines[index].strip() != _TRACEBACK_START:
            index += 1
            continue
        start = index
        index += 1
        final = None
        while index < len(lines):
            line = lines[index]
            stripped = line.strip()
            if not stripped:
                index += 1
                continue
            if line[:1] in (" ", "\t") or stripped.startswith('File "'):
                index += 1
                continue
            # First unindented, non-frame line ends the block: normally the
            # exception line itself ("ModuleNotFoundError: No module ...").
            final = index
            index += 1
            break
        if final is not None:
            results[final] = lines[start:final]
        else:
            results[start] = lines[start + 1 :]
    return results


def _error_lines(lines: list[str]) -> list[dict]:
    """Find error-looking lines, each with up to 2 lines of context either side.

    ``line_no`` is 1-based and refers to the original log text (cleaning is
    one line in, one line out, so numbers line up). Traceback exception
    lines carry their whole traceback block as context instead.
    """
    traceback_context = _traceback_error_lines(lines)
    errors: list[dict] = []
    for index, line in enumerate(lines):
        is_traceback_line = index in traceback_context
        if not is_traceback_line and not any(
            pattern.search(line) for pattern in _ERROR_PATTERNS
        ):
            continue
        if is_traceback_line:
            context = traceback_context[index]
        else:
            before = lines[max(0, index - _CONTEXT_LINES) : index]
            after = lines[index + 1 : index + 1 + _CONTEXT_LINES]
            context = before + after
        errors.append({"line_no": index + 1, "text": line, "context": context})
    return errors


def parse_log(text: str) -> dict:
    """Parse raw job-log ``text`` into the SCHEMA ``ParsedLog`` shape::

        {
            "steps": [{"name": str, "lines": [str]}],
            "error_lines": [{"line_no": int, "text": str, "context": [str]}],
            "annotations": [str],
            "raw_tail": str,  # last ~80 cleaned lines
        }
    """
    lines = [_clean_line(line) for line in text.splitlines()]
    return {
        "steps": _split_steps(lines),
        "error_lines": _error_lines(lines),
        "annotations": _annotations(lines),
        "raw_tail": "\n".join(lines[-_TAIL_LINES:]),
    }
