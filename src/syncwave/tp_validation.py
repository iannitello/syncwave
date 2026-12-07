from __future__ import annotations

from dataclasses import is_dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, Flag
from inspect import isclass
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from pathlib import Path
from re import Pattern
from types import UnionType
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    Never,
    Union,
    get_args,
    get_origin,
)
from uuid import UUID

from pydantic import (
    BaseModel,
    ByteSize,
    Discriminator,
    RootModel,
    TypeAdapter,
    ValidationError,
)
from pydantic.dataclasses import dataclass as py_dataclass, rebuild_dataclass
from pydantic.fields import FieldInfo
from pydantic_core import (
    PydanticSerializationError,
    PydanticUndefined,
    from_json,
    to_json,
)

from .errors import unreachable
from .ownership import ingest
from .reactive import Context, Reactive, ReactiveLike, UnionCtx, is_reactive_cls
from .sync_collection import (
    KT,
    VT,
    SyncCollection,
    SyncDict,
    SyncDictCtx,
    SyncList,
    SyncListCtx,
    SyncSet,
    SyncSetCtx,
    type_args,
)
from .sync_model import (
    SyncModel,
    SyncModelCtx,
    SyncRoot,
    is_model_like,
    is_sync_dataclass,
    undecorated_guard,
)

__all__ = []

if TYPE_CHECKING:
    from .sync_model import ModelLike, SyncModelLike


def str_guard(param: str, value: Any) -> None:
    if not isinstance(value, str):
        tp_name = type(value).__qualname__
        raise TypeError(f"Expected a `str` for param '{param}', got `{tp_name}`.")
    if not value.strip():
        raise ValueError(f"'{param}' cannot be empty or whitespace only.")


def validate_default(value: Any, ta: TypeAdapter, tp: Any) -> Any:
    tp_name = tp.__qualname__ if isclass(tp) and not get_args(tp) else str(tp)
    err = f"Default value `{value!r}` is not valid: "
    try:
        return ingest(value, ta)
    except ValidationError as e:
        raise ValueError(err + f"cannot be validated against type `{tp_name}`.") from e
    except PydanticSerializationError as e:
        raise ValueError(err + f"cannot be serialized as type `{tp_name}`.") from e


def collection_wrap(
    cls: type[SyncModelLike],
    collection: type[SyncDict[Any, Never] | SyncList[Never]] | Literal["auto"] | None,
) -> type[ReactiveLike]:

    if collection is None:
        return cls
    if collection == "auto":
        if issubclass(cls, RootModel):
            return cls
        if "key" in cls.__pydantic_fields__:
            key_tp = _field_annotation(cls.__pydantic_fields__["key"])
            _validate_dict_key_tp(key_tp)
            return SyncDict[key_tp, cls]  # ty: ignore[invalid-type-form]
        return SyncList[cls]

    origin: Any = get_origin(collection) or collection  # Any for type checkers
    args = get_args(collection)
    tp_name = getattr(origin, "__qualname__", repr(origin))

    is_dict = isclass(origin) and issubclass(origin, SyncDict)
    is_list = isclass(origin) and issubclass(origin, SyncList)
    is_set = isclass(origin) and issubclass(origin, SyncSet)

    if not (is_dict or is_list):
        err = "`collection` must be `SyncDict`, `SyncList`, `None`, or `'auto'`. "
        if is_set:
            err += "`SyncSet` cannot be used because it cannot contain reactive items."
        else:
            err += f"Got `{tp_name}` instead."
        raise ValueError(err)

    if is_list:
        if args:
            raise TypeError(
                f"`{tp_name}` takes no type arguments when passed as `collection`: "
                "its items are the decorated class."
            )
        return origin[cls]

    if len(args) > 1:
        raise TypeError(
            f"`{tp_name}` takes only the key type when passed as `collection`, e.g. "
            f"`{tp_name}[int]`: its values are the decorated class."
        )
    if is_dict:
        if not args:
            return origin[str, cls]
        _validate_dict_key_tp(args[0])
        return origin[args[0], cls]
    unreachable()


