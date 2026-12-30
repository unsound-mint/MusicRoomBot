from datetime import date, datetime
from unittest import skipUnless
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models.booking import Booking
from app.models.user import User
from app.services import scheduler_service
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase

TZ = ZoneInfo("Asia/Almaty")


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres tests",
)
class ScheduledCatchUpPostgresTests(PostgresSchemaTestCase):
    async def _bans_tick(self, bot: AsyncMock, now: datetime) -> bool:
        with (
            patch("app.services.scheduler_service.AsyncSessionLocal", self.sessionmaker),
            patch("app.services.warning_service.now_tz", return_value=now),
        ):
            await scheduler_service.expired_bans_job(bot)
        async with self.sessionmaker() as db:
            return (await db.execute(select(User.banned))).scalar_one()

    async def test_ban_is_lifted_once_from_announced_midnight_on(self) -> None:
        async with self.sessionmaker() as db:
            db.add(
                User(
                    tg_user_id=555,
                    banned=True,
                    banned_until=datetime(2026, 5, 1, 2, 0, tzinfo=TZ),
                )
            )
            await db.commit()
        bot = AsyncMock()

        self.assertTrue(
            await self._bans_tick(bot, datetime(2026, 5, 1, 23, 59, tzinfo=TZ))
        )
        bot.send_message.assert_not_awaited()

        # The bot was down at 00:00 and came back later that day.
        self.assertFalse(
            await self._bans_tick(bot, datetime(2026, 5, 2, 9, 17, tzinfo=TZ))
        )
        await self._bans_tick(bot, datetime(2026, 5, 2, 9, 18, tzinfo=TZ))
        bot.send_message.assert_awaited_once()

    async def test_startup_clears_only_bookings_a_missed_reset_left(self) -> None:
        async with self.sessionmaker() as db:
            user = User(tg_user_id=556)
            db.add(user)
            await db.flush()
            db.add_all(
                [
                    Booking(user_id=user.id, date=date(2026, 5, 2), hour=12),
                    Booking(
                        user_id=user.id, date=date(2026, 5, 2), hour=13, is_weekly=True
                    ),
                    Booking(user_id=user.id, date=date(2026, 5, 4), hour=12),
                ]
            )
            await db.commit()

        # Monday, after a Sunday 22:00 reset that never ran.
        now = datetime(2026, 5, 4, 8, 0, tzinfo=TZ)
        with (
            patch("app.services.scheduler_service.AsyncSessionLocal", self.sessionmaker),
            patch("app.services.date_service.now_tz", return_value=now),
            patch("app.services.date_service.today_tz", return_value=now.date()),
        ):
            await scheduler_service.weekly_reset_catch_up_job()

        async with self.sessionmaker() as db:
            rows = await db.execute(
                select(Booking.date, Booking.hour).order_by(Booking.date, Booking.hour)
            )
            self.assertEqual(
                [tuple(row) for row in rows],
                [(date(2026, 5, 2), 13), (date(2026, 5, 4), 12)],
            )
