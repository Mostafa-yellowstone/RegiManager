import csv
import io
import datetime
import os
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse
from django.utils.crypto import get_random_string
from openpyxl import load_workbook

from .models import Organization, Client, Vehicle
from .psb_backup import (
    backup_filename,
    export_organization_zip,
    restore_organization_from_zip,
)
from .tasks import check_registration_reminders

# Define column mapping aliases for flexibility
CLIENT_FIELDS_MAP = {
    'first_name': ['first_name', 'first', 'firstname', 'client_first_name'],
    'last_name': ['last_name', 'last', 'lastname', 'client_last_name'],
    'middle_name': ['middle_name', 'middle', 'middlename', 'client_middle_name'],
    'email': ['email', 'email_address', 'mail', 'client_email'],
    'phone_number': ['phone_number', 'phone', 'phone_no', 'client_phone_number', 'client_phone'],
    'dob': ['dob', 'date_of_birth', 'birthdate', 'birth_date', 'client_dob'],
    'gender': ['gender', 'sex', 'client_gender'],
    'ssn': ['ssn', 'social_security', 'social_security_number', 'client_ssn'],
    'driver_license': ['driver_license', 'driver_license_number', 'dl', 'dl_number', 'license_number', 'client_dl'],
    'building_no': ['building_no', 'building', 'building_number', 'client_building_no'],
    'street_address': ['street_address', 'street', 'address', 'client_street_address'],
    'apartment': ['apartment', 'apt', 'suite', 'client_apartment'],
    'city': ['city', 'client_city'],
    'state': ['state', 'client_state'],
    'zip_code': ['zip_code', 'zip', 'zipcode', 'client_zip_code', 'client_zip'],
    'county': ['county', 'client_county'],
}

VEHICLE_FIELDS_MAP = {
    'vin': ['vin', 'vin_number', 'vehicle_vin'],
    'vehicle_type': ['vehicle_type', 'type', 'vehicle_type_choice'],
    'plate_number': ['plate_number', 'plate', 'license_plate', 'plate_no'],
    'year': ['year', 'model_year'],
    'make': ['make', 'brand'],
    'model': ['model'],
    'body_type': ['body_type', 'body'],
    'color': ['color', 'colour'],
    'weight': ['weight', 'gross_weight'],
    'fuel_type': ['fuel_type', 'fuel'],
    'cylinders': ['cylinders', 'engine_cylinders'],
    'seats': ['seats', 'seating_capacity'],
    'vehicle_number': ['vehicle_number', 'internal_vehicle_number', 'veh_number'],
    'dl_number': ['dl_number', 'vehicle_dl_number'],
    'registration_effective_date': ['registration_effective_date', 'reg_effective_date'],
    'registration_expiration_date': ['registration_expiration_date', 'reg_expiration_date', 'expiration_date'],
    'plate_type': ['plate_type', 'plate_type_choice'],
    'insurance_company': ['insurance_company', 'insurance', 'carrier'],
    'insurance_policy_number': ['insurance_policy_number', 'policy_number', 'policy_no'],
    'insurance_effective_date': ['insurance_effective_date', 'ins_effective_date'],
    'insurance_expiration_date': ['insurance_expiration_date', 'ins_expiration_date'],
    'insurance_monthly_payment': ['insurance_monthly_payment', 'monthly_payment', 'monthly_insurance_payment'],
    'is_priority': ['is_priority', 'priority'],
    'odometer_reading': ['odometer_reading', 'odometer'],
    'odometer_status': ['odometer_status'],
    'max_gross_weight': ['max_gross_weight'],
    'num_axles': ['num_axles', 'axles'],
    'owner_name': ['owner_name'],
    'owner_nys_id': ['owner_nys_id', 'owner_id'],
    'owner_dob': ['owner_dob'],
    'co_registrant_name': ['co_registrant_name'],
    'co_registrant_nys_id': ['co_registrant_nys_id'],
    'co_registrant_dob': ['co_registrant_dob'],
    'has_lien': ['has_lien', 'lien'],
    'lienholder_name': ['lienholder_name'],
    'lienholder_address': ['lienholder_address'],
    'lien_filing_code': ['lien_filing_code'],
    'is_leased': ['is_leased', 'lease'],
    'lessor_name': ['lessor_name'],
    'lessor_address': ['lessor_address'],
}

