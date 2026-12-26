# Smith Mountain Lake level display

A Raspberry Pi 5 with the 10.1" Raspberry Pi Touch Display 2, showing eight screens you flip through:

1. **Hardy, VA weather** (shown first): a weather-station style dashboard with the forecast, outdoor temperature, wind, sun and UV, rainfall, barometer, and the date and time
2. **Radar**: a live, animated weather radar map centered on STB (a red dot just southeast of Hardy) that loops the last 50 minutes, with a time label, a rain-intensity color key, and + / − buttons to zoom in and out
3. **Lake level**: the latest level, whether it's rising or falling and how fast (ft/hr and in/hr), the date and time of the reading, full pond (795.00 ft) with how far the lake is above or below it, and the water temperature with its hourly trend
4. **Lake level charts**: current level, rate and 24-hour / 7-day / 30-day change on the left, a level chart you switch between 1D, 7D, 30D and 1Y (with full pond, fixed dock and average lines, plus low, high, average and change for that range), and a "Level in context" panel. The Pi draws the chart from readings it saves itself in `data/level_history.json`, so the longer ranges fill in over time
5. **Smith Mountain Project Flow**: a picture of the water moving through both lakes, laid out like the chart on lakelevels.org. On the left, the USGS river gauges flowing into Smith Mountain Lake (Roanoke River at Niagara, Blackwater River, Back Creek) and into Leesville Lake (Pigg River), with their total and whether it's rising or falling. In the middle, Smith Mountain Lake's level against full pond, the estimated inflow, the water leaving Leesville Dam, the net flow (green when the lakes are gaining water, red when they're losing it) and the 30-day change. Then Leesville Lake's level against its full pond (613.00 ft) and the dam's outflow, and on the right the Roanoke River downstream at Altavista and Brookneal. All flows are in cubic feet per second (cfs).
6. **Lake map**: a full-screen map of Smith Mountain Lake with marine gas prices at Indian Point and Bridgewater marinas (every grade they list), the net flow at Smith Mountain Dam (green when the lakes are gaining water, red when they're losing it, with the inflow and outflow underneath), and where the hot dog boat (Bubba Luvin') and The Ice Cream Boat are. Tap a boat to see its exact GPS position and when its tracker last reported. In the off season the boats sit where they were last seen, at their winter spots; once they're out on the water in spring the pins turn green and follow their live GPS.
7. **Aviation weather (METAR/TAF)**: Roanoke Regional (KROA). At the top: the airport code, local time, time of the latest report, and the flight category (VFR green, MVFR blue, IFR red, LIFR magenta). Then wind, clouds, any weather (rain, mist, etc.), visibility, altimeter, temperature, field elevation, density altitude and dew point, plus the raw METAR. Underneath: the official forecast (TAF) as one color-coded row per time period.
8. **Air traffic**: live aircraft within 2.5 to 50 nautical miles of the house on a satellite map, with range rings, trails and altitude colors. Tap any plane on the map or in the list for its photo, airline, aircraft type, route, altitude, climb or descent rate, speed, heading, distance from the house and squawk code. A yellow banner appears when a plane is low and close overhead, and a red flashing banner if anyone nearby squawks an emergency. The WX button lays the latest weather radar over the map.

The charts are the site's own images, so they match smithmountainlakelevel.com exactly: the same axes, the labeled lake-level lines on the right (floodplain, boat floats, SeaDoo floats, full pond, normal pond) and the water temperature.

On the Weather screen, tap the current temperature for the next 24 hours, or any forecast day for that day hour by hour: temperature, feels like, chance of rain and wind. Humidity, Dew Point, Rain and Barometer open pop-ups that explain them. The phone app has the same pop-ups.

To flip between screens, tap the big ‹ › arrows on the sides or swipe left or right. The dots at the bottom show which screen you're on. Ten minutes after the last tap, it goes back to the weather screen.

The weather screen uses Open-Meteo (open-meteo.com), a free weather service that needs no account. There's no weather station at the house, so these are Open-Meteo's estimates for Hardy, based on weather models and nearby stations, updated every 10 minutes. Rain totals are estimates too, so they can differ from a rain gauge in the yard.

The air traffic screen uses the free adsb.lol community ADS-B network (airplanes.live and adsb.fi as backups), checked every 5 seconds only while that screen is showing. Routes come from the Virtual Radar Server community route list on GitHub (refreshed daily), with adsbdb.com and adsb.lol as backups. A route is only shown if it matches where the plane is and which way it is heading. Photos of the exact aircraft come from Planespotters.net, then airport-data.com. If neither has one, the card shows a stock photo of that model, marked "Typical … · not this plane". The Pi builds that stock photo bank itself in the background from freely licensed Wikimedia Commons photos (about 160 models, roughly 12 MB in data/stock). If a plane does not broadcast its model, the Pi looks it up in the registration database, and failing that shows a typical photo of its size class (light aircraft, business jet, airliner or helicopter), with the photographer and license shown on each. To build it all at once and see a report, run `python3 ~/lakewatch/lakewatch.py --stock`. Private planes often have no route, and some aircraft block their identity, so not every plane will have all the details. For fun only, not for navigation.

The aviation screen uses the National Weather Service's Aviation Weather Center (aviationweather.gov), checked every 10 minutes. METARs normally come out once an hour, so the METAR time on screen is usually 0–60 minutes old; it turns red if the report is more than 2 hours old. Density altitude is calculated from the field elevation, altimeter setting and temperature with the standard formula.

The radar is the National Weather Service's NEXRAD radar, provided as map tiles by the Iowa Environmental Mesonet at Iowa State University and updated about every 5 minutes. It's drawn on the USGS National Map. All three are free and need no account. The radar only downloads while its screen is showing.

The Project Flow screen gets the river flows from the USGS Water Data API (api.waterdata.usgs.gov) and the Smith Mountain and Leesville levels and Leesville Dam outflow from AEP's Water Levels & Flows page (aep.com/recreation/hydro), both checked every 15 minutes. AEP doesn't publish the lakes' inflow hour by hour, so the estimated inflow is worked out from how much both lakes rose or fell over the last 6 hours plus what left Leesville Dam. For the first few hours after the display is set up it shows AEP's daily 5 AM inflow figure instead. The 30-day change comes from the same saved level history as the lake charts screen, which starts with levels traced from lakelevels.org, so it works from the first day. USGS asks heavy users for a free API key; the display only asks every 15 minutes so it doesn't need one, but one can go in local_settings.py as `USGS_API_KEY = "..."`.

The lake map's gas prices and food boat positions come from SML+ (sml.plus, the same data as lakelevels.org's map): gas prices every 30 minutes and the boats' GPS trackers every 2 minutes. SML+ collects the prices from the marinas, so they can lag the pump; each card shows the date its prices were last updated. The net flow is the same figure as on the Project Flow screen. The map itself is the USGS National Map's lake outline and main roads, saved inside lakewatch.py so it shows even when USGS is slow. To show different marinas, set `LAKEMAP_MARINAS` in local_settings.py to their names exactly as SML+ spells them, for example `LAKEMAP_MARINAS = ["Indian Point Marina", "Gills Creek Marina"]` (two fit best).

