import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import socket
import threading
import time
from autodarts import AutodartsClient, Channels, BoardEvents
from dotenv import load_dotenv
from python_hue_v2 import Hue
import requests

TOKEN_FILE = os.getenv("TOKEN_FILE") or "autodarts_tokens.json"
CONFIG_FILE = os.getenv("CONFIG_FILE") or "config.json"

config_lock = threading.Lock()
state_lock = threading.Lock()
reconnect_event = threading.Event()
stop_event = threading.Event()

config = {}
hue = None
client = None
darts_sum = 0
status = {
    "hue_connected": False,
    "autodarts_status": "Starting",
    "ws_connected": False,
    "board_id": "",
    "match_id": "",
    "last_event": "",
    "last_error": "",
}


def _env_int(name, default):
    val = os.getenv(name)
    if val is None or val == "":
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _clamp_int(val, low, high, default):
    try:
        return max(low, min(high, int(val)))
    except (TypeError, ValueError):
        return default


def _clamp_float(val, low, high, default):
    try:
        return max(low, min(high, float(val)))
    except (TypeError, ValueError):
        return default


def _make_light1(enabled, xy=None):
    return {
        "enabled": bool(enabled),
        "xy": list(xy) if xy else [0.2695, 0.6253],
    }


def _make_light2(enabled, mode="xy", bri=254, xy=None, ct=250):
    return {
        "enabled": bool(enabled),
        "mode": mode,
        "bri": bri,
        "xy": list(xy) if xy else [0.2695, 0.6253],
        "ct": ct,
    }


def get_default_config():
    return {
        "server": {
            "host": os.getenv("WEB_HOST") or "0.0.0.0",
            "port": _env_int("WEB_PORT", 8080),
        },
        "hue": {
            "bridge_ip": os.getenv("HUE_BRIDGE_IP") or "",
            "user_token": os.getenv("HUE_USER_TOKEN") or "",
            "light_id": _env_int("HUE_LIGHT_ID", 0),
            "light_id2": _env_int("HUE_LIGHT_ID2", 1),
        },
        "autodarts": {
            "refresh_token": os.getenv("AUTODARTS_REFRESH_TOKEN") or "",
            "client_id": os.getenv("AUTODARTS_CLIENT_ID") or "autodarts-play",
            "board_id": "",
        },
        "events": {
            "startup": {
                "label": "App Startup",
                "light1": _make_light1(True, [0.6904, 0.3078]),
                "light2": _make_light2(True, "xy", 254, [0.6904, 0.3078], 250),
            },
            "game_finished": {
                "label": "Game Finished",
                "light1": _make_light1(False, [0.2695, 0.6253]),
                "light2": _make_light2(True, "xy", 254, [0.2695, 0.6253], 250),
                "blink_count": 20,
                "blink_interval": 0.5,
            },
            "match_start": {
                "label": "Match Started",
                "light1": _make_light1(True, [0.2695, 0.6253]),
                "light2": _make_light2(True, "ct", 254, [0.2695, 0.6253], 250),
            },
            "takeout_started": {
                "label": "Takeout Started (Pulling Darts)",
                "light1": _make_light1(True, [0.4913, 0.4587]),
                "light2": _make_light2(False, "ct", 254, [0.4913, 0.4587], 250),
            },
            "takeout_finished": {
                "label": "Takeout Finished (Ready)",
                "light1": _make_light1(True, [0.2695, 0.6253]),
                "light2": _make_light2(True, "ct", 254, [0.2695, 0.6253], 250),
            },
            "calibration_started": {
                "label": "Calibration Started",
                "light1": _make_light1(True, [0.6904, 0.3078]),
                "light2": _make_light2(False, "ct", 254, [0.6904, 0.3078], 250),
            },
            "calibration_finished": {
                "label": "Calibration Finished",
                "light1": _make_light1(True, [0.2695, 0.6253]),
                "light2": _make_light2(True, "ct", 254, [0.2695, 0.6253], 250),
            },
            "board_started": {
                "label": "Detection Engine Online",
                "light1": _make_light1(True, [0.2695, 0.6253]),
                "light2": _make_light2(True, "ct", 254, [0.2695, 0.6253], 250),
            },
            "board_stopped": {
                "label": "Detection Engine Offline",
                "light1": _make_light1(True, [0.6904, 0.3078]),
                "light2": _make_light2(True, "xy", 254, [0.6904, 0.3078], 250),
            },
            "manual_reset": {
                "label": "Manual Reset",
                "light1": _make_light1(True, [0.2695, 0.6253]),
                "light2": _make_light2(True, "ct", 254, [0.2695, 0.6253], 250),
            },
            "miss_or_bust": {
                "label": "Miss or Bust",
                "light1": _make_light1(False, [0.6904, 0.3078]),
                "light2": _make_light2(True, "xy", 254, [0.6904, 0.3078], 250),
            },
            "third_dart": {
                "label": "3rd Dart Thrown (Default)",
                "light1": _make_light1(True, [0.4913, 0.4587]),
                "light2": _make_light2(False, "xy", 254, [0.4913, 0.4587], 250),
            },
        },
        "score_rules": [
            {
                "label": "180!",
                "min_score": 180,
                "light1": _make_light1(False, [0.2695, 0.6253]),
                "light2": _make_light2(True, "xy", 254, [0.2695, 0.6253], 250),
            },
            {
                "label": "100+ (Ton)",
                "min_score": 100,
                "light1": _make_light1(False, [0.3114, 0.1242]),
                "light2": _make_light2(True, "xy", 254, [0.3114, 0.1242], 250),
            },
            {
                "label": "60+",
                "min_score": 60,
                "light1": _make_light1(False, [0.1532, 0.0485]),
                "light2": _make_light2(True, "xy", 254, [0.1532, 0.0485], 250),
            },
        ],
    }


def deep_merge(base, override):
    result = copy.deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


def _sanitize_xy(xy, default_xy):
    if isinstance(xy, (list, tuple)) and len(xy) >= 2:
        return [
            round(_clamp_float(xy[0], 0.0, 1.0, default_xy[0]), 4),
            round(_clamp_float(xy[1], 0.0, 1.0, default_xy[1]), 4),
        ]
    return list(default_xy)


def _sanitize_light1(raw, default):
    src = raw if isinstance(raw, dict) else {}
    return {
        "enabled": bool(src.get("enabled", default.get("enabled", False))),
        "xy": _sanitize_xy(src.get("xy"), default.get("xy", [0.2695, 0.6253])),
    }


def _sanitize_light2(raw, default):
    src = raw if isinstance(raw, dict) else {}
    mode = src.get("mode", default.get("mode", "xy"))
    if mode not in ("xy", "ct", "off"):
        mode = default.get("mode", "xy")
    return {
        "enabled": bool(src.get("enabled", default.get("enabled", False))),
        "mode": mode,
        "bri": _clamp_int(src.get("bri"), 0, 254, default.get("bri", 254)),
        "xy": _sanitize_xy(src.get("xy"), default.get("xy", [0.2695, 0.6253])),
        "ct": _clamp_int(src.get("ct"), 153, 500, default.get("ct", 250)),
    }


