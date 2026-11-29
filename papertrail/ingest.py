"""Plan and publish a project preview, followed by a complete graph."""

import json
import os
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass
from itertools import chain, islice
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter

from .cache import ParseCache, stamp
from .graph import build, select
from .logfile import compressed, open_log
from .queries import Queries
from .sources import SourcePlan
from .sources.claude import ClaudeCodeSource
from .sources.codex import CodexSource


_scan_stop = None

# Claude can write these records before the first conversation record.
_CLAUDE_OPENING_METADATA = {
    "agent-name", "atis-latch", "custom-title", "derived-from", "file-history-snapshot",
    "mode", "permission-mode", "pr-link", "queue-operation", "session-owner", "tools-used",
}


def _json_record(line):
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _opening_workdir(name, path, check):
    if name == "codex":
        try:
            with open_log(path) as stream:
                record = _json_record(stream.readline())
        except Exception as exc:
            # As with the full header reader, a decoder may have its own error type.
            if not compressed(path) and not isinstance(exc, OSError):
                raise
            return None
        payload = record.get("payload")
        if record.get("type") == "session_meta" and isinstance(payload, dict):
            return payload.get("cwd")
        return None

    try:
        with path.open("rb") as stream:
            for line in stream:
                if check:
                    check()
                record = _json_record(line)
                if record.get("cwd"):
                    return record["cwd"]
                kind = record.get("type")
                if not isinstance(kind, str) or kind not in _CLAUDE_OPENING_METADATA:
                    break
    except OSError:
        pass
    return None


def _opens_in_project(name, path, project, check):
    cwd = _opening_workdir(name, path, check)
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return (path.parent / cwd).resolve().is_relative_to(project)
    except (OSError, RuntimeError, ValueError):
        return False


def _init_scan_worker(stop):
    global _scan_stop
    _scan_stop = stop


def _scan_path(path, needles):
    # Logs are UTF-8. Keep enough bytes between chunks to find a split path.
    overlap = max(map(len, needles)) - 1
    try:
        with open_log(path) as stream:
            read = getattr(stream, "read1", stream.read)
            tail = b""
            while _scan_stop is None or not _scan_stop.is_set():
                chunk = read(256 * 1024)
                if not chunk:
                    return False
                data = tail + chunk
                if any(needle in data for needle in needles):
                    return True
                tail = data[-overlap:] if overlap else b""
    except Exception as exc:
        # Optional decoders can raise their own exception. The full parser
        # reports unreadable logs in its diagnostics.
        if not compressed(path) and not isinstance(exc, OSError):
            raise
    return None


@dataclass(frozen=True)
class LogScan:
    source: str
    path: Path
    needles: tuple[bytes, ...]
    cache_entry: tuple[Path, bytes] | None


def _scan_logs(logs, *, parallel, check, record):
    workers = min(4, os.cpu_count() or 1) if parallel else 1
    remaining = iter(logs)
    initial = list(islice(remaining, workers))
    if len(initial) <= 1:
        for log in chain(initial, remaining):
            if check:
                check()
            record(log, _scan_path(log.path, log.needles))
        return

    # A web build runs on a thread. Start fresh workers and keep only one scan
    # per worker in flight. The stop event lets workers exit between reads.
    context = get_context("spawn")
    stop = context.Event()
    with ProcessPoolExecutor(max_workers=len(initial), mp_context=context,
                             initializer=_init_scan_worker, initargs=(stop,)) as executor:
        def submit(log):
            return executor.submit(_scan_path, log.path, log.needles)

        try:
            pending = {submit(log): log for log in initial}
            while pending:
                if check:
                    check()
                # Wake to check for cancellation even during a long file scan.
                done, _ = wait(pending, timeout=0.1 if check else None, return_when=FIRST_COMPLETED)
                for future in done:
                    record(pending.pop(future), future.result())
                    log = next(remaining, None)
                    if log is not None:
                        pending[submit(log)] = log
        finally:
            stop.set()