The lake level and charts come from smithmountainlakelevel.com, the same site your dad already uses (it gets its data from AEP every hour). The water temperature is the average of the marina sensors that SML+ (sml.plus, the same data as lakelevels.org) reads around the lake, using only the ones that reported in the last 3 hours. If SML+ can't be reached, it falls back to sml.today's single sensor at the southern end. The display checks the site every 10 minutes. If the internet goes down, it keeps showing the last reading, and a note appears at the bottom once that reading is more than 3 hours old.

## What to buy

| Part | Notes |
|---|---|
| Raspberry Pi 5 (2 GB is plenty) | The small computer that runs everything. It **must be a Pi 5**: the 10.1" Touch Display 2 doesn't work with a Pi 4 or older. |
| Raspberry Pi Touch Display 2, **10.1"** (1200×1920) | The touchscreen. The box includes the ribbon cable, the power cable and the screws to mount the Pi on the back. |
| Official Raspberry Pi 5 power supply (27W USB-C) | This one supply runs both the Pi and the screen, so it needs the full-strength official one. Cheaper chargers cause random restarts and warnings. |
| microSD card, 32 GB | Holds the operating system |
| A stand or frame for the screen | Anything that holds a 10" tablet-style screen upright on a shelf or counter |

Once it's set up, there's a single power cord, and it connects over Wi-Fi, so all your dad has to do is plug it in.

## Setup (about 45 minutes, done once at your house)

### 1. Put Raspberry Pi OS on the memory card

