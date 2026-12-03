# HidrateSpark Hybrid for Home Assistant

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
| Water today | ✅ | ✅ | mL, resets at local midnight |
| Goal progress / Daily goal | ✅ | ✅ | Goal comes from the cloud when it can be read, otherwise from **Local daily goal** |
| Sips today, Last sip, Last sip time | ✅ | ✅ | |
| Water left in bottle | ✅ | | From the live weight sensor or the last sip |
| Battery, Charging, Needs calibration | ✅ | | |
| Sync now | ✅ | ✅ | |
| Find bottle, Glow colour | ✅ | | Some bottles won't glow until a colour is set |
| Calibrate empty / full | ✅ | | Disabled by default. Press with the bottle empty, then full. |
| Sips waiting to upload | hybrid | | |

## Options

* **Bottle size** – used to turn the bottle's sensor readings into mL. 621 mL = 21 oz PRO/Steel, 946 mL = 32 oz.
* **Bluetooth / cloud sync interval** – default 15 minutes. The bottle is also synced soon after it comes back into range.
* **Send today's total and goal to the bottle** – keeps the bottle's own glow reminders right.
* **Upload sips to the cloud** (hybrid only).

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
pip install -r requirements_test.txt aiousbwatcher pyserial
pytest
```

Tests use a fake bottle (`tests/fake_bottle.py`) and a mocked cloud, so no hardware is needed.
