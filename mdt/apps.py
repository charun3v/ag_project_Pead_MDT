import os
import sys
import threading
import time
from django.apps import AppConfig
from django.db.backends.signals import connection_created

_SCHEDULER_STARTED = False
_SCHEDULER_INIT_LOCK = threading.Lock()


def _configure_sqlite_pragmas(sender, connection, **kwargs):
    if connection.vendor != 'sqlite':
        return
    db_name = str(connection.settings_dict.get('NAME') or '')
    with connection.cursor() as cursor:
        cursor.execute('PRAGMA foreign_keys = ON;')
        cursor.execute('PRAGMA busy_timeout = 30000;')
        if db_name and db_name != ':memory:' and not db_name.startswith('file:'):
            cursor.execute('PRAGMA journal_mode = WAL;')
            cursor.execute('PRAGMA synchronous = NORMAL;')


def _should_start_backup_scheduler():
    """Starts background scheduler only when serving HTTP (never during tests, migrate, check, or CLI tools)."""
    argv_joined = " ".join(sys.argv).lower()
    blocked_cmds = {
        'test', 'makemigrations', 'migrate', 'collectstatic', 'check',
        'shell', 'dbshell', 'createsuperuser', 'changepassword',
        'run_scheduled_backup', 'dumpdata', 'loaddata', 'flush',
    }
    if any(arg in blocked_cmds for arg in sys.argv[1:]):
        return False
    if 'runserver' in sys.argv:
        # With StatReloader, only run inside the inner reloaded child (RUN_MAIN='true') or when --noreload is used.
        if os.environ.get('RUN_MAIN') != 'true' and '--noreload' not in sys.argv:
            return False
        return True
    if 'waitress' in argv_joined or 'gunicorn' in argv_joined or 'wsgi' in argv_joined:
        return True
    return False


def _backup_scheduler_loop():
    from django.db import close_old_connections
    from .backup_service import run_scheduled_backup_if_due

    time.sleep(5)
    while True:
        try:
            close_old_connections()
            run_scheduled_backup_if_due(force=False)
        except Exception:
            pass
        finally:
            try:
                close_old_connections()
            except Exception:
                pass
        time.sleep(30)


def _start_backup_scheduler_once():
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED or not _should_start_backup_scheduler():
        return
    with _SCHEDULER_INIT_LOCK:
        if _SCHEDULER_STARTED:
            return
        t = threading.Thread(
            target=_backup_scheduler_loop,
            name='mdt-backup-scheduler',
            daemon=True,
        )
        t.start()
        _SCHEDULER_STARTED = True


class MdtConfig(AppConfig):
    name = 'mdt'

    def ready(self):
        connection_created.connect(_configure_sqlite_pragmas, dispatch_uid='mdt_sqlite_pragmas')
        _start_backup_scheduler_once()
