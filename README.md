# Pool & Spa — a simple guest web UI for Jandy iAqualink

A one-page, phone-sized web app for the people at your house who should be able to run
the pool and spa without the iAqualink app or your account. They can:

- switch between **Pool** and **Hot Tub** mode
- turn the **light** on and pick a color
- choose how the water is heated with **Temp Control** (Off, Maintain or High Heat) and set
  **temperatures**
- use the **guest toggles** you set up (by default **Bubbles**, **Spillover** and **Water
  Features**)

It also shows the water and air temperature and an optional 6-hour **weather** forecast,
and can be added to a phone's home screen like an app. A **Settings** gear (top right) holds the owner's things: the app's
**Settings** (what guests see, temperature limits, what Hot Tub On / Off does, the guest
toggles, the weather location) and printable **QR codes**, PIN-protected **Advanced**
controls for every device on the panel, and a read-only **Equipment status**.

It runs as one small container on your home network and talks to your pool through the
iAqualink cloud, using [flz/iaqualink-py](https://github.com/flz/iaqualink-py) (the
library Home Assistant uses). The server enforces house rules such as a spa cap
(103 °F by default), pool set point ranges, and not turning on Spillover while Water Features
runs or the pool is covered; they aren't just limits on the sliders.

> **There is no built-in login for guests.** Anyone who can open the page can run your
> pool. Only the owner parts (changing Settings, and the Advanced controls) need the
> [owner PIN](#owner-pin). Keep the page on your home network, or put an authenticating
> proxy in front of it (see [Remote access](#remote-access)). Never port-forward it to
> the Internet.

## Contents

- [What you need](#what-you-need)
- [Quick start with Docker](#quick-start-with-docker)
- [Map the controls to your panel](#map-the-controls-to-your-panel)
- [Configuration reference](#configuration-reference)
- [What each control does](#what-each-control-does)
  - [Hot Tub On and Off](#hot-tub-on-and-off)
  - [Temp Control](#temp-control)
  - [Pool cover lock](#pool-cover-lock)
- [Settings (the gear)](#settings-the-gear)
  - [Owner PIN](#owner-pin)
  - [Settings](#settings)
  - [Advanced](#advanced)
  - [QR codes & sign](#qr-codes--sign)
  - [Equipment status](#equipment-status)
- [Safety, and how it talks to the Jandy](#safety-and-how-it-talks-to-the-jandy)
- [Add to Home Screen](#add-to-home-screen)
- [Remote access](#remote-access)
- [Deploying on Kubernetes](#deploying-on-kubernetes)
- [Security notes](#security-notes)
- [Development](#development)
  - [HTTP API](#http-api)
- [Troubleshooting](#troubleshooting)
- [Credits](#credits)

## What you need

- **A supported panel.** A Jandy **AquaLink RS** panel with an **iAqualink** module that
  already works in the iAqualink phone app. The app calls these "iaqua" systems. The
  newer eXO/iQ20-style systems aren't supported by this UI.
- **Your iAqualink account** email and password. Consider creating a separate iAqualink
  user for this, so you can revoke it on its own.
- **Something on your home network that runs Docker**, such as a NAS, a Raspberry Pi
  4/5, a mini PC, or a Kubernetes cluster.
- **A panel set to °F.** On a panel set to °C you must set the temperature limits in °C
  yourself (see [Configuration](#configuration-reference)), and some things don't work: the
  server refuses set points below 32, and Settings can't save limits below 34.

## Quick start with Docker

```bash
git clone https://github.com/kleintech/jandy-home-webui.git
cd jandy-home-webui
cp .env.example .env
```

1. **Try it without touching your pool.** In `.env`, set `JANDY_BACKEND=mock`, then run:

   ```bash
   docker compose up -d --build
   ```

   Open `http://<that-machine's-IP>:8080` on your phone. Everything works against a
   pretend pool. Its cover starts closed, so Spillover and Water Features start out
   [locked](#pool-cover-lock). Settings → **Simulator** (mock only) opens, partly opens or
   closes the cover and sets the air temperature (-20 to 120), so you can try the cover
   lock and the 60°F rule for Maintain. Changes apply right away and a restart puts them
   back. It needs the [owner PIN](#owner-pin), so set `OWNER_PIN` in `.env` first.

2. **Connect it to your pool.** Put your iAqualink login in `.env` (no quotes needed) and
   set `JANDY_BACKEND=iaqualink`. Then list what your panel has:

   ```bash
   docker compose run --rm pool python -m app.discover
   ```

   This is read-only: it logs in, lists every device key, label and state, and never
   sends a command. Use its output to [map the controls](#map-the-controls-to-your-panel),
   then start the app:

   ```bash
   docker compose up -d --build
   docker compose logs -f      # look for "using iAqualink system <name>"
   ```

3. **Optional:** set `WEATHER_ZIP` (or `WEATHER_LAT` and `WEATHER_LON`) to turn on the
   weather card, and give the machine a stable IP address or DNS name.

To update later, run `git pull && docker compose up -d --build`.

## Map the controls to your panel

Every panel is wired differently. Each control points at one device on your panel,
given either as a **device key** (`aux_3`) or as the **label** you gave it in iAqualink
(`Spillover`, matched case-insensitively).

| Control | Setting | Default | Typical value |
|---|---|---|---|
| Filter pump (turned on for spa) | `JANDY_FILTER_PUMP_DEVICE` | `pool_pump` | rarely changes |
| Spa mode | `JANDY_SPA_MODE_DEVICE` | `spa_pump` | rarely changes |
| Spa heat | `JANDY_SPA_HEATER_DEVICE` | `spa_heater` | rarely changes |
| Pool heater (High Heat for the pool) | `JANDY_POOL_HEATER_DEVICE` | `pool_heater` | rarely changes |
| Bubbles | `JANDY_BUBBLES_DEVICE` | `aux_2` | your blower / jets aux |
| Water Features | `JANDY_WATER_FEATURES_DEVICE` | `Aux V1` | the aux for fountains or sheer descents |
| Spillover | `JANDY_SPILLOVER_DEVICE` | `Spillover` | an aux or a OneTouch scene with that name |
| Light | `JANDY_LIGHT_DEVICE` | first light found | the aux with your color light |

Here is example output from `python -m app.discover` on a real panel:

```
aux_1   Pool Light    IaquaColorLightJL   '0' <- light
aux_2   Air Blower    IaquaAuxSwitch      '0' <- switch
aux_3   Spillover     IaquaAuxSwitch      '0' <- switch
aux_4   Wtr Feature   IaquaAuxSwitch      '0' <- switch
```

On this panel the defaults find Bubbles (`aux_2`), Spillover (by its label) and the
light. "Aux V1" had been renamed "Wtr Feature", so Water Features needs
`JANDY_WATER_FEATURES_DEVICE=aux_4`.

The heat pump has no variable: Temp Control always uses the panel's own `heatpump` device,
and leaves out Maintain when there is none.

When a configured device isn't found, the Spillover toggle is hidden and other controls
return an error. The log then lists every key and label the panel reported.

These variables are the **defaults**. Once the owner saves Settings in the page, the saved
guest toggles and Hot Tub On / Off steps are used instead (see [Settings](#settings)), and
the device pickers there list the panel's own devices, so you don't need `discover` for
that.

## Configuration reference

All settings are environment variables: in `.env` for Docker, or in a ConfigMap and
Secret on Kubernetes.

| Variable | Default | Meaning |
|---|---|---|
| `IAQUALINK_USERNAME`, `IAQUALINK_PASSWORD` | — | **Secret.** iAqualink login. Required unless `JANDY_BACKEND=mock`. |
| `IAQUALINK_SERIAL` | first iaqua system | which system to use, if the account has several |
| `JANDY_BACKEND` | `iaqualink` | `mock` runs an in-memory pretend pool |
| `JANDY_*_DEVICE` | see above | which panel device each control drives |
| `SPA_MIN` / `SPA_MAX` | `80` / `103` | spa set point range |
| `POOL_HEAT_MIN` | `82` | lowest pool heat set point (the low set point) |
| `POOL_CHILL_MAX` | `92` | highest pool chill set point (the high set point; heat pumps with chill only), except in High Heat |
| `POOL_HIGH_HEAT_MAX` | `99` | highest pool heat set point while [Temp Control](#temp-control) is High Heat (gas heater). 34-104 and at least `POOL_HEAT_MAX`; when unset, it rises to `POOL_HEAT_MAX` if that is above 99. With a chiller it's also capped at 104 − spread |
| `POOL_MIN_SPREAD` | `5` | chill always stays at least this far above heat (at least 1) |
| `POOL_HEAT_MAX` | `92` | highest pool heat set point, except in High Heat. With a chiller, heat is also capped at chill max − spread |
| `WEATHER_ZIP` | — | zip code for the weather card, looked up once at zippopotam.us |
| `WEATHER_COUNTRY` | `us` | country code for `WEATHER_ZIP` (zippopotam.us supports about 60 countries) |
| `WEATHER_LAT`, `WEATHER_LON` | — | coordinates to use instead of a zip (both are needed) |
| `WEATHER_LABEL` | place name | text shown on the weather card |
| `WEATHER_TZ` | `auto` | IANA timezone for forecast times. `auto` uses the location's timezone |
| `POLL_SECONDS` | `15` | how often to poll iAqualink while someone has the page open |
| `IDLE_SECONDS` | `60` | stop polling this long after the last page request |
| `POOL_COVER_HINT` | `1` | `0` turns off the [pool cover lock](#pool-cover-lock) on Spillover and Water Features |
| `OWNER_PIN` | — | **Secret.** 6-12 digits (0-9). Turns on the owner features (Advanced controls, changing Settings, the mock pool's Simulator). Unset or invalid: they're off (the log says why) |
| `OWNER_SECRET` | random at start-up | **Secret.** Signs the owner cookie; at least 32 characters (`openssl rand -hex 32`), a shorter one is ignored with a warning. Without it, a restart logs the owner out |
| `OWNER_TRUSTED_PROXIES` | — | comma-separated IPs/CIDRs of a reverse proxy that passes the real client address in `X-Forwarded-For`, so PIN rate limiting is per client. Leave it unset when every client reaches the app from the same address (k3s ServiceLB, see [Owner PIN](#owner-pin)) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | uvicorn's own setting: peers whose `X-Forwarded-*` headers uvicorn applies. Leave it alone; the app reads `X-Forwarded-Proto` itself |
| `CONFIG_PATH` | `/data/config.json` | where the Settings saved from the page are kept (see [Where settings are saved](#where-settings-are-saved)) |
| `PORT` | `8080` | listen port inside the container |
| `LOG_LEVEL` | `INFO` | log verbosity |
| `MOCK_LATENCY` | `0` | seconds of fake delay per command (mock only) |

`SPA_*`, `POOL_*`, `WEATHER_ZIP`/`LAT`/`LON`/`LABEL`/`COUNTRY` and the `JANDY_*_DEVICE`
guest-toggle mapping are defaults: once Settings are saved in the page, the saved limits,
guest toggles and weather location replace them until a **Reset to defaults**.
`WEATHER_TZ` and `POOL_COVER_HINT` always come from the environment. Whether guests may use
High Heat for the pool has no variable: it's on until the owner turns it off in
[Settings](#settings).

The service refuses to start if the limits contradict each other, for example when
`POOL_HEAT_MIN + POOL_MIN_SPREAD > POOL_CHILL_MAX`, `POOL_HIGH_HEAT_MAX` is below
`POOL_HEAT_MAX`, or `POOL_MIN_SPREAD` is below 1. If neither `WEATHER_ZIP` nor
`WEATHER_LAT` and `WEATHER_LON` are set, the weather card stays hidden and no weather
data is fetched.

## What each control does

| Control | On the Jandy |
|---|---|
| **Mode: Pool / Hot Tub** | Hot Tub runs the Hot Tub On steps, Pool runs the Hot Tub Off steps (see [Hot Tub On and Off](#hot-tub-on-and-off)). The raised segment shows the panel's spa mode. |
| **Temp Control** | Which heat source runs: **Off**, **Maintain** (heat pump/chiller, pool only) or **High Heat** (gas heater). See [Temp Control](#temp-control). |
| **Light** | Turning it on always starts on white. Off is off. Relay color lights (Jandy, Pentair, Hayward) pick colors by switching power, so for those a note says the light may cycle on and off. |
| **Light color** | The light's own color list (Jandy WaterColors, Pentair, Hayward, …). The panel's white ("Alpine White", "Cloud White") is shown as **White**. |
| **Set Temp** (hot tub) | `spa_set_point`, from `SPA_MIN` to `SPA_MAX`. Dimmed and locked while Temp Control is Off. |
| **Set Temp** (pool) | **Heat** (the low set point, `pool_set_point`) and, in Maintain on a heat pump with chill, **Chill** (the high one, `pool_chill_set_point`) on one bar. Follows Temp Control: see [its set points](#temp-control). |
| **Guest toggles** (by default Bubbles / Spillover / Water Features) | Switch their device on or off. Each shows in Pool mode, Hot Tub mode or both. Toggles marked as conflicting can't both be on: the other one is greyed out with "Turn off … first", and the server refuses it too. By default Spillover and Water Features conflict, and neither can be turned on while the pool is covered (see [Pool cover lock](#pool-cover-lock)). |
| **Water Temp / Air Temp** | `spa_temp` or `pool_temp` (depending on the mode) / `air_temp`. |
| **Weather** | An [Open-Meteo](https://open-meteo.com) forecast for the next 6 hours (temperature, chance of rain, cloud cover, humidity), cached for 10 minutes. |

The dot next to the title shows whether the server can reach your pool controller: green
when it can, red when it can't.

### Hot Tub On and Off

The **Mode** switch runs a list of steps that the owner can change in
[Settings](#settings). The defaults are:

- **Hot Tub On:** filter pump on, spa mode on, lower the spa set point to `SPA_MAX` if it's
  above, spa heat on (so Temp Control reads High Heat). Anything already right is left
  alone. The pool heater and heat pump aren't touched.
- **Hot Tub Off:** spa heat off, then spa mode off. The filter pump is left alone.

Every step is checked against the panel before anything is sent, and the panel is read again
after each step, so the next one decides from what the previous one (say, a OneTouch scene)
actually did. A failing step stops the run and the page says which ("Hot Tub On stopped at
step 2 of 4 …").

A custom Hot Tub On should include a `spa_pump` on step (or a scene that turns spa mode on):
the Mode switch shows the panel's spa mode, so without it Hot Tub won't be selected
afterwards.

**Hot Tub Off puts the pool's heating back.** Hot Tub On remembers whether the pool heater
and heat pump were on, and Hot Tub Off sets them back that way after its steps, with these
exceptions:

- If someone changed Temp Control while the hot tub was on, nothing is put back.
- The heat pump stays off if the air is below 60°F or its temperature isn't known.
- The pool heater isn't turned back on if the owner has turned off High Heat for the pool.

It's tried once. If it fails, the page says so and a later Hot Tub Off doesn't try again. The
memory survives a restart (see [Where settings are saved](#where-settings-are-saved)).

### Temp Control

| Setting | What runs | When it can be picked |
|---|---|---|
| **Off** | nothing: heat pump, pool heater and spa heater off | always |
| **Maintain** | the heat pump/chiller only, between the Heat and Chill set points | Pool mode, with a heat pump, while the air is 60°F or warmer |
| **High Heat** | the gas heater only: the pool heater in Pool mode, the spa heater in Hot Tub mode | always in Hot Tub mode; in Pool mode unless the owner turned it off |

Picking a setting switches the others off first, and only sends what isn't already right. The
setting shown is read from the panel, so it also follows changes made in Advanced or the
iAqualink app: in Pool mode, pool heater on is High Heat, otherwise heat pump on is Maintain,
otherwise Off; in Hot Tub mode, spa heater on is High Heat, otherwise Off.

**Maintain needs 60°F air.** Below that, or when the panel gives no air temperature, the
button says "Disabled" with "Maintain disabled: Air temp too low." under it, and the server
refuses it. On a °C panel the reading is converted first. The 60°F isn't configurable.

**Maintain is turned off when the page is opened in cold air.** If Maintain is already on and
the air has dropped below 60°F, opening the page (or coming back to it) turns the heat pump
off and shows "Maintain turned off: Ambient air temp has dropped too low to maintain pool
temp. Select high heat to maintain temperature." (The last sentence is left out when the
owner has turned off High Heat for the pool.) Good to know:

- Nothing is turned off while nobody opens the page, or later on a page that just stays
  open. The panel keeps its own rules.
- Maintain doesn't come back by itself when it warms up.
- A heat pump switched on from Advanced or the iAqualink app counts as Maintain, because the
  panel can't tell them apart.
- A missing air temperature never turns Maintain off.
- It happens even if the owner has hidden Temp Control from the main page.

**High Heat for the pool asks first.** In Pool mode the page warns "Using high heat for the
pool can be very costly and is not recommended. Are you sure?", and only **Yes** sends it.
Hot Tub mode doesn't ask. If the mode changed in the meantime (from another phone, say), the
server refuses, so a tap meant for the hot tub never heats the pool.

**The owner can turn off High Heat for the pool:** Settings → Temperature limits → **Allow
high heat in pool mode (Pool Heater in iAqualink)** (on by default). With it off, the button
is gone in Pool mode and the server refuses it. The hot tub isn't affected. A pool
heater that is already on stays on until someone turns it off, and the button stays visible until then. It limits guests'
Temp Control only, not Advanced, a OneTouch scene or the owner's Hot Tub steps.

**Set points** follow the setting:

- **Maintain:** Heat and Chill, up to `POOL_HEAT_MAX` and `POOL_CHILL_MAX`, with Chill at
  least `POOL_MIN_SPREAD` above Heat. Switching to Maintain lowers set points that High Heat
  left above those caps.
- **High Heat (pool):** Heat only, up to `POOL_HIGH_HEAT_MAX`. The panel still holds a Chill
  set point, so raising Heat pushes the hidden Chill up to keep the spread.
- **High Heat (hot tub):** the spa set point, from `SPA_MIN` to `SPA_MAX`.
- **Off:** dimmed and locked on the page.

### Pool cover lock

While the pool is covered, the guest toggles that drive the Spillover and Water Features
devices (`JANDY_SPILLOVER_DEVICE` and `JANDY_WATER_FEATURES_DEVICE`, whatever the toggles are
called) can't be turned on. They're greyed out with "Disabled while cover is closed." (or
"partially open"), and the server refuses them too.

- It only stops turning them **on**. One that is already running when the cover closes keeps
  running, and can be turned off as usual.
- It covers those guest toggles only, not Advanced, the Hot Tub steps, or another OneTouch
  scene that happens to switch the same equipment.
- It goes by the panel's `cover_pool`: `1` is closed, `0` is open and `3` is partly open
  (all confirmed on a real panel). Any other value counts as partly open too. A panel that
  reports nothing is never locked.

If your panel's cover reading is wrong, turn the lock off with `POOL_COVER_HINT=0`.

## Settings (the gear)

The gear at the top right of the title bar opens a Settings sheet. Close it with ✕,
Escape, or a tap outside it. The ☰ button in its header switches between three
sections, and the header shows which one you're in:

| Section | What's in it |
|---|---|
| **Settings** (opens first) | The app's own configuration: Main page, Temperature limits, Hot Tub On / Off, Guest toggles, Weather. Anyone can read it; changing it needs the owner PIN. Also **QR codes & sign** and, on the mock pool only, the **Simulator** |
| **Advanced** | Owner controls for every device on the panel (needs the owner PIN) |
| **Equipment status** | The read-only panel report described below |

When any Equipment status row is flagged, the gear (and the ☰ button and its
"Equipment status" item) shows the number of alerts, so you notice without opening it.

### Owner PIN

Set `OWNER_PIN` (6-12 digits, 0-9 only) to turn on the owner features. A shorter or
otherwise invalid PIN leaves them off and the log says why. Without it, Advanced and the
Settings forms say "Owner controls are off — set OWNER_PIN on the server" and Settings
stay read-only.

Advanced, and the top of Settings, show a PIN field (a number pad on phones). A correct PIN
sets an HttpOnly cookie on that browser for 30 days; the page never stores the PIN itself.
**Lock** ends it on that browser. Changing `OWNER_PIN` (or `OWNER_SECRET`) logs every owner
out; without `OWNER_SECRET`, so does a restart. Wrong PINs are limited (5 per 5 minutes per
client, 10 per 15 minutes overall); while limited, the page counts down until you can try
again.

The overall limit is a deliberate trade-off. Behind k3s ServiceLB (the default
`externalTrafficPolicy: Cluster`), or any proxy that doesn't pass the real client address,
every phone reaches the app from the same address, so the per-client limit can't tell
guests apart and the overall limit is what actually holds. The cost: a guest who types
wrong PINs can keep the owner from unlocking for up to about 15 minutes after their last
attempt. Browsers that are already unlocked (the 30-day cookie) aren't affected. The gain:
with a 6-digit PIN and 10 guesses per 15 minutes, trying every PIN takes about 3 years (and
longer for longer PINs).

`OWNER_TRUSTED_PROXIES` only helps when your proxy passes the real client address in
`X-Forwarded-For` (and the proxy's own address is what the app sees). Behind k3s
ServiceLB with `externalTrafficPolicy: Cluster` the address is already lost before Traefik
sees it, so leave it unset there.

Owner writes (unlock, lock, Save, Reset, every Advanced control) are refused when the
browser says the request came from another site (`Sec-Fetch-Site`, `Origin`), and must be
sent as JSON, so a page elsewhere can't drive them.

### Settings

Read-only until you enter the owner PIN. One **Save** at the bottom saves the whole page
(it sticks to the bottom of the sheet while there are unsaved changes; **Discard** drops
them). Changes apply right away, with no restart, and every open page picks them up within
a few seconds.

| Part | What it sets |
|---|---|
| **Main page** | Which parts guests see: weather card, 6-hour forecast chart, water/air temperature, Mode switch (Pool / Hot Tub), light switch, light color, Temp Control and set temperatures, guest toggles. These only hide things on the page; the server doesn't enforce them |
| **Temperature limits** | Spa lowest/highest, pool heat lowest/highest, pool chill highest, how far chill stays above heat, and "Pool heat, highest in High Heat". Checked as you type with the server's rules (whole numbers, 34-104, lowest ≤ highest, heat lowest + spread ≤ chill highest, High Heat highest ≥ pool heat highest). Also **Allow high heat in pool mode (Pool Heater in iAqualink)**: whether guests can use the gas heater for the pool (see [Temp Control](#temp-control)) |
| **Hot Tub On / Off** | The steps each side of the Mode switch runs, in order (up to 12): switch a pump, heater, heat pump, aux or variable-speed pump on/off; turn a OneTouch scene on/off; turn a light on, optionally with an effect; or cap the spa set point (it only ever lowers it, and never above the spa limit's highest). Add, remove and reorder steps |
| **Guest toggles** | Up to 20 switches for guests: a label, a device (aux circuits, lights and OneTouch scenes, plus the devices the `JANDY_*_DEVICE` mapping gave Bubbles, Spillover and Water Features), Pool and/or Spa (Hot Tub) mode, and which other toggles it can't be on with (always both ways). A device mapped to the filter pump, spa mode, spa heater or pool heater can never be a guest toggle (refused on Save, and at the switch). A OneTouch scene can, but Save warns you: a scene can switch pumps and heaters, and guests will be able to run it |
| **Weather** | The zip code and the name on the weather card. Only the name is shown to guests: until you unlock, Settings shows the weather location blank, and the server never sends it to a locked browser |

Device pickers list what the panel reports (key and label). If someone saves Settings
elsewhere while you have unsaved changes, the page says so and offers **Reload** (your
changes are dropped); a Save based on an old version is refused the same way. A rejected
value shows the server's reason next to the field. **Reset to defaults** (after a
confirmation) deletes the saved settings and goes back to the environment's defaults.

#### Where settings are saved

In `CONFIG_PATH` (default `/data/config.json`), written atomically. If that directory isn't
writable, Save says "Settings storage isn't available" and the app keeps running on its
defaults.

The same directory holds `temp_control.json` while the hot tub is on: the pool heating that
[Hot Tub Off](#hot-tub-on-and-off) puts back. If it can't be written, that still works until
a restart.

- **Docker Compose:** `compose.yaml` mounts a named volume `pool-config` at `/data`. When
  upgrading an install from before Settings existed, run `git pull && docker compose up -d
  --build`: `--build` rebuilds the image (which creates `/data` owned by the app user),
  and `up` creates the volume.
- **Kubernetes:** `k8s/` mounts a PersistentVolumeClaim named `pool-config-data` at `/data`.
  The `deploy/dev/` overlay uses an `emptyDir` instead, so its settings are lost whenever
  the pod is replaced.

### Advanced

Owner controls for everything the panel lets the app switch or set, without the guest
limits (including the 60°F rule, the pool cover lock and the High Heat setting) but with the
same safety (fresh state before each command, refused rather than guessed). Needs the owner PIN. The section reads the panel when you open it and every 10
seconds while it stays open; it stops when you leave it or the tab is hidden.

| Group | Controls |
|---|---|
| Pumps & heaters, Aux circuits | On/off for each. Unused virtual aux slots ("Aux V2", …) are folded under "Unused aux slots (N)" |
| OneTouch scenes | On/off for each scene |
| Heat pump | On/off and Heat / Chill |
| Set points | Spa, pool heat and pool chill within the panel's own range (chill stays at least 1° above heat), with **Apply** |
| Lights | On/off, effect, and brightness for dimmable lights |
| Variable-speed pumps | On/off and speed preset, only if the panel has any |
| Salt cell | Status and output; pool % and spa % with **Apply**; boost start (1-24 hours, pool or spillover), pause, resume and stop, as the cell's state allows. Marked **Unverified on this panel**: these commands follow iAqualink's documentation but haven't been confirmed on a real panel |

Every change asks first, naming exactly what will happen ("Turn OFF Filter pump?"), and
nothing is sent if you cancel. Risky ones (filter pump off, the All OFF scene, heat pump
off, anything on the salt cell) are marked in red. While a command runs the control shows
it's pending; afterwards the section redraws from the panel's answer, or shows the
server's reason if it was refused.

### QR codes & sign

Makes QR codes in the browser, with nothing sent to the server or looked up online:

- **Open the pool page.** Prefilled with the address you opened the page at. Change it
  if guests should use another one, for example `https://pool.lab.kleincogroup.com` on
  your home Wi-Fi.
- **Join the Wi-Fi** (optional). Network name, password, security (WPA/WPA2/WPA3, or
  None) and whether the network is hidden. This makes the standard
  `WIFI:T:WPA;S:<name>;P:<password>;H:false;;` code that iPhone and Android cameras
  offer to join; `\ ; , : "` in the name or password are escaped. **The password
  stays in your browser**: it isn't sent to the server or saved anywhere, so you type
  it again next time.
- **Print sign** prints just a sign: your title (default "Pool & Spa"), then "1. Join
  the Wi-Fi" and "2. Open the pool controls" side by side, with the network name and the
  page address in text under the codes. Without Wi-Fi details it prints only the pool
  code. Codes are SVG (sharp at any size) with error correction level M.

### Equipment status

A read-only **Equipment status** section in Settings, meant for the owner.
It is **read-only**: it shows what the panel reported on the last refresh (the same
`get_home`, `get_devices` and `get_onetouch` calls the page already makes) and never
sends a command. It refreshes with the regular panel poll (every `POLL_SECONDS` while someone has the page open); while the panel's last reply was incomplete, the previous rows stay up. A field the panel
leaves blank is left out. Rows that look abnormal get an amber background, and the
section, the ☰ menu and the gear show how many there are ("2 alerts").

| Group | Rows |
|---|---|
| Pool cover | Closed (covered) / Open (uncovered) / Partially open (a code other than 0, 1 or 3 is shown with it), from `cover_pool` |
| Pumps & heat | Filter pump, Spa mode, Spa heater, Pool heater, Solar heater (Off / Heating / On, idle), Heat pump (Off / On, idle / Running), Heat pump mode, Heat pump alert (amber) |
| Salt cell | Status (Standby, Running, Boosting, Boost paused; anything else is shown as reported and flagged as a possible fault), output % |
| Water chemistry | Pool/spa salinity, pH, ORP, only if the panel reports them |
| Aux circuits & scenes | Which aux circuits and OneTouch scenes are on |
| Panel | Controller (Online; Offline, Service or Not reachable in amber), model (decoded from the panel's reply when possible), firmware, freeze protection (Active in amber), temperature units, relays, last update |

When the panel itself reports Offline or Service, only the Controller row is shown,
because the other readings may be out of date. When the server can't reach iAqualink at
all, the last good rows stay, with Controller showing "Not reachable" and Last update
showing their age. The view never includes serials, account details or session IDs.

## Safety, and how it talks to the Jandy

- **Jandy commands are toggles.** Sending "pump" twice turns it back off. So the server
  reads fresh state right before every command and only sends commands that change
  something.
- **It refuses rather than guesses.** If the controller is offline, or the cloud sends an
  incomplete update (which happens), the command is refused with "try again" instead of
  toggling blind.
- **Double taps don't undo themselves.** For 20 seconds after a command, the server
  trusts what it sent over a cloud that hasn't caught up yet.
- **What it switches on its own.** Almost nothing: it has no schedule, and every command
  starts with someone using the page. These go beyond the button that was tapped:
  - Opening the page while Maintain is on and the air is below 60°F turns the heat pump
    **off** (see [Temp Control](#temp-control)).
  - Hot Tub Off puts the pool heater and heat pump back as they were, which can turn them
    **on** (see [Hot Tub On and Off](#hot-tub-on-and-off)).
  - Picking a Temp Control setting turns the other heat sources off, and picking Maintain
    lowers set points that are above its caps.

  The pool cover closing, or a change in Settings, never switches anything by itself.
- **Set point writes keep the spread.** Heat and chill are written in an order that keeps
  chill at least `POOL_MIN_SPREAD` above heat, even if one of the two writes fails. Set
  points just written are trusted for the same 20 seconds, so changing one of them right
  after the other is checked against the new value, not the one the cloud still reports.
- **No reversing a change that hasn't landed.** Within those 20 seconds, asking for the
  opposite of what was just sent (Bubbles off right after on, Hot Tub Off right after On)
  is refused with "… is still changing; try again in a few seconds" rather than silently
  doing nothing.
- **It only polls while someone is looking.** Open pages ask the server for state every
  5 seconds; hidden tabs stop asking. The server polls iAqualink at most every
  `POLL_SECONDS`, and only if a page has asked within the last `IDLE_SECONDS`. When nobody
  is looking it doesn't poll at all, and the first page to open gets a fresh refresh
  before its answer.
- **A wrong password backs off** (1 minute, doubling up to 30) instead of retrying on
  every poll, so your account doesn't get locked.
- **Run only one instance.** It serializes commands to your pool, and two copies would
  race each other's toggles.

## Add to Home Screen

The page can be installed as an app, with an icon, the name "Pool" and a full-screen
view. Visitors see a small banner suggesting it, with **Remind me later** (7 days) and
**Don't show again**. The choice is stored in that phone's browser storage and is never
sent to the server.

- **iPhone (Safari):** works over plain `http://` too. Tap Share, then Add to Home
  Screen.
- **Android (Chrome):** the one-tap install button needs **HTTPS**, because browsers only
  allow service workers on secure origins. Over plain `http://<ip>:8080`, use Chrome's
  menu → Add to Home screen instead.

For guests, the easiest way in is a **QR code** pointing at your URL, printed and placed
by the pool: Settings → **Print sign** makes one (see [QR codes & sign](#qr-codes--sign)).

## Remote access

Keep the app itself unauthenticated on your LAN, and put authentication in front of it
for access from outside. Good options:

- **Cloudflare Tunnel + Cloudflare Access** (free tier). No open ports, and a login page
  (one-time email PIN, Google, and others) in front of a public hostname. Don't make your
  LAN DNS answer that hostname with your server's address: a resolver that answers only
  the A record locally (UniFi's does) still passes along Cloudflare's Encrypted
  ClientHello config for it, and Chrome at home then fails with
  `ERR_ECH_FALLBACK_CERTIFICATE_INVALID`. Give the LAN its own hostname instead.
- **Tailscale, WireGuard or your router's VPN.** Your phone reaches your LAN as if you
  were at home.
- **A reverse proxy with authentication**, such as Authelia, oauth2-proxy, or Traefik or
  NGINX basic auth.

Don't expose the container port directly to the Internet.

## Deploying on Kubernetes

`k8s/` is a kustomization (Deployment, Service, Ingress, ConfigMap, and a
PersistentVolumeClaim `pvc.yaml` for saved Settings) written for the author's home lab, which uses Traefik ingress, wildcard TLS from a default TLSStore, an
in-cluster registry and Argo CD. Copy it and change these for your cluster:

| File | Change |
|---|---|
| `k8s/kustomization.yaml` | `images:` name and `newTag`: where you push the image |
| `k8s/ingress.yaml` | `ingressClassName`, hosts, and TLS (`secretName` if you don't have a default certificate) |
| `k8s/short-name.yaml` | the short LAN name (`http://pool/` redirects to the HTTPS host) and its target; Traefik-only, so remove it from `kustomization.yaml` otherwise |
| `k8s/configmap.yaml` | your limits and `JANDY_*_DEVICE` mapping (never the owner PIN or secret: this file is in git) |
| `k8s/pvc.yaml` | `storageClassName`, if you don't want the cluster's default StorageClass |

Then build, push and apply:

```bash
docker build -t <registry>/jandy-home-webui:<tag> .
docker push <registry>/jandy-home-webui:<tag>

kubectl create namespace pool
# Credentials, plus anything you'd rather not commit (for example your WEATHER_ZIP):
kubectl -n pool create secret generic iaqualink-credentials \
  --from-literal=IAQUALINK_USERNAME='you@example.com' \
  --from-literal=IAQUALINK_PASSWORD='…' \
  --from-literal=WEATHER_ZIP='12345'
kubectl -n pool apply -k k8s/
```

To turn on the owner features, add `OWNER_PIN` and `OWNER_SECRET` to the same Secret (never
to `configmap.yaml` or anything else in git), then restart the pod: the Secret is loaded
with `envFrom`, and a changed Secret doesn't restart the pod by itself.

```bash
kubectl -n pool patch secret iaqualink-credentials --type merge \
  -p "{\"stringData\":{\"OWNER_PIN\":\"<6-12 digits>\",\"OWNER_SECRET\":\"$(openssl rand -hex 32)\"}}"
kubectl -n pool rollout restart deploy/pool
```

- **Any key in the Secret becomes a setting**, because the Secret is loaded with
  `envFrom`.
- **Don't build the Secret with `--from-env-file` from a file whose values are quoted.**
  kubectl keeps the quotes, and iAqualink then rejects the password.
- **Keep it at one replica.** The Deployment runs one replica with the `Recreate`
  strategy, as a non-root user, with a read-only root filesystem.
- **Saved Settings live on the `pool-config-data` PVC** (64Mi, `ReadWriteOnce`, the
  cluster's default StorageClass). The pod sets `fsGroup: 1000` so uid 1000 can write it,
  but hostPath-based provisioners such as k3s `local-path` don't apply `fsGroup`; it works
  there anyway because `local-path` creates its directories mode 0777. On another
  provisioner, check that the pod can write `/data` (Save says "Settings storage isn't
  available" if not). The PVC is annotated so Argo CD never prunes or deletes it.
- **`deploy/dev/` is an overlay that always runs the mock backend.** It never loads the
  iAqualink Secret and forces `JANDY_BACKEND=mock`, so you can try changes without touching the pool:
  `kubectl kustomize deploy/dev | sed "s/:dev-image-tag/:<tag>/" | kubectl -n <dev-ns> apply -f -`
  The owner features and the Simulator are read-only there unless you create an optional
  Secret named `pool-dev-owner` in that namespace (don't reuse the real PIN), then restart
  the pod:

  ```bash
  kubectl -n <dev-ns> create secret generic pool-dev-owner \
    --from-literal=OWNER_PIN='<6-12 digits>' \
    --from-literal=OWNER_SECRET="$(openssl rand -hex 32)"
  ```

## Security notes

- **Credentials** live only in `.env` (git-ignored) or a Kubernetes Secret. They are
  never logged.
- **No request URLs in the logs.** The service doesn't log request URLs, because
  iAqualink URLs carry a session ID. Errors shown to users are generic; details go only
  to the log.
- **The API returns pool state only.** It never returns the account, serial or session.
  `python -m app.discover` prints only the last 4 characters of a serial.
- **No guest login.** See [Remote access](#remote-access). The owner features use the
  [owner PIN](#owner-pin): an HttpOnly, SameSite=Strict cookie, rate-limited unlocks, and
  the PIN is never stored in the browser.
- **The container** runs as uid 1000 with a read-only root filesystem, and needs no extra
  Linux capabilities.
- **Outbound connections:**
  - iAqualink: `prod.zodiac-io.com` and `*.iaqualink.net`.
  - Weather, only if enabled: `api.open-meteo.com` and `api.zippopotam.us`.

## Development

Needs Python 3.14 (the pinned iaqualink-py commit requires it) and
[uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
JANDY_BACKEND=mock MOCK_LATENCY=1 uv run uvicorn app.main:app --reload --port 8080
```

Where things are:

- `app/service.py`: the house rules.
- `app/backends/iaqualink.py`: maps the house rules onto iaqualink-py.
- `app/backends/mock.py`: the pretend pool.
- `app/equipment.py`: the read-only Equipment status rows.
- `app/weather.py`: the forecast.
- `app/discover.py`: the read-only device lister.
- `app/config_store.py`: the saved Settings (validation, defaults, `CONFIG_PATH`).
- `app/advanced.py`, `app/owner_auth.py`: the owner controls and the PIN gate.
- `app/static/`: the UI, in plain HTML, CSS and JS with no build step and no CDNs.
  `app.js` is the main page (driven by `/api/config` and `state.toggles`) and the
  Equipment status rows; `settings.js`/`settings.css` are the Settings sheet and QR sign;
  `owner.js`/`owner.css` are the owner PIN, the Settings forms, the Advanced controls and
  the confirm dialog.
- `app/static/vendor/`: third-party browser code, copied unchanged (see [Credits](#credits)).

`tests/test_iaqualink_backend.py` runs the real library against a fake iAqualink cloud
built from recorded panel responses, so the exact wire commands are checked without a
pool. CI runs the tests on GitHub-hosted runners.

### HTTP API

What the page uses. It isn't versioned, so it can change between releases. Like the page, the
guest routes have no login. Bodies are JSON, and the routes that change the pool answer with
its new state. A request the house rules don't allow gets a 409 with the reason in `detail`.

| Route | Body | Does |
|---|---|---|
| `GET /api/state` | | everything the page shows |
| `POST /api/mode` | `{"mode": "pool"}` or `"spa"` | runs Hot Tub Off or On |
| `POST /api/temp_control` | `{"setting": "off"}`, `"maintain"` or `"high_heat"`; optional `"mode": "pool"` or `"spa"` | Temp Control. With `mode`, refused if the panel is in the other one; the page sends it with High Heat. The "are you sure" question is the page's: the API doesn't ask |
| `POST /api/temp_control/stop_cold_maintain` | `{}` | turns the heat pump off if Maintain is on and the air is below 60°F, otherwise nothing. The answer adds `maintain_stopped`. Refused from other sites |
| `POST /api/spa/setpoint` | `{"set_temp": 100}` | spa set point |
| `POST /api/pool/setpoints` | `{"heat_set": 84, "chill_set": 90}` | pool set points (`chill_set` only, and always, with a chiller) |
| `POST /api/light`, `POST /api/light/color` | `{"on": true}`, `{"color": "White"}` | the light |
| `POST /api/toggle` | `{"id": "spillover", "on": true}` | a guest toggle |
| `GET /api/weather` | | the forecast |
| `GET /api/config` | | the Settings (without the weather location unless unlocked) |
| `PUT /api/config`, `POST /api/config/reset` | the whole document; `{}` | save or reset Settings. Owner only |
| `POST /api/simulator` | `cover` (`"open"`, `"partially_open"`, `"closed"`) and/or `air_temp` (-20 to 120) | mock pool only (404 on a real one). Owner only |
| `/api/advanced/…` | see `app/advanced.py` | PIN unlock and lock, and the Advanced controls |

`/api/spa/bubbles`, `/api/pool/spillover` and `/api/pool/water_features` (`{"on": true}`) are
still there for older pages.

Fields in `/api/state` worth knowing:

- `temp_control`: `setting`; `options` (what can be shown in this mode); `pool_high_heat` (the
  owner's setting); `maintain_blocked` (`"air"`, `"mode"`, `"no_heatpump"` or null) and
  `maintain_min_air` (60, in °F).
- `pool.high_heat_max` and `pool.high_heat_chill_max`: the pool caps in High Heat;
  `pool.heat_max` and `pool.chill_max` are the ones for Maintain.
- `pool.cover` (`"closed"`, `"partially_open"`, `"open"` or null), and `cover_blocked` on each
  entry of `toggles` (the cover state that locks it, or null). `pool.covered` and
  `pool.cover_hint` are still sent for older pages.
- `simulator` (`cover`, `air_temp`): mock pool only.
- `equipment`: `{"groups": [{"id", "title", "note", "rows": [{"id", "label", "value",
  "warn"}]}]}`. Group and row ids are stable; see `app/equipment.py`.

In `/api/config`, the High Heat setting is `temp_control.pool_high_heat` (true by default) and
its cap is `limits.pool_high_heat_max`.

### Why iaqualink-py is pinned to a commit

The PyPI release (0.7.0) sends a chill set point write as `set_temps temp2=…`, which
overwrites the pool **heat** set point
([flz/iaqualink-py#274](https://github.com/flz/iaqualink-py/issues/274)). The current
master sends the heat pump command `setpoint_hpm_temp` instead. Only bump the pin on
purpose, and rerun the tests when you do.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Red dot and "Can't reach the pool controller" | Wrong login (the log says "rejected the username/password"), the panel is offline in the iAqualink app, or there's no Internet connection |
| A toggle says "try again" | The controller sent an incomplete update or is offline. The server refuses rather than guessing |
| A guest toggle is missing | Its device isn't on the panel (default toggles come from the `JANDY_*_DEVICE` mapping; run `python -m app.discover`), it's set for the other mode, or Main page → Guest toggles is off. Check Settings → Guest toggles |
| Maintain says "Disabled", or turned itself off | The air is below 60°F, or the panel reports no air temperature (see [Temp Control](#temp-control)) |
| No High Heat button in Pool mode | The owner turned it off: Settings → Temperature limits → Allow high heat in pool mode (Pool Heater in iAqualink) |
| Set Temp is dimmed | Temp Control is Off. Pick Maintain or High Heat |
| Spillover or Water Features says "Disabled while cover is closed" | The panel reports the pool cover closed or partly open. If that reading is wrong, set `POOL_COVER_HINT=0` (see [Pool cover lock](#pool-cover-lock)) |
| A changed `SPA_*` or `POOL_*` variable has no effect | Saved Settings replace it. Change it in Settings, or use Reset to defaults |
| Advanced says "Owner controls are off" | `OWNER_PIN` isn't set, or isn't 6-12 digits (the log says so) |
| Save says "Settings storage isn't available" | `CONFIG_PATH`'s directory isn't writable; mount a volume at `/data` |
| Set point changes refused on a °C panel | Set the `SPA_*` and `POOL_*` limits in °C. Set points below 32 are always refused |
| Weather card missing | No `WEATHER_ZIP` or `WEATHER_LAT`/`WEATHER_LON` is set, or Open-Meteo is unreachable |
| No "Add to Home Screen" button on Android | The site isn't on HTTPS. Use Chrome's menu → Add to Home screen |

## Credits

- [flz/iaqualink-py](https://github.com/flz/iaqualink-py) talks to iAqualink.
- [Open-Meteo](https://open-meteo.com) and [Zippopotam.us](https://zippopotam.us) for the
  weather card.
- QR codes are made with Kazuhiko Arase's
  [qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator) **2.0.4** (MIT
  license, Copyright (c) 2009 Kazuhiko Arase): `app/static/vendor/qrcode-generator-2.0.4.js`
  is the npm package's `dist/qrcode.js`, unchanged, license header included. To update it,
  replace the file with a newer release's `dist/qrcode.js` and change the version in the
  file name, `index.html` and here. "QR Code" is a registered trademark of DENSO WAVE
  INCORPORATED.