def sanitize_config(raw):
    defaults = get_default_config()
    merged = deep_merge(defaults, raw if isinstance(raw, dict) else {})

    merged["server"] = {
        "host": str(merged["server"].get("host") or "0.0.0.0").strip() or "0.0.0.0",
        "port": _clamp_int(merged["server"].get("port"), 1, 65535, 8080),
    }

    merged["hue"] = {
        "bridge_ip": str(merged["hue"].get("bridge_ip") or "").strip(),
        "user_token": str(merged["hue"].get("user_token") or "").strip(),
        "light_id": _clamp_int(merged["hue"].get("light_id"), 0, 10000, 0),
        "light_id2": _clamp_int(merged["hue"].get("light_id2"), 0, 10000, 1),
    }

    merged["autodarts"] = {
        "refresh_token": str(merged["autodarts"].get("refresh_token") or "").strip(),
        "client_id": str(merged["autodarts"].get("client_id") or "autodarts-play").strip()
        or "autodarts-play",
        "board_id": str(merged["autodarts"].get("board_id") or "").strip(),
    }

    sanitized_events = {}
    for key, def_ev in defaults["events"].items():
        ev = merged["events"].get(key)
        if not isinstance(ev, dict):
            ev = {}
        entry = {
            "label": str(ev.get("label") or def_ev["label"]),
            "light1": _sanitize_light1(ev.get("light1"), def_ev["light1"]),
            "light2": _sanitize_light2(ev.get("light2"), def_ev["light2"]),
        }
        if key == "game_finished":
            entry["blink_count"] = _clamp_int(
                ev.get("blink_count"), 0, 100, def_ev.get("blink_count", 20)
            )
            entry["blink_interval"] = round(
                _clamp_float(
                    ev.get("blink_interval"), 0.1, 10.0, def_ev.get("blink_interval", 0.5)
                ),
                2,
            )
        sanitized_events[key] = entry
    merged["events"] = sanitized_events

    raw_rules = merged.get("score_rules")
    if not isinstance(raw_rules, list):
        raw_rules = defaults["score_rules"]
    sanitized_rules = []
    def_l1 = _make_light1(False, [0.2695, 0.6253])
    def_l2 = _make_light2(True, "xy", 254, [0.2695, 0.6253], 250)
    for idx, rule in enumerate(raw_rules):
        if not isinstance(rule, dict):
            continue
        sanitized_rules.append(
            {
                "label": str(rule.get("label") or f"Rule {idx + 1}").strip() or f"Rule {idx + 1}",
                "min_score": _clamp_int(rule.get("min_score"), 0, 180, 60),
                "light1": _sanitize_light1(rule.get("light1"), def_l1),
                "light2": _sanitize_light2(rule.get("light2"), def_l2),
            }
        )
    sanitized_rules.sort(key=lambda r: r["min_score"], reverse=True)
    merged["score_rules"] = sanitized_rules
    return merged


def load_config():
    with config_lock:
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return sanitize_config(data)
            except Exception as e:
                print(f"Error loading {CONFIG_FILE}: {e}")
        return sanitize_config({})


