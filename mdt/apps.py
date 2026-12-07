from django.apps import AppConfig
from django.db.backends.signals import connection_created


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


class MdtConfig(AppConfig):
    name = 'mdt'

    def ready(self):
        connection_created.connect(_configure_sqlite_pragmas, dispatch_uid='mdt_sqlite_pragmas')
