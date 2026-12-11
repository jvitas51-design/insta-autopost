"""Best-effort Telegram reporting for GitHub Actions."""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request


def run_url():
    return '{}/{}/actions/runs/{}'.format(
        os.environ.get('GITHUB_SERVER_URL', 'https://github.com'),
        os.environ.get('GITHUB_REPOSITORY', 'jvitas51-design/insta-autopost'),
        os.environ.get('GITHUB_RUN_ID', ''),
    )


def send_report(message):
    token = os.environ.get('TG_REPORT_BOT_TOKEN')
    chat = os.environ.get('TG_REPORT_CHAT_ID')
    if not token or not chat:
        print('Telegram: бракує налаштувань звітів', file=sys.stderr)
        return False
    payload = json.dumps({'chat_id': chat, 'text': message}).encode('utf-8')
    try:
        request = urllib.request.Request(
            f'https://api.telegram.org/bot{token}/sendMessage',
            data=payload, headers={'Content-Type': 'application/json'},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            if json.load(response).get('ok'):
                return True
    except Exception:
        pass
    print('Telegram: повідомлення не доставлено', file=sys.stderr)
    return False


def error_detail(error):
    if hasattr(error, 'report_detail'):
        return error.report_detail
    if isinstance(error, urllib.error.HTTPError):
        return f'HTTP {error.code}'
    if isinstance(error, TimeoutError):
        return 'час очікування вичерпано'
    if isinstance(error, urllib.error.URLError):
        return 'не вдалося з’єднатися із сервісом'
    if isinstance(error, subprocess.CalledProcessError):
        return f'команда завершилася з кодом {error.returncode}'
    if isinstance(error, FileNotFoundError):
        return 'потрібний файл відсутній'
    if isinstance(error, json.JSONDecodeError):
        return 'некоректний JSON'
    return type(error).__name__


def report_error(subject, phase, error):
    return send_report(
        f'Помилка автопостингу. {subject}. {phase} ({error_detail(error)}).\n{run_url()}'
    )


if __name__ == '__main__':
    url = sys.argv[2] if len(sys.argv) > 2 else run_url()
    send_report(f'Помилка автопостингу. Увесь ряд. {sys.argv[1]}.\n{url}')