1. On your computer, install **Raspberry Pi Imager** from raspberrypi.com/software.
2. Pick your Pi model, then **Raspberry Pi OS (64-bit)**. Use the regular version with the desktop, not "Lite".
3. When it asks about OS customisation, click **Edit settings** and fill in:
   - a username and password (write them down)
   - **Wi-Fi: your dad's Wi-Fi name and password**, so it connects as soon as he plugs it in. If you'd rather test at your house first, enter your own Wi-Fi and change it later (see Troubleshooting below).
   - time zone **America/New_York**
4. Write the card and put it in the Pi.

### 2. Put the Pi and screen together

1. Connect the ribbon cable from the screen to the Pi 5's display port (marked **DISP**, or CAM/DISP on some boards). The cable only goes in one way. Lift the little latch, slide the cable in, and press the latch down.
2. Connect the screen's small power cable to the Pi's GPIO pins. Use the 5V and ground (GND) pins as shown in the instructions that come with the screen. **Check this twice before powering on**, because plugging it in backwards can damage the screen.
3. Screw the Pi onto the back of the screen with the included screws.
4. Plug in a USB keyboard and mouse for setup, then plug the power supply into the Pi.

### 3. Turn the screen sideways (landscape)

The screen starts in portrait (tall) mode. To switch it:

