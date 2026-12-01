"""TEST-ONLY timezone settings and safe local time conversion."""
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pro_features import require_pro

DEFAULT_TIMEZONE='Europe/Moscow'
PRESETS=(('Калининград','Europe/Kaliningrad'),('Москва','Europe/Moscow'),('Самара','Europe/Samara'),
         ('Екатеринбург','Asia/Yekaterinburg'),('Омск','Asia/Omsk'),('Красноярск','Asia/Krasnoyarsk'),
         ('Иркутск','Asia/Irkutsk'),('Якутск','Asia/Yakutsk'),('Владивосток','Asia/Vladivostok'),
         ('Магадан','Asia/Magadan'),('Камчатка','Asia/Kamchatka'))
SCHEMA='''CREATE TABLE IF NOT EXISTS pro_test_timezones (
    creator_id BIGINT PRIMARY KEY REFERENCES creators(user_id),
    timezone_name TEXT NOT NULL
);'''

class TimezoneError(ValueError):
    pass

def valid_zone(name):
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*',name) or len(name)>80:
        raise TimezoneError('Укажите часовой пояс в формате Europe/Moscow.')
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise TimezoneError('Неизвестный часовой пояс.') from None

async def get_timezone(pool,creator_id):
    return await pool.fetchval('SELECT timezone_name FROM pro_test_timezones WHERE creator_id=$1',creator_id) or DEFAULT_TIMEZONE

async def set_timezone(pool,creator_id,name):
    await require_pro(pool,creator_id)
    valid_zone(name)
    await pool.execute('''INSERT INTO pro_test_timezones(creator_id,timezone_name) VALUES($1,$2)
        ON CONFLICT(creator_id) DO UPDATE SET timezone_name=EXCLUDED.timezone_name''',creator_id,name)

def local_to_utc(text,name):
    """Parse local DD.MM.YYYY HH:MM; reject DST gaps and ambiguous folds."""
    if not isinstance(text,str) or not re.fullmatch(r'\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}',text):
        raise TimezoneError('Используйте формат ДД.ММ.ГГГГ ЧЧ:ММ.')
    try: naive=datetime.strptime(text,'%d.%m.%Y %H:%M')
    except ValueError: raise TimezoneError('Несуществующая дата или время.') from None
    zone=valid_zone(name)
    candidates=set()
    for fold in (0,1):
        local=naive.replace(tzinfo=zone,fold=fold)
        utc=local.astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None)==naive:
            candidates.add(utc)
    if not candidates:
        raise TimezoneError('Это время не существует из-за перевода часов. Выберите другое.')
    if len(candidates)>1:
        raise TimezoneError('Это время встречается дважды из-за перевода часов. Выберите другое.')
    return candidates.pop()

async def schedule_local(pool,creator_id,question_id,text):
    from pro_schedule import schedule
    zone=await get_timezone(pool,creator_id)
    return await schedule(pool,creator_id,question_id,local_to_utc(text,zone))
