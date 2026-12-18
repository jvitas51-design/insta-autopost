"""Temporarily host a selected Reels cover and optionally its video."""
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote


class TemporaryVideoError(RuntimeError):
    report_detail = 'Не вдалося підготувати або прибрати тимчасовий файл відео'


def _gh(*args, missing_ok=False):
    command = subprocess.run(['gh', *args, '--repo', os.environ['GITHUB_REPOSITORY']],
                             capture_output=True, text=True, timeout=180)
    if command.returncode and not (missing_ok and 'not found' in command.stderr.lower()):
        raise TemporaryVideoError()


def _marker():
    return Path(os.environ['RUNNER_TEMP']) / 'autopost-temporary-reel-tag'


def cleanup():
    marker = _marker()
    if marker.is_file():
        tag = marker.read_text(encoding='ascii').strip()
        expected = f"autopost-video-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
        if tag != expected:
            raise TemporaryVideoError()
        _gh('release', 'delete', tag, '--cleanup-tag', '--yes', missing_ok=True)
        marker.unlink()


@contextmanager
def temporary_assets():
    run_id = os.environ['GITHUB_RUN_ID']
    attempt = os.environ['GITHUB_RUN_ATTEMPT']
    tag = f'autopost-video-{run_id}-{attempt}'
    cleanup()
    _marker().write_text(tag, encoding='ascii')
    try:
        _gh('release', 'create', tag, '--prerelease', '--latest=false',
            '--title', 'Temporary Instagram upload', '--target', os.environ['GITHUB_SHA'])
        def upload(path):
            _gh('release', 'upload', tag, str(path))
            return f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/releases/download/{tag}/{quote(Path(path).name)}"
        yield upload
    finally:
        cleanup()


if __name__ == '__main__':
    cleanup()
