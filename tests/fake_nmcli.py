"""A stand-in for NetworkManager's nmcli, for the tests and the demo: the networks around, the saved
profiles and the one in use live in a JSON file (FAKE_NM_STATE). It answers the nmcli commands tvctl
uses, in the same terse format, and reads tvctl's profile files the way NetworkManager does (with
its escapes and SSIDs written as bytes). Each command line is added to FAKE_NM_STATE + ".calls", so a
test can check that no password was ever on one.

State: {"device": "wlan0" or null, "down": false (NetworkManager not running), "up_delay": seconds,
        "networks": [{"ssid", "signal", "security", "password", "hidden", "hub"}],
        "profiles": [{"uuid", "id", "ssid", "psk", "key_mgmt", "autoconnect", "priority", "hidden", "file"}],
        "active": uuid or null}
"""
import json, os, re, sys, time

STATE = os.environ["FAKE_NM_STATE"]
sys.stdout.reconfigure(encoding="utf-8")  # as nmcli writes, whatever the system's own encoding
sys.stderr.reconfigure(encoding="utf-8")


def load():
    with open(STATE, encoding="utf-8") as f:
        return json.load(f)


def save(st):
    tmp = STATE + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, ensure_ascii=False)
    for _ in range(50):
        try:
            os.replace(tmp, STATE)
            return
        except PermissionError:  # Windows: someone is reading it this moment
            time.sleep(0.02)


def esc(value):
    return str(value).replace("\\", "\\\\").replace(":", "\\:")


def fail(code, message):
    print("Error: " + message, file=sys.stderr)
    sys.exit(code)


def unescape(value):
    """What GLib's key file reader makes of a string value."""
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(nxt))
            if out[-1] is None:
                raise ValueError(f"invalid escape \\{nxt}")
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def read_profile(path):
    sections, cur = {}, None
    with open(path, encoding="utf-8") as f:
        for line in f.read().split("\n"):
            if not line.strip() or line.startswith("#"):
                continue
            m = re.fullmatch(r"\[(.+)\]", line)
            if m:
                cur = sections.setdefault(m.group(1), {})
                continue
            key, sep, value = line.partition("=")
            if not sep or cur is None:
                raise ValueError(f"bad line {line!r}")
            cur[key.strip()] = value.lstrip()
    c, w, sec = sections["connection"], sections["wifi"], sections.get("wifi-security", {})
    raw = w["ssid"]
    if re.fullmatch(r"(\d+;)+", raw):  # written as its bytes
        ssid = bytes(int(b) for b in raw.rstrip(";").split(";")).decode("utf-8")
    else:
        ssid = unescape(raw)
    if c.get("type") != "wifi" or not re.fullmatch(r"[0-9a-f-]{36}", c.get("uuid", "")):
        raise ValueError("not a Wi-Fi profile")
    return {"uuid": c["uuid"], "id": unescape(c["id"]), "ssid": ssid,
            "psk": unescape(sec["psk"]) if "psk" in sec else None, "key_mgmt": sec.get("key-mgmt"),
            "autoconnect": c.get("autoconnect", "true") != "false", "priority": int(c.get("autoconnect-priority", 0)),
            "hidden": w.get("hidden") == "true", "file": path}


def fields(args):
    i = args.index("-f")
    return args[i + 1].split(","), args[:i] + args[i + 2:]


