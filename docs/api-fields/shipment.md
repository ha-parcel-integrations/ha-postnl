# API fields: Account parcels

> The `extra` attribute is not in the integration yet. This list shows what it
> will hold.

A parcel from your account is put together from two replies. The account list
says which parcels you have and holds only the fields the integration asks for.
Track & Trace holds the details of each parcel. For a delivered parcel Track &
Trace is only read when something from it is needed, such as the parcel history.

## The account list

### Top level

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `barcode` | `barcode` | string | no | `barcode` | Already in `barcode` |
| `key` | `key` | string | no | – | Personal: it holds your postcode |
| `title` | `name` | string | no | `sender` | Already in `sender` |
| `receiverTitle` | `receiver_title` | string | no | – | Personal |
| `sourceDisplayName` | `source_display_name` | string | no | `sender` | Personal: who shares the parcel with you |
| `sourceAccountId` | not in it | string | no | – | Personal: the account that shares the parcel with you |
| `detailsUrl` | `url` | string | no | `url` | Opens without signing in |
| `shipmentType` | `shipment_type` | string: `Parcel`, `LetterboxParcel` | `shipment_type` | – | Tells a letterbox parcel from a normal parcel |
| `deliveryAddressType` | `delivery_address_type` | string: `Recipient`, `ServicePoint`, `Rerouted` | `delivery_address_type` | `pickup` | Whether the parcel goes to an address or a pickup point, or was sent on to another place |
| `delivered` | `delivered` | boolean | no | `delivered`, `status` | Already in `delivered` |
| `deliveredTimeStamp` | `delivery_date` | string, a time without offset | no | `delivered_at` | Already in `delivered_at` |
| `deliveryWindowFrom` | `planned_from` | string, a time without offset | no | `planned_from` | Already in `planned_from` |
| `deliveryWindowTo` | `planned_to` | string, a time without offset | no | `planned_to` | Already in `planned_to` |
| `deliveryWindowType` | not in it | not confirmed | `delivery_window_type` | – | Kind of delivery window |
| `creationDateTime` | not in it | ISO 8601 string | `creation_date_time` | – | When the parcel was registered with the carrier |

## Track & Trace

Checked against one complete reply for a parcel on its way. Fields that were
empty there have no confirmed type yet.