def _ensure_parent_dir(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def save_config(cfg):
    sanitized = sanitize_config(cfg)
    with config_lock:
        _ensure_parent_dir(CONFIG_FILE)
        tmp_path = f"{CONFIG_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(sanitized, f, indent=2)
        os.replace(tmp_path, CONFIG_FILE)
    return sanitized


def get_config_snapshot():
    with config_lock:
        return copy.deepcopy(config)


def load_tokens():
    if os.path.exists(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading tokens: {e}")
    return None


def save_tokens(tokens):
    try:
        _ensure_parent_dir(TOKEN_FILE)
        tmp_path = f"{TOKEN_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(tokens, f, indent=4)
        os.replace(tmp_path, TOKEN_FILE)
        print(f"Tokens saved to {TOKEN_FILE}")
    except Exception as e:
        print(f"Error saving tokens: {e}")


def _set_status(**kwargs):
    with state_lock:
        status.update(kwargs)


def init_hue():
    global hue
    cfg = get_config_snapshot()
    hue_cfg = cfg["hue"]
    bridge_ip = hue_cfg.get("bridge_ip", "")
    user_token = hue_cfg.get("user_token", "")
    if not bridge_ip or not user_token:
        with state_lock:
            hue = None
        _set_status(hue_connected=False)
        return False
    try:
        new_hue = Hue(bridge_ip, user_token)
        # Access lights property to verify connectivity when supported
        _ = new_hue.lights
        with state_lock:
            hue = new_hue
        _set_status(hue_connected=True, last_error="")
        return True
    except Exception as e:
        with state_lock:
            hue = None
        _set_status(hue_connected=False, last_error=f"Hue init error: {e}")
        print(f"Hue init error: {e}")
        return False


def discover_hue_bridges(timeout=2.5):
    """Discover Philips Hue Bridges on the LAN via mDNS and discovery.meethue.com."""
    by_ip = {}
    warnings = []

    def _record(ip, bridge_id="", name="", source=""):
        ip = str(ip or "").strip()
        if not ip:
            return
        entry = by_ip.setdefault(
            ip,
            {"ip": ip, "id": "", "name": "", "source": ""},
        )
        if bridge_id and not entry["id"]:
            entry["id"] = str(bridge_id)
        if name and not entry["name"]:
            entry["name"] = str(name)
        if source:
            parts = [p for p in entry["source"].split("+") if p]
            if source not in parts:
                parts.append(source)
            entry["source"] = "+".join(parts)

    # 1. Local mDNS / Zeroconf discovery (_hue._tcp.local.)
    try:
        from zeroconf import ServiceBrowser, Zeroconf

        zc = Zeroconf()
        found_event = threading.Event()

        class _HueListener:
            def _handle(self, zc_inst, service_type, name):
                info = zc_inst.get_service_info(service_type, name)
                if not info:
                    return
                props = {}
                for k, v in (info.properties or {}).items():
                    key = k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)
                    val = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
                    props[key.lower()] = val
                bridge_id = props.get("bridgeid", "")
                friendly_name = (info.server or name or "").rstrip(".")
                for addr in info.addresses or []:
                    if len(addr) == 4:
                        _record(socket.inet_ntoa(addr), bridge_id, friendly_name, "mdns")
                        found_event.set()

            def add_service(self, zc_inst, service_type, name):
                self._handle(zc_inst, service_type, name)

            def update_service(self, zc_inst, service_type, name):
                self._handle(zc_inst, service_type, name)

            def remove_service(self, zc_inst, service_type, name):
                pass

        try:
            ServiceBrowser(zc, "_hue._tcp.local.", _HueListener())
            found_event.wait(timeout=timeout)
            # Brief extra window to gather any additional replies
            if found_event.is_set():
                time.sleep(0.2)
        finally:
            zc.close()
    except ImportError:
        warnings.append("zeroconf package not available; skipped mDNS discovery")
    except Exception as e:
        warnings.append(f"mDNS discovery error: {e}")

    # 2. Philips Hue cloud N-UPnP fallback (discovery.meethue.com)
    try:
        resp = requests.get("https://discovery.meethue.com", timeout=5)
        if resp.status_code == 429:
            warnings.append("meethue cloud discovery rate-limited (HTTP 429)")
        else:
            resp.raise_for_status()
            items = resp.json()
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        _record(
                            item.get("internalipaddress", ""),
                            item.get("id", ""),
                            "Philips Hue Bridge",
                            "meethue",
                        )
    except Exception as e:
        warnings.append(f"meethue discovery error: {e}")

    return {"bridges": list(by_ip.values()), "warnings": warnings}


def _startup_discover_bridge():
    global config
    res = discover_hue_bridges(timeout=2.5)
    bridges = res.get("bridges", [])
    if not bridges:
        return
    cur = get_config_snapshot()
    if cur["hue"].get("bridge_ip"):
        return
    ip = bridges[0]["ip"]
    cur["hue"]["bridge_ip"] = ip
    new_cfg = save_config(cur)
    with config_lock:
        config = new_cfg
    _set_status(last_event=f"Hue Bridge auto-discovered: {ip}")
    print(f"Auto-discovered Hue Bridge at {ip}")
    init_hue()


def pair_hue_bridge(bridge_ip, devicetype="dartshue#app"):
    """Attempt Hue Bridge link-button pairing and return pairing status."""
    payload = {"devicetype": devicetype}
    req_exc = getattr(requests, "RequestException", Exception)
    try:
        try:
            resp = requests.post(f"http://{bridge_ip}/api", json=payload, timeout=5)
        except req_exc:
            resp = requests.post(
                f"https://{bridge_ip}/api", json=payload, timeout=5, verify=False
            )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return {"paired": False, "waiting": False, "username": "", "error": str(e)}

    if isinstance(data, list) and data and isinstance(data[0], dict):
        item = data[0]
        success = item.get("success")
        if isinstance(success, dict) and success.get("username"):
            return {
                "paired": True,
                "waiting": False,
                "username": str(success["username"]),
                "error": "",
            }
        err = item.get("error")
        if isinstance(err, dict):
            if err.get("type") == 101:
                return {
                    "paired": False,
                    "waiting": True,
                    "username": "",
                    "error": "Link button not pressed",
                }
            return {
                "paired": False,
                "waiting": False,
                "username": "",
                "error": str(err.get("description") or "Unexpected response"),
            }

    return {"paired": False, "waiting": False, "username": "", "error": "Unexpected response"}


def set_light1(action):
    if not isinstance(action, dict) or not action.get("enabled"):
        return
    cfg = get_config_snapshot()
    light_id = cfg["hue"]["light_id"]
    xy = action.get("xy", [0.2695, 0.6253])
    with state_lock:
        current_hue = hue
    if current_hue is None:
        return
    try:
        current_hue.lights[light_id].color_xy = {
            "x": float(xy[0]),
            "y": float(xy[1]),
        }
    except Exception as e:
        _set_status(last_error=f"Light 1 error: {e}")
        print(f"Light 1 error: {e}")


def _put_light2_state(bridge_ip, user_token, light_id2, payload):
    url = f"http://{bridge_ip}/api/{user_token}/lights/{light_id2}/state"
    requests.put(url, json=payload, timeout=5)


def _run_blink(bridge_ip, user_token, light_id2, blink_count, blink_interval):
    for _ in range(blink_count):
        if stop_event.is_set():
            break
        try:
            _put_light2_state(bridge_ip, user_token, light_id2, {"on": False})
        except Exception as e:
            print(f"Light 2 blink off error: {e}")
        if stop_event.wait(blink_interval):
            break
        try:
            _put_light2_state(bridge_ip, user_token, light_id2, {"on": True})
        except Exception as e:
            print(f"Light 2 blink on error: {e}")
        if stop_event.wait(blink_interval):
            break


def set_light2(action, blink_count=0, blink_interval=0.5):
    if not isinstance(action, dict) or not action.get("enabled"):
        return
    cfg = get_config_snapshot()
    hue_cfg = cfg["hue"]
    bridge_ip = hue_cfg.get("bridge_ip", "")
    user_token = hue_cfg.get("user_token", "")
    light_id2 = hue_cfg.get("light_id2", 1)
    if not bridge_ip or not user_token:
        return

    mode = action.get("mode", "xy")
    bri = _clamp_int(action.get("bri"), 0, 254, 254)
    if mode == "off":
        payload = {"on": False}
    elif mode == "ct":
        payload = {
            "on": True,
            "bri": bri,
            "ct": _clamp_int(action.get("ct"), 153, 500, 250),
        }
    else:
        xy = action.get("xy", [0.2695, 0.6253])
        payload = {
            "on": True,
            "bri": bri,
            "xy": [float(xy[0]), float(xy[1])],
        }

    try:
        _put_light2_state(bridge_ip, user_token, light_id2, payload)
        if blink_count > 0 and mode != "off":
            t = threading.Thread(
                target=_run_blink,
                args=(bridge_ip, user_token, light_id2, blink_count, blink_interval),
                daemon=True,
            )
            t.start()
    except Exception as e:
        _set_status(last_error=f"Light 2 error: {e}")
        print(f"Light 2 error: {e}")


def apply_action(action_cfg):
    if not isinstance(action_cfg, dict):
        return
    set_light1(action_cfg.get("light1", {}))
    blink_count = _clamp_int(action_cfg.get("blink_count"), 0, 100, 0)
    blink_interval = _clamp_float(action_cfg.get("blink_interval"), 0.1, 10.0, 0.5)
    set_light2(
        action_cfg.get("light2", {}),
        blink_count=blink_count,
        blink_interval=blink_interval,
    )


def trigger_event(event_key):
    cfg = get_config_snapshot()
    event_cfg = cfg.get("events", {}).get(event_key)
    if event_cfg:
        apply_action(event_cfg)


def handle_live_data(data):
    """Callback function that processes Autodarts WebSocket messages."""
    global darts_sum
    print(data)
    event_data = data.get("data", {})
    if "turns" in event_data and event_data["turns"]:
        throws = event_data["turns"][0].get("throws", [])
        if throws:
            last_throw = throws[-1]
            seg_name = last_throw.get("segment", {}).get("name", "")
            pts = event_data["turns"][0].get("points", "")
            print(f"Dart Thrown: {seg_name} (Points: {pts})")

    if data.get("channel") == Channels.MATCHES:
        finished = event_data.get("gameFinished")
        if finished:
            _set_status(last_event="Game Finished")
            trigger_event("game_finished")

    if data.get("channel") == Channels.BOARDS:
        board_status = event_data.get("event")
        if board_status:
            _set_status(last_event=str(board_status))

        if board_status == "start":
            print("Status: Match started")
            match_id = event_data.get("id")
            with state_lock:
                active_client = client
            if active_client and match_id:
                active_client.subscribe(Channels.MATCHES, Channels.match_state(match_id))
                _set_status(match_id=str(match_id))
            trigger_event("match_start")

        elif board_status == BoardEvents.TAKEOUT_STARTED:
            print("Status: Player is pulling darts. DO NOT THROW!")
            trigger_event("takeout_started")

        elif board_status == BoardEvents.TAKEOUT_FINISHED:
            print("Status: Board is clear. READY TO THROW.")
            trigger_event("takeout_finished")

        elif board_status == BoardEvents.CALIBRATION_STARTED:
            print("Status: Board is calibrating...")
            trigger_event("calibration_started")

        elif board_status == BoardEvents.CALIBRATION_FINISHED:
            print("Status: Calibration finished...")
            trigger_event("calibration_finished")

        elif board_status == BoardEvents.BOARD_STARTED:
            print("Status: Detection engine is online.")
            trigger_event("board_started")

        elif board_status == BoardEvents.BOARD_STOPPED:
            print("Status: Detection engine is offline.")
            trigger_event("board_stopped")

        elif board_status == BoardEvents.MANUAL_RESET:
            print("Status: Manual reset.")
            trigger_event("manual_reset")

        elif board_status == "Throw detected":
            print("Throw detected.")
            throw_info = event_data.get("throw") or {}
            segment = throw_info.get("segment") or {}
            multiplier = int(segment.get("multiplier", 0))
            number = int(segment.get("number", 0))
            throw_number = event_data.get("throwNumber")

            if segment.get("name") == "Miss" or event_data.get("turnBusted"):
                trigger_event("miss_or_bust")

            if throw_number == 1:
                darts_sum = 0
            darts_sum += number * multiplier

            if throw_number == 3:
                trigger_event("third_dart")
                cfg = get_config_snapshot()
                rules = sorted(
                    cfg.get("score_rules", []),
                    key=lambda r: int(r.get("min_score", 0)),
                    reverse=True,
                )
                for rule in rules:
                    if darts_sum >= int(rule.get("min_score", 0)):
                        _set_status(last_event=f"3rd Dart: {darts_sum} ({rule.get('label', '')})")
                        apply_action(rule)
                        break


def _close_client_ws(active_client):
    if active_client and getattr(active_client, "ws", None):
        try:
            active_client.ws.close()
        except Exception:
            pass


def _on_tokens_refreshed(tokens):
    global config
    save_tokens(tokens)
    new_rt = str(tokens.get("refresh_token") or "").strip()
    if new_rt:
        cur = get_config_snapshot()
        if cur["autodarts"].get("refresh_token") != new_rt:
            cur["autodarts"]["refresh_token"] = new_rt
            new_cfg = save_config(cur)
            with config_lock:
                config = new_cfg


def autodarts_worker():
    global client
    while not stop_event.is_set():
        reconnect_event.clear()
        cfg = get_config_snapshot()
        ad_cfg = cfg["autodarts"]
        refresh_token = ad_cfg.get("refresh_token", "")
        client_id = ad_cfg.get("client_id", "autodarts-play") or "autodarts-play"
        preferred_board_id = ad_cfg.get("board_id", "")

        saved_tokens = load_tokens()
        if not refresh_token and not (saved_tokens and saved_tokens.get("refresh_token")):
            _set_status(
                autodarts_status="Not configured",
                ws_connected=False,
                board_id="",
                match_id="",
            )
            while not stop_event.is_set() and not reconnect_event.is_set():
                reconnect_event.wait(timeout=1.0)
            continue

        new_client = AutodartsClient(
            refresh_token=refresh_token,
            client_id=client_id,
            on_tokens_refreshed=_on_tokens_refreshed,
        )
        with state_lock:
            client = new_client

        if saved_tokens:
            new_client.load_tokens(saved_tokens)

        try:
            _set_status(autodarts_status="Connecting...", ws_connected=False)
            if not new_client.access_token or time.time() >= new_client.token_expiry:
                print("Refreshing Autodarts access token...")
                new_client.refresh_access_token()
                print("Autodarts access token obtained and saved.")
            else:
                print("Loaded valid tokens from file.")

            new_client.start_websocket(on_message_callback=handle_live_data)

            deadline = time.time() + 15.0
            while (
                not new_client.ws_is_connected()
                and time.time() < deadline
                and not stop_event.is_set()
                and not reconnect_event.is_set()
            ):
                time.sleep(0.2)

            if stop_event.is_set():
                _close_client_ws(new_client)
                break
            if reconnect_event.is_set():
                _close_client_ws(new_client)
                continue
            if not new_client.ws_is_connected():
                raise TimeoutError("Timed out waiting for Autodarts WebSocket connection")

            _set_status(autodarts_status="Connected", ws_connected=True, last_error="")

            boards = new_client.get_boards()
            selected_board = None
            if boards:
                if preferred_board_id:
                    for b in boards:
                        if str(b.get("id", "")) == preferred_board_id:
                            selected_board = b
                            break
                if selected_board is None:
                    selected_board = boards[0]
                b_id = selected_board["id"]
                new_client.subscribe(Channels.BOARDS, Channels.board_events(b_id))
                new_client.subscribe(Channels.BOARDS, f"{b_id}.matches")
                _set_status(board_id=str(b_id))

            matches = new_client.get_matches()
            if matches:
                match_id = matches[0]["id"]
                new_client.subscribe(Channels.MATCHES, Channels.match_state(match_id))
                _set_status(match_id=str(match_id))
            else:
                print("No running matches!")
                _set_status(match_id="")

            while (
                new_client.ws_is_connected()
                and not stop_event.is_set()
                and not reconnect_event.is_set()
            ):
                if time.time() >= new_client.token_expiry:
                    new_client.refresh_access_token()
                time.sleep(0.5)

            _close_client_ws(new_client)
            _set_status(ws_connected=False, autodarts_status="Disconnected")
        except Exception as e:
            print(f"API Error: {e}")
            _close_client_ws(new_client)
            _set_status(
                ws_connected=False,
                autodarts_status="Error",
                last_error=f"Autodarts error: {e}",
            )

        if not stop_event.is_set() and not reconnect_event.is_set():
            reconnect_event.wait(timeout=5.0)


HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DartsHue Configuration</title>
<style>
  :root {
    --bg: #0f1117;
    --card: #181c26;
    --card2: #202533;
    --border: #2c3347;
    --text: #e6e9f2;
    --muted: #9aa3b8;
    --accent: #3b82f6;
    --accent-hover: #2563eb;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  .container {
    max-width: 1080px;
    margin: 0 auto;
    padding: 20px 16px 64px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-bottom: 18px;
  }
  h1 {
    margin: 0;
    font-size: 1.5rem;
    letter-spacing: -0.02em;
  }
  .subtitle {
    color: var(--muted);
    font-size: 0.9rem;
    margin-top: 2px;
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  button {
    background: var(--card2);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 14px;
    font-size: 0.875rem;
    font-weight: 500;
    cursor: pointer;
    transition: background 0.15s, border-color 0.15s;
  }
  button:hover { background: #2a3142; border-color: #3d4661; }
  button.primary {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }
  button.primary:hover { background: var(--accent-hover); }
  button.danger {
    color: #fca5a5;
    border-color: #7f1d1d;
  }
  button.danger:hover { background: #450a0a; }
  button.small { padding: 5px 10px; font-size: 0.8rem; }

  .status-bar {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 12px 16px;
    margin-bottom: 18px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .pills {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: var(--card2);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 0.82rem;
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--muted);
  }
  .dot.ok { background: var(--ok); }
  .dot.warn { background: var(--warn); }
  .dot.err { background: var(--err); }

  .grid-2 {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    gap: 16px;
    margin-bottom: 16px;
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
    margin-bottom: 16px;
  }
  .card h2 {
    margin: 0 0 12px;
    font-size: 1.08rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .field {
    margin-bottom: 11px;
  }
  .field label {
    display: block;
    font-size: 0.8rem;
    color: var(--muted);
    margin-bottom: 4px;
  }
  .input-row {
    display: flex;
    gap: 6px;
    align-items: center;
  }
  input[type="text"],
  input[type="password"],
  input[type="number"],
  select {
    width: 100%;
    background: var(--bg);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 7px 10px;
    font-size: 0.88rem;
  }
  input:focus, select:focus {
    outline: none;
    border-color: var(--accent);
  }
  input[type="color"] {
    width: 38px;
    height: 32px;
    padding: 2px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    cursor: pointer;
    flex-shrink: 0;
  }
  input[type="range"] {
    accent-color: var(--accent);
  }
  .note {
    font-size: 0.78rem;
    color: var(--muted);
    margin-top: 4px;
  }
  .lights-list {
    margin-top: 10px;
    padding: 10px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    font-size: 0.82rem;
    display: none;
  }
  .event-row {
    background: var(--card2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px;
    margin-bottom: 10px;
  }
  .event-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
  }
  .event-title {
    font-weight: 600;
    font-size: 0.95rem;
  }
  .event-cols {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
    gap: 12px;
  }
  .light-box {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
  }
  .light-box-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
    font-size: 0.84rem;
    font-weight: 600;
  }
  .inline-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(85px, 1fr));
    gap: 8px;
    align-items: end;
  }
  .checkbox-label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 0.82rem;
    cursor: pointer;
    color: var(--text);
  }
  .blink-row {
    margin-top: 10px;
    padding-top: 10px;
    border-top: 1px dashed var(--border);
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
  }
  .blink-row .field { margin-bottom: 0; width: 150px; }
  .toast {
    position: fixed;
    right: 20px;
    bottom: 20px;
    background: #1e293b;
    color: #fff;
    border: 1px solid var(--border);
    border-left: 4px solid var(--accent);
    border-radius: 8px;
    padding: 10px 16px;
    font-size: 0.88rem;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4);
    opacity: 0;
    transform: translateY(10px);
    transition: opacity 0.2s, transform 0.2s;
    pointer-events: none;
    z-index: 100;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
  .toast.ok { border-left-color: var(--ok); }
  .toast.err { border-left-color: var(--err); }
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>DartsHue Configuration</h1>
      <div class="subtitle">Configure Hue Bridge, Autodarts credentials, and light reactions for main.py</div>
    </div>
    <div class="actions">
      <button type="button" onclick="resetDefaults()">Reset Light Defaults</button>
      <button type="button" class="primary" onclick="saveAll()">Save Configuration</button>
    </div>
  </header>

  <div class="status-bar">
    <div class="pills">
      <span class="pill"><span id="dot-hue" class="dot"></span> Hue: <strong id="st-hue">...</strong></span>
      <span class="pill"><span id="dot-ad" class="dot"></span> Autodarts: <strong id="st-ad">...</strong></span>
      <span class="pill">Board: <strong id="st-board">-</strong></span>
      <span class="pill">Match: <strong id="st-match">-</strong></span>
      <span class="pill">Last Event: <strong id="st-event">-</strong></span>
    </div>
    <div class="actions">
      <button type="button" class="small" onclick="reconnectAll()">Reconnect</button>
      <button type="button" class="small danger" onclick="clearTokens()">Clear Tokens</button>
    </div>
  </div>
  <div id="st-error" class="note" style="color:#fca5a5;margin-bottom:12px;display:none;"></div>

  <div class="grid-2">
    <div class="card">
      <h2>
        <span>Hue Bridge</span>
        <button type="button" class="small" onclick="discoverLights()">Discover Lights</button>
      </h2>
      <div class="field">
        <label for="hue_bridge_ip">Bridge IP</label>
        <div class="input-row">
          <input id="hue_bridge_ip" type="text" placeholder="e.g. 192.168.1.50">
          <button type="button" class="small" onclick="discoverBridges()">Discover Bridge</button>
        </div>
      </div>
      <div id="bridges-result" class="lights-list" style="margin-bottom:10px;"></div>
      <div class="field">
        <label for="hue_user_token">User Token (App Key)</label>
        <div class="input-row">
          <input id="hue_user_token" type="password">
          <button type="button" class="small" onclick="toggleSecret('hue_user_token', this)">Show</button>
          <button type="button" id="btn-pair" class="small primary" onclick="togglePairBridge()">Pair Bridge</button>
        </div>
      </div>
      <div id="pair-status" class="lights-list" style="margin-bottom:10px;"></div>
      <div class="inline-grid">
        <div class="field">
          <label for="hue_light_id">Light 1 Index (v2)</label>
          <input id="hue_light_id" type="number" min="0" step="1">
        </div>
        <div class="field">
          <label for="hue_light_id2">Light 2 ID (v1)</label>
          <input id="hue_light_id2" type="number" min="0" step="1">
        </div>
      </div>
      <div id="lights-result" class="lights-list"></div>
    </div>

    <div class="card">
      <h2>Autodarts &amp; Web Server</h2>
      <div class="field">
        <label for="ad_refresh_token">Refresh Token</label>
        <div class="input-row">
          <input id="ad_refresh_token" type="password" placeholder="Paste Autodarts refresh_token">
          <button type="button" class="small" onclick="toggleSecret('ad_refresh_token', this)">Show</button>
        </div>
        <div class="note">Rotated automatically whenever a new access token is issued.</div>
      </div>
      <div class="field">
        <label for="ad_client_id">Client ID</label>
        <input id="ad_client_id" type="text" placeholder="autodarts-play">
      </div>
      <div class="field">
        <label for="ad_board_id">Board ID (optional, defaults to first board)</label>
        <input id="ad_board_id" type="text" placeholder="Leave blank for first board">
      </div>
      <div class="inline-grid">
        <div class="field">
          <label for="srv_host">Web Host</label>
          <input id="srv_host" type="text">
        </div>
        <div class="field">
          <label for="srv_port">Web Port</label>
          <input id="srv_port" type="number" min="1" max="65535">
        </div>
      </div>
      <div class="note">Changing Web Host or Port takes effect after restarting main.py.</div>
    </div>
  </div>

  <div class="card">
    <h2>Board &amp; Match Events</h2>
    <div id="events-container"></div>
  </div>

  <div class="card">
    <h2>
      <span>3rd-Dart Score Rules</span>
      <button type="button" class="small primary" onclick="addScoreRule()">+ Add Score Rule</button>
    </h2>
    <div class="note" style="margin-bottom:10px;">Evaluated on the 3rd dart from highest Min Score to lowest (first match wins).</div>
    <div id="rules-container"></div>
  </div>

  <div class="actions" style="justify-content:flex-end;">
    <button type="button" onclick="resetDefaults()">Reset Light Defaults</button>
    <button type="button" class="primary" onclick="saveAll()">Save Configuration</button>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let currentConfig = null;

function showToast(msg, kind) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast show " + (kind || "");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.className = "toast"; }, 3200);
}