def prefilter(roots, project, *, plan=None, parallel=False, report_search=None, opening_only=False):
    """Find likely project logs and include their related transcripts.

    `report_search` receives the number of files checked and the inventory size.
    `opening_only` uses working directories in place of searching log bodies.
    """
    plan = plan or SourcePlan(roots, None)
    unresolved = Path(project).expanduser().absolute()
    project = unresolved.resolve()
    spellings = {str(unresolved), str(project)}
    spellings = sorted(spellings)
    needles = tuple({
        needle for path in spellings for needle in (path.encode(), json.dumps(path)[1:-1].encode())
    })
    encoded = {path.replace("/", "-").replace(".", "-") for path in spellings}
    matched = set()
    claude_links = defaultdict(set)
    cache = plan.cache
    total = sum(len(paths or ()) for _, paths in plan.inventory.values())
    checked = 0

    def checked_log():
        nonlocal checked
        checked += 1
        if report_search:
            report_search(checked, total)

    if report_search:
        report_search(0, total)

    def scans():
        for name, (root, paths) in plan.inventory.items():
            for path in paths or ():
                if plan.check:
                    plan.check()
                if name == "claude-code":
                    parts = path.relative_to(root).parts
                    if len(parts) > 1 and any(
                        parts[0] == folder or parts[0].startswith(folder + "-") for folder in encoded
                    ):
                        matched.add(path)
                    if path.parent.name == "subagents":
                        session_dir = path.parent.parent
                        parent = session_dir.with_name(session_dir.name + ".jsonl")
                        claude_links[parent].add(path)
                        claude_links[path].add(parent)
                if path not in matched and opening_only:
                    if _opens_in_project(name, path, project, plan.check):
                        matched.add(path)
                elif path not in matched:
                    key = cache.entry(name, [path], kind="path-match", context=spellings) if cache else None
                    result = cache.get(key) if key is not None else None
                    if result is None:
                        # Portable logs can use a cwd relative to the transcript's folder.
                        relatives = {os.path.relpath(project, path.parent) for project in spellings}
                        relative_needles = tuple(json.dumps(value)[:-1].encode() for value in sorted(relatives - {"."}))
                        yield LogScan(name, path, needles + relative_needles, key)
                        continue
                    if result:
                        matched.add(path)
                checked_log()

    def record(log, result):
        if result is not None and log.cache_entry is not None:
            # A log may have been appended while it waited for a worker.
            key = cache.entry(log.source, [log.path], kind="path-match", context=spellings)
            if key == log.cache_entry:
                cache.put(key, result)
        if result:
            matched.add(log.path)
        checked_log()

    _scan_logs(scans(), parallel=parallel, check=plan.check, record=record)
    headers = plan.codex_headers()
    groups = CodexSource.groups(headers)
    available = {path for _, paths in plan.inventory.values() for path in paths or ()}
    pending = list(matched)
    expanded = set()
    while pending:
        path = pending.pop()
        related = claude_links.get(path, set())
        header = headers.get(path)
        if header and header.sid not in expanded:
            expanded.add(header.sid)
            replicas = groups.get(header.sid, ())
            related = {
                *replicas,
                *(parent for replica in replicas for parent in groups.get(headers[replica].parent, ())),
            }
        for link in (related & available) - matched:
            matched.add(link)
            pending.append(link)
    return matched


def _uncached_bytes(plan):
    cache = plan.cache
    uncached = {}
    claude = ClaudeCodeSource()
    for path in plan.inventory.get("claude-code", (None, None))[1] or ():
        if plan.check:
            plan.check()
        if not cache.get(claude.cache_entry(cache, path), probe=True):
            info = stamp(path)
            uncached[path] = info[1] if info else 0
    codex = CodexSource()
    headers = plan.codex_headers()
    for paths in codex.groups(headers).values():
        if plan.check:
            plan.check()
        if not cache.get(codex.cache_entry(cache, paths, headers), probe=True):
            uncached.update((path, headers[path].stamp[1]) for path in paths)
    return uncached


def log_read_issues(diagnostics):
    # These counts describe log files. Other diagnostics count records, edits,
    # or expected skips such as a log with a readable replica.
    return [
        {"source": source, "code": code, "count": count}
        for source, report in diagnostics.items()
        for code, count in report.get("failures", {}).items()
        if count and code in ("compressed_rollout_without_zstd", "unreadable_rollout")
    ]


def ingest(store, roots, project, *, portable=None, cache=True, quick_only=False,
           progress=None, check=None, publish=None, parallel_scan=False, parallel_codex=False):
    """Yield a pass name, duration and diagnostics after each publication.

    Entry points that can safely spawn workers enable `parallel_scan` and `parallel_codex`.
    """
    if quick_only and project is None:
        raise ValueError("--quick-only requires a project.")
    preview = project is not None
    if preview and Path(store).is_file():
        with Queries(store) as existing:
            preview = not existing.complete
        if quick_only and not preview:
            raise ValueError("--quick-only cannot replace a complete graph. Use a different --store.")
    parsed = ParseCache(enabled=cache, project=project or Path.cwd())
    phase = "quick" if preview else "full"
    started = perf_counter()
    if progress:
        progress.begin(phase)
    plan = SourcePlan(roots, parsed, check, parallel_codex=parallel_codex)
    files = None
    if preview:
        uncached = _uncached_bytes(plan) if not quick_only else {}
        if quick_only or uncached:
            files = prefilter(
                roots, project, plan=plan, parallel=parallel_scan,
                report_search=getattr(progress, "search_progress", None),
                opening_only=not quick_only,
            )
            candidate_bytes = sum(uncached.get(path, 0) for path in files)
            if not quick_only and candidate_bytes * 2 > sum(uncached.values()):
                files = None
    if files is None and phase != "full":
        phase = "full"
        if progress:
            progress.begin(phase)
    while True:
        sessions, diagnostics = plan.load(progress, files)
        if progress:
            progress.stage("select")
        kept = select(sessions, project)
        if progress:
            progress.selected(len(sessions), sum(1 for session in kept if session.edits))
        complete = phase == "full"
        build(store, kept, stage=progress.stage if progress else None, portable=portable,
              complete=complete, import_issues=log_read_issues(diagnostics) if complete else (), publish=publish)
        if phase == "full":
            parsed.prune()
        yield phase, round(perf_counter() - started, 3), diagnostics
        if phase == "full" or quick_only:
            break
        if check:
            check()
        # Fresh inventory and sizes for logs appended or replaced during the preview.
        phase, files, started = "full", None, perf_counter()
        if progress:
            progress.begin(phase)
        plan = SourcePlan(roots, parsed, check, parallel_codex=parallel_codex)
