# API fields: Letters

## Top level

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `type` | string, such as `Letter` | no | – | Only letters are read |
| `editId` | string | no | – | Already the letter's id |
| `title` | string, such as `16 juni` | no | – | Already the letter's title and date |
| `isUnread` | boolean | no | – | Already the letter's unread flag |
| `action` | object | no | – | What the carrier's app opens, with a link into the app |
| `id` | not confirmed | no | – | The carrier's own id of the item |
| `contentDescription` | not confirmed | no | – | Text for screen readers in the carrier's app |
| `editors` | not confirmed | no | – | Only for the carrier's app, as far as we know |
| `style` | not confirmed | no | – | How the carrier's app shows it |

## `image`

An object: the photo of the envelope.

| Field | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|
| `image.url` | string | no | – | Already behind the letter's image entity |
| `image.loginRequired` | boolean | no | – | No known use outside the carrier |
| `image.description` | not confirmed | no | – | Text for screen readers in the carrier's app |