1. Open the Raspberry Pi menu (top-left) → **Preferences → Control Centre → Screens**. (Older versions of Raspberry Pi OS call it Preferences → Screen Configuration.)
2. Right-click the screen shown there (it's labeled DSI), choose **Orientation**, and pick the landscape option that's the right way up for how the screen will sit in its stand.
3. Click **Apply**, then **OK** to keep it.
4. Tap around the screen with your finger to check that touches land where you tap. If they don't, look for a **Touchscreen** option in the same Screens settings and set it to match the new orientation.

### 4. Copy over the two files

Put `lakewatch.py` and `install.sh` in a folder called `lakewatch` in the Pi's home folder. A USB stick is the easiest way to do this.

### 5. Run the installer

Open **Terminal** on the Pi and type:

```
cd ~/lakewatch
bash install.sh
```

It asks for the Pi password once. When it finishes, it prints the current reading, something like:

```
{"level_ft": 790.32, "direction": "rising", "rate_ft_per_hr": 0.04, ...}
```

### 6. Reboot

```
sudo reboot
```

The Pi starts up straight into the lake display, full screen and sideways. From now on it does this every time it gets power. You can unplug the keyboard and mouse.

## Adding a home weather station (optional)

The display works with two kinds of home weather station: a **Tempest** (including the 2026 model, "Tempest '26") or an **Ecowitt** such as the Wittboy GW3001. It listens for both at all times, so you don't have to change any settings when you pick one. Once a station is connected, the weather screen shows readings from the station on your dad's property instead of Open-Meteo's estimates: temperature, humidity, dew point, feels-like, wind and gusts, sunlight and UV, rain and pressure. The Forecast panel and sunrise/sunset still come from Open-Meteo.

**How to tell where the numbers come from:** each panel on the weather screen has a small tag on its top border. A green **STATION** tag means it's showing the station's readings, and an orange **OPEN-METEO** tag means it's showing estimates. The bottom-right corner shows the overall status:

- **Tempest Live - STB** or **Ecowitt live** (green dot): the station is reporting.
- **Tempest station offline 25 min · using Open-Meteo** (orange dot): nothing has arrived from the station for more than 10 minutes, so the screen has switched back to estimates. It switches back to the station by itself as soon as readings return.
- **Open-Meteo estimates** (blue dot): no station has ever reported.

**Lightning:** a line under the clock shows the number of strikes today and how far away the last one was. The Tempest has a lightning sensor built in; for an Ecowitt, add the WH57 lightning sensor.

### Connecting a Tempest (including Tempest '26)

There's nothing to set up on the Pi. The Tempest hub sends its readings over the home network every minute (wind every 3 seconds), and the display picks them up automatically.

1. Set up the Tempest with the Tempest app, following its instructions, and connect the hub to your dad's Wi-Fi. The hub only uses 2.4 GHz Wi-Fi.
2. Make sure the hub and the Pi are on the **same** Wi-Fi network. If the router has a separate "guest" or "smart home/IoT" network, put both devices on the same one. Those separate networks usually block devices from seeing each other.
3. Within a minute or two of the hub coming online, the weather screen's tags turn green and the corner says "Tempest Live - STB". The wind compass then updates every 20 seconds.

**Rain with a Tempest:** the hub reports rain minute by minute, and the display adds it up into today's total. For days before the Tempest was installed, the month and year totals use Open-Meteo's estimates, and they switch to the Tempest's own numbers day by day after that.

**Optional, but recommended: link your Tempest account.** Tempest's own servers double-check each day's rain total (a process they call RainCheck) and calculate sea-level pressure for the station's exact height. Linking the account lets the display use those official numbers. It also keeps the weather screen working if the hub's local readings ever can't reach the Pi (for example, if they end up on different networks). To set it up:

1. On a computer, sign in at **tempestwx.com**, go to **Settings → Data Authorizations**, and create a **personal access token**. It's a long string of letters and numbers.
2. Find your **station ID**, a number shown in the web address when you view the station (for example `tempestwx.com/station/123456`).
3. In `lakewatch.py`, near the top, set:
   - `TEMPEST_TOKEN = "paste-the-token-here"`
   - `TEMPEST_STATION_ID = "123456"`
4. Run `sudo systemctl restart lakewatch`, or reboot.

Keep the token private. It gives read access to your station's data.

### Connecting an Ecowitt

1. Set up the station with the Ecowitt app, following its instructions, and connect the gateway to your dad's Wi-Fi. The gateway only uses 2.4 GHz Wi-Fi, or you can plug it into the router with an Ethernet cable. The station and the Pi must be on the same home network.
2. Find the Pi's network address. On the Pi, open Terminal and type `hostname -I`. The first number, something like `192.168.1.42`, is the address. It's a good idea to reserve that address for the Pi in the router's settings (often called "DHCP reservation") so it never changes.
3. In the Ecowitt app, open the gateway's settings and find **Weather Services → Customized** (you can also reach it from the gateway's web page). Fill it in like this:
   - Customized: **Enable**
   - Protocol type: **Ecowitt**
   - Server IP / Hostname: **the Pi's address from step 2**
   - Path: **/data/report/**
   - Port: **8081**
   - Upload interval: **60** seconds
4. Save. Within a minute or two, the weather screen's tags turn green and the corner says "Ecowitt station · live".

To check the connection by hand, open `http://<the Pi's address>:8081` in a browser on a phone or computer on the same Wi-Fi. It should say "station receiver is running". In Terminal, `journalctl -u lakewatch -n 20` shows any problems.

**Barometer (both brands):** unless Tempest's account link above provides it, the program converts the station's pressure to sea level using Hardy's elevation. If the reading is consistently a bit off from the National Weather Service's, set `STATION_ELEVATION_FT` in `lakewatch.py` to your property's elevation in feet.

**Rain with an Ecowitt:** today, month and year totals come straight from the station. "Yesterday" starts showing station data after its first full day; until then it uses the Open-Meteo estimate.

## Phone app

The Pi also serves a phone version on port 8090, laid out for an iPhone. Its tabs run in the same order as the display: Weather, Radar, Lake, METAR and Traffic, and it opens on Weather. The Weather tab has the same 5-day forecast, sun path and moon phases as the display, and the METAR tab shows moon illumination and moonrise/moonset. The Lake tab has three pages, switched at the top: Level (level, water temperature, the 1D/7D/30D/1Y chart, recent changes and level in context), Flow (Project Flow) and Map (lake map with marina gas prices, dam net flow and the food boats). Air traffic has the same helicopter and military alerts.

1. Set a PIN on the Pi (it is kept out of GitHub and survives updates):
   `echo 'PHONE_PIN = "2580"' >> ~/lakewatch/local_settings.py` (use your own PIN), then `sudo systemctl restart lakewatch`
2. On an iPhone on the same Wi-Fi, open Safari to `http://STBWeatherStation.local:8090` (use the Pi's name), and enter the PIN.
3. Tap the Share button, then **Add to Home Screen**. It opens full screen with its own Lakewatch icon. Enter the PIN once more inside the app.

**On an iPad:** use the same address and PIN. An iPad gets the display itself instead of the phone layout: the same screens in the same order, with the same swipes, taps and pop-up alerts. It keeps the display's shape, so there is a black strip above and below. Hold the iPad sideways and add it to the Home Screen the same way for full screen. It stays awake while Lakewatch is open (over the https address; set Settings, Display & Brightness, Auto-Lock to Never if it still sleeps, and keep it plugged in). Holding a finger down for 3 seconds does nothing there, since that is only for closing the Pi's own screen. The phone layout is still available in Safari on an iPad by adding `/?phone` to the address. Notifications while the app is closed are for the iPhone app only; the iPad shows its pop-ups while Lakewatch is open.

**Alerts on the phone:** open the app from the Home Screen icon, go to Air Traffic, scroll to **Phone alerts** and tap **Turn on alerts**, then Allow. A test notification arrives right away. After that the Pi sends a notification (even when the app is closed) whenever a helicopter or military aircraft is airborne within `ALERT_RANGE_NM`, once per aircraft every 3 hours, and once for each weather warning (see `WX_ALERTS` below). Tapping it opens that aircraft or the warning's full text. This uses the `python3-cryptography` package (normally already on Raspberry Pi OS; if not: `sudo apt install -y python3-cryptography`).

**Keeping the phone app reachable:** a watchdog checks every 5 minutes that the phone app answers from the internet, and restarts Tailscale Funnel (then Tailscale) if not. Install it once:
`curl -fsSL https://raw.githubusercontent.com/mdlong754/lakewatch/main/funnel-watch.sh -o /tmp/fw.sh && sudo bash /tmp/fw.sh install`
To see what it has done: `journalctl -t lakewatch-watch --since today`

Private settings such as `PHONE_PIN` and `TEMPEST_TOKEN` belong in `~/lakewatch/local_settings.py`, which update.sh never touches.

## Changing screens

Swipe left or right, or tap the left or right edge of the screen. The edges are hidden buttons: faint arrows show there for a few seconds after any touch, then fade so the screens can use the full width.

## Getting to the desktop

On any screen, press and hold anywhere for 3 seconds. After half a second an orange ring appears under your finger and fills up, and when it's full the display closes to the Raspberry Pi desktop. Lifting or sliding your finger before then cancels it, so normal taps and swipes are unaffected. To bring the display back, use the Raspberry Pi menu → Shutdown → Reboot.

## Updating remotely

The newest version of lakewatch.py lives at https://github.com/mdlong754/lakewatch. To update the display from anywhere:

1. Upload the new lakewatch.py to the GitHub repo (Add file → Upload files, same file name).
2. Open the Pi's remote shell at connect.raspberrypi.com.
3. Run `~/lakewatch/update.sh`

The script downloads the file, checks it for errors before using it, saves the old version, and reboots the Pi. To go back to the previous version, run `~/lakewatch/update.sh undo`.

## Checking that everything works

On the Pi (or its remote shell at connect.raspberrypi.com), run:

`curl -fsSL https://raw.githubusercontent.com/mdlong754/lakewatch/main/check.py | python3 -`

It takes about a minute and changes nothing. Each line says `[ OK ]` or `[LOOK]`: the Pi itself, the data on every screen, air traffic and FlightAware (one lookup), the Tempest, and the phone app, iPad page and alerts. Add ` --alert` to the end to also send a test alert to every phone that has alerts on.

## Options

All settings are at the top of `lakewatch.py`. Edit the file, then run `sudo systemctl restart lakewatch` (or just reboot).

- `AUTO_CYCLE_SEC = 20` makes it flip to the next screen by itself every 20 seconds, like a slideshow. The default is 0, which means it only changes when tapped.
- `RETURN_TO_DEFAULT_MIN` sets how many minutes after the last tap it goes back to the first screen (weather). The default is 10; set it to 0 to stay put.
- `WEATHER_LAT`, `WEATHER_LON` and `WEATHER_PLACE` set the weather screen's location. They're already set for Hardy.
- `ALERT_RANGE_NM` (default 25): when a helicopter or military aircraft is airborne within this many nautical miles, a pop-up (yellow for helicopters, olive drab for military) appears on every screen except the tracker. Tap it to jump straight to that aircraft, or tap the X to dismiss it. On the tracker, the Military and Helo tabs flash until you open them. Set to 0 to turn alerts off, or set `ALERT_HELICOPTERS` / `ALERT_MILITARY` to False to alert on just one kind. Each aircraft alerts once every 3 hours.
- `WX_ALERTS` (default True): National Weather Service warnings for the counties in `WX_ALERT_COUNTIES` (Franklin and Bedford) show as a red pop-up on every screen: the warning, the counties, when it ends, and what to do. It stays up until it's tapped or closed. Tapping opens the full NWS text; after that a small red badge stays in the bottom-left corner until the warning ends (tap it to read again). Only the warnings in `WX_ALERT_EVENTS` are shown (tornado, severe thunderstorm, flash flood, winter storm, blizzard, ice storm, high wind), not watches or advisories. Phones with alerts on get one notification per warning. The Pi checks api.weather.gov every minute.
- `LIGHTNING_ALERT_MI` (default 10) and `FREEZE_ALERT_F` (default 32): with a live Tempest station, a red pop-up when lightning strikes within that many miles (a new one for each storm), and once a night when the temperature reaches 32°F or is within 3° and falling. Set to 0 / None to turn either off.
- `TRAFFIC_RANGE_NM` is the range the air traffic screen starts at (2.5, 5, 10, 25 or 50).
- `LOCAL_ADSB_URL` is for an optional ADS-B receiver plugged into the Pi (an RTL-SDR USB stick and antenna running readsb/tar1090, about $40). Set it to the receiver's aircraft.json address and the screen uses your own antenna first, falling back to the internet feed. The header then says "Own ADS-B receiver".
- `METAR_STATION` sets the airport for the aviation weather screen, weather (default `KROA`, Roanoke). Any US airport code with a weather station works, for example `KLYH` for Lynchburg.
- `RADAR_LAT`, `RADAR_LON` and `RADAR_LABEL` set where the red dot goes on the radar map and what it's called. The map stays centered on the dot.
- `RADAR_ZOOM` sets how much area the radar shows: 7 is a wide regional view, 8 (the default) covers about 300 miles across, and 10 is a close-up. The + / − buttons change it temporarily.
- `TEMPEST_TOKEN` and `TEMPEST_STATION_ID` link a Tempest account (see above). `TEMPEST_UDP_PORT` (50222) is where the hub's readings arrive; leave it alone.
- `FLIGHTAWARE_API_KEY` (in local_settings.py) turns on live flight routes on the air traffic screen from FlightAware's AeroAPI Personal plan. Without it, routes come from free crowd-sourced lists that are sometimes out of date. Each flight is looked up at most once every two hours, only when you tap it, and `FLIGHTAWARE_MONTHLY_LIMIT` (900) stops lookups for the rest of the month so it stays inside the free $5 (1,000 lookups). Usage so far is in `data/flightaware_usage.json`.
- `STATION_PORT` (8081), `STATION_STALE_MIN` (10) and `STATION_ELEVATION_FT` control the Ecowitt connection and station settings for both brands (see above).
- `CHECK_EVERY_MIN` sets how often it checks the site. The site only updates hourly, so 10 minutes is plenty.

## Troubleshooting

- **Screen shows dashes or "Display offline":** the Pi probably isn't on the internet. Check Wi-Fi.
- **Water temp is dim blue with "hr ago", or says "Last reading … ago":** none of the lake's water sensors (SML+ or sml.today) has reported for more than 3 hours, so the screen shows its last reading and how old it is. After a week without a reading it shows dashes. Everything else keeps working.
- **Tempest is set up but the weather screen still says "Open-Meteo estimates":** the hub's readings aren't reaching the Pi. Check that both are on the same Wi-Fi network (not a guest or IoT network). Linking the Tempest account (see above) works around this. `journalctl -u lakewatch -n 20` should show "Listening for a Tempest hub on port 50222".
- **Weather screen shows dashes:** Open-Meteo couldn't be reached. The screen keeps the last good weather once it has some, and the lake screens aren't affected.
- **Radar screen says "Radar unavailable" or the map is blank:** the radar and map come straight from the internet when the screen is shown. Check Wi-Fi, then flip away and back.
- **Taps don't do anything, or land in the wrong place:** recheck the Touchscreen setting in Control Centre → Screens (step 3). A plugged-in keyboard also works: the left and right arrow keys flip screens.
- **The display shows up tall instead of wide after a reboot:** redo step 3 and make sure you clicked OK to keep the change.
- **Lightning-bolt icon or random restarts:** that's a power problem. Use the official 27W Pi 5 power supply.
- **Changing Wi-Fi at your dad's house:** plug in a keyboard and press Alt+F4 to close the full-screen display. Then tap the Wi-Fi icon in the top-right corner, pick his network (an on-screen keyboard pops up for the password) and reboot.
- **Check what the program is doing:** in Terminal, run `journalctl -u lakewatch -n 20`. Each line shows a reading it picked up, or the reason a check failed.
- **The site changes its wording:** the program looks for "Effective MM/DD/YYYY at HH:MM" and "Current level is ... feet and rising/falling (at a rate of ... feet/hour)". If the site's author ever rewords that line, the screen will keep the last good reading until the program is updated.

## Courtesy note

smithmountainlakelevel.com is run by one person. This display checks the page 6 times an hour and downloads the three charts only when a new hourly reading comes out, which is about the same as one person checking the site through the day. Still, it would be a nice gesture to email him (SMLWatcher@nc.rr.com) to say thanks and mention what you built.