function toggleSecret(id, btn) {
  const inp = document.getElementById(id);
  if (inp.type === "password") {
    inp.type = "text";
    btn.textContent = "Hide";
  } else {
    inp.type = "password";
    btn.textContent = "Show";
  }
}

// sRGB hex <-> CIE 1931 xy helpers (Wide RGB D65)
function hexToXy(hex) {
  const r8 = parseInt(hex.slice(1, 3), 16) / 255;
  const g8 = parseInt(hex.slice(3, 5), 16) / 255;
  const b8 = parseInt(hex.slice(5, 7), 16) / 255;
  const lin = (c) => (c > 0.04045 ? Math.pow((c + 0.055) / 1.055, 2.4) : c / 12.92);
  const r = lin(r8), g = lin(g8), b = lin(b8);
  const X = r * 0.664511 + g * 0.154324 + b * 0.162028;
  const Y = r * 0.283881 + g * 0.668433 + b * 0.047685;
  const Z = r * 0.000088 + g * 0.072310 + b * 0.986039;
  const sum = X + Y + Z;
  if (sum === 0) return [0.3127, 0.3290];
  return [Number((X / sum).toFixed(4)), Number((Y / sum).toFixed(4))];
}

function xyToHex(x, y) {
  const z = 1.0 - x - y;
  const Y = 1.0;
  const X = (y > 0) ? (Y / y) * x : 0;
  const Z = (y > 0) ? (Y / y) * z : 0;
  let r = X * 1.656492 - Y * 0.354851 - Z * 0.255038;
  let g = -X * 0.707196 + Y * 1.655397 + Z * 0.036152;
  let b = X * 0.051713 - Y * 0.121364 + Z * 1.011530;
  const maxC = Math.max(r, g, b, 1);
  r = Math.max(0, r / maxC);
  g = Math.max(0, g / maxC);
  b = Math.max(0, b / maxC);
  const gamma = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055);
  const toByte = (c) => Math.max(0, Math.min(255, Math.round(gamma(c) * 255))).toString(16).padStart(2, "0");
  return "#" + toByte(r) + toByte(g) + toByte(b);
}