def drill_tp(tp: Any, _err_if_reactive: str = "") -> Context | UnionCtx | None:
    origin = get_origin(tp) or tp
    args = get_args(tp)
    tp_name = getattr(origin, "__qualname__", repr(origin))

    if (annotated_inner := _handle_annotated(origin, args)) is not None:
        return drill_tp(annotated_inner, _err_if_reactive)

    if (union_members := _handle_union(origin, args)) is not None:
        u_ctx = UnionCtx()
        for member in union_members:
            ctx = drill_tp(member, _err_if_reactive)
            if isinstance(ctx, Context):
                u_ctx[ctx.tp] = ctx
            elif isinstance(ctx, UnionCtx):  # e.g. a member `Annotated[A | B, ...]`
                u_ctx.update(ctx)
        return u_ctx or None

    _handle_literal(origin, args)  # nothing to do, just to check there are args

    if isclass(origin):
        if is_reactive_cls(origin):
            if _err_if_reactive:
                raise TypeError(f"`{tp_name}` cannot be used here: {_err_if_reactive}")
            from .syncwave import Syncwave

            bases = (Reactive, SyncCollection, SyncModel, SyncRoot)
            if issubclass(origin, Syncwave) or origin in bases:
                raise TypeError(f"`{tp_name}` cannot be used here.")

            if issubclass(origin, SyncDict):
                return _get_sync_dict_ctx(tp)
            if issubclass(origin, SyncList):
                return _get_sync_list_ctx(tp)
            if issubclass(origin, SyncSet):
                return _get_sync_set_ctx(tp)
            if is_model_like(origin):
                return _parse_model(origin)
            unreachable()

        undecorated_guard(origin)
        if is_model_like(origin):
            return _parse_model(origin)
        if is_dataclass(origin):
            py_dc = py_dataclass()(origin)
            return _parse_model(py_dc, key=origin)

        if issubclass(origin, dict):
            if args:
                _validate_dict_key_tp(args[0])
            else:
                raise TypeError("Use `dict[str, Any]` instead of a bare `dict`.")
        if issubclass(origin, (set, frozenset)) and args:
            arg_name = getattr(args[0], "__qualname__", repr(args[0]))
            err = f"`{tp_name}` must hold hashable elements, got `{arg_name}`."
            _validate_hashable(args[0], err)

    for arg in args:
        drill_tp(arg, _err_if_reactive=f"`{tp_name}` is not a reactive container.")

    return None


_KNOWN_MODELS: dict[type[Any], SyncModelCtx | None] = {}


def _parse_model(cls: type[ModelLike], key: type | None = None) -> SyncModelCtx | None:
    key_ = key if key is not None else cls
    if key_ in _KNOWN_MODELS:
        return _KNOWN_MODELS[key_]

    if not cls.__pydantic_complete__:
        if issubclass(cls, BaseModel):
            cls.model_rebuild()  # runs `__pydantic_on_complete__`, which parses
        else:
            rebuild_dataclass(cls)
        if key_ in _KNOWN_MODELS:
            return _KNOWN_MODELS[key_]

    try:
        return _parse_fields(cls, key_)
    except BaseException:
        _KNOWN_MODELS.pop(key_, None)  # never keep a half-built context
        raise


def _parse_fields(cls: type[ModelLike], key: type) -> SyncModelCtx | None:
    # using `is_reactive_cls` is equivalent, but the type checker doesn't understand
    is_reactive = issubclass(cls, SyncModel) or is_sync_dataclass(cls)

    config = getattr(cls, "model_config", {}) or getattr(cls, "__pydantic_config__", {})
    dc_params = getattr(cls, "__dataclass_params__", None)
    if is_reactive:
        name = cls.__qualname__
        if config.get("frozen", False) or getattr(dc_params, "frozen", False):
            raise TypeError(f"Frozen model `{name}` cannot be reactive.")
        if config.get("extra") == "allow":
            raise TypeError(f"Reactive model `{name}` cannot use `extra='allow'`.")

    # Entering `ctx` empty and filled below. Recursive references get this same object.
    fields_ctx: dict[str, Context | UnionCtx] = {}
    fields_type_adapter: dict[str, TypeAdapter[Any]] = {}

    validate_assignment = config.get("validate_assignment", False)
    ctx = (
        SyncModelCtx(cls, fields_ctx, fields_type_adapter, validate_assignment)
        if is_reactive
        else None
    )
    _KNOWN_MODELS[key] = ctx

    for field_name, field_info in cls.__pydantic_fields__.items():
        err = f"Field `{field_name}` in `{cls.__qualname__}`: "
        if is_reactive and field_info.frozen:
            raise TypeError(err + "reactive models cannot have frozen fields.")

        err += "not in a reactive model (breaks the reactive chain)."
        tp = _field_annotation(field_info)
        field_ctx = drill_tp(tp, _err_if_reactive="" if is_reactive else err)

        if field_ctx is not None:
            fields_ctx[field_name] = field_ctx
        fields_type_adapter[field_name] = TypeAdapter(tp)

        if field_info.default is not PydanticUndefined:
            validate_default(field_info.default, fields_type_adapter[field_name], tp)

    return ctx


def _field_annotation(field_info: FieldInfo) -> Any:
    tp = field_info.rebuild_annotation()
    if (discriminator := field_info.discriminator) is None:
        return tp
    if not isinstance(discriminator, Discriminator):
        discriminator = Discriminator(discriminator)
    return Annotated[tp, discriminator]  # ty: ignore[invalid-type-form]


