from django.core.management.base import BaseCommand, CommandError

from core.models import Organization
from core.quote_automation_models import AutomationService


class Command(BaseCommand):
    help = "Issue, rotate, or revoke an n8n automation token. The token is printed once and is not stored."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", type=int, required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--rotate", action="store_true")
        parser.add_argument("--revoke", action="store_true")
        parser.add_argument("--no-resolve", action="store_true")
        parser.add_argument("--no-enqueue", action="store_true")
        parser.add_argument("--no-status", action="store_true")

    def handle(self, *args, **options):
        org = Organization.objects.filter(pk=options["organization_id"]).first()
        if org is None:
            raise CommandError("Organization was not found.")
        name = (options["name"] or "").strip()
        if not name:
            raise CommandError("Name is required.")
        existing = AutomationService.objects.filter(organization=org, name=name[:80]).first()
        if options["revoke"]:
            if existing is None:
                raise CommandError("Service was not found.")
            existing.revoke()
            self.stdout.write(self.style.SUCCESS("Revoked. The previous token no longer works."))
            return
        if options["rotate"]:
            if existing is None:
                raise CommandError("Service was not found.")
            token = existing.rotate()
            self.stdout.write(self.style.SUCCESS("Rotated. Store this token now. It cannot be shown again."))
            self.stdout.write(token)
            return
        if existing is not None:
            raise CommandError("That service already exists. Use --rotate to replace the token.")
        _service, token = AutomationService.issue(
            org,
            name,
            resolve=not options["no_resolve"],
            enqueue=not options["no_enqueue"],
            status=not options["no_status"],
        )
        self.stdout.write(self.style.SUCCESS("Created. Store this token now. It cannot be shown again."))
        self.stdout.write(token)
