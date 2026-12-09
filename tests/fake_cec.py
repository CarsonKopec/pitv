"""Stands in for cec-ctl: remembers the TV's power and logs every command."""
import json, os, sys

path = os.environ["FAKE_CEC_STATE"]
st = json.load(open(path)) if os.path.exists(path) else {"power": "standby", "log": []}
args = [a for a in sys.argv[1:] if a.startswith("--")]
st["log"].append(" ".join(args))
if "--image-view-on" in args:
    st["power"] = "on"; print("IMAGE_VIEW_ON (0x04)\n\tTx, OK")
elif "--standby" in args:
    st["power"] = "standby"; print("STANDBY (0x36)\n\tTx, OK")
elif "--give-device-power-status" in args:
    print(f"Received from TV (0): REPORT_POWER_STATUS (0x90):\n\t\tpwr-state: {st['power']} (0x01)")
elif "--active-source" in args:
    print("ACTIVE_SOURCE (0x82)\n\tTx, OK")
else:
    print("Driver Info:\n\tPhysical Address           : 1.0.0.0\n\tLogical Address Mask       : 0x0010")
json.dump(st, open(path, "w"))