def _get_sync_dict_ctx(tp: type[SyncDict[KT, VT]]) -> SyncDictCtx[KT, VT]:
    args = type_args(tp, SyncDict)

    if len(args) == 2:
        _validate_dict_key_tp(args[0])
        inner_ctx = drill_tp(args[1])
        key_type_adapter = TypeAdapter(args[0])
        val_type_adapter = TypeAdapter(args[1])
    elif len(args) == 0:
        inner_ctx = None
        key_type_adapter = TypeAdapter(str)
        val_type_adapter = TypeAdapter(Any)
    else:
        raise TypeError("`SyncDict` requires 0 or 2 type arguments.")

    return SyncDictCtx(tp, inner_ctx, key_type_adapter, val_type_adapter)


def _get_sync_list_ctx(tp: type[SyncList[VT]]) -> SyncListCtx[VT]:
    args = type_args(tp, SyncList)

    if len(args) == 1:
        inner_ctx = drill_tp(args[0])
        item_type_adapter = TypeAdapter(args[0])
    elif len(args) == 0:
        inner_ctx = None
        item_type_adapter = TypeAdapter(Any)
    else:
        raise TypeError("`SyncList` requires 0 or 1 type argument.")

    return SyncListCtx(tp, inner_ctx, item_type_adapter)


def _get_sync_set_ctx(tp: type[SyncSet[VT]]) -> SyncSetCtx[VT]:
    args = type_args(tp, SyncSet)

    if len(args) == 1:
        tp_name = getattr(args[0], "__qualname__", repr(args[0]))
        err = f"`SyncSet` must hold hashable elements, got `{tp_name}`."
        _validate_hashable(args[0], err)
        drill_tp(args[0], _err_if_reactive="`SyncSet` cannot hold reactive items.")
        item_type_adapter = TypeAdapter(args[0])
    elif len(args) == 0:
        item_type_adapter = TypeAdapter(Any)
    else:
        raise TypeError("`SyncSet` requires 0 or 1 type argument.")

    return SyncSetCtx(tp, None, item_type_adapter)


# Whitelist: types that round-trip as dict keys through JSON (dump_json/validate_json).
# See: https://pydantic.dev/docs/validation/latest/concepts/conversion_table/
_VALID_DICT_KEY_TYPES: list[type] = [
    str,
    int,
    float,
    bool,
    bytes,
    Decimal,
    Pattern,
    Path,
    date,
    datetime,
    time,
    timedelta,
    UUID,
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
    ByteSize,
]


_VALID_DICT_KEY_TYPES_STR = (
    ", ".join(
        f"`{tp.__qualname__}`"
        for tp in _VALID_DICT_KEY_TYPES
        if tp.__module__ == "builtins"
    )
    + ", `enum.Enum`, `typing.Literal`, "
    + ", ".join(
        f"`{tp.__module__}.{tp.__qualname__}`"
        for tp in _VALID_DICT_KEY_TYPES
        if tp.__module__ != "builtins"
    )
)

# NOTE: Dict keys must serialize to valid JSON object keys and parse back unambiguously.
# This can't be delegated to a TypeAdapter because Syncwave's requirements are stricter:
# e.g. `dict[int | str, int]` is accepted by Pydantic, but 1 and "1" collide on load.
#
# Also, Pydantic accepts more key types than it can round-trip (even before Syncwave's
# stricter requirements). E.g. `Literal[1, "a"]` can be dumped just fine as `{"1": 0}`,
# but `validate_json` then fails because the JSON string `"1"` is not converted to an
# integer and doesn't match the `Literal` members. A similar issue occurs with enums.
#
# Here are the overall requirements to use these types as dict keys: `Literal` members
# must all be strings (members of str-subclassed enums are allowed). `Enum` values must
# all be strings (members of str-subclassed enums are also allowed). Enums subclassing
# `str`, `int`, or `float` (e.g. `IntEnum`) are allowed. `Flag` are always rejected
# because composite members (`A | B`) pass write validation but can't be deserialized.


