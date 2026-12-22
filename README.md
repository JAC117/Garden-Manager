# Garden Manager

> [!IMPORTANT]
> **Moved:** This add-on has moved to [JAC117/ha-addons](https://github.com/JAC117/ha-addons) (`garden_manager/`). Add `https://github.com/JAC117/ha-addons` to Home Assistant to get updates.

A vegetable garden planner that runs inside Home Assistant. Draw your beds to scale, water them, and know what to plant, feed and pick. Everything stays on your own machine.

The planting calendar is for Perth, Western Australia. You can edit its 40 crops and add your own.

## What it does

- **Plans beds to scale.** Place crops on a 10 cm grid and see good and poor neighbours as you go.
- **Suggests crops.** Click an empty spot to see what fits there this month.
- **Watches crop rotation.** Get a warning when the same plant family would return to a spot too soon.
- **Runs your watering.** Turn on valves and switches for a set time, see which beds are dry, and log the irrigation that Home Assistant runs by itself.
- **Schedules feeding.** Keep dose rates, and work out how much to mix.
- **Reminds you.** Get a daily message with what there is to do, and a warning on the evening before a hot day.
- **Adds up your harvest.** See what you've picked from each crop, bed and season.

## Install

Garden Manager is a Home Assistant app (formerly called an add-on), so you need Home Assistant OS. You copy the `garden_manager` folder to Home Assistant, then install it from the app store there. Follow the [full steps](garden_manager/README.md#install), which also cover updating.

Before you connect a valve, read [how watering works](garden_manager/README.md#how-watering-works).

To try it without Home Assistant, [run it on a desktop](garden_manager/README.md#run-it-on-a-desktop) with made-up devices.

## In this repository

| Folder | What's in it |
| --- | --- |
| `garden_manager` | The app, its [guide](garden_manager/README.md) and its [changelog](garden_manager/CHANGELOG.md). This is the folder to copy. |
| `tests` | Automated tests, and [how to run them](garden_manager/README.md#run-it-on-a-desktop). |
