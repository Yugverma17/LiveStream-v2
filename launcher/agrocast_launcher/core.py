"""What the launcher does, separate from its window so it can be tested.

  1. ask central where the server is (and wait while it's off)
  2. write the stream address + key into OBS, start OBS streaming
  3. every 30 s ask again: if the server got a new IP (it was restarted), restart OBS
     with the new address. If central can't be reached, keep streaming as is.
     If the drone's MK15 sends the video instead (set in the control room), stop OBS and
     wait: two senders would keep cutting each other off.
  4. when the client closes OBS, the launcher is done
"""

WAIT_RETRY_S = 15
CHECK_EVERY_S = 30


class Launcher:
    def __init__(self, cfg, ask, obs, write_profile, say):
        self.cfg, self.ask, self.obs, self.write_profile, self.say = cfg, ask, obs, write_profile, say
        self.target = None              # (server, key) OBS is streaming to
        self.done = False

    def step(self):
        """One round. Returns seconds until the next one."""
        if self.target and not self.obs.alive():
            self.say("OBS was closed. Streaming stopped.")
            self.done = True
            return 0
        a = self.ask(self.cfg)
        if a.status == "refused":
            self.say(a.message)
            if self.target:
                self.obs.stop()
                self.target = None
            self.done = True
            return 0
        if a.status == "standby":
            if self.target:
                self.obs.stop()
                self.target = None
            self.say(a.message)
            return CHECK_EVERY_S
        if a.status != "running":
            self.say(a.message if not self.target else f"{a.message} (still streaming to the last address)")
            return WAIT_RETRY_S if not self.target else CHECK_EVERY_S
        new = (a.server, a.stream_key)
        if new == self.target:
            return CHECK_EVERY_S
        if self.target:
            self.say(f"The server moved to {a.server}. Restarting OBS…")
            self.obs.stop()
        first = self.write_profile(a.server, a.stream_key)
        self.obs.start()
        self.target = new
        self.say(f"Streaming to {a.server}")
        if first:
            self.say("First time only: in OBS, double-click 'Capture card' and choose your capture device. "
                     "OBS remembers it.")
        return CHECK_EVERY_S
