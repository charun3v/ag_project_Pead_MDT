import os
import json
import shutil
import zipfile
import sqlite3
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from django.conf import settings
from django.contrib.auth.models import User
from django.utils import timezone
from django.db import connection, transaction
from django.db.models import Q
from django.core.management import call_command
from .models import (
    BackupSetting, Patient, ClinicalDetails, MDTConsensus, Diagnosis,
    DiseaseCategory, Department, Designation, Institution, State, District,
    PrimarySite, ImagingSite, ImagingType, BloodSpecimenType,
    PathologySpecimenType, MolecularTestType, DiscussionPurpose, ReportType,
    UserProfile, PatientReport, ClinicalPhoto,
    BloodInvestigation, ImagingInvestigation, PathologyInvestigation, MolecularInvestigation
)
from .services import write_audit_log

_SCHEDULE_LOCK = threading.Lock()


PRESERVED_TABLES_ON_RESTORE = (
    'auth_user',
    'auth_user_groups',
    'auth_user_user_permissions',
    'mdt_userprofile',
    'django_session',
    'mdt_auditlog',
)


def _safe_media_target(rel_path):
    """
    Validates that a ZIP media member resolves strictly inside settings.MEDIA_ROOT.
    Prevents Zip Slip arbitrary file overwrite attacks.
    """
    clean_rel = rel_path.replace('\\', '/').lstrip('/')
    if not clean_rel or '..' in Path(clean_rel).parts:
        raise ValueError(f"Unsafe media path detected in archive: '{rel_path}'")
    media_root = Path(settings.MEDIA_ROOT).resolve()
    target = (media_root / clean_rel).resolve()
    if not target.is_relative_to(media_root) or target == media_root:
        raise ValueError(f"Zip Slip path traversal blocked: '{rel_path}'")
    return target


def get_default_backup_dir():
    """Returns the default backups directory path."""
    return str(settings.BASE_DIR / 'backups')


def get_active_backup_dir():
    """Returns the current configured backup directory from BackupSetting."""
    setting = BackupSetting.get_settings()
    target_dir = setting.get_active_directory()
    os.makedirs(target_dir, exist_ok=True)
    return target_dir


def get_directory_stats(dir_path):
    """Returns total and free disk space in GB for the directory."""
    try:
        os.makedirs(dir_path, exist_ok=True)
        usage = shutil.disk_usage(dir_path)
        return {
            'total_gb': round(usage.total / (1024 ** 3), 1),
            'free_gb': round(usage.free / (1024 ** 3), 1),
            'used_gb': round(usage.used / (1024 ** 3), 1),
            'percent_free': round((usage.free / usage.total) * 100, 1)
        }
    except Exception:
        return {'total_gb': 0, 'free_gb': 0, 'used_gb': 0, 'percent_free': 0}


def _create_sqlite_snapshot(temp_db_path):
    source_db_path = str(connection.settings_dict.get('NAME') or settings.DATABASES['default']['NAME'])
    is_memory_db = source_db_path.startswith('file:') or source_db_path == ':memory:' or not os.path.exists(source_db_path)

    if connection.in_atomic_block or is_memory_db:
        connection.ensure_connection()
        dest_conn = sqlite3.connect(temp_db_path)
        try:
            for line in connection.connection.iterdump():
                if line.strip().upper() in ('BEGIN TRANSACTION;', 'COMMIT;'):
                    continue
                dest_conn.execute(line)
            dest_conn.commit()
        finally:
            dest_conn.close()
    else:
        dest_conn = sqlite3.connect(temp_db_path, timeout=15.0)
        src_conn = sqlite3.connect(source_db_path, timeout=15.0)
        try:
            src_conn.backup(dest_conn)
        finally:
            src_conn.close()
            dest_conn.close()


def _generate_backup_filename(target_dirs, now_local=None, prefix=""):
    """
    Generates archive filename in `dd_mm_yy_mm_hh_xxxx.zip` format
    (e.g. `30_12_26_45_22_0001.zip`), ensuring uniqueness across all target folders.
    When an internal safety/auto prefix is passed, preserves the prefix before `dd_mm_yy_mm_hh_xxxx.zip`.
    """
    now_local = now_local or timezone.localtime()
    stamp = now_local.strftime('%d_%m_%y_%M_%H')
    clean_prefix = prefix or ""
    seq = 1
    while True:
        candidate = f"{clean_prefix}{stamp}_{seq:04d}.zip"
        if not any(os.path.exists(os.path.join(d, candidate)) for d in target_dirs if d):
            return candidate
        seq += 1


def _parse_schedule_time(raw_val):
    from datetime import time as dt_time
    if isinstance(raw_val, dt_time):
        return raw_val
    if isinstance(raw_val, str):
        for fmt in ('%H:%M:%S', '%H:%M'):
            try:
                return datetime.strptime(raw_val.strip(), fmt).time()
            except ValueError:
                continue
    return dt_time(22, 0, 0)


def is_scheduled_backup_due(setting, now_local=None):
    """Returns True when the configured Daily/Weekly scheduled backup slot has arrived and hasn't run yet."""
    freq = (getattr(setting, 'schedule_frequency', 'manual') or 'manual').lower()
    if freq not in ('daily', 'weekly'):
        return False

    now_local = now_local or timezone.localtime()
    if freq == 'weekly' and now_local.weekday() != int(getattr(setting, 'schedule_weekday', 6)):
        return False

    sched_t = _parse_schedule_time(getattr(setting, 'schedule_time', None))
    tz = timezone.get_current_timezone()
    scheduled_dt = timezone.make_aware(datetime.combine(now_local.date(), sched_t), tz)
    if now_local < scheduled_dt:
        return False

    last_run = getattr(setting, 'last_scheduled_backup_at', None)
    if last_run:
        if timezone.is_naive(last_run):
            last_run = timezone.make_aware(last_run, tz)
        if timezone.localtime(last_run) >= scheduled_dt:
            return False

    return True


def run_scheduled_backup_if_due(force=False, user=None, now_local=None):
    """
    Runs a scheduled backup cleanly under an in-process lock if due (or forced).
    Writes to both configured Primary & Secondary backup folders.
    """
    acquired = _SCHEDULE_LOCK.acquire(blocking=bool(force))
    if not acquired:
        return None
    try:
        effective_now = now_local or timezone.localtime()
        setting = BackupSetting.get_settings()
        if not force and not is_scheduled_backup_due(setting, now_local=effective_now):
            return None

        res = create_backup(user=user, prefix="", copy_to_secondary=True)
        BackupSetting.objects.filter(pk=setting.pk).update(last_scheduled_backup_at=effective_now)
        freq_label = dict(BackupSetting.SCHEDULE_FREQUENCY_CHOICES).get(setting.schedule_frequency, setting.schedule_frequency)
        write_audit_log(
            user,
            "SCHEDULED_BACKUP",
            "tblBackupSetting",
            res['filename'],
            f"{freq_label} scheduled backup saved to {len(res['copied_paths'])} folder(s): {', '.join(res['copied_paths'])}"
        )
        return res
    finally:
        _SCHEDULE_LOCK.release()


