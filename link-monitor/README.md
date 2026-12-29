# RF link monitor

Lists the RC and telemetry links on the air, warns when a new one appears, and tells which team it belongs to
if the team has registered its radio's ID. It shows them on a web page on your own computer.

It only receives. It never transmits, and never reads what a link carries.

**Everything so far has been tested on simulated signals. No real receiver has been tried yet.**

## Start it

You need [uv](https://docs.astral.sh/uv/), which fetches Python and everything else by itself.

**Ubuntu and Raspberry Pi OS (64-bit)**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Windows**, in PowerShell

```powershell
winget install --id=astral-sh.uv -e
```

Open a new terminal afterwards. Then, on any of them, get this folder and try the monitor with simulated signals:

```bash
git clone -b dronetech https://github.com/Drone-TechUK/openwebrx-dronetech.git
```

```bash
cd openwebrx-dronetech/link-monitor
```

```bash
uv run linkmonitor --simulate
```

The page opens in your browser, at <http://localhost:8433>. Press Ctrl+C in the terminal to stop.

## Use an RTL-SDR

**Ubuntu and Raspberry Pi OS:** install the receiver's software, then plug the receiver in.

```bash
sudo apt install rtl-sdr
```

**Windows:**

1. Plug the receiver in, and give it the WinUSB driver with Zadig, as the
   [quick start guide](https://www.rtl-sdr.com/rtl-sdr-quick-start-guide/) shows. This is needed once. Take care to pick the
   receiver there, and nothing else.
2. Download `Release.zip` from [rtl-sdr-blog](https://github.com/rtlsdrblog/rtl-sdr-blog/releases). Copy `rtl_tcp.exe` and
   `rtlsdr.dll` from its `x64` folder into this one.

Then, on any of them:

```bash
uv run linkmonitor --teams teams.csv
```

It listens to 433 MHz. **Listen here** on the page moves the receiver to 868 MHz and back.

| To | Add |
| --- | --- |
| Show team names | `--teams FILE`, a list like [example-teams.csv](linkmonitor/example-teams.csv). Keep yours private |
| Start on 868 MHz | `--listen 868` |
| Use two receivers | `--listen 433 --listen 868` |
| Use a receiver on another computer, where `rtl_tcp` runs | `--listen 433=192.168.1.20:1234` |
| Watch from a phone or another computer | `--share`. Anyone on that network can then see the page |
| Stop the page saying "Overloaded" | `--gain 15`, or lower. It is 28 dB otherwise |
| See more than 30 minutes back on the live page | `--keep 60` |
| Keep the logs somewhere else | `--logs FOLDER` |
| Save nothing | `--no-logs` |

To check a team list without starting anything:

```bash
uv run python -m linkmonitor.teams teams.csv
```

## Logs

Everything is saved as it is heard: the waterfall, each packet's time and place, the links and the timeline. A power cut costs
the last 10 seconds, and up to a minute of the waterfall.

- **New log** on the page closes the log and begins the next one. Links that are on the air carry on, with the same names.
- This also happens by itself every 60 minutes. Change that, or turn it off, under **Logs**. It is remembered.
- **Logs** lists what is saved. **Open whole day** joins all logs of a day into one. Or tick some, and open those as one. Nothing
  is lost between two logs, so you cannot see where one ends, apart from a small tick below the waterfall.
- They open in a tab of their own, so that the live page keeps watch.

If the monitor was stopped in between, the picture has a gap, and names carry on where they left off. A link with a registered ID
stays one link. A link without one gets a new name, as it does whenever it comes back.

Logs are kept in `RF link monitor logs` in your home folder, one file each, and simulated ones in `simulated` inside it. To keep or
share a log, copy its file. Days are counted in UTC. A Raspberry Pi that starts without internet may have the wrong time, and then so do
its logs.

- **Space:** about 100 MB an hour for each band, so 2 GB for ten hours of two bands. Below 1 GB free, the finest detail of the
  waterfall is left out. Below 200 MB nothing more is saved. The page says so in both cases. Old logs are never deleted for you.
- **Privacy:** logs hold the team names and radio IDs of the links that were recognised. Delete them when you delete the team list.

## What it does not do yet

- **2.4 GHz live.** That needs a HackRF, which is not supported yet. The detector for it is ready, and runs on the simulated sessions.

## For developers

```bash
uv run python -m unittest discover -s tests -t .
```

After each change GitHub runs them on Windows, Ubuntu and ARM machines, and measures the speed on each. The results are under
[Actions](https://github.com/Drone-TechUK/openwebrx-dronetech/actions/workflows/link-monitor.yml). To measure your own computer:

```bash
uv run python -m tests.speed
```

The only dependency is numpy. `linkmonitor.scenarios` builds the simulated sessions, and `linkmonitor.publish` puts the page beside them.

Licensed under the GNU Affero General Public License, version 3, like the rest of this repository.
