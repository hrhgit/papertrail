"""Parse independent Codex sessions in spawned processes."""

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, replace
from itertools import islice
from multiprocessing import get_context
from pathlib import Path
from queue import Empty

from ..cache import PARSER_VERSION
from .codex_append import AppendTarget, RolloutChanged
from .paths import observe_paths


@dataclass(frozen=True)
class CodexGroup:
    sid: str
    sizes: dict[Path, int]
    broken: set[Path]
    observe: bool
    append: AppendTarget | None = None


def read_group(group, progress=None, check=None):
    from .codex import CodexSource

    source = CodexSource()
    source.log_sizes = group.sizes
    source.broken.update(group.broken)
    source.tick, source.check = progress, check
    try:
        with observe_paths(group.observe) as observed:
            if group.append:
                source.append = group.append, observed
            run, child_path = source.parse_group(group.sid, list(group.sizes))
    except RolloutChanged:
        # Discard the resumed state and observations if a writer raced us.
        return read_group(replace(group, append=None), progress, check)
    parsed = (
        run.s if run else None, run.launches if run else (), child_path,
        source.counts, source.skipped, source.failures, source.broken,
    )
    return parsed, observed


class _Stopped(Exception):
    pass


_stop = _updates = _expected_version = None


def _start_worker(stop, updates, version):
    global _stop, _updates, _expected_version
    _stop, _updates, _expected_version = stop, updates, version
    if updates is not None:
        # A stopped build abandons its progress messages.
        updates.cancel_join_thread()


def _read_worker(group):
    if PARSER_VERSION != _expected_version:
        raise RuntimeError("Paper Trail changed while starting parsing workers.")

    def check():
        if _stop.is_set():
            raise _Stopped

    def tick(path, size):
        _updates.put((path, size))

    return read_group(group, progress=tick if _updates is not None else None, check=check)


def read_groups(groups, progress=None, check=None):
    if len(groups) <= 1:
        for group in groups:
            yield group, read_group(group, progress, check)
        return

    workers = min(4, len(groups))
    context = get_context("spawn")
    stop = context.Event()
    updates = context.Queue() if progress else None
    active = set()

    def report_updates():
        if updates is None:
            return
        while True:
            try:
                path, size = updates.get_nowait()
            except Empty:
                return
            # A byte update can arrive after the group's result. The caller
            # has already counted the whole file in that case.
            if path in active:
                progress(path, size)

    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=context,
                                 initializer=_start_worker, initargs=(stop, updates, PARSER_VERSION)) as pool:
            def submit(group):
                active.update(group.sizes)
                return pool.submit(_read_worker, group)

            remaining = iter(groups)
            try:
                pending = {submit(group): group for group in islice(remaining, workers)}
                while pending:
                    if check:
                        check()
                    done, _ = wait(pending, timeout=0.1 if check or progress else None,
                                   return_when=FIRST_COMPLETED)
                    report_updates()
                    for future in done:
                        group = pending.pop(future)
                        active.difference_update(group.sizes)
                        yield group, future.result()
                        next_group = next(remaining, None)
                        if next_group is not None:
                            pending[submit(next_group)] = next_group
            finally:
                stop.set()
    finally:
        if updates is not None:
            updates.close()