def create_backup(target_dir=None, include_media=None, user=None, prefix="", copy_to_secondary=None):
    """
    Creates a consistent backup archive (.zip) named `dd_mm_yy_mm_hh_xxxx.zip`
    containing patient data, user accounts, clinical details, MDT consensus, and optional media.
    When `target_dir` is omitted (standard backup), writes to both Primary & Secondary configured folders.
    """
    setting = BackupSetting.get_settings()
    primary_dir = target_dir or setting.get_active_directory()
    os.makedirs(primary_dir, exist_ok=True)

    should_copy_secondary = (target_dir is None) if copy_to_secondary is None else bool(copy_to_secondary)
    secondary_dir = setting.get_secondary_directory() if should_copy_secondary else None

    target_dirs = [primary_dir]
    if secondary_dir and os.path.normcase(os.path.realpath(secondary_dir)) != os.path.normcase(os.path.realpath(primary_dir)):
        target_dirs.append(secondary_dir)

    if include_media is None:
        include_media = setting.include_media

    now_local = timezone.localtime()
    filename = _generate_backup_filename(target_dirs, now_local=now_local, prefix=prefix)
    final_zip_path = os.path.join(primary_dir, filename)

    username = user.username if (user and hasattr(user, 'username')) else str(user) if user else 'System'

    with tempfile.TemporaryDirectory() as temp_dir:
        if connection.vendor == 'sqlite':
            temp_db_path = os.path.join(temp_dir, 'db.sqlite3')
            _create_sqlite_snapshot(temp_db_path)
            db_arcname = 'db.sqlite3'
            db_local_path = temp_db_path
        else:
            temp_json_path = os.path.join(temp_dir, 'db_dump.json')
            with open(temp_json_path, 'w', encoding='utf-8') as out_f:
                call_command('dumpdata', 'auth.user', 'auth.group', 'mdt', indent=2, stdout=out_f)
            db_arcname = 'db_dump.json'
            db_local_path = temp_json_path

        patient_count = Patient.objects.filter(soft_deleted=False).count()
        clinical_count = ClinicalDetails.objects.filter(soft_deleted=False).count()
        mdt_count = MDTConsensus.objects.count()
        diagnosis_count = Diagnosis.objects.filter(soft_deleted=False).count()
        users_count = User.objects.count()

        media_files_count = 0
        media_size_bytes = 0
        if include_media and os.path.exists(settings.MEDIA_ROOT):
            for root, _, files in os.walk(settings.MEDIA_ROOT):
                for f in files:
                    media_files_count += 1
                    media_size_bytes += os.path.getsize(os.path.join(root, f))

        manifest = {
            'app_title': 'Peadiatric MDT scheduling and planning platform',
            'version': '2.2',
            'db_engine': connection.vendor,
            'institution': 'Kidwai Memorial Institute of Oncology (KMIO)',
            'created_at': now_local.isoformat(),
            'created_at_display': now_local.strftime('%d-%b-%Y %H:%M:%S'),
            'created_by': username,
            'db_records': {
                'patients': patient_count,
                'clinical_episodes': clinical_count,
                'mdt_consensus': mdt_count,
                'diagnoses': diagnosis_count,
                'users': users_count,
            },
            'include_media': include_media,
            'media_files_count': media_files_count,
            'media_size_bytes': media_size_bytes,
            'target_folders': target_dirs,
        }

        manifest_path = os.path.join(temp_dir, 'manifest.json')
        with open(manifest_path, 'w', encoding='utf-8') as mf:
            json.dump(manifest, mf, indent=2)

        with zipfile.ZipFile(final_zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_local_path, arcname=db_arcname)
            zf.write(manifest_path, arcname='manifest.json')

            if include_media and os.path.exists(settings.MEDIA_ROOT):
                for root, _, files in os.walk(settings.MEDIA_ROOT):
                    for f in files:
                        full_fpath = os.path.join(root, f)
                        rel_path = os.path.relpath(full_fpath, settings.MEDIA_ROOT)
                        zf.write(full_fpath, arcname=f"media/{rel_path.replace(os.sep, '/')}")

    copied_paths = [final_zip_path]
    secondary_filepath = None
    secondary_error = None
    if len(target_dirs) > 1:
        sec_dir = target_dirs[1]
        try:
            os.makedirs(sec_dir, exist_ok=True)
            secondary_filepath = os.path.join(sec_dir, filename)
            shutil.copy2(final_zip_path, secondary_filepath)
            copied_paths.append(secondary_filepath)
        except Exception as sec_exc:
            secondary_error = str(sec_exc)

    file_size = os.path.getsize(final_zip_path)
    setting.last_backup_at = timezone.now()
    setting.last_backup_file = final_zip_path
    setting.last_backup_size_bytes = file_size
    setting.last_modified_by = username
    setting.save()

    sec_note = f" + Secondary: {secondary_filepath}" if secondary_filepath else (f" (Secondary copy failed: {secondary_error})" if secondary_error else "")
    write_audit_log(
        user, "CREATE_BACKUP", "tblBackupSetting", filename,
        f"Created backup file: {filename} ({file_size / (1024 * 1024):.2f} MB, {patient_count} patients, {mdt_count} MDTs, {users_count} users){sec_note}"
    )

    return {
        'success': True,
        'filename': filename,
        'filepath': final_zip_path,
        'secondary_filepath': secondary_filepath,
        'secondary_error': secondary_error,
        'copied_paths': copied_paths,
        'size_bytes': file_size,
        'size_mb': round(file_size / (1024 * 1024), 2),
        'manifest': manifest
    }


def list_backups(target_dir=None):
    """Lists all available backup zip files in the target directory ordered newest first."""
    setting = BackupSetting.get_settings()
    target_dir = target_dir or setting.get_active_directory()

    if not os.path.exists(target_dir):
        return []

    backups = []
    for entry in os.scandir(target_dir):
        if entry.is_file() and entry.name.lower().endswith('.zip'):
            try:
                stat = entry.stat()
                mtime = datetime.fromtimestamp(stat.st_mtime)
                size_bytes = stat.st_size
                size_mb = round(size_bytes / (1024 * 1024), 2)
                size_display = f"{size_mb} MB" if size_mb >= 0.1 else f"{round(size_bytes / 1024, 1)} KB"

                manifest = None
                is_valid = False
                try:
                    with zipfile.ZipFile(entry.path, 'r') as zf:
                        names = zf.namelist()
                        if 'db.sqlite3' in names or 'db_dump.json' in names:
                            is_valid = True
                        if 'manifest.json' in names:
                            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                except Exception:
                    is_valid = False

                backups.append({
                    'filename': entry.name,
                    'filepath': entry.path,
                    'mtime': mtime,
                    'mtime_display': mtime.strftime('%d-%b-%Y %H:%M:%S'),
                    'size_bytes': size_bytes,
                    'size_display': size_display,
                    'is_valid': is_valid,
                    'is_safety_snapshot': entry.name.startswith('PreRestore_SafetySnapshot_') or entry.name.startswith('PreMerge_SafetySnapshot_'),
                    'manifest': manifest,
                })
            except Exception:
                continue

    backups.sort(key=lambda x: x['mtime'], reverse=True)
    return backups


