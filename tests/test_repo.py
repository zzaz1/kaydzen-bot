from datetime import timedelta

import pytest

from bot import repo
from bot.db import Role, Status, init_db, make_engine, utcnow


@pytest.fixture
async def session():
    sm = await init_db(make_engine("sqlite+aiosqlite:///:memory:"))
    async with sm() as s:
        yield s


async def test_invite_flow(session):
    admin = await repo.upsert_user(session, 1, "Адмін", None, role=Role.admin)
    inv = await repo.create_invite(session, Role.manager, admin)
    user = await repo.use_invite(session, inv.code, 2, "Майстер", "master")
    assert user.role == Role.manager
    # повторно використати не можна
    assert await repo.use_invite(session, inv.code, 3, "Хтось", None) is None


async def test_reports_and_stats(session):
    w = await repo.upsert_user(session, 10, "Працівник", None)
    m = await repo.upsert_user(session, 11, "Майстер", None, role=Role.manager)
    r1 = await repo.create_report(session, w, part_name="Вал", ai_defect_type="Тріщина", ai_severity="high",
                                  description="тріснув")
    r2 = await repo.create_report(session, w, part_name="Кришка", ai_defect_type="тріщина", ai_severity="low")
    await repo.create_report(session, m, part_name="Корпус")
    r1.created_at = utcnow() - timedelta(days=5)
    r2.created_at = utcnow() - timedelta(days=10)
    await repo.set_status(session, r2, m, Status.done, "замінили")
    await repo.add_comment(session, r1, m, "дивимось")
    await session.commit()

    mine, total = await repo.list_reports(session, w, "mine")
    assert total == 2 and {r.id for r in mine} == {r1.id, r2.id}
    _, active = await repo.list_reports(session, w, "active")
    assert active == 2
    _, done = await repo.list_reports(session, w, "done")
    assert done == 1

    st = repo.compute_stats(await repo.all_reports(session), overdue_days=3)
    assert st.total == 3
    assert st.by_status[Status.done] == 1
    assert st.by_type["тріщина"] == 2
    assert [r.id for r in st.overdue] == [r1.id]
    assert st.avg_resolve_hours and st.avg_resolve_hours > 200
    assert r2.resolution == "замінили" and r2.resolved_by_id == m.id

    await repo.set_status(session, r2, m, Status.open)
    assert r2.resolved_at is None


async def test_list_managers(session):
    await repo.upsert_user(session, 1, "A", None, role=Role.admin)
    await repo.upsert_user(session, 2, "M", None, role=Role.manager)
    await repo.upsert_user(session, 3, "W", None)
    assert {u.tg_id for u in await repo.list_managers(session)} == {1, 2}
