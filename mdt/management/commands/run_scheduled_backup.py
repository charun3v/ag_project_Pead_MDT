from django.core.management.base import BaseCommand
from mdt.backup_service import run_scheduled_backup_if_due


class Command(BaseCommand):
    help = "Runs the configured Daily/Weekly Paediatric MDT backup if due (or when --force is passed)."

    def add_arguments(self, parser):
        parser.add_argument(
            '--force',
            action='store_true',
            help='Run scheduled backup immediately regardless of configured schedule time.',
        )

    def handle(self, *args, **options):
        force = bool(options.get('force'))
        result = run_scheduled_backup_if_due(force=force)
        if result is None:
            self.stdout.write("Scheduled backup is not due right now.")
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"Backup created: {result['filename']} -> {', '.join(result['copied_paths'])}"
            )
        )