def parse_date(val):
    if not val:
        return None
    if isinstance(val, (datetime.date, datetime.datetime)):
        return val.date() if isinstance(val, datetime.datetime) else val
    val_str = str(val).strip()
    if not val_str:
        return None
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%d/%m/%Y', '%Y/%m/%d', '%m-%d-%Y', '%d-%m-%Y'):
        try:
            return datetime.datetime.strptime(val_str, fmt).date()
        except ValueError:
            continue
    # Fallback iso format check
    try:
        return datetime.date.fromisoformat(val_str)
    except ValueError:
        pass
    return None

def parse_bool(val):
    if val is None:
        return False
    if isinstance(val, bool):
        return val
    val_str = str(val).strip().lower()
    return val_str in ('true', '1', 'yes', 'y', 't')

def extract_fields(row, mapping):
    result = {}
    for field_name, aliases in mapping.items():
        for alias in aliases:
            # Check direct match
            if alias in row:
                result[field_name] = row[alias]
                break
            # Check normalized key match (no spaces/underscores)
            clean_alias = alias.replace("_", "")
            found = False
            for row_key in row.keys():
                if str(row_key).replace("_", "").lower() == clean_alias:
                    result[field_name] = row[row_key]
                    found = True
                    break
            if found:
                break
    return result

def parse_xlsx(file_content):
    wb = load_workbook(filename=file_content, read_only=True, data_only=True)
    sheet = wb.active
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return []
    
    # Extract headers and normalize them
    headers = [str(cell).strip().lower().replace(" ", "_") if cell is not None else "" for cell in rows[0]]
    data_rows = []
    for r in rows[1:]:
        if all(cell is None for cell in r):
            continue
        row_dict = {}
        for idx, header in enumerate(headers):
            if header and idx < len(r):
                row_dict[header] = r[idx]
        data_rows.append(row_dict)
    return data_rows

def parse_csv(file_content):
    try:
        decoded = file_content.read().decode('utf-8')
    except UnicodeDecodeError:
        file_content.seek(0)
        decoded = file_content.read().decode('latin-1')
        
    reader = csv.DictReader(io.StringIO(decoded))
    data_rows = []
    for row in reader:
        if not any(row.values()):
            continue
        # Normalize row keys
        normalized_row = {str(k).strip().lower().replace(" ", "_"): v for k, v in row.items() if k is not None}
        data_rows.append(normalized_row)
    return data_rows

