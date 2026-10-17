"""Which server(s) a client needs, from its plan and camera count. One table, editable.

Live only (no AI): video relay + control API, no GPU.
AI: one GPU runs the detector for a few cameras; past that, more servers.
"""

import math

LIVE = [(4, "t3.medium"), (10, "t3.large")]          # (max cameras, instance type)
AI = [(2, "g4dn.xlarge"), (4, "g4dn.2xlarge")]


def recommend(plan, cameras):
    """List of {"role", "instance_type", "cameras"}, one per server."""
    table = AI if plan == "ai" else LIVE
    cameras = max(1, int(cameras))
    biggest_cams, biggest_type = table[-1]
    servers = math.ceil(cameras / biggest_cams)
    out = []
    left = cameras
    for i in range(servers):
        share = math.ceil(left / (servers - i))           # spread evenly, e.g. 5 AI -> 3 + 2
        out.append({"role": plan, "cameras": share,
                    "instance_type": next(t for n, t in table if share <= n)})
        left -= share
    return out
