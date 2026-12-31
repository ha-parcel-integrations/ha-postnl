"""Which PostNL letters fields are published under ``extra``, and which are not.

``extra`` holds what the parcel contract has no field for. It ends up in sensor
attributes and in events, which Home Assistant stores, so a field only reaches
it from ``EXTRA_FIELDS``. Every other known field is in ``WITHHELD_FIELDS``; one
in neither is left out and logged once, so it gets a deliberate place.
``docs/api-fields/letter.md`` explains the choice per field and a test keeps it in
step with this module.
"""

from __future__ import annotations

from .extra_common import FieldList

# Response path -> name in ``extra``. A field other carriers have too gets the
# name they share; one only this carrier has keeps its own, in snake_case.
EXTRA_FIELDS: dict[str, str] = {}

WITHHELD_FIELDS = frozenset(
    {
        "action",
        "contentDescription",
        "editId",
        "editors",
        "id",
        "isUnread",
        "style",
        "title",
        "type",
        "image.description",
        "image.loginRequired",
        "image.url",
    }
)

FIELDS = FieldList("letters", EXTRA_FIELDS, WITHHELD_FIELDS)
