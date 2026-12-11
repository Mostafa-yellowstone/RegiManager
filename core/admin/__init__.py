"""RegiManager Core admin registrations, grouped for clarity in the admin UI."""

from . import (
    carrier_credentials,
    clients,
    defense_driving,
    expenses,
    ezpass,
    hq,
    insurance,
    inventory,
    motorclub,
    organization,
    organization_backup,
    referrals,
    services,
    spaces,
    staff,
    tlc,
    licenses,
    voice,
)
from .site import patch_admin_site

patch_admin_site()

__all__ = [
    "carrier_credentials",
    "clients",
    "defense_driving",
    "expenses",
    "ezpass",
    "hq",
    "insurance",
    "inventory",
    "motorclub",
    "organization",
    "organization_backup",
    "referrals",
    "services",
    "spaces",
    "staff",
    "tlc",
    "licenses",
    "voice",
    "patch_admin_site",
]