def _capture_sqlite_preserved_tables(conn):
    """Captures active auth, session, and audit log tables before a restore overwrite."""
    saved = {}
    cur = conn.cursor()
    for tbl in PRESERVED_TABLES_ON_RESTORE:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (tbl,))
        if not cur.fetchone():
            continue
        cur.execute(f'PRAGMA table_info("{tbl}");')
        cols = [c[1] for c in cur.fetchall()]
        cur.execute(f'SELECT * FROM "{tbl}";')
        rows = cur.fetchall()
        saved[tbl] = (cols, rows)
    return saved


def _restore_sqlite_preserved_tables(conn, saved):
    """Restores preserved live auth, session, and audit tables onto the restored DB."""
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = OFF;")
    for tbl, (cols, rows) in saved.items():
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (tbl,))
        if not cur.fetchone():
            continue
        cur.execute(f'DELETE FROM "{tbl}";')
        if rows:
            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join([f'"{c}"' for c in cols])
            cur.executemany(f'INSERT INTO "{tbl}" ({col_list}) VALUES ({placeholders});', rows)
    cur.execute("PRAGMA foreign_keys = ON;")


def restore_backup(backup_file_path, user=None):
    """
    Restores clinical database tables and media files from a backup .zip archive.
    Security guarantees:
    - Validates all media paths against Zip Slip traversal outside MEDIA_ROOT.
    - Preserves active user accounts (auth_user), profiles, sessions, and AuditLog history.
    - Automatically saves a pre-restore safety snapshot before overwriting clinical data.
    """
    if not os.path.exists(backup_file_path):
        raise FileNotFoundError(f"Backup file not found: {backup_file_path}")

    if not zipfile.is_zipfile(backup_file_path):
        raise ValueError("Selected file is not a valid ZIP backup archive.")

    with tempfile.TemporaryDirectory() as temp_dir:
        with zipfile.ZipFile(backup_file_path, 'r') as zf:
            names = zf.namelist()
            if 'db.sqlite3' not in names:
                if connection.vendor == 'postgresql' and 'db_dump.json' in names:
                    raise ValueError("Use PostgreSQL logical merge or loaddata for PostgreSQL JSON snapshots.")
                raise ValueError("Corrupt or invalid backup: archive does not contain 'db.sqlite3'.")

            # Pre-validate ALL media paths before making any changes to DB or disk
            media_entries = [n for n in names if n.startswith('media/') and not n.endswith('/')]
            validated_media = [(n, _safe_media_target(n[len('media/'):])) for n in media_entries]

            zf.extract('db.sqlite3', temp_dir)
            extracted_db_path = os.path.join(temp_dir, 'db.sqlite3')

            manifest = None
            if 'manifest.json' in names:
                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))

            # SQLite integrity validation
            test_conn = sqlite3.connect(extracted_db_path)
            try:
                cursor = test_conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                if not res or res[0] != 'ok':
                    raise ValueError(f"SQLite integrity check failed on backup database: {res}")

                table_name = Patient._meta.db_table
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (table_name,))
                if not cursor.fetchone():
                    raise ValueError(f"Database does not contain expected Paediatric MDT patient table '{table_name}'.")

                cursor.execute(f'SELECT COUNT(*) FROM "{table_name}";')
                restored_pts_count = cursor.fetchone()[0]
            finally:
                test_conn.close()

            # Pre-Restore Safety Snapshot
            target_snapshot_dir = os.path.dirname(backup_file_path) or get_active_backup_dir()
            safety_snapshot_result = create_backup(
                target_dir=target_snapshot_dir,
                prefix="PreRestore_SafetySnapshot_",
                user=user
            )

            # Capture live users, sessions, and audit logs so restore cannot hijack accounts or erase audit trail
            connection.ensure_connection()
            preserved = _capture_sqlite_preserved_tables(connection.connection)

            target_db_path = str(connection.settings_dict.get('NAME') or settings.DATABASES['default']['NAME'])
            is_mem_or_atomic = (
                target_db_path.startswith('file:')
                or target_db_path == ':memory:'
                or not os.path.exists(target_db_path)
                or connection.in_atomic_block
            )

            if is_mem_or_atomic and (target_db_path.startswith('file:') or target_db_path == ':memory:' or not os.path.exists(target_db_path)):
                src_conn = sqlite3.connect(extracted_db_path)
                try:
                    cur = connection.cursor()
                    cur.execute("PRAGMA foreign_keys = OFF;")
                    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
                    existing_tables = [r[0] for r in cur.fetchall()]
                    for t in existing_tables:
                        if t not in PRESERVED_TABLES_ON_RESTORE:
                            cur.execute(f'DELETE FROM "{t}";')
                    for line in src_conn.iterdump():
                        up = line.strip().upper()
                        if up in ('BEGIN TRANSACTION;', 'COMMIT;') or up.startswith('CREATE ') or 'SQLITE_SEQUENCE' in up:
                            continue
                        if up.startswith('INSERT INTO'):
                            # Skip preserved tables
                            target_tbl = line.split('"')[1] if '"' in line else ''
                            if target_tbl in PRESERVED_TABLES_ON_RESTORE:
                                continue
                            connection.connection.execute(line)
                    cur.execute("PRAGMA foreign_keys = ON;")
                finally:
                    src_conn.close()
            else:
                connection.close()
                shutil.copy2(extracted_db_path, target_db_path)
                disk_conn = sqlite3.connect(target_db_path, timeout=15.0)
                try:
                    _restore_sqlite_preserved_tables(disk_conn, preserved)
                    disk_conn.commit()
                finally:
                    disk_conn.close()

            # Restore validated media attachments
            media_files_restored = 0
            for arcname, target_path in validated_media:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(arcname) as src_file, open(target_path, 'wb') as dest_file:
                    shutil.copyfileobj(src_file, dest_file)
                media_files_restored += 1

    backup_basename = os.path.basename(backup_file_path)
    write_audit_log(
        user, "RESTORE_DATABASE", "tblBackupSetting", backup_basename,
        f"Restored clinical data from {backup_basename} ({restored_pts_count} patients). Live user accounts & audit logs preserved. Safety snapshot: {safety_snapshot_result['filename']}"
    )

    return {
        'success': True,
        'message': f"Database successfully restored from '{backup_basename}' (user accounts and audit logs preserved).",
        'restored_patients_count': restored_pts_count,
        'media_files_restored': media_files_restored,
        'safety_snapshot': safety_snapshot_result['filename'],
        'manifest': manifest
    }