def main(args):
    with open(STATE + ".calls", "a", encoding="utf-8") as f:
        f.write(json.dumps(args, ensure_ascii=False) + "\n")
    st = load()
    if st.get("down"):
        fail(8, "NetworkManager is not running.")
    active = next((p for p in st["profiles"] if p["uuid"] == st.get("active")), None)
    get = None
    if args[:1] == ["-g"]:
        get, args = args[1], args[2:]
    terse = args[:1] == ["-t"]
    if terse:
        args = args[1:]
    cols, args = fields(args) if "-f" in args else ([], args)
    if args[:2] == ["--wait", "45"]:
        args = args[2:]

    if args == ["device", "status"]:
        rows = [{"DEVICE": "lo", "TYPE": "loopback", "STATE": "connected (externally)"}]
        if st.get("device"):
            rows += [{"DEVICE": st["device"], "TYPE": "wifi", "STATE": "connected" if active else "disconnected"},
                     {"DEVICE": "p2p-dev-" + st["device"], "TYPE": "wifi-p2p", "STATE": "disconnected"}]
        for r in rows:
            print(":".join(esc(r[c]) for c in cols))
        return

    if args[:3] == ["device", "wifi", "list"]:
        if "--rescan" in args and args[args.index("--rescan") + 1] == "yes" and st.get("rescan_fails"):
            fail(1, "Scanning not allowed immediately following previous scan.")
        for n in st["networks"]:
            if n.get("hidden"):
                row = {"SSID": "", "SIGNAL": n["signal"], "SECURITY": n["security"], "IN-USE": ""}
            else:
                row = {"SSID": n["ssid"], "SIGNAL": n["signal"], "SECURITY": n["security"],
                       "IN-USE": "*" if active and active["ssid"] == n["ssid"] else ""}
            print(":".join(esc(row[c]) for c in cols))
        return

    if args == ["connection", "show"]:
        for p in st["profiles"]:
            row = {"NAME": p["id"], "UUID": p["uuid"], "TYPE": "802-11-wireless", "AUTOCONNECT-PRIORITY": p["priority"],
                   "ACTIVE": "yes" if active is p else "no", "DEVICE": st["device"] if active is p else ""}
            print(":".join(esc(row[c]) for c in cols))
        wired = {"NAME": "Wired connection 1", "UUID": "0b4fb2e4-0c0a-3a5a-9a77-1d2b1b5f1c11", "TYPE": "802-3-ethernet",
                 "AUTOCONNECT-PRIORITY": -999, "ACTIVE": "no", "DEVICE": ""}
        print(":".join(esc(wired[c]) for c in cols))
        return

    if args[:3] == ["connection", "show", "uuid"] and get == "802-11-wireless.ssid":
        p = next((p for p in st["profiles"] if p["uuid"] == args[3]), None)
        if not p:
            fail(10, f"{args[3]} - no such connection profile.")
        print(esc(p["ssid"]))
        return

    if args[:2] == ["connection", "load"]:
        path = args[2]
        try:
            if os.name == "posix" and os.stat(path).st_mode & 0o077:
                raise ValueError("File permissions are insecure")
            p = read_profile(path)
        except (OSError, ValueError, KeyError, UnicodeDecodeError) as e:
            fail(1, f"Could not load file '{path}' ({e})")
        st["profiles"] = [q for q in st["profiles"] if q["uuid"] != p["uuid"]] + [p]
        save(st)
        return

    if args[:3] == ["connection", "up", "uuid"]:
        time.sleep(st.get("up_delay", 0))
        p = next((p for p in st["profiles"] if p["uuid"] == args[3]), None)
        if not p:
            fail(10, f"unknown connection '{args[3]}'.")
        st["active"] = None  # whatever was on the device goes first
        n = next((n for n in st["networks"] if n["ssid"] == p["ssid"]), None)
        if not n or n.get("hidden") and not p.get("hidden"):
            save(st)
            fail(4, f"Connection activation failed: No network with SSID '{p['ssid']}' found.")
        needs = bool(n.get("password"))
        if needs and (p["psk"] != n["password"] or p["key_mgmt"] not in ("wpa-psk", "sae")) \
                or not needs and p["key_mgmt"] not in (None, "owe"):
            save(st)
            fail(4, "Connection activation failed: Secrets were required, but not provided.\n"
                    f"Hint: use 'journalctl -xe NM_CONNECTION={p['uuid']} + NM_DEVICE={st['device']}' to get more details.")
        st["active"] = p["uuid"]
        save(st)
        print("Connection successfully activated (D-Bus active path: /org/freedesktop/NetworkManager/ActiveConnection/7)")
        return

    if args[:3] == ["connection", "delete", "uuid"]:
        p = next((p for p in st["profiles"] if p["uuid"] == args[3]), None)
        if not p:
            fail(10, f"unknown connection '{args[3]}'.")
        st["profiles"].remove(p)
        if st.get("active") == p["uuid"]:
            st["active"] = None
        if p.get("file") and os.path.exists(p["file"]):
            os.remove(p["file"])
        save(st)
        print(f"Connection '{p['id']}' ({p['uuid']}) successfully deleted.")
        return

    if args[:3] == ["connection", "modify", "uuid"]:
        p = next((p for p in st["profiles"] if p["uuid"] == args[3]), None)
        if not p:
            fail(10, f"unknown connection '{args[3]}'.")
        rest = args[4:]
        for key, value in zip(rest[::2], rest[1::2]):
            if key == "connection.autoconnect":
                p["autoconnect"] = value == "yes"
            elif key == "connection.autoconnect-priority":
                p["priority"] = int(value)
            else:
                fail(2, f"invalid property '{key}'")
        save(st)
        return

    fail(2, "fake_nmcli doesn't know: " + " ".join(args))


if __name__ == "__main__":
    main(sys.argv[1:])
