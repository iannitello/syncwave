from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, mkstemp
from threading import Lock, Timer
from typing import Any, Final
from zlib import crc32

from pydantic import TypeAdapter, ValidationError
from pydantic_core import PydanticSerializationError

from .errors import unreachable
from .watcher import watcher

__all__ = []


@dataclass(frozen=True)
class PendingWrite:
    value: Any
    ta: TypeAdapter
    timer: Timer


void: Final = object()
self_write: Final = object()


class _IO:
    DUMPS_CONFIG: Final[dict[str, Any]] = {"indent": 2, "warnings": "error"}
    DEBOUNCE_WINDOW: Final[float] = 0.05

    _ta = TypeAdapter(Any)

    def __init__(self) -> None:
        self._lock = Lock()
        self._pending_writes: dict[Path, PendingWrite] = {}
        self._checksum: dict[Path, tuple[int, int]] = {}

    def file_name_guard(self, name: str) -> None:
        # assumes name is already validated to be a non-empty string
        if os.sep in name or (os.altsep is not None and os.altsep in name):
            sep = repr(os.sep) + (f" or {os.altsep!r}" if os.altsep is not None else "")
            raise ValueError(f"File name cannot contain path separators ({sep}).")
        if Path(name).is_absolute():
            raise ValueError("File name cannot be an absolute path.")
        try:
            with TemporaryDirectory() as td:
                (Path(td) / name).mkdir()
        except OSError as e:
            raise ValueError(f"File name {name!r} is not valid: {e.strerror}") from None

    def sanitize_path(self, path: Path | str) -> Path:
        path_str = os.fspath(path)
        path_str = os.path.expandvars(path_str)
        path_str = os.path.expanduser(path_str)
        return Path(path_str).resolve()

    def create_dir(self, path: Path) -> None:
        if path.exists() and not path.is_dir():
            raise FileExistsError(f"Path '{path}' exists and is not a directory.")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except PermissionError as e:
            raise PermissionError(f"Permission denied to create dir '{path}'.") from e
        except OSError as e:
            raise OSError(f"Unable to create dir '{path}'.") from e

    def create_file(self, path: Path) -> None:
        self.create_dir(path.parent)
        if path.exists() and not path.is_file():
            raise FileExistsError(f"Path '{path}' exists and is not a file.")
        try:
            path.touch()
        except PermissionError as e:
            raise PermissionError(f"Permission denied to create file '{path}'.") from e
        except OSError as e:
            raise OSError(f"Unable to create file '{path}'.") from e

    def remove_file(self, path: Path) -> None:
        if path.exists() and not path.is_file():
            raise OSError(f"Path '{path}' exists but is not a regular file.")
        with self._lock:
            if path in self._pending_writes:
                self._pending_writes.pop(path).timer.cancel()
            self._checksum.pop(path, None)
            path.unlink(missing_ok=True)

    def init_json(self, path: Path, ta: TypeAdapter = _ta, default: Any = void) -> Any:
        created = not path.exists()
        self.create_file(path)
        content = path.read_bytes().strip()
        if content:
            value = self._deserialize(content, ta, path)
        else:
            value = default if default is not void else self._get_default(ta)
            if value is void:
                if created:
                    path.unlink()
                return void
        self._atomic_write(path, self._serialize(value, ta))
        return value

    def load(self, path: Path, ta: TypeAdapter = _ta) -> Any:
        # never returns `void`, it throws an error if the file is empty
        with self._lock:
            if path in self._pending_writes:
                pending = self._pending_writes[path]
                if pending.ta is ta:
                    return pending.value
                b = self._serialize(pending.value, pending.ta)
                return self._deserialize(b, ta, path)
        b = path.read_bytes()
        checksum = self._checksum.get(path)
        if checksum is not None and checksum[0] == len(b) and checksum[1] == crc32(b):
            return self_write
        return self._deserialize(b, ta, path)

    def dump(self, path: Path, value: Any, ta: TypeAdapter = _ta) -> None:
        with self._lock:
            if path in self._pending_writes:
                self._pending_writes[path].timer.cancel()
            timer = Timer(self.DEBOUNCE_WINDOW, self._scheduled_write, args=(path,))
            self._pending_writes[path] = PendingWrite(value, ta, timer)
            timer.start()

    def read_json(self, path: Path) -> str:
        # Internal test helper: respects pending writes to avoid debounce races.
        with self._lock:
            if path in self._pending_writes:
                pending = self._pending_writes[path]
                return self._serialize(pending.value, pending.ta).decode()
            return path.read_text("utf-8")

    def write_json(self, path: Path, text: str) -> None:
        # Internal test helper: cancels pending writes and writes atomically.
        with self._lock:
            if path in self._pending_writes:
                self._pending_writes.pop(path).timer.cancel()
            self._atomic_write(path, text.encode(), from_test=True)

    def flush(self, path: Path) -> None:
        with self._lock:
            pending = self._pending_writes.pop(path, None)
            if pending is None:
                return
            pending.timer.cancel()
            b = self._serialize(pending.value, pending.ta)
            self._atomic_write(path, b)

    def clear_self_write(self, path: Path) -> None:
        with self._lock:
            self._checksum.pop(path, None)

    def _scheduled_write(self, path: Path) -> None:
        with self._lock:
            # `cancel()` is best effort: this could run with a missing pending write.
            try:
                pending = self._pending_writes.pop(path)
            except KeyError:
                return  # A newer `dump` or `write_json` has taken over, nothing to do.

            # Only guarded `_serialize`: runs on a timer thread (useless traceback).
            try:
                b = self._serialize(pending.value, pending.ta)
            except PydanticSerializationError as e:
                # Failing here is a bug: values from a store must serialize.
                unreachable(f"An invalid value reached the store: '{path}'.", from_=e)

            self._atomic_write(path, b)

    def _atomic_write(self, path: Path, b: bytes, *, from_test: bool = False) -> None:
        fd, tmp_path = mkstemp(prefix=watcher.TMP_FILE_PREFIX, dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as tmp_file:
                tmp_file.write(b)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            if not from_test:
                self._checksum[path] = (len(b), crc32(b))
            os.replace(tmp_path, path)  # atomically replace the target file

        except Exception as e:
            # Attempt to remove temporary file on error
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
            self._checksum.pop(path, None)
            raise OSError(
                f"Failed to write JSON to '{path}'. "
                f"Temporary file '{tmp_path}' removed. Original error: {e}"
            ) from e

    def _serialize(self, value: Any, ta: TypeAdapter) -> bytes:
        return ta.dump_json(value, **self.DUMPS_CONFIG) + b"\n"

    def _deserialize(self, b: bytes, ta: TypeAdapter, path: Path) -> Any:
        try:
            value = ta.validate_json(b)
        except ValidationError as e:
            try:
                self._ta.validate_json(b)
            except ValidationError:
                raise ValueError(f"File '{path}' contains malformed JSON.") from None
            raise ValueError(f"File '{path}' contains unexpected data type.") from e
        # Validate_json can succeed while dump_json fails, e.g. in case of an invalid
        # default_factory or a validator/serializer mismatch.
        try:
            ta.dump_json(value, warnings="error")
        except PydanticSerializationError as e:
            err = f"The store associated with file '{path}' cannot be serialized."
            raise ValueError(err) from e
        return value

    def _get_default(self, ta: TypeAdapter) -> Any:
        defaults = [{}, [], "", None]
        for default in defaults:
            try:
                return ta.validate_python(default)
            except ValidationError:
                continue
        return void


io = _IO()
