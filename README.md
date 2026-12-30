# Pool & Spa — a simple guest web UI for Jandy iAqualink

A one-page, phone-sized web app for the people at your house who should be able to run
the pool without the iAqualink app or your account.

<p>
  <img src="docs/images/pool.png" width="200" alt="The page in pool mode: weather, the Hot Tub switch, temperatures, light, Temp Control and two switches">
  <img src="docs/images/hot-tub.png" width="200" alt="The same page with the hot tub on">
  <img src="docs/images/pool-only.png" width="200" alt="A pool without a hot tub, heated by a heat pump only">
  <img src="docs/images/setup-switches.png" width="200" alt="Setup: choosing which switches guests get">
</p>

It shows what your pool has and leaves out the rest. Guests can:

- turn the **light** on and pick a color
- turn the **hot tub** on and off, on a pool with one (or the **spa**: you pick the word)
- turn the **heat** on and off and set **temperatures**, on a pool with a heater or heat pump
- use the **switches** you picked for them, such as bubbles, a waterfall or a spillover

It also shows the water and air temperature and an optional 6-hour **weather** forecast, and
can be added to a phone's home screen like an app. A **Settings** gear (top right) holds the
owner's things: [Settings](#settings), PIN-protected [Advanced](#advanced) controls for every
device on the panel, a read-only [Equipment status](#equipment-status), and printable
[QR codes](#qr-codes--sign).

It runs as one small container on your home network and talks to your pool through the
iAqualink cloud, using [flz/iaqualink-py](https://github.com/flz/iaqualink-py) (the
library Home Assistant uses). The server enforces your house rules, such as the highest hot
tub temperature (103 °F unless you change it); they aren't just limits on the sliders.

> **There is no built-in login for guests.** Anyone who can open the page can run your
> pool. Only the owner parts (changing Settings, and the Advanced controls) need the
> [owner PIN](#owner-pin). Keep the page on your home network, or put an authenticating
> proxy in front of it (see [Remote access](#remote-access)). Never port-forward it to
> the Internet.

## Contents

- [What you need](#what-you-need)
- [Tested on](#tested-on)
- [Quick start with Docker](#quick-start-with-docker)
  - [Updating](#updating)
- [Which setup do you have?](#which-setup-do-you-have)
- [Configuration reference](#configuration-reference)
  - [Upgrading from environment settings](#upgrading-from-environment-settings)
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
- [Temperature history (Prometheus)](#temperature-history-prometheus)
- [Add to Home Screen](#add-to-home-screen)
- [Remote access](#remote-access)
- [Deploying on Kubernetes](#deploying-on-kubernetes)
- [Security notes](#security-notes)
- [Development](#development)
  - [HTTP API](#http-api)
- [Troubleshooting](#troubleshooting)
- [Credits](#credits)
- [License](#license)

## What you need

- **A supported panel.** A Jandy **AquaLink RS** panel with an **iAqualink** module that
  already works in the iAqualink phone app. The app calls these "iaqua" systems. The
  newer eXO/iQ20-style systems aren't supported by this UI.
- **Your iAqualink account** email and password. Consider creating a separate iAqualink
  user for this, so you can revoke it on its own.
- **Something on your home network that runs Docker**, such as a NAS, a Raspberry Pi
  4/5 on a 64-bit OS, a mini PC, or a Kubernetes cluster. The published image is for
  linux/amd64 and linux/arm64.
- **A panel set to °F.** On a panel set to °C you must change the temperature limits to °C
  in setup, and some things don't work: the
  server refuses set points below 32, and Settings can't save limits below 34.

## Tested on

Version 1.1.0 has run on one real pool: an AquaLink RS panel with iAqualink, a pool and hot
tub, a heat pump that also chills plus a gas heater, a pool cover, a spillover, a water
feature and a color light.

Everything else was tested only against the [pretend pools](#which-setup-do-you-have): a
pool without a hot tub, a pool with no heater, a heat pump only, a heat pump that doesn't
chill, and calling it "Spa". The Advanced salt cell controls send the commands from the
iAqualink protocol reference but haven't been tried on a real salt cell. If you run it on a
different setup, please
[say how it went](https://github.com/kleintech/jandy-home-webui/issues/new/choose), whether
it worked or not.

## Quick start with Docker

You need two files from this repository, `compose.yaml` and `.env.example` (saved as
`.env`). In an empty folder:

```bash
curl -fsSLO https://raw.githubusercontent.com/kleintech/jandy-home-webui/main/compose.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/kleintech/jandy-home-webui/main/.env.example
```

Or clone the repository (`git clone https://github.com/kleintech/jandy-home-webui.git`) and
run `cp .env.example .env` in it. Either way, `docker compose` downloads the published image,
`ghcr.io/kleintech/jandy-home-webui`; nothing is built.

In `.env`, set `OWNER_PIN` to 6-12 digits of your choice. It's what lets you, and not your
guests, set up and change the app. Keep the values without quotes.

1. **Try it without touching your pool.** Set `JANDY_BACKEND=mock`, then run:

   ```bash
   docker compose up -d
   ```

   Open `http://<that-machine's-IP>:8080` on your phone. Everything works against a
   pretend pool; `MOCK_POOL` picks [which kind](#which-setup-do-you-have). Settings →
   **Simulator** changes its air temperature and, if it has one, its cover. That pool starts
   over when the app restarts, but the settings you save don't: run `docker compose down -v`,
   which deletes them, before you connect your real pool.

2. **Connect it to your pool.** Put your iAqualink login in `.env` and set
   `JANDY_BACKEND=iaqualink`, then:

   ```bash
   docker compose up -d
   docker compose logs -f      # look for "using iAqualink system <name>"
   ```

3. **Set it up.** Open the page, tap **Set up this pool** and enter the owner PIN. It reads
   what your panel has and asks about the rest: whether there's a heater, which circuits
   guests may switch, the temperature limits, and a zip code for the weather. Nothing is
   switched on your pool during setup. You can go through it again, or change any of it, in
   [Settings](#settings).

4. Give the machine a stable IP address or DNS name, and print a
   [QR code](#qr-codes--sign) for your guests.

### Updating

```bash
docker compose pull && docker compose up -d
```

`compose.yaml` uses the `:1` tag, which always points at the newest 1.x release: fixes and
new features, but nothing that makes you change your setup. Changes that would are saved for
a 2.0. Every release is listed in [CHANGELOG.md](CHANGELOG.md) and on the
[releases page](https://github.com/kleintech/jandy-home-webui/releases). To update only when
you choose, change the tag in `compose.yaml` to an exact version such as `:1.2.0`.

If you set it up before there were releases, by building it yourself: run `git pull` to get
the new `compose.yaml`, then the two commands above. Your saved settings are kept; they are
on the `pool-config` volume, not in the image.

## Which setup do you have?

The app reads what it can from your panel. The panel can't be trusted on whether a heater is
really connected or whether a heat pump can also cool the water, so setup asks.

| Your pool | What guests see | In setup | Pretend pool |
|---|---|---|---|
| Pool only, no heat | Temperatures, light, your switches | "Does it have a heater?" **No** | `pool_only` |
| Pool only, one heater (gas) | Adds Temp Control **Off / Heat** | Heater **Yes** | `pool_only` |
| Pool only, heat pump | **Off / Heat**, or **Off / Maintain** if it's also a chiller | "Is there a heater besides the heat pump?" **No**; "Is the heat pump also a chiller?" | `heat_pump` |
| Pool and spa, one heater | Adds a **Hot Tub** switch; **Off / Heat** in both | Heater **Yes**; pick your spillover and blower as switches | `combo` |
| Pool and spa, heat pump and gas heater | **Off / Maintain / High Heat** for the pool, **Off / High Heat** for the hot tub | Heater **Yes** | `full` |
| Pool and spa, heat pump only | **Off / Heat** (or Maintain) for the pool; in hot tub mode just the set temperature | Heater **No** | `full`, answering **No** |

Good to know:

- **Only the pool and spa with heat pump, gas heater and cover has been run on a real
  panel** (the author's). The others are tested against recorded and simulated panel
  answers. Please open an issue if yours behaves differently.
- **Pool only:** check the first set temperature you change against the iAqualink app. The
  panel keeps the pool and spa set points as a pair, and which one a pool-only panel uses
  hasn't been confirmed on real equipment.
- **Pool and spa with only a heat pump:** the app leaves the heat pump alone while the hot
  tub is on and lets the panel run it. If yours needs something switched on to heat the spa,
  add it to the [Hot Tub On steps](#hot-tub-on-and-off).
- **Heat pump that is also a chiller:** answer **Yes** and guests get a **Chill** temperature
  next to Heat; **No** hides it. Setup starts with what the panel says. Yes needs the panel to
  report a chill set point: until it does, there's only Heat.
- **Switches** are suggested only when a circuit's name on the panel says what it is ("Air
  Blower", "Spillover", "Waterfall", "Sheer Descents"). Give your circuits real names in the
  iAqualink app first and setup is mostly done for you. Unnamed ones ("Aux3") can be picked
  too.
- **Panels with two separate bodies of water** (iAqualink's "dual" systems) are treated like
  a pool and spa. That hasn't been tried.

## Configuration reference

Where the app runs and how it signs in are environment variables, in `.env` for Docker or in a
ConfigMap and Secret on Kubernetes. Everything about your pool is in the page's
[Settings](#settings) instead.

| Variable | Default | Meaning |
|---|---|---|
| `IAQUALINK_USERNAME`, `IAQUALINK_PASSWORD` | — | **Secret.** iAqualink login. Required unless `JANDY_BACKEND=mock`. |
| `IAQUALINK_SERIAL` | first iaqua system | which system to use, if the account has several: the serial, or its last 4 characters as `docker compose run --rm pool python -m app.discover` prints them |
| `OWNER_PIN` | — | **Secret.** 6-12 digits (0-9). Turns on the owner features (setup, changing Settings, Advanced, the pretend pool's Simulator). Unset or invalid: they're off (the log names an invalid one) |
| `OWNER_SECRET` | random at start-up | **Secret.** Signs the owner cookie; at least 32 characters (`openssl rand -hex 32`), a shorter one is ignored with a warning. Without it, a restart logs the owner out |
| `OWNER_TRUSTED_PROXIES` | — | comma-separated IPs/CIDRs of a reverse proxy that passes the real client address in `X-Forwarded-For`, so PIN rate limiting is per client. Leave it unset when every client reaches the app from the same address (k3s ServiceLB, see [Owner PIN](#owner-pin)) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | uvicorn's own setting: peers whose `X-Forwarded-*` headers uvicorn applies. Leave it alone; the app reads `X-Forwarded-Proto` itself |
| `CONFIG_PATH` | `/data/config.json` | where the Settings saved from the page are kept (see [Where settings are saved](#where-settings-are-saved)) |
| `POLL_SECONDS` | `15` | how often to poll iAqualink while someone has the page open |
| `IDLE_SECONDS` | `60` | stop polling this long after the last page request |
| `IDLE_POLL_SECONDS` | `300` | while [`/metrics`](#temperature-history-prometheus) is being scraped, keep polling this often even with nobody on the page (never faster than `POLL_SECONDS`). `0`: never poll in the background |
| `PROMETHEUS_URL` | — | the Prometheus that scrapes this app, such as `http://prometheus:9090`. Turns on the page's [Temperature history](#temperature-history-prometheus) graph |
| `PROMETHEUS_SELECTOR` | — | extra label matchers for those queries, such as `namespace="pool"`. Needed only when that Prometheus also scrapes another copy of this app |
| `PORT` | `8080` | listen port inside the container |
| `LOG_LEVEL` | `INFO` | log verbosity |
| `JANDY_BACKEND` | `iaqualink` | `mock` runs an in-memory pretend pool |
| `MOCK_POOL` | `full` | which pretend pool: `full`, `combo`, `pool_only` or `heat_pump` (see [Which setup do you have?](#which-setup-do-you-have)) |
| `MOCK_LATENCY` | `0` | seconds of fake delay per command (mock only) |

### Upgrading from environment settings

Earlier versions also took the temperature limits (`SPA_*`, `POOL_*`), the device mapping
(`JANDY_*_DEVICE`), the weather location (`WEATHER_*`) and `POOL_COVER_HINT` from the
environment. Those are **gone**; the log names any that are still set.

- **If you have saved Settings in the page**, they are used as before, and Spillover and water
  features keep their [cover lock](#pool-cover-lock). Check these, which were never part of
  them:
  - `POOL_COVER_HINT=0`: the lock is back on. Clear **Lock when covered** on the toggles.
  - `JANDY_LIGHT_DEVICE`: the first light is used. Pick yours in Settings → Your pool.
  - `WEATHER_TZ`: forecast times now always use the location's own timezone.
  - `JANDY_FILTER_PUMP_DEVICE`, `JANDY_SPA_MODE_DEVICE` and the two heater ones: the panel's own
    pump and heaters are always used.
- **If you haven't**, go through setup after upgrading. Until then the app runs on its
  defaults, not your old variables. To carry your values over instead, save once **before**
  upgrading: with an `OWNER_PIN` set, change something in Settings and Save.

Two defaults changed, for installs without saved settings: the lowest pool heat is 75° (it
was 82°), and switches are only offered for circuits with a recognizable name.

## What each control does

| Control | On the Jandy |
|---|---|
| **Hot Tub** switch | Pools with a hot tub only; called **Spa** if the owner picks that. On runs the Hot Tub On steps, off the Hot Tub Off steps (see [Hot Tub On and Off](#hot-tub-on-and-off)). It shows the panel's spa mode. |
| **Temp Control** | Which heat source runs. With both kinds: **Off**, **Maintain** (heat pump/chiller, pool only) or **High Heat** (gas heater). With one: **Off** or **Heat**. Absent when nothing heats the pool. See [Temp Control](#temp-control). |
| **Light** | Turning it on always starts on white. Off is off. Relay color lights (Jandy, Pentair, Hayward) pick colors by switching power, so for those a note says the light may cycle on and off. |
| **Light color** | The light's own color list (Jandy WaterColors, Pentair, Hayward, …). The panel's white ("Alpine White", "Cloud White") is shown as **White**. |
| **Set Temp** (hot tub) | `spa_set_point`, within the owner's limits. Dimmed and locked while Temp Control is Off. |
| **Set Temp** (pool) | **Heat** (the low set point, `pool_set_point`) and, in Maintain on a heat pump that is also a chiller, **Chill** (the high one, `pool_chill_set_point`) on one bar. Follows Temp Control: see [its set points](#temp-control). |
| **Features** (the guest toggles) | Switch their device on or off. With a hot tub they're in two groups, **Pool** and **Hot Tub** (ones for both get their own). All of them stay visible; what can't be turned on now is greyed out, with the reason under the group's heading: the pool's while the hot tub is on, the hot tub's while it's off, and locked ones while the pool is covered (see [Pool cover lock](#pool-cover-lock)). Toggles marked as conflicting can't both be on: the other one says "Turn off … first". The server refuses all of these too. One that is already running can always be turned off. |
| **Water Temp / Air Temp** | `spa_temp` or `pool_temp` (depending on the mode) / `air_temp`. |
| **Weather** | An [Open-Meteo](https://open-meteo.com) forecast for the next 6 hours (temperature, chance of rain, cloud cover, humidity), cached for 10 minutes. |

The dot next to the title shows whether the server can reach your pool controller: green
when it can, red when it can't.

### Hot Tub On and Off

The **Hot Tub** switch runs a list of steps that the owner can change in
[Settings](#settings). The defaults are:

- **Hot Tub On:** filter pump on, spa mode on, lower the spa set point to the owner's highest
  if it's above, spa heat on (so Temp Control reads High Heat; skipped if the owner said there
  is no heater). Anything already right is left
  alone. The pool heater and heat pump aren't touched.
- **Hot Tub Off:** spa heat off, then spa mode off. The filter pump is left alone.

Every step is checked against the panel before anything is sent, and the panel is read again
after each step, so the next one decides from what the previous one (say, a OneTouch scene)
actually did. A failing step stops the run and the page says which ("Hot Tub On stopped at
step 2 of 4 …").

A custom Hot Tub On should include a `spa_pump` on step (or a scene that turns spa mode on):
the switch shows the panel's spa mode, so without it the switch goes back to off.

**Hot Tub Off puts the pool's heating back.** Hot Tub On remembers whether the pool heater
and heat pump were on, and Hot Tub Off sets them back that way after its steps, with these
exceptions:

- If someone changed Temp Control while the hot tub was on, nothing is put back.
- The heat pump stays off if the air is below 60°F or its temperature isn't known.
- The pool heater isn't turned back on if the owner has turned off High Heat for the pool.

It's tried once. If it fails, the page says so and a later Hot Tub Off doesn't try again. The
memory survives a restart (see [Where settings are saved](#where-settings-are-saved)).

### Temp Control

This describes a pool with both a heat pump and a gas heater. With one heat source there's
nothing to tell apart, so its button just says **Heat**:

- **Only a gas heater:** Heat is High Heat below, with the same question before heating the
  pool. It has one highest temperature ("Pool heat, highest").
- **Only a heat pump:** Heat is Maintain below (and is called Maintain if the heat pump is
  also a chiller). There's no question, and the 60°F rule applies. In hot tub mode there's no
  Temp Control: the panel runs the heat pump, and the page never switches it off.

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
temp. Select High Heat to maintain temperature." (The last sentence is left out without a gas
heater, or when the owner has turned off High Heat for the pool.) Good to know:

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

- **Maintain:** Heat and Chill, up to the owner's highest for each, with Chill at
  least 5° (or what the owner set) above Heat. Switching to Maintain lowers set points that High Heat
  left above those caps.
- **High Heat (pool):** Heat only, up to "Pool heat, highest in High Heat". The panel still holds a Chill
  set point, so raising Heat pushes the hidden Chill up to keep the spread. The same goes for a heat pump
  the owner says isn't a chiller, if its panel holds a Chill set point anyway.
- **High Heat (hot tub):** the spa set point, within the owner's limits.
- **Off:** dimmed and locked on the page.

### Pool cover lock

On a pool whose panel reports a cover, each guest toggle has a **Lock when covered** checkbox
(in setup, and in Settings → Guest toggles). With it on, the toggle can't be turned on unless
the cover is fully open: it's greyed out with "Disabled while cover is closed." (or "partially
open"), and the server refuses it too. It starts on for suggested spillovers and water features
and for any toggle you add yourself.

- It only stops turning them **on**. One that is already running when the cover closes keeps
  running, and can be turned off as usual.
- It covers the guest toggle only, not Advanced, the Hot Tub steps, or another OneTouch
  scene that happens to switch the same equipment.
- It goes by the panel's `cover_pool`: `1` is closed, `0` is open and `3` is partly open
  (all confirmed on a real panel). Any other value counts as partly open too. A panel that
  has never reported a cover is never locked; one that stops reporting it keeps the lock.

If your panel's cover reading is wrong, clear the checkbox.

## Settings (the gear)

The gear at the top right of the title bar opens a Settings sheet. Close it with ✕,
Escape, or a tap outside it. The ☰ button in its header switches between three
sections, and the header shows which one you're in:

| Section | What's in it |
|---|---|
| **Settings** (opens first) | The app's own configuration: Your pool, Main page, Temperature limits, Hot Tub On / Off, Guest toggles, Weather. Anyone can read it; changing it needs the owner PIN. Also **QR codes & sign** and, on the mock pool only, the **Simulator** |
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
| **Your pool** | What the panel reports, whether there is a heater, whether the heat pump is also a chiller, whether to show the hot tub and whether it's called Hot Tub or Spa, which light guests control (if there are several), and **Go through setup again** |
| **Main page** | Which parts guests see: weather card, 6-hour forecast chart, water/air temperature, temperature history graph (if there is one), Hot Tub switch, light switch, light color, Temp Control and set temperatures, guest toggles. These only hide things on the page; the server doesn't enforce them |
| **Temperature limits** | Spa lowest/highest, pool heat lowest/highest ("highest in Maintain" and "highest in High Heat" with both heat sources), pool chill highest, and how far chill stays above heat. Checked as you type with the server's rules (whole numbers, 34-104, lowest ≤ highest, heat lowest + spread ≤ chill highest, High Heat highest ≥ pool heat highest). Only the ones your pool uses are shown. Also **Allow high heat in pool mode (Pool Heater in iAqualink)**, or **Let guests heat the pool** with a single heater: whether guests can use the gas heater for the pool (see [Temp Control](#temp-control)) |
| **Hot Tub On / Off** | (With a hot tub.) The steps the Hot Tub switch runs when turned on and off, in order (up to 12): switch a pump, heater, heat pump, aux or variable-speed pump on/off; turn a OneTouch scene on/off; turn a light on, optionally with an effect; or cap the spa set point (it only ever lowers it, and never above the spa limit's highest). Add, remove and reorder steps |
| **Guest toggles** | Up to 20 switches for guests: a label, a device (aux circuits, lights and OneTouch scenes), whether it's for the pool, the hot tub or both, [Lock when covered](#pool-cover-lock), and which other toggles it can't be on with (always both ways). Pumps and heaters can never be guest toggles (refused on Save, and at the switch). A OneTouch scene can, but Save warns you: a scene can switch pumps and heaters, and guests will be able to run it |
| **Weather** | The zip or postal code, the country (two letters), and the name on the weather card. Only the name is shown to guests: without one, they see the town. Until you unlock, Settings shows the weather location blank, and the server never sends it to a locked browser |

Device pickers list what the panel reports (key and label). If someone saves Settings
elsewhere while you have unsaved changes, the page says so and offers **Reload** (your
changes are dropped); a Save based on an old version is refused the same way. A rejected
value shows the server's reason next to the field. **Reset to defaults** (after a
confirmation) deletes the saved settings, goes back to the defaults for what your panel
reports, and offers setup again.

#### Where settings are saved

In `CONFIG_PATH` (default `/data/config.json`), written atomically. If that directory isn't
writable, Save says "Settings storage isn't available" and the app keeps running on its
defaults.

The same directory holds `temp_control.json` while the hot tub is on: the pool heating that
[Hot Tub Off](#hot-tub-on-and-off) puts back. If it can't be written, that still works until
a restart.

- **Docker Compose:** `compose.yaml` mounts a named volume `pool-config` at `/data`. `up`
  creates it, as a copy of the image's `/data` (owned by the app user).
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
  if guests should use another one, for example its name on your home
  Wi-Fi.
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
  chill at least the owner's spread above heat, even if one of the two writes fails. Set
  points just written are trusted for the same 20 seconds, so changing one of them right
  after the other is checked against the new value, not the one the cloud still reports.
- **No reversing a change that hasn't landed.** Within those 20 seconds, asking for the
  opposite of what was just sent (Bubbles off right after on, Hot Tub Off right after On)
  is refused with "… is still changing; try again in a few seconds" rather than silently
  doing nothing.
- **It only polls while someone is looking** (or something records history). Open pages ask the server for state every
  5 seconds; hidden tabs stop asking. The server polls iAqualink at most every
  `POLL_SECONDS`, and only if a page has asked within the last `IDLE_SECONDS`. When nobody
  is looking it doesn't poll at all, unless Prometheus is recording
  [temperature history](#temperature-history-prometheus) (then every `IDLE_POLL_SECONDS`).
  The first page to open gets a fresh refresh before its answer.
- **A wrong password backs off** (1 minute, doubling up to 30) instead of retrying on
  every poll, so your account doesn't get locked.
- **Run only one instance.** It serializes commands to your pool, and two copies would
  race each other's toggles.

## Temperature history (Prometheus)

The app serves its readings at `GET /metrics` in the Prometheus format, so Prometheus can
record the pool and hot tub temperatures and Grafana can graph them. There's a ready-made
dashboard: [`k8s/prometheus/pool-temperatures.json`](k8s/prometheus/pool-temperatures.json).

- **On Kubernetes with the Prometheus Operator** (kube-prometheus-stack and similar), add
  `components: [<this repo>/k8s/prometheus]` to your overlay. That adds a ServiceMonitor
  and the dashboard, which Grafana's dashboard sidecar loads. If your kube-prometheus-stack
  release isn't named `kube-prometheus-stack`, also patch one label. See
  [docs/kubernetes.md](docs/kubernetes.md#temperature-history).
- **On Kubernetes with a Prometheus that scrapes annotated pods** (the prometheus-community
  chart's default), there's nothing to do: `k8s/` already has the `prometheus.io/*`
  annotations. Import the dashboard in Grafana.
- **With Docker**, point Prometheus at the container's port and import the dashboard:

  ```yaml
  # prometheus.yml
  scrape_configs:
    - job_name: pool
      scrape_interval: 60s
      static_configs:
        - targets: ["<docker host>:8080"]
  ```

**While something reads `/metrics`, the app keeps polling iAqualink every
`IDLE_POLL_SECONDS` (5 minutes) even with nobody on the page**, so the history has no gaps.
After 15 minutes without a scrape (or 3 × `IDLE_POLL_SECONDS`, if that's longer) it goes back
to polling only while someone looks. Anything that reads `/metrics` counts, a scanner on a
public address included; at worst that's one poll every 5 minutes. Set `IDLE_POLL_SECONDS=0`
to never poll in the background. A scrape never counts as someone
looking, so it never starts the faster `POLL_SECONDS` polling.

### The graph in the page

Set `PROMETHEUS_URL` to the Prometheus that scrapes the app, such as `http://prometheus:9090`,
and the page gets a **Temperature history** line under Water Temp and Air Temp. Tap it for a
graph of the pool, hot tub and air temperatures over the last 24 hours or 7 days, with no
Grafana needed. Without `PROMETHEUS_URL` the line isn't there. The app asks Prometheus itself,
so phones never need to reach it.

- If that Prometheus scrapes more than one copy of this app (a test one, say), pick yours with
  `PROMETHEUS_SELECTOR`, such as `namespace="pool"`. Otherwise the copies are mixed together.
- Anyone who can open the page can see the graph. To hide it, use Settings → Main page.
- Each point is an average: 10 minutes for 24 hours, 1 hour for 7 days.
- "The history isn't available right now" means Prometheus didn't answer; the app's log says why.

### Metrics

| Metric | Labels | Value |
|---|---|---|
| `jandy_up` | | 1 if the last good reading is recent and the panel is online |
| `jandy_last_refresh_timestamp_seconds` | | Unix time of the last good reading (for an alert) |
| `jandy_water_temperature` | `body` (`pool`, `spa`), `unit` (`F`, `C`) | water temperature |
| `jandy_air_temperature` | `unit` | air temperature at the panel |
| `jandy_set_point` | `set_point` (`spa`, `pool_heat`, `pool_chill`), `unit` | set points; `pool_chill` only on a pool that chills |
| `jandy_equipment_on` | `equipment` (`filter_pump`, `spa_mode`, `spa_heater`, `pool_heater`, `heat_pump`) | 1 if switched on, as the panel reports it; `heat_pump` only on a pool with one |
| `jandy_heat_pump_mode` | `mode` (`heat`, `chill`) | 1 for the mode the heat pump is in; only for a heat pump that chills |

A reading is left out, not repeated, when it would be wrong, so a graph shows a gap rather
than a flat line:

- **The last good reading is old.** That means more than 3 poll intervals:
  `POLL_SECONDS` while someone has the page open, `IDLE_POLL_SECONDS` otherwise (or
  `POLL_SECONDS` when that's 0). Or the last refresh failed. `jandy_up` is then 0.
- **No water is moving past the sensor.** The pool's water temperature is only reported
  while the filter pump runs in pool mode, and the hot tub's only in spa mode. With the pump
  off, the sensor reads the still water in the pipe.

The dashboard marks when the pool heater, the hot tub heater and the heat pump (heating
or chilling) were on, as shaded spans on the temperature graphs, with a line where each
starts and ends. Each kind can be hidden with its toggle at the top of the dashboard.
These are switch states: a heater switched on, not necessarily firing at that moment.
A run of a minute or less shows as a single line, and the marks need Grafana 10 or later
(older versions draw them on every panel).

Expect a short blip right after switching between pool and hot tub, while the sensor still
has the other body's water. `/metrics` has no login, like the page, and nothing in it is
secret.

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

`k8s/` is a generic kustomization using the published image: point an overlay of your own at
it and set your host. See [docs/kubernetes.md](docs/kubernetes.md). `deploy/lab/` is the
author's own deploy, as a worked example.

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

Needs Python 3.14 (iaqualink-py 0.8 requires it) and
[uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
JANDY_BACKEND=mock MOCK_POOL=combo OWNER_PIN=123456 CONFIG_PATH=/tmp/pool.json uv run uvicorn app.main:app --reload --port 8080
```

Where things are:

- `app/service.py`: the house rules.
- `app/backends/iaqualink.py`: maps the house rules onto iaqualink-py.
- `app/backends/mock.py`: the pretend pools.
- `app/equipment.py`: the read-only Equipment status rows.
- `app/weather.py`: the forecast.
- `app/history.py`: the temperature history, read from Prometheus.
- `app/discover.py`: the read-only device lister.
- `app/config_store.py`: the saved Settings (validation, defaults, `CONFIG_PATH`).
- `app/advanced.py`, `app/owner_auth.py`: the owner controls and the PIN gate.
- `app/static/`: the UI, in plain HTML, CSS and JS with no build step and no CDNs.
  `app.js` is the main page (driven by `/api/config` and `state.toggles`) and the
  Equipment status rows; `settings.js`/`settings.css` are the Settings sheet and QR sign;
  `setup.js`/`setup.css` are the first-run setup; `owner.js`/`owner.css` are the owner PIN, the Settings forms, the Advanced controls and
  the confirm dialog.
- `app/static/vendor/`: third-party browser code, copied unchanged (see [Credits](#credits)).

`tests/test_iaqualink_backend.py` runs the real library against a fake iAqualink cloud
built from recorded panel responses, so the exact wire commands are checked without a
pool. CI runs the tests on GitHub-hosted runners. [CONTRIBUTING.md](CONTRIBUTING.md) has the
pull request rules and how a release is made.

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
| `POST /api/pool/setpoints` | `{"heat_set": 84, "chill_set": 90}` | pool set points (`chill_set` only, and always, when `pool.chill_supported`) |
| `POST /api/light`, `POST /api/light/color` | `{"on": true}`, `{"color": "White"}` | the light |
| `POST /api/toggle` | `{"id": "spillover", "on": true}` | a guest toggle |
| `GET /api/weather` | | the forecast |
| `GET /api/history?range=day` | | recorded temperatures, `day` or `week` (404 without `PROMETHEUS_URL`, 503 when Prometheus doesn't answer) |
| `GET /metrics` | | readings for Prometheus (see [Temperature history](#temperature-history-prometheus)) |
| `GET /api/config` | | the Settings (without the weather location unless unlocked) |
| `PUT /api/config`, `POST /api/config/reset` | the whole document; `{}` | save or reset Settings. Owner only |
| `POST /api/simulator` | `cover` (`"open"`, `"partially_open"`, `"closed"`) and/or `air_temp` (-20 to 120) | mock pool only (404 on a real one). Owner only |
| `/api/advanced/…` | see `app/advanced.py` | PIN unlock and lock, and the Advanced controls |

Fields in `/api/state` worth knowing:

- `has`: what the pool has (`spa`, `heater`, `heat_pump`, `chill`, `cover`), and what the panel
  itself says (`panel_spa`, `panel_heater`, `panel_chill`). `setup_done`: whether the owner
  has been through setup.
- `temp_control`: `setting`; `options` (what can be picked in this mode; empty when there's
  nothing to control); `labels` (what to call each); `set_temp` (whether a set point does
  anything); `pool_high_heat` (whether guests can
  use the heater for the pool: the owner allows it and there is one); `maintain_blocked` (`"air"`, `"mode"`, `"no_heatpump"` or null) and
  `maintain_min_air` (60, in °F).
- `pool.high_heat_max` and `pool.high_heat_chill_max`: the pool caps in High Heat;
  `pool.heat_max` and `pool.chill_max` are the ones for Maintain.
- `pool.cover` (`"closed"`, `"partially_open"`, `"open"`, `"unknown"` when the panel has
  reported a cover but not in this reading, or null), and `cover_blocked` on each
  entry of `toggles` (the cover state that locks it, or null).
- `simulator` (`cover`, `air_temp`): mock pool only.
- `equipment`: `{"groups": [{"id", "title", "note", "rows": [{"id", "label", "value",
  "warn"}]}]}`. Group and row ids are stable; see `app/equipment.py`.

In `/api/config`, the High Heat setting is `temp_control.pool_high_heat` (true by default) and
its cap is `limits.pool_high_heat_max`. `equipment` holds the owner's answers: `spa`, `heater`,
`light` and `setup_done`.

### Why iaqualink-py is capped below 0.9

`pyproject.toml` asks for `iaqualink>=0.8.0,<0.9`.

- **Not 0.7.0:** it sends a chill set point write as `set_temps temp2=…`, which overwrites the
  pool **heat** set point
  ([flz/iaqualink-py#274](https://github.com/flz/iaqualink-py/issues/274)). 0.8.0 sends the
  heat pump command `setpoint_hpm_temp` instead.
- **Not 0.9 without a look:** the app hooks into a few of the library's internals (the parse
  methods, the session request, and since 0.8.0 its salt cell refresh, which the app switches
  off; see `_attach` in `app/backends/iaqualink.py`). A new minor version can change those,
  so raise the cap on purpose and rerun the tests when you do.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Setup says "Waiting for the pool controller" | The same causes as the red dot, below |
| Red dot and "Can't reach the pool controller" | Wrong login (the log says "rejected the username/password"), the panel is offline in the iAqualink app, or there's no Internet connection |
| A toggle says "try again" | The controller sent an incomplete update or is offline. The server refuses rather than guessing |
| A guest toggle is missing | Its device isn't on the panel, it's set for the other mode, or Main page → Guest toggles is off. Check Settings → Guest toggles |
| Maintain says "Disabled", or turned itself off | The air is below 60°F, or the panel reports no air temperature (see [Temp Control](#temp-control)) |
| No High Heat (or Heat) button in Pool mode | The owner turned it off (Settings → Temperature limits), or said the pool has no heater (Settings → Your pool) |
| Set Temp is dimmed | Temp Control is Off. Pick another setting |
| A toggle is greyed out, with "Disabled while cover is closed" | The panel reports the pool cover closed or partly open. If that reading is wrong, clear the toggle's Lock when covered (see [Pool cover lock](#pool-cover-lock)) |
| A `SPA_*`, `POOL_*`, `WEATHER_*` or `JANDY_*_DEVICE` variable has no effect | They're gone: use Settings (see [Upgrading](#upgrading-from-environment-settings)) |
| Advanced says "Owner controls are off" | `OWNER_PIN` isn't set, or isn't 6-12 digits (the log says so) |
| Save says "Settings storage isn't available" | `CONFIG_PATH`'s directory isn't writable; mount a volume at `/data` |
| Set point changes refused on a °C panel | Change the temperature limits in Settings to °C. Set points below 32 are always refused |
| Weather card missing | No zip code is set (Settings → Weather), it wasn't found, or Open-Meteo is unreachable |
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

## License

[MIT](LICENSE). Not affiliated with or endorsed by Jandy, Zodiac, Fluidra or iAqualink; those
names belong to their owners.