### Top level

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `barcode` | `barcode` | string | no | `barcode` | Already in `barcode` |
| `deliveryAddress` | not in it | object, built like `recipient` | no | – | Personal: the address of the delivery |
| `isDelivered` | `delivered` | boolean | no | `delivered`, `status` | Already in `delivered` |
| `deliveryDate` | `delivery_date` | not confirmed | no | `delivered_at` | Already in `delivered_at` |
| `deliveryAddressType` | `delivery_address_type` | string, such as `Recipient` | `delivery_address_type` | `pickup` | Whether the parcel goes to an address or a pickup point, or was sent on to another place |
| `observations` | `observations` | list | no | – | A shorter copy of the full timeline |
| `lastObservation` | not in it | ISO 8601 string | no | – | The history already holds the times |
| `isReturnShipment` | not in it | boolean | `is_return_shipment` | – | The parcel is on its way back to the sender |
| `isDelayed` | not in it | boolean | `is_delayed` | – | The carrier marks the parcel as delayed |
| `isDeliveryDateChanged` | not in it | boolean | `is_delivery_date_changed` | – | The delivery moment has moved |
| `beforeFirstDeliveryAttempt` | not in it | boolean | `before_first_delivery_attempt` | – | The courier has not tried to deliver yet |
| `previouslyRerouted` | not in it | boolean | `previously_rerouted` | – | The delivery was changed before |
| `inReroutableState` | not in it | boolean | `in_reroutable_state` | – | You can still change the delivery |
| `hasProofOfDelivery` | not in it | boolean | `has_proof_of_delivery` | – | There is a proof of delivery |
| `isInternational` | not in it | boolean | `is_international` | – | The parcel crosses a border |
| `isPbaDelivery` | not in it | boolean | `is_pba_delivery` | – | The parcel goes to a parcel locker |
| `isPincodeAtDoorShipment` | not in it | boolean | `is_pincode_at_door_shipment` | – | The courier asks for a code at the door; the code itself is not here |
| `canBePickedUpWithPostNLId` | not in it | boolean | `can_be_picked_up_with_postnl_id` | – | You can collect the parcel with a PostNL ID |
| `isSustainableDelivery` | not in it | boolean | `is_sustainable_delivery` | – | The carrier marks the delivery as sustainable |
| `willBeReturnedAtRetail` | not in it | boolean | `will_be_returned_at_retail` | – | The parcel is handed in at a pickup point for its return |
| `returnPickupCancelled` | not in it | boolean | `return_pickup_cancelled` | – | The collection of the return was cancelled |
| `isShipmentAddressChanged` | not in it | boolean | `is_shipment_address_changed` | – | The delivery address was changed; the address itself is not here |
| `isAtRetailLocation` | not in it | boolean | no | – | The status and `pickup` already say this |
| `isPickedUpAtRetailLocation` | not in it | boolean | no | – | The status already says this |
| `isAbroadRetailLocation` | not in it | boolean | `is_abroad_retail_location` | – | The pickup point is abroad |
| `isPba` | not in it | boolean | no | – | The same as `isPbaDelivery` in every reply seen |
| `isDeliveredAtPba` | not in it | boolean | no | – | The status and `pickup` already say this |
| `isPickedUpAtPba` | not in it | boolean | no | – | The status already says this |
| `isInPreAnnouncedStatus` | not in it | boolean | no | – | The status already says this |
| `isSustainableOption` | not in it | boolean | no | – | Whether the page offers a greener choice |
| `uncertainRetailLocation` | not in it | boolean | no | – | Its meaning is not confirmed |
| `expectedReturnDate` | not in it | not confirmed | `expected_return_date` | – | When the parcel is expected to return |
| `customsFees` | not in it | not confirmed | no | – | No filled value seen yet |
| `networkPartnerName` | not in it | not confirmed | `network_partner_name` | – | Partner carrier handling the parcel |
| `networkPartnerCountry` | not in it | not confirmed | `network_partner_country` | – | Country of the partner carrier |
| `firstMile` | not in it | not confirmed | no | – | No filled value seen yet |
| `safePlaceFailure` | not in it | not confirmed | no | – | No filled value seen yet |
| `extraAtHome` | not in it | not confirmed | no | – | No filled value seen yet |
| `temporaryShipment` | not in it | not confirmed | no | – | No filled value seen yet |
| `alerts` | not in it | list, only seen empty | no | – | No filled value seen yet |
| `description` | not in it | string | `description` | – | The shipper's description of the parcel |
| `identification` | not in it | string | no | – | Tracking code plus postcode: opens the parcel without signing in |
| `partnerBarcode` | not in it | not confirmed | `partner_barcode` | – | Tracking code at a partner carrier |
| `deliveryShipmentIdentification` | not in it | not confirmed | no | – | No filled value seen yet; an identifier like `identification` |
| `linkToNetworkPartner` | not in it | not confirmed | no | – | Opens without signing in |
| `retailPickupBarcode` | not in it | string | no | – | The code you show at the pickup point |
| `pincodeStatus` | not in it | not confirmed | no | – | No filled value seen yet; belongs to the code for the door |
| `emailHash` | not in it | string | no | – | Personal: made from an e-mail address |
| `phoneHash` | not in it | string | no | – | Personal: made from a phone number |
| `accountId` | not in it | not confirmed | no | – | Personal |
| `isValidated` | not in it | not confirmed | no | – | Says whether your account is verified |
| `isMatched` | not in it | not confirmed | no | – | Says whether the parcel was matched to your account |
| `effectiveDate` | not in it | ISO 8601 string | no | – | When this reply was made or last changed; its meaning is not confirmed |
| `relatedCollos` | not in it | list, only seen empty | no | – | Codes of related parcels; only seen empty |
| `showRetailMap` | not in it | boolean | no | – | For the carrier's own page |
| `showOriginalDeliveryAddress` | not in it | boolean | no | – | For the carrier's own page |
| `showLastUpdateDate` | not in it | boolean | no | – | For the carrier's own page |
| `isPostNLIDForPilotZipCodes` | not in it | boolean | no | – | For the carrier's own page |
| `floatingChatBot` | not in it | not confirmed | no | – | For the carrier's own page |
| `shipmentAdvertisement` | not in it | not confirmed | no | – | For the carrier's own page |
| `thirdPartyAdvertisements` | not in it | not confirmed | no | – | For the carrier's own page |

