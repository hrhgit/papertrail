"""Checkpoints for a single, uncompressed Codex rollout."""

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..cache import ParseCache, stamp
from .claude import READ_CHUNK
from .paths import paths_unchanged

if TYPE_CHECKING:
    from .codex import Rollout


class RolloutChanged(Exception):
    """The log changed during a resumed parse."""


@dataclass(frozen=True)
class AppendTarget:
    cache: ParseCache
    snapshot: tuple


@dataclass
class Checkpoint:
    offset: int
    digest: bytes
    run: "Rollout"
    child_path: str | None
    next_seq: int
    failures: dict
    skipped: dict
    counts: dict
    observed: dict


def _verify_prefix(stream, checkpoint, check):
    # Growth alone cannot distinguish a pure append from a rewrite followed
    # by an append. Check the bytes without decoding the old records again.
    digest = hashlib.sha256()
    remaining = checkpoint.offset
    while remaining:
        if check:
            check()
        try:
            chunk = stream.read(min(remaining, READ_CHUNK))
        except OSError:
            return None
        if not chunk:
            return None
        digest.update(chunk)
        remaining -= len(chunk)
    return digest if digest.digest() == checkpoint.digest else None


def _unreadable(source, path):
    source.failures["unreadable_rollout"] += 1
    source.broken.add(path)


def read_appendable(source, sid, path, target, observed):
    snapshot = target.snapshot
    size = snapshot[1]
    # The identity stays stable as this inode grows. The digest guards the
    # actual old bytes, and ParseCache also keys the entry by parser version.
    key = target.cache.entry("codex", [path], kind="append", stamps=((snapshot[0], snapshot[4]),))
    previous = target.cache.get(key)
    try:
        stream = path.open("rb")
    except OSError:
        _unreadable(source, path)
        return None, None

    with stream:
        digest = None
        if (isinstance(previous, Checkpoint) and 0 < previous.offset < size
                and previous.run.s.id == sid and paths_unchanged(previous.observed)):
            digest = _verify_prefix(stream, previous, source.check)

        if digest is None:
            try:
                stream.seek(0)
            except OSError:
                _unreadable(source, path)
                return None, None
            digest = hashlib.sha256()
            offset, run, child_path, next_seq = 0, None, None, 0
        else:
            offset, run, child_path, next_seq = previous.offset, previous.run, previous.child_path, previous.next_seq
            source.failures.update(previous.failures)
            source.skipped.update(previous.skipped)
            source.counts.update(previous.counts)
            observed.update(previous.observed)
            run.source, run.count = source, source.counts
            if source.tick:
                source.tick(path, offset)

        resumed = boundary = offset > 0

        def lines():
            nonlocal offset, boundary
            while offset < size:
                try:
                    line = stream.readline(size - offset)
                except OSError:
                    _unreadable(source, path)
                    return
                if not line:
                    return
                digest.update(line)
                offset += len(line)
                boundary = line.endswith(b"\n")
                yield stream, line

        records = source._records(source._tracked_lines(path, False, lines()))
        run, child_path, next_seq = source._consume_group(sid, [path], records, run, child_path, next_seq)
        unchanged = stamp(path) == snapshot
        if resumed and not unchanged:
            raise RolloutChanged
        if run is not None and boundary and offset == size and path not in source.broken and unchanged:
            if source.check:
                source.check()
            # Serialise before finish() settles deferred receipts and ties
            # hints to edits. A later append can change those decisions.
            target.cache.put(key, Checkpoint(offset, digest.digest(), run, child_path, next_seq,
                                             source.failures, source.skipped, source.counts, observed))
        return run, child_path
