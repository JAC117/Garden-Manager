# Garden Manager

A Home Assistant app (formerly called an add-on) for planning and running a vegetable garden. It opens in the Home Assistant sidebar and stores everything on your own machine.

- **Dashboard:** feeds that are due, zones that are watering, crops nearly ready to pick, what to plant this month, and one activity log.
- **Beds:** a to-scale plan of each bed on a 10 cm grid. Click to place a plant or drag to plant a row. Good and poor neighbours are marked as you go.
- **Watering:** link beds to `switch`, `valve` or `script` entities, water for a set time, log hand watering, and show when a rain sensor says to skip.
- **Feeding:** repeating schedules with dose rates, a dilution calculator and phone reminders.
- **Planner:** sowing, transplanting and harvest months for 40 crops in Perth, Western Australia. Edit them or add your own.

## Install

You need Home Assistant OS, because only it can run apps.

1. Install the **Samba share** or **Terminal & SSH** app so you can copy files to Home Assistant.
2. Copy the whole `garden_manager` folder into the local apps folder:
   - Samba: the `local_apps` share. Older versions call it `addons`.
   - SSH: `/addons/garden_manager`. If there is no `/addons` folder, look for `/local_apps`.
3. In Home Assistant, go to **Settings > Apps**, open the app store, and choose **Check for updates** from the menu. On versions before 2026.2 this is **Settings > Add-ons**.
4. Open **Garden Manager** under **Local apps** and select **Install**. The first build takes a few minutes.
5. Select **Start**, then turn on **Show in sidebar**.

To update, copy the new folder over the old one, check for updates again and select **Update**. Your garden is kept. [CHANGELOG.md](CHANGELOG.md) lists what changed. If you edit the files yourself, raise `version` in `config.yaml` so that Home Assistant sees an update.

## Options

Set these in the app's **Configuration** tab, then restart it.

| Option | Default | What it does |
| --- | --- | --- |
| `climate_zone` | `au_wa_perth` | Which crop calendar to load. Perth is the only one supplied. |
| `notification_service` | empty | Where reminders go, for example `notify.mobile_app_phone`. |
| `default_unit` | `metric` | `metric` or `imperial`. Changes display and entry only. The grid stays at 10 cm. |

Reminders are sent when you press **Send what's due now** on the Feeding page. They are not sent on a timer.

## How watering works

- **Water now** on a switch or valve always has a time limit, up to 180 minutes. The end time is saved before the water is turned on, so Garden Manager still turns it off after a crash or restart.
- A run only counts as finished once the device reports that it's off. Until then Garden Manager keeps trying: every 5 seconds for the first minute, then once a minute. If the device is offline or doesn't confirm, the Watering page says so. A device that never reports its state is told to turn off for two minutes, and the log notes that it didn't confirm.
- Stopping, updating or backing up the app turns off any water it turned on. If a device can't be reached at that moment, Garden Manager tries again when it next starts.
- A script runs for as long as it was written to, and turns its own water off. There is no **Turn off** button for scripts, because stopping one halfway could leave its tap open.
- **Nothing can turn off a device that is offline, or while the whole machine is off.** For real protection against flooding, also set a maximum run time on the valve or controller itself.
- Link the device's own entity where you can. A template or group that still says "off" while the device behind it is offline hides the problem from Garden Manager.
- The rain sensor is for information. It doesn't stop your own automations.
- Irrigation that Home Assistant runs by itself is copied into the activity log every 5 minutes. The first sync goes back 7 days.

## Data and access

- The database is `/data/garden.db`. Home Assistant backups include it, and the app stops for a few seconds while one is made.
- The page can only be reached through Home Assistant, which handles sign-in. By default only administrators see it in the sidebar.
- No outside services are used. The page loads no fonts, scripts or styles from the internet.

## About the crop data

The months in `app/crops_au_wa.json` were compiled from published Perth planting calendars, which don't always agree, and from general growing guides. Treat them as a starting point and adjust them to your garden. Companion planting is mostly tradition rather than settled science.

`days_to_maturity` counts from sowing seed. For seedlings, Garden Manager takes off the crop's usual seedling age when it estimates a harvest.

## Run it on a desktop

You need Python 3.12 or newer.

```bash
cd garden_manager
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8099
```

Open <http://127.0.0.1:8099>. Without a `SUPERVISOR_TOKEN` it runs in demo mode with made-up devices and saves to `./garden.db`. API documentation is at `/api/docs`.

| Variable | Purpose |
| --- | --- |
| `GARDEN_DB_PATH` | Use a different database file. |
| `GARDEN_OPTIONS_PATH` | Read options from a different JSON file. |
| `SUPERVISOR_TOKEN` and `HA_API_URL` | Connect to a real Home Assistant with a long-lived access token, for example `HA_API_URL=http://homeassistant.local:8123/api`. |

To run the tests, from the repository root:

```bash
pip install -r garden_manager/requirements.txt pytest
pytest tests
```
