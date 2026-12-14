"""Deliver pending quote-automation events and notify people about jobs that are waiting.

Run this on a timer. It does not start a browser and it does not retry a carrier portal job.
Celery is installed in this project, but the deploy workflow only restarts the web service,
so this command is the worker that still runs after a restart.
"""
from django.core.management.base import BaseCommand

from core.quote_automation_dispatch import dispatch_due, notify_open_jobs


class Command(BaseCommand):
    help = "Deliver pending automatic-quote events and record human-action notices."

    def handle(self, *args, **options):
        delivered = dispatch_due()
        notices = notify_open_jobs()
        self.stdout.write(f"claimed={delivered} notices={notices}")
