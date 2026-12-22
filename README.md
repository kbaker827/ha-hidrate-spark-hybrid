<p align="center">
  <img src="https://raw.githubusercontent.com/kbaker827/ha-hidrate-spark-hybrid/main/custom_components/hidrate_hybrid/brand/icon@2x.png" alt="HidrateSpark Hybrid icon: a water bottle with a droplet" width="128">
</p>

# HidrateSpark Hybrid for Home Assistant

[![Buy Me a Coffee](https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png)](https://buymeacoffee.com/goofoo)

Track your HidrateSpark smart water bottle in Home Assistant, using **any of three
ways** to connect:

| Mode | How it works | Needs |
|---|---|---|
| **Bluetooth** | Home Assistant reads sips straight from the bottle. Local, no account. | A Bluetooth adapter or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) near the bottle |
| **Cloud** | Reads your sips from your HidrateSpark account. | Your HidrateSpark email + password. Sips show up after the phone app syncs them. |
| **Hybrid** (both) | Bluetooth for fast local data, plus the cloud for sips your phone synced and your app goal. Sips HA reads are uploaded so the app stays complete. | Both of the above |

> **Unofficial.** Not made by or affiliated with Hidrate. The cloud API is not public and
> can change without notice. If it breaks, Bluetooth keeps working.

## Why hybrid matters

Reading a sip over Bluetooth **removes it from the bottle**. So if HA reads it, the phone
app never sees it. Hybrid mode fixes that by uploading those sips to your HidrateSpark
account (you can turn this off in the options).

## Install (HACS)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/kbaker827/ha-hidrate-spark-hybrid`, category **Integration**.
2. Download **HidrateSpark Hybrid**, then restart Home Assistant.
3. **Settings → Devices & services**. Your bottle is usually discovered on its own. If not: **Add integration → HidrateSpark Hybrid**.

Tip: close the HidrateSpark phone app (or turn off its Bluetooth) during setup. The bottle accepts one connection at a time.

## What you get

| Entity | Bluetooth | Cloud | Notes |
|---|:-:|:-:|---|
| Water today | ✅ | ✅ | mL, resets at local midnight. HA keeps long-term history of it for charts. |
| Water yesterday, 7-day average | ✅ | ✅ | |
| Goal progress / Daily goal | ✅ | ✅ | Goal comes from the cloud when it can be read, otherwise from **Local daily goal** |
| Left to drink today | ✅ | ✅ | Goal minus today's total, never below 0 |
| Goal streak | ✅ | ✅ | Days in a row you hit your goal (best streak as an attribute) |
| Behind pace | ✅ | ✅ | On when you're behind an even pace from wake time to bedtime |
| Sips today, Last sip, Last sip time | ✅ | ✅ | |
| Water left in bottle | ✅ | | From the live weight sensor or the last sip |
| Battery, Charging, Needs calibration | ✅ | | |
| Sync now | ✅ | ✅ | |
| Find bottle, Glow colour | ✅ | | Some bottles won't glow until a colour is set |
| Glow on every sip | ✅ | | Switch |
| Calibrate empty / full | ✅ | | Disabled by default. Press with the bottle empty, then full. |
| Sips waiting to upload, Retry failed uploads | | ✅ | When uploads are on |

### Glow reminders

Options → **Glow reminders**. The bottle glows at each reminder time if you're behind
on your goal (up to 12 a day, from wake time to bedtime), and can strobe when you hit
the goal. Reminder times live on the bottle, so they work even when Home Assistant
can't reach it. Turning reminders off clears them from the bottle.
Reminders write today's total and goal to the bottle, so they only start once the goal
was read from the cloud or you set **Local daily goal**.

### Log a drink

Action **HidrateSpark Hybrid: Log a drink** (`hidrate_hybrid.log_drink`) adds a drink
that didn't come from the bottle. It's uploaded to your HidrateSpark account if uploads are on.
Leave out `time` for now, or give a time up to 7 days back.

```yaml
action: hidrate_hybrid.log_drink
data:
  amount_ml: 250
```

### Automations

Every new drink fires a `hidrate_hybrid_sip` event (and shows in the logbook) with
`amount_ml`, `time`, `source` (`bottle`, `cloud` or `manual`), `today_ml` and `device_id`.

```yaml
# Nudge me at 3pm if I'm behind
triggers:
  - trigger: time
    at: "15:00:00"
conditions:
  - condition: state
    entity_id: binary_sensor.hidratespark_h2o1a2b3_behind_pace
    state: "on"
actions:
  - action: notify.mobile_app_my_phone
    data:
      message: >
        You're {{ state_attr('binary_sensor.hidratespark_h2o1a2b3_behind_pace', 'behind_by_ml') | int }} mL behind. Drink up!
```