### `sender`

An object: who sent the parcel.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `sender.international` | not in it | object, only seen empty | no | – | Personal: address details |

### `sender.names`

An object: the name of the sender.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `sender.names.companyName` | `sender_company` | string | no | `sender` | Already in `sender` |
| `sender.names.personName` | not in it | string | no | – | Personal |

### `sender.address`

An object: the address of the sender.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `sender.address.street` | not in it | string | no | – | Personal: the address of the sender |
| `sender.address.houseNumber` | not in it | string | no | – | Personal: the address of the sender |
| `sender.address.houseNumberSuffix` | not in it | not confirmed | no | – | Personal: the address of the sender |
| `sender.address.postalCode` | not in it | string | no | – | Personal: the address of the sender |
| `sender.address.town` | not in it | string | no | – | Personal: the address of the sender |
| `sender.address.country` | not in it | string, two letters | `origin_country` | – | The country the parcel comes from |

### `recipient`

An object: who the parcel is for.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `recipient.international` | not in it | object, only seen empty | no | – | Personal: address details, such as a door code |

### `recipient.names`

An object: the name of the recipient.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `recipient.names.companyName` | not in it | not confirmed | no | – | Personal |
| `recipient.names.personName` | `receiver` | string | no | `receiver` | Personal |

### `recipient.address`

An object: the address of the recipient.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `recipient.address.street` | not in it | string | no | – | Personal: your address |
| `recipient.address.houseNumber` | not in it | string | no | – | Personal: your address |
| `recipient.address.houseNumberSuffix` | not in it | not confirmed | no | – | Personal: your address |
| `recipient.address.postalCode` | not in it | string | no | – | Personal: your address |
| `recipient.address.town` | not in it | string | no | – | Personal: your address |
| `recipient.address.country` | not in it | string, two letters | `destination_country` | – | The country the parcel goes to |

### `analyticsInfo`

An object: details the carrier keeps for its own statistics, with the full
timeline.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `analyticsInfo.shipmentStage` | not in it | string, such as `ReturnToSender` | `shipment_stage` | – | The stage of the shipment |
| `analyticsInfo.inAdvancePeriod` | not in it | not confirmed | no | – | No filled value seen yet |
| `analyticsInfo.reroutableType` | not in it | not confirmed | no | – | No filled value seen yet |

### `statusPhase`

An object: the current status.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `statusPhase.message` | `status_message` | string, such as `Bezorger is onderweg` | no | `status`, `raw_status` | Already in `status` |
| `statusPhase.index` | not in it | integer | no | – | The status already shows the progress |
| `statusPhase.route` | not in it | not confirmed | no | – | No filled value seen yet |

### `eta`

An object: the expected delivery moment, used when there is no route yet.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `eta.type` | not in it | string, such as `Specific` or `Unknown` | no | – | The planned times already say whether there is a moment |
| `eta.start` | `planned_from` | ISO 8601 string | no | `planned_from` | Already in `planned_from` |
| `eta.end` | `planned_to` | ISO 8601 string | no | `planned_to` | Already in `planned_to` |
| `eta.minutesOverdue` | not in it | not confirmed | `minutes_overdue` | – | How many minutes the delivery is late |

### `routeInformation`

An object: the delivery route. Only there once the parcel is planned.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `routeInformation.plannedDeliveryTime` | `planned_date` | ISO 8601 string | no | `planned_from` | Already in `planned_from` |
| `routeInformation.expectedDeliveryTime` | `expected_datetime` | ISO 8601 string | `live_eta` | `planned_from` | The expected delivery moment while the courier is on the way |

