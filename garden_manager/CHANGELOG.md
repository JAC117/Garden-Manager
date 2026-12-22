# Changelog

## 1.0.1

Watering

- A device that is offline when its time is up is now turned off when it comes back. Before, the run was logged as finished and the water stayed on. The same goes for devices and states that aren't ready yet just after Home Assistant restarts.
- If the connection drops just as watering starts, Garden Manager checks whether the water came on and turns it off again.
- Scripts no longer have a **Turn off** button. It stopped the script before it could close its tap.
- **Turn off** stays available while a running device is offline or slow to report, and the page says what is wrong.
- Slow valves are no longer shut early.
- Rain gauges that report inches or centimetres are compared correctly with a limit in mm.

Log and dates

- Run times stay right after a crash or a lost connection, and a device that drops out halfway no longer gives two entries.
- New plants get today's date even if the page has been open for days.
- Plants dated ahead appear in the log on their own day, and changing a planting date moves its log entry.
- Trouble reading one zone's history no longer holds up the others.

Pages

- An open page no longer breaks when something is added, changed or deleted on another phone or computer, and it says when it has lost its connection.
- Dose rates such as 0.25 mL are no longer rounded.
- Moving a plant with the arrow keys always saves the last spot, and a plant put back where it was no longer stays faded.
- The device list shows every device, not just the linked one, and **Save** works at the first click while it is open.
- A crop of your own can be deleted once none of it is growing. Its history stays.
- Switching a bed to feet no longer changes its size.
- The dashboard follows the date, and says when a card has more to show.

App

- Stopping the app is no longer reported as an error.

## 1.0.0

First version.
