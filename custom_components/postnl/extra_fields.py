"""Which PostNL account list fields are published under ``extra``, and which are not.

``extra`` holds what the parcel contract has no field for. It ends up in sensor
attributes and in events, which Home Assistant stores, so a field only reaches
it from ``EXTRA_FIELDS``. Every other known field is in ``WITHHELD_FIELDS``; one
in neither is left out and logged once, so it gets a deliberate place.
``docs/api-fields/shipment.md`` explains the choice per field and a test keeps it in
step with this module.
"""

from __future__ import annotations

from .extra_common import FieldList

# Response path -> name in ``extra``. A field other carriers have too gets the
# name they share; one only this carrier has keeps its own, in snake_case.
EXTRA_FIELDS = {
    "shipmentType": "shipment_type",
    "deliveryAddressType": "delivery_address_type",
    "deliveryWindowType": "delivery_window_type",
    "creationDateTime": "creation_date_time",
}

WITHHELD_FIELDS = frozenset(
    {
        "barcode",
        "delivered",
        "deliveredTimeStamp",
        "deliveryWindowFrom",
        "deliveryWindowTo",
        "detailsUrl",
        "key",
        "receiverTitle",
        "sourceAccountId",
        "sourceDisplayName",
        "title",
    }
)

FIELDS = FieldList("account list", EXTRA_FIELDS, WITHHELD_FIELDS)
