# How the bottle and the cloud are spoken to

The byte-level truth is `custom_components/hidrate_hybrid/protocol.py` (Bluetooth)
and `cloud.py` (cloud). Both are covered by tests that need no bottle and no account.

## Where the facts come from

No code was copied. The protocol facts were cross-checked between independent
community write-ups and re-implemented:

| Source | License | Used for |
|---|---|---|
| [tech2urdoor/ha-hidrate-spark](https://github.com/tech2urdoor/ha-hidrate-spark) `docs/protocol.md` | MIT | sip frame, commands, firmware families, colours |
| [loryanstrant/HA-HidrateSpark-Bluetooth-Proxy](https://github.com/loryanstrant/HA-HidrateSpark-Bluetooth-Proxy) `docs/PROTOCOL.md` | MIT | same facts independently, the weight characteristic, the modern `USER_DATA` path, never-write list |
| [bditter/HA-Hidratespark](https://github.com/bditter/HA-Hidratespark) | MIT | following the bottle by name when its address changes |
| [HungryBug/Hidratespark_Cloud_Sync](https://github.com/HungryBug/Hidratespark_Cloud_Sync) | none stated | cloud endpoint and the `Day`/`Sip` row shape (facts only, no code) |

## Where the sources disagree, and what this integration does

| Topic | Disagreement | Choice here |
|---|---|---|
| Sip frame layout | The older MQTT bridge notes read bytes 2-9 as big-endian volume/epoch. Both newer write-ups showed that was wrong. | The 16-byte little-endian layout with EMPTY/FULL marks. |
| Telink (fw 100-110) | tech2urdoor refuses; loryanstrant attempts with `0x55` + `0x33`. | Attempt, but keep every raw frame (diagnostics) so a wrong decode can be redone. |
| Which characteristic streams sips | tech2urdoor uses `016e11b1` only; loryanstrant prefers `bf2d1ba1` when the bottle also exposes `COMMANDS`/`SCHEDULE`. | loryanstrant's rule, falling back to `016e11b1`. |
| Re-asking for history | Re-sending `0x57` after every record can replay records. | Only re-ask when the bottle goes quiet with records still pending; stop after the same record is seen 3 times. |
| Weight scale | Differs by firmware. | Use the EMPTY/FULL marks from the latest sip frame and ignore readings >10% outside them. |

## Rules that protect your data

* A sip is saved to disk **before** the bottle is acknowledged (older bottles forget a record once acknowledged).
* `CAPACITY`, `RUNNING_TOTAL` and both firmware-update characteristics are refused by the client before any connection check.
* An upload is marked "attempted" before it is sent. If the outcome is unknown, the cloud is searched by `clientSipId` before anything is re-sent.

## Cloud

Parse Server at `https://www.hidrateapp.com/parse`, logged in with the app's own
user account (email + password). Reads: `Sip` rows since yesterday, today's `Day`
row and `/users/me`. Writes (only with *Upload sips* on): a `Day` row if today has
none, a `Sip` row, then `functions/calculatedaytotal`.

The cloud's field names for the daily goal aren't documented. The integration tries
a few likely names and lists the keys it actually saw in **Download diagnostics**
(`cloud_day_keys`, `cloud_user_keys`). Until one matches, the *Local daily goal*
number is used.
