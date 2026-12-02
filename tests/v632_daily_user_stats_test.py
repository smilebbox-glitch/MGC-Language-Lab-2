from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_compose_overlay_contract() -> None:
    text = (ROOT / "docker-compose.telegram-stats.yml").read_text(encoding="utf-8")
    assert "daily_user_stats.py\", \"--loop\"" in text
    assert "TELEGRAM_BOT_TOKEN: ${TELEGRAM_BOT_TOKEN:?" in text
    assert "networks: [backend, egress]" in text
    assert "ports:" not in text
    example = (ROOT / ".env.telegram-stats.example").read_text(encoding="utf-8")
    assert "CHANGE_ME_BOT_TOKEN" in example


def test_dry_run_counts_distinct_active_users(tmp_path: Path) -> None:
    db = tmp_path / "stats.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}", "AUTO_CREATE_SCHEMA": "true", "PYTHONPATH": str(ROOT)}
    seed = (
        "from datetime import datetime, timedelta, timezone\n"
        "from app import SessionLocal, User, AuditLog, PilotDailyUsage\n"
        "import datetime as dt\n"
        "with SessionLocal() as db:\n"
        "    us=[User(username=f'u{i}',display_name='U',password_hash='x') for i in range(3)]\n"
        "    db.add_all(us); db.flush()\n"
        "    db.add(AuditLog(event_type='auth.login',actor_user_id=us[0].id))\n"
        "    db.add(AuditLog(event_type='auth.login',actor_user_id=us[1].id,created_at=datetime.now(timezone.utc)-timedelta(days=3)))\n"
        "    db.add(PilotDailyUsage(user_id=us[0].id,day_key=dt.date.today().isoformat()))\n"
        "    db.commit()\n"
    )
    subprocess.run([sys.executable, "-c", seed], check=True, cwd=ROOT, env=env)
    out = subprocess.run(
        [sys.executable, "scripts/daily_user_stats.py", "--dry-run"],
        check=True, cwd=ROOT, env={**env, "STATS_TIMEZONE": "UTC"}, capture_output=True, text=True,
    ).stdout
    assert "Пользователей сегодня: 1" in out
    assert "Всего пользователей: 3" in out


def test_send_requires_credentials(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
    env.update({"DATABASE_URL": f"sqlite:///{tmp_path / 'no-credentials.db'}", "AUTO_CREATE_SCHEMA": "true", "PYTHONPATH": str(ROOT)})
    run = subprocess.run([sys.executable, "scripts/daily_user_stats.py"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode != 0
    assert "TELEGRAM_BOT_TOKEN" in run.stderr


def test_report_respects_local_day_and_counts_sso_without_counting_registration_as_login(tmp_path: Path) -> None:
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'boundary.db'}",
           "AUTO_CREATE_SCHEMA": "true", "PYTHONPATH": str(ROOT)}
    seed_and_check = """
from datetime import datetime
from zoneinfo import ZoneInfo
from app import SessionLocal, User, AuditLog, PilotDailyUsage
from scripts.daily_user_stats import collect

at = datetime.fromisoformat
with SessionLocal() as db:
    users = [User(username=f'user{i}', display_name='Test', password_hash='x',
                  created_at=at('2026-03-01T10:00:00+00:00')) for i in range(6)]
    db.add_all(users)
    db.flush()
    users[1].created_at = at('2026-03-09T22:15:00+00:00')
    users[5].created_at = at('2026-03-10T21:15:00+00:00')
    db.add_all([
        AuditLog(event_type='auth.oidc.login', actor_user_id=users[0].id, created_at=at('2026-03-09T22:00:00+00:00')),
        AuditLog(event_type='auth.login', actor_user_id=users[0].id, created_at=at('2026-03-10T01:00:00+00:00')),
        AuditLog(event_type='auth.register', actor_user_id=users[1].id, created_at=at('2026-03-09T22:15:00+00:00')),
        PilotDailyUsage(user_id=users[2].id, day_key='2026-03-09', updated_at=at('2026-03-09T22:30:00+00:00')),
        PilotDailyUsage(user_id=users[3].id, day_key='2026-03-10', updated_at=at('2026-03-10T21:30:00+00:00')),
        AuditLog(event_type='auth.oidc.login', actor_user_id=users[4].id, created_at=at('2026-03-10T01:30:00+00:00')),
        AuditLog(event_type='auth.login', actor_user_id=users[5].id, created_at=at('2026-03-10T21:15:00+00:00')),
    ])
    db.commit()
    assert collect(db, ZoneInfo('Europe/Moscow'), at('2026-03-10T02:00:00+00:00')) == {
        'date': '2026-03-10', 'time': '05:00', 'active': 4, 'logins': 2, 'new': 1, 'total': 6,
    }
"""
    subprocess.run([sys.executable, "-c", seed_and_check], check=True, cwd=ROOT, env=env)


def test_next_report_sleep_uses_elapsed_time_across_dst(tmp_path: Path) -> None:
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'dst.db'}", "PYTHONPATH": str(ROOT)}
    check = """
from datetime import datetime, time
from zoneinfo import ZoneInfo
from scripts.daily_user_stats import seconds_until_next_send

tz = ZoneInfo('Europe/Amsterdam')
start = datetime(2026, 3, 28, 18, 30, tzinfo=tz)
assert seconds_until_next_send(start, tz, time(18)) == 22.5 * 3600
"""
    subprocess.run([sys.executable, "-c", check], check=True, cwd=ROOT, env=env)
