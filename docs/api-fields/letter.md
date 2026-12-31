# API fields: Letters

> The `extra` attribute is not in the integration yet. This list shows what it
> will hold.

## Top level

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `type` | string, such as `Letter` | no | – | Only letters are read |
| `editId` | string | no | – | Already the letter's id |
| `title` | string, such as `16 juni` | no | – | Already the letter's title and date |
| `isUnread` | boolean | no | – | Already the letter's unread flag |

## `image`

An object: the photo of the envelope.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `image.url` | string | no | – | Already behind the letter's image entity |
| `image.loginRequired` | boolean | no | – | No known use outside the carrier |

## `action`

An object: what the carrier's app opens.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `action.selectedScreenUrl` | string | no | – | A link into the app |