def crm_import_view(request):
    """
    Custom view for importing CRM data inside Django Admin.
    Checks authentication and admin privileges automatically.
    """
    organizations = Organization.objects.filter(is_active=True).order_by('name')
    results = None

    if request.method == 'POST':
        org_id = request.POST.get('organization')
        uploaded_file = request.FILES.get('crm_file')
        
        if not org_id or not uploaded_file:
            messages.error(request, "Please select an organization and upload a valid file.")
        else:
            org = get_object_or_404(Organization, id=org_id)
            filename = uploaded_file.name.lower()
            
            try:
                if filename.endswith('.xlsx'):
                    data_rows = parse_xlsx(uploaded_file)
                elif filename.endswith('.csv'):
                    data_rows = parse_csv(uploaded_file)
                else:
                    raise ValueError("Unsupported file format. Please upload a .csv or .xlsx file.")
                
                clients_created = 0
                clients_updated = 0
                vehicles_created = 0
                vehicles_updated = 0
                errors = []
                
                for idx, row in enumerate(data_rows, start=2): # Headers are row 1
                    try:
                        with transaction.atomic():
                            client_data = extract_fields(row, CLIENT_FIELDS_MAP)
                            vehicle_data = extract_fields(row, VEHICLE_FIELDS_MAP)
                            
                            first_name = str(client_data.get('first_name') or '').strip()
                            last_name = str(client_data.get('last_name') or '').strip()
                            
                            if not first_name or not last_name:
                                raise ValueError("Missing required client fields (first_name, last_name)")
                            
                            # Parse dates and normalize options
                            dob = parse_date(client_data.get('dob'))
                            gender = str(client_data.get('gender') or '').strip().lower()
                            if gender not in [c[0] for c in Client.GENDER_CHOICES]:
                                gender = 'prefer_not_to_say'
                            
                            email = str(client_data.get('email') or '').strip() or None
                            phone = str(client_data.get('phone_number') or '').strip()
                            dl = str(client_data.get('driver_license') or '').strip().upper()
                            
                            # Duplicate checking logic for clients
                            client = None
                            client_qs = Client.objects.filter(
                                first_name__iexact=first_name,
                                last_name__iexact=last_name,
                                organization=org
                            )
                            if dl:
                                client = client_qs.filter(driver_license__iexact=dl).first()
                            if not client and email:
                                client = client_qs.filter(email__iexact=email).first()
                            if not client and phone:
                                client = client_qs.filter(phone_number=phone).first()
                            if not client:
                                client = client_qs.first()
                                
                            is_new_client = False
                            if not client:
                                client = Client(
                                    organization=org,
                                    first_name=first_name,
                                    last_name=last_name
                                )
                                is_new_client = True
                            
                            # Update client attributes
                            if 'middle_name' in client_data:
                                client.middle_name = str(client_data['middle_name'] or '').strip()
                            if 'email' in client_data:
                                client.email = email
                            if 'phone_number' in client_data:
                                client.phone_number = phone
                            if dob:
                                client.dob = dob
                            if gender:
                                client.gender = gender
                            if 'ssn' in client_data:
                                client.ssn = str(client_data['ssn'] or '').strip()
                            if dl:
                                client.driver_license = dl
                                
                            # Address fields mapping
                            for addr_f in ['building_no', 'street_address', 'apartment', 'city', 'state', 'zip_code', 'county']:
                                if addr_f in client_data:
                                    val = str(client_data[addr_f] or '').strip()
                                    if addr_f == 'state':
                                        val = val.upper()[:2]
                                        if val not in [s[0] for s in Client.US_STATES]:
                                            val = 'NY'
                                    setattr(client, addr_f, val)
                            
                            client.save()
                            if is_new_client:
                                clients_created += 1
                            else:
                                clients_updated += 1
                                
                            # Handle Vehicle data if VIN is present
                            vin = str(vehicle_data.get('vin') or '').strip().upper()
                            if vin:
                                if len(vin) != 17 or any(c in vin for c in "IOQ"):
                                    raise ValueError(f"Invalid VIN format: '{vin}'. Must be exactly 17 alphanumeric characters and contain no I, O, or Q.")
                                    
                                vehicle = Vehicle.objects.filter(
                                    vin=vin, client__organization_id=client.organization_id
                                ).first()
                                is_new_vehicle = False
                                if not vehicle:
                                    auto_vnum = f"VEH-{get_random_string(6, allowed_chars='0123456789')}"
                                    vehicle = Vehicle(
                                        client=client,
                                        vin=vin,
                                        vehicle_number=auto_vnum
                                    )
                                    is_new_vehicle = True
                                else:
                                    vehicle.client = client # Link/Re-link to correct client
                                
                                # Update fields
                                vehicle.year = int(vehicle_data['year']) if vehicle_data.get('year') else None
                                if 'make' in vehicle_data:
                                    vehicle.make = str(vehicle_data['make'] or '').strip()
                                if 'model' in vehicle_data:
                                    vehicle.model = str(vehicle_data['model'] or '').strip()
                                if 'color' in vehicle_data:
                                    vehicle.color = str(vehicle_data['color'] or '').strip()
                                if 'weight' in vehicle_data:
                                    vehicle.weight = str(vehicle_data['weight'] or '').strip()
                                if 'cylinders' in vehicle_data:
                                    vehicle.cylinders = str(vehicle_data['cylinders'] or '').strip()
                                if 'seats' in vehicle_data:
                                    vehicle.seats = str(vehicle_data['seats'] or '').strip()
                                if 'plate_number' in vehicle_data:
                                    vehicle.plate_number = str(vehicle_data['plate_number'] or '').strip()
                                
                                # Choices Normalization
                                vtype = str(vehicle_data.get('vehicle_type') or '').strip().lower()
                                if vtype in [t[0] for t in Vehicle.VEHICLE_TYPES]:
                                    vehicle.vehicle_type = vtype
                                ptype = str(vehicle_data.get('plate_type') or '').strip().lower()
                                if ptype in [t[0] for t in Vehicle.PLATE_TYPES]:
                                    vehicle.plate_type = ptype
                                ftype = str(vehicle_data.get('fuel_type') or '').strip().lower()
                                if ftype in [f[0] for f in Vehicle.FUEL_TYPES]:
                                    vehicle.fuel_type = ftype
                                btype = str(vehicle_data.get('body_type') or '').strip().lower()
                                if btype in [b[0] for b in Vehicle.BODY_TYPES]:
                                    vehicle.body_type = btype
                                    
                                # Parse dates
                                vehicle.registration_effective_date = parse_date(vehicle_data.get('registration_effective_date'))
                                vehicle.registration_expiration_date = parse_date(vehicle_data.get('registration_expiration_date'))
                                vehicle.insurance_effective_date = parse_date(vehicle_data.get('insurance_effective_date'))
                                vehicle.insurance_expiration_date = parse_date(vehicle_data.get('insurance_expiration_date'))
                                
                                # Insurance and booleans
                                if 'insurance_company' in vehicle_data:
                                    vehicle.insurance_company = str(vehicle_data['insurance_company'] or '').strip()
                                if 'insurance_policy_number' in vehicle_data:
                                    vehicle.insurance_policy_number = str(vehicle_data['insurance_policy_number'] or '').strip()
                                vehicle.is_priority = parse_bool(vehicle_data.get('is_priority'))
                                
                                # Tech/MV82 and Lienholder information
                                for extra_f in ['odometer_reading', 'odometer_status', 'max_gross_weight', 'num_axles',
                                                'owner_name', 'owner_nys_id', 'co_registrant_name', 'co_registrant_nys_id',
                                                'lienholder_name', 'lienholder_address', 'lien_filing_code',
                                                'lessor_name', 'lessor_address']:
                                    if extra_f in vehicle_data:
                                        setattr(vehicle, extra_f, str(vehicle_data[extra_f] or '').strip())
                                        
                                vehicle.owner_dob = parse_date(vehicle_data.get('owner_dob'))
                                vehicle.co_registrant_dob = parse_date(vehicle_data.get('co_registrant_dob'))
                                vehicle.has_lien = parse_bool(vehicle_data.get('has_lien'))
                                vehicle.is_leased = parse_bool(vehicle_data.get('is_leased'))
                                
                                vehicle.save()
                                if is_new_vehicle:
                                    vehicles_created += 1
                                else:
                                    vehicles_updated += 1
                                    
                    except Exception as row_err:
                        errors.append({
                            'row': idx,
                            'message': str(row_err)
                        })
                
                # Check for registrations/reminders automation trigger
                if vehicles_created > 0 or vehicles_updated > 0:
                    check_registration_reminders.delay()
                    
                results = {
                    'clients_created': clients_created,
                    'clients_updated': clients_updated,
                    'vehicles_created': vehicles_created,
                    'vehicles_updated': vehicles_updated,
                    'errors': errors
                }
                messages.success(request, "CRM data processing completed successfully.")
            except Exception as e:
                messages.error(request, f"Failed to parse file: {str(e)}")
                
    return render(request, 'admin/crm_import.html', {
        'organizations': organizations,
        'results': results,
        'title': 'CRM Data Import'
    })


