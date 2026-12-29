"""Ergonomic query helpers (`Mask`, `QueryList`, `wrap_box`) over `python-box`."""

from __future__ import annotations

import builtins
from collections.abc import Callable, Iterable
from typing import Any

from box import Box, BoxList


def _resolve_key(item: Any, key: str | Callable[[Any], Any]) -> Any:
    """Resolve a dotted attribute/dict path or callable against `item`."""
    if callable(key):
        return key(item)
    cur = item
    for part in key.split("."):
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = getattr(cur, part, None)
    return cur


class Mask(list[bool]):
    """Boolean mask supporting element-wise `&`, `|`, and `~`."""

    def _validate_other(self, other: Any) -> list[bool]:
        if not isinstance(other, (list, tuple)):
            raise TypeError(f"Expected a Mask or bool sequence, got {type(other).__name__}")
        if len(other) != len(self):
            raise ValueError(
                f"Mask length mismatch: {len(self)} != {len(other)}"
            )
        return [bool(x) for x in other]

    def __and__(self, other: Any) -> Mask:
        if not isinstance(other, (list, tuple)):
            return NotImplemented
        rhs = self._validate_other(other)
        return Mask([a and b for a, b in zip(self, rhs, strict=True)])

    def __rand__(self, other: Any) -> Mask:
        return self.__and__(other)

    def __or__(self, other: Any) -> Mask:
        if not isinstance(other, (list, tuple)):
            return NotImplemented
        rhs = self._validate_other(other)
        return Mask([a or b for a, b in zip(self, rhs, strict=True)])

    def __ror__(self, other: Any) -> Mask:
        return self.__or__(other)

    def __invert__(self) -> Mask:
        return Mask([not a for a in self])


def _is_bool_mask(key: Any, expected_len: int) -> bool:
    if isinstance(key, Mask):
        return True
    if isinstance(key, list) and len(key) == expected_len and len(key) > 0:
        return all(isinstance(x, bool) for x in key)
    return False


