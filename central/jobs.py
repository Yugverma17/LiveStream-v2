"""Long admin actions (create a server, deploy) run as background jobs, so the admin page
never hangs on a 10-minute wait. Each job has a state and a log the admin page shows.

A failing job only fails itself; a central restart marks unfinished jobs "interrupted".
"""

import logging
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("jobs")


class Jobs:
    def __init__(self, registry, workers=4, run_inline=False):
        self.registry = registry
        self.run_inline = run_inline              # tests: run in the caller's thread
        self._pool = None if run_inline else ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job")

    def submit(self, kind, target, actor, fn):
        """fn(say) does the work; say(line) appends to the job's log. Returns the job id."""
        job_id = self.registry.add_job(kind, target, actor)

        def say(line):
            log.info("[job %s] %s", job_id, line)
            self.registry.job_log(job_id, str(line))

        def run():
            self.registry.job_state(job_id, "running")
            try:
                fn(say)
            except Exception as e:                # the job fails, nothing else does
                log.exception("job %s failed", job_id)
                say(f"FAILED: {e}")
                self.registry.job_state(job_id, "failed")
                return
            self.registry.job_state(job_id, "succeeded")

        if self.run_inline:
            run()
        else:
            self._pool.submit(run)
        return job_id