def kintone_import_view(request):
    """Import Kintone client, vehicle, transaction, and document exports as one profile."""
    from .kintone_import import copy_uploaded_zip, kintone_import_status, start_kintone_import

    organizations = Organization.objects.filter(is_active=True).order_by("name")
    job = kintone_import_status((request.GET.get("job") or "").strip())
    if request.method == "POST":
        org_id = request.POST.get("organization")
        bundle = request.FILES.get("bundle_zip") or request.FILES.get("documents_zip")
        if not org_id or not bundle:
            messages.error(request, "Upload a zip that contains the client sheet and the vehicle sheet.")
        else:
            org = get_object_or_404(Organization, id=org_id)
            try:
                bundle_path = copy_uploaded_zip(bundle)
                job_id = start_kintone_import(
                    org.id,
                    request.user.id,
                    bundle_path,
                    bundle.name,
                    request.POST.get("link_column") or "",
                )
            except Exception as exc:
                messages.error(request, f"Import failed: {exc}")
            else:
                return redirect(f"{request.path}?job={job_id}")
    return render(request, "admin/kintone_import.html", {
        "organizations": organizations,
        "job": job,
        "results": (job or {}).get("results"),
        "title": "Kintone Import",
    })


def _resolve_server_path(path_str: str, is_directory: bool = False) -> str | None:
    """
    Resolve a file or directory path, handling Windows-to-WSL/Linux cross-platform mapping.
    """
    if not path_str:
        return None
    raw = path_str.strip().strip("\"'").rstrip("/\\")
    if not raw:
        return None

    checker = os.path.isdir if is_directory else os.path.isfile

    # 1. Exact match
    if checker(raw):
        return os.path.normpath(raw)

    # 2. Forward-slash normalized match
    alt = raw.replace("\\", "/")
    if checker(alt):
        return os.path.normpath(alt)

    # 3. WSL / Docker host mapping (when server runs on Linux but path is Windows e.g. C:\...)
    import re
    m = re.match(r"^([A-Za-z]):[\\/](.*)", raw)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/").strip("/")
        for candidate in [
            f"/mnt/{drive}/{rest}",        # WSL
            f"/{drive}/{rest}",            # Docker / Git Bash
            f"/host_mnt/{drive}/{rest}",   # Docker Desktop on Windows/Mac
            f"/media/{drive}/{rest}",
        ]:
            if checker(candidate):
                return os.path.normpath(candidate)

    return None


