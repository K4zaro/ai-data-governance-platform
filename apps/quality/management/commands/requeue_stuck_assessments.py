from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from apps.quality.recovery import requeue_stuck_assessments
from apps.quality.tasks import enqueue_assessment


class Command(BaseCommand):
    help = "Ponawia oceny jakości zawieszone w PENDING lub RUNNING."

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=int, default=None)

    def handle(self, *args, minutes=None, **options):
        if minutes is not None and minutes < 1:
            raise CommandError("Próg musi wynosić co najmniej jedną minutę.")
        ids = requeue_stuck_assessments(
            timedelta(minutes=minutes) if minutes else None, enqueue=enqueue_assessment
        )
        self.stdout.write(f"Ponowiono {len(ids)} ocen.")
