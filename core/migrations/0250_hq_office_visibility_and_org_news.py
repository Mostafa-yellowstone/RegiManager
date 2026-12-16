import django.db.models.deletion
from django.db import migrations, models


def bind_shared_news_to_one_organization(apps, schema_editor):
    """Shared announcements have no organization. Give each one a single home, or remove it."""
    SiteNews = apps.get_model("core", "SiteNews")
    Organization = apps.get_model("core", "Organization")
    Membership = apps.get_model("core", "OrganizationMembership")
    orphans = list(SiteNews.objects.filter(organization__isnull=True))
    if not orphans:
        return
    org_ids = list(Organization.objects.values_list("id", flat=True)[:2])
    only_org_id = org_ids[0] if len(org_ids) == 1 else None
    for item in orphans:
        target = None
        if item.published_by_id:
            homes = list(
                Membership.objects.filter(user_id=item.published_by_id, is_active=True)
                .values_list("organization_id", flat=True)
                .distinct()
            )
            if len(homes) == 1:
                target = homes[0]
        if target is None:
            target = only_org_id
        if target is None:
            item.delete()
            continue
        item.organization_id = target
        item.save(update_fields=["organization"])


def flush_pending_constraints(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0249_quote_verification"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="show_hq",
            field=models.BooleanField(
                default=True,
                help_text="Show HQ in this organization's portal. Turn off to remove it from navigation and close it for staff sessions.",
                verbose_name="Show HQ",
            ),
        ),
        migrations.AddField(
            model_name="organization",
            name="show_office",
            field=models.BooleanField(
                default=True,
                help_text="Show Office in this organization's portal. Turn off to remove it from navigation and close it for staff sessions.",
                verbose_name="Show Office",
            ),
        ),
        migrations.RunPython(bind_shared_news_to_one_organization, migrations.RunPython.noop),
        migrations.RunPython(flush_pending_constraints, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="sitenews",
            name="organization",
            field=models.ForeignKey(
                help_text="Organization this announcement belongs to. It is shown only to that organization.",
                on_delete=django.db.models.deletion.CASCADE,
                related_name="site_news",
                to="core.organization",
            ),
        ),
    ]