### `routeInformation.plannedDeliveryTimeWindow`

An object: the planned window.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `routeInformation.plannedDeliveryTimeWindow.startDateTime` | `planned_from` | ISO 8601 string | `planned_delivery_time_window_start` | `planned_from` | The start of the window as first planned; `planned_from` follows the courier |
| `routeInformation.plannedDeliveryTimeWindow.endDateTime` | `planned_to` | ISO 8601 string | `planned_delivery_time_window_end` | `planned_to` | The end of the window as first planned; `planned_to` follows the courier |

### `routeInformation.expectedDeliveryTimeWindow`

An object: the window the carrier expects while the courier is on the way.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `routeInformation.expectedDeliveryTimeWindow.endDateTime` | `expected_to` | not confirmed | no | `planned_to` | Already in `planned_to` |

### `details`

An object: facts about the parcel.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `details.productCode` | not in it | string | no | – | An internal code without a known list |
| `details.isBelgianProduct` | not in it | boolean | no | – | Which product line of the carrier it is |
| `details.isInsured` | not in it | boolean | `is_insured` | – | The parcel is insured |
| `details.isRegistered` | not in it | boolean | `is_registered` | – | The parcel is sent as registered mail |
| `details.cashOnDelivery` | not in it | not confirmed | no | – | No filled value seen yet |
| `details.productOptionNotifications` | not in it | list, only seen empty | no | – | No filled value seen yet |
| `details.businessPartnerCode` | not in it | string | no | – | An internal code of the shipper |
| `details.businessPartnerNumber` | not in it | string | no | – | The customer number of the shipper |

### `details.dimensions`

An object: the size and weight.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `details.dimensions.weight` | `dimensions.weight` | number, grams | no | `weight` | Already in `weight` |
| `details.dimensions.depth` | `dimensions.depth` | number, millimetres | no | `dimensions` | Already in `dimensions` |
| `details.dimensions.width` | `dimensions.width` | number, millimetres | no | `dimensions` | Already in `dimensions` |
| `details.dimensions.height` | `dimensions.height` | number, millimetres | no | `dimensions` | Already in `dimensions` |

### `retailDeliveryLocation`

An object: the pickup point.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `retailDeliveryLocation.locationName` | `pickup_point` | not confirmed | no | `pickup_point` | Already in `pickup_point` |

### `analyticsInfo.allObservations`

A list of objects: every status so far.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `analyticsInfo.allObservations.observationDate` | `observations[].observationDate` | ISO 8601 string | no | `history`, `delivered_at` | Already in `history` |
| `analyticsInfo.allObservations.observationCode` | `observations[].observationCode` | string, such as `J05` | no | `history`, `status`, `pickup` | Already in `history` |
| `analyticsInfo.allObservations.description` | `observations[].description` | string | no | `history` | Already in `history` |

### `analyticsInfo.validationStatusInfo`

An object: only holds the flag below.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `analyticsInfo.validationStatusInfo.isValidated` | not in it | boolean | no | – | Says whether your account is verified |

### `analyticsInfo.features`

An object: features of the carrier's page.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `analyticsInfo.features.none` | not in it | string | no | – | For the carrier's own page |

### `analyticsInfo.productOptions`

A list of objects: the same options as `details.productOptions`.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `analyticsInfo.productOptions.optionCode` | not in it | string | no | – | An internal code without a known list |
| `analyticsInfo.productOptions.characteristicCode` | not in it | string | no | – | An internal code without a known list |

### `context`

An object: what kind of parcel this is.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `context.shipmentType` | `shipment_type` | string, such as `Parcel` | `shipment_type` | – | Tells a letterbox parcel from a normal parcel |
| `context.countryIsoNumber` | not in it | integer | no | – | A country number; the countries are already in `extra` |

### `details.deliveryPreferences`

