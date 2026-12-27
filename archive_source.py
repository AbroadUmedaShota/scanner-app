"""Replay only after verifying the entire acquisition, without opening a device."""
from datetime import datetime, timezone
from channel import clock
from scan_plan import checked_total, plan_from
from verify_fast import original, recovery_record, decode


class RecordedSource:
    def __init__(self, name, *, on_progress=None):
        self.folder = original(name)
        run = recovery_record(self.folder, on_progress=on_progress)
        self.name = name
        self.sheets = plan_from(run)
        self.total_faces = checked_total(run)
        self.profile_before = run["profile_before"]
        self.rows = run["faces"]
        self.lines = []
        self.transfers = []
        self.started = None

    def start(self, mode):
        if mode != "Archive" or self.started is not None:
            raise ValueError("Replay only")
        self.started = clock()
        self.utc = datetime.now(timezone.utc).isoformat()
        self.lines.append("LOCAL ARCHIVE / NO SCANNER")

    def get(self, i):
        if i != len(self.transfers):
            raise ValueError("Out of order")
        face = self.rows[i]
        before = clock()
        data = decode(self.folder / "raw" / (face["id"] + ".bmp.zst"), face)
        now = clock()
        ticks = (before, now, now)
        self.transfers.append([i+1, *[round((t-self.started)*1000) for t in ticks]])
        return data, tuple(round(t*1e9) for t in ticks)

    def close(self):
        self.lines.append("REPLAY_END " + str(len(self.transfers)))

    def measure(self, live):
        if (live or len(self.transfers) != self.total_faces
                or self.lines[-1] != f"REPLAY_END {self.total_faces}"):
            raise ValueError("Incomplete archive replay")
        return dict(start=self.started, hz=10**9, utc=self.utc, transfers=self.transfers,
                    disabled_sec=None, last_transfer_sec=self.transfers[-1][3]/1000,
                    physical_scan=False, archive=self.name, closed=True, pending=0,
                    **({"feeder_empty": True} if self.sheets is None else {}))
