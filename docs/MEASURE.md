# Measuring objects (no laser)

Portal -> Gimbal tab -> **Measure**. A switch per drone, off by default, kept on that drone's
server. On:

- detected objects show `W` (how wide across the picture) and `H` (how tall), each with `±`;
- the ruler measures anything else: **Length / width** = tap two points on the ground,
  **Height** = tap where the object touches the ground, then its top.

- **Nothing to pick:** the drone's height and GPS are used by themselves as soon as they
  arrive, by either way below (MK15 Datalink on UDP, or on Bluetooth to Mission Planner with
  the Agrocast add-on). A height typed in the portal is only the fallback for when they don't
  (camera on a pole or stand, no telemetry, drone still on the ground); the status line says
  which is used: "m up (drone)" or "m up (typed)".
- **Locate** = tap where an object touches the ground: how far it is from the drone along the
  ground (horizontal), how far below the drone (vertical) and in a straight line, each with
  `±`; with the drone's own data also its direction, the drone's and the object's
  latitude/longitude (copy, open in Google Maps). Detection boxes show how far away they are;
  the Height ruler also says how far below the drone the top is.

## How it works

A point of the picture is a line of sight from the camera. Where that line meets the ground
gives where the point is. It needs three things:

| Needed | From |
|---|---|
| Camera's up/down angle | the gimbal's own readout (already reported by the MK15) |
| Zoom, camera model, view | same readout; field of view per camera in `edge/control_api/measure.py` |
| Drone height above the ground | the drone's own data when it comes (below), else the height typed in the portal |

The ground is taken as flat and level with where the drone's height is counted from.

Code: `edge/control_api/measure.py` (the sums), `routes/measure_routes.py` (switch, ruler, box
sizes), `rc/gimbal_agent/telemetry.py` + `mavlink.py` (drone height), portal `js/measure.js`.

## The ± figure

Each size is worked out again with every input off by what it may be off, and the changes are
added up. The assumed errors (in `measure.py`, NOT measured on a drone yet):

