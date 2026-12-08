"""The device every entity of this integration belongs to.

One place, because sensors, the button and the calendar must all land on the
*same* device entry. It used to be defined three times — once per platform —
with the button and calendar docstrings noting that they mirrored the sensor's
copy, which is exactly the kind of duplication that drifts.
"""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN

ATTRIBUTION = "Data provided by PostNL"


def build_device_info(userinfo: dict[str, Any]) -> DeviceInfo:
    """Return DeviceInfo shared by all sensors for this account or tracking hub.

    A tracking hub's ``userinfo`` is built by ``hub_userinfo`` and carries its
    own ``device_name`` (the postcode) instead of an e-mail address.
    """
    email = userinfo.get("email") or ""
    name = userinfo.get("device_name") or (f"PostNL ({email})" if email else "PostNL")
    site = "jouw.postnl.be" if userinfo.get("country") == "BE" else "jouw.postnl.nl"
    return DeviceInfo(
        identifiers={(DOMAIN, userinfo.get("account_id", ""))},
        name=name,
        manufacturer="PostNL",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=f"https://{site}",
    )
