"""The shared half of the ``extra`` field lists.

A path is dotted and looks through lists: ``events.statusCode`` is ``statusCode``
on every entry. Listing an object itself covers everything in it.
"""

from __future__ import annotations

from collections.abc import Iterator
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

_NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-postnl/issues/new"
    "?template=unrecognised_status.yml"
)


class FieldList:
    """The published and withheld fields of one kind of response."""

    def __init__(
        self, source: str, extra: dict[str, str], withheld: frozenset[str]
    ) -> None:
        """Keep the response path -> ``extra`` name pairs and the other paths."""
        self.source = source
        self.extra = extra
        self.known = extra.keys() | withheld
        # The objects whose fields are listed one by one.
        self.containers = frozenset(
            path.rpartition(".")[0] for path in self.known if "." in path
        )
        # Fields already reported, so each is logged once and not on every poll.
        self.logged: set[str] = set()

    def build_extra(self, raw: dict) -> dict[str, Any]:
        """Return the published fields of a response, flat, without the empty ones.

        Not every type is confirmed, so anything but a single value is left out:
        an object could hold something personal.
        """
        extra: dict[str, Any] = {}
        for path, name in self.extra.items():
            value: Any = raw
            for key in path.split("."):
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, str | int | float) and value != "":
                extra[name] = value
        return extra

    def _unknown(self, value: Any, prefix: str) -> Iterator[str]:
        """Yield the path of every field we have not placed yet."""
        if isinstance(value, list):
            for item in value:
                yield from self._unknown(item, prefix)
        elif isinstance(value, dict):
            for key, item in value.items():
                # ``__typename`` is there because our own GraphQL query asks for it.
                if key == "__typename":
                    continue
                path = f"{prefix}{key}"
                if path in self.containers:
                    yield from self._unknown(item, f"{path}.")
                elif path not in self.known:
                    yield path

    def warn_unknown_fields(self, raw: dict) -> None:
        """Log response fields we have not placed yet: names only, once each."""
        new = set(self._unknown(raw, "")) - self.logged
        if not new:
            return
        self.logged.update(new)
        _LOGGER.warning(
            "PostNL sent fields this integration does not know yet (%s). They are "
            "left out of the extra attribute; tracking is not affected. Please open "
            "an issue and paste this line (it holds field names only): %s\n  %s",
            self.source,
            _NEW_ISSUE_URL,
            ", ".join(sorted(new)),
        )