def _build_lookup_map(b_cursor, model_cls, name_col='name'):
    """Builds old_id -> live model instance map for a lookup table."""
    mapping = {}
    t_name = model_cls._meta.db_table
    b_cursor.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (t_name,))
    if not b_cursor.fetchone():
        return mapping
    b_cursor.execute(f'SELECT * FROM "{t_name}";')
    pk_col = model_cls._meta.pk.column
    for r in b_cursor.fetchall():
        val = r.get(name_col)
        if not val:
            continue
        defaults = {}
        if hasattr(model_cls, 'display_order') and 'display_order' in r:
            defaults['display_order'] = r['display_order']
        if hasattr(model_cls, 'is_active') and 'is_active' in r:
            defaults['is_active'] = bool(r['is_active'])
        obj, _ = model_cls.objects.get_or_create(**{name_col: val}, defaults=defaults)
        if pk_col in r:
            mapping[r[pk_col]] = obj
        elif 'id' in r:
            mapping[r['id']] = obj
    return mapping


def merge_backup_into_database(backup_file_path, user=None):
    """
    Intelligently merges a backup archive into the active database:
    - Matches existing patients strictly by MR Number (no duplication).
    - Remaps all lookup foreign keys (State, District, DiseaseCategory, DiscussionPurpose,
      and all 4 investigation lookup tables) by name rather than raw integer IDs.
    - Prevents Zip Slip traversal on media files.
    - Never promotes Draft clinical/consensus records to Approved from an uploaded archive.
    - Fails cleanly inside an atomic transaction rather than silently ignoring errors.
    """
    if not os.path.exists(backup_file_path):
        raise FileNotFoundError(f"Backup file not found: {backup_file_path}")

    if not zipfile.is_zipfile(backup_file_path):
        raise ValueError("Selected file is not a valid ZIP backup archive.")

    username = user.username if (user and hasattr(user, 'username')) else str(user) if user else 'System'

    with tempfile.TemporaryDirectory() as temp_dir:
        with zipfile.ZipFile(backup_file_path, 'r') as zf:
            names = zf.namelist()
            if 'db.sqlite3' not in names:
                raise ValueError("Corrupt or invalid backup: archive does not contain 'db.sqlite3'.")

            # Pre-validate ALL media paths first
            media_entries = [n for n in names if n.startswith('media/') and not n.endswith('/')]
            validated_media = [(n, _safe_media_target(n[len('media/'):])) for n in media_entries]

            zf.extract('db.sqlite3', temp_dir)
            extracted_db_path = os.path.join(temp_dir, 'db.sqlite3')

            manifest = None
            if 'manifest.json' in names:
                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))

            test_conn = sqlite3.connect(extracted_db_path)
            try:
                cursor = test_conn.cursor()
                cursor.execute("PRAGMA integrity_check;")
                res = cursor.fetchone()
                if not res or res[0] != 'ok':
                    raise ValueError(f"SQLite integrity check failed on backup database: {res}")

                table_name = Patient._meta.db_table
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (table_name,))
                if not cursor.fetchone():
                    raise ValueError(f"Database does not contain expected patient table '{table_name}'.")
            finally:
                test_conn.close()

            target_snapshot_dir = os.path.dirname(backup_file_path) or get_active_backup_dir()
            safety_snapshot_result = create_backup(
                target_dir=target_snapshot_dir,
                prefix="PreMerge_SafetySnapshot_",
                user=user
            )

            def dict_factory(cursor, row):
                return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}

            b_conn = sqlite3.connect(extracted_db_path)
            b_conn.row_factory = dict_factory
            b_cursor = b_conn.cursor()

            try:
                with transaction.atomic():
                    # 1. Build remapped lookup dictionaries
                    cat_map = _build_lookup_map(b_cursor, DiseaseCategory, 'name')
                    purp_map = _build_lookup_map(b_cursor, DiscussionPurpose, 'name')
                    blood_type_map = _build_lookup_map(b_cursor, BloodSpecimenType, 'name')
                    img_type_map = _build_lookup_map(b_cursor, ImagingType, 'name')
                    img_site_map = _build_lookup_map(b_cursor, ImagingSite, 'name')
                    path_type_map = _build_lookup_map(b_cursor, PathologySpecimenType, 'name')
                    mol_type_map = _build_lookup_map(b_cursor, MolecularTestType, 'name')

                    # Geography remapping
                    state_map = {}
                    b_cursor.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (State._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{State._meta.db_table}";')
                        for sr in b_cursor.fetchall():
                            s_obj = State.objects.filter(state_name__iexact=sr.get('state_name', '')).first()
                            if not s_obj and sr.get('state_name'):
                                s_obj = State.objects.create(state_id=sr['state_id'], state_name=sr['state_name'])
                            if s_obj:
                                state_map[sr['id']] = s_obj

                    district_map = {}
                    b_cursor.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (District._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{District._meta.db_table}";')
                        for dr in b_cursor.fetchall():
                            st_obj = state_map.get(dr.get('state_id'))
                            if st_obj and dr.get('district_name'):
                                d_obj = District.objects.filter(state=st_obj, district_name__iexact=dr['district_name']).first()
                                if d_obj:
                                    district_map[dr['id']] = d_obj

                    dept_map = _build_lookup_map(b_cursor, Department, 'name')
                    desig_map = _build_lookup_map(b_cursor, Designation, 'name')
                    inst_map = _build_lookup_map(b_cursor, Institution, 'name')
                    report_type_map = _build_lookup_map(b_cursor, ReportType, 'name')
                    _build_lookup_map(b_cursor, PrimarySite, 'site')

                    # 1B. Users & Profiles (deduplicated strictly by username; preserves existing accounts & credentials)
                    users_added = 0
                    users_updated = 0
                    users_unchanged = 0
                    user_id_map = {}

                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='auth_user';")
                    if b_cursor.fetchone():
                        b_profiles_by_uid = {}
                        b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (UserProfile._meta.db_table,))
                        if b_cursor.fetchone():
                            b_cursor.execute(f'SELECT * FROM "{UserProfile._meta.db_table}";')
                            for pr_row in b_cursor.fetchall():
                                b_profiles_by_uid[pr_row['user_id']] = pr_row

                        b_cursor.execute('SELECT * FROM "auth_user";')
                        for ur in b_cursor.fetchall():
                            uname = (ur.get('username') or '').strip()
                            if not uname:
                                continue
                            prof_r = b_profiles_by_uid.get(ur['id']) or {}
                            dept_obj = dept_map.get(prof_r.get('department_id')) if prof_r.get('department_id') else None
                            desig_obj = desig_map.get(prof_r.get('designation_id')) if prof_r.get('designation_id') else None
                            inst_obj = inst_map.get(prof_r.get('institution_id')) if prof_r.get('institution_id') else None

                            existing_u = User.objects.filter(username__iexact=uname).first()
                            if not existing_u:
                                u_obj = User(
                                    username=uname,
                                    first_name=ur.get('first_name') or '',
                                    last_name=ur.get('last_name') or '',
                                    email=ur.get('email') or '',
                                    is_active=bool(ur.get('is_active', True)),
                                    is_staff=bool(ur.get('is_staff', False)),
                                    is_superuser=bool(ur.get('is_superuser', False)),
                                )
                                pwd_hash = ur.get('password') or ''
                                if pwd_hash:
                                    u_obj.password = pwd_hash
                                else:
                                    u_obj.set_unusable_password()
                                u_obj.save()

                                role_val = prof_r.get('role') or ('Admin' if u_obj.is_superuser else 'User')
                                approver_obj = user_id_map.get(prof_r.get('approved_by_id')) or (user if isinstance(user, User) else None)
                                UserProfile.objects.update_or_create(
                                    user=u_obj,
                                    defaults={
                                        'prefix': prof_r.get('prefix') or 'Dr.',
                                        'full_name': prof_r.get('full_name') or ur.get('first_name') or uname,
                                        'role': role_val,
                                        'user_level': prof_r.get('user_level') or role_val.upper(),
                                        'department': dept_obj,
                                        'designation': desig_obj,
                                        'institution': inst_obj,
                                        'in_quick_add_panel': bool(prof_r.get('in_quick_add_panel', False)),
                                        'is_approved': bool(prof_r.get('is_approved', True)),
                                        'approved_by': approver_obj,
                                    }
                                )
                                user_id_map[ur['id']] = u_obj
                                users_added += 1
                            else:
                                user_id_map[ur['id']] = existing_u
                                u_changed = False
                                if not existing_u.first_name and ur.get('first_name'):
                                    existing_u.first_name = ur['first_name']
                                    u_changed = True
                                if not existing_u.last_name and ur.get('last_name'):
                                    existing_u.last_name = ur['last_name']
                                    u_changed = True
                                if not existing_u.email and ur.get('email'):
                                    existing_u.email = ur['email']
                                    u_changed = True
                                if u_changed:
                                    existing_u.save()

                                prof_obj, p_created = UserProfile.objects.get_or_create(
                                    user=existing_u,
                                    defaults={
                                        'prefix': prof_r.get('prefix') or 'Dr.',
                                        'full_name': prof_r.get('full_name') or existing_u.first_name or existing_u.username,
                                        'role': prof_r.get('role') or ('Admin' if existing_u.is_superuser else 'User'),
                                        'user_level': (prof_r.get('role') or 'USER').upper(),
                                        'department': dept_obj,
                                        'designation': desig_obj,
                                        'institution': inst_obj,
                                        'in_quick_add_panel': bool(prof_r.get('in_quick_add_panel', False)),
                                        'is_approved': bool(prof_r.get('is_approved', True)),
                                    }
                                )
                                p_changed = p_created
                                if not p_created and prof_r:
                                    if not prof_obj.full_name and prof_r.get('full_name'):
                                        prof_obj.full_name = prof_r['full_name']
                                        p_changed = True
                                    if not prof_obj.department and dept_obj:
                                        prof_obj.department = dept_obj
                                        p_changed = True
                                    if not prof_obj.designation and desig_obj:
                                        prof_obj.designation = desig_obj
                                        p_changed = True
                                    if not prof_obj.institution and inst_obj:
                                        prof_obj.institution = inst_obj
                                        p_changed = True
                                    if p_changed:
                                        prof_obj.save()

                                if u_changed or p_changed:
                                    users_updated += 1
                                else:
                                    users_unchanged += 1

                    # 2. Patients
                    patients_added = 0
                    patients_updated = 0
                    patients_unchanged = 0

                    b_cursor.execute(f'SELECT * FROM "{Patient._meta.db_table}";')
                    for r in b_cursor.fetchall():
                        if r.get('soft_deleted'):
                            continue
                        mr = str(r['mr_no']).strip()
                        pt = Patient.objects.filter(mr_no__iexact=mr).first()

                        target_cat = cat_map.get(r.get('disease_category_id')) if r.get('disease_category_id') else None
                        target_state = state_map.get(r.get('state_id')) if r.get('state_id') else None
                        target_district = district_map.get(r.get('district_id')) if r.get('district_id') else None

                        if not pt:
                            pt = Patient(
                                mr_no=mr,
                                name=r['name'],
                                sex=r.get('sex') or 'M',
                                date_of_birth=r['date_of_birth'],
                                phone=r.get('phone') or '',
                                phone_alternate=r.get('phone_alternate') or '',
                                address=r.get('address') or '',
                                country=r.get('country') or 'India',
                                pincode=r.get('pincode') or '',
                                digipin=r.get('digipin') or '',
                                primary_treatment_site=r.get('primary_treatment_site') or '',
                                laterality=r.get('laterality') or '',
                                diagnosis=r.get('diagnosis') or '',
                                secondary_diagnoses=r.get('secondary_diagnoses') or '',
                                disease_category=target_cat,
                                state=target_state,
                                district=target_district,
                                notes=r.get('notes') or '',
                                entered_by=r.get('entered_by') or username,
                            )
                            pt.save()
                            patients_added += 1
                        else:
                            changed = False

                            def fill_if_empty(attr, val):
                                nonlocal changed
                                cur = getattr(pt, attr, None)
                                if (cur is None or str(cur).strip() in ['', 'None', 'Unknown', 'Patient']) and val:
                                    setattr(pt, attr, val)
                                    changed = True

                            fill_if_empty('name', r.get('name'))
                            fill_if_empty('sex', r.get('sex'))
                            fill_if_empty('date_of_birth', r.get('date_of_birth'))
                            fill_if_empty('phone', r.get('phone'))
                            fill_if_empty('phone_alternate', r.get('phone_alternate'))
                            fill_if_empty('address', r.get('address'))
                            fill_if_empty('pincode', r.get('pincode'))
                            fill_if_empty('digipin', r.get('digipin'))
                            fill_if_empty('primary_treatment_site', r.get('primary_treatment_site'))
                            fill_if_empty('laterality', r.get('laterality'))
                            fill_if_empty('diagnosis', r.get('diagnosis'))
                            fill_if_empty('secondary_diagnoses', r.get('secondary_diagnoses'))
                            fill_if_empty('notes', r.get('notes'))

                            if not pt.disease_category and target_cat:
                                pt.disease_category = target_cat
                                changed = True
                            if not pt.state and target_state:
                                pt.state = target_state
                                changed = True
                            if not pt.district and target_district:
                                pt.district = target_district
                                changed = True

                            if changed:
                                pt.save()
                                patients_updated += 1
                            else:
                                patients_unchanged += 1

                    # 3. Diagnoses
                    diagnoses_added = 0
                    diagnoses_updated = 0
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (Diagnosis._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{Diagnosis._meta.db_table}" WHERE Soft_Deleted = 0;')
                        for dr in b_cursor.fetchall():
                            mr = str(dr['MR_No']).strip()
                            pt = Patient.objects.filter(mr_no=mr).first()
                            if not pt:
                                continue

                            desc = (dr.get('Diagnosis_Description') or '').strip()
                            if not desc:
                                continue
                            existing_diag = pt.diagnoses.filter(diagnosis_description__iexact=desc, soft_deleted=False).first()
                            diag_cat = cat_map.get(dr.get('DiseaseCategoryID')) if dr.get('DiseaseCategoryID') else None

                            if not existing_diag:
                                Diagnosis.objects.create(
                                    patient=pt,
                                    diagnosis_sequence=dr.get('Diagnosis_Sequence', 1),
                                    date_of_diagnosis=dr.get('Date_Of_Diagnosis') or timezone.localdate(),
                                    disease_category=diag_cat,
                                    primary_site=dr.get('PrimarySite', ''),
                                    laterality=dr.get('Laterality', ''),
                                    diagnosis_description=desc,
                                    histology=dr.get('Histology', ''),
                                    histology_other=dr.get('Histology_Other', ''),
                                    grade=dr.get('Grade', ''),
                                    basis=dr.get('Basis', ''),
                                    stage_text=dr.get('Stage_Text', ''),
                                    t_status=dr.get('T_Status', ''),
                                    n_status=dr.get('N_Status', ''),
                                    m_status=dr.get('M_Status', ''),
                                    comments=dr.get('Comments', ''),
                                    is_current=bool(dr.get('Is_Current', False) and pt.diagnoses.filter(soft_deleted=False).count() == 0),
                                    entered_by=dr.get('EnteredBy', username)
                                )
                                diagnoses_added += 1
                            else:
                                diag_changed = False
                                for col, attr in [
                                    ('Histology', 'histology'), ('Grade', 'grade'), ('Basis', 'basis'),
                                    ('Stage_Text', 'stage_text'), ('T_Status', 't_status'),
                                    ('N_Status', 'n_status'), ('M_Status', 'm_status'),
                                    ('Comments', 'comments'), ('PrimarySite', 'primary_site'),
                                    ('Laterality', 'laterality')
                                ]:
                                    if not getattr(existing_diag, attr, None) and dr.get(col):
                                        setattr(existing_diag, attr, dr[col])
                                        diag_changed = True
                                if not existing_diag.disease_category and diag_cat:
                                    existing_diag.disease_category = diag_cat
                                    diag_changed = True

                                if diag_changed:
                                    existing_diag.save()
                                    diagnoses_updated += 1

                    # 4. Clinical Presentations
                    clinical_added = 0
                    clinical_updated = 0
                    clinical_map = {}

                    b_cursor.execute(f'SELECT * FROM "{ClinicalDetails._meta.db_table}";')
                    for cr in b_cursor.fetchall():
                        if cr.get('soft_deleted'):
                            continue
                        mr = str(cr['patient_id']).strip()
                        pt = Patient.objects.filter(mr_no=mr).first()
                        if not pt:
                            continue

                        def _blank_or_exact_q(field_name, raw_val):
                            val = raw_val or ''
                            if val:
                                return Q(**{field_name: val})
                            return Q(**{field_name: ''}) | Q(**{f'{field_name}__isnull': True})

                        clin = None
                        if cr.get('mdt_id'):
                            clin = ClinicalDetails.objects.filter(mdt_id=cr['mdt_id']).first()
                        if not clin and cr.get('date_mdt_planned'):
                            clin = ClinicalDetails.objects.filter(
                                patient=pt, date_mdt_planned=cr['date_mdt_planned'], soft_deleted=False
                            ).first()
                        if not clin and cr.get('examination_date'):
                            clin = ClinicalDetails.objects.filter(
                                _blank_or_exact_q('diagnosis', cr.get('diagnosis')),
                                patient=pt,
                                examination_date=cr['examination_date'],
                                soft_deleted=False,
                            ).first()
                        if not clin and not cr.get('date_mdt_planned') and not cr.get('mdt_id'):
                            clin = ClinicalDetails.objects.filter(
                                _blank_or_exact_q('diagnosis', cr.get('diagnosis')),
                                _blank_or_exact_q('presenting_complaints', cr.get('presenting_complaints')),
                                _blank_or_exact_q('examination_findings', cr.get('examination_findings')),
                                patient=pt,
                                soft_deleted=False,
                            ).first()

                        purp_obj = purp_map.get(cr['discussion_purpose_id']) if cr.get('discussion_purpose_id') else None
                        clin_cat = cat_map.get(cr['disease_category_id']) if cr.get('disease_category_id') else None

                        if not clin:
                            incoming_status = cr.get('status', 'Draft')
                            # Never allow external backup files to inject pre-Approved clinical episodes directly
                            safe_status = 'Scheduled' if incoming_status in ['Scheduled', 'Approved'] and cr.get('date_mdt_planned') else 'Draft'
                            raw_add_diag = cr.get('additional_diagnoses')
                            if isinstance(raw_add_diag, str):
                                try:
                                    raw_add_diag = json.loads(raw_add_diag)
                                except (TypeError, ValueError):
                                    raw_add_diag = []
                            if not isinstance(raw_add_diag, list):
                                raw_add_diag = []
                            new_c = ClinicalDetails(
                                patient=pt,
                                mdt_id=cr.get('mdt_id'),
                                height=cr.get('height'),
                                weight=cr.get('weight'),
                                examination_date=cr.get('examination_date'),
                                stage=cr.get('stage', ''),
                                presenting_complaints=cr.get('presenting_complaints', ''),
                                examination_findings=cr.get('examination_findings', ''),
                                prev_tx_history=cr.get('prev_tx_history', ''),
                                disease_category=clin_cat,
                                diagnosis=cr.get('diagnosis', ''),
                                diagnosis_certainty=cr.get('diagnosis_certainty') or 'Provisional',
                                secondary_diagnoses=cr.get('secondary_diagnoses', ''),
                                additional_diagnoses=raw_add_diag,
                                status=safe_status,
                                discussion_purpose=purp_obj,
                                discussion_category=cr.get('discussion_category', ''),
                                mdt_discussion_for=cr.get('mdt_discussion_for', ''),
                                date_mdt_planned=cr.get('date_mdt_planned'),
                                entered_by=cr.get('entered_by', username),
                            )
                            new_c.save()
                            clin_target = new_c
                            clinical_map[cr['clinical_id']] = new_c.clinical_id
                            clinical_added += 1
                        else:
                            clin_target = clin
                            clinical_map[cr['clinical_id']] = clin.clinical_id
                            c_changed = False

                            def fill_c_empty(attr, val):
                                nonlocal c_changed
                                cur = getattr(clin, attr, None)
                                if (cur is None or str(cur).strip() in ['', 'None', '0', '0.0']) and val:
                                    setattr(clin, attr, val)
                                    c_changed = True

                            fill_c_empty('height', cr.get('height'))
                            fill_c_empty('weight', cr.get('weight'))
                            fill_c_empty('examination_date', cr.get('examination_date'))
                            fill_c_empty('stage', cr.get('stage'))
                            fill_c_empty('diagnosis', cr.get('diagnosis'))
                            fill_c_empty('secondary_diagnoses', cr.get('secondary_diagnoses'))
                            fill_c_empty('presenting_complaints', cr.get('presenting_complaints'))
                            fill_c_empty('examination_findings', cr.get('examination_findings'))
                            fill_c_empty('prev_tx_history', cr.get('prev_tx_history'))
                            fill_c_empty('mdt_discussion_for', cr.get('mdt_discussion_for'))
                            fill_c_empty('mdt_id', cr.get('mdt_id'))
                            fill_c_empty('date_mdt_planned', cr.get('date_mdt_planned'))

                            if not clin.discussion_purpose and purp_obj:
                                clin.discussion_purpose = purp_obj
                                c_changed = True
                            if not clin.disease_category and clin_cat:
                                clin.disease_category = clin_cat
                                c_changed = True

                            if c_changed:
                                clin.save()
                                clinical_updated += 1

                    # Sync M2M discussion_purposes for imported clinical episodes
                    m2m_purp_table = ClinicalDetails.discussion_purposes.through._meta.db_table
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (m2m_purp_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{m2m_purp_table}";')
                        for mp_row in b_cursor.fetchall():
                            live_cid = clinical_map.get(mp_row.get('clinicaldetails_id'))
                            live_purp = purp_map.get(mp_row.get('discussionpurpose_id'))
                            if live_cid and live_purp:
                                live_c = ClinicalDetails.objects.filter(pk=live_cid).first()
                                if live_c:
                                    live_c.discussion_purposes.add(live_purp)

                    # 5. Diagnostic Investigations (with properly remapped lookup FKs)
                    investigations_added = 0
                    investigations_updated = 0

                    # Blood
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (BloodInvestigation._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{BloodInvestigation._meta.db_table}";')
                        for br in b_cursor.fetchall():
                            target_c = ClinicalDetails.objects.filter(pk=clinical_map.get(br['clinical_details_id'])).first()
                            spec_obj = blood_type_map.get(br.get('specimen_type_id'))
                            if not target_c or not spec_obj:
                                continue

                            inv = BloodInvestigation.objects.filter(
                                clinical_details=target_c, test_date=br['test_date'], specimen_type=spec_obj
                            ).first()
                            if not inv:
                                BloodInvestigation.objects.create(
                                    clinical_details=target_c,
                                    test_date=br['test_date'],
                                    specimen_type=spec_obj,
                                    details=br.get('details', ''),
                                    impression=br.get('impression', ''),
                                    attachment=br.get('attachment', ''),
                                    linked_to_mdt=bool(br.get('linked_to_mdt', True)),
                                    entered_by=br.get('entered_by', username)
                                )
                                investigations_added += 1
                            elif not inv.impression and br.get('impression'):
                                inv.impression = br['impression']
                                inv.save()
                                investigations_updated += 1

                    # Imaging
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (ImagingInvestigation._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{ImagingInvestigation._meta.db_table}";')
                        for ir in b_cursor.fetchall():
                            target_c = ClinicalDetails.objects.filter(pk=clinical_map.get(ir['clinical_details_id'])).first()
                            type_obj = img_type_map.get(ir.get('imaging_type_id'))
                            site_obj = img_site_map.get(ir.get('site_id'))
                            if not target_c or not type_obj or not site_obj:
                                continue

                            inv = ImagingInvestigation.objects.filter(
                                clinical_details=target_c, imaging_date=ir['imaging_date'],
                                imaging_type=type_obj, site=site_obj
                            ).first()
                            if not inv:
                                ImagingInvestigation.objects.create(
                                    clinical_details=target_c,
                                    imaging_date=ir['imaging_date'],
                                    imaging_type=type_obj,
                                    site=site_obj,
                                    context=ir.get('context', '') or '',
                                    details=ir.get('details', ''),
                                    impression=ir.get('impression', ''),
                                    attachment=ir.get('attachment', ''),
                                    linked_to_mdt=bool(ir.get('linked_to_mdt', True)),
                                    entered_by=ir.get('entered_by', username)
                                )
                                investigations_added += 1
                            elif not inv.impression and ir.get('impression'):
                                inv.impression = ir['impression']
                                inv.save()
                                investigations_updated += 1

                    # Pathology
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (PathologyInvestigation._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{PathologyInvestigation._meta.db_table}";')
                        for pr in b_cursor.fetchall():
                            target_c = ClinicalDetails.objects.filter(pk=clinical_map.get(pr['clinical_details_id'])).first()
                            spec_obj = path_type_map.get(pr.get('specimen_type_id'))
                            if not target_c or not spec_obj:
                                continue

                            inv = PathologyInvestigation.objects.filter(
                                clinical_details=target_c, path_date=pr['path_date'], specimen_type=spec_obj
                            ).first()
                            if not inv:
                                PathologyInvestigation.objects.create(
                                    clinical_details=target_c,
                                    path_date=pr['path_date'],
                                    specimen_type=spec_obj,
                                    lab_reference_no=pr.get('lab_reference_no', ''),
                                    site_of_biopsy=pr.get('site_of_biopsy', ''),
                                    details=pr.get('details', ''),
                                    impression=pr.get('impression', ''),
                                    attachment=pr.get('attachment', ''),
                                    linked_to_mdt=bool(pr.get('linked_to_mdt', True)),
                                    entered_by=pr.get('entered_by', username)
                                )
                                investigations_added += 1
                            elif not inv.impression and pr.get('impression'):
                                inv.impression = pr['impression']
                                inv.save()
                                investigations_updated += 1

                    # Molecular
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (MolecularInvestigation._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{MolecularInvestigation._meta.db_table}";')
                        for mr in b_cursor.fetchall():
                            target_c = ClinicalDetails.objects.filter(pk=clinical_map.get(mr['clinical_details_id'])).first()
                            test_obj = mol_type_map.get(mr.get('test_type_id'))
                            if not target_c or not test_obj:
                                continue

                            inv = MolecularInvestigation.objects.filter(
                                clinical_details=target_c, test_date=mr['test_date'], test_type=test_obj
                            ).first()
                            if not inv:
                                MolecularInvestigation.objects.create(
                                    clinical_details=target_c,
                                    test_date=mr['test_date'],
                                    test_type=test_obj,
                                    lab_reference_no=mr.get('lab_reference_no', ''),
                                    details=mr.get('details', ''),
                                    impression=mr.get('impression', ''),
                                    attachment=mr.get('attachment', ''),
                                    linked_to_mdt=bool(mr.get('linked_to_mdt', True)),
                                    entered_by=mr.get('entered_by', username)
                                )
                                investigations_added += 1
                            elif not inv.impression and mr.get('impression'):
                                inv.impression = mr['impression']
                                inv.save()
                                investigations_updated += 1

                    # 6. MDT Consensus (deduplicated by clinical_details or mdt_id; never auto-approve from uploaded backup)
                    consensus_added = 0
                    consensus_updated = 0
                    consensus_map = {}
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (MDTConsensus._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{MDTConsensus._meta.db_table}";')
                        for con_r in b_cursor.fetchall():
                            target_c = ClinicalDetails.objects.filter(pk=clinical_map.get(con_r['clinical_details_id'])).first()
                            if not target_c:
                                continue

                            cons = MDTConsensus.objects.filter(clinical_details=target_c).first()
                            if not cons and con_r.get('mdt_id'):
                                cons = MDTConsensus.objects.filter(mdt_id=con_r['mdt_id']).first()
                            if not cons:
                                cons = MDTConsensus.objects.create(
                                    clinical_details=target_c,
                                    mdt_id=con_r.get('mdt_id', target_c.mdt_id),
                                    date_mdt_conducted=con_r.get('date_mdt_conducted') or timezone.localdate(),
                                    attendees=con_r.get('attendees', ''),
                                    mdt_discussion=con_r.get('mdt_discussion', ''),
                                    consensus=con_r.get('consensus', ''),
                                    followup_actions=con_r.get('followup_actions', ''),
                                    status='Draft',
                                    entered_by=con_r.get('entered_by') or username,
                                )
                                consensus_added += 1
                            else:
                                cons_changed = False
                                for col, attr in [
                                    ('attendees', 'attendees'), ('mdt_discussion', 'mdt_discussion'),
                                    ('consensus', 'consensus'), ('followup_actions', 'followup_actions')
                                ]:
                                    if not getattr(cons, attr, None) and con_r.get(col):
                                        setattr(cons, attr, con_r[col])
                                        cons_changed = True
                                if not cons.date_mdt_conducted and con_r.get('date_mdt_conducted'):
                                    cons.date_mdt_conducted = con_r['date_mdt_conducted']
                                    cons_changed = True
                                if cons_changed:
                                    cons.save()
                                    consensus_updated += 1
                            consensus_map[con_r['consensus_id']] = cons

                    # Sync attendee_users M2M cleanly
                    att_table = MDTConsensus.attendee_users.through._meta.db_table
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (att_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{att_table}";')
                        for ar in b_cursor.fetchall():
                            cons_obj = consensus_map.get(ar.get('mdtconsensus_id'))
                            u_obj = user_id_map.get(ar.get('user_id'))
                            if cons_obj and u_obj:
                                cons_obj.attendee_users.add(u_obj)

                    # 6B. Uploaded Patient Reports & Clinical Photos (deduplicated)
                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (PatientReport._meta.db_table,))
                    if b_cursor.fetchone():
                        default_rt = ReportType.objects.order_by('display_order', 'id').first()
                        b_cursor.execute(f'SELECT * FROM "{PatientReport._meta.db_table}";')
                        for rr in b_cursor.fetchall():
                            if rr.get('soft_deleted'):
                                continue
                            pt = Patient.objects.filter(mr_no__iexact=str(rr.get('patient_id') or '').strip()).first()
                            if not pt:
                                continue
                            rt_obj = report_type_map.get(rr.get('report_type_id')) or default_rt
                            if not rt_obj:
                                continue
                            rel_f = rr.get('file') or ''
                            exists = PatientReport.objects.filter(
                                patient=pt, file=rel_f, soft_deleted=False
                            ).exists() if rel_f else False
                            if not exists and rel_f:
                                linked_c = ClinicalDetails.objects.filter(pk=clinical_map.get(rr.get('clinical_details_id'))).first() if rr.get('clinical_details_id') else None
                                PatientReport.objects.create(
                                    patient=pt,
                                    clinical_details=linked_c,
                                    report_type=rt_obj,
                                    title=rr.get('title') or os.path.basename(rel_f)[:200],
                                    file=rel_f,
                                    original_filename=rr.get('original_filename') or '',
                                    file_size_bytes=rr.get('file_size_bytes') or 0,
                                    mime_type=rr.get('mime_type') or '',
                                    notes=rr.get('notes') or '',
                                    uploaded_by=rr.get('uploaded_by') or username,
                                )

                    b_cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?;", (ClinicalPhoto._meta.db_table,))
                    if b_cursor.fetchone():
                        b_cursor.execute(f'SELECT * FROM "{ClinicalPhoto._meta.db_table}";')
                        for phr in b_cursor.fetchall():
                            if phr.get('soft_deleted'):
                                continue
                            linked_c = ClinicalDetails.objects.filter(pk=clinical_map.get(phr.get('clinical_details_id'))).first()
                            img_rel = phr.get('image') or ''
                            if not linked_c or not img_rel:
                                continue
                            if not ClinicalPhoto.objects.filter(clinical_details=linked_c, image=img_rel, soft_deleted=False).exists():
                                ClinicalPhoto.objects.create(
                                    clinical_details=linked_c,
                                    image=img_rel,
                                    caption=phr.get('caption') or '',
                                    original_filename=phr.get('original_filename') or '',
                                    file_size_bytes=phr.get('file_size_bytes') or 0,
                                    uploaded_by=phr.get('uploaded_by') or username,
                                )
            finally:
                b_conn.close()

            # 7. Merge Validated Media Files (without overwriting existing files)
            media_files_merged = 0
            for arcname, target_file in validated_media:
                if not target_file.exists():
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(arcname) as src_f, open(target_file, 'wb') as dest_f:
                        shutil.copyfileobj(src_f, dest_f)
                    media_files_merged += 1

    backup_basename = os.path.basename(backup_file_path)
    summary_msg = (
        f"Smart Merge from '{backup_basename}': {users_added} new users added ({users_updated} updated), "
        f"{patients_added} new patients added, {patients_updated} patients updated with missing data, {patients_unchanged} patients unchanged. "
        f"{clinical_added} new MDT presentations, {investigations_added} investigations, {consensus_added} MDT consensus records imported "
        f"(draft consensus kept non-approved for local review)."
    )
    write_audit_log(
        user, "MERGE_BACKUP", "tblBackupSetting", backup_basename, summary_msg
    )

    return {
        'success': True,
        'mode': 'merge',
        'message': summary_msg,
        'users_added': users_added,
        'users_updated': users_updated,
        'users_unchanged': users_unchanged,
        'patients_added': patients_added,
        'patients_updated': patients_updated,
        'patients_unchanged': patients_unchanged,
        'total_patients': patients_added + patients_updated + patients_unchanged,
        'diagnoses_added': diagnoses_added,
        'diagnoses_updated': diagnoses_updated,
        'clinical_added': clinical_added,
        'clinical_updated': clinical_updated,
        'investigations_added': investigations_added,
        'investigations_updated': investigations_updated,
        'consensus_added': consensus_added,
        'consensus_updated': consensus_updated,
        'media_files_merged': media_files_merged,
        'safety_snapshot': safety_snapshot_result['filename'],
        'manifest': manifest,
    }