def kintone_records_import_view(request):
    """
    Import records.csv + Attachments/ folder from a Kintone backup.

    The admin uploads only the CSV (small, ~100–500 KB).  Attachment files are
    read directly from a directory on the **server** (given as a text field),
    so the 5+ GB attachment folder never needs to be uploaded or zipped.

    Processing runs in a background thread so the request returns immediately
    and the page polls for progress every 4 seconds.
    """
    from .kintone_flatfile_import import (
        flatfile_import_status,
        start_flatfile_import,
    )
    from django.http import JsonResponse
    import tempfile, os

    organizations = Organization.objects.filter(is_active=True).order_by("name")
    job_key = (request.GET.get("job") or "").strip()
    job = flatfile_import_status(job_key)

    if request.GET.get("format") == "json" or request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse(job or {"status": "none"})

    if request.method == "POST":
        org_id          = request.POST.get("organization")
        csv_file        = request.FILES.get("records_csv")
        csv_server_path = (request.POST.get("csv_server_path") or "").strip().strip("\"'")
        attachments_dir_raw = (request.POST.get("attachments_dir") or "").strip().strip("\"'")
        link_column     = (request.POST.get("link_column") or "").strip()

        errors = []
        if not org_id:
            errors.append("Please select an office.")

        csv_path = None
        is_temp_csv = False

        if csv_file:
            try:
                handle, csv_path = tempfile.mkstemp(suffix=".csv")
                os.close(handle)
                with open(csv_path, "wb") as fh:
                    for chunk in csv_file.chunks():
                        fh.write(chunk)
                is_temp_csv = True
            except Exception as e:
                errors.append(f"Failed to process uploaded CSV: {e}")
        elif csv_server_path:
            resolved_csv = _resolve_server_path(csv_server_path, is_directory=False)
            if resolved_csv:
                csv_path = resolved_csv
                is_temp_csv = False
            else:
                errors.append(
                    f"records.csv not found at server path: '{csv_server_path}'. "
                    f"If the web application is running on a remote server or in Docker, "
                    f"please use the 'Upload records.csv' file picker instead."
                )
        else:
            errors.append("Please upload records.csv or specify its path on the server.")

        resolved_attachments_dir = None
        if attachments_dir_raw:
            resolved_attachments_dir = _resolve_server_path(attachments_dir_raw, is_directory=True)
            if not resolved_attachments_dir:
                errors.append(
                    f"Attachments directory not found on the server: '{attachments_dir_raw}'. "
                    f"Note: If your Django web server is running on a remote host (cloud/VPS), "
                    f"it cannot access files on your local Windows PC drive (C:). "
                    f"Either leave this field blank to import all client profiles now, "
                    f"or run the import locally in your terminal using: "
                    f"python manage.py import_kintone_records --org-id {org_id or '<ID>'} --csv \"{csv_server_path or 'path/to/records.csv'}\" --attachments \"{attachments_dir_raw}\""
                )

        if errors:
            for msg in errors:
                messages.error(request, msg)
            if is_temp_csv and csv_path and os.path.exists(csv_path):
                try:
                    os.remove(csv_path)
                except OSError:
                    pass
        else:
            org = get_object_or_404(Organization, id=org_id)
            try:
                job_id = start_flatfile_import(
                    org.id,
                    request.user.id,
                    csv_path,
                    resolved_attachments_dir,
                    link_column,
                    is_temp_csv=is_temp_csv,
                )
            except Exception as exc:
                messages.error(request, f"Import failed to start: {exc}")
                if is_temp_csv and csv_path and os.path.exists(csv_path):
                    try:
                        os.remove(csv_path)
                    except OSError:
                        pass
            else:
                return redirect(f"{request.path}?job={job_id}")

    return render(request, "admin/kintone_records_import.html", {
        "organizations": organizations,
        "job":           job,
        "results":       (job or {}).get("results"),
        "progress":      (job or {}).get("progress"),
        "title":         "Import records.csv",
    })