function buildLight1Box(prefix, l1) {
  const hex = xyToHex(l1.xy[0], l1.xy[1]);
  return `
    <div class="light-box">
      <div class="light-box-head">
        <span>Light 1 (Hue v2)</span>
        <label class="checkbox-label">
          <input type="checkbox" id="${prefix}_l1_en" ${l1.enabled ? "checked" : ""}> Enabled
        </label>
      </div>
      <div class="inline-grid">
        <div class="field" style="margin:0;">
          <label>Color</label>
          <input type="color" id="${prefix}_l1_col" value="${hex}" oninput="syncColorToXy('${prefix}_l1')">
        </div>
        <div class="field" style="margin:0;">
          <label>X</label>
          <input type="number" id="${prefix}_l1_x" min="0" max="1" step="0.0001" value="${l1.xy[0]}" oninput="syncXyToColor('${prefix}_l1')">
        </div>
        <div class="field" style="margin:0;">
          <label>Y</label>
          <input type="number" id="${prefix}_l1_y" min="0" max="1" step="0.0001" value="${l1.xy[1]}" oninput="syncXyToColor('${prefix}_l1')">
        </div>
      </div>
    </div>`;
}

function buildLight2Box(prefix, l2) {
  const hex = xyToHex(l2.xy[0], l2.xy[1]);
  return `
    <div class="light-box">
      <div class="light-box-head">
        <span>Light 2 (Hue v1 REST)</span>
        <label class="checkbox-label">
          <input type="checkbox" id="${prefix}_l2_en" ${l2.enabled ? "checked" : ""}> Enabled
        </label>
      </div>
      <div class="inline-grid" style="margin-bottom:8px;">
        <div class="field" style="margin:0;">
          <label>Mode</label>
          <select id="${prefix}_l2_mode" onchange="toggleL2Mode('${prefix}')">
            <option value="xy" ${l2.mode === "xy" ? "selected" : ""}>Color (xy)</option>
            <option value="ct" ${l2.mode === "ct" ? "selected" : ""}>White (ct)</option>
            <option value="off" ${l2.mode === "off" ? "selected" : ""}>Turn Off</option>
          </select>
        </div>
        <div class="field" style="margin:0;">
          <label>Brightness (0-254)</label>
          <input type="number" id="${prefix}_l2_bri" min="0" max="254" step="1" value="${l2.bri}">
        </div>
      </div>
      <div id="${prefix}_l2_xy_wrap" class="inline-grid" style="display:${l2.mode === "xy" ? "grid" : "none"};">
        <div class="field" style="margin:0;">
          <label>Color</label>
          <input type="color" id="${prefix}_l2_col" value="${hex}" oninput="syncColorToXy('${prefix}_l2')">
        </div>
        <div class="field" style="margin:0;">
          <label>X</label>
          <input type="number" id="${prefix}_l2_x" min="0" max="1" step="0.0001" value="${l2.xy[0]}" oninput="syncXyToColor('${prefix}_l2')">
        </div>
        <div class="field" style="margin:0;">
          <label>Y</label>
          <input type="number" id="${prefix}_l2_y" min="0" max="1" step="0.0001" value="${l2.xy[1]}" oninput="syncXyToColor('${prefix}_l2')">
        </div>
      </div>
      <div id="${prefix}_l2_ct_wrap" style="display:${l2.mode === "ct" ? "block" : "none"};">
        <label style="font-size:0.8rem;color:var(--muted);">Color Temp Mirek (153 Cool - 500 Warm): <strong id="${prefix}_l2_ct_val">${l2.ct}</strong></label>
        <input type="range" id="${prefix}_l2_ct" min="153" max="500" step="1" value="${l2.ct}" style="width:100%;" oninput="document.getElementById('${prefix}_l2_ct_val').textContent=this.value">
      </div>
    </div>`;
}