| Input | Assumed error |
|---|---|
| Drone height | ±2 m read from the drone; typed in: ±5%, at least ±2 cm |
| Camera angle | ±1° |
| Field of view (lens) | ±5% (SIYI's figure for the ZR10) |
| A tapped point / a box edge | ±2 / ±3 pixels |

So a size is about 6-8% off at best; nothing is measured closer than 3° to the horizon.
Zooming in and looking down steeply make it better; a 2% target needs a laser rangefinder or
at least a per-camera lens calibration and a height good to a metre.

Known limits:

- A detection box is not the object's outline. `W` is right for something seen side-on or
  head-on; `H` is right for something upright and thin (a person, a pole) and too big for a
  long object seen from above (a car's box reaches to its far roof edge). For a vehicle's
  length, width and height use the ruler.
- ZT6: Main and Thermal views only (not Both). Its thermal field of view (32.9°) is worked
  out from the 13 mm lens, not from SIYI's spec. If the Thermal picture has black bars in the
  stream, sizes there will be wrong: check with something of known size.

## Where a point is (Locate): distances and latitude/longitude

The ground point is found as above; its distance along the ground is the horizontal distance,
the drone's height the vertical one (flat ground), and the two make the straight line.

For latitude/longitude the drone's position message also carries its GPS position and compass
heading (the remote already reads it for the height; a typed height gets no lat/long). The camera
faces the drone's heading turned by the gimbal's left/right angle: SIYI counts that from the
drone's nose, a turn to the LEFT as plus (ArduPilot's SIYI driver turns the sign round for the
same reason), so camera bearing = heading - yaw. The point's own left/right in the picture adds
to that, and the drone's position is moved that far along the ground that way.

Assumed errors (`measure.py`, not measured yet): GPS ±2.5 m, compass ±3°, gimbal ±1°. With the
distance's own `±` that makes about ±5 m at 60 m away, more further out. Not shown when the GPS
has no fix (0, 0) or the flight controller sends no heading (the portal says which).

**First check on a real drone** (the gimbal's sign may differ per camera or firmware): turn
the camera clearly to the right of the drone's nose, Locate something you can find on Google
Maps. If the point lands on the mirror side (left of the nose), tick "Camera turns the other
way" under Measure; it is kept per drone.

## The drone's own data, way 1: MK15 Datalink on UDP

The MK15 hands the drone's telemetry (MAVLink) to apps on it over UDP `192.168.144.12:19856`,
the same link QGroundControl's "UDP" connection uses. While Measure is on, the Agrocast Remote
app sends one heartbeat a second there (as an onboard computer, system 250, never as a ground
station) and reads the drone's position message; it uses the height above take-off. At the
same time it listens for way 2 (Mission Planner, below): whichever brings data is used. Measure
off: nothing is opened or sent.

Setup: once per MK15, SIYI TX app > Datalink > Connection = UDP. Nothing per flight.

**Works on Drone 1's MK15 (20 Nov 2026), after SIYI TX app > Datalink > Connection = UDP:**
height arrived within a second (-3.7 m on the ground: the barometer drifts until the drone is
armed; it counts from where it took off). Not yet checked in flight, nor with QGroundControl
open at the same time. Before relying on it:

1. On the ground, props off, QGroundControl open and showing the drone.
2. Portal: Measure on.
3. QGroundControl must keep showing live telemetry. If it freezes, the link serves one app at
   a time: switch Measure off and tell Agrocast.
4. The portal should show "Ready · drone 0.0 m up" or "too low to measure" within a few
   seconds, and the remote's log `[DRONE] telemetry arriving`.

Another address: `"drone_telemetry": "host:port"` in the remote's `agent.json`.

When no height comes, the portal says why ("No height from the drone yet: ..."), from what
the remote sees on that link; the remote's log has the detail (`[DRONE] no position: ...`
with the bytes and message ids that arrived):

| Portal says | Meaning |
|---|---|
| nothing arrives on the MK15's data link | SIYI TX app -> Datalink -> Connection is not UDP, or the drone sends no telemetry |
| data arrives, but it is not the drone's telemetry | something else is on that link |
| telemetry arrives, but without its position message | the flight controller isn't sending GLOBAL_POSITION_INT on that port |

First try on Drone 2's MK15 (12 Nov 2026): nothing arrived, and QGroundControl on the MK15
showed "disconnected" too, while SIYI's own FPV app showed the drone's height on its
"Mavlink OSD". So the flight controller's telemetry does reach the MK15; the FPV app doesn't
need the UDP datalink, this (like QGroundControl) does. With Connection = UDP it works (above).

## The drone's own data, way 2: Datalink on Bluetooth to Mission Planner

Drone 1 flies with the MK15's **Datalink on Bluetooth** to Mission Planner on a laptop, and
then nothing comes over UDP to this app. The **Agrocast add-on for Mission Planner**
(`rc/mission_planner/AgrocastDroneShare.cs`) passes the drone's data on instead:

- **Install once:** control room > top bar > **Mission Planner add-on** downloads
  `AgrocastMissionPlannerAddon.cmd`. Double-click it on the laptop and say Yes to Windows'
  administrator question. It finds Mission Planner, puts the add-on in its `plugins` folder and
  lets Mission Planner hear the MK15 through the Windows firewall (inbound UDP 14556, for
  MissionPlanner.exe only, any network type: phone hotspots are often "public" networks).
  Restart Mission Planner if it was open; Ctrl+P lists "Agrocast drone share". Running it again
  replaces both (`central/mission_planner_addon.py` builds it with the current add-on inside).
  By hand instead: copy `AgrocastDroneShare.cs` into `C:\Program Files (x86)\Mission Planner\plugins`
  and click Allow when Windows asks about the network.
- **Each flight:** nothing to do, as long as the laptop and the MK15 are on the **same Wi-Fi**
  (e.g. the same phone hotspot) and the portal's Measure is on.

How: while Measure asks for the drone's data, the Agrocast Remote app says "AGROCAST-MK15" on
the Wi-Fi every 2 s (broadcast, UDP 14556). The add-on hears it and sends that MK15 a copy of
the drone's GLOBAL_POSITION_INT and HEARTBEAT packets as Mission Planner receives them (UDP
14555), for the drone Mission Planner is showing; it stops 10 s after the MK15 stops asking. It
never sends anything to the drone and takes no commands: flying is unchanged.

Limits: one drone per Wi-Fi network (every MK15 that asks gets that laptop's drone). Phone
hotspots that keep their clients apart ("AP isolation") block it. Without the add-on,
Mission Planner's own MAVLink Mirror (Ctrl+F > Mavlink > UDP Client to the MK15's address, port
14555, Write access off) feeds the same port.

Not yet tried on a real laptop or MK15 (built 15 Dec 2026): the add-on is checked against
Mission Planner's source (Plugins/example19-multiforward.cs), not compiled here.

## First real test

Lay out something of known size (a 5 m tape, a parked car), hover at a known height, and
compare ruler readings at a few zoom levels and angles with the tape. If they are all off by
the same percentage, the field of view in `measure.py` needs correcting for that camera.
