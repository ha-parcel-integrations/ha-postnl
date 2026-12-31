# PostNL Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-postnl.svg)](https://github.com/ha-parcel-integrations/ha-postnl/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-postnl/total.svg)](https://github.com/ha-parcel-integrations/ha-postnl/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT%20%2B%20Apache%202.0-yellow.svg)](NOTICE)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration that tracks your PostNL shipments and announced MyMail letters.

Based upon the original work by [@arjenbos](https://github.com/arjenbos/ha-postnl).

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Removal](#removal)
- [Sensors](#sensors)
- [Actions](#actions)
- [Parcel status reference](#parcel-status-reference)
- [Events](#events)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- Incoming and outgoing active-parcel count sensors
- Per-parcel sensor per active incoming shipment, with full status details as attributes
- Optional per-parcel status history timeline (opt-in; off by default)
- Configurable delivered-parcels sensor (last N days, or N most recent)
- Next delivery datetime sensor (device class `timestamp`)
- PostNL Punt sensor — parcels destined for a PostNL Point pickup location
- MyMail letters sensor plus a per-letter image entity holding the scanned photo
- Automatic lifecycle management — per-parcel sensors are created and removed as parcels move through delivery
- Re-authentication support — silently refreshes the PostNL token, prompts only when the refresh fails
- **Tracking codes without an account** — follow any PostNL code (Belgium or the Netherlands) by its postcode, added with `postnl.track_parcel` or the parcel card's "Add parcel"

## Requirements

- For the **Account** mode: a [PostNL](https://jouw.postnl.nl) account (the credentials you use on jouw.postnl.nl / the PostNL mobile app)
  - Both **Netherlands and Belgium** PostNL accounts are supported — they share the same backend, so your parcels come through either way. (MyMail letter scanning is a Netherlands-only feature and stays empty for Belgian mail.)
- For the **Tracking codes** mode: nothing but the postcode the parcels are delivered to

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

1. Open the Marketplace and search for **PostNL**
2. Install it
3. Restart Home Assistant if it asks you to

Or click the button below to open it directly in the Marketplace:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-postnl&category=integration)

### Manual

1. Copy the `postnl` folder into your `config/custom_components/` directory
2. Restart Home Assistant
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=postnl)

Or set it up by hand:

1. Go to **Settings → Devices & Services → Add Integration**
2. Search for **PostNL** and pick **Account** or **Tracking codes**

**Account**

1. Enter your PostNL **email address** and **password**
2. Choose how you want the **delivered parcels** sensor to filter (last N days, or N most recent)
3. Click **Submit**

**Tracking codes** (no account)

1. Enter the **postcode** the parcels are delivered to and its **country** (Belgium by default, or the Netherlands)
2. Click **Submit**. You get one entry — a hub — per postcode; add another for each postcode you receive parcels at
3. Add codes with the `postnl.track_parcel` action, the parcel card's "Add parcel", or **Configure → Tracked codes**. Each code is looked up on PostNL's public Track & Trace before it is stored, so a typo or a wrong postcode is refused straight away

A hub has the same incoming, delivered, pickup, next-delivery and per-parcel
sensors, calendar and events as an account (no outgoing parcels, no letters). It
stops polling once every code is delivered and starts again when you add one.
Delivered codes stay on the delivered sensor until the retention filter drops
them; remove them with `postnl.untrack_parcel` or **Configure → Tracked codes**.

### Setup parameters

| Field | Description |
|---|---|
| Email | The email address of your PostNL account. |
| Password | The password for that account. Stored in the HA config entry and refreshed automatically when the integration triggers a re-authentication. |

## Options

Click **Configure** on the integration card. The form is split into two
sections:

### Delivered parcels

| Option | Description |
|---|---|
| Filter by | `Days` keeps delivered parcels visible for the last N days. `Number of parcels` keeps only the N most recent regardless of age. |
| Amount | The N used by the filter above. |

### Parcel history

| Option | Description |
|---|---|
| Include status history | Adds a `history` attribute to each parcel — the ordered list of status updates (timestamp, canonical status, original PostNL text), capped to the most recent 20. **Off by default.** The attribute is kept out of the recorder database. |

## Dynamic polling

Polling isn't a setting here — instead of checking PostNL at the same rate
around the clock, the integration adjusts its own cadence to what your
parcels are actually doing:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM), so an overnight update is never missed.
- **Hot (every 15 minutes)** — while any tracked parcel is out for delivery
  today, starting an hour before its delivery window opens (or immediately if
  no window is known yet).
- **Normal (every 45 minutes)** — for everything else still on its way,
  including mail. This is also the cadence used the rest of the time, so a
  new shipment or letter that shows up in your account is still discovered
  without you having to do anything.
- A small, fixed per-install offset is added on top, so not every PostNL
  installation out there polls at exactly the same second.

Delivered parcels never affect the cadence — only what's still in transit
counts.

Installs that were still on a fixed interval move over automatically —
nothing to change. This is now the polling behaviour across the
parcel-integrations suite, where the cadence is no longer a setting anywhere.

## Removal

Standard HA removal applies: **Settings → Devices & Services →
PostNL → ⋮ → Delete**. This stops the polling and ends an account's login
at PostNL. If PostNL can't be reached at that moment, the log says so;
change your PostNL account password to end the login yourself.

## Sensors

The integration creates one device per PostNL account, named
**`PostNL account`**. With several accounts, rename the devices to tell them apart.
Their entity IDs start with `postnl_account`. Entities created before 5.1.3 keep their old entity IDs.

| Friendly name pattern | Description |
|---|---|
| `PostNL account Incoming parcels` | Number of active incoming parcels |
| `PostNL account Parcel <barcode>` | Canonical status of a single incoming shipment |
| `PostNL account Next delivery` | Earliest expected delivery datetime |
| `PostNL account En route to PostNL Point` | Active incoming parcels destined for a PostNL Point pickup location |
| `PostNL account Awaiting pickup` | Incoming parcels that are ready to collect at a PostNL Point |
| `PostNL account Delivered parcels` | Recently delivered incoming parcels (configurable window) |
| `PostNL account Outgoing parcels` | Number of active outgoing parcels |
| `PostNL account Outgoing delivered parcels` | Recently delivered outgoing parcels (same configurable window) |
| `PostNL account Letters` | Letters announced by PostNL's MyMail service over the last ~2 weeks; `unread` count and `letters` list on attributes |
| `PostNL account Letter <title>` (image entity) | Scanned photo of a single announced letter, fetched with your token and served through Home Assistant. Attributes mirror the sensor's letter dict: `id`, `title`, `date`, `unread`. Removed once PostNL drops the letter, also when that happened while Home Assistant was down |
| `PostNL account Deliveries` | Read-only calendar of expected deliveries, no extra API calls |

A **`PostNL account Deliveries`** calendar entity is also created, showing
expected delivery dates for active incoming parcels — read-only, no extra
API calls, letters are not included.

A **`PostNL account Refresh`** button entity forces an immediate poll,
without waiting for the next scheduled interval.

Every parcel exposed on a sensor attribute uses a carrier-agnostic shape:

| Key | Type | Meaning |
|---|---|---|
| `carrier` | string | `"PostNL"` |
| `barcode` | string | Parcel tracking number |
| `sender` | string \| null | Sender name (e.g. webshop) |
| `receiver` | string \| null | Recipient name |
| `contents` | string \| null | What is in the parcel, as set with `postnl.update_contents`; `null` until you set it; it titles the calendar event and shows on the next-delivery sensor |
| `status` | `ParcelStatus` | Canonical status — see the [status reference](#parcel-status-reference) |
| `raw_status` | string \| null | Original PostNL status description (a Dutch human-readable string) |
| `delivered` | bool | Whether the parcel has been delivered |
| `delivered_at` | ISO 8601 \| null | Delivery moment, if known |
| `planned_from` | ISO 8601 \| null | Expected delivery window start. Once PostNL puts the parcel on a route it publishes a far narrower expected time inside that window (e.g. `20:20` within `19:45`–`21:45`); that value is used here when PostNL has one, so dashboards, the calendar and **Next delivery** show the sharper moment. The start of the window as first planned is available as `extra.planned_delivery_time_window_start`. |
| `planned_to` | ISO 8601 \| null | Expected delivery window end; a single delivery time runs to the end of that day. Both planned values are empty once the parcel is at a PostNL Point, returning or delivered |
| `pickup` | bool | Destined for a PostNL Point rather than a home address; stays true after collection |
| `pickup_point` | string \| null | PostNL Point or locker name when `pickup` is true and PostNL names it |
| `url` | string \| null | Deep link to the parcel's tracking page on jouw.postnl.nl |
| `weight` | float \| null | Parcel weight in kilograms. May be `null` for delivered parcels or when PostNL has not yet attached the data. |
| `dimensions` | dict \| null | Parcel dimensions in centimeters: `{length, width, height, text}` where `text` is a pre-formatted `"L x W x H cm"` string. Same coverage as `weight`. |
| `history` | list \| null | Ordered status timeline (oldest → newest), each entry `{timestamp, status, raw_status}`, capped to the most recent 20. `null` unless the **Parcel history** option is enabled — see [Options](#options). |
| `raw` | dict | The original PostNL payload. Will be removed in a later major version |
| `extra` | dict | Other useful fields from PostNL, such as the live expected time or whether the parcel is delayed; `{}` when there are none. [API fields](docs/api-fields.md) lists every field and what we do with it. Kept out of the recorder database |

`raw` will be removed in a later major version, so move your dashboards and
automations to `extra` ([announcement](https://github.com/orgs/ha-parcel-integrations/discussions/83)).
Home Assistant shows a message under **Settings → System → Repairs** when an
automation or script seems to read `raw`. It does not check dashboards, template
sensors and custom cards.

Each announced letter is exposed as an `image` entity so the scan
loads directly in dashboards and notifications. See
[`examples/automations/notify_when_letter_arrives.yaml`](examples/automations/notify_when_letter_arrives.yaml)
for a ready-to-paste notification.

## Actions

| Action | Description |
|---|---|
| `postnl.track_parcel` | Start following a code on a tracking hub (`tracking_code`, optional `postal_code` / `country` to pick the hub, optional `contents`). The code is checked with PostNL first; a `postal_code` that is not a BE/NL postcode at all (the parcel card sends an account carrier's e-mail slug there) is ignored. Only exists while a tracking hub is set up |
| `postnl.untrack_parcel` | Stop following a code and forget its contents (`tracking_code`, optional `postal_code`; like `track_parcel`, a `postal_code` that is not a BE/NL postcode is ignored) |
| `postnl.update_contents` | Set, replace or clear (empty text) what is in a parcel for a barcode — an account's parcel or a tracked code; with several entries it goes to the one that lists the barcode, or the one chosen in `config_entry_id` |

## Parcel status reference

`status` on every parcel is one of the canonical `ParcelStatus` values
below. Use these in your automations rather than PostNL's raw Dutch
description — the raw value stays available on `raw_status` for power
users.

| `status` | Meaning | PostNL signal that maps here |
|---|---|---|
| `registered` | PostNL knows about the label but the parcel is not yet in transit | `statusPhase.message` containing "aangemeld" or "verwacht" |
| `in_transit` | Picked up; somewhere in PostNL's network | `statusPhase.message` containing "onderweg", "ontvangen" or "gesorteerd" |
| `out_for_delivery` | On the delivery vehicle today | `statusPhase.message` containing "wordt vandaag bezorgd", "onderweg naar het bezorgadres" or "onderweg naar de bezorger" |
| `at_pickup_point` | Arrived at the chosen PostNL Point, ready to be collected | `statusPhase.message` containing "ligt klaar bij postnl punt" or similar |
| `delivered` | Handed over (mailbox, recipient, neighbour, picked up) | `shipment.delivered == true`, or a delivered Track & Trace event when PostNL hasn't flagged the shipment yet; fallback `statusPhase.message` containing "bezorgd" |
| `returning` | Failed delivery, on the way back to the sender | `statusPhase.message` containing "retour" or "teruggestuurd" |
| `unknown` | Raw description we have not mapped yet | anything else — logged once at warning level with a ready-to-paste issue link so it can be added to the map |

Because PostNL's `statusPhase.message` is a human-readable Dutch string
(not a stable API enum), the mapping uses ordered substring matching
— so minor wording variants still resolve correctly. If you see an
`unknown` for a status the integration ought to recognise, open an
issue with the raw value (visible in the integration debug logs and on
the parcel sensor under `raw_status`).

## Events

The coordinator fires events on the HA event bus when something
interesting happens to a parcel, so automations can react without
polling per-parcel sensors.

| Event | When | Payload |
|---|---|---|
| `postnl_parcel_registered` | A new barcode appears in the active list | The full parcel dict (see the table above) |
| `postnl_parcel_status_changed` | A known barcode's `status` value changes, except the final hop to delivered | Same payload plus `old_status` and `new_status` |
| `postnl_parcel_delivered` | An incoming parcel is delivered | The full parcel dict |
| `postnl_parcel_delivery_time_changed` | A known barcode's expected delivery time changes to a new value | Same payload plus `old_planned_from`, `new_planned_from`, `old_planned_to`, `new_planned_to` |
| `postnl_outgoing_parcel_status_changed` | A known **outgoing** parcel (something you sent, or a return) changes status, except the final hop to delivered | Same payload plus `old_status` and `new_status` |
| `postnl_outgoing_parcel_delivered` | An outgoing parcel reaches the recipient | The full parcel dict |
| `postnl_letter_announced` | A new letter appears in the MyMail feed | The letter dict (`id`, `title`, `date`, `unread`, `image_url`) plus `carrier: "PostNL"` |

Every payload also carries a `device_id` identifying the PostNL account
the parcel or letter belongs to, so automations can tell two accounts apart.

Events do not fire for parcels or letters that were already in your account when HA first started. For a tracked code, they start once PostNL has answered for it, so a code whose lookup failed while HA started does not report an old delivery as new.

If you build automations in the UI, these same events are also available
as no-code **device triggers** (**Settings → Automations → Create → Add
trigger → Device**), scoped to the selected account's device. The raw
events above are there for templates and YAML automations.

See [`examples/automations/`](examples/automations/) for ready-to-paste
event-driven automations, or the
[parcel aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator)
for a carrier-agnostic re-emit layer that fires
`parcel_aggregator_parcel_*` events covering every installed carrier
in one go.

## Examples

Ready-to-paste automations and dashboard cards live in [`examples/`](examples/).

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

To capture verbose information about the PostNL API responses (useful
when reporting a bug or helping map a new status value), enable debug
logging for the integration:

1. Add this to your `configuration.yaml`:
   ```yaml
   logger:
     default: warning
     logs:
       custom_components.postnl: debug
   ```
2. Restart Home Assistant.
3. Wait for the next poll cycle (or reload the integration from **Settings → Devices & Services → PostNL → ⋮ → Reload**).
4. Open **Settings → System → Logs**, filter for `postnl`, and copy the relevant log lines (including the `Shipments fetched: ...` summary and any `Track and Trace response: ...` payload) into your bug report or message to the maintainer.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| `invalid_auth` error during setup | Wrong email or password |
| `cannot_connect` error during setup | PostNL API is unreachable; check your network |
| Re-authentication prompt appears | PostNL session expired and could not be refreshed silently; log in again |
| Sensors disappear after delivery | Expected — delivered parcels move to the delivered sensor (visible window controlled by the options filter) |
| Sensors not updating | Check **Settings → System → Logs** for `postnl` entries |

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by PostNL, Home Assistant, or any other third party referenced in this project. Please don't contact PostNL for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to PostNL's terms. Data is sent only to PostNL's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

## Contributing

Pull requests and issues are welcome. Please open an issue before submitting a large change.

## License

Original code is [MIT](LICENSE). Files derived from [@arjenbos/ha-postnl](https://github.com/arjenbos/ha-postnl) remain under the [Apache License 2.0](LICENSE-APACHE); [NOTICE](NOTICE) lists them.