function syncColorToXy(baseId) {
  const hex = document.getElementById(baseId + "_col").value;
  const xy = hexToXy(hex);
  document.getElementById(baseId + "_x").value = xy[0];
  document.getElementById(baseId + "_y").value = xy[1];
}

function syncXyToColor(baseId) {
  const x = parseFloat(document.getElementById(baseId + "_x").value) || 0;
  const y = parseFloat(document.getElementById(baseId + "_y").value) || 0.0001;
  document.getElementById(baseId + "_col").value = xyToHex(x, y);
}

function toggleL2Mode(prefix) {
  const mode = document.getElementById(prefix + "_l2_mode").value;
  document.getElementById(prefix + "_l2_xy_wrap").style.display = (mode === "xy") ? "grid" : "none";
  document.getElementById(prefix + "_l2_ct_wrap").style.display = (mode === "ct") ? "block" : "none";
}

function readActionFromDom(prefix, hasBlink) {
  const action = {
    light1: {
      enabled: document.getElementById(prefix + "_l1_en").checked,
      xy: [
        parseFloat(document.getElementById(prefix + "_l1_x").value) || 0,
        parseFloat(document.getElementById(prefix + "_l1_y").value) || 0,
      ],
    },
    light2: {
      enabled: document.getElementById(prefix + "_l2_en").checked,
      mode: document.getElementById(prefix + "_l2_mode").value,
      bri: parseInt(document.getElementById(prefix + "_l2_bri").value, 10) || 0,
      xy: [
        parseFloat(document.getElementById(prefix + "_l2_x").value) || 0,
        parseFloat(document.getElementById(prefix + "_l2_y").value) || 0,
      ],
      ct: parseInt(document.getElementById(prefix + "_l2_ct").value, 10) || 250,
    },
  };
  if (hasBlink) {
    action.blink_count = parseInt(document.getElementById(prefix + "_blink_count").value, 10) || 0;
    action.blink_interval = parseFloat(document.getElementById(prefix + "_blink_interval").value) || 0.5;
  }
  return action;
}

function renderEvents() {
  const container = document.getElementById("events-container");
  container.innerHTML = "";
  for (const [key, ev] of Object.entries(currentConfig.events)) {
    const prefix = "ev_" + key;
    const isFinish = (key === "game_finished");
    const blinkHtml = isFinish ? `
      <div class="blink-row">
        <div class="field">
          <label>Blink Count</label>
          <input type="number" id="${prefix}_blink_count" min="0" max="100" step="1" value="${ev.blink_count ?? 20}">
        </div>
        <div class="field">
          <label>Blink Interval (sec)</label>
          <input type="number" id="${prefix}_blink_interval" min="0.1" max="10" step="0.1" value="${ev.blink_interval ?? 0.5}">
        </div>
      </div>` : "";
    const row = document.createElement("div");
    row.className = "event-row";
    row.innerHTML = `
      <div class="event-head">
        <span class="event-title">${escapeHtml(ev.label)} <span class="note">(${escapeHtml(key)})</span></span>
        <button type="button" class="small" onclick="testAction('${prefix}', ${isFinish})">Test</button>
      </div>
      <div class="event-cols">
        ${buildLight1Box(prefix, ev.light1)}
        ${buildLight2Box(prefix, ev.light2)}
      </div>
      ${blinkHtml}`;
    container.appendChild(row);
  }
}

function renderRules() {
  const container = document.getElementById("rules-container");
  container.innerHTML = "";
  currentConfig.score_rules.forEach((rule, idx) => {
    const prefix = "rule_" + idx;
    const row = document.createElement("div");
    row.className = "event-row";
    row.innerHTML = `
      <div class="event-head">
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
          <input type="text" id="${prefix}_label" value="${escapeAttr(rule.label)}" placeholder="Label" style="width:160px;">
          <label class="note" style="margin:0;">Min Score:</label>
          <input type="number" id="${prefix}_min_score" min="0" max="180" step="1" value="${rule.min_score}" style="width:90px;">
        </div>
        <div class="actions">
          <button type="button" class="small" onclick="testAction('${prefix}', false)">Test</button>
          <button type="button" class="small danger" onclick="deleteScoreRule(${idx})">Delete</button>
        </div>
      </div>
      <div class="event-cols">
        ${buildLight1Box(prefix, rule.light1)}
        ${buildLight2Box(prefix, rule.light2)}
      </div>`;
    container.appendChild(row);
  });
}

function syncRulesFromDom() {
  if (!currentConfig) return;
  currentConfig.score_rules = currentConfig.score_rules.map((rule, idx) => {
    const prefix = "rule_" + idx;
    const labelEl = document.getElementById(prefix + "_label");
    if (!labelEl) return rule;
    const act = readActionFromDom(prefix, false);
    return {
      label: labelEl.value.trim() || "Rule",
      min_score: parseInt(document.getElementById(prefix + "_min_score").value, 10) || 0,
      light1: act.light1,
      light2: act.light2,
    };
  });
}

function addScoreRule() {
  syncRulesFromDom();
  currentConfig.score_rules.push({
    label: "New Score Rule",
    min_score: 60,
    light1: { enabled: false, xy: [0.2695, 0.6253] },
    light2: { enabled: true, mode: "xy", bri: 254, xy: [0.2695, 0.6253], ct: 250 },
  });
  renderRules();
}

function deleteScoreRule(idx) {
  syncRulesFromDom();
  currentConfig.score_rules.splice(idx, 1);
  renderRules();
}

let loadedRefreshToken = "";

function populateForm(cfg) {
  currentConfig = cfg;
  document.getElementById("hue_bridge_ip").value = cfg.hue.bridge_ip || "";
  document.getElementById("hue_user_token").value = cfg.hue.user_token || "";
  document.getElementById("hue_light_id").value = cfg.hue.light_id ?? 0;
  document.getElementById("hue_light_id2").value = cfg.hue.light_id2 ?? 1;

  loadedRefreshToken = cfg.autodarts.refresh_token || "";
  document.getElementById("ad_refresh_token").value = loadedRefreshToken;
  document.getElementById("ad_client_id").value = cfg.autodarts.client_id || "autodarts-play";
  document.getElementById("ad_board_id").value = cfg.autodarts.board_id || "";

  document.getElementById("srv_host").value = cfg.server.host || "0.0.0.0";
  document.getElementById("srv_port").value = cfg.server.port ?? 8080;

  renderEvents();
  renderRules();
}

function collectPayload() {
  syncRulesFromDom();
  const eventsOut = {};
  for (const [key, ev] of Object.entries(currentConfig.events)) {
    const prefix = "ev_" + key;
    const act = readActionFromDom(prefix, key === "game_finished");
    eventsOut[key] = Object.assign({ label: ev.label }, act);
  }
  const adPayload = {
    client_id: document.getElementById("ad_client_id").value.trim() || "autodarts-play",
    board_id: document.getElementById("ad_board_id").value.trim(),
  };
  const currentRefreshToken = document.getElementById("ad_refresh_token").value.trim();
  if (currentRefreshToken !== loadedRefreshToken) {
    adPayload.refresh_token = currentRefreshToken;
  }
  return {
    server: {
      host: document.getElementById("srv_host").value.trim() || "0.0.0.0",
      port: parseInt(document.getElementById("srv_port").value, 10) || 8080,
    },
    hue: {
      bridge_ip: document.getElementById("hue_bridge_ip").value.trim(),
      user_token: document.getElementById("hue_user_token").value.trim(),
      light_id: parseInt(document.getElementById("hue_light_id").value, 10) || 0,
      light_id2: parseInt(document.getElementById("hue_light_id2").value, 10) || 0,
    },
    autodarts: adPayload,
    events: eventsOut,
    score_rules: currentConfig.score_rules,
  };
}