def _require_superuser(request):
    if not request.user.is_authenticated or not request.user.is_superuser:
        raise PermissionDenied("PSB backup and restore are limited to superusers.")


@staff_member_required
def psb_backup_download(request, org_id):
    """
    Download the comprehensive PSB backup zip (same builder as portal automation):
    restore package + Clients/<true name>/… with real document titles.
    """
    _require_superuser(request)
    organization = get_object_or_404(Organization, pk=org_id)
    try:
        payload = export_organization_zip(organization)
    except Exception as exc:
        messages.error(request, f"Backup download failed: {exc}")
        return redirect("admin:core_organization_change", org_id)
    response = HttpResponse(payload, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{backup_filename(organization)}"'
    response["Content-Length"] = str(len(payload))
    return response


@staff_member_required
def psb_backup_import(request):
    """
    Restore a PSB backup zip into a chosen organization.

    Wipes that PSB's tenant data first, then reloads from the archive.
    """
    _require_superuser(request)
    organizations = Organization.objects.order_by("name")
    result = None

    if request.method == "POST":
        org_id = request.POST.get("organization")
        confirm_name = (request.POST.get("confirm_name") or "").strip()
        uploaded = request.FILES.get("backup_file")
        acknowledge = request.POST.get("acknowledge_wipe") == "on"

        if not org_id or not uploaded:
            messages.error(request, "Select a target PSB and upload a .zip backup file.")
        elif not acknowledge:
            messages.error(
                request,
                "You must acknowledge that existing data in the target PSB will be permanently replaced.",
            )
        elif not uploaded.name.lower().endswith(".zip"):
            messages.error(request, "Backup must be a .zip file exported from RegiManager.")
        else:
            org = get_object_or_404(Organization, pk=org_id)
            try:
                zip_bytes = uploaded.read()
                result = restore_organization_from_zip(
                    org,
                    zip_bytes,
                    confirm_name=confirm_name,
                )
                messages.success(
                    request,
                    f"Restored backup into “{org.name}”. "
                    f"Source: {result.get('source_organization_name') or 'unknown'} "
                    f"({result.get('exported_at') or 'n/a'}).",
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            except Exception as exc:
                messages.error(request, f"Restore failed: {exc}")

    return render(
        request,
        "admin/psb_backup_import.html",
        {
            "organizations": organizations,
            "result": result,
            "title": "Restore PSB Backup",
        },
    )