class QueryList(BoxList):
    """`BoxList` subclass with vectorized projection, filtering, sorting, and joins."""

    def __init__(self, iterable: Iterable[Any] | None = None, **box_options: Any) -> None:
        if iterable is None:
            super().__init__(**box_options)
        else:
            super().__init__([wrap_box(v) for v in iterable], **box_options)

    def __getattr__(self, name: str) -> QueryList:
        if name.startswith("_"):
            raise AttributeError(name)
        extracted: list[Any] = []
        for item in self:
            if isinstance(item, dict):
                extracted.append(item.get(name))
            else:
                extracted.append(getattr(item, name, None))
        return QueryList(extracted)

    def __eq__(self, other: object) -> Any:
        if isinstance(other, (list, tuple)):
            return super().__eq__(other)
        return Mask([item == other for item in self])

    def __ne__(self, other: object) -> Any:
        if isinstance(other, (list, tuple)):
            return super().__ne__(other)
        return Mask([item != other for item in self])

    def _elementwise_cmp(self, other: Any, op: Callable[[Any, Any], bool]) -> Mask:
        if isinstance(other, QueryList):
            if len(self) != len(other):
                raise ValueError(
                    f"QueryList length {len(self)} does not match {len(other)}"
                )
            return Mask(
                [
                    a is not None and b is not None and op(a, b)
                    for a, b in zip(self, other, strict=True)
                ]
            )
        return Mask([item is not None and op(item, other) for item in self])

    def eq(self, other: object) -> Mask:
        """Element-wise equality comparison returning a `Mask`."""
        if isinstance(other, QueryList):
            if len(self) != len(other):
                raise ValueError(
                    f"QueryList length {len(self)} does not match {len(other)}"
                )
            return Mask([a == b for a, b in zip(self, other, strict=True)])
        return Mask([item == other for item in self])

    def __lt__(self, other: Any) -> Mask:
        return self._elementwise_cmp(other, lambda a, b: a < b)

    def __le__(self, other: Any) -> Mask:
        return self._elementwise_cmp(other, lambda a, b: a <= b)

    def __gt__(self, other: Any) -> Mask:
        return self._elementwise_cmp(other, lambda a, b: a > b)

    def __ge__(self, other: Any) -> Mask:
        return self._elementwise_cmp(other, lambda a, b: a >= b)

    def isin(self, values: Iterable[Any]) -> Mask:
        """Return a `Mask` where each element is in `values`."""
        opts = list(values)
        try:
            lookup: Any = set(opts)
        except TypeError:
            lookup = opts
        return Mask([item in lookup for item in self])

    def contains(self, value: Any) -> Mask:
        """Return a `Mask` where each element contains `value`."""
        result: list[bool] = []
        for item in self:
            if item is None:
                result.append(False)
            elif isinstance(item, (str, bytes, list, tuple, set, dict)):
                result.append(value in item)
            else:
                result.append(False)
        return Mask(result)

    def not_none(self) -> Mask:
        """Return a `Mask` where each element is not `None`."""
        return Mask([item is not None for item in self])

    def __getitem__(self, key: Any) -> Any:
        if _is_bool_mask(key, len(self)):
            if len(key) != len(self):
                raise ValueError(
                    f"Mask length {len(key)} does not match QueryList length {len(self)}"
                )
            return QueryList([item for item, keep in zip(self, key, strict=True) if keep])
        res = super().__getitem__(key)
        if isinstance(key, slice):
            return QueryList(res)
        return res

    def where(
        self,
        predicate: Mask | Callable[[Any], Any] | list[bool] | None = None,
        **kwargs: Any,
    ) -> QueryList:
        """Filter items by a `Mask`, callable predicate, and/or field equality kwargs."""
        items: list[Any]
        if predicate is not None:
            if _is_bool_mask(predicate, len(self)) or isinstance(predicate, Mask):
                items = list(self[predicate])
            elif callable(predicate):
                items = [item for item in self if predicate(item)]
            else:
                raise TypeError(
                    f"Unsupported predicate type: {type(predicate).__name__}"
                )
        else:
            items = list(self)

        if kwargs:
            items = [
                item
                for item in items
                if all(_resolve_key(item, k) == v for k, v in kwargs.items())
            ]
        return QueryList(items)

    def first(
        self,
        predicate: Mask | Callable[[Any], Any] | list[bool] | None = None,
        **kwargs: Any,
    ) -> Any | None:
        """Return the first matching item, or `None`."""
        filtered = self.where(predicate, **kwargs) if (predicate is not None or kwargs) else self
        return filtered[0] if filtered else None

    def sort_by(
        self,
        key: str | Callable[[Any], Any],
        *,
        reverse: bool = False,
    ) -> QueryList:
        """Return a new `QueryList` sorted by a dotted key path or callable."""
        return QueryList(sorted(self, key=lambda item: _resolve_key(item, key), reverse=reverse))

    def group_by(self, key: str | Callable[[Any], Any]) -> Box:
        """Group elements by `key` into a `Box` of `QueryList` buckets."""
        grouped: dict[Any, list[Any]] = {}
        for item in self:
            bucket_key = _resolve_key(item, key)
            grouped.setdefault(bucket_key, []).append(item)
        return Box({k: QueryList(v) for k, v in grouped.items()})

    def index_by(self, key: str | Callable[[Any], Any]) -> Box:
        """Index elements by `key` into a `Box`."""
        return Box({_resolve_key(item, key): item for item in self})

    def join(
        self,
        mapping_or_list: dict[Any, Any] | list[Any],
        *,
        on: str = "symbol",
        other_key: str | None = None,
        into: str = "joined",
    ) -> QueryList:
        """Left-join items against a dict/Box or list without mutating the source objects."""
        if isinstance(mapping_or_list, dict):
            lookup: dict[Any, Any] = mapping_or_list
        else:
            right_key = other_key or on
            lookup = {}
            for other in mapping_or_list:
                k = _resolve_key(other, right_key)
                if k is not None:
                    lookup[k] = other

        joined: list[Any] = []
        for item in self:
            key_val = _resolve_key(item, on)
            matched = lookup.get(key_val)
            if isinstance(item, dict):
                copied = dict(item)
                copied[into] = wrap_box(matched)
                joined.append(wrap_box(copied))
            else:
                joined.append(item)
        return QueryList(joined)

    def unique(self) -> QueryList:
        """Return unique elements preserving first-seen order."""
        seen_hashable: set[Any] = set()
        seen_unhashable: list[Any] = []
        out: list[Any] = []
        for item in self:
            try:
                if item in seen_hashable:
                    continue
                seen_hashable.add(item)
                out.append(item)
            except TypeError:
                if item in seen_unhashable:
                    continue
                seen_unhashable.append(item)
                out.append(item)
        return QueryList(out)

    def sum(self, default: int | float = 0) -> Any:
        """Sum non-None values, returning `default` if empty."""
        vals = [x for x in self if x is not None]
        return builtins.sum(vals) if vals else default

    def min(self, default: Any = None) -> Any:
        """Minimum of non-None values, returning `default` if empty."""
        vals = [x for x in self if x is not None]
        return builtins.min(vals) if vals else default

    def max(self, default: Any = None) -> Any:
        """Maximum of non-None values, returning `default` if empty."""
        vals = [x for x in self if x is not None]
        return builtins.max(vals) if vals else default

    def flatten(self) -> QueryList:
        """Flatten one level of nested sequences into a new `QueryList`."""
        out: list[Any] = []
        for item in self:
            if item is None:
                continue
            if isinstance(item, (list, tuple)):
                out.extend(item)
            else:
                out.append(item)
        return QueryList(out)

    def to_list(self) -> list[Any]:
        """Convert back to a plain Python `list` recursively."""
        return super().to_list()


def wrap_box(value: Any) -> Any:
    """Recursively wrap dicts in `Box` and lists in `QueryList`.

    Live `Box(default_box=True)` contexts (such as per-ship `ctx`) are returned
    unchanged so mutations continue to hit the shared live object.
    """
    if isinstance(value, QueryList):
        return value
    if isinstance(value, Box):
        if value._box_config.get("default_box"):
            return value
        return Box({k: wrap_box(v) for k, v in value.items()})
    if isinstance(value, dict):
        return Box({k: wrap_box(v) for k, v in value.items()})
    if isinstance(value, list):
        return QueryList([wrap_box(v) for v in value])
    return value


__all__ = ["Mask", "QueryList", "wrap_box"]