async function saveAll() {
  try {
    const res = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectPayload()),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Save failed");
    populateForm(data.config);
    refreshStatus();
    if (data.restart_server_required) {
      showToast("Saved! Restart main.py for Web Host/Port changes.", "ok");
    } else {
      showToast("Configuration saved and applied.", "ok");
    }
  } catch (e) {
    showToast("Save error: " + e.message, "err");
  }
}

async function testAction(prefix, hasBlink) {
  try {
    const payload = readActionFromDom(prefix, hasBlink);
    const res = await fetch("/api/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Test failed");
    showToast("Light test sent.", "ok");
  } catch (e) {
    showToast("Test error: " + e.message, "err");
  }
}

function useBridgeIp(ip) {
  document.getElementById("hue_bridge_ip").value = ip;
  showToast("Bridge IP set to " + ip + ". Click Save Configuration to apply.", "ok");
}

async function discoverBridges() {
  const box = document.getElementById("bridges-result");
  box.style.display = "block";
  box.textContent = "Searching for Hue Bridges on network...";
  try {
    const res = await fetch("/api/hue/discover");
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Discovery failed");
    const bridges = data.bridges || [];
    const warnings = data.warnings || [];
    let html = "";
    if (bridges.length) {
      if (bridges.length === 1) {
        document.getElementById("hue_bridge_ip").value = bridges[0].ip;
        showToast("Found Hue Bridge at " + bridges[0].ip, "ok");
      }
      html += bridges.map(b => {
        const meta = [b.id ? "ID: " + escapeHtml(b.id) : "", b.source ? escapeHtml(b.source) : ""].filter(Boolean).join(" • ");
        return `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;">` +
          `<span><strong>${escapeHtml(b.ip)}</strong>${meta ? " <span class='note'>(" + meta + ")</span>" : ""}</span>` +
          `<button type="button" class="small" onclick="useBridgeIp('${escapeAttr(b.ip)}')">Use</button></div>`;
      }).join("");
    } else {
      html += "<div>No Hue Bridges found.</div>";
    }
    if (warnings.length) {
      html += "<div class='note' style='color:#fbbf24;margin-top:4px;'>" + warnings.map(escapeHtml).join(" | ") + "</div>";
    }
    box.innerHTML = html;
  } catch (e) {
    box.textContent = "Bridge discovery error: " + e.message;
  }
}

let pairTimer = null;
let pairCountdownTimer = null;

function stopPairing(message, kind) {
  if (pairTimer) {
    clearInterval(pairTimer);
    pairTimer = null;
  }
  if (pairCountdownTimer) {
    clearInterval(pairCountdownTimer);
    pairCountdownTimer = null;
  }
  const btn = document.getElementById("btn-pair");
  if (btn) btn.textContent = "Pair Bridge";
  const box = document.getElementById("pair-status");
  if (box && message) {
    box.style.display = "block";
    box.style.color = kind === "ok" ? "var(--ok)" : (kind === "err" ? "#fca5a5" : "var(--text)");
    box.textContent = message;
  }
}

async function pollPairBridge(bridgeIp) {
  try {
    const res = await fetch("/api/hue/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bridge_ip: bridgeIp }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      stopPairing("Pairing error: " + (data.error || "Failed"), "err");
      showToast("Pairing error: " + (data.error || "Failed"), "err");
      return;
    }
    if (data.paired) {
      stopPairing("Paired! App key saved and Hue Bridge connected.", "ok");
      document.getElementById("hue_user_token").value = data.username || "";
      if (data.config) {
        currentConfig = data.config;
      }
      showToast("Hue Bridge paired successfully!", "ok");
      refreshStatus();
      discoverLights();
    }
  } catch (e) {
    stopPairing("Pairing error: " + e.message, "err");
  }
}

function togglePairBridge() {
  if (pairTimer) {
    stopPairing("Pairing cancelled.", "");
    return;
  }
  const bridgeIp = document.getElementById("hue_bridge_ip").value.trim();
  if (!bridgeIp) {
    showToast("Enter or discover a Hue Bridge IP first.", "err");
    return;
  }
  const btn = document.getElementById("btn-pair");
  const box = document.getElementById("pair-status");
  let remaining = 30;
  btn.textContent = "Cancel Pairing";
  box.style.display = "block";
  box.style.color = "#fbbf24";
  box.textContent = `Press the link button on your Hue Bridge (${remaining}s)...`;

  pairCountdownTimer = setInterval(() => {
    remaining -= 1;
    if (remaining <= 0) {
      stopPairing("Pairing timed out. Press the bridge button and try again.", "err");
      return;
    }
    if (pairTimer) {
      box.textContent = `Press the link button on your Hue Bridge (${remaining}s)...`;
    }
  }, 1000);

  pollPairBridge(bridgeIp);
  pairTimer = setInterval(() => pollPairBridge(bridgeIp), 2000);
}

async function discoverLights() {
  const box = document.getElementById("lights-result");
  box.style.display = "block";
  box.textContent = "Querying Hue Bridge...";
  try {
    const res = await fetch("/api/hue/lights");
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Discovery failed");
    let html = "";
    html += "<div><strong>v2 Lights (Light 1 Index):</strong> " +
      (data.v2.length ? data.v2.map(l => `[${l.index}] ${escapeHtml(l.name)}`).join(", ") : "None found") +
      "</div>";
    html += "<div style='margin-top:4px;'><strong>v1 Lights (Light 2 ID):</strong> " +
      (data.v1.length ? data.v1.map(l => `[${escapeHtml(l.id)}] ${escapeHtml(l.name)}`).join(", ") : "None found") +
      "</div>";
    box.innerHTML = html;
  } catch (e) {
    box.textContent = "Discovery error: " + e.message;
  }
}