def _validate_dict_key_tp(tp: Any) -> None:
    origin = get_origin(tp) or tp
    args = get_args(tp)

    if origin in _VALID_DICT_KEY_TYPES:
        return

    if (annotated_inner := _handle_annotated(origin, args)) is not None:
        _validate_dict_key_tp(annotated_inner)
        return

    tp_name = tp.__qualname__ if isclass(tp) and not args else str(tp)
    err = f"Invalid dict key type `{tp_name}`: "

    if _handle_union(origin, args) is not None:
        raise TypeError(
            err + "unions are always rejected when used as dict keys because a JSON "
            "object key (which is always a string) cannot be deserialized "
            "unambiguously back to one specific member of the union."
        )

    if (literal_members := _handle_literal(origin, args)) is not None:
        if all(isinstance(m, str) for m in literal_members):  # all-string members
            _check_collisions(literal_members, err)
            return
        raise TypeError(
            err + "`Literal` may only have string members when used as dict keys "
            "(members of a `StrEnum`, or of an `Enum` subclassing `str`, are "
            "allowed); other member types, or mixed types, are not supported (yet)."
        )

    if isclass(origin) and issubclass(origin, Enum):
        if issubclass(origin, Flag):
            raise TypeError(
                err + "flag enums are always rejected when used as dict keys because "
                "composite members (e.g. `A | B`) cannot be restored from a JSON "
                "object key."
            )
        if (
            issubclass(origin, (str, int, float))  # `class E(str, Enum):`, `IntEnum`
            or all(isinstance(m.value, str) for m in origin)  # all-string members
        ):
            _check_collisions(tuple(origin), err)
            return
        raise TypeError(
            err + "enums must subclass `str`, `int`, or `float` (like `IntEnum`) when "
            "used as dict keys. Plain enums may only be used if all member values "
            "are strings (values taken from a different `StrEnum`, or from an `Enum` "
            "subclassing `str`, count as strings)."
        )

    _validate_hashable(tp, err + "not hashable.")

    raise TypeError(
        err + "a valid key type must:\n"
        "  1. serialize to a valid JSON object key (JSON keys are always strings),\n"
        "  2. deserialize from JSON back to the same value,\n"
        "  3. be hashable.\n\n"
        f"The key types currently supported are: {_VALID_DICT_KEY_TYPES_STR}."
    )


def _check_collisions(keys: tuple[Any, ...], err: str) -> None:
    original_keys = keys
    keys = tuple(dict.fromkeys(keys))

    # Python keys collisions: `(1, 1.0, True)` all hash to `1`.
    if len(original_keys) > len(keys):
        pairs = [
            f"{original_key!r} and {key!r}"
            for original_key in original_keys
            for key in keys
            if original_key is not key and original_key == key
        ]
        raise TypeError(err + f"{', '.join(pairs)} collide as Python dict keys.")

    # JSON key collisions: `("a", <E.A: 'a'>)` both serialize to `"a"`.
    groups: dict[str, list[Any]] = {}
    for key in keys:
        try:
            json_key = next(iter(from_json(to_json({key: None}))))
        except PydanticSerializationError:
            err += f"{key!r} cannot be serialized as a JSON object key."
            raise TypeError(err) from None
        except ValueError:
            err += f"{key!r} cannot be deserialized from JSON."
            raise TypeError(err) from None
        groups.setdefault(json_key, []).append(key)

    collisions = {jk: ks for jk, ks in groups.items() if len(ks) > 1}
    if collisions:
        parts = [
            f"{', '.join(repr(k) for k in ks)} all serialize to {jk!r}"
            for jk, ks in collisions.items()
        ]
        raise TypeError(err + f"{'; '.join(parts)}.")


def _validate_hashable(tp: type, err: str) -> None:
    origin = get_origin(tp) or tp
    args = get_args(tp)

    if (annotated_inner := _handle_annotated(origin, args)) is not None:
        _validate_hashable(annotated_inner, err)
        return
    if (union_members := _handle_union(origin, args)) is not None:
        [_validate_hashable(member, err) for member in union_members]
        return
    if (literal_members := _handle_literal(origin, args)) is not None:
        [_validate_hashable(_get_tp(member), err) for member in literal_members]
        return

    if isclass(origin):
        if getattr(origin, "__hash__", None) is None:
            raise TypeError(err)
        # tuple and frozenset are hashable only if all elements are hashable
        if issubclass(origin, (tuple, frozenset)) and args:
            [_validate_hashable(arg, err) for arg in args]
        # enums are hashable only if their members' values are hashable
        if issubclass(origin, Enum):
            [_validate_hashable(_get_tp(member.value), err) for member in origin]
        return

    [_validate_hashable(arg, err) for arg in args]


def _get_tp(v: Any) -> type:
    # Drills down to the innermost type of an enum member value.
    if isinstance(v, Enum):
        return _get_tp(v.value)
    return type(v)


def _handle_annotated(origin: Any, args: tuple[Any, ...]) -> Any | None:
    if origin is not Annotated:
        return None
    if len(args) < 1:
        raise TypeError("`Annotated` must have at least one type argument.")
    return args[0]


def _handle_union(origin: Any, args: tuple[Any, ...]) -> tuple[Any, ...] | None:
    if origin is not Union and origin is not UnionType:
        return None
    if not args:
        raise TypeError("`Union` must have at least one type argument.")
    return args


def _handle_literal(origin: Any, args: tuple[Any, ...]) -> tuple[Any, ...] | None:
    if origin is not Literal:
        return None
    if not args:
        raise TypeError("`Literal` must have at least one type argument.")
    return args