```yaml
# Celebrate each sip
triggers:
  - trigger: event
    event_type: hidrate_hybrid_sip
actions:
  - action: light.turn_on
    target: { entity_id: light.desk }
    data: { color_name: aqua, flash: short }
```

### Example automations

Ready-to-import files are in [`examples/automations`](examples/automations). Each one
says at the top which entity IDs and actions to change for your setup. To use one,
create a new automation, open ⋮ → **Edit in YAML**, and paste it in.

**Goal reached** ([`goal_reached_notification.yaml`](examples/automations/goal_reached_notification.yaml)):
sends a notification the first time today's total reaches your goal. *Goal progress*
resets at midnight, so it fires at most once a day.

```yaml
alias: "HidrateSpark: goal reached"
description: "Send a notification the first time today's water goal is reached."
mode: single
triggers:
  - trigger: numeric_state
    entity_id: sensor.hidratespark_h2o1a2b3_goal_progress
    above: 99.9
actions:
  - action: notify.mobile_app_my_phone
    data:
      title: "Water goal reached 💧"
      message: >
        You've had {{ states('sensor.hidratespark_h2o1a2b3_water_today') | int }} mL today.
        Nice work!
```

**Log a glass with an NFC tag** ([`log_glass_with_nfc_tag.yaml`](examples/automations/log_glass_with_nfc_tag.yaml)):
scan a tag by the tap or the coffee machine with the Home Assistant app to log a glass
that didn't come from the bottle.

```yaml
alias: "HidrateSpark: log a glass with an NFC tag"
description: "Scan an NFC tag to log a 250 mL glass of water."
mode: queued
triggers:
  - trigger: tag
    tag_id: kitchen-water-glass
actions:
  - action: hidrate_hybrid.log_drink
    data:
      amount_ml: 250
      # config_entry_id: 0123456789abcdef0123456789abcdef
```

### Staying in step with the phone app

* Sips you delete in the HidrateSpark app disappear here too (for the last two days).
* Turning uploads on later also uploads the last 30 days of sips read here.

## Options

* **Bottle size** – used to turn the bottle's sensor readings into mL. 621 mL = 21 oz PRO/Steel, 946 mL = 32 oz.
* **Bluetooth / cloud sync interval** – default 15 minutes. The bottle is also synced soon after it comes back into range.
* **Send today's total and goal to the bottle** – off by default. Keeps the bottle's own progress glow in step with Home Assistant, but overwrites what the bottle holds (it can't be read back first). The goal is only sent once it was read from the cloud or you set **Local daily goal**; the 2000 mL placeholder is never sent.
* **Upload to the cloud** – sips read over Bluetooth and drinks you log in Home Assistant.
* **Your day** – wake time and bedtime, for *Behind pace* and reminder times.
* **Glow reminders** – see above.

### Adding, changing or removing the HidrateSpark account

**Settings → Devices & services → HidrateSpark Hybrid → ⋮ → Reconfigure**:

* **Bluetooth only** – add your HidrateSpark account to switch to hybrid mode.
* **Hybrid** – sign in again, or stop using the cloud and go back to Bluetooth only. Sips already read are kept.
* **Cloud only** – sign in again.

The entry stays tied to one HidrateSpark account. To use a different one, add it as a new entry.

If the cloud rejects your password in hybrid mode, Home Assistant asks you to sign in
again, and the bottle keeps syncing over Bluetooth until you do.

## Supported bottles

Decided by the firmware version (shown on the device page):

| Firmware | Status |
|---|---|
| 50–59 (Steel), 80–99 (PRO/Nordic) | Confirmed working by the community projects this is based on |
| 8–19, 30–79 | Should work, less tested |
| 100–110 (Telink) | Attempted; raw data is kept in diagnostics so readings can be fixed later |
| below 8, 20–29 | Not supported (reading would risk losing sips) |

## Troubleshooting

* **Bottle not found** – take a sip to wake it, close the phone app, move a proxy closer.
* **Wrong amounts** – check the bottle size option, then run *Calibrate empty* and *Calibrate full*.
* **Anything else** – device page → ⋮ → **Download diagnostics** and open an issue. Account details, address and serial are redacted.

## How it was built

Protocol facts were cross-checked across four community projects and re-implemented.
See [docs/PROTOCOL.md](docs/PROTOCOL.md) for sources, where they disagree, and what this
integration does about it. Thanks to tech2urdoor, Loryan Strant, bditter and HungryBug.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

Tests use a fake bottle (`tests/fake_bottle.py`) and a mocked cloud, so no hardware is needed.
