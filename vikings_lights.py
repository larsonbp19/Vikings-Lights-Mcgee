#!/usr/bin/env python3
"""
Vikings Score -> Govee Lights
Flashes your Govee lights purple whenever the Minnesota Vikings score.

No installs needed (Python 3.8+ standard library only).

Usage:
  python3 vikings_lights.py --list      # list your Govee devices (get SKU + device IDs)
  python3 vikings_lights.py --test      # preview all three: Vikings TD, Vikings FG, other team scores
  python3 vikings_lights.py             # watch games and flash on every score

Setup:
  1. Put your Govee API key in GOVEE_API_KEY below (or set env var GOVEE_API_KEY).
  2. Run --list, then copy the sku/device values into DEVICES below.
"""

import json
import os
import sys
import time
import uuid
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

# On GitHub, every repo Variable is passed in as JSON so new settings need no file changes.
try:
    for _k, _v in json.loads(os.environ.get("ALL_VARS") or "{}").items():
        os.environ.setdefault(_k, str(_v))
except Exception:
    pass


def _num(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default

# ======================= CONFIG =======================
GOVEE_API_KEY = os.environ.get("GOVEE_API_KEY", "PASTE-YOUR-KEY-HERE")

# Leave empty to use EVERY Govee light in your account that can change color.
# Or list specific ones (from `--list`) to limit it.
DEVICES = [
    # {"sku": "H6199", "device": "AA:BB:CC:DD:EE:FF:11:22"},
]

# Lights to leave alone (names as shown in the Govee app, comma-separated).
# On GitHub, set this in Settings -> Secrets and variables -> Actions -> Variables -> SKIP_LIGHTS
SKIP_LIGHTS = os.environ.get("SKIP_LIGHTS", "Floor Lamp")  # "-" = skip none

# Optional phone alert: install the free "ntfy" app, subscribe to a made-up topic name,
# and put that same name here (on GitHub: Variables -> NTFY_TOPIC). Blank = no alerts.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "vikings-brian-d18ea2b5").strip()

TEAM = "MIN"                 # ESPN abbreviation
PURPLE = (110, 0, 255)       # vivid purple (pure Vikings purple looks dim on bulbs)
GOLD = (255, 230, 0)          # bright yellow so it stands out from purple
# Adjustable on GitHub: Settings -> Secrets and variables -> Actions -> Variables
FLASH_SECONDS = _num("FLASH_SECONDS", 10)        # how long lights flash for a Vikings TD
FG_FLASH_SECONDS = _num("FG_FLASH_SECONDS", 5)   # for a Vikings field goal / safety
OPPONENT_SECONDS = _num("OPPONENT_SECONDS", 5)   # how long the red pulse lasts
FLASH_SPEED = _num("FLASH_SPEED", 0.8)           # seconds between bright/dim
# Every light flashes, even ones that are off. Set variable FLASH_OFF_LIGHTS to "false"
# to leave lights that are off alone.
FLASH_OFF_LIGHTS = os.environ.get("FLASH_OFF_LIGHTS", "true").strip().lower() == "true"
# Any light with this word in its Govee app name never flashes (rename it in the Govee app).
QUIET_WORD = os.environ.get("QUIET_WORD", "quiet").strip().lower()
# Master switch: set variable LIGHTS_ENABLED to "false" to pause everything.
LIGHTS_ENABLED = os.environ.get("LIGHTS_ENABLED", "true").strip().lower() != "false"

# When the OTHER team scores:
OPPONENT_FLASH = os.environ.get("OPPONENT_FLASH", "true").strip().lower() != "false"
OPPONENT_COLOR = "red"       # "red", or "team" to use the opponent's own team color
RED = (255, 0, 0)

BROADCAST_DELAY = 0          # seconds to wait before flashing (match your TV/stream delay)
FLASH_ON_EXTRA_POINT = False # True = also flash for PAT/2-pt
POLL_LIVE = 8                # seconds between checks during a game
# ======================================================

GOVEE_BASE = "https://openapi.api.govee.com/router/api/v1"
ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"


def http(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def govee(method, path, body=None):
    headers = {"Govee-API-Key": GOVEE_API_KEY, "Content-Type": "application/json"}
    return http(method, GOVEE_BASE + path, body, headers)


def rgb_int(rgb):
    r, g, b = rgb
    return (r << 16) + (g << 8) + b


def control(dev, cap_type, instance, value):
    body = {
        "requestId": str(uuid.uuid4()),
        "payload": {
            "sku": dev["sku"],
            "device": dev["device"],
            "capability": {"type": cap_type, "instance": instance, "value": value},
        },
    }
    # Govee sometimes drops or rate-limits a command; retry so no light gets stuck.
    for attempt in range(2):
        limited = False
        try:
            res = govee("POST", "/device/control", body)
            code = res.get("code", 200) if isinstance(res, dict) else 200
            if code in (200, "200"):
                return True
            limited = str(code) == "429"
            if limited:
                RATE_LIMITED.add(dev["device"])
            print(f"  Govee said {code} for {dev.get('name') or dev['device']} ({instance})")
        except urllib.error.HTTPError as e:
            limited = e.code == 429
            if limited:
                RATE_LIMITED.add(dev["device"])
            print(f"  Govee error {e.code} for {dev.get('name') or dev['device']} ({instance})")
        except Exception as e:
            print(f"  Govee problem for {dev.get('name') or dev['device']}: {e}")
        if instance == "brightness" and attempt == 0 and limited:
            return False  # a skipped blink doesn't matter; save the light's budget for the change-back
        time.sleep(10 if limited else 2)
    return False


def all_lights(fn):
    """Run fn(device) on every light at the same time so they flash together."""
    if not DEVICES:
        return []
    with ThreadPoolExecutor(max_workers=len(DEVICES)) as pool:
        return list(pool.map(fn, DEVICES))


def set_color(rgb):
    all_lights(lambda d: control(d, "devices.capabilities.color_setting", "colorRgb", rgb_int(rgb)))


def set_power(on):
    all_lights(lambda d: control(d, "devices.capabilities.on_off", "powerSwitch", 1 if on else 0))


def load_all_color_lights():
    """Every device on the account that supports RGB color."""
    lights = []
    for d in govee("GET", "/user/devices").get("data", []):
        caps = d.get("capabilities", [])
        if any(c.get("instance") == "colorRgb" for c in caps):
            light = {"sku": d["sku"], "device": d["device"], "name": d.get("deviceName", "")}
            # Strips that can color sections separately get the stripe effect.
            for c in caps:
                if c.get("instance") == "segmentedColorRgb":
                    seg_max = None
                    for f in (c.get("parameters") or {}).get("fields", []):
                        if f.get("fieldName") == "segment":
                            rng = f.get("elementRange") or {}
                            seg_max = rng.get("max")
                    light["segments"] = int(seg_max) + 1 if isinstance(seg_max, (int, float)) else 15
            lights.append(light)
    return lights


def get_state(dev):
    """Best-effort snapshot so we can put each light back the way it was."""
    body = {"requestId": str(uuid.uuid4()),
            "payload": {"sku": dev["sku"], "device": dev["device"]}}
    try:
        caps = govee("POST", "/device/state", body)["payload"]["capabilities"]
    except Exception as e:
        print(f"  Couldn't read {dev.get('name') or dev['device']}: {e}")
        return {}
    state = {}
    for c in caps:
        inst, val = c.get("instance"), c.get("state", {}).get("value")
        if val in (None, "", {}):
            continue
        state[inst] = val
    if state.get("colorRgb") in (rgb_int(PURPLE), rgb_int(GOLD), rgb_int(RED), 5187203, 16762415):  # incl. older flash colors
        # Light is still on a flash color from before; its real color is lost, so come back to warm white.
        state["colorRgb"] = 0
        state["colorTemperatureK"] = 2700
    print(f"  Saved {dev.get('name') or dev['device']}: " +
          ", ".join(f"{k}={state[k]}" for k in ("online", "powerSwitch", "brightness", "colorRgb", "colorTemperatureK") if k in state))
    return state


def restore(snapshots):
    all_lights(lambda d: _restore_one(d, snapshots[DEVICES.index(d)]))


def _restore_one(d, s):
    """Put a light back. Never sets it to black; lights that were off go back off."""
    rgb = s.get("colorRgb")
    temp = s.get("colorTemperatureK")
    if isinstance(temp, (int, float)) and temp > 0 and not (isinstance(rgb, int) and rgb > 0):
        control(d, "devices.capabilities.color_setting", "colorTemperatureK", int(temp))
    elif isinstance(rgb, int) and rgb > 0:
        control(d, "devices.capabilities.color_setting", "colorRgb", rgb)
    else:
        # Was on a scene or Govee didn't say: go to a normal warm white instead of black.
        control(d, "devices.capabilities.color_setting", "colorTemperatureK", 2700)
    bri = s.get("brightness")
    if isinstance(bri, (int, float)) and bri > 0:
        control(d, "devices.capabilities.range", "brightness", int(bri))
    if s.get("powerSwitch") in (0, "0", False):
        control(d, "devices.capabilities.on_off", "powerSwitch", 0)


def set_brightness(level):
    all_lights(lambda d: control(d, "devices.capabilities.range", "brightness", level))


def phone_alert(title, message):
    if not NTFY_TOPIC:
        return
    try:
        req = urllib.request.Request(f"https://ntfy.sh/{NTFY_TOPIC}", data=message.encode(),
                                     method="POST", headers={"Title": title, "Priority": "high", "Tags": "football"})
        urllib.request.urlopen(req, timeout=10).close()
    except Exception as e:
        print(f"  Phone alert failed: {e}")


# Govee lets each light take only about 10 commands a minute, so every flash is
# designed to fit inside that: color + full brightness, a few slow blinks, then the
# change-back. Anything that still didn't take is retried after the minute resets.
MAX_BLINKS = 3  # (old setting, unused)
RATE_LIMITED = set()  # lights Govee told to slow down


def _prepare():
    """Snapshot every light first so each one can go back exactly how it was."""
    global DEVICES
    everything = DEVICES
    snapshots = all_lights(get_state)
    offline = [d for d, st in zip(everything, snapshots) if st.get("online") in (False, "false")]
    if offline:
        print("  Offline (skipped): " + ", ".join(d.get("name") or d["device"] for d in offline))
        pairs = [(d, st) for d, st in zip(everything, snapshots) if d not in offline]
        everything = [d for d, _ in pairs]
        snapshots = [st for _, st in pairs]
        DEVICES = everything
    if not FLASH_OFF_LIGHTS:
        DEVICES = [d for d, s in zip(everything, snapshots) if s.get("powerSwitch") not in (0, "0", False)]
        left_off = len(everything) - len(DEVICES)
        if left_off:
            print(f"  Leaving {left_off} light(s) alone because they're off")
    return everything, snapshots


def _flash(color, seconds, alt=None):
    global DEVICES
    full = DEVICES
    try:
        _flash_inner(color, seconds, alt)
    finally:
        DEVICES = full


def _flash_inner(color, seconds, alt=None):
    """Full-brightness color, switching between color and alt (or dim if no alt)."""
    global DEVICES
    RATE_LIMITED.clear()
    everything, snapshots = _prepare()
    started = time.time()
    was_off = {d["device"] for d, s in zip(everything, snapshots) if s.get("powerSwitch") in (0, "0", False)}
    def light_up(d):
        if d["device"] in was_off:
            control(d, "devices.capabilities.on_off", "powerSwitch", 1)
        control(d, "devices.capabilities.color_setting", "colorRgb", rgb_int(color))
        control(d, "devices.capabilities.range", "brightness", 100)
    all_lights(light_up)

    def stripes(flip):
        """On strips: alternating stripes of color/alt (2 commands per frame)."""
        def frame(d):
            n = d.get("segments")
            if not n or not alt:
                return
            size = max(1, n // 6)  # about 6 stripes along the strip
            a = [i for i in range(n) if ((i // size) % 2 == 0) != flip]
            b = [i for i in range(n) if ((i // size) % 2 == 0) == flip]
            for segs, c in ((a, alt), (b, color)):
                if segs:
                    control(d, "devices.capabilities.segment_color_setting", "segmentedColorRgb",
                            {"segment": segs, "rgb": rgb_int(c)})
        all_lights(frame)
    speed = max(0.6, FLASH_SPEED)
    blinks = max(0, int(seconds / speed) - 1)
    gap = seconds / (blinks + 1) if blinks else seconds
    strips = []  # no stripes: every light switches its whole color
    plain = list(DEVICES)
    for i in range(blinks):
        time.sleep(gap)
        if RATE_LIMITED:
            # Govee asked these lights to slow down: hold their color, keep flashing the rest.
            held = [d for d in DEVICES if d["device"] in RATE_LIMITED]
            if held:
                print(f"  Govee slowed down: {', '.join(d.get('name') or d['device'] for d in held)}")
            DEVICES = [d for d in DEVICES if d["device"] not in RATE_LIMITED]
            strips = [d for d in strips if d["device"] not in RATE_LIMITED]
            plain = [d for d in plain if d["device"] not in RATE_LIMITED]
            if not DEVICES:
                break
        print(f"  {time.strftime('%H:%M:%S')} switch to {'yellow' if (alt and i % 2 == 0) else 'purple'}")
        if alt:
            # strips: stripes swap places (2 frames fit the budget); bulbs: whole-color switch
            if strips:
                _saved, DEVICES = DEVICES, strips
                stripes(flip=(i % 2 == 1))
                DEVICES = _saved
            if plain:
                _saved, DEVICES = DEVICES, plain
                set_color(alt if i % 2 == 0 else color)
                DEVICES = _saved
        else:
            set_brightness(1 if i % 2 == 0 else 100)
    time.sleep(gap)
    DEVICES = everything  # every light gets its change-back, including ones Govee slowed down
    _finish(everything, snapshots, started)


def _finish(everything, snapshots, started):
    global DEVICES
    keep = {d["device"] for d in DEVICES}
    pairs = [(d, s) for d, s in zip(everything, snapshots) if d["device"] in keep]
    DEVICES = [d for d, _ in pairs]
    restore([s for _, s in pairs])
    # Check each light. Any still on the flash color waits for Govee's minute to reset, then retries.
    flash_colors = {rgb_int(PURPLE), rgb_int(RED)}
    for attempt in range(2):
        time.sleep(6)
        now = all_lights(get_state)
        stuck = [(d, s) for (d, s), n in zip(pairs, now)
                 if (n.get("colorRgb") in flash_colors and s.get("colorRgb") not in flash_colors)
                 or (s.get("powerSwitch") in (0, "0", False) and n.get("powerSwitch") in (1, "1", True))]
        if not stuck:
            print("  All lights back to how they were")
            break
        names = ", ".join(d.get("name") or d["device"] for d, _ in stuck)
        print(f"  Not back yet: {names}. Waiting for Govee's limit to reset, then fixing.")
        time.sleep(max(5, 62 - (time.time() - started)))
        started = time.time()
        DEVICES = [d for d, _ in stuck]
        restore([s for _, s in stuck])
    DEVICES = everything


# ---- Scenes: the light runs the fast effect itself, so it isn't limited by Govee's slow online commands.
SCENE_CACHE = {}
TD_SCENES = ["vikings td", "dance party", "party", "disco"]          # first match wins (DIY scenes checked first)
OPP_SCENES = ["vikings opp", "siren", "fight"]


def _scene_options(d):
    """{lowercase name: (instance, value)} for this light's DIY and built-in scenes."""
    if d["device"] in SCENE_CACHE:
        return SCENE_CACHE[d["device"]]
    found = {}
    for path, inst in (("/device/diy-scenes", "diyScene"), ("/device/scenes", "lightScene")):
        body = {"requestId": str(uuid.uuid4()), "payload": {"sku": d["sku"], "device": d["device"]}}
        try:
            caps = govee("POST", path, body).get("payload", {}).get("capabilities", [])
            for c in caps:
                for o in (c.get("parameters") or {}).get("options", []):
                    name = (o.get("name") or "").strip().lower()
                    if name and name not in found:
                        found[name] = (c.get("type", "devices.capabilities.dynamic_scene"), c.get("instance", inst), o.get("value"))
        except Exception as e:
            print(f"  Couldn't read scenes for {d.get('name') or d['device']}: {e}")
    SCENE_CACHE[d["device"]] = found
    return found


def _scene_flash(names, fallback_color, seconds, label):
    """Play the first matching scene on each light, hold it, then put every light back."""
    global DEVICES
    RATE_LIMITED.clear()
    everything, snapshots = _prepare()
    started = time.time()
    was_off = {d["device"] for d, s in zip(everything, snapshots) if s.get("powerSwitch") in (0, "0", False)}
    used = {}
    def go(d):
        if d["device"] in was_off:
            control(d, "devices.capabilities.on_off", "powerSwitch", 1)
        opts = _scene_options(d)
        for n in names:
            if n in opts:
                typ, inst, val = opts[n]
                if control(d, typ, inst, val):
                    used[d.get("name") or d["device"]] = n
                    control(d, "devices.capabilities.range", "brightness", 100)
                    return
        control(d, "devices.capabilities.color_setting", "colorRgb", rgb_int(fallback_color))
        control(d, "devices.capabilities.range", "brightness", 100)
        used[d.get("name") or d["device"]] = "solid color"
    all_lights(go)
    print(f"  {label}: " + ", ".join(f"{k}={v}" for k, v in sorted(used.items())))
    time.sleep(seconds)
    DEVICES = everything
    _finish(everything, snapshots, started)


def celebrate(seconds):
    if seconds <= 0:
        return
    print(f"  SKOL! Party for {seconds:g}s")
    _scene_flash(TD_SCENES, PURPLE, seconds, "Vikings scored")


def opponent_scored(color=RED):
    if OPPONENT_SECONDS <= 0 or not OPPONENT_FLASH:
        return
    print(f"  Ugh. Other team for {OPPONENT_SECONDS:g}s")
    _scene_flash(OPP_SCENES, color, OPPONENT_SECONDS, "Other team scored")


def hex_to_rgb(h):
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return RED


def find_vikings_game():
    """Returns (state, vikings_score, opponent, short_status, opp_score, opp_color) or None."""
    data = http("GET", ESPN_URL)
    for ev in data.get("events", []):
        comp = ev["competitions"][0]
        teams = {c["team"]["abbreviation"]: c for c in comp["competitors"]}
        if TEAM in teams:
            opp = next(a for a in teams if a != TEAM)
            state = ev["status"]["type"]["state"]  # 'pre', 'in', 'post'
            score = int(teams[TEAM].get("score") or 0)
            opp_score = int(teams[opp].get("score") or 0)
            opp_color = hex_to_rgb(teams[opp]["team"].get("color", ""))
            return state, score, opp, ev["status"]["type"]["shortDetail"], opp_score, opp_color
    return None


def list_devices():
    for d in govee("GET", "/user/devices").get("data", []):
        print(f'{{"sku": "{d["sku"]}", "device": "{d["device"]}"}},   # {d.get("deviceName", "")}')


def next_kickoff():
    """Next Vikings kickoff (unix time) from ESPN's schedule, incl. playoffs. None if none left."""
    from datetime import datetime
    base = f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{TEAM.lower()}/schedule"
    now = time.time()
    upcoming = []
    for seasontype in (2, 3):  # regular season, postseason
        try:
            events = http("GET", f"{base}?seasontype={seasontype}").get("events", [])
        except Exception:
            continue
        for ev in events:
            completed = ev["competitions"][0]["status"]["type"].get("completed", False)
            t = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).timestamp()
            # include games that started recently and might still be live
            if not completed and t > now - 5 * 3600:
                upcoming.append(t)
    return min(upcoming) if upcoming else None


def sleep_until(ts):
    # sleep in chunks so a computer nap or clock change doesn't throw it off
    while (left := ts - time.time()) > 0:
        time.sleep(min(left, 3600))


def watch_game():
    """Poll every few seconds while the game is live; return when it ends."""
    last_score = last_opp = None
    while True:
        try:
            game = find_vikings_game()
        except Exception as e:
            print(f"ESPN error: {e}")
            time.sleep(30)
            continue

        if not game:
            return
        state, score, opp, status, opp_score, opp_color = game
        if state == "post":
            print(f"Final vs {opp}: MIN {score}")
            return
        if state == "pre":  # pregame / delayed kickoff
            time.sleep(60)
            continue

        if last_score is None:
            print(f"Game on vs {opp}: MIN {score} ({status})")
        elif score > last_score:
            diff = score - last_score
            print(f"MIN scored +{diff} -> {score} ({status})")
            if diff >= 2 or FLASH_ON_EXTRA_POINT:
                time.sleep(BROADCAST_DELAY)
                phone_alert("SKOL!", f"Vikings score! MIN {score} - {opp} {opp_score} ({status})")
                celebrate(FLASH_SECONDS if diff >= 6 else FG_FLASH_SECONDS)
        if last_opp is not None and opp_score > last_opp and OPPONENT_FLASH:
            diff = opp_score - last_opp
            print(f"{opp} scored +{diff} -> {opp_score} ({status})")
            if diff >= 2 or FLASH_ON_EXTRA_POINT:
                time.sleep(BROADCAST_DELAY)
                phone_alert(f"{opp} scored", f"MIN {score} - {opp} {opp_score} ({status})")
                opponent_scored(opp_color if OPPONENT_COLOR == "team" else RED)
        last_score, last_opp = score, opp_score
        time.sleep(POLL_LIVE)


def unstick():
    """Any light currently left purple or red from a flash goes to warm white."""
    flash_colors = {rgb_int(PURPLE), rgb_int(RED), rgb_int(GOLD), 5187203, 16762415}
    states = all_lights(get_state)
    stuck = [d for d, st in zip(DEVICES, states) if st.get("colorRgb") in flash_colors]
    print(f"Stuck lights: {', '.join(d.get('name') or d['device'] for d in stuck) or 'none'}")
    for d in stuck:
        control(d, "devices.capabilities.color_setting", "colorTemperatureK", 2700)


def list_scenes():
    """Log each light's built-in and DIY scene names (for picking a blink effect)."""
    for d in DEVICES:
        for path in ("/device/scenes", "/device/diy-scenes"):
            body = {"requestId": str(uuid.uuid4()), "payload": {"sku": d["sku"], "device": d["device"]}}
            try:
                caps = govee("POST", path, body).get("payload", {}).get("capabilities", [])
                names = [o.get("name") for c in caps for o in c.get("parameters", {}).get("options", [])]
                print(f"{d.get('name') or d['sku']} [{d['sku']}] {path}: {', '.join(n for n in names if n) or '(none)'}")
            except Exception as e:
                print(f"{d.get('name') or d['sku']} {path}: error {e}")
        time.sleep(0.5)


def cleanup_game():
    """Helper for an older watcher that left off-lights on: remember which lights are off,
    and after each flash, switch those back off."""
    print("Cleanup helper running")
    last = {"MIN": None, "OPP": None}
    off = set()
    next_snap = 0
    while True:
        try:
            game = find_vikings_game()
        except Exception as e:
            print(f"ESPN error: {e}"); time.sleep(20); continue
        if not game or game[0] == "post":
            print("Game over, helper done"); return
        state, score, opp, status, opp_score, _ = game
        if state == "in" and time.time() >= next_snap:
            snaps = all_lights(get_state)
            off = {d["device"] for d, st in zip(DEVICES, snaps) if st.get("powerSwitch") in (0, "0", False)}
            print(f"  {len(off)} light(s) off right now")
            next_snap = time.time() + 60
        wait = 0
        if last["MIN"] is not None and score > last["MIN"] and (score - last["MIN"]) >= 2:
            wait = (10 if score - last["MIN"] >= 6 else 5) + 15
        if last["OPP"] is not None and opp_score > last["OPP"] and (opp_score - last["OPP"]) >= 2:
            wait = max(wait, 5 * 1.0 + 15)
        last["MIN"], last["OPP"] = score, opp_score
        if wait and off:
            time.sleep(wait)
            targets = [d for d in DEVICES if d["device"] in off]
            print(f"  Turning {len(targets)} light(s) back off")
            for _ in range(2):
                for d in targets:
                    control(d, "devices.capabilities.on_off", "powerSwitch", 0)
                time.sleep(8)
            next_snap = time.time() + 30
        time.sleep(8)


def watch():
    """Sleeps until the next Vikings kickoff, watches the game, repeats."""
    from datetime import datetime
    print("Vikings light watcher running. (Ctrl+C to stop)")
    while True:
        kickoff = next_kickoff()
        if kickoff is None:
            print("No upcoming Vikings games found. Checking again tomorrow.")
            time.sleep(24 * 3600)
            continue
        start = kickoff - 5 * 60  # wake 5 min before kickoff
        if start > time.time():
            print(f"Next game: {datetime.fromtimestamp(kickoff):%a %b %d %I:%M %p}. Sleeping until then.")
            sleep_until(start)
        watch_game()
        time.sleep(60)


if __name__ == "__main__":
    if "PASTE" in GOVEE_API_KEY:
        sys.exit("Add your Govee API key first (GOVEE_API_KEY at the top of the file).")
    if "--list" in sys.argv:
        list_devices()
        sys.exit()
    if not DEVICES:
        DEVICES = load_all_color_lights()
        try:  # list of light names for the control app
            with open("lights.json", "w") as f:
                json.dump(sorted({d["name"] or d["sku"] for d in DEVICES}), f, indent=1)
        except OSError:
            pass
        quiet = [d["name"] for d in DEVICES if QUIET_WORD and QUIET_WORD in d["name"].lower()]
        if quiet:
            DEVICES = [d for d in DEVICES if d["name"] not in quiet]
            print("Quiet (won't flash): " + ", ".join(quiet))
        skip = [x.strip().lower() for x in SKIP_LIGHTS.split(",") if x.strip()]
        if skip:
            skipped = [d["name"] for d in DEVICES if d["name"].strip().lower() in skip]
            DEVICES = [d for d in DEVICES if d["name"].strip().lower() not in skip]
            print("Skipping: " + (", ".join(skipped) or "none matched " + SKIP_LIGHTS))
        print(f"Using all {len(DEVICES)} color lights: " + ", ".join(d["name"] or d["sku"] for d in DEVICES))
    if not DEVICES:
        sys.exit("No color-capable Govee lights found on this account.")
    if "--names" in sys.argv:
        print("Saved light list for the app.")
        sys.exit()
    if not LIGHTS_ENABLED and "--test" not in sys.argv:
        sys.exit("Paused (LIGHTS_ENABLED is false).")
    if "--scenes" in sys.argv:
        list_scenes()
        sys.exit()
    if "--unstick" in sys.argv:
        unstick()
        sys.exit()
    if "--cleanup" in sys.argv:
        cleanup_game()
        sys.exit()
    if "--github" in sys.argv:
        # Run by GitHub every hour: only does anything if a Vikings game starts
        # within the next ~75 min or is already going. Otherwise exits in seconds.
        kickoff = next_kickoff()
        if kickoff is None or kickoff - time.time() > 40 * 60:
            print("No Vikings game soon. Exiting.")
            sys.exit()
        if kickoff - 5 * 60 > time.time():
            sleep_until(kickoff - 5 * 60)
        watch_game()
        sys.exit()
    if "--test" in sys.argv:
        phone_alert("SKOL!", "Test alert: this is what a Vikings score looks like")
        print("Vikings touchdown...")
        celebrate(FLASH_SECONDS)
        print("Waiting a minute so Govee's limit resets...")
        time.sleep(65)
        print("Other team scores...")
        opponent_scored()
    else:
        try:
            watch()
        except KeyboardInterrupt:
            print("\nBye.")