async function reconnectAll() {
  try {
    const res = await fetch("/api/reconnect", { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Reconnect failed");
    showToast("Reconnect triggered.", "ok");
    setTimeout(refreshStatus, 600);
  } catch (e) {
    showToast("Reconnect error: " + e.message, "err");
  }
}

async function clearTokens() {
  if (!confirm("Delete saved Autodarts tokens and re-authenticate?")) return;
  try {
    const res = await fetch("/api/clear-tokens", { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Clear failed");
    showToast("Tokens cleared and reconnect triggered.", "ok");
    setTimeout(refreshStatus, 600);
  } catch (e) {
    showToast("Clear tokens error: " + e.message, "err");
  }
}

async function resetDefaults() {
  if (!confirm("Reset all event and score-rule light settings to defaults? (Credentials are kept)")) return;
  try {
    const res = await fetch("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ full: false }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "Reset failed");
    populateForm(data.config);
    showToast("Light settings reset to defaults.", "ok");
  } catch (e) {
    showToast("Reset error: " + e.message, "err");
  }
}

async function refreshStatus() {
  try {
    const res = await fetch("/api/status");
    const st = await res.json();
    document.getElementById("st-hue").textContent = st.hue_connected ? "Connected" : "Disconnected";
    document.getElementById("dot-hue").className = "dot " + (st.hue_connected ? "ok" : "err");
    document.getElementById("st-ad").textContent = st.autodarts_status || "Unknown";
    document.getElementById("dot-ad").className = "dot " + (st.ws_connected ? "ok" : (st.autodarts_status === "Not configured" ? "warn" : "err"));
    document.getElementById("st-board").textContent = st.board_id || "-";
    document.getElementById("st-match").textContent = st.match_id || "-";
    document.getElementById("st-event").textContent = st.last_event || "-";
    const errEl = document.getElementById("st-error");
    if (st.last_error) {
      errEl.textContent = "Last Error: " + st.last_error;
      errEl.style.display = "block";
    } else {
      errEl.style.display = "none";
    }
  } catch (_) {}
}

function escapeHtml(str) {
  return String(str).replace(/[&<>"']/g, s => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[s]));
}
function escapeAttr(str) {
  return escapeHtml(str);
}

async function init() {
  try {
    const res = await fetch("/api/config");
    const cfg = await res.json();
    populateForm(cfg);
  } catch (e) {
    showToast("Failed to load config: " + e.message, "err");
  }
  refreshStatus();
  setInterval(refreshStatus, 5000);
}

init();
</script>
</body>
</html>
"""


def _remove_stale_tokens():
    if os.path.exists(TOKEN_FILE):
        try:
            os.remove(TOKEN_FILE)
        except Exception as e:
            print(f"Error removing stale token file: {e}")


class ConfigHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Suppress noisy status-polling logs while keeping error logs visible
        if args and "/api/status" in str(args[0]):
            return
        super().log_message(format, *args)

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._send_cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._send_html(200, HTML_PAGE)
            return

        if path == "/api/config":
            self._send_json(200, get_config_snapshot())
            return

        if path == "/api/status":
            with state_lock:
                st = dict(status)
                active_client = client
            if active_client:
                try:
                    st["ws_connected"] = bool(active_client.ws_is_connected())
                except Exception:
                    st["ws_connected"] = False
            self._send_json(200, st)
            return

        if path == "/api/hue/discover":
            result = discover_hue_bridges()
            self._send_json(
                200,
                {
                    "ok": True,
                    "bridges": result["bridges"],
                    "warnings": result["warnings"],
                },
            )
            return

        if path == "/api/hue/lights":
            cfg = get_config_snapshot()
            hue_cfg = cfg["hue"]
            bridge_ip = hue_cfg.get("bridge_ip", "")
            user_token = hue_cfg.get("user_token", "")
            if not bridge_ip or not user_token:
                self._send_json(400, {"ok": False, "error": "Hue Bridge IP and User Token are required."})
                return

            v2_list = []
            v1_list = []
            with state_lock:
                current_hue = hue
            if current_hue is None:
                init_hue()
                with state_lock:
                    current_hue = hue

            if current_hue is not None:
                try:
                    for idx, light in enumerate(current_hue.lights):
                        meta = getattr(light, "metadata", None) or {}
                        name = meta.get("name") if isinstance(meta, dict) else str(meta)
                        v2_list.append({"index": idx, "name": name or f"Light {idx}"})
                except Exception as e:
                    print(f"Hue v2 light discovery error: {e}")

            try:
                v1_url = f"http://{bridge_ip}/api/{user_token}/lights"
                resp = requests.get(v1_url, timeout=5)
                resp.raise_for_status()
                v1_data = resp.json()
                if isinstance(v1_data, dict):
                    for lid, info in v1_data.items():
                        name = info.get("name", f"Light {lid}") if isinstance(info, dict) else str(lid)
                        v1_list.append({"id": str(lid), "name": name})
            except Exception as e:
                print(f"Hue v1 light discovery error: {e}")

            self._send_json(200, {"ok": True, "v2": v2_list, "v1": v1_list})
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        global config
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json_body()
        except Exception as e:
            self._send_json(400, {"ok": False, "error": f"Invalid JSON: {e}"})
            return

        if path == "/api/config":
            old_cfg = get_config_snapshot()
            if isinstance(body, dict):
                ad_body = body.get("autodarts")
                if not isinstance(ad_body, dict):
                    ad_body = {}
                    body["autodarts"] = ad_body
                if "refresh_token" not in ad_body:
                    ad_body["refresh_token"] = old_cfg["autodarts"].get("refresh_token", "")
            new_cfg = save_config(body)
            with config_lock:
                config = new_cfg

            hue_changed = new_cfg["hue"] != old_cfg["hue"]
            ad_changed = new_cfg["autodarts"] != old_cfg["autodarts"]
            server_changed = new_cfg["server"] != old_cfg["server"]

            if hue_changed:
                init_hue()
            if new_cfg["autodarts"]["refresh_token"] != old_cfg["autodarts"]["refresh_token"]:
                _remove_stale_tokens()
            if ad_changed:
                reconnect_event.set()

            self._send_json(
                200,
                {
                    "ok": True,
                    "config": new_cfg,
                    "restart_server_required": server_changed,
                },
            )
            return

        if path == "/api/autodarts/token":
            refresh_token = str(body.get("refresh_token") or "").strip()
            if not refresh_token:
                self._send_json(400, {"ok": False, "error": "refresh_token is required."})
                return
            client_id = str(body.get("client_id") or "").strip()

            cur = get_config_snapshot()
            cur["autodarts"]["refresh_token"] = refresh_token
            if client_id:
                cur["autodarts"]["client_id"] = client_id
            new_cfg = save_config(cur)
            with config_lock:
                config = new_cfg

            _remove_stale_tokens()
            _set_status(last_event="Refresh token updated via extension")
            reconnect_event.set()
            self._send_json(
                200,
                {"ok": True, "message": "Refresh token saved and reconnect triggered."},
            )
            return

        if path == "/api/hue/pair":
            bridge_ip = str(
                body.get("bridge_ip") or get_config_snapshot()["hue"].get("bridge_ip") or ""
            ).strip()
            if not bridge_ip:
                self._send_json(
                    400,
                    {
                        "ok": False,
                        "paired": False,
                        "error": "Enter or discover a Hue Bridge IP first.",
                    },
                )
                return

            result = pair_hue_bridge(bridge_ip)
            if result["paired"]:
                cur = get_config_snapshot()
                cur["hue"]["bridge_ip"] = bridge_ip
                cur["hue"]["user_token"] = result["username"]
                new_cfg = save_config(cur)
                with config_lock:
                    config = new_cfg
                _set_status(last_event="Hue Bridge paired")
                init_hue()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "paired": True,
                        "username": result["username"],
                        "config": new_cfg,
                    },
                )
                return

            if result["waiting"]:
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "paired": False,
                        "waiting": True,
                        "message": "Press the link button on your Philips Hue Bridge...",
                    },
                )
                return

            self._send_json(
                502,
                {"ok": False, "paired": False, "error": result["error"]},
            )
            return

        if path == "/api/test":
            if "event" in body:
                trigger_event(body["event"])
                self._send_json(200, {"ok": True})
                return
            if "light1" in body or "light2" in body:
                apply_action(body)
                self._send_json(200, {"ok": True})
                return
            self._send_json(400, {"ok": False, "error": "Provide 'event' or 'light1'/'light2' action."})
            return

        if path == "/api/reconnect":
            init_hue()
            reconnect_event.set()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/clear-tokens":
            if os.path.exists(TOKEN_FILE):
                try:
                    os.remove(TOKEN_FILE)
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e)})
                    return
            reconnect_event.set()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/reset":
            defaults = get_default_config()
            if body.get("full"):
                new_cfg = save_config(defaults)
            else:
                cur = get_config_snapshot()
                cur["events"] = defaults["events"]
                cur["score_rules"] = defaults["score_rules"]
                new_cfg = save_config(cur)
            with config_lock:
                config = new_cfg
            self._send_json(200, {"ok": True, "config": new_cfg})
            return

        self._send_json(404, {"ok": False, "error": "Not found"})


def main():
    global config, TOKEN_FILE, CONFIG_FILE
    load_dotenv()
    TOKEN_FILE = os.getenv("TOKEN_FILE") or TOKEN_FILE
    CONFIG_FILE = os.getenv("CONFIG_FILE") or CONFIG_FILE
    loaded = load_config()
    with config_lock:
        config = loaded

    init_hue()
    if not get_config_snapshot()["hue"].get("bridge_ip"):
        threading.Thread(target=_startup_discover_bridge, daemon=True).start()
    trigger_event("startup")

    worker = threading.Thread(target=autodarts_worker, daemon=True)
    worker.start()

    srv_cfg = get_config_snapshot()["server"]
    host = srv_cfg["host"]
    port = srv_cfg["port"]
    httpd = ThreadingHTTPServer((host, port), ConfigHTTPHandler)
    print(f"Configuration web UI listening on http://{host}:{port}")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("Exiting...")
    finally:
        stop_event.set()
        reconnect_event.set()
        httpd.server_close()


if __name__ == "__main__":
    main()