An object: the delivery preferences in your account.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `details.deliveryPreferences.hasStandardDeliveryPlace` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasNotAtHomeDeliveryPlace` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasRetailDeliveryPlace` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.isTooBigForRetail` | not in it | boolean | `is_too_big_for_retail` | – | The parcel is too big for a pickup point |
| `details.deliveryPreferences.hasPbaDeliveryPlace` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasStandardHomeAddressDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasStandardRetailDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasStandardPbaDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasStandardParcelLockerAtHomeDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasStandardSafePlaceDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasNotAtHomeNeighborsDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasNotAtHomeRetailDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasNotAtHomeSafePlaceDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |
| `details.deliveryPreferences.hasNotAtHomePbaDeliveryPreference` | not in it | boolean | no | – | Personal: a preference in your account |

### `details.productOptions`

A list of objects: the options the shipper chose, as codes.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `details.productOptions.optionCode` | not in it | string | no | – | An internal code without a known list |
| `details.productOptions.characteristicCode` | not in it | string | no | – | An internal code without a known list |

### `extraInformation`

A list of objects: notes the carrier's page shows with the parcel.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `extraInformation.type` | not in it | string, such as `Return` | no | – | The kind of note; the return itself is already in `extra` |
| `extraInformation.title` | not in it | string, text in Dutch | no | – | A text of the carrier's page |
| `extraInformation.text` | not in it | string | no | – | A long text of the carrier's page that can name details of the parcel |
| `extraInformation.linkUrl` | not in it | not confirmed | no | – | No filled value seen yet |
| `extraInformation.linkText` | not in it | not confirmed | no | – | No filled value seen yet |

### `rerouteOptions`

An object: what you can still change about the delivery.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `rerouteOptions.otherTimeFrame` | not in it | not confirmed | no | – | No filled value seen yet |
| `rerouteOptions.otherTimeFrameAvailable` | not in it | boolean | `reroute_other_time_frame_available` | – | You can choose another delivery time |
| `rerouteOptions.postOfficeDelivery` | not in it | boolean | `reroute_post_office_delivery` | – | You can send it to a post office |
| `rerouteOptions.packstationDelivery` | not in it | boolean | `reroute_packstation_delivery` | – | You can send it to a packstation |
| `rerouteOptions.reroutingUnauthorized` | not in it | boolean | `rerouting_unauthorized` | – | You are not allowed to reroute it |
| `rerouteOptions.safePlaceDelivery` | not in it | boolean | `reroute_safe_place_delivery` | – | You can have it left in a safe place |
| `rerouteOptions.pbaDelivery` | not in it | boolean | `reroute_pba_delivery` | – | You can send it to a parcel locker |
| `rerouteOptions.postOfficeDeliveryIdinFlow` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.safePlaceDeliveryIdinFlow` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.pbaDeliveryIdinFlow` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.postOfficeDeliverySustainableOption` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.pbaSustainableOption` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.isOriginalRerouteOwner` | not in it | boolean | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |
| `rerouteOptions.unavailableReasons` | not in it | list of integers | no | – | Which choices the page offers; `in_reroutable_state` says whether you can change anything |

### `phaseBlock`

An object: a text block of the carrier's page.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `phaseBlock.phaseContent` | not in it | not confirmed | no | – | No filled value seen yet |
| `phaseBlock.phaseAction` | not in it | not confirmed | no | – | No filled value seen yet |
| `phaseBlock.relatedFaqs` | not in it | list, only seen empty | no | – | For the carrier's own page |

### `customerFeedbackInfo`

An object: the feedback form of the carrier's page.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `customerFeedbackInfo.showFeedbackOptions` | not in it | boolean | no | – | For the carrier's own page |
| `customerFeedbackInfo.feedbackGiven` | not in it | boolean | no | – | For the carrier's own page |

### `internationalStatus`

An object: the progress of a parcel that crosses a border.

| Field | In `raw` as | Type | In `extra` as | Used by the integration for | Why |
|---|---|---|---|---|---|
| `internationalStatus.phase` | not in it | string, such as `ReceivedByPostNl` | `international_status_phase` | – | How far an international parcel is |
| `internationalStatus.isForeignShipment` | not in it | boolean | no | – | Close to `isInternational`; the difference is not confirmed |
| `internationalStatus.delay` | not in it | not confirmed | no | – | No filled value seen yet |
