"""Send one daily alert if the due row is still incomplete."""
import os
import sys
from datetime import datetime, timedelta

from posting_state import (
    ALERTS, HISTORY, KYIV, ROOT, TYPES, commit, day_is_due,
    load_publication, published_on, read_json, write_json,
)
from report import send_report


def check():
    now = datetime.now(KYIV)
    cfg = read_json(ROOT / 'config.json', {})
    if not cfg['posting_enabled']:
        return
    check_date = now.date()
    if (now.hour, now.minute) < (cfg['post_hour'], 30):
        # A delayed GitHub run may start after midnight Kyiv time.
        check_date -= timedelta(days=1)
    day = check_date.isoformat()
    state = load_publication()
    history = read_json(HISTORY, [])
    if TYPES.keys() <= published_on(state, history, day).keys():
        return
    if not day_is_due(state, history, day, cfg['every_days']):
        return
    alerts = read_json(ALERTS, [])
    if day in alerts:
        return
    # Reserve the alert in the repository before sending so a retry cannot repeat it.
    alerts.append(day)
    write_json(ALERTS, alerts)
    commit(f'alert {day}: reserve notification', [ALERTS])
    if TYPES.keys() <= published_on(load_publication(), read_json(HISTORY, []), day).keys():
        return
    message = 'Тривога: сьогодні пости не вийшли. Перевірте cron-job.org і ключ доступу GitHub.'
    if check_date != now.date():
        message += f' Перевірено публікації за {check_date:%d.%m.%Y}.'
    send_report(message)


def check_workflow():
    now = datetime.now(KYIV)
    day = now.date().isoformat()
    cfg = read_json(ROOT / 'config.json', {})
    state = load_publication()
    history = read_json(HISTORY, [])
    complete = TYPES.keys() <= published_on(state, history, day).keys()
    due = not complete and (
        os.environ.get('POST_MODE') == 'force' or
        (cfg['posting_enabled'] and now.hour >= cfg['post_hour'] and
         day_is_due(state, history, day, cfg['every_days']))
    )
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print(f'due={str(due).lower()}', file=output)


if __name__ == '__main__':
    if sys.argv[1:] == ['due']:
        check_workflow()
    else:
        check()
