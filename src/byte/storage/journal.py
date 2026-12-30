"""A seven-day operational log. One row is committed before each side effect."""

import re
import time
from uuid import uuid4

from byte.storage.database import Store


class Journal:
    def __init__(self, store: Store, clock=time.time):
        self.store = store
        self.clock = clock

    def recover(self) -> int:
        with self.store.write() as db:
            db.execute(
                "UPDATE step_results SET state='interrupted',code='interrupted' WHERE state='running'"
            )
            db.execute(
                "UPDATE step_results SET state='skipped',code='interrupted' WHERE state='waiting'"
            )
            count = db.execute("UPDATE runs SET state='interrupted' WHERE state='running'").rowcount
            db.execute("DELETE FROM runs WHERE started<?", (self.clock() - 7 * 86400,))
        return count

    def begin(self, operations: tuple[str, ...]) -> str:
        run_id = uuid4().hex
        now = self.clock()
        with self.store.write() as db:
            db.execute("DELETE FROM runs WHERE state<>'running' AND started<?", (now - 7 * 86400,))
            db.execute("INSERT INTO runs(id,started,state) VALUES(?,?,'running')", (run_id, now))
            db.executemany(
                "INSERT INTO step_results(run_id,position,op,started,state) VALUES(?,?,?,?,'waiting')",
                [(run_id, i, op, now) for i, op in enumerate(operations, 1)],
            )
        return run_id

    def start_step(self, run_id: str, i: int):
        with self.store.write() as db:
            db.execute(
                "UPDATE step_results SET state='running',started=? WHERE run_id=? AND position=?",
                (self.clock(), run_id, i),
            )

    def result(self, run_id: str, i: int, state: str, code: str, elapsed: float):
        code = code if re.fullmatch(r"[a-z_]{1,36}", code) else "internal"
        with self.store.write() as db:
            db.execute(
                "UPDATE step_results SET state=?,code=?,duration_ms=? WHERE run_id=? AND position=?",
                (state, code, max(0, round(elapsed * 1000)), run_id, i),
            )

    def finish(self, run_id: str, state: str, elapsed: float):
        with self.store.write() as db:
            db.execute(
                "UPDATE runs SET state=?,duration_ms=? WHERE id=?",
                (state, max(0, round(elapsed * 1000)), run_id),
            )

    def rows(self, limit=250):
        return list(
            self.store.db.execute(
                """SELECT s.*,r.state AS run_state FROM runs r
            JOIN step_results s ON s.run_id=r.id WHERE r.started>=?
            ORDER BY r.started DESC,r.rowid DESC,s.position LIMIT ?""",
                (self.clock() - 7 * 86400, limit),
            )
        )
