from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

__all__ = ["DeadReferenceError"]


if TYPE_CHECKING:
    from .reactive import ReactiveLike


class DeadReferenceError(RuntimeError):
    """Raised when an operation is attempted on a dead reactive object.

    A reactive object dies when it's removed from its store, e.g. when its key or the
    whole store is deleted. Check `sync_live` to know if an object is still usable.

    Example:
    ```python
    from syncwave import DeadReferenceError, SyncModel, Syncwave

    syncwave = Syncwave()


    class Settings(SyncModel):
        volume: int = 7


    settings = syncwave.create_store(Settings, name="settings")
    del syncwave["settings"]

    try:
        settings.volume += 1
    except DeadReferenceError as e:
        print(e)
        # > Operation attempted on a dead reference: <Settings(volume=7) (dead)>
    ```

    ---

    Abstract: Usage Documentation
        [Lifecycle](https://syncwave.dev/usage/reactivity/#lifecycle-and-syncstate)

    """

    def __init__(self, *, reference: ReactiveLike) -> None:  # ruff: ignore[undocumented-public-init]
        message = f"Operation attempted on a dead reference: {reference!r}"
        super().__init__(message)


class _InternalError(RuntimeError): ...


def unreachable(detail: str = "", /, *, from_: Exception | None = None) -> NoReturn:
    message = (detail or "Unreachable code was reached.") + "\n\n"
    message += "This is a bug in Syncwave, please report it at https://github.com/iannitello/syncwave/issues."
    if from_ is not None:
        raise _InternalError(message) from from_
    raise _InternalError(message)
