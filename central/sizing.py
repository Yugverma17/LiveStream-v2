"""Which server(s) a client needs, from its plan and camera count. One table, editable.

Live only (no AI): video relay + control API, no GPU.
AI: one GPU runs the detector for a few cameras; past that, more servers.
"""

import math

LIVE = [(4, "t3.medium"), (10, "t3.large")]          # (max cameras, instance type)
AI = [(2, "g4dn.xlarge"), (4, "g4dn.2xlarge")]

# Sizes a stopped server may be switched to from the control room (when AWS has none of its
# usual size left in its zone, start it bigger for the day, then go back). Same kind only: an
# AI server keeps a GPU. g5 has another GPU (A10G, not the T4 of g4dn): not yet tried with
# the AI image, so it is listed last.
SIZES = {"live": ["t3.medium", "t3.large", "t3.xlarge"],
         "ai": ["g4dn.xlarge", "g4dn.2xlarge", "g4dn.4xlarge", "g5.xlarge", "g5.2xlarge"]}


def sizes_for(role):
    return list(SIZES.get(role, []))


# AWS also limits how many vCPUs of a kind an account may run at once (a "quota", raised on
# request in Service Quotas). Bardoli's account: 8 for GPU servers, so g4dn.4xlarge (16) is
# refused with VcpuLimitExceeded however much capacity AWS has.
VCPUS = {"t3.medium": 2, "t3.large": 2, "t3.xlarge": 4,
         "g4dn.xlarge": 4, "g4dn.2xlarge": 8, "g4dn.4xlarge": 16, "g5.xlarge": 4, "g5.2xlarge": 8}
GPU_QUOTA = "L-DB2E81BA"            # Running On-Demand G and VT instances
STANDARD_QUOTA = "L-1216C47A"       # Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances


def quota_code(instance_type):
    """The AWS quota whose vCPU limit this size counts against."""
    return GPU_QUOTA if (instance_type or "").startswith(("g4dn.", "g5.")) else STANDARD_QUOTA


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
