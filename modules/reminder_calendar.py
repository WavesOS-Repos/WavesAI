#!/usr/bin/env python3
"""
WavesAI Reminder & Calendar System
=====================================
SQLite-backed reminders, one-off events, and recurring schedules.

Design:
- Zero extra dependencies — stdlib only (sqlite3, datetime, re)
- Time-based triggering runs inside the existing monitoring thread
  (checked every 60s alongside CPU/RAM/temp alerts)
- Natural language time parsing for common patterns
  ("in 10 minutes", "at 9pm", "tomorrow at 3pm", "every day at 8am")
- Reminders survive restarts — all state is in SQLite
- Speaks the reminder aloud via the same _proactive_speak path
"""

import re
import sqlite3
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Dict, List, Tuple


# ── Natural language time parser ──────────────────────────────────────────

def parse_time_expression(expr: str, now: datetime = None) -> Optional[datetime]:
    """Parse natural language time expressions into a datetime.

    Supports:
      "in 10 minutes" / "in 2 hours" / "in 1 day"
      "at 9pm" / "at 14:30" / "at 9:30am"
      "tomorrow at 3pm"
      "today at 5pm"
      "monday at 9am" / "next friday at 2pm"
      ISO datetime strings
    """
    if now is None:
        now = datetime.now()

    expr = expr.strip().lower()

    # ISO format fallback
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(expr, fmt)
        except ValueError:
            pass

    # "in X minutes/hours/days"
    m = re.match(r'in\s+(\d+)\s+(minute|hour|day|week)s?', expr)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {'minute': timedelta(minutes=n), 'hour': timedelta(hours=n),
                 'day': timedelta(days=n), 'week': timedelta(weeks=n)}[unit]
        return now + delta

    # Parse time component: "9pm", "9:30am", "14:30", "9:30"
    def parse_time(s: str) -> Optional[Tuple[int, int]]:
        s = s.strip()
        # 12-hour with am/pm
        m = re.match(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm)', s)
        if m:
            h, mn, period = int(m.group(1)), int(m.group(2) or 0), m.group(3)
            if period == 'pm' and h != 12:
                h += 12
            if period == 'am' and h == 12:
                h = 0
            return h, mn
        # 24-hour
        m = re.match(r'(\d{1,2}):(\d{2})$', s)
        if m:
            return int(m.group(1)), int(m.group(2))
        # bare hour
        m = re.match(r'(\d{1,2})$', s)
        if m:
            return int(m.group(1)), 0
        return None

    # "at <time>"
    m = re.match(r'at\s+(.+)', expr)
    if m:
        t = parse_time(m.group(1))
        if t:
            h, mn = t
            result = now.replace(hour=h, minute=mn, second=0, microsecond=0)
            if result <= now:
                result += timedelta(days=1)  # if time has passed, assume tomorrow
            return result

    # "tomorrow at <time>" / "today at <time>"
    m = re.match(r'(today|tomorrow)\s+at\s+(.+)', expr)
    if m:
        day_offset, time_str = m.group(1), m.group(2)
        t = parse_time(time_str)
        if t:
            h, mn = t
            base = now + timedelta(days=1) if day_offset == 'tomorrow' else now
            return base.replace(hour=h, minute=mn, second=0, microsecond=0)

    # "monday/tuesday/... at <time>" / "next monday at <time>"
    weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    m = re.match(r'(?:next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+at\s+(.+)', expr)
    if m:
        target_day, time_str = weekdays.index(m.group(1)), m.group(2)
        t = parse_time(time_str)
        if t:
            h, mn = t
            days_ahead = (target_day - now.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7  # next week if today
            target = now + timedelta(days=days_ahead)
            return target.replace(hour=h, minute=mn, second=0, microsecond=0)

    return None


def parse_recurrence(expr: str) -> Optional[Dict]:
    """Parse recurrence expressions into a structured dict.

    Supports:
      "every day at 8am" / "daily at 8am"
      "every monday at 9am"
      "every hour" / "every 30 minutes"
      "every weekday at 9am"
    """
    expr = expr.strip().lower()

    # "every X minutes/hours"
    m = re.match(r'every\s+(\d+)\s+(minute|hour)s?', expr)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return {'type': 'interval', 'unit': unit, 'interval': n}

    # "every hour"
    if re.match(r'every\s+hour', expr):
        return {'type': 'interval', 'unit': 'hour', 'interval': 1}

    # "every day at Xam" / "daily at Xam"
    m = re.match(r'(?:every\s+day|daily)\s+at\s+(.+)', expr)
    if m:
        now = datetime.now()
        t = parse_time_expression(f"at {m.group(1)}", now)
        if t:
            return {'type': 'daily', 'hour': t.hour, 'minute': t.minute}

    # "every weekday at Xam"
    m = re.match(r'every\s+weekday\s+at\s+(.+)', expr)
    if m:
        now = datetime.now()
        t = parse_time_expression(f"at {m.group(1)}", now)
        if t:
            return {'type': 'weekday', 'hour': t.hour, 'minute': t.minute}

    # "every monday at Xam" etc.
    weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
    m = re.match(r'every\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s+at\s+(.+)', expr)
    if m:
        day, time_str = m.group(1), m.group(2)
        now = datetime.now()
        t = parse_time_expression(f"at {time_str}", now)
        if t:
            return {'type': 'weekly', 'weekday': weekdays.index(day),
                    'hour': t.hour, 'minute': t.minute}

    return None


def _next_occurrence(recurrence: Dict, after: datetime = None) -> Optional[datetime]:
    """Calculate the next occurrence of a recurring reminder."""
    now = after or datetime.now()
    rt = recurrence.get('type')

    if rt == 'interval':
        unit = recurrence['unit']
        interval = recurrence['interval']
        delta = timedelta(minutes=interval) if unit == 'minute' else timedelta(hours=interval)
        return now + delta

    if rt == 'daily':
        h, mn = recurrence['hour'], recurrence['minute']
        candidate = now.replace(hour=h, minute=mn, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    if rt == 'weekday':
        h, mn = recurrence['hour'], recurrence['minute']
        candidate = now.replace(hour=h, minute=mn, second=0, microsecond=0)
        for _ in range(7):
            if candidate > now and candidate.weekday() < 5:  # Mon-Fri
                return candidate
            candidate += timedelta(days=1)

    if rt == 'weekly':
        h, mn = recurrence['hour'], recurrence['minute']
        target_wd = recurrence['weekday']
        candidate = now.replace(hour=h, minute=mn, second=0, microsecond=0)
        days_ahead = (target_wd - now.weekday()) % 7
        if days_ahead == 0 and candidate <= now:
            days_ahead = 7
        return candidate + timedelta(days=days_ahead)

    return None


class ReminderCalendar:
    """SQLite-backed reminder and calendar system."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self):
        conn = self._conn()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at   TEXT NOT NULL,
                    trigger_at   TEXT NOT NULL,     -- ISO datetime for next trigger
                    message      TEXT NOT NULL,      -- what to say
                    recurrence   TEXT,               -- JSON recurrence dict, NULL if one-off
                    status       TEXT NOT NULL DEFAULT 'pending',
                    -- 'pending' | 'done' | 'cancelled'
                    last_fired   TEXT               -- ISO datetime of last trigger
                );
                CREATE INDEX IF NOT EXISTS idx_rem_trigger ON reminders(trigger_at);
                CREATE INDEX IF NOT EXISTS idx_rem_status  ON reminders(status);
            """)
            conn.commit()
        finally:
            conn.close()

    def add_reminder(self, message: str, when_str: str,
                     recurrence_str: str = None) -> Dict:
        """Add a reminder. Returns the new reminder dict."""
        now = datetime.now()

        # Parse recurrence first (affects how we compute trigger_at)
        recurrence = None
        if recurrence_str:
            recurrence = parse_recurrence(recurrence_str)
            if recurrence is None:
                return {"error": f"Could not parse recurrence '{recurrence_str}'. "
                                  "Try: 'every day at 9am', 'every monday at 10am', "
                                  "'every hour'"}

        # Parse trigger time
        if recurrence and not when_str:
            # Pure recurrence with no explicit start time
            trigger_at = _next_occurrence(recurrence, now)
        else:
            trigger_at = parse_time_expression(when_str or '', now)

        if trigger_at is None:
            return {"error": f"Could not parse time '{when_str}'. "
                              "Try: 'in 10 minutes', 'at 9pm', 'tomorrow at 3pm', "
                              "'next monday at 9am'"}

        if trigger_at <= now and recurrence is None:
            return {"error": f"That time ({trigger_at.strftime('%H:%M')}) is in the past. "
                              "Please specify a future time."}

        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO reminders (created_at, trigger_at, message, recurrence, status) "
                "VALUES (?, ?, ?, ?, 'pending')",
                (now.isoformat(), trigger_at.isoformat(), message,
                 json.dumps(recurrence) if recurrence else None)
            )
            conn.commit()
            rid = cur.lastrowid
        finally:
            conn.close()

        when_display = trigger_at.strftime('%A, %B %d at %I:%M %p')
        result = {"id": rid, "message": message, "trigger_at": trigger_at.isoformat(),
                  "when_display": when_display}
        if recurrence:
            result["recurrence"] = recurrence
        return result

    def list_reminders(self, include_done: bool = False) -> List[Dict]:
        """List upcoming reminders."""
        conn = self._conn()
        try:
            if include_done:
                rows = conn.execute(
                    "SELECT * FROM reminders ORDER BY trigger_at DESC LIMIT 50"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE status='pending' ORDER BY trigger_at LIMIT 50"
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def cancel_reminder(self, reminder_id: int) -> str:
        """Cancel a reminder by ID."""
        conn = self._conn()
        try:
            cur = conn.execute(
                "UPDATE reminders SET status='cancelled' WHERE id=? AND status='pending'",
                (reminder_id,)
            )
            conn.commit()
            if cur.rowcount == 0:
                return f"No pending reminder with id {reminder_id} found."
            return f"Reminder {reminder_id} cancelled."
        finally:
            conn.close()

    def get_due_reminders(self) -> List[Dict]:
        """Return reminders that are due now (for the monitoring thread)."""
        now = datetime.now().isoformat()
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM reminders WHERE status='pending' AND trigger_at <= ?",
                (now,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def mark_fired(self, reminder_id: int):
        """Mark a reminder as fired and schedule next occurrence if recurring."""
        now = datetime.now()
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM reminders WHERE id=?", (reminder_id,)
            ).fetchone()
            if not row:
                return

            recurrence_json = row['recurrence']
            if recurrence_json:
                recurrence = json.loads(recurrence_json)
                next_time = _next_occurrence(recurrence, now)
                if next_time:
                    conn.execute(
                        "UPDATE reminders SET trigger_at=?, last_fired=? WHERE id=?",
                        (next_time.isoformat(), now.isoformat(), reminder_id)
                    )
                else:
                    conn.execute(
                        "UPDATE reminders SET status='done', last_fired=? WHERE id=?",
                        (now.isoformat(), reminder_id)
                    )
            else:
                # One-off reminder — mark done
                conn.execute(
                    "UPDATE reminders SET status='done', last_fired=? WHERE id=?",
                    (now.isoformat(), reminder_id)
                )
            conn.commit()
        finally:
            conn.close()

    def format_reminder_list(self, reminders: List[Dict]) -> str:
        """Format a list of reminders for display."""
        if not reminders:
            return "No pending reminders."
        lines = []
        for r in reminders:
            try:
                t = datetime.fromisoformat(r['trigger_at'])
                when = t.strftime('%a %b %d at %I:%M %p')
            except Exception:
                when = r.get('trigger_at', '?')
            recurrence = r.get('recurrence')
            rec_str = ""
            if recurrence:
                if isinstance(recurrence, str):
                    import json as _json
                    try:
                        recurrence = _json.loads(recurrence)
                    except Exception:
                        recurrence = {}
                rt = recurrence.get('type', '')
                if rt == 'daily':
                    rec_str = " (repeats daily)"
                elif rt == 'weekly':
                    days = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun']
                    rec_str = f" (repeats every {days[recurrence.get('weekday',0)]})"
                elif rt == 'interval':
                    rec_str = f" (repeats every {recurrence.get('interval',1)} {recurrence.get('unit','?')}(s))"
                elif rt == 'weekday':
                    rec_str = " (repeats every weekday)"
            lines.append(f"  [{r['id']}] {when}{rec_str} — {r['message']}")
        return '\n'.join(lines)
