import os
import json
import csv
import io
import zipfile
from pathlib import Path
from datetime import date, timedelta, datetime, time
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.conf import settings
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.contrib import messages
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden, HttpResponseNotAllowed, FileResponse, Http404
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.db import transaction
from django.db.models import Q
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from .text_utils import format_title_case

from .models import (
    Patient, ClinicalDetails, MDTConsensus, State, District, PrimarySite,
    BloodInvestigation, ImagingInvestigation, PathologyInvestigation, MolecularInvestigation,
    AuditLog, UserProfile, DiscussionPurpose, MDTPanelMember, Department, Designation,
    Institution, DiseaseCategory, Diagnosis, MDTDefaultSchedule, get_next_mdt_date, BackupSetting,
    ReportType, PatientReport, ClinicalPhoto
)
from .forms import (
    PatientForm, ClinicalDetailsForm, MDTConsensusForm, MDTDefaultScheduleForm,
    BloodInvestigationForm, ImagingInvestigationForm, PathologyInvestigationForm, MolecularInvestigationForm
)
from .services import (
    generate_next_mdt_id, write_audit_log, cascade_diagnosis, get_consolidated_investigations,
    reschedule_clinical_episode, snapshot_consensus_state, record_consensus_version
)
from .permissions import (
    is_admin as perm_is_admin, can_register_patient, can_view_clinical,
    can_edit_clinical, can_reschedule_mdt, can_edit_investigations,
    can_edit_uploaded_reports, can_edit_consensus, can_approve_consensus,
    can_manage_validation_rules,
)
from .validators import get_or_create_field_config
from .media_utils import (
    validate_and_process_report_upload, validate_and_compress_clinical_photo,
    group_patient_reports_by_type,
)
from .ai_cdis_bridge import (
    apply_provenance_from_post,
    build_investigation_proposal,
    get_clinician_display_name,
    notify_aicdis_after_save,
    register_patient_report_with_aicdis,
    sync_patient_report_status,
)
from .lookup_config import LOOKUP_CONFIG, get_lookup_config


def _safe_redirect_url(request, candidate, fallback='dashboard'):
    """Validates redirect targets to prevent open-redirect vulnerabilities."""
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def is_admin_user(user):
    """Checks strictly for Admin / superuser (SubAdmin shares Consultant clinical rights)."""
    return perm_is_admin(user)


def is_admin_only(user):
    """Checks strictly for Administrator / superuser privileges."""
    return perm_is_admin(user)


def _get_active_report_types():
    return ReportType.objects.filter(is_active=True).order_by('display_order', 'name')


def _save_patient_report_uploads(request, patient, clinical=None):
    """
    Processes multi-file report uploads (JPG/PNG/PDF) with manual file titles,
    ReportType lookup categories, and automatic image compression.
    Returns (saved_count, errors_list).
    """
    files = request.FILES.getlist('report_files')
    titles = request.POST.getlist('report_titles')
    type_ids = request.POST.getlist('report_types')
    notes_list = request.POST.getlist('report_notes')

    if not files:
        return 0, []

    default_rt = _get_active_report_types().first() or ReportType.objects.order_by('display_order', 'id').first()
    saved_count = 0
    errors = []

    for idx, f in enumerate(files):
        if not f:
            continue
        raw_title = titles[idx].strip() if idx < len(titles) and titles[idx] else ''
        raw_type_id = type_ids[idx].strip() if idx < len(type_ids) and type_ids[idx] else ''
        raw_note = notes_list[idx].strip() if idx < len(notes_list) and notes_list[idx] else ''

        rt_obj = None
        if raw_type_id.isdigit():
            rt_obj = ReportType.objects.filter(id=int(raw_type_id), is_active=True).first()
        rt_obj = rt_obj or default_rt
        if not rt_obj:
            errors.append(f"'{f.name}': No active Report Type configured.")
            continue

        try:
            processed_file, mime_type, final_size = validate_and_process_report_upload(f)
        except ValidationError as exc:
            errors.extend(exc.messages)
            continue

        title = raw_title or os.path.splitext(os.path.basename(f.name))[0][:200]
        rep = PatientReport.objects.create(
            patient=patient,
            clinical_details=clinical,
            report_type=rt_obj,
            title=title,
            file=processed_file,
            original_filename=os.path.basename(f.name)[:255],
            file_size_bytes=final_size,
            mime_type=mime_type,
            notes=raw_note,
            uploaded_by=request.user.username,
        )
        saved_count += 1
        write_audit_log(
            request.user,
            "UPLOAD_PATIENT_REPORT",
            "tblPatientReport",
            patient.mr_no,
            f"Uploaded '{rep.title}' [{rt_obj.name}] ({rep.file_size_display})"
        )
        register_patient_report_with_aicdis(
            rep,
            request.user,
            auto_classify=(raw_type_id == 'auto'),
        )

    return saved_count, errors


def _save_clinical_photos(request, clinical):
    """
    Processes clinical examination photograph uploads with automatic compression.
    Returns (saved_count, errors_list).
    """
    files = request.FILES.getlist('clinical_photos')
    captions = request.POST.getlist('clinical_photo_captions')
    if not files:
        return 0, []

    saved_count = 0
    errors = []
    for idx, f in enumerate(files):
        if not f:
            continue
        caption = captions[idx].strip() if idx < len(captions) and captions[idx] else ''
        try:
            processed_img, _mime, final_size = validate_and_compress_clinical_photo(f)
        except ValidationError as exc:
            errors.extend(exc.messages)
            continue

        photo = ClinicalPhoto.objects.create(
            clinical_details=clinical,
            image=processed_img,
            caption=caption[:200],
            original_filename=os.path.basename(f.name)[:255],
            file_size_bytes=final_size,
            uploaded_by=request.user.username,
        )
        saved_count += 1
        write_audit_log(
            request.user,
            "UPLOAD_CLINICAL_PHOTO",
            "tblClinicalPhoto",
            clinical.patient.mr_no,
            f"Clinical #{clinical.clinical_id}: Photo #{photo.id} ({photo.caption or photo.original_filename}, {photo.file_size_display})"
        )
    return saved_count, errors



# ==========================================
# Authentication & Dashboard
# ==========================================

@sensitive_post_parameters('password')
@never_cache
@ensure_csrf_cookie
def login_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == 'POST':
        uname = request.POST.get('username', '').strip()
        pword = request.POST.get('password', '').strip()
        now = timezone.now()

        user_match = User.objects.filter(username__iexact=uname).select_related('profile').first()
        profile = getattr(user_match, 'profile', None) if user_match else None

        # Check temporary account lockout before authenticating
        if profile and profile.locked_until and profile.locked_until > now:
            write_audit_log(None, "LOGIN_BLOCKED_LOCKED", "tblUsers", uname, "Login attempt during temporary lockout")
            messages.error(request, "Invalid username or password. Account may be temporarily locked; please try again later.")
            return render(request, 'registration/login.html')

        lookup_username = user_match.username if user_match else uname
        user = authenticate(request, username=lookup_username, password=pword)
        is_approved = (profile.is_approved if profile else True)

        if user is not None and user.is_active and is_approved:
            if profile and (profile.failed_login_count or profile.locked_until):
                profile.failed_login_count = 0
                profile.locked_until = None
                profile.last_failed_login = None
                profile.save(update_fields=['failed_login_count', 'locked_until', 'last_failed_login'])

            login(request, user)
            write_audit_log(user, "LOGIN", "tblUsers", user.username, "Successful web login")
            next_url = _safe_redirect_url(request, request.GET.get('next', ''), fallback='dashboard')
            return redirect(next_url)

        # Record failed login attempt without leaking username existence
        if profile:
            if profile.last_failed_login and (now - profile.last_failed_login) > timedelta(minutes=15):
                profile.failed_login_count = 0
            profile.failed_login_count += 1
            profile.last_failed_login = now
            if profile.failed_login_count >= 5:
                profile.locked_until = now + timedelta(minutes=15)
                write_audit_log(None, "LOGIN_LOCKED", "tblUsers", user_match.username, "Locked for 15 minutes after 5 failed attempts")
            profile.save(update_fields=['failed_login_count', 'last_failed_login', 'locked_until'])

        messages.error(request, "Invalid username or password.")

    return render(request, 'registration/login.html')


def csrf_failure_view(request, reason=""):
    """
    Friendly HTTP 403 CSRF error page (instead of Django's raw technical page)
    with a 1-click reload button for stale/restored tabs or blocked cookies.
    """
    login_url = reverse('login')
    retry_url = login_url if request.path == login_url else (request.get_full_path() or reverse('dashboard'))
    return render(
        request,
        'mdt/csrf_failure.html',
        {
            'retry_url': retry_url,
            'is_login_page': request.path == login_url,
        },
        status=403,
    )


@sensitive_post_parameters('password', 'confirm_password')
@never_cache
@ensure_csrf_cookie
def register_account_view(request):
    """
    Public self-registration page accessible from Login screen (similar to Scheduler app).
    Prompts for: Prefix (Dr., Mr, Mrs, Ms, Prof.), Full Name, Username, Clinical Department, Designation, Password, Retype Password.
    Designation directly specifies the clinician's title and determines team role permissions.
    Saves account with is_active=False and is_approved=False.
    Displays clear message: 'Wait for Admin approval'.
    """
    if request.user.is_authenticated:
        return redirect('dashboard')

    prefixes = ['Dr.', 'Mr', 'Mrs', 'Ms', 'Prof.']
    departments = Department.objects.filter(is_active=True).order_by('name')
    designations = Designation.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        prefix = request.POST.get('prefix', 'Dr.').strip()
        first_name = format_title_case(request.POST.get('first_name', ''))
        username = request.POST.get('username', '').strip().lower()
        dept_id = request.POST.get('department', '').strip()
        desig_id = request.POST.get('designation', '').strip()
        password = request.POST.get('password', '').strip()
        confirm_password = request.POST.get('confirm_password', '').strip()

        errors = []
        if not first_name:
            errors.append("Full Name / Doctor Name is required.")
        if not username:
            errors.append("Username / Login ID is required.")
        if not desig_id:
            errors.append("Designation is required.")
        if not password:
            errors.append("Password is required.")
        else:
            try:
                validate_password(password)
            except ValidationError as ve:
                errors.extend(ve.messages)
        if password != confirm_password:
            errors.append("Passwords do not match. Please retype carefully.")
        if User.objects.filter(username__iexact=username).exists():
            errors.append(f"Username '{username}' is already in use. Please choose another username.")

        if errors:
            for err in errors:
                messages.error(request, err)
            return render(request, 'registration/register_account.html', {
                'prefixes': prefixes,
                'departments': departments,
                'designations': designations,
                'selected_prefix': prefix,
                'first_name': first_name,
                'username': username,
                'selected_dept': dept_id,
                'selected_desig': desig_id,
            })

        dept = Department.objects.filter(id=dept_id).first() if dept_id.isdigit() else None
        desig = Designation.objects.filter(id=desig_id).first() if desig_id.isdigit() else None

        # Automatically infer team role from designation
        if desig:
            d_name = desig.name.lower()
            if any(k in d_name for k in ['resident', 'fellow']):
                role = 'Resident'
            elif any(k in d_name for k in ['physic', 'rso']):
                role = 'Physics'
            elif any(k in d_name for k in ['nurs']):
                role = 'Nursing'
            else:
                role = 'Consultant'
        else:
            role = 'Consultant'

        new_user = User.objects.create_user(
            username=username,
            first_name=first_name,
            password=password,
            is_active=False  # Crucial: login blocked until administrator approval
        )

        UserProfile.objects.create(
            user=new_user,
            prefix=prefix,
            full_name=first_name,
            role=role,
            user_level=role.upper(),
            department=dept,
            designation=desig,
            is_approved=False,
            in_quick_add_panel=True
        )

        write_audit_log(
            new_user,
            "USER_REGISTRATION_SUBMITTED",
            "tblUsers",
            username,
            f"New user registration submitted for {prefix} {first_name} (Username: {username}, Designation: {desig.name if desig else 'None'}, Role: {role}, Dept: {dept.name if dept else 'None'}). Awaiting Administrator approval."
        )

        messages.success(
            request,
            f"Account created successfully for {prefix} {first_name}! Your account is queued for Administrator review. Please wait for Admin approval before logging in."
        )
        return redirect('login')

    return render(request, 'registration/register_account.html', {
        'prefixes': prefixes,
        'departments': departments,
        'designations': designations,
        'selected_prefix': 'Dr.',
    })


@login_required
def logout_view(request):
    reason = request.GET.get('reason', '').strip()
    if reason == 'inactivity':
        mins = max(1, round(int(getattr(settings, 'SESSION_COOKIE_AGE', 300)) / 60))
        write_audit_log(
            request.user,
            "AUTO_LOGOUT_INACTIVITY",
            "tblUsers",
            request.user.username,
            f"User auto-logged out after {mins} minute(s) of inactivity",
        )
        logout(request)
        messages.warning(
            request,
            f"You were automatically logged out due to {mins} minutes of inactivity. Please sign in again.",
        )
    else:
        write_audit_log(request.user, "LOGOUT", "tblUsers", request.user.username, "User logged out")
        logout(request)
    return redirect('login')


@login_required
@never_cache
def session_keepalive_view(request):
    """Refreshes the active user session while typing/navigating without page reload."""
    return JsonResponse({
        'ok': True,
        'timeout_seconds': int(getattr(settings, 'SESSION_COOKIE_AGE', 300)),
    })


@login_required
def dashboard(request):
    today = timezone.localdate()
    ten_days_later = today + timedelta(days=10)

    # 1. Upcoming MDTs (next 10 days, non-deleted, not yet approved in MDT Consensus)
    upcoming_mdts = ClinicalDetails.objects.filter(
        soft_deleted=False,
        patient__soft_deleted=False,
        date_mdt_planned__gte=today,
        date_mdt_planned__lte=ten_days_later,
    ).exclude(
        consensus__status='Approved'
    ).select_related('patient', 'consensus', 'discussion_purpose').prefetch_related('discussion_purposes').order_by('date_mdt_planned', 'clinical_id')

    # 2. Recent Conducted MDTs (Approved consensus, top 10, non-deleted)
    recent_mdts = MDTConsensus.objects.filter(
        status='Approved',
        clinical_details__soft_deleted=False,
        clinical_details__patient__soft_deleted=False,
    ).select_related('clinical_details', 'clinical_details__patient').order_by('-date_mdt_conducted')[:10]

    # Metrics
    pending_mdt_count = ClinicalDetails.objects.filter(
        soft_deleted=False,
        patient__soft_deleted=False,
    ).filter(
        Q(consensus__status='Draft')
        | Q(consensus__isnull=True, date_mdt_planned__isnull=False)
        | Q(consensus__isnull=True, status='Scheduled')
    ).exclude(
        consensus__status='Approved'
    ).distinct().count()

    stats = {
        'total_patients': Patient.objects.filter(soft_deleted=False).count(),
        'upcoming_count': upcoming_mdts.count(),
        'recent_count': recent_mdts.count(),
        'draft_clinicals': ClinicalDetails.objects.filter(soft_deleted=False, patient__soft_deleted=False, status='Draft').count(),
        'pending_mdt': pending_mdt_count,
    }

    context = {
        'stats': stats,
        'upcoming_mdts': upcoming_mdts,
        'recent_mdts': recent_mdts,
        'today': today,
    }
    return render(request, 'mdt/dashboard.html', context)


# ==========================================
# Patient Registration & Search
# ==========================================

@login_required
def patient_search(request):
    query = request.GET.get('q', '').strip()
    selected_patient = None
    patient_history = []
    patient_matches = []
    all_patients = None
    is_admin = is_admin_only(request.user)
    active_pts = Patient.objects.filter(soft_deleted=False)

    if query:
        patients = active_pts.filter(
            Q(mr_no__icontains=query) | Q(name__icontains=query) | Q(phone__icontains=query)
        )

        if patients.count() == 1:
            selected_patient = patients.first()
        elif patients.count() > 1:
            exact = active_pts.filter(mr_no__iexact=query).first()
            if exact:
                selected_patient = exact
            else:
                patient_matches = patients[:30]
        else:
            messages.warning(request, f"No patient found matching '{query}'.")

    mr = request.GET.get('mr', '').strip()
    if mr:
        selected_patient = active_pts.filter(mr_no=mr).first()

    if selected_patient:
        patient_history = ClinicalDetails.objects.filter(
            patient=selected_patient, soft_deleted=False
        ).select_related('consensus', 'disease_category', 'discussion_purpose').prefetch_related('discussion_purposes').order_by('-clinical_id')
        patient_reports = selected_patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')
    else:
        patient_reports = []
        if not query and not mr:
            all_patients = list(active_pts.prefetch_related('clinical_episodes', 'diagnoses').order_by('-entered_on'))
            for p in all_patients:
                active_eps = [ep for ep in p.clinical_episodes.all() if not ep.soft_deleted]
                active_eps.sort(key=lambda ep: ep.clinical_id, reverse=True)
                p.latest_active_clinical = active_eps[0] if active_eps else None
                p.active_clinical_count = len(active_eps)
        elif patient_matches:
            patient_matches = list(patient_matches.prefetch_related('clinical_episodes'))
            for p in patient_matches:
                active_eps = [ep for ep in p.clinical_episodes.all() if not ep.soft_deleted]
                active_eps.sort(key=lambda ep: ep.clinical_id, reverse=True)
                p.latest_active_clinical = active_eps[0] if active_eps else None
                p.active_clinical_count = len(active_eps)

    context = {
        'query': query,
        'patient': selected_patient,
        'patient_history': patient_history,
        'patient_matches': patient_matches,
        'all_patients': all_patients,
        'primary_sites': PrimarySite.objects.all(),
        'is_admin': is_admin,
        'patient_reports': patient_reports,
        'report_types': _get_active_report_types(),
    }
    return render(request, 'mdt/patient_search.html', context)


@login_required
def patient_create(request):
    if not can_register_patient(request.user):
        messages.error(request, "Permission denied: your role cannot register new patients.")
        return redirect('dashboard')
    report_types = _get_active_report_types()
    if request.method == 'POST':
        form = PatientForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                patient = form.save(commit=False)
                patient.is_locked = True
                patient.entered_by = request.user.username
                patient.save()
                write_audit_log(request.user, "REGISTER", "tblPtDetails", patient.mr_no, "New patient registered")
                uploaded_count, upload_errors = _save_patient_report_uploads(request, patient)

            for err in upload_errors:
                messages.warning(request, err)
            msg = f"Patient {patient.name} ({patient.mr_no}) registered successfully."
            if uploaded_count:
                msg += f" {uploaded_count} prior report(s) uploaded and compressed."
            messages.success(request, msg)
            return redirect(reverse('patient_search') + f"?mr={patient.mr_no}")
    else:
        form = PatientForm(initial={'country': 'India'})

    return render(request, 'mdt/patient_form.html', {
        'form': form,
        'is_new': True,
        'primary_sites': PrimarySite.objects.all(),
        'states': State.objects.all(),
        'report_types': report_types,
    })


@login_required
def patient_edit(request, mr_no):
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    is_admin = is_admin_only(request.user)

    if not (can_register_patient(request.user) or can_edit_clinical(request.user)):
        return HttpResponseForbidden("Access Denied.")

    if patient.is_locked and not is_admin:
        messages.error(request, "This patient record is locked. Only an Administrator can unlock and edit demographics.")
        return redirect(reverse('patient_search') + f"?mr={patient.mr_no}")

    report_types = _get_active_report_types()
    existing_reports = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')

    if request.method == 'POST':
        form = PatientForm(request.POST, instance=patient)
        if form.is_valid():
            with transaction.atomic():
                p = form.save(commit=False)
                p.last_modified_by = request.user.username
                p.save()
                write_audit_log(request.user, "EDIT_PATIENT", "tblPtDetails", p.mr_no, "Updated patient record")
                uploaded_count, upload_errors = _save_patient_report_uploads(request, p)

            for err in upload_errors:
                messages.warning(request, err)
            msg = f"Patient record {p.mr_no} updated successfully."
            if uploaded_count:
                msg += f" {uploaded_count} report(s) added."
            messages.success(request, msg)
            return redirect(reverse('patient_search') + f"?mr={p.mr_no}")
    else:
        form = PatientForm(instance=patient)

    return render(request, 'mdt/patient_form.html', {
        'form': form,
        'patient': patient,
        'is_new': False,
        'primary_sites': PrimarySite.objects.all(),
        'states': State.objects.all(),
        'is_admin': is_admin,
        'report_types': report_types,
        'existing_reports': existing_reports,
    })


@login_required
@require_POST
def uploaded_report_add_view(request, mr_no):
    """Upload one or more prior patient reports (Front Desk, Nursing, Resident, Consultant, Admin)."""
    if not (can_register_patient(request.user) or can_edit_uploaded_reports(request.user)):
        messages.error(request, "Permission denied: your role cannot upload patient reports.")
        return redirect('dashboard')

    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    clinical = None
    clin_id = request.POST.get('clinical_id', '').strip()
    if clin_id.isdigit():
        clinical = ClinicalDetails.objects.filter(
            clinical_id=int(clin_id), patient=patient, soft_deleted=False
        ).first()

    saved_count, errors = _save_patient_report_uploads(request, patient, clinical=clinical)
    for err in errors:
        messages.warning(request, err)
    if saved_count:
        messages.success(request, f"{saved_count} patient report(s) uploaded cleanly.")
    elif not errors:
        messages.warning(request, "Please select at least one JPG, PNG, or PDF report file to upload.")

    fallback = (
        f"{reverse('investigations_hub', kwargs={'clinical_id': clinical.clinical_id})}?tab=uploaded"
        if clinical else f"{reverse('patient_search')}?mr={patient.mr_no}"
    )
    return redirect(_safe_redirect_url(request, request.POST.get('next_url') or request.META.get('HTTP_REFERER'), fallback=fallback))


@login_required
@require_POST
def uploaded_report_edit_view(request, report_id):
    """Edit manual file title, ReportType section category, and notes (Consultant / Clinical / Nursing)."""
    if not can_edit_uploaded_reports(request.user):
        messages.error(request, "Permission denied: your role cannot modify uploaded report sections.")
        return redirect('dashboard')

    rep = get_object_or_404(
        PatientReport.objects.select_related('patient', 'report_type'),
        id=report_id, soft_deleted=False, patient__soft_deleted=False
    )
    has_title = 'title' in request.POST
    new_title = request.POST.get('title', '').strip() if has_title else rep.title
    new_rt_id = request.POST.get('report_type_id', '').strip()
    new_notes = request.POST.get('notes', '').strip() if 'notes' in request.POST else rep.notes

    if not new_title:
        messages.error(request, "Document / File Name cannot be empty.")
    else:
        old_desc = f"'{rep.title}' [{rep.report_type.name}]"
        rep.title = new_title[:200]
        if new_rt_id.isdigit():
            rt = ReportType.objects.filter(id=int(new_rt_id), is_active=True).first()
            if rt:
                rep.report_type = rt
        rep.notes = new_notes
        rep.last_edited_by = request.user.username
        rep.last_edited_on = timezone.now()
        rep.save()

        write_audit_log(
            request.user,
            "EDIT_UPLOADED_REPORT",
            "tblPatientReport",
            rep.patient.mr_no,
            f"Updated {old_desc} -> '{rep.title}' [{rep.report_type.name}]"
        )
        messages.success(request, f"Updated '{rep.title}' tag to '{rep.report_type.name}'.")

    fallback = (
        f"{reverse('investigations_hub', kwargs={'clinical_id': rep.clinical_details_id})}?tab=uploaded"
        if rep.clinical_details_id else f"{reverse('patient_search')}?mr={rep.patient.mr_no}"
    )
    return redirect(_safe_redirect_url(request, request.POST.get('next_url') or request.META.get('HTTP_REFERER'), fallback=fallback))


@login_required
@require_POST
def uploaded_report_delete_view(request, report_id):
    """Soft-deletes an uploaded patient report while preserving audit traceability."""
    if not can_edit_uploaded_reports(request.user):
        messages.error(request, "Permission denied: your role cannot delete uploaded reports.")
        return redirect('dashboard')

    rep = get_object_or_404(
        PatientReport.objects.select_related('patient', 'report_type'),
        id=report_id, soft_deleted=False
    )
    rep.soft_deleted = True
    rep.last_edited_by = request.user.username
    rep.last_edited_on = timezone.now()
    rep.save(update_fields=['soft_deleted', 'last_edited_by', 'last_edited_on'])

    write_audit_log(
        request.user,
        "DELETE_UPLOADED_REPORT",
        "tblPatientReport",
        rep.patient.mr_no,
        f"Archived uploaded report #{rep.id}: '{rep.title}' [{rep.report_type.name}]"
    )
    messages.success(request, f"Removed uploaded report '{rep.title}'.")
    fallback = f"{reverse('patient_search')}?mr={rep.patient.mr_no}"
    return redirect(_safe_redirect_url(request, request.POST.get('next_url') or request.META.get('HTTP_REFERER'), fallback=fallback))


@login_required
@require_POST
def clinical_photo_delete_view(request, photo_id):
    """Soft-deletes a clinical examination photograph when clinical editing is permitted."""
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: your role cannot remove clinical examination photographs.")
        return redirect('dashboard')

    photo = get_object_or_404(
        ClinicalPhoto.objects.select_related('clinical_details', 'clinical_details__patient'),
        id=photo_id, soft_deleted=False, clinical_details__soft_deleted=False
    )
    clinical = photo.clinical_details
    lock_status = clinical.get_lock_status(request.user)
    if not lock_status['can_edit']:
        messages.error(request, "Cannot remove clinical photos from a locked or finalized presentation.")
        return redirect('clinical_edit', clinical_id=clinical.clinical_id)

    photo.soft_deleted = True
    photo.save(update_fields=['soft_deleted'])
    write_audit_log(
        request.user,
        "DELETE_CLINICAL_PHOTO",
        "tblClinicalPhoto",
        clinical.patient.mr_no,
        f"Clinical #{clinical.clinical_id}: Removed photo #{photo.id} ({photo.caption or photo.original_filename})"
    )
    messages.success(request, "Clinical photograph removed.")
    return redirect('clinical_edit', clinical_id=clinical.clinical_id)


@login_required
def api_districts(request):
    state_id = request.GET.get('state_id')
    if not state_id:
        return JsonResponse({'districts': []})
    districts = District.objects.filter(state__state_id=state_id).values('district_id', 'district_name')
    return JsonResponse({'districts': list(districts)})


@login_required
def api_check_duplicate_patient(request):
    """
    Live API endpoint for duplicate patient detection on registration/editing.
    Only flags exact same MR Number matches (name/phone/DOB duplicate flagging removed per clinical intake requirements).
    """
    mr_no = request.GET.get('mr_no', '').strip()
    current_mr_no = request.GET.get('current_mr_no', '').strip()

    matches = []
    if mr_no and len(mr_no) >= 2:
        qs = Patient.objects.filter(mr_no__iexact=mr_no, soft_deleted=False)
        if current_mr_no:
            qs = qs.exclude(mr_no__iexact=current_mr_no)
        for p in qs[:3]:
            matches.append({
                'mr_no': p.mr_no,
                'name': p.name,
                'date_of_birth': p.date_of_birth.strftime('%d-%b-%Y') if p.date_of_birth else '—',
                'age': p.format_age(),
                'sex': p.get_sex_display(),
                'diagnosis': p.diagnosis or '—',
                'phone': p.phone or p.phone_alternate or '—',
                'match_reason': 'Exact MR Number Already Registered',
                'confidence': 'critical',
                'search_url': f"/patients/search/?q={p.mr_no}"
            })

    return JsonResponse({
        'duplicates_found': len(matches) > 0,
        'count': len(matches),
        'matches': matches
    })


# ==========================================
# Dedicated Oncologic Diagnosis Views (Gynae Database Architecture)
# ==========================================

@login_required
def diagnosis_detail_view(request, mr_no, diagnosis_id=None):
    """
    Dedicated Oncologic Diagnosis view (canonical source of truth).
    """
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: clinical role required to manage oncology diagnoses.")
        return redirect('dashboard')
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    all_diagnoses = patient.diagnoses.filter(soft_deleted=False).order_by('-is_current', 'diagnosis_sequence', '-date_of_diagnosis')
    
    selected_diag_id = diagnosis_id or request.GET.get('diag_id')
    is_new = (request.GET.get('action') == 'new') or (selected_diag_id is None)
    
    if selected_diag_id and not (request.GET.get('action') == 'new'):
        diagnosis = patient.diagnoses.filter(pk=selected_diag_id, soft_deleted=False).first()
    else:
        diagnosis = None

    disease_categories = DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name')
    primary_sites = PrimarySite.objects.all().order_by('site')

    # Gather auto-detection suggestions from patient's Pathology & Molecular investigation reports
    pathology_choices = []
    seen_texts = set()

    for p in patient.clinical_episodes.all():
        for path_rep in p.pathology_tests.select_related('specimen_type').all():
            spec_name = path_rep.specimen_type.name if path_rep.specimen_type else ""
            if spec_name and spec_name not in seen_texts:
                seen_texts.add(spec_name)
                pathology_choices.append({
                    'source': 'Pathology Specimen',
                    'date': path_rep.path_date,
                    'text': spec_name,
                })
            if path_rep.impression and path_rep.impression.strip():
                txt = path_rep.impression.strip()
                if txt not in seen_texts:
                    seen_texts.add(txt)
                    pathology_choices.append({
                        'source': 'Pathology Impression',
                        'date': path_rep.path_date,
                        'text': txt[:100],
                    })
            elif path_rep.details and path_rep.details.strip():
                txt = path_rep.details.strip()
                if txt not in seen_texts:
                    seen_texts.add(txt)
                    pathology_choices.append({
                        'source': 'Pathology Findings',
                        'date': path_rep.path_date,
                        'text': txt[:100],
                    })
        for mol in p.molecular_tests.select_related('test_type').all():
            test_name = mol.test_type.name if mol.test_type else ""
            if test_name and test_name not in seen_texts:
                seen_texts.add(test_name)
                pathology_choices.append({
                    'source': 'Molecular / Cytogenetics',
                    'date': mol.test_date,
                    'text': test_name,
                })
            if mol.impression and mol.impression.strip():
                txt = mol.impression.strip()
                if txt not in seen_texts:
                    seen_texts.add(txt)
                    pathology_choices.append({
                        'source': 'Molecular Interpretation',
                        'date': mol.test_date,
                        'text': txt[:100],
                    })
            elif mol.details and mol.details.strip():
                txt = mol.details.strip()
                if txt not in seen_texts:
                    seen_texts.add(txt)
                    pathology_choices.append({
                        'source': 'Genomic Aberrations',
                        'date': mol.test_date,
                        'text': txt[:100],
                    })

    if request.method == 'POST':
        diag_id_post = request.POST.get('diagnosis_id') or (diagnosis_id if not is_new else None)
        if diag_id_post:
            diagnosis = get_object_or_404(Diagnosis, pk=diag_id_post, patient=patient)
        else:
            next_seq = all_diagnoses.count() + 1
            diagnosis = Diagnosis(patient=patient, diagnosis_sequence=next_seq, entered_by=request.user.username)

        diagnosis.date_of_diagnosis = request.POST.get('date_of_diagnosis') or timezone.localdate()
        
        # Disease category & primary site
        cat_id = request.POST.get('disease_category_id') or request.POST.get('disease_category')
        diagnosis.disease_category = DiseaseCategory.objects.filter(pk=cat_id).first() if cat_id else None
        diagnosis.primary_site = request.POST.get('primary_site', '').strip()
        diagnosis.laterality = request.POST.get('laterality', '').strip()

        # Full diagnosis text (manually entered / auto-assembled)
        diagnosis.diagnosis_description = format_title_case(request.POST.get('diagnosis_description', ''))

        # Histology & Grade
        diagnosis.histology = request.POST.get('histology', '').strip()
        diagnosis.histology_other = request.POST.get('histology_other', '').strip()
        diagnosis.grade = request.POST.get('grade', '').strip()
        diagnosis.basis = request.POST.get('basis', '').strip()

        # Staging / Risk group
        diagnosis.stage_text = request.POST.get('stage_text', '').strip()
        diagnosis.t_status = request.POST.get('t_status', '').strip()
        diagnosis.n_status = request.POST.get('n_status', '').strip()
        diagnosis.m_status = request.POST.get('m_status', '').strip()
        diagnosis.comments = request.POST.get('comments', '').strip()

        # Primary diagnosis flag
        is_primary = (request.POST.get('is_current') == '1' or not all_diagnoses.exists())
        diagnosis.is_current = is_primary
        diagnosis.last_modified_by = request.user.username
        diagnosis.save()

        if is_primary:
            # Unset primary flag on other diagnoses for this patient
            patient.diagnoses.exclude(pk=diagnosis.pk).update(is_current=False)
            # Cascade to patient master record
            secondary_txt = "\n".join([d.diagnosis_description for d in patient.diagnoses.filter(soft_deleted=False, is_current=False)])
            cascade_diagnosis(
                patient.mr_no, diagnosis.diagnosis_description, request.user,
                disease_category=diagnosis.disease_category,
                secondary_diagnoses=secondary_txt,
                force_update_primary=True
            )

        write_audit_log(
            request.user, "SAVE_DIAGNOSIS", "tblDiagnosis",
            f"{patient.mr_no}-Diag#{diagnosis.pk}",
            f"Saved diagnosis: {diagnosis.diagnosis_description} (Primary={is_primary})"
        )
        messages.success(request, f"Diagnosis '{diagnosis.diagnosis_description}' saved successfully.")

        next_url = _safe_redirect_url(request, request.POST.get('next_url'), fallback='')
        if next_url:
            return redirect(next_url)
        if 'save_clinical' in request.POST:
            latest_ep = patient.clinical_episodes.order_by('-clinical_id').first()
            if latest_ep:
                return redirect('clinical_edit', clinical_id=latest_ep.clinical_id)
            return redirect('clinical_create', mr_no=patient.mr_no)
        if 'save_patient' in request.POST:
            return redirect(f"/patients/search/?mr={patient.mr_no}")
        
        return redirect('diagnosis_detail', mr_no=patient.mr_no)

    return render(request, 'mdt/diagnosis_form.html', {
        'patient': patient,
        'all_diagnoses': all_diagnoses,
        'diagnosis': diagnosis,
        'is_new': is_new,
        'disease_categories': disease_categories,
        'primary_sites': primary_sites,
        'pathology_choices': pathology_choices,
        'next_url': request.GET.get('next_url', ''),
    })


@require_POST
@login_required
def diagnosis_delete_view(request, mr_no, diagnosis_id):
    """Soft deletes a diagnosis record (POST + CSRF protected)."""
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: clinical role required.")
        return redirect('dashboard')
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    diag = get_object_or_404(Diagnosis, pk=diagnosis_id, patient=patient)
    was_primary = diag.is_current
    diag.soft_deleted = True
    diag.save()

    if was_primary:
        remaining = patient.diagnoses.filter(soft_deleted=False).first()
        if remaining:
            remaining.is_current = True
            remaining.save()
            cascade_diagnosis(
                patient.mr_no, remaining.diagnosis_description, request.user,
                disease_category=remaining.disease_category,
                force_update_primary=True
            )

    write_audit_log(
        request.user, "DELETE_DIAGNOSIS", "tblDiagnosis",
        f"{patient.mr_no}-Diag#{diag.pk}",
        f"Deleted diagnosis #{diag.pk}: {diag.diagnosis_description}"
    )
    messages.success(request, f"Diagnosis '{diag.diagnosis_description}' deleted.")
    return redirect('diagnosis_detail', mr_no=patient.mr_no)


@require_POST
@login_required
def diagnosis_set_primary_view(request, mr_no, diagnosis_id):
    """Sets the chosen diagnosis as the patient's primary diagnosis (POST + CSRF protected)."""
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: clinical role required.")
        return redirect('dashboard')
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    patient.diagnoses.exclude(pk=diagnosis_id).update(is_current=False)
    diag = get_object_or_404(Diagnosis, pk=diagnosis_id, patient=patient)
    diag.is_current = True
    diag.save()

    secondary_txt = "\n".join([d.diagnosis_description for d in patient.diagnoses.filter(soft_deleted=False, is_current=False)])
    cascade_diagnosis(
        patient.mr_no, diag.diagnosis_description, request.user,
        disease_category=diag.disease_category,
        secondary_diagnoses=secondary_txt,
        force_update_primary=True
    )
    messages.success(request, f"Diagnosis '{diag.diagnosis_description}' set as Primary.")
    safe_next = _safe_redirect_url(request, request.POST.get('next_url') or request.GET.get('next_url'), fallback='')
    if safe_next:
        return redirect(safe_next)
    return redirect('diagnosis_detail', mr_no=patient.mr_no)


# ==========================================
# MDT by Date Search & Schedule Management
# ==========================================

@login_required
def mdt_by_date_view(request):
    """
    Search and view MDT cases scheduled / planned within a Date Range.
    By default:
      - Start Date = previous Monday (Monday of the current week)
      - End Date = coming Saturday (Saturday of the current week)
    If only one date is desired, the user can set the same from_date and to_date.
    Admins can modify default schedule settings.
    """
    today = timezone.localdate()
    # Default: previous Monday (weekday 0) through coming Saturday (weekday 5)
    default_start_date = today - timedelta(days=today.weekday())
    default_end_date = default_start_date + timedelta(days=5)

    from_date_str = (
        request.GET.get('from_date') or
        request.GET.get('start_date') or
        request.GET.get('date_from') or
        request.GET.get('date', '')
    ).strip()

    to_date_str = (
        request.GET.get('to_date') or
        request.GET.get('end_date') or
        request.GET.get('date_to', '')
    ).strip()

    if from_date_str:
        try:
            start_date = datetime.strptime(from_date_str, '%Y-%m-%d').date()
        except ValueError:
            start_date = default_start_date
    else:
        start_date = default_start_date

    if to_date_str:
        try:
            end_date = datetime.strptime(to_date_str, '%Y-%m-%d').date()
        except ValueError:
            end_date = start_date
    else:
        # If legacy single 'date' was explicitly passed without to_date, treat as single date
        if 'date' in request.GET and not ('from_date' in request.GET or 'to_date' in request.GET):
            end_date = start_date
        else:
            end_date = default_end_date

    # Ensure chronological order
    if start_date > end_date:
        start_date, end_date = end_date, start_date

    is_single_day = (start_date == end_date)

    # Query clinical presentations planned in this date range (non-deleted)
    episodes = ClinicalDetails.objects.filter(
        soft_deleted=False,
        patient__soft_deleted=False,
        date_mdt_planned__range=[start_date, end_date]
    ).select_related(
        'patient', 'consensus', 'disease_category', 'discussion_purpose'
    ).prefetch_related('discussion_purposes').order_by('date_mdt_planned', 'clinical_id')

    # Also find if any consensus was conducted in this date range
    conducted_consensus = MDTConsensus.objects.filter(
        clinical_details__soft_deleted=False,
        clinical_details__patient__soft_deleted=False,
        date_mdt_conducted__range=[start_date, end_date]
    ).select_related('clinical_details', 'clinical_details__patient').order_by('date_mdt_conducted')

    # Date Range Shortcuts
    this_week_mon = today - timedelta(days=today.weekday())
    this_week_sat = this_week_mon + timedelta(days=5)

    next_week_mon = this_week_mon + timedelta(days=7)
    next_week_sat = next_week_mon + timedelta(days=5)

    prev_week_mon = this_week_mon - timedelta(days=7)
    prev_week_sat = prev_week_mon + timedelta(days=5)

    next_thursday = get_next_mdt_date(today + timedelta(days=1)) if today.weekday() == 3 else get_next_mdt_date(today)

    # Schedule config
    sched = MDTDefaultSchedule.objects.filter(is_active=True).first()

    # KPI counts
    total_cases = episodes.count()
    approved_cases = sum(1 for ep in episodes if ep.is_finalized)
    pending_cases = total_cases - approved_cases

    return render(request, 'mdt/mdt_by_date.html', {
        'start_date': start_date,
        'end_date': end_date,
        'is_single_day': is_single_day,
        'selected_date': start_date,  # backward compatibility
        'episodes': episodes,
        'conducted_consensus': conducted_consensus,
        'total_cases': total_cases,
        'approved_cases': approved_cases,
        'pending_cases': pending_cases,
        'today': today,
        'this_week_mon': this_week_mon,
        'this_week_sat': this_week_sat,
        'next_week_mon': next_week_mon,
        'next_week_sat': next_week_sat,
        'prev_week_mon': prev_week_mon,
        'prev_week_sat': prev_week_sat,
        'next_thursday': next_thursday,
        'sched': sched,
        'is_admin': is_admin_only(request.user),
    })


@login_required
def mdt_schedule_settings_view(request):
    """Allows Administrators to modify default MDT meeting day, time, and lock deadline."""
    if not is_admin_only(request.user):
        messages.error(request, "Only administrators can modify default MDT schedule settings.")
        return redirect('mdt_by_date')

    sched, _ = MDTDefaultSchedule.objects.get_or_create(
        pk=1,
        defaults={'name': 'Standard Weekly MDT', 'day_of_week': 3, 'meeting_time': '17:00', 'lock_time': '17:00'}
    )

    if request.method == 'POST':
        form = MDTDefaultScheduleForm(request.POST, instance=sched)
        if form.is_valid():
            sched = form.save(commit=False)
            sched.last_modified_by = request.user.username
            sched.save()

            write_audit_log(
                request.user, "EDIT_MDT_SCHEDULE", "tblMDTDefaultSchedule",
                str(sched.pk),
                f"Admin updated default MDT schedule: Day={sched.get_day_of_week_display()}, Time={sched.meeting_time}, Lock={sched.lock_time}"
            )
            messages.success(request, f"Default MDT Schedule updated: Every {sched.get_day_of_week_display()} at {sched.meeting_time} (Lock: {sched.lock_time}).")
            return redirect('mdt_by_date')
        else:
            messages.error(request, f"Invalid schedule input: {form.errors.as_text()}")
    else:
        form = MDTDefaultScheduleForm(instance=sched)

    return render(request, 'mdt/mdt_schedule_settings.html', {
        'sched': sched,
        'form': form,
        'day_choices': MDTDefaultSchedule.DAY_CHOICES,
    })


# ==========================================
# Clinical Presentation / Details
# ==========================================

def _ensure_mdt_consensus_stub(clinical, user, clinical_status='Scheduled'):
    """
    Ensures the clinical episode has a Planned MDT Date, MDT ID, active status,
    and an associated MDTConsensus record ready for MDT Discussion.
    Returns (consensus, created).
    """
    with transaction.atomic():
        if not clinical.date_mdt_planned:
            clinical.date_mdt_planned = get_next_mdt_date()
        new_mdt_id = clinical.mdt_id or generate_next_mdt_id()
        clinical.mdt_id = new_mdt_id
        if clinical_status == 'Approved':
            clinical.status = 'Approved'
        elif clinical.status not in ['Scheduled', 'Approved']:
            clinical.status = 'Scheduled'
        if not clinical.approved_by:
            clinical.approved_by = user.username
            clinical.approved_on = timezone.now()
        clinical.save()

        consensus, created = MDTConsensus.objects.get_or_create(
            clinical_details=clinical,
            defaults={
                'mdt_id': new_mdt_id,
                'date_mdt_conducted': clinical.date_mdt_planned or timezone.localdate(),
                'status': 'Draft',
                'entered_by': user.username,
            }
        )
        update_fields = []
        if new_mdt_id and not consensus.mdt_id:
            consensus.mdt_id = new_mdt_id
            update_fields.append('mdt_id')
        if clinical.date_mdt_planned and not consensus.is_approved and consensus.date_mdt_conducted != clinical.date_mdt_planned:
            consensus.date_mdt_conducted = clinical.date_mdt_planned
            update_fields.append('date_mdt_conducted')
        if update_fields:
            consensus.save(update_fields=update_fields)
    return consensus, created


def _extract_additional_diagnoses_from_post(request):
    """Extracts structured [{'diagnosis': ..., 'certainty': 'Provisional'|'Final'}] rows from POST."""
    texts = request.POST.getlist('additional_diagnosis_text')
    certs = request.POST.getlist('additional_diagnosis_certainty')
    items = []
    for idx, raw_text in enumerate(texts):
        clean_text = format_title_case(raw_text or '')
        if not clean_text:
            continue
        raw_cert = certs[idx] if idx < len(certs) else 'Provisional'
        cert = ClinicalDetails._normalize_certainty(raw_cert)
        items.append({'diagnosis': clean_text, 'certainty': cert})
    return items


def _apply_additional_diagnoses_from_post(request, clinical):
    """
    When the clinical form submits structured additional diagnosis rows, stores them on
    clinical.additional_diagnoses and keeps clinical.secondary_diagnoses synchronized.
    """
    if request.POST.get('additional_diagnoses_submitted') != '1':
        return
    items = _extract_additional_diagnoses_from_post(request)
    clinical.additional_diagnoses = items
    clinical.secondary_diagnoses = "; ".join(f"{it['diagnosis']} ({it['certainty']})" for it in items)


def _extract_discussion_purposes_from_post(request):
    """
    Extracts selected DiscussionPurpose objects from POST.
    Supports multi-select checkboxes (`discussion_purposes`) and legacy single select (`discussion_purpose`).
    """
    raw_ids = [v.strip() for v in request.POST.getlist('discussion_purposes') if str(v).strip().isdigit()]
    if not raw_ids and request.POST.get('discussion_purposes_submitted') != '1':
        single = request.POST.get('discussion_purpose', '').strip()
        if single.isdigit():
            raw_ids = [single]
    if not raw_ids:
        return []
    return list(
        DiscussionPurpose.objects.filter(purpose_id__in=[int(x) for x in raw_ids], is_active=True).order_by('display_order', 'name')
    )


def _apply_discussion_purposes_from_post(request, clinical):
    """Persists multi-select discussion_purposes and keeps legacy discussion_purpose FK synced."""
    selected = _extract_discussion_purposes_from_post(request)
    primary = selected[0] if selected else None
    if clinical.discussion_purpose_id != (primary.purpose_id if primary else None):
        clinical.discussion_purpose = primary
        clinical.save(update_fields=['discussion_purpose'])
    clinical.discussion_purposes.set(selected)


@login_required
def clinical_create(request, mr_no):
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: your role cannot create clinical presentations.")
        return redirect('dashboard')
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    last_height_info = patient.get_latest_height_record()

    if request.method == 'POST':
        action = request.POST.get('action') or 'save_draft'
        form = ClinicalDetailsForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                clinical = form.save(commit=False)
                clinical.patient = patient
                clinical.status = 'Draft'
                clinical.entered_by = request.user.username
                _apply_additional_diagnoses_from_post(request, clinical)
                clinical.save()
                _apply_discussion_purposes_from_post(request, clinical)

                photo_count, photo_errs = _save_clinical_photos(request, clinical)
                for err in photo_errs:
                    messages.warning(request, err)

                if clinical.diagnosis or clinical.disease_category:
                    cascade_diagnosis(
                        patient.mr_no, clinical.diagnosis, request.user,
                        disease_category=clinical.disease_category,
                        secondary_diagnoses=clinical.secondary_diagnoses,
                        clinical=clinical,
                    )

                if action == 'start_mdt':
                    if not can_edit_consensus(request.user):
                        messages.error(request, "Permission denied: your role cannot start an MDT discussion.")
                        return redirect('clinical_edit', clinical_id=clinical.clinical_id)
                    consensus, _ = _ensure_mdt_consensus_stub(clinical, request.user)
                    write_audit_log(
                        request.user, "START_MDT", "tblClinicalDetails", patient.mr_no,
                        f"Created ClinicalID: {clinical.clinical_id} and started MDT {clinical.mdt_id}"
                    )
                    return redirect('consensus_edit', consensus_id=consensus.consensus_id)

                if action == 'schedule_mdt':
                    if not clinical.date_mdt_planned:
                        messages.error(request, "Please enter a Planned MDT Date before scheduling.")
                        return redirect('clinical_edit', clinical_id=clinical.clinical_id)
                    _ensure_mdt_consensus_stub(clinical, request.user)
                    write_audit_log(
                        request.user, "SCHEDULE_MDT", "tblClinicalDetails", patient.mr_no,
                        f"ClinicalID: {clinical.clinical_id} | MDTID generated: {clinical.mdt_id}"
                    )
                    messages.success(
                        request,
                        f"MDT successfully scheduled for {clinical.date_mdt_planned.strftime('%d-%b-%Y')}! MDT ID: {clinical.mdt_id}."
                    )
                    return redirect('clinical_edit', clinical_id=clinical.clinical_id)

                write_audit_log(request.user, "SAVE_CLINICAL", "tblClinicalDetails", patient.mr_no, f"ClinicalID: {clinical.clinical_id}")
                msg = f"Clinical Presentation #{clinical.clinical_id} saved as Draft."
                if photo_count:
                    msg += f" {photo_count} clinical photo(s) attached."
                messages.success(request, msg)
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
        else:
            for field, errs in form.errors.items():
                for err in errs:
                    messages.error(request, f"{field}: {err}")
    else:
        initial_purpose = DiscussionPurpose.objects.filter(is_active=True).first()
        primary_diag = patient.get_primary_diagnosis()
        initial = {
            'diagnosis': primary_diag.diagnosis_description if primary_diag else patient.diagnosis,
            'diagnosis_certainty': 'Provisional',
            'disease_category': (primary_diag.disease_category if primary_diag and primary_diag.disease_category else patient.disease_category),
            'secondary_diagnoses': patient.secondary_diagnoses,
            'date_mdt_planned': get_next_mdt_date(),
            'discussion_purpose': initial_purpose,
        }
        form = ClinicalDetailsForm(initial=initial)

    discussion_purposes = DiscussionPurpose.objects.filter(is_active=True).order_by('display_order', 'name')
    disease_categories = DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name')
    default_planned_date = get_next_mdt_date().strftime('%Y-%m-%d')
    uploaded_reports_qs = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')

    if request.method == 'POST' and request.POST.get('additional_diagnoses_submitted') == '1':
        additional_diagnoses_rows = _extract_additional_diagnoses_from_post(request)
    else:
        additional_diagnoses_rows = ClinicalDetails(secondary_diagnoses=patient.secondary_diagnoses).get_additional_diagnoses_list()

    if request.method == 'POST':
        selected_purpose_ids = [p.purpose_id for p in _extract_discussion_purposes_from_post(request)]
    else:
        first_p = DiscussionPurpose.objects.filter(is_active=True).first()
        selected_purpose_ids = [first_p.purpose_id] if first_p else []

    return render(request, 'mdt/clinical_form.html', {
        'form': form,
        'patient': patient,
        'is_new': True,
        'is_editable': True,
        'last_height_info': last_height_info,
        'additional_diagnoses_rows': additional_diagnoses_rows,
        'selected_purpose_ids': selected_purpose_ids,
        'uploaded_reports': uploaded_reports_qs,
        'uploaded_report_sections': group_patient_reports_by_type(uploaded_reports_qs),
        'report_types': _get_active_report_types(),
        'can_edit_reports': can_edit_uploaded_reports(request.user),
        'discussion_purposes': discussion_purposes,
        'disease_categories': disease_categories,
        'default_planned_date': default_planned_date,
    })


@login_required
def clinical_create_followup(request, mr_no, prev_clinical_id):
    """
    Creates a new Follow-up MDT episode based on a previous clinical episode.
    Displays the previous MDT details on the right panel with a 'Pre-populate' button.
    """
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: your role cannot create follow-up clinical presentations.")
        return redirect('dashboard')
    patient = get_object_or_404(Patient, mr_no=mr_no, soft_deleted=False)
    prev_clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient', 'consensus', 'discussion_purpose', 'disease_category'),
        clinical_id=prev_clinical_id, soft_deleted=False
    )
    prev_consensus = getattr(prev_clinical, 'consensus', None)
    last_height_info = patient.get_latest_height_record()

    if request.method == 'POST':
        action = request.POST.get('action') or 'save_draft'
        form = ClinicalDetailsForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                clinical = form.save(commit=False)
                clinical.patient = patient
                clinical.status = 'Draft'
                clinical.entered_by = request.user.username
                _apply_additional_diagnoses_from_post(request, clinical)
                clinical.save()
                _apply_discussion_purposes_from_post(request, clinical)

                photo_count, photo_errs = _save_clinical_photos(request, clinical)
                for err in photo_errs:
                    messages.warning(request, err)

                cascade_diagnosis(
                    patient.mr_no, clinical.diagnosis, request.user,
                    disease_category=clinical.disease_category,
                    secondary_diagnoses=clinical.secondary_diagnoses,
                    clinical=clinical,
                )

                if action == 'start_mdt':
                    if not can_edit_consensus(request.user):
                        messages.error(request, "Permission denied: your role cannot start an MDT discussion.")
                        return redirect('clinical_edit', clinical_id=clinical.clinical_id)
                    consensus, _ = _ensure_mdt_consensus_stub(clinical, request.user)
                    write_audit_log(
                        request.user, "START_MDT", "tblClinicalDetails", patient.mr_no,
                        f"Created Follow-up ClinicalID #{clinical.clinical_id} and started MDT {clinical.mdt_id}"
                    )
                    return redirect('consensus_edit', consensus_id=consensus.consensus_id)

                if action == 'schedule_mdt':
                    if not clinical.date_mdt_planned:
                        messages.error(request, "Please enter a Planned MDT Date before scheduling.")
                        return redirect('clinical_edit', clinical_id=clinical.clinical_id)
                    _ensure_mdt_consensus_stub(clinical, request.user)
                    write_audit_log(
                        request.user, "SCHEDULE_MDT", "tblClinicalDetails", patient.mr_no,
                        f"Created Follow-up ClinicalID #{clinical.clinical_id} | MDTID generated: {clinical.mdt_id}"
                    )
                    messages.success(
                        request,
                        f"Follow-up MDT successfully scheduled for {clinical.date_mdt_planned.strftime('%d-%b-%Y')}! MDT ID: {clinical.mdt_id}."
                    )
                    return redirect('clinical_edit', clinical_id=clinical.clinical_id)

                write_audit_log(
                    request.user, "SAVE_FOLLOWUP_CLINICAL", "tblClinicalDetails",
                    patient.mr_no, f"Created Follow-up ClinicalID #{clinical.clinical_id} from prev #{prev_clinical_id}"
                )
                msg = f"Follow-up Clinical Presentation #{clinical.clinical_id} saved as Draft."
                if photo_count:
                    msg += f" {photo_count} clinical photo(s) attached."
                messages.success(request, msg)
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
        else:
            for field, errs in form.errors.items():
                for err in errs:
                    messages.error(request, f"{field}: {err}")
    else:
        primary_diag = patient.get_primary_diagnosis()
        initial = {
            'diagnosis': prev_clinical.diagnosis or (primary_diag.diagnosis_description if primary_diag else patient.diagnosis),
            'diagnosis_certainty': prev_clinical.diagnosis_certainty or 'Provisional',
            'disease_category': prev_clinical.disease_category or (primary_diag.disease_category if primary_diag else patient.disease_category),
            'secondary_diagnoses': prev_clinical.secondary_diagnoses or patient.secondary_diagnoses,
            'date_mdt_planned': get_next_mdt_date(),
            'discussion_purpose': DiscussionPurpose.objects.filter(is_active=True).first(),
        }
        form = ClinicalDetailsForm(initial=initial)

    discussion_purposes = DiscussionPurpose.objects.filter(is_active=True).order_by('display_order', 'name')
    disease_categories = DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name')
    default_planned_date = get_next_mdt_date().strftime('%Y-%m-%d')

    prev_additional_rows = prev_clinical.get_additional_diagnoses_list()
    if request.method == 'POST' and request.POST.get('additional_diagnoses_submitted') == '1':
        additional_diagnoses_rows = _extract_additional_diagnoses_from_post(request)
    elif prev_additional_rows:
        additional_diagnoses_rows = prev_additional_rows
    else:
        additional_diagnoses_rows = ClinicalDetails(secondary_diagnoses=patient.secondary_diagnoses).get_additional_diagnoses_list()

    prev_purpose_ids = prev_clinical.get_selected_purpose_ids()
    if request.method == 'POST':
        selected_purpose_ids = [p.purpose_id for p in _extract_discussion_purposes_from_post(request)]
    else:
        first_p = DiscussionPurpose.objects.filter(is_active=True).first()
        selected_purpose_ids = [first_p.purpose_id] if first_p else []

    prev_data = {
        'disease_category': str(prev_clinical.disease_category_id or ''),
        'diagnosis': prev_clinical.diagnosis or '',
        'diagnosis_certainty': prev_clinical.diagnosis_certainty or 'Provisional',
        'secondary_diagnoses': prev_clinical.secondary_diagnoses or '',
        'additional_diagnoses': prev_additional_rows,
        'stage': prev_clinical.stage or '',
        'height': str(prev_clinical.height or ''),
        'weight': str(prev_clinical.weight or ''),
        'presenting_complaints': prev_clinical.presenting_complaints or '',
        'examination_findings': prev_clinical.examination_findings or '',
        'prev_tx_history': prev_clinical.prev_tx_history or '',
        'discussion_purpose': str(prev_clinical.discussion_purpose_id or ''),
        'discussion_purposes': [str(pid) for pid in prev_purpose_ids],
        'mdt_discussion_for': prev_clinical.mdt_discussion_for or '',
    }

    uploaded_reports_qs = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')

    return render(request, 'mdt/clinical_form.html', {
        'form': form,
        'patient': patient,
        'is_new': True,
        'is_followup': True,
        'is_editable': True,
        'last_height_info': last_height_info,
        'additional_diagnoses_rows': additional_diagnoses_rows,
        'selected_purpose_ids': selected_purpose_ids,
        'prev_clinical': prev_clinical,
        'prev_consensus': prev_consensus,
        'prev_data': prev_data,
        'uploaded_reports': uploaded_reports_qs,
        'uploaded_report_sections': group_patient_reports_by_type(uploaded_reports_qs),
        'report_types': _get_active_report_types(),
        'can_edit_reports': can_edit_uploaded_reports(request.user),
        'discussion_purposes': discussion_purposes,
        'disease_categories': disease_categories,
        'default_planned_date': default_planned_date,
    })


@login_required
def clinical_edit(request, clinical_id):
    if not can_view_clinical(request.user):
        messages.error(request, "Permission denied: clinical staff access required.")
        return redirect('dashboard')
    clinical = get_object_or_404(ClinicalDetails.objects.select_related('patient', 'consensus'), clinical_id=clinical_id, soft_deleted=False)
    patient = clinical.patient
    lock_info = clinical.get_lock_status(request.user)
    is_editable = lock_info['can_edit'] and can_edit_clinical(request.user)
    is_approved = clinical.is_approved
    last_height_info = patient.get_latest_height_record()

    if request.method == 'POST':
        if not can_edit_clinical(request.user):
            messages.error(request, "Permission denied: your role cannot modify clinical presentations.")
            return redirect('clinical_edit', clinical_id=clinical.clinical_id)

        action = request.POST.get('action') or 'save_draft'
        form = ClinicalDetailsForm(request.POST, instance=clinical)

        # 1. Re-scheduling MDT: Consultant, SubAdmin, Resident, Admin — mandatory reason required
        if action == 'reschedule_mdt':
            if not can_reschedule_mdt(request.user):
                messages.error(request, "Permission denied: your role cannot reschedule MDTs.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            new_date_str = request.POST.get('date_mdt_planned') or request.POST.get('new_date')
            reason = request.POST.get('reschedule_reason', '').strip()
            if not new_date_str:
                messages.error(request, "Please provide a valid Planned MDT Date.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            try:
                new_date = datetime.strptime(new_date_str, '%Y-%m-%d').date()
            except ValueError:
                messages.error(request, "Invalid date format for Planned MDT Date.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            try:
                lock_str = reschedule_clinical_episode(clinical, new_date, reason, request.user)
                messages.success(
                    request,
                    f"MDT successfully re-scheduled to {new_date.strftime('%d-%b-%Y')}. "
                    f"Clinical presentation is editable until {lock_str} hrs on {new_date.strftime('%d-%b-%Y')}."
                )
            except ValueError as ve:
                messages.error(request, str(ve))
            return redirect('clinical_edit', clinical_id=clinical.clinical_id)

        # 2. Direct jump to Start MDT Discussion when case is already locked (without altering locked clinical fields)
        elif action == 'start_mdt' and not is_editable:
            if not can_edit_consensus(request.user):
                messages.error(request, "Permission denied: your role cannot start an MDT discussion.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            consensus, created = _ensure_mdt_consensus_stub(clinical, request.user)
            if created:
                write_audit_log(
                    request.user, "START_MDT", "tblClinicalDetails", patient.mr_no,
                    f"Started MDT Discussion (ClinicalID: {clinical.clinical_id}, MDTID: {clinical.mdt_id})"
                )
            return redirect('consensus_edit', consensus_id=consensus.consensus_id)

        # 3. Block modifications if past configured lock_time and user is non-admin
        elif not is_editable:
            messages.error(
                request,
                f"Record is locked (past {lock_info['lock_time_str']} on scheduled date {clinical.date_mdt_planned}). "
                f"Only Administrators can edit directly, or authorized clinicians may Re-schedule MDT with a reason."
            )
            return redirect('clinical_edit', clinical_id=clinical.clinical_id)

        # 3B. Dedicated Save MDT Purpose & Clinical Questions (updates summary PDF immediately)
        elif action == 'save_mdt_purpose':
            selected = _extract_discussion_purposes_from_post(request)
            clinical.discussion_purpose = selected[0] if selected else None
            clinical.mdt_discussion_for = request.POST.get('mdt_discussion_for', '').strip()
            planned_str = request.POST.get('date_mdt_planned', '').strip()
            update_fields = ['discussion_purpose', 'mdt_discussion_for']
            if planned_str:
                try:
                    clinical.date_mdt_planned = datetime.strptime(planned_str, '%Y-%m-%d').date()
                    update_fields.append('date_mdt_planned')
                except ValueError:
                    pass
            clinical.save(update_fields=update_fields)
            clinical.discussion_purposes.set(selected)
            write_audit_log(
                request.user, "SAVE_MDT_PURPOSE", "tblClinicalDetails", patient.mr_no,
                f"ClinicalID: {clinical.clinical_id} | Purpose: {clinical.discussion_purpose_display}"
            )
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'ok': True, 'purpose_display': clinical.discussion_purpose_display})
            msg_label = f"MDT Purpose '{clinical.discussion_purpose_display}'" if clinical.discussion_purpose_display else "MDT Purpose & Clinical Questions"
            messages.success(request, f"{msg_label} saved. Clinical Summary PDF is updated.")
            return redirect('clinical_edit', clinical_id=clinical.clinical_id)

        # 4. Save Draft
        elif action == 'save_draft':
            if form.is_valid():
                c = form.save(commit=False)
                _apply_additional_diagnoses_from_post(request, c)
                if c.status not in ['Scheduled', 'Approved']:
                    c.status = 'Draft'
                c.save()
                _apply_discussion_purposes_from_post(request, c)
                photo_count, photo_errs = _save_clinical_photos(request, c)
                for err in photo_errs:
                    messages.warning(request, err)
                if c.diagnosis or c.disease_category:
                    cascade_diagnosis(
                        patient.mr_no, c.diagnosis, request.user,
                        disease_category=c.disease_category,
                        secondary_diagnoses=c.secondary_diagnoses,
                        clinical=c,
                    )
                write_audit_log(request.user, "SAVE_CLINICAL", "tblClinicalDetails", patient.mr_no, f"ClinicalID: {c.clinical_id}")
                msg = "Clinical presentation saved as Draft."
                if photo_count:
                    msg += f" {photo_count} clinical photo(s) uploaded."
                messages.success(request, msg)
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            else:
                for field, errs in form.errors.items():
                    for err in errs:
                        messages.error(request, f"{field}: {err}")

        # 5. Start MDT Discussion (save clinical edits, ensure MDT ID & Consensus, go straight to consensus_edit)
        elif action == 'start_mdt':
            if not can_edit_consensus(request.user):
                messages.error(request, "Permission denied: your role cannot start an MDT discussion.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)

            if form.is_valid():
                with transaction.atomic():
                    c = form.save(commit=False)
                    _apply_additional_diagnoses_from_post(request, c)
                    if not c.date_mdt_planned:
                        c.date_mdt_planned = get_next_mdt_date()
                    c.save()
                    _apply_discussion_purposes_from_post(request, c)
                    _photo_count, photo_errs = _save_clinical_photos(request, c)
                    for err in photo_errs:
                        messages.warning(request, err)

                    consensus, created = _ensure_mdt_consensus_stub(c, request.user)

                    if c.diagnosis or c.disease_category:
                        cascade_diagnosis(
                            patient.mr_no, c.diagnosis, request.user,
                            disease_category=c.disease_category,
                            secondary_diagnoses=c.secondary_diagnoses,
                            clinical=c,
                        )

                    if created or c.status == 'Scheduled':
                        write_audit_log(
                            request.user, "START_MDT", "tblClinicalDetails", patient.mr_no,
                            f"Started MDT Discussion (ClinicalID: {c.clinical_id}, MDTID: {c.mdt_id})"
                        )
                    return redirect('consensus_edit', consensus_id=consensus.consensus_id)
            else:
                for field, errs in form.errors.items():
                    for err in errs:
                        messages.error(request, f"{field}: {err}")

        # 6. Schedule MDT / Approve
        elif action in ['schedule_mdt', 'approve']:
            if action == 'approve' and not can_approve_consensus(request.user):
                messages.error(request, "Permission denied: only Consultants, SubAdmins, or Administrators can approve.")
                return redirect('clinical_edit', clinical_id=clinical.clinical_id)

            if form.is_valid():
                with transaction.atomic():
                    c = form.save(commit=False)
                    _apply_additional_diagnoses_from_post(request, c)
                    if not c.date_mdt_planned:
                        messages.error(request, "Please enter a Planned MDT Date before scheduling.")
                        return redirect('clinical_edit', clinical_id=clinical.clinical_id)

                    c.save()
                    _apply_discussion_purposes_from_post(request, c)
                    _photo_count, photo_errs = _save_clinical_photos(request, c)
                    for err in photo_errs:
                        messages.warning(request, err)

                    target_status = 'Scheduled' if action == 'schedule_mdt' else 'Approved'
                    _ensure_mdt_consensus_stub(c, request.user, clinical_status=target_status)

                    if c.diagnosis or c.disease_category:
                        cascade_diagnosis(
                            patient.mr_no, c.diagnosis, request.user,
                            disease_category=c.disease_category,
                            secondary_diagnoses=c.secondary_diagnoses,
                            clinical=c,
                        )

                    action_name = "SCHEDULE_MDT" if action == 'schedule_mdt' else "APPROVE_CLINICAL"
                    write_audit_log(request.user, action_name, "tblClinicalDetails", patient.mr_no, f"MDTID generated: {c.mdt_id}")
                    messages.success(
                        request,
                        f"MDT successfully scheduled for {c.date_mdt_planned.strftime('%d-%b-%Y')}! MDT ID: {c.mdt_id}. "
                        f"Clinical details remain editable until {lock_info['lock_time_str']} hrs on {c.date_mdt_planned.strftime('%d-%b-%Y')}."
                    )
                    return redirect('clinical_edit', clinical_id=clinical.clinical_id)
            else:
                for field, errs in form.errors.items():
                    for err in errs:
                        messages.error(request, f"{field}: {err}")
    else:
        form = ClinicalDetailsForm(instance=clinical)

    if not is_editable:
        for field in form.fields.values():
            field.widget.attrs['disabled'] = 'disabled'
            field.widget.attrs['readonly'] = 'readonly'

    today_local = timezone.localdate()
    blood_form = BloodInvestigationForm(initial={'test_date': today_local})
    imaging_form = ImagingInvestigationForm(initial={'imaging_date': today_local})
    path_form = PathologyInvestigationForm(initial={'path_date': today_local})
    mol_form = MolecularInvestigationForm(initial={'test_date': today_local})

    all_investigations = get_consolidated_investigations(clinical)
    uploaded_reports_qs = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')

    additional_diagnoses_rows = (
        _extract_additional_diagnoses_from_post(request)
        if (request.method == 'POST' and request.POST.get('additional_diagnoses_submitted') == '1')
        else clinical.get_additional_diagnoses_list()
    )

    context = {
        'form': form,
        'clinical': clinical,
        'patient': patient,
        'lock_info': lock_info,
        'is_editable': is_editable,
        'is_locked': lock_info['is_locked'],
        'is_scheduled': lock_info['is_scheduled'],
        'is_admin': lock_info['is_admin'],
        'is_approved': is_approved,
        'last_height_info': last_height_info,
        'additional_diagnoses_rows': additional_diagnoses_rows,
        'selected_purpose_ids': (
            [p.purpose_id for p in _extract_discussion_purposes_from_post(request)]
            if request.method == 'POST'
            else clinical.get_selected_purpose_ids()
        ),
        'clinical_photos': clinical.clinical_photos.filter(soft_deleted=False),
        'uploaded_reports': uploaded_reports_qs,
        'uploaded_report_sections': group_patient_reports_by_type(uploaded_reports_qs),
        'report_types': _get_active_report_types(),
        'can_edit_reports': can_edit_uploaded_reports(request.user),
        'blood_tests': clinical.blood_tests.all(),
        'imaging_tests': clinical.imaging_tests.all(),
        'pathology_tests': clinical.pathology_tests.all(),
        'molecular_tests': clinical.molecular_tests.all(),
        'all_investigations': all_investigations,
        'blood_form': blood_form,
        'imaging_form': imaging_form,
        'path_form': path_form,
        'mol_form': mol_form,
        'discussion_purposes': DiscussionPurpose.objects.filter(is_active=True).order_by('display_order', 'name'),
        'disease_categories': DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name'),
        'default_planned_date': get_next_mdt_date().strftime('%Y-%m-%d'),
    }
    return render(request, 'mdt/clinical_form.html', context)


@login_required
def start_mdt_view(request, clinical_id):
    """
    Starts an MDT discussion directly for a clinical episode (creating an MDTConsensus stub
    and MDT ID if missing) and redirects straight to the MDT Consensus Discussion page.
    """
    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient', 'consensus'),
        clinical_id=clinical_id, soft_deleted=False, patient__soft_deleted=False
    )
    if not can_edit_consensus(request.user):
        existing_consensus = getattr(clinical, 'consensus', None)
        if existing_consensus and can_view_clinical(request.user):
            return redirect('consensus_edit', consensus_id=existing_consensus.consensus_id)
        messages.error(request, "Permission denied: your role cannot start an MDT discussion.")
        return redirect('mdt_by_date')

    consensus, created = _ensure_mdt_consensus_stub(clinical, request.user)
    if created:
        write_audit_log(
            request.user, "START_MDT", "tblClinicalDetails", clinical.patient.mr_no,
            f"Started MDT Discussion (ClinicalID: {clinical.clinical_id}, MDTID: {clinical.mdt_id})"
        )
    return redirect('consensus_edit', consensus_id=consensus.consensus_id)


@login_required
def clinical_reschedule(request, clinical_id):
    """
    Dedicated endpoint to re-schedule MDT date (requires Consultant, SubAdmin, Resident, or Admin
    and a mandatory reschedule reason).
    """
    if not can_reschedule_mdt(request.user):
        messages.error(request, "Permission denied: your role cannot reschedule MDTs.")
        return redirect('dashboard')
    clinical = get_object_or_404(ClinicalDetails.objects.select_related('patient', 'consensus'), clinical_id=clinical_id, soft_deleted=False)
    patient = clinical.patient
    fallback_url = reverse('patient_search') + f"?mr={patient.mr_no}"
    next_url = _safe_redirect_url(request, request.POST.get('next_url') or request.GET.get('next'), fallback=fallback_url)

    if request.method == 'POST':
        new_date_str = request.POST.get('new_date') or request.POST.get('date_mdt_planned')
        reason = request.POST.get('reschedule_reason', '').strip()
        if not new_date_str:
            messages.error(request, "Please provide a valid Planned MDT Date.")
            return redirect(next_url)
        try:
            new_date = datetime.strptime(new_date_str, '%Y-%m-%d').date()
        except ValueError:
            messages.error(request, "Invalid date format.")
            return redirect(next_url)
        try:
            lock_str = reschedule_clinical_episode(clinical, new_date, reason, request.user)
            messages.success(
                request,
                f"MDT #{clinical.clinical_id} successfully re-scheduled to {new_date.strftime('%d-%b-%Y')}. "
                f"Clinical presentation is now editable until {lock_str} hrs on {new_date.strftime('%d-%b-%Y')}."
            )
        except ValueError as ve:
            messages.error(request, str(ve))
        return redirect(next_url)

    return redirect(next_url)


# ==========================================
# Diagnostic Investigations Handlers
# ==========================================

@login_required
def investigation_add(request, clinical_id, inv_type):
    if not can_edit_investigations(request.user):
        messages.error(request, "Permission denied: your role cannot add investigations.")
        return redirect('dashboard')
    clinical = get_object_or_404(ClinicalDetails, clinical_id=clinical_id, soft_deleted=False)
    lock_info = clinical.get_lock_status(request.user)
    if not lock_info['can_edit']:
        messages.error(
            request,
            f"Cannot modify investigations: Clinical presentation is locked (past {lock_info['lock_time_str']} on {clinical.date_mdt_planned}). "
            f"Re-schedule MDT to make edits."
        )
        return redirect('clinical_edit', clinical_id=clinical_id)

    if request.method == 'POST':
        form_map = {
            'blood': BloodInvestigationForm,
            'imaging': ImagingInvestigationForm,
            'pathology': PathologyInvestigationForm,
            'molecular': MolecularInvestigationForm,
        }
        form_cls = form_map.get(inv_type)
        if not form_cls:
            return redirect('clinical_edit', clinical_id=clinical_id)
        f = form_cls(request.POST, request.FILES)
        if f.is_valid():
            inv = f.save(commit=False)
            inv.clinical_details = clinical
            inv.entered_by = request.user.username
            inv.save()
            write_audit_log(request.user, f"ADD_{inv_type.upper()}", f"tbl{inv_type.capitalize()}", clinical.patient.mr_no, f"Added to ClinicalID: {clinical_id}")
            messages.success(request, f"{inv_type.capitalize()} investigation recorded successfully.")
        else:
            messages.error(request, f"Error saving investigation: {f.errors}")

    return redirect('clinical_edit', clinical_id=clinical_id)


@require_POST
@login_required
def investigation_edit(request, inv_type, inv_id):
    if not can_edit_investigations(request.user):
        messages.error(request, "Permission denied: your role cannot edit investigations.")
        return redirect('dashboard')
    spec_map = {
        'blood': (BloodInvestigation, BloodInvestigationForm),
        'imaging': (ImagingInvestigation, ImagingInvestigationForm),
        'pathology': (PathologyInvestigation, PathologyInvestigationForm),
        'molecular': (MolecularInvestigation, MolecularInvestigationForm),
    }
    spec = spec_map.get(inv_type)
    if not spec:
        return redirect('dashboard')
    model_cls, form_cls = spec
    item = get_object_or_404(model_cls, id=inv_id, clinical_details__soft_deleted=False)
    clinical = item.clinical_details
    clinical_id = clinical.clinical_id

    if clinical.is_finalized:
        messages.error(request, "Cannot edit investigations: MDT is already approved/finalized.")
        return redirect('clinical_edit', clinical_id=clinical_id)

    lock_info = clinical.get_lock_status(request.user)
    if not lock_info['can_edit']:
        messages.error(
            request,
            f"Cannot modify investigations: Clinical presentation is locked (past {lock_info['lock_time_str']} on {clinical.date_mdt_planned}). "
            f"Re-schedule MDT to make edits."
        )
        return redirect('clinical_edit', clinical_id=clinical_id)

    f = form_cls(request.POST, request.FILES, instance=item)
    if f.is_valid():
        inv = f.save()
        write_audit_log(
            request.user, f"EDIT_{inv_type.upper()}", f"tbl{inv_type.capitalize()}",
            clinical.patient.mr_no, f"Updated ID: {inv.id} on ClinicalID: {clinical_id}"
        )
        messages.success(request, f"{inv_type.capitalize()} investigation updated successfully.")
    else:
        messages.error(request, f"Error updating investigation: {f.errors}")

    return redirect('clinical_edit', clinical_id=clinical_id)


@require_POST
@login_required
def investigation_delete(request, inv_type, inv_id):
    if not can_edit_investigations(request.user):
        messages.error(request, "Permission denied: your role cannot delete investigations.")
        return redirect('dashboard')
    model_map = {
        'blood': BloodInvestigation,
        'imaging': ImagingInvestigation,
        'pathology': PathologyInvestigation,
        'molecular': MolecularInvestigation,
    }
    model_cls = model_map.get(inv_type)
    if not model_cls:
        return redirect('dashboard')
    item = get_object_or_404(model_cls, id=inv_id, clinical_details__soft_deleted=False)

    clinical = item.clinical_details
    clinical_id = clinical.clinical_id
    lock_info = clinical.get_lock_status(request.user)
    if not lock_info['can_edit']:
        messages.error(
            request,
            f"Cannot delete investigations: Clinical presentation is locked (past {lock_info['lock_time_str']} on {clinical.date_mdt_planned}). "
            f"Re-schedule MDT to make edits."
        )
        return redirect('clinical_edit', clinical_id=clinical_id)

    mr = clinical.patient.mr_no
    item.delete()
    write_audit_log(request.user, f"DELETE_{inv_type.upper()}", f"tbl{inv_type.capitalize()}", mr, f"Deleted ID: {inv_id}")
    messages.success(request, "Investigation deleted successfully.")
    return redirect('clinical_edit', clinical_id=clinical_id)


# ==========================================
# MDT Consensus Discussion
# ==========================================

@login_required
def consensus_edit(request, consensus_id):
    if not can_view_clinical(request.user):
        messages.error(request, "Permission denied: clinical staff access required.")
        return redirect('dashboard')
    consensus = get_object_or_404(
        MDTConsensus.objects.select_related('clinical_details', 'clinical_details__patient', 'clinical_details__discussion_purpose').prefetch_related('clinical_details__discussion_purposes'),
        consensus_id=consensus_id, clinical_details__soft_deleted=False
    )
    clinical = consensus.clinical_details
    patient = clinical.patient
    is_admin = is_admin_only(request.user)
    is_approved = (consensus.status == 'Approved')
    edit_mode = bool(is_admin and request.GET.get('edit') == '1')
    can_draft = can_edit_consensus(request.user) and not is_approved
    can_approve = can_approve_consensus(request.user) and not is_approved

    if request.method == 'POST':
        action = request.POST.get('action') or 'save_draft'
        admin_override = bool(is_admin and (request.POST.get('admin_override') == '1' or action == 'admin_override_save'))

        if is_approved and not admin_override:
            messages.error(request, "This MDT discussion is Approved and finalized. Use 'Add Follow-up MDT' for new updates, or Administrator override.")
            return redirect('consensus_edit', consensus_id=consensus.consensus_id)

        if not is_approved and not can_edit_consensus(request.user):
            messages.error(request, "Permission denied: your role cannot modify MDT consensus notes.")
            return redirect('consensus_edit', consensus_id=consensus.consensus_id)

        if action == 'approve' and not can_approve_consensus(request.user):
            messages.error(request, "Permission denied: only Consultants, SubAdmins, or Administrators can finalize & approve an MDT consensus.")
            return redirect('consensus_edit', consensus_id=consensus.consensus_id)

        def _sync_attendee_users(cons_obj):
            raw_ids = request.POST.getlist('attendee_user_ids')
            csv_ids = request.POST.get('attendee_user_ids_csv', '').strip()
            if csv_ids:
                raw_ids.extend([x.strip() for x in csv_ids.split(',') if x.strip()])
            valid_ids = [int(x) for x in raw_ids if str(x).isdigit()]
            if valid_ids or 'attendee_user_ids_csv' in request.POST:
                cons_obj.attendee_users.set(User.objects.filter(id__in=valid_ids, is_active=True))

        if action in ['save_draft', 'admin_override_save']:
            prev_snapshot = snapshot_consensus_state(consensus, clinical) if (is_approved and admin_override) else None
            edit_reason = request.POST.get('admin_edit_reason', '').strip() or "Administrator post-approval revision"
            form = MDTConsensusForm(request.POST, instance=consensus)
            if form.is_valid():

                c = form.save(commit=False)
                if not is_approved:
                    c.status = 'Draft'
                c.save()
                _sync_attendee_users(c)

                new_diag = format_title_case(request.POST.get('updated_diagnosis', ''))
                new_cat_id = request.POST.get('updated_disease_category', '').strip()
                new_sec_diag = format_title_case(request.POST.get('updated_secondary_diagnoses', ''))

                cat_obj = DiseaseCategory.objects.filter(id=new_cat_id).first() if new_cat_id else None
                fields_to_update = []
                if new_diag and new_diag != clinical.diagnosis:
                    clinical.diagnosis = new_diag
                    fields_to_update.append('diagnosis')
                if cat_obj != clinical.disease_category:
                    clinical.disease_category = cat_obj
                    fields_to_update.append('disease_category')
                if new_sec_diag != (clinical.secondary_diagnoses or ''):
                    clinical.secondary_diagnoses = new_sec_diag
                    fields_to_update.append('secondary_diagnoses')
                if fields_to_update:
                    clinical.save(update_fields=fields_to_update)
                    cascade_diagnosis(
                        patient.mr_no, clinical.diagnosis, request.user,
                        disease_category=clinical.disease_category,
                        secondary_diagnoses=clinical.secondary_diagnoses,
                        clinical=clinical,
                    )

                if is_approved and admin_override:
                    record_consensus_version(c, clinical, request.user, edit_reason, prev_snapshot)
                    messages.success(request, "Approved MDT discussion updated by Administrator (revision snapshot recorded).")
                else:
                    write_audit_log(request.user, "SAVE_MDT", "tblMDTConsensus", consensus.mdt_id or str(consensus.consensus_id), "MDT discussion saved as Draft")
                    messages.success(request, "MDT discussion saved as Draft.")
                return redirect('consensus_edit', consensus_id=consensus.consensus_id)

        elif action == 'approve' and not is_approved:
            form = MDTConsensusForm(request.POST, instance=consensus)
            if form.is_valid():
                with transaction.atomic():
                    c = form.save(commit=False)
                    c.status = 'Approved'
                    c.date_mdt_conducted = c.date_mdt_conducted or timezone.localdate()
                    c.approved_by = request.user.username
                    c.approved_on = timezone.now()
                    c.save()
                    _sync_attendee_users(c)

                    new_diag = format_title_case(request.POST.get('updated_diagnosis', ''))
                    new_cat_id = request.POST.get('updated_disease_category', '').strip()
                    new_sec_diag = format_title_case(request.POST.get('updated_secondary_diagnoses', ''))

                    cat_obj = DiseaseCategory.objects.filter(id=new_cat_id).first() if new_cat_id else None
                    fields_to_update = ['status']
                    clinical.status = 'Approved'
                    if new_diag and new_diag != clinical.diagnosis:
                        clinical.diagnosis = new_diag
                        fields_to_update.append('diagnosis')
                    if cat_obj != clinical.disease_category:
                        clinical.disease_category = cat_obj
                        fields_to_update.append('disease_category')
                    if new_sec_diag != (clinical.secondary_diagnoses or ''):
                        clinical.secondary_diagnoses = new_sec_diag
                        fields_to_update.append('secondary_diagnoses')
                    clinical.save(update_fields=fields_to_update)
                    cascade_diagnosis(
                        patient.mr_no, clinical.diagnosis, request.user,
                        disease_category=clinical.disease_category,
                        secondary_diagnoses=clinical.secondary_diagnoses,
                        clinical=clinical,
                    )

                    q_info = c.get_quorum_analysis()
                    quorum_detail = f"Quorum: {q_info['present_count']}/{q_info['total_count']} ({', '.join(q_info['present_names']) or 'None'})"
                    write_audit_log(request.user, "APPROVE_MDT", "tblMDTConsensus", consensus.mdt_id or str(consensus.consensus_id), f"MDT discussion APPROVED. {quorum_detail}")

                    approving_user = request.user
                    def _post_commit_backup():
                        try:
                            bk_setting = BackupSetting.get_settings()
                            if bk_setting.auto_backup_on_mdt_finalization:
                                from .backup_service import create_backup
                                create_backup(prefix="AutoMDT_Finalized_", user=approving_user)
                        except Exception:
                            pass

                    transaction.on_commit(_post_commit_backup)

                    messages.success(request, "MDT Discussion APPROVED and finalized.")
                    return redirect('consensus_edit', consensus_id=consensus.consensus_id)
    else:
        form = MDTConsensusForm(instance=consensus)

    if (is_approved and not edit_mode) or (not is_approved and not can_edit_consensus(request.user)):
        for field in form.fields.values():
            field.widget.attrs['disabled'] = 'disabled'
            field.widget.attrs['readonly'] = 'readonly'

    investigations = get_consolidated_investigations(clinical)
    quick_add_users = UserProfile.objects.filter(
        in_quick_add_panel=True,
        user__is_active=True
    ).select_related('user', 'department', 'designation', 'institution').order_by('full_name', 'user__username')
    doctors = UserProfile.objects.filter(
        user__is_active=True
    ).select_related('user', 'department', 'designation', 'institution').order_by('full_name', 'user__username')
    panel_members = MDTPanelMember.objects.filter(is_active=True).order_by('display_order', 'name')
    disease_categories = DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name')
    versions = consensus.versions.all()[:10]
    selected_attendee_ids = list(consensus.attendee_users.values_list('id', flat=True))
    uploaded_reports_qs = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')

    context = {
        'form': form,
        'consensus': consensus,
        'clinical': clinical,
        'patient': patient,
        'is_approved': is_approved,
        'is_admin': is_admin,
        'edit_mode': edit_mode,
        'can_draft': can_draft,
        'can_approve': can_approve,
        'versions': versions,
        'selected_attendee_ids': selected_attendee_ids,
        'investigations': investigations,
        'clinical_photos': clinical.clinical_photos.filter(soft_deleted=False),
        'uploaded_reports': uploaded_reports_qs,
        'uploaded_report_sections': group_patient_reports_by_type(uploaded_reports_qs),
        'doctors': doctors,
        'quick_add_users': quick_add_users,
        'panel_members': panel_members,
        'disease_categories': disease_categories,
    }
    return render(request, 'mdt/consensus_form.html', context)


# ==========================================
# Live MDT Meeting Mode (Big Screen)
# ==========================================

@login_required
def live_presentation(request, consensus_id):
    if not can_view_clinical(request.user):
        messages.error(request, "Permission denied: clinical staff access required.")
        return redirect('dashboard')
    consensus = get_object_or_404(
        MDTConsensus.objects.select_related('clinical_details', 'clinical_details__patient', 'clinical_details__discussion_purpose').prefetch_related('clinical_details__discussion_purposes'),
        consensus_id=consensus_id, clinical_details__soft_deleted=False
    )
    clinical = consensus.clinical_details
    patient = clinical.patient
    investigations = get_consolidated_investigations(clinical)

    is_admin = is_admin_only(request.user)
    is_approved = (consensus.status == 'Approved')
    edit_mode = bool(is_admin and request.GET.get('edit') == '1')

    if request.method == 'POST':
        admin_override = bool(is_admin and request.POST.get('admin_override') == '1')
        if is_approved and not admin_override:
            messages.error(request, "This MDT discussion is Approved and finalized. Non-administrators cannot edit.")
            return redirect('live_presentation', consensus_id=consensus.consensus_id)
        if not is_approved and not can_edit_consensus(request.user):
            messages.error(request, "Permission denied: your role cannot modify MDT discussion notes.")
            return redirect('live_presentation', consensus_id=consensus.consensus_id)

        prev_snapshot = snapshot_consensus_state(consensus, clinical) if (is_approved and admin_override) else None
        edit_reason = request.POST.get('admin_edit_reason', '').strip() or "Administrator post-approval live screen revision"

        consensus.mdt_discussion = request.POST.get('mdt_discussion', '')
        consensus.consensus = request.POST.get('consensus', '')
        consensus.followup_actions = request.POST.get('followup_actions', '')
        consensus.attendees = request.POST.get('attendees', '')
        consensus.save()

        if is_approved and admin_override:
            record_consensus_version(consensus, clinical, request.user, edit_reason, prev_snapshot)
            messages.success(request, "Approved MDT discussion updated by Administrator (revision snapshot recorded).")
        else:
            messages.success(request, "Real-time meeting notes updated.")
        return redirect('live_presentation', consensus_id=consensus.consensus_id)

    quick_add_users = UserProfile.objects.filter(
        in_quick_add_panel=True,
        user__is_active=True
    ).select_related('user', 'department', 'designation', 'institution').order_by('full_name', 'user__username')
    doctors = UserProfile.objects.filter(
        user__is_active=True
    ).select_related('user', 'department', 'designation', 'institution').order_by('full_name', 'user__username')
    panel_members = MDTPanelMember.objects.filter(is_active=True).order_by('display_order', 'name')

    context = {
        'consensus': consensus,
        'clinical': clinical,
        'patient': patient,
        'investigations': investigations,
        'doctors': doctors,
        'quick_add_users': quick_add_users,
        'panel_members': panel_members,
        'is_admin': is_admin,
        'is_approved': is_approved,
        'edit_mode': edit_mode,
    }
    return render(request, 'mdt/live_presentation.html', context)


@login_required
def api_add_panel_member(request):
    """API / endpoint to add a custom panel member name to MDTPanelMember lookup."""
    if not can_edit_consensus(request.user):
        return JsonResponse({'success': False, 'error': 'Permission denied.'}, status=403)
    if request.method == 'POST':
        name = format_title_case(request.POST.get('name', ''))
        specialty = request.POST.get('specialty', '').strip()
        if not name:
            return JsonResponse({'success': False, 'error': 'Name is required.'}, status=400)
        
        member, created = MDTPanelMember.objects.get_or_create(
            name=name,
            defaults={
                'specialty': specialty,
                'is_active': True,
                'display_order': MDTPanelMember.objects.count() + 1
            }
        )
        return JsonResponse({
            'success': True,
            'created': created,
            'id': member.id,
            'name': member.name,
            'specialty': member.specialty,
            'display': str(member)
        })
    return JsonResponse({'success': False, 'error': 'POST method required.'}, status=405)


# ==========================================
# Reports & Formal Printouts
# ==========================================

@login_required
def report_clinical_summary(request, clinical_id):
    if not can_view_clinical(request.user):
        return HttpResponseForbidden("Access Denied: Clinical staff authorization required.")
    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient', 'discussion_purpose').prefetch_related('discussion_purposes'),
        clinical_id=clinical_id, soft_deleted=False
    )
    patient = clinical.patient
    investigations = get_consolidated_investigations(clinical)
    write_audit_log(request.user, "PRINT_CLINICAL", "tblClinicalDetails", patient.mr_no, f"ClinicalID: {clinical_id}")

    context = {
        'clinical': clinical,
        'patient': patient,
        'investigations': investigations,
        'clinical_photos': clinical.clinical_photos.filter(soft_deleted=False),
        'print_date': timezone.now(),
    }
    return render(request, 'mdt/report_clinical_summary.html', context)


@login_required
def report_mdt_full(request, consensus_id):
    if not can_view_clinical(request.user):
        return HttpResponseForbidden("Access Denied: Clinical staff authorization required.")
    consensus = get_object_or_404(
        MDTConsensus.objects.select_related('clinical_details', 'clinical_details__patient', 'clinical_details__discussion_purpose').prefetch_related('clinical_details__discussion_purposes', 'attendee_users__profile'),
        consensus_id=consensus_id, clinical_details__soft_deleted=False
    )
    clinical = consensus.clinical_details
    patient = clinical.patient
    investigations = get_consolidated_investigations(clinical)
    attendees_display = (consensus.attendees or '').strip()
    if not attendees_display:
        user_names = []
        for u in consensus.attendee_users.all():
            prof = getattr(u, 'profile', None)
            user_names.append(prof.get_display_name() if prof else (u.get_full_name() or u.username))
        attendees_display = ", ".join(n for n in user_names if n)
    write_audit_log(request.user, "PRINT", "tblMDTConsensus", consensus.mdt_id or str(consensus.consensus_id), f"Full MDT Report printed")

    context = {
        'consensus': consensus,
        'clinical': clinical,
        'patient': patient,
        'investigations': investigations,
        'clinical_photos': clinical.clinical_photos.filter(soft_deleted=False),
        'attendees_display': attendees_display,
        'quorum_analysis': consensus.get_quorum_analysis(),
        'print_date': timezone.now(),
    }
    return render(request, 'mdt/report_mdt_full.html', context)


# ==========================================
# Audit Trail & User Governance
# ==========================================

@login_required
def audit_log_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied: Only Administrators can inspect audit logs.")

    query = request.GET.get('q', '').strip()
    logs = AuditLog.objects.all()
    if query:
        logs = logs.filter(
            username__icontains=query
        ) | logs.filter(
            action__icontains=query
        ) | logs.filter(
            record_ref__icontains=query
        ) | logs.filter(
            notes__icontains=query
        )

    logs = logs[:100]
    return render(request, 'mdt/audit_log.html', {'logs': logs, 'query': query})


# ==========================================
# Reference Lookups Management (Admin / SubAdmin)
# ==========================================

@login_required
def manage_purposes_view(request):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    if request.method == 'POST':
        action = request.POST.get('action') or 'save_draft'
        if action == 'add':
            name = request.POST.get('name', '').strip()
            order_raw = request.POST.get('display_order', '').strip()
            if name:
                order_val = int(order_raw) if order_raw.isdigit() else (DiscussionPurpose.objects.count() + 1)
                obj, created = DiscussionPurpose.objects.get_or_create(
                    name=name,
                    defaults={'display_order': order_val, 'is_active': True}
                )
                if not created and not obj.is_active:
                    obj.is_active = True
                    obj.save()
                write_audit_log(
                    request.user,
                    "ADD_PURPOSE",
                    "tblDiscussionPurpose",
                    name,
                    f"Admin {request.user.username} created discussion purpose '{name}'."
                )
                messages.success(request, f"Discussion Purpose '{name}' added successfully.")
            else:
                messages.error(request, "Discussion purpose name cannot be empty.")

        elif action == 'toggle':
            purpose_id = request.POST.get('purpose_id')
            p = get_object_or_404(DiscussionPurpose, purpose_id=purpose_id)
            p.is_active = not p.is_active
            p.save()
            status_text = "activated" if p.is_active else "deactivated"
            write_audit_log(
                request.user,
                "TOGGLE_PURPOSE",
                "tblDiscussionPurpose",
                p.name,
                f"Admin {request.user.username} {status_text} purpose '{p.name}'."
            )
            messages.success(request, f"Purpose '{p.name}' has been {status_text}.")

        elif action == 'delete':
            if is_admin_only(request.user):
                purpose_id = request.POST.get('purpose_id')
                p = get_object_or_404(DiscussionPurpose, purpose_id=purpose_id)
                p_name = p.name
                p.delete()
                write_audit_log(
                    request.user,
                    "DELETE_PURPOSE",
                    "tblDiscussionPurpose",
                    p_name,
                    f"Admin {request.user.username} deleted purpose '{p_name}'."
                )
                messages.success(request, f"Purpose '{p_name}' permanently deleted.")
            else:
                messages.error(request, "Only Administrators can delete lookup entries.")

        return redirect('manage_purposes')

    purposes = DiscussionPurpose.objects.all().order_by('display_order', 'name')
    return render(request, 'mdt/manage_purposes.html', {'purposes': purposes})


@login_required
def api_add_discussion_purpose(request):
    if not is_admin_only(request.user):
        return JsonResponse({'error': 'Access denied: Administrators only'}, status=403)

    if request.method == 'POST':
        name = format_title_case(request.POST.get('name', ''))
        if not name:
            return JsonResponse({'error': 'Purpose name cannot be empty'}, status=400)

        obj, created = DiscussionPurpose.objects.get_or_create(
            name=name,
            defaults={'display_order': DiscussionPurpose.objects.count() + 1, 'is_active': True}
        )
        if not obj.is_active:
            obj.is_active = True
            obj.save()

        write_audit_log(
            request.user,
            "ADD_LOOKUP",
            "tblDiscussionPurpose",
            name,
            f"Admin {request.user.username} added MDT discussion purpose '{name}'."
        )
        return JsonResponse({'id': obj.purpose_id, 'name': obj.name, 'created': created})

    return JsonResponse({'error': 'POST method required'}, status=405)


@login_required
def api_reorder_discussion_purposes(request):
    if not is_admin_only(request.user):
        return JsonResponse({'error': 'Access denied: Administrators only'}, status=403)

    if request.method == 'POST':
        order_ids = []
        try:
            if request.body:
                data = json.loads(request.body)
                order_ids = data.get('order', [])
        except Exception:
            pass

        if not order_ids:
            order_ids = request.POST.getlist('order') or request.POST.getlist('order[]')

        if not order_ids:
            return JsonResponse({'error': 'No order sequence provided'}, status=400)

        with transaction.atomic():
            for idx, pid in enumerate(order_ids, start=1):
                try:
                    DiscussionPurpose.objects.filter(purpose_id=int(pid)).update(display_order=idx)
                except (ValueError, TypeError):
                    continue

        write_audit_log(
            request.user,
            "REORDER_PURPOSES",
            "tblDiscussionPurpose",
            f"{len(order_ids)} items",
            f"Admin {request.user.username} reordered discussion purposes via drag-and-drop."
        )
        return JsonResponse({'status': 'ok', 'message': 'Discussion purposes order updated successfully.'})

    return JsonResponse({'error': 'POST method required'}, status=405)




# ==========================================
# User Account Management (Admin / SubAdmin)
# ==========================================

@login_required
def user_list_view(request):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    query = request.GET.get('q', '').strip()
    role_filter = request.GET.get('role', '').strip()
    dept_filter = request.GET.get('department', '').strip()
    inst_filter = request.GET.get('institution', '').strip()
    status_filter = request.GET.get('status', '').strip()
    quick_add_filter = request.GET.get('quick_add', '').strip()

    users_qs = User.objects.select_related('profile', 'profile__department', 'profile__designation', 'profile__institution').order_by('username')

    if query:
        users_qs = users_qs.filter(
            Q(username__icontains=query) |
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(profile__full_name__icontains=query) |
            Q(profile__department__name__icontains=query) |
            Q(profile__designation__name__icontains=query) |
            Q(profile__institution__name__icontains=query)
        )

    if role_filter:
        users_qs = users_qs.filter(profile__role=role_filter)

    if dept_filter:
        users_qs = users_qs.filter(profile__department_id=dept_filter)

    if inst_filter:
        users_qs = users_qs.filter(profile__institution_id=inst_filter)

    if quick_add_filter == '1':
        users_qs = users_qs.filter(profile__in_quick_add_panel=True)
    elif quick_add_filter == '0':
        users_qs = users_qs.filter(profile__in_quick_add_panel=False)

    if status_filter == 'active':
        users_qs = users_qs.filter(is_active=True)
    elif status_filter == 'inactive':
        users_qs = users_qs.filter(is_active=False)

    total_count = users_qs.count()
    active_count = User.objects.filter(is_active=True).count()
    inactive_count = User.objects.filter(is_active=False).count()
    pending_users = User.objects.filter(profile__is_approved=False).select_related('profile', 'profile__department', 'profile__designation').order_by('-date_joined')
    pending_approvals_count = pending_users.count()
    departments = Department.objects.filter(is_active=True)
    institutions = Institution.objects.filter(is_active=True)

    context = {
        'users': users_qs,
        'roles': UserProfile.ROLE_CHOICES,
        'departments': departments,
        'institutions': institutions,
        'query': query,
        'selected_role': role_filter,
        'selected_dept': dept_filter,
        'selected_inst': inst_filter,
        'quick_add_filter': quick_add_filter,
        'status_filter': status_filter,
        'is_admin': is_admin_only(request.user),
        'total_count': total_count,
        'active_count': active_count,
        'inactive_count': inactive_count,
        'pending_users': pending_users,
        'pending_approvals_count': pending_approvals_count,
    }
    return render(request, 'mdt/user_list.html', context)


@login_required
def user_create_view(request):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    roles = UserProfile.ROLE_CHOICES
    valid_roles = {r[0] for r in roles}
    prefixes = ['Dr.', 'Mr', 'Mrs', 'Ms', 'Prof.']
    departments = Department.objects.filter(is_active=True)
    designations = Designation.objects.filter(is_active=True)
    institutions = Institution.objects.filter(is_active=True)

    if request.method == 'POST':
        uname = request.POST.get('username', '').strip().lower()
        prefix = request.POST.get('prefix', 'Dr.').strip()
        fname = format_title_case(request.POST.get('first_name', ''))
        email = request.POST.get('email', '').strip()
        pword = request.POST.get('password', '').strip()
        role = request.POST.get('role', 'Consultant').strip()
        dept_id = request.POST.get('department', '').strip()
        desig_id = request.POST.get('designation', '').strip()
        inst_id = request.POST.get('institution', '').strip()
        in_quick_add = (request.POST.get('in_quick_add_panel') == 'on')

        form_ctx = {
            'roles': roles, 'prefixes': prefixes,
            'departments': departments, 'designations': designations,
            'institutions': institutions, 'target_user': None,
        }

        if not uname or not pword:
            messages.error(request, "Username and Password are required.")
            return render(request, 'mdt/user_form.html', form_ctx)

        if role not in valid_roles:
            messages.error(request, "Invalid role selection.")
            return render(request, 'mdt/user_form.html', form_ctx)

        try:
            validate_password(pword)
        except ValidationError as exc:
            for err in exc.messages:
                messages.error(request, err)
            return render(request, 'mdt/user_form.html', form_ctx)

        if User.objects.filter(username__iexact=uname).exists():
            messages.error(request, f"Username '{uname}' already exists. Please choose a different username.")
            return render(request, 'mdt/user_form.html', form_ctx)

        is_staff = (role == 'Admin')
        is_superuser = (role == 'Admin')

        user = User.objects.create_user(
            username=uname,
            email=email,
            password=pword,
            first_name=fname,
            is_staff=is_staff,
            is_superuser=is_superuser
        )

        dept_obj = Department.objects.filter(id=dept_id).first() if dept_id else None
        desig_obj = Designation.objects.filter(id=desig_id).first() if desig_id else None
        inst_obj = Institution.objects.filter(id=inst_id).first() if inst_id else None

        UserProfile.objects.update_or_create(
            user=user,
            defaults={
                'prefix': prefix,
                'full_name': fname,
                'role': role,
                'user_level': role.upper(),
                'department': dept_obj,
                'designation': desig_obj,
                'institution': inst_obj,
                'in_quick_add_panel': in_quick_add,
            }
        )

        write_audit_log(
            request.user,
            "USER_CREATE",
            "tblUsers",
            uname,
            f"Created user account '{uname}' ({prefix} {fname}) with role '{role}', dept '{dept_obj}', desig '{desig_obj}', inst '{inst_obj}'."
        )

        messages.success(request, f"User account '{prefix} {fname or uname}' created successfully with role '{role}'.")
        return redirect('user_list')

    return render(request, 'mdt/user_form.html', {
        'roles': roles, 'prefixes': prefixes,
        'departments': departments, 'designations': designations,
        'institutions': institutions,
        'target_user': None
    })


@login_required
def user_edit_view(request, user_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    target_user = get_object_or_404(User.objects.select_related('profile'), id=user_id)
    roles = UserProfile.ROLE_CHOICES
    valid_roles = {r[0] for r in roles}
    prefixes = ['Dr.', 'Mr', 'Mrs', 'Ms', 'Prof.']
    departments = Department.objects.filter(is_active=True)
    designations = Designation.objects.filter(is_active=True)
    institutions = Institution.objects.filter(is_active=True)
    is_admin = is_admin_only(request.user)

    if request.method == 'POST':
        prefix = request.POST.get('prefix', 'Dr.').strip()
        fname = format_title_case(request.POST.get('first_name', ''))
        email = request.POST.get('email', '').strip()
        role = request.POST.get('role', 'Consultant').strip()
        dept_id = request.POST.get('department', '').strip()
        desig_id = request.POST.get('designation', '').strip()
        inst_id = request.POST.get('institution', '').strip()
        in_quick_add = (request.POST.get('in_quick_add_panel') == 'on')
        new_pwd = request.POST.get('password', '').strip()

        if role not in valid_roles:
            messages.error(request, "Invalid role selection.")
            return render(request, 'mdt/user_form.html', {
                'target_user': target_user, 'roles': roles, 'prefixes': prefixes,
                'departments': departments, 'designations': designations,
                'institutions': institutions, 'is_admin': is_admin,
            })

        if new_pwd:
            try:
                validate_password(new_pwd, user=target_user)
            except ValidationError as exc:
                for err in exc.messages:
                    messages.error(request, err)
                return render(request, 'mdt/user_form.html', {
                    'target_user': target_user, 'roles': roles, 'prefixes': prefixes,
                    'departments': departments, 'designations': designations,
                    'institutions': institutions, 'is_admin': is_admin,
                })

        target_user.first_name = fname
        target_user.email = email

        if is_admin and target_user.id != request.user.id:
            target_user.is_active = (request.POST.get('is_active') == 'on')

        if new_pwd:
            target_user.set_password(new_pwd)

        target_user.is_staff = (role == 'Admin')
        if role == 'Admin':
            target_user.is_superuser = True
        elif target_user.is_superuser and role != 'Admin' and target_user.id != request.user.id:
            target_user.is_superuser = False

        target_user.save()

        dept_obj = Department.objects.filter(id=dept_id).first() if dept_id else None
        desig_obj = Designation.objects.filter(id=desig_id).first() if desig_id else None
        inst_obj = Institution.objects.filter(id=inst_id).first() if inst_id else None

        profile, _ = UserProfile.objects.get_or_create(user=target_user)
        profile.prefix = prefix
        profile.full_name = fname
        profile.role = role
        profile.user_level = role.upper()
        profile.department = dept_obj
        profile.designation = desig_obj
        profile.institution = inst_obj
        profile.in_quick_add_panel = in_quick_add
        profile.save()

        write_audit_log(
            request.user,
            "USER_EDIT",
            "tblUsers",
            target_user.username,
            f"Updated user account '{target_user.username}' (Name: {prefix} {fname}, Role: {role}, Dept: {dept_obj}, Desig: {desig_obj}, Inst: {inst_obj}, Active: {target_user.is_active})."
        )

        messages.success(request, f"User account '{target_user.username}' updated successfully.")
        return redirect('user_list')

    return render(request, 'mdt/user_form.html', {
        'target_user': target_user,
        'roles': roles,
        'prefixes': prefixes,
        'departments': departments,
        'designations': designations,
        'institutions': institutions,
        'is_admin': is_admin,
    })


@login_required
@require_POST
def user_toggle_quick_add_view(request, user_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('user_list')

    target_user = get_object_or_404(User.objects.select_related('profile'), id=user_id)
    profile, _ = UserProfile.objects.get_or_create(user=target_user)
    profile.in_quick_add_panel = not profile.in_quick_add_panel
    profile.save()

    status_str = "added to" if profile.in_quick_add_panel else "removed from"
    messages.success(request, f"User '{profile.get_display_name()}' has been {status_str} the MDT Quick-Add panel.")

    return redirect(_safe_redirect_url(request, request.META.get('HTTP_REFERER'), fallback='user_list'))


@login_required
@require_POST
def user_toggle_active_view(request, user_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied. Only Administrators can activate or deactivate accounts.")
        return redirect('user_list')

    target_user = get_object_or_404(User, id=user_id)
    if target_user.id == request.user.id:
        messages.error(request, "You cannot deactivate your own administrative account.")
        return redirect('user_list')

    target_user.is_active = not target_user.is_active
    target_user.save()

    status_str = "activated" if target_user.is_active else "deactivated"
    write_audit_log(
        request.user,
        f"USER_{status_str.upper()}",
        "tblUsers",
        target_user.username,
        f"Admin {request.user.username} {status_str} account for '{target_user.username}'."
    )

    messages.success(request, f"User '{target_user.username}' has been successfully {status_str}.")
    return redirect('user_list')


@login_required
def user_delete_view(request, user_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied. Only Administrators can delete user accounts.")
        return redirect('user_list')

    target_user = get_object_or_404(User, id=user_id)
    if target_user.id == request.user.id:
        messages.error(request, "Action blocked: You cannot delete your own administrative account.")
        return redirect('user_list')

    if request.method == 'POST':
        confirm = request.POST.get('confirm_delete')
        if not confirm:
            messages.error(request, "Please check the confirmation box to verify permanent user deletion.")
            return render(request, 'mdt/user_confirm_delete.html', {'target_user': target_user})

        uname = target_user.username
        full_name = getattr(target_user.profile, 'full_name', '') or target_user.get_full_name() or uname
        role_name = getattr(target_user.profile, 'role', 'User')

        target_user.delete()

        write_audit_log(
            request.user,
            "USER_DELETE",
            "tblUsers",
            uname,
            f"Admin {request.user.username} permanently deleted user account '{uname}' ({full_name}, Role: {role_name})."
        )

        messages.success(request, f"User account '{uname}' has been permanently deleted.")
        return redirect('user_list')

    return render(request, 'mdt/user_confirm_delete.html', {'target_user': target_user})


@login_required
def user_approve_view(request, user_id):
    """
    Review and approve pending user registration (Admin only).
    Allows reviewing the requested role/department/designation and confirming activation.
    """
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('user_list')

    target_user = get_object_or_404(User.objects.select_related('profile'), id=user_id)
    profile, _ = UserProfile.objects.get_or_create(user=target_user)
    roles = UserProfile.ROLE_CHOICES
    valid_roles = {r[0] for r in roles}
    prefixes = ['Dr.', 'Mr', 'Mrs', 'Ms', 'Prof.']
    departments = Department.objects.filter(is_active=True).order_by('name')
    designations = Designation.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        prefix = request.POST.get('prefix', profile.prefix or 'Dr.').strip()
        fname = format_title_case(request.POST.get('first_name', target_user.first_name))
        role = request.POST.get('role', profile.role).strip()
        if role not in valid_roles:
            messages.error(request, "Invalid role selection.")
            return redirect('user_approve', user_id=user_id)
        dept_id = request.POST.get('department', '').strip()
        desig_id = request.POST.get('designation', '').strip()
        in_quick_add = (request.POST.get('in_quick_add_panel') == 'on')

        if fname:
            target_user.first_name = fname
        target_user.is_active = True
        if role == 'Admin':
            target_user.is_staff = True
            target_user.is_superuser = True
        else:
            target_user.is_staff = False
            if target_user.id != request.user.id:
                target_user.is_superuser = False
        target_user.save()

        orig_role = profile.role
        profile.prefix = prefix
        profile.full_name = fname
        profile.role = role
        profile.user_level = role.upper()
        profile.department = Department.objects.filter(id=dept_id).first() if dept_id.isdigit() else None
        profile.designation = Designation.objects.filter(id=desig_id).first() if desig_id.isdigit() else None
        profile.in_quick_add_panel = in_quick_add
        profile.is_approved = True
        profile.approved_by = request.user
        profile.approved_at = timezone.now()
        profile.save()

        write_audit_log(
            request.user,
            "USER_APPROVED",
            "tblUsers",
            target_user.username,
            f"Admin {request.user.username} approved user '{target_user.username}' ({profile.get_display_name()}) with assigned role '{role}' (Requested: '{orig_role}')."
        )

        messages.success(request, f"User account '{profile.get_display_name()}' has been approved and activated successfully.")
        return redirect('user_list')

    return render(request, 'mdt/user_approve_confirm.html', {
        'target_user': target_user,
        'profile': profile,
        'roles': roles,
        'prefixes': prefixes,
        'departments': departments,
        'designations': designations,
    })


@login_required
@require_POST
def user_reject_view(request, user_id):
    """
    Reject and remove a pending self-registered user account (Admin only).
    Refuses to delete already-approved or active accounts.
    """
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    target_user = get_object_or_404(User.objects.select_related('profile'), id=user_id)
    if target_user.id == request.user.id:
        messages.error(request, "Action blocked: You cannot reject your own account.")
        return redirect('user_list')

    profile = getattr(target_user, 'profile', None)
    if target_user.is_active or (profile and profile.is_approved):
        messages.error(
            request,
            f"User '{target_user.username}' is already approved/active. Use Edit or Delete instead."
        )
        return redirect('user_list')

    uname = target_user.username
    display_name = profile.get_display_name() if profile else (target_user.first_name or uname)
    req_role = profile.role if profile else 'Unknown'
    req_dept = profile.department.name if (profile and profile.department) else 'None'
    req_desig = profile.designation.name if (profile and profile.designation) else 'None'

    with transaction.atomic():
        target_user.delete()
        write_audit_log(
            request.user,
            "USER_REJECTED",
            "tblUsers",
            uname,
            f"Admin {request.user.username} rejected pending registration for '{uname}' ({display_name}, Requested Role: '{req_role}', Dept: '{req_dept}', Desig: '{req_desig}')."
        )

    messages.success(request, f"Registration request for '{display_name}' ({uname}) has been rejected and removed.")
    return redirect('user_list')


# ==========================================
# Admin Record Deletion Views
# ==========================================

@login_required
def patient_delete_view(request, mr_no):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted. Only Administrators can delete patient records.")
        return redirect('patient_search')

    patient = get_object_or_404(Patient, mr_no__iexact=mr_no, soft_deleted=False)
    episodes = patient.clinical_episodes.filter(soft_deleted=False)
    episodes_count = episodes.count()
    consensus_count = MDTConsensus.objects.filter(clinical_details__in=episodes).count()
    blood_count = BloodInvestigation.objects.filter(clinical_details__in=episodes).count()
    imaging_count = ImagingInvestigation.objects.filter(clinical_details__in=episodes).count()
    pathology_count = PathologyInvestigation.objects.filter(clinical_details__in=episodes).count()
    molecular_count = MolecularInvestigation.objects.filter(clinical_details__in=episodes).count()
    total_inv_count = blood_count + imaging_count + pathology_count + molecular_count

    if request.method == 'POST':
        confirm = request.POST.get('confirm_delete')
        reason = request.POST.get('deletion_reason', '').strip() or "Archived by Administrator"
        if not confirm:
            messages.error(request, "You must check the confirmation checkbox to delete this patient.")
            return render(request, 'mdt/patient_confirm_delete.html', {
                'patient': patient,
                'episodes_count': episodes_count,
                'consensus_count': consensus_count,
                'total_inv_count': total_inv_count,
                'blood_count': blood_count,
                'imaging_count': imaging_count,
                'pathology_count': pathology_count,
                'molecular_count': molecular_count,
            })

        with transaction.atomic():
            now_ts = timezone.now()
            p_mr = patient.mr_no
            p_name = patient.name
            patient.soft_deleted = True
            patient.deleted_by = request.user.username
            patient.deleted_on = now_ts
            patient.deletion_reason = reason
            patient.save(update_fields=['soft_deleted', 'deleted_by', 'deleted_on', 'deletion_reason'])
            episodes.update(
                soft_deleted=True,
                deleted_by=request.user.username,
                deleted_on=now_ts,
                deletion_reason=f"Parent patient archived: {reason}",
            )
            patient.diagnoses.filter(soft_deleted=False).update(soft_deleted=True)

            write_audit_log(
                request.user,
                "SOFT_DELETE_PATIENT",
                "tblPatients",
                p_mr,
                f"Soft-deleted patient {p_mr} ({p_name}) and archived {episodes_count} MDTs, {consensus_count} consensus decisions, and {total_inv_count} investigations. Reason: {reason}"
            )

        messages.success(request, f"Patient {p_mr} ({p_name}) has been safely archived (soft-deleted) from active clinical views.")
        return redirect('patient_search')

    return render(request, 'mdt/patient_confirm_delete.html', {
        'patient': patient,
        'episodes_count': episodes_count,
        'consensus_count': consensus_count,
        'total_inv_count': total_inv_count,
        'blood_count': blood_count,
        'imaging_count': imaging_count,
        'pathology_count': pathology_count,
        'molecular_count': molecular_count,
    })


@login_required
def clinical_delete_view(request, clinical_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted. Only Administrators can delete MDT presentations.")
        return redirect('dashboard')

    clinical = get_object_or_404(ClinicalDetails, clinical_id=clinical_id, soft_deleted=False)
    patient = clinical.patient
    has_consensus = hasattr(clinical, 'consensus') and clinical.consensus is not None
    blood_count = clinical.blood_tests.count()
    imaging_count = clinical.imaging_tests.count()
    pathology_count = clinical.pathology_tests.count()
    molecular_count = clinical.molecular_tests.count()
    total_inv_count = blood_count + imaging_count + pathology_count + molecular_count

    if request.method == 'POST':
        confirm = request.POST.get('confirm_delete')
        reason = request.POST.get('deletion_reason', '').strip() or "Archived by Administrator"
        if not confirm:
            messages.error(request, "You must check the confirmation checkbox to delete this presentation.")
            return render(request, 'mdt/clinical_confirm_delete.html', {
                'clinical': clinical,
                'patient': patient,
                'has_consensus': has_consensus,
                'total_inv_count': total_inv_count,
                'blood_count': blood_count,
                'imaging_count': imaging_count,
                'pathology_count': pathology_count,
                'molecular_count': molecular_count,
            })

        with transaction.atomic():
            mdt_ref = f"Clinical #{clinical.clinical_id} (MDT ID: {clinical.mdt_id or 'Draft'})"
            p_mr = patient.mr_no
            p_name = patient.name
            clinical.soft_deleted = True
            clinical.deleted_by = request.user.username
            clinical.deleted_on = timezone.now()
            clinical.deletion_reason = reason
            clinical.save(update_fields=['soft_deleted', 'deleted_by', 'deleted_on', 'deletion_reason'])

            write_audit_log(
                request.user,
                "SOFT_DELETE_MDT",
                "tblClinicalDetails",
                mdt_ref,
                f"Soft-deleted MDT presentation {mdt_ref} for patient {p_mr} ({p_name}) retaining attached consensus and {total_inv_count} investigations in archive. Reason: {reason}"
            )

        messages.success(request, f"MDT Presentation {mdt_ref} for patient {p_name} has been safely archived.")
        return redirect(f"/patients/search/?q={p_mr}")

    return render(request, 'mdt/clinical_confirm_delete.html', {
        'clinical': clinical,
        'patient': patient,
        'has_consensus': has_consensus,
        'total_inv_count': total_inv_count,
        'blood_count': blood_count,
        'imaging_count': imaging_count,
        'pathology_count': pathology_count,
        'molecular_count': molecular_count,
    })


# ==========================================
# Data Export Views (Admin / SubAdmin)
# ==========================================

@login_required
def export_hub_view(request):
    if not is_admin_only(request.user):
        messages.error(request, "Access restricted to Administrators.")
        return redirect('dashboard')

    patient_count = Patient.objects.filter(soft_deleted=False).count()
    clinical_count = ClinicalDetails.objects.filter(soft_deleted=False, patient__soft_deleted=False).count()
    consensus_count = MDTConsensus.objects.filter(
        clinical_details__soft_deleted=False,
        clinical_details__patient__soft_deleted=False,
    ).count()
    inv_count = (
        BloodInvestigation.objects.filter(clinical_details__soft_deleted=False).count() +
        ImagingInvestigation.objects.filter(clinical_details__soft_deleted=False).count() +
        PathologyInvestigation.objects.filter(clinical_details__soft_deleted=False).count() +
        MolecularInvestigation.objects.filter(clinical_details__soft_deleted=False).count()
    )
    audit_count = AuditLog.objects.count()

    context = {
        'patient_count': patient_count,
        'clinical_count': clinical_count,
        'consensus_count': consensus_count,
        'inv_count': inv_count,
        'audit_count': audit_count,
    }
    return render(request, 'mdt/export_hub.html', context)


def generate_patients_csv():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'MR No', 'Full Name', 'Sex', 'Date of Birth', 'Age (Paediatric Format)',
        'Primary Diagnosis', 'Primary Treatment Site', 'Laterality',
        'Primary Phone', 'Alternate Phone', 'Address', 'District', 'State',
        'PIN Code', 'Digipin', 'Clinical Notes', 'Registration Date'
    ])
    for p in Patient.objects.filter(soft_deleted=False).select_related('state', 'district').order_by('mr_no'):
        writer.writerow([
            p.mr_no,
            p.name,
            p.get_sex_display(),
            p.date_of_birth.strftime('%Y-%m-%d') if p.date_of_birth else '',
            p.format_age(),
            p.diagnosis or '',
            p.primary_treatment_site or '',
            p.laterality or '',
            p.phone or '',
            p.phone_alternate or '',
            p.address or '',
            p.district.district_name if p.district else '',
            p.state.state_name if p.state else '',
            p.pincode or '',
            p.digipin or '',
            p.notes or '',
            p.entered_on.strftime('%Y-%m-%d %H:%M') if p.entered_on else ''
        ])
    return output.getvalue()


def generate_mdt_csv():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Clinical ID', 'MDT ID', 'MR No', 'Patient Name', 'Planned MDT Date',
        'Date MDT Conducted', 'Episode Status', 'Consensus Status', 'Height (cm)',
        'Weight (kg)', 'BSA (m2)', 'BMI (kg/m2)', 'Stage / Risk', 'Diagnosis',
        'Previous Treatment History', 'Discussion Category', 'Reason for Presentation',
        'Presenting Complaints', 'Examination Findings', 'MDT Attendees',
        'Discussion Points', 'Consensus Decision', 'Follow-up Actions', 'Entered By'
    ])
    for c in ClinicalDetails.objects.filter(soft_deleted=False, patient__soft_deleted=False).select_related('patient', 'consensus').order_by('-clinical_id'):
        cons = getattr(c, 'consensus', None)
        writer.writerow([
            c.clinical_id,
            c.mdt_id or '',
            c.patient.mr_no,
            c.patient.name,
            c.date_mdt_planned.strftime('%Y-%m-%d') if c.date_mdt_planned else '',
            cons.date_mdt_conducted.strftime('%Y-%m-%d') if (cons and cons.date_mdt_conducted) else '',
            c.status,
            cons.status if cons else 'No Consensus',
            c.height or '',
            c.weight or '',
            f"{c.bsa:.2f}" if c.bsa else '',
            f"{c.bmi:.2f}" if c.bmi else '',
            c.stage or '',
            c.diagnosis or '',
            c.prev_tx_history or '',
            c.discussion_purpose_display or '',
            c.mdt_discussion_for or '',
            c.presenting_complaints or '',
            c.examination_findings or '',
            cons.attendees if cons else '',
            cons.mdt_discussion if cons else '',
            cons.consensus if cons else '',
            cons.followup_actions if cons else '',
            c.entered_by or ''
        ])
    return output.getvalue()


def generate_investigations_csv():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Investigation Type', 'Date', 'MR No', 'Patient Name', 'Clinical ID',
        'MDT ID', 'Modality / Specimen / Test Type', 'Site / Lab Ref No',
        'Details & Findings', 'Impression / Conclusion', 'Linked to MDT', 'Entered By', 'Entered Date'
    ])
    for b in BloodInvestigation.objects.select_related('clinical_details__patient', 'specimen_type').order_by('-test_date'):
        c = b.clinical_details
        writer.writerow([
            'Blood Investigation',
            b.test_date.strftime('%Y-%m-%d') if b.test_date else '',
            c.patient.mr_no,
            c.patient.name,
            c.clinical_id,
            c.mdt_id or '',
            b.specimen_type.name if b.specimen_type else '',
            '',
            b.details,
            b.impression or '',
            'Yes' if b.linked_to_mdt else 'No',
            b.entered_by or '',
            b.entered_on.strftime('%Y-%m-%d %H:%M') if b.entered_on else ''
        ])
    for img in ImagingInvestigation.objects.select_related('clinical_details__patient', 'imaging_type', 'site').order_by('-imaging_date'):
        c = img.clinical_details
        writer.writerow([
            'Imaging Investigation',
            img.imaging_date.strftime('%Y-%m-%d') if img.imaging_date else '',
            c.patient.mr_no,
            c.patient.name,
            c.clinical_id,
            c.mdt_id or '',
            img.imaging_type.name if img.imaging_type else '',
            img.site.name if img.site else '',
            img.details,
            img.impression or '',
            'Yes' if img.linked_to_mdt else 'No',
            img.entered_by or '',
            img.entered_on.strftime('%Y-%m-%d %H:%M') if img.entered_on else ''
        ])
    for p in PathologyInvestigation.objects.select_related('clinical_details__patient', 'specimen_type').order_by('-path_date'):
        c = p.clinical_details
        writer.writerow([
            'Pathology Investigation',
            p.path_date.strftime('%Y-%m-%d') if p.path_date else '',
            c.patient.mr_no,
            c.patient.name,
            c.clinical_id,
            c.mdt_id or '',
            p.specimen_type.name if p.specimen_type else '',
            f"{p.site_of_biopsy or ''} (Ref: {p.lab_reference_no or ''})".strip(),
            p.details,
            p.impression or '',
            'Yes' if p.linked_to_mdt else 'No',
            p.entered_by or '',
            p.entered_on.strftime('%Y-%m-%d %H:%M') if p.entered_on else ''
        ])
    for m in MolecularInvestigation.objects.select_related('clinical_details__patient', 'test_type').order_by('-test_date'):
        c = m.clinical_details
        writer.writerow([
            'Molecular Investigation',
            m.test_date.strftime('%Y-%m-%d') if m.test_date else '',
            c.patient.mr_no,
            c.patient.name,
            c.clinical_id,
            c.mdt_id or '',
            m.test_type.name if m.test_type else '',
            m.lab_reference_no or '',
            m.details,
            m.impression or '',
            'Yes' if m.linked_to_mdt else 'No',
            m.entered_by or '',
            m.entered_on.strftime('%Y-%m-%d %H:%M') if m.entered_on else ''
        ])
    return output.getvalue()


def generate_audit_csv():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Log ID', 'Timestamp', 'Username', 'Staff Full Name', 'Action', 'Table Affected', 'Record Ref', 'Notes'])
    for log in AuditLog.objects.all().order_by('-timestamp'):
        writer.writerow([
            log.log_id,
            log.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
            log.username,
            log.full_name or '',
            log.action,
            log.table_affected,
            log.record_ref,
            log.notes or ''
        ])
    return output.getvalue()


@login_required
def export_patients_csv_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied.")
    csv_data = generate_patients_csv()
    filename = f"pead_mdt_patients_{timezone.localdate().strftime('%Y%m%d')}.csv"
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    response.write(csv_data)
    write_audit_log(request.user, "EXPORT_DATA", "tblPatients", filename, "Exported patients register CSV")
    return response


@login_required
def export_mdt_csv_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied.")
    csv_data = generate_mdt_csv()
    filename = f"pead_mdt_presentations_{timezone.localdate().strftime('%Y%m%d')}.csv"
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    response.write(csv_data)
    write_audit_log(request.user, "EXPORT_DATA", "tblClinicalDetails", filename, "Exported MDT presentations CSV")
    return response


@login_required
def export_investigations_csv_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied.")
    csv_data = generate_investigations_csv()
    filename = f"pead_mdt_investigations_{timezone.localdate().strftime('%Y%m%d')}.csv"
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    response.write(csv_data)
    write_audit_log(request.user, "EXPORT_DATA", "tblInvestigations", filename, "Exported multi-modality investigations CSV")
    return response


@login_required
def export_audit_logs_csv_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied.")
    csv_data = generate_audit_csv()
    filename = f"pead_mdt_audit_log_{timezone.localdate().strftime('%Y%m%d')}.csv"
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')
    response.write(csv_data)
    write_audit_log(request.user, "EXPORT_DATA", "AuditLog", filename, "Exported security audit log CSV")
    return response


@login_required
def export_all_zip_view(request):
    if not is_admin_only(request.user):
        return HttpResponseForbidden("Access Denied.")
    zip_buffer = io.BytesIO()
    datestr = timezone.localdate().strftime('%Y%m%d')
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        zip_file.writestr(f"pead_mdt_patients_{datestr}.csv", '\ufeff' + generate_patients_csv())
        zip_file.writestr(f"pead_mdt_presentations_{datestr}.csv", '\ufeff' + generate_mdt_csv())
        zip_file.writestr(f"pead_mdt_investigations_{datestr}.csv", '\ufeff' + generate_investigations_csv())
        zip_file.writestr(f"pead_mdt_audit_log_{datestr}.csv", '\ufeff' + generate_audit_csv())

    filename = f"pead_mdt_complete_export_{datestr}.zip"
    response = HttpResponse(zip_buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    write_audit_log(request.user, "EXPORT_DATA", "ALL_TABLES", filename, "Exported complete database ZIP archive")
    return response


# ==========================================
# Scheduler-Style Centralized Dropdown & Lookup Tables Manager (Admin Only)
# ==========================================

@login_required
def lookup_manager_view(request, category='purpose'):
    """
    Centralized Reference Table & Dropdown Manager replicating Patient Scheduler database design.
    Allows Admins to manage and reorder Discussion Purposes, Sites, Modalities, Specimens, etc.
    """
    if not is_admin_only(request.user):
        messages.error(request, "Access denied: Dropdown management requires Administrator privileges.")
        return redirect('dashboard')

    if category not in LOOKUP_CONFIG:
        category = 'purpose'

    cfg = get_lookup_config(category)
    model = cfg['model']
    pk_field = cfg['pk']
    name_field = cfg['name_field']

    items = model.objects.all().order_by('display_order', name_field)
    processed_items = []
    for it in items:
        processed_items.append({
            'pk': getattr(it, pk_field),
            'name': getattr(it, name_field),
            'display_order': getattr(it, 'display_order', 0),
            'is_active': getattr(it, 'is_active', True),
        })

    context = {
        'category': category,
        'cfg': cfg,
        'items': processed_items,
        'lookup_categories': LOOKUP_CONFIG,
    }
    return render(request, 'mdt/lookup_manager.html', context)


@login_required
def lookup_add_view(request, category):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied: Administrators only.")
        return redirect('dashboard')

    if request.method == 'POST':
        cfg = get_lookup_config(category)
        model = cfg['model']
        name_field = cfg['name_field']

        name_val = request.POST.get('name_value', '').strip()
        display_order = request.POST.get('display_order', '').strip()
        is_active = bool(request.POST.get('is_active'))

        if not name_val:
            messages.error(request, "Option name cannot be empty.")
            return redirect('lookup_manager_category', category=category)

        try:
            order_num = int(display_order) if display_order else model.objects.count() + 1
        except ValueError:
            order_num = model.objects.count() + 1

        obj, created = model.objects.get_or_create(
            **{name_field: name_val},
            defaults={'display_order': order_num, 'is_active': is_active}
        )
        if not created and not obj.is_active and is_active:
            obj.is_active = True
            obj.save()

        write_audit_log(
            request.user, "ADD_LOOKUP", cfg['table_name'], name_val,
            f"Added {cfg['title']} option '{name_val}'."
        )
        messages.success(request, f"Option '{name_val}' saved to {cfg['title']}.")

    return redirect('lookup_manager_category', category=category)


@login_required
def lookup_edit_view(request, category, item_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied: Administrators only.")
        return redirect('dashboard')

    cfg = get_lookup_config(category)
    model = cfg['model']
    pk_field = cfg['pk']
    name_field = cfg['name_field']

    item = get_object_or_404(model, **{pk_field: item_id})

    if request.method == 'POST':
        new_name = (request.POST.get('option_name') or request.POST.get('name') or '').strip()
        order_str = request.POST.get('display_order', '').strip()
        is_active = (request.POST.get('is_active') == 'on')

        if not new_name:
            messages.error(request, "Option name cannot be empty.")
            return redirect('lookup_manager_category', category=category)

        setattr(item, name_field, new_name)
        if hasattr(item, 'display_order') and order_str:
            try:
                item.display_order = int(order_str)
            except ValueError:
                pass
        if hasattr(item, 'is_active'):
            item.is_active = is_active

        item.save()

        write_audit_log(
            request.user, "EDIT_LOOKUP", cfg['table_name'], str(new_name),
            f"Edited option #{item_id} in {cfg['title']} to '{new_name}'."
        )
        messages.success(request, f"Option '{new_name}' updated successfully.")

    return redirect('lookup_manager_category', category=category)


@login_required
def lookup_toggle_view(request, category, item_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied: Administrators only.")
        return redirect('dashboard')

    if request.method == 'POST':
        cfg = get_lookup_config(category)
        model = cfg['model']
        pk_field = cfg['pk']
        name_field = cfg['name_field']

        item = get_object_or_404(model, **{pk_field: item_id})
        item.is_active = not item.is_active
        item.save()

        status_str = "Activated" if item.is_active else "Deactivated"
        write_audit_log(
            request.user, "TOGGLE_LOOKUP", cfg['table_name'], str(getattr(item, name_field)),
            f"{status_str} in {cfg['title']}."
        )
        messages.success(request, f"Option '{getattr(item, name_field)}' {status_str.lower()}.")

    return redirect('lookup_manager_category', category=category)


@login_required
def lookup_delete_view(request, category, item_id):
    if not is_admin_only(request.user):
        messages.error(request, "Access denied: Only full Administrators can delete lookup options.")
        return redirect('lookup_manager_category', category=category)

    if request.method == 'POST':
        cfg = get_lookup_config(category)
        model = cfg['model']
        pk_field = cfg['pk']
        name_field = cfg['name_field']

        item = get_object_or_404(model, **{pk_field: item_id})
        name_val = getattr(item, name_field)
        try:
            item.delete()
            write_audit_log(
                request.user, "DELETE_LOOKUP", cfg['table_name'], str(name_val),
                f"Permanently deleted option '{name_val}' from {cfg['title']}."
            )
            messages.success(request, f"Option '{name_val}' permanently deleted.")
        except Exception:
            messages.error(request, f"Cannot delete '{name_val}': option is linked to existing records. Deactivate it instead.")

    return redirect('lookup_manager_category', category=category)


@login_required
def lookup_reorder_view(request, category):
    if not is_admin_only(request.user):
        return JsonResponse({'error': 'Access denied: Administrators only'}, status=403)

    if request.method == 'POST':
        cfg = get_lookup_config(category)
        model = cfg['model']
        pk_field = cfg['pk']

        order_ids = []
        try:
            if request.body:
                data = json.loads(request.body)
                order_ids = data.get('order', [])
        except Exception:
            pass

        if not order_ids:
            order_ids = request.POST.getlist('order') or request.POST.getlist('order[]')

        if not order_ids:
            return JsonResponse({'error': 'No order sequence provided'}, status=400)

        with transaction.atomic():
            for idx, pid in enumerate(order_ids, start=1):
                try:
                    model.objects.filter(**{pk_field: int(pid)}).update(display_order=idx)
                except (ValueError, TypeError):
                    continue

        write_audit_log(
            request.user, "REORDER_LOOKUP", cfg['table_name'], f"{len(order_ids)} items",
            f"Admin reordered {cfg['title']} options via drag-and-drop."
        )
        return JsonResponse({'status': 'ok', 'message': f"{cfg['title']} display order saved."})

    return JsonResponse({'error': 'POST method required'}, status=405)


# ==========================================
# Gynae-Style Multi-Modality Investigation Pages
# ==========================================

@login_required
def investigations_hub_view(request, clinical_id):
    """
    Dedicated Multi-Modality Diagnostic Workup Hub (replicates Gynae database design).
    Tabs for Blood, Imaging, Pathology, and Molecular investigations with clean Access workstation style.
    """
    if not can_view_clinical(request.user):
        return HttpResponseForbidden("Access Denied: Clinical staff authorization required.")

    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient'),
        clinical_id=clinical_id, soft_deleted=False, patient__soft_deleted=False
    )
    patient = clinical.patient
    active_tab = request.GET.get('tab', 'blood')
    if active_tab not in ['blood', 'imaging', 'pathology', 'molecular', 'uploaded']:
        active_tab = 'blood'

    lock_status = clinical.get_lock_status(request.user)
    can_edit_inv = can_edit_investigations(request.user) and lock_status['can_edit']
    can_edit_reports = can_edit_uploaded_reports(request.user) and not clinical.is_finalized
    uploaded_reports_qs = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')
    if active_tab == 'uploaded':
        for rep in uploaded_reports_qs[:15]:
            if rep.ocr_status in ('pending', 'ready') and isinstance(rep.parsed_payload, dict) and rep.parsed_payload.get('ai_cdis', {}).get('document_id'):
                sync_patient_report_status(rep, user=request.user)

    context = {
        'clinical': clinical,
        'patient': patient,
        'active_tab': active_tab,
        'blood_tests': clinical.blood_tests.select_related('source_report').all(),
        'imaging_tests': clinical.imaging_tests.select_related('source_report').all(),
        'pathology_tests': clinical.pathology_tests.select_related('source_report').all(),
        'molecular_tests': clinical.molecular_tests.select_related('source_report').all(),
        'uploaded_reports': uploaded_reports_qs,
        'uploaded_report_sections': group_patient_reports_by_type(uploaded_reports_qs),
        'report_types': _get_active_report_types(),
        'is_approved': clinical.status == 'Approved',
        'lock_status': lock_status,
        'can_edit': can_edit_inv,
        'can_edit_reports': can_edit_reports,
        'can_confirm_ai': can_edit_clinical(request.user),
    }
    return render(request, 'mdt/investigations/investigations_hub.html', context)


def _handle_investigation_form(
    request, clinical_id, inv_id, *,
    model_cls, form_cls, date_field, tab_name, table_name,
    audit_prefix, label, template_name
):
    """Shared handler for blood, imaging, pathology, and molecular investigation forms."""
    if not can_edit_investigations(request.user):
        messages.error(request, "Permission denied: your role cannot create or edit investigations.")
        return redirect('investigations_hub', clinical_id=clinical_id)

    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient'),
        clinical_id=clinical_id, soft_deleted=False, patient__soft_deleted=False
    )
    patient = clinical.patient
    lock_status = clinical.get_lock_status(request.user)
    if not lock_status['can_edit']:
        msg = (
            "Cannot modify investigations for an Approved clinical record."
            if clinical.is_finalized
            else f"Case locked after {lock_status['lock_time_str']} on MDT day. Reschedule the MDT to edit investigations."
        )
        messages.error(request, msg)
        return redirect(f"{reverse('investigations_hub', kwargs={'clinical_id': clinical_id})}?tab={tab_name}")

    instance = get_object_or_404(model_cls, id=inv_id, clinical_details=clinical) if inv_id else None

    if request.method == 'POST':
        form = form_cls(request.POST, request.FILES, instance=instance)
        if form.is_valid():
            inv = form.save(commit=False)
            inv.clinical_details = clinical
            inv.entered_by = request.user.username
            confirm_requested = request.POST.get('ai_confirm_now', '').strip() == '1'
            if confirm_requested and not can_edit_clinical(request.user):
                messages.error(request, "Only Residents or Consultants can confirm AI-generated clinical reports.")
                return redirect(f"{reverse('investigations_hub', kwargs={'clinical_id': clinical_id})}?tab={tab_name}")
            apply_provenance_from_post(inv=inv, request=request)
            inv.save()
            verb = "updated" if instance else "recorded"
            suffix = " [Human Confirmed]" if inv.is_human_confirmed else (" [AI Draft]" if inv.data_source == 'ai' else "")
            write_audit_log(
                request.user,
                f"{'EDIT' if instance else 'ADD'}_{audit_prefix}",
                table_name,
                patient.mr_no,
                f"Inv ID: {inv.id}{suffix}"
            )
            notify_aicdis_after_save(investigation=inv, patient=patient, modality=tab_name, user=request.user)
            messages.success(request, f"{label} investigation {verb} successfully.")
            return redirect(f"{reverse('investigations_hub', kwargs={'clinical_id': clinical_id})}?tab={tab_name}")
        for field, err_list in form.errors.items():
            for err in err_list:
                messages.error(request, f"{field}: {err}")
    else:
        form = form_cls(
            instance=instance,
            initial={date_field: timezone.localdate()} if not instance else {}
        )

    patient_reports = patient.uploaded_reports.filter(soft_deleted=False).select_related('report_type')
    initial_report_id = request.GET.get('report_id', '').strip()
    source_file_url = ''
    source_is_pdf = False
    if instance and instance.source_report and instance.source_report.file:
        source_file_url = instance.source_report.file.url
        source_is_pdf = instance.source_report.is_pdf
    elif instance and instance.attachment:
        source_file_url = instance.attachment.url
        source_is_pdf = instance.attachment.name.lower().endswith('.pdf')

    return render(request, template_name, {
        'form': form,
        'clinical': clinical,
        'patient': patient,
        'instance': instance,
        'is_edit': bool(instance),
        'modality': tab_name,
        'date_field_name': date_field,
        'patient_reports': patient_reports,
        'initial_report_id': initial_report_id,
        'source_file_url': source_file_url,
        'source_is_pdf': source_is_pdf,
        'can_confirm_ai': can_edit_clinical(request.user),
    })


@login_required
def ai_cdis_populate_view(request, clinical_id, modality):
    """JSON endpoint returning split-screen AI proposal & source report metadata for an investigation form."""
    if modality not in {'blood', 'imaging', 'pathology', 'molecular'}:
        return JsonResponse({'ok': False, 'error': 'Invalid investigation modality.'}, status=400)
    if not can_edit_investigations(request.user):
        return JsonResponse({'ok': False, 'error': 'Permission denied.'}, status=403)

    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient'),
        clinical_id=clinical_id, soft_deleted=False, patient__soft_deleted=False,
    )
    rep = None
    rep_id = request.GET.get('report_id', '').strip()
    if rep_id.isdigit():
        rep = get_object_or_404(
            PatientReport.objects.select_related('patient', 'report_type'),
            id=int(rep_id), patient=clinical.patient, soft_deleted=False,
        )

    proposal = build_investigation_proposal(
        patient=clinical.patient,
        modality=modality,
        user=request.user,
        report=rep,
    )
    return JsonResponse(proposal)


@login_required
@require_POST
def ai_cdis_upload_and_populate_view(request, clinical_id, modality):
    """Upload a new report directly from an investigation form, register with AI-CDIS, and return split-screen data."""
    if modality not in {'blood', 'imaging', 'pathology', 'molecular'}:
        return JsonResponse({'ok': False, 'error': 'Invalid investigation modality.'}, status=400)
    if not can_edit_investigations(request.user):
        return JsonResponse({'ok': False, 'error': 'Permission denied.'}, status=403)

    clinical = get_object_or_404(
        ClinicalDetails.objects.select_related('patient'),
        clinical_id=clinical_id, soft_deleted=False, patient__soft_deleted=False,
    )
    uploaded = request.FILES.get('report_file')
    if not uploaded:
        return JsonResponse({'ok': False, 'error': 'Please choose a PDF, JPG, or PNG report file first.'}, status=400)

    try:
        processed_file, mime_type, final_size = validate_and_process_report_upload(uploaded)
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': '; '.join(exc.messages)}, status=400)

    modality_rt_hints = {
        'blood': ['blood', 'lab', 'haem'],
        'imaging': ['imag', 'radiol', 'scan', 'ct', 'mri'],
        'pathology': ['path', 'histo', 'biopsy'],
        'molecular': ['molec', 'genet', 'ihc'],
    }
    hints = modality_rt_hints.get(modality, [])
    active_rts = _get_active_report_types()
    rt_obj = None
    for rt in active_rts:
        if any(h in rt.name.lower() for h in hints):
            rt_obj = rt
            break
    rt_obj = rt_obj or active_rts.first() or ReportType.objects.order_by('display_order', 'id').first()
    if not rt_obj:
        return JsonResponse({'ok': False, 'error': 'No active Report Type configured.'}, status=400)

    title = os.path.splitext(os.path.basename(uploaded.name))[0][:200]
    rep = PatientReport.objects.create(
        patient=clinical.patient,
        clinical_details=clinical,
        report_type=rt_obj,
        title=title,
        file=processed_file,
        original_filename=os.path.basename(uploaded.name)[:255],
        file_size_bytes=final_size,
        mime_type=mime_type,
        uploaded_by=request.user.username,
    )
    write_audit_log(
        request.user,
        "UPLOAD_PATIENT_REPORT",
        "tblPatientReport",
        clinical.patient.mr_no,
        f"Uploaded '{rep.title}' [{rt_obj.name}] from {modality} form"
    )
    register_patient_report_with_aicdis(rep, request.user, auto_classify=False)
    proposal = build_investigation_proposal(
        patient=clinical.patient,
        modality=modality,
        user=request.user,
        report=rep,
    )
    proposal.setdefault('report_id', rep.id)
    proposal.setdefault('report_title', rep.title)
    proposal.setdefault('report_url', rep.file.url if rep.file else '')
    proposal.setdefault('report_is_pdf', rep.is_pdf)
    proposal.setdefault('report_is_image', rep.is_image)
    return JsonResponse(proposal)


@login_required
@require_POST
def confirm_investigation_view(request, inv_type, inv_id):
    """Human-in-the-Loop explicit confirmation promoting an (AI) / (IH) investigation to (HC)."""
    if not can_edit_clinical(request.user):
        messages.error(request, "Permission denied: only Residents or Consultants can confirm AI reports.")
        return redirect('dashboard')

    model_map = {
        'blood': (BloodInvestigation, 'blood'),
        'imaging': (ImagingInvestigation, 'imaging'),
        'pathology': (PathologyInvestigation, 'pathology'),
        'molecular': (MolecularInvestigation, 'molecular'),
    }
    if inv_type not in model_map:
        raise Http404("Invalid investigation category.")
    model_cls, tab_name = model_map[inv_type]
    inv = get_object_or_404(model_cls.objects.select_related('clinical_details__patient'), id=inv_id)
    clinical = inv.clinical_details
    lock_status = clinical.get_lock_status(request.user)
    if not lock_status['can_edit']:
        messages.error(request, "Case is locked or finalized and cannot be modified.")
        return redirect(f"{reverse('investigations_hub', kwargs={'clinical_id': clinical.clinical_id})}?tab={tab_name}")

    inv.is_human_confirmed = True
    inv.confirmed_by = get_clinician_display_name(request.user)
    inv.confirmed_on = timezone.now()
    inv.save(update_fields=['is_human_confirmed', 'confirmed_by', 'confirmed_on'])
    write_audit_log(
        request.user,
        f"CONFIRM_AI_{inv_type.upper()}",
        f"tbl{inv_type.title()}Investigation",
        clinical.patient.mr_no,
        f"Human Confirmed Inv ID: {inv.id} by {inv.confirmed_by}"
    )
    notify_aicdis_after_save(investigation=inv, patient=clinical.patient, modality=tab_name, user=request.user)
    messages.success(request, f"{inv_type.title()} investigation marked as Human Confirmed (HC).")
    fallback = f"{reverse('investigations_hub', kwargs={'clinical_id': clinical.clinical_id})}?tab={tab_name}"
    return redirect(_safe_redirect_url(request, request.POST.get('next_url') or request.META.get('HTTP_REFERER'), fallback=fallback))


@login_required
def blood_form_view(request, clinical_id, inv_id=None):
    return _handle_investigation_form(
        request, clinical_id, inv_id,
        model_cls=BloodInvestigation, form_cls=BloodInvestigationForm,
        date_field='test_date', tab_name='blood', table_name='tblBloodInvestigation',
        audit_prefix='BLOOD', label='Blood', template_name='mdt/investigations/blood_form.html',
    )


@login_required
def imaging_form_view(request, clinical_id, inv_id=None):
    return _handle_investigation_form(
        request, clinical_id, inv_id,
        model_cls=ImagingInvestigation, form_cls=ImagingInvestigationForm,
        date_field='imaging_date', tab_name='imaging', table_name='tblImagingInvestigation',
        audit_prefix='IMAGING', label='Imaging', template_name='mdt/investigations/imaging_form.html',
    )


@login_required
def pathology_form_view(request, clinical_id, inv_id=None):
    return _handle_investigation_form(
        request, clinical_id, inv_id,
        model_cls=PathologyInvestigation, form_cls=PathologyInvestigationForm,
        date_field='path_date', tab_name='pathology', table_name='tblPathologyInvestigation',
        audit_prefix='PATHOLOGY', label='Pathology', template_name='mdt/investigations/pathology_form.html',
    )


@login_required
def molecular_form_view(request, clinical_id, inv_id=None):
    return _handle_investigation_form(
        request, clinical_id, inv_id,
        model_cls=MolecularInvestigation, form_cls=MolecularInvestigationForm,
        date_field='test_date', tab_name='molecular', table_name='tblMolecularInvestigation',
        audit_prefix='MOLECULAR', label='Molecular', template_name='mdt/investigations/molecular_form.html',
    )


# ==========================================
# 11. Database Backup & Restore Console
# ==========================================

@login_required
def backup_manager_view(request):
    """
    Console for one-click automated backups, designated directory configuration,
    and database restoration from local or uploaded backup archives.
    Restricted strictly to full Administrators.
    """
    if not is_admin_only(request.user):
        messages.error(request, "Only administrators can access Database Backup & Restore.")
        return redirect('dashboard')

    from .backup_service import (
        create_backup, list_backups, restore_backup, merge_backup_into_database, get_directory_stats
    )

    setting = BackupSetting.get_settings()
    active_dir = setting.get_active_directory()
    secondary_dir = setting.get_secondary_directory()

    def _resolve_folder_for_action():
        folder_key = request.POST.get('folder', 'primary').strip().lower()
        if folder_key == 'secondary' and secondary_dir:
            return secondary_dir
        return active_dir

    if request.method == 'POST':
        action = request.POST.get('action') or 'save_draft'

        if action == 'save_settings':
            new_dir = request.POST.get('backup_directory', '').strip()
            new_sec_dir = request.POST.get('secondary_backup_directory', '').strip()
            include_media = bool(request.POST.get('include_media') == '1')
            auto_backup = bool(request.POST.get('auto_backup_on_mdt_finalization') == '1')
            freq = request.POST.get('schedule_frequency', 'manual').strip().lower()
            valid_freqs = {c[0] for c in BackupSetting.SCHEDULE_FREQUENCY_CHOICES}
            if freq not in valid_freqs:
                freq = 'manual'

            raw_time = request.POST.get('schedule_time', '').strip()
            parsed_time = setting.schedule_time
            if raw_time:
                for fmt in ('%H:%M', '%H:%M:%S'):
                    try:
                        parsed_time = datetime.strptime(raw_time, fmt).time()
                        break
                    except ValueError:
                        continue

            raw_weekday = request.POST.get('schedule_weekday', '').strip()
            try:
                parsed_weekday = int(raw_weekday) if raw_weekday != '' else setting.schedule_weekday
                if not 0 <= parsed_weekday <= 6:
                    parsed_weekday = 6
            except ValueError:
                parsed_weekday = setting.schedule_weekday

            if new_dir:
                try:
                    resolved_dir = str(Path(new_dir).resolve())
                    os.makedirs(resolved_dir, exist_ok=True)
                    setting.backup_directory = resolved_dir
                except Exception as e:
                    messages.error(request, f"Unable to use primary folder '{new_dir}': {e}")
                    return redirect('backup_manager')
            else:
                setting.backup_directory = str(settings.BASE_DIR / 'backups')

            if new_sec_dir:
                try:
                    resolved_sec = str(Path(new_sec_dir).resolve())
                    if os.path.normcase(resolved_sec) == os.path.normcase(str(Path(setting.backup_directory).resolve())):
                        messages.warning(request, "Secondary backup folder matches the primary folder; leaving secondary blank.")
                        setting.secondary_backup_directory = ''
                    else:
                        os.makedirs(resolved_sec, exist_ok=True)
                        setting.secondary_backup_directory = resolved_sec
                except Exception as e:
                    messages.error(request, f"Unable to use secondary folder '{new_sec_dir}': {e}")
                    return redirect('backup_manager')
            else:
                setting.secondary_backup_directory = ''

            setting.include_media = include_media
            setting.auto_backup_on_mdt_finalization = auto_backup
            setting.schedule_frequency = freq
            setting.schedule_time = parsed_time
            setting.schedule_weekday = parsed_weekday
            setting.last_modified_by = request.user.username
            setting.save()

            write_audit_log(
                request.user,
                "BACKUP_CONFIG",
                "tblBackupSetting",
                "1",
                f"Primary: {setting.get_active_directory()} | Secondary: {setting.get_secondary_directory() or 'None'} | Schedule: {freq} at {parsed_time.strftime('%H:%M')}"
            )
            sched_note = (
                f"Scheduled {setting.get_schedule_frequency_display()}"
                + (f" ({setting.get_schedule_weekday_display()})" if freq == 'weekly' else "")
                + f" at {parsed_time.strftime('%H:%M')}."
                if freq != 'manual'
                else "Manual backup schedule."
            )
            sec_msg = f" Secondary folder: '{setting.get_secondary_directory()}'." if setting.get_secondary_directory() else ""
            messages.success(
                request,
                f"Backup configuration updated. Primary folder: '{setting.get_active_directory()}'.{sec_msg} {sched_note}"
            )
            return redirect('backup_manager')

        elif action == 'create_backup':
            try:
                res = create_backup(user=request.user)
                dest_msg = f"saved to primary folder"
                if res.get('secondary_filepath'):
                    dest_msg = f"saved to BOTH configured folders ({res['filepath']} and {res['secondary_filepath']})"
                messages.success(
                    request,
                    f"Backup generated! File: '{res['filename']}' ({res['size_mb']} MB) {dest_msg}."
                )
                if res.get('secondary_error'):
                    messages.warning(
                        request,
                        f"Primary backup succeeded, but copying to Secondary Folder failed: {res['secondary_error']}"
                    )
            except Exception as e:
                messages.error(request, f"Backup generation failed: {e}")
            return redirect('backup_manager')

        # Smart Merge & Update from Local Backup in Designated Folder
        elif action == 'merge_local':
            filename = request.POST.get('filename', '').strip()
            clean_filename = os.path.basename(filename)
            backup_path = os.path.join(_resolve_folder_for_action(), clean_filename)

            try:
                res = merge_backup_into_database(backup_path, user=request.user)
                messages.success(
                    request,
                    f"Smart Merge Complete from '{clean_filename}'! "
                    f"Users: +{res['users_added']} new / {res['users_updated']} updated; "
                    f"Patients: +{res['patients_added']} new / {res['patients_updated']} enriched ({res['patients_unchanged']} unchanged — zero duplicates); "
                    f"Clinical episodes: +{res['clinical_added']} ({res['clinical_updated']} updated); "
                    f"MDT consensus: +{res['consensus_added']} ({res['consensus_updated']} updated); "
                    f"Investigations: +{res['investigations_added']}. "
                    f"Safety snapshot: '{res['safety_snapshot']}'."
                )
            except Exception as e:
                messages.error(request, f"Smart merge failed: {e}")
            return redirect('backup_manager')

        # Smart Merge & Update from Uploaded Backup File (.zip)
        elif action == 'merge_upload':
            uploaded_file = request.FILES.get('backup_file')
            if not uploaded_file or not uploaded_file.name.lower().endswith('.zip'):
                messages.error(request, "Please select a valid .zip backup archive to upload and merge.")
                return redirect('backup_manager')

            try:
                os.makedirs(active_dir, exist_ok=True)
                target_filename = f"Uploaded_{timezone.localtime().strftime('%d_%m_%y_%M_%H')}_{os.path.basename(uploaded_file.name)}"
                target_path = os.path.join(active_dir, target_filename)
                with open(target_path, 'wb+') as destination:
                    for chunk in uploaded_file.chunks():
                        destination.write(chunk)

                res = merge_backup_into_database(target_path, user=request.user)
                messages.success(
                    request,
                    f"Smart Merge Complete from '{uploaded_file.name}'! "
                    f"Users: +{res['users_added']} new / {res['users_updated']} updated; "
                    f"Patients: +{res['patients_added']} new / {res['patients_updated']} enriched ({res['patients_unchanged']} unchanged — zero duplicates); "
                    f"Clinical episodes: +{res['clinical_added']} ({res['clinical_updated']} updated); "
                    f"MDT consensus: +{res['consensus_added']} ({res['consensus_updated']} updated); "
                    f"Investigations: +{res['investigations_added']}. "
                    f"Safety snapshot: '{res['safety_snapshot']}'."
                )
            except Exception as e:
                messages.error(request, f"Smart merge failed: {e}")
            return redirect('backup_manager')

        # Full Database Overwrite (For Disaster Recovery)
        elif action == 'restore_local':
            filename = request.POST.get('filename', '').strip()
            clean_filename = os.path.basename(filename)
            backup_path = os.path.join(_resolve_folder_for_action(), clean_filename)

            confirm_text = request.POST.get('confirm_restore', '').strip().upper()
            if confirm_text != 'OVERWRITE':
                messages.error(request, "Full replacement cancelled: you must type 'OVERWRITE' exactly to confirm complete database replacement.")
                return redirect('backup_manager')

            try:
                res = restore_backup(backup_path, user=request.user)
                messages.success(
                    request,
                    f"Database fully replaced and restored from '{clean_filename}'! "
                    f"Recovered {res['restored_patients_count']} patients. "
                    f"A pre-restore safety snapshot was saved: '{res['safety_snapshot']}'."
                )
            except Exception as e:
                messages.error(request, f"Full database replacement failed: {e}")
            return redirect('backup_manager')

        # Full Database Overwrite for Uploaded File
        elif action == 'restore_upload':
            uploaded_file = request.FILES.get('backup_file')
            confirm_text = request.POST.get('confirm_restore_upload', '').strip().upper()
            if confirm_text != 'OVERWRITE':
                messages.error(request, "Full replacement cancelled: you must type 'OVERWRITE' exactly to confirm complete database replacement.")
                return redirect('backup_manager')

            if not uploaded_file or not uploaded_file.name.lower().endswith('.zip'):
                messages.error(request, "Please select a valid .zip backup archive to upload.")
                return redirect('backup_manager')

            try:
                os.makedirs(active_dir, exist_ok=True)
                target_filename = f"Uploaded_{timezone.localtime().strftime('%d_%m_%y_%M_%H')}_{os.path.basename(uploaded_file.name)}"
                target_path = os.path.join(active_dir, target_filename)
                with open(target_path, 'wb+') as destination:
                    for chunk in uploaded_file.chunks():
                        destination.write(chunk)

                res = restore_backup(target_path, user=request.user)
                messages.success(
                    request,
                    f"Database fully replaced and restored from '{uploaded_file.name}'! "
                    f"Recovered {res['restored_patients_count']} patients. "
                    f"A safety snapshot was preserved: '{res['safety_snapshot']}'."
                )
            except Exception as e:
                messages.error(request, f"Upload and full replacement failed: {e}")
            return redirect('backup_manager')

        elif action == 'delete_backup':
            filename = request.POST.get('filename', '').strip()
            clean_filename = os.path.basename(filename)
            target_path = os.path.join(_resolve_folder_for_action(), clean_filename)
            if os.path.exists(target_path):
                try:
                    os.remove(target_path)
                    messages.success(request, f"Backup file '{clean_filename}' deleted.")
                except Exception as e:
                    messages.error(request, f"Failed to delete backup file: {e}")
            else:
                messages.error(request, f"File '{clean_filename}' not found.")
            return redirect('backup_manager')

    backups = list_backups(active_dir)
    dir_stats = get_directory_stats(active_dir)
    secondary_backups = list_backups(secondary_dir) if secondary_dir else []
    secondary_dir_stats = get_directory_stats(secondary_dir) if secondary_dir else None
    total_backups = len(backups)
    total_backup_size_bytes = sum(b['size_bytes'] for b in backups)
    total_backup_size_mb = round(total_backup_size_bytes / (1024 * 1024), 2)

    return render(request, 'mdt/backup_manager.html', {
        'setting': setting,
        'active_dir': active_dir,
        'secondary_dir': secondary_dir,
        'backups': backups,
        'secondary_backups': secondary_backups,
        'dir_stats': dir_stats,
        'secondary_dir_stats': secondary_dir_stats,
        'total_backups': total_backups,
        'total_backup_size_mb': total_backup_size_mb,
        'schedule_frequency_choices': BackupSetting.SCHEDULE_FREQUENCY_CHOICES,
        'weekday_choices': BackupSetting.WEEKDAY_CHOICES,
        'schedule_time_str': setting.schedule_time.strftime('%H:%M') if hasattr(setting.schedule_time, 'strftime') else str(setting.schedule_time)[:5],
    })


@login_required
def backup_download_view(request, filename):
    """Securely downloads a backup zip file from the configured primary or secondary backup folder."""
    if not is_admin_only(request.user):
        messages.error(request, "Permission denied.")
        return redirect('dashboard')

    clean_filename = os.path.basename(filename)
    setting = BackupSetting.get_settings()
    folder = request.GET.get('folder', 'primary').strip().lower()
    if folder == 'secondary' and setting.get_secondary_directory():
        base_dir = setting.get_secondary_directory()
    else:
        base_dir = setting.get_active_directory()
    file_path = os.path.join(base_dir, clean_filename)

    if not os.path.exists(file_path):
        raise Http404("Backup file not found.")

    return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=clean_filename, content_type='application/zip')


@login_required
def api_browse_backup_dirs(request):
    """
    Admin-only JSON directory browser for selecting or creating a designated backup folder
    on the server host or mounted network shares.
    """
    if not is_admin_only(request.user):
        return JsonResponse({'error': 'Administrator privileges required.'}, status=403)

    import string

    if request.method == 'POST':
        parent_raw = (request.POST.get('parent_path') or '').strip()
        new_name = (request.POST.get('folder_name') or '').strip()
        if not new_name or any(sep in new_name for sep in ('/', '\\', ':', '..')) or new_name in ('.', '..'):
            return JsonResponse({'error': 'Enter a valid single folder name without slashes or "..".'}, status=400)
        try:
            parent_dir = Path(parent_raw).resolve()
            if not parent_dir.is_dir():
                return JsonResponse({'error': 'Parent folder does not exist.'}, status=400)
            target_dir = (parent_dir / new_name).resolve()
            if target_dir.parent != parent_dir:
                return JsonResponse({'error': 'Invalid target folder path.'}, status=400)
            os.makedirs(target_dir, exist_ok=True)
            return JsonResponse({'status': 'ok', 'created_path': str(target_dir)})
        except OSError as exc:
            return JsonResponse({'error': f'Unable to create folder: {exc}'}, status=400)

    setting = BackupSetting.get_settings()
    default_dir = Path(settings.BASE_DIR / 'backups').resolve()
    raw_path = (request.GET.get('path') or '').strip()
    if not raw_path:
        raw_path = setting.get_active_directory()

    try:
        target = Path(raw_path).resolve()
        while not target.exists() and target.parent != target:
            target = target.parent
        if not target.exists() or not target.is_dir():
            target = default_dir if default_dir.is_dir() else Path(settings.BASE_DIR).resolve()
    except (OSError, ValueError):
        target = default_dir if default_dir.is_dir() else Path(settings.BASE_DIR).resolve()

    drives = []
    if os.name == 'nt':
        for letter in string.ascii_uppercase:
            drive_root = f"{letter}:\\"
            if os.path.isdir(drive_root):
                drives.append(drive_root)
    else:
        drives.append('/')

    folders = []
    error_msg = None
    skip_names = {'$recycle.bin', 'system volume information'}
    try:
        entries = [
            e for e in os.scandir(target)
            if e.is_dir() and not e.name.startswith('.') and e.name.lower() not in skip_names
        ]
        entries.sort(key=lambda e: e.name.lower())
        for e in entries[:300]:
            folders.append({'name': e.name, 'path': e.path})
    except PermissionError:
        error_msg = f"Permission denied reading '{target}'."
    except OSError as exc:
        error_msg = f"Unable to read '{target}': {exc}"

    parent_path = str(target.parent) if target.parent != target else None
    shortcuts = [
        {'label': 'Default Backups', 'path': str(default_dir)},
        {'label': 'User Home', 'path': str(Path.home())},
    ]

    return JsonResponse({
        'current_path': str(target),
        'parent_path': parent_path,
        'drives': drives,
        'shortcuts': shortcuts,
        'folders': folders,
        'error': error_msg,
    })


@xframe_options_sameorigin
@login_required
def protected_media_view(request, file_path):
    """Authenticated inline/download view for uploaded clinical reports and patient scans."""
    norm_rel = file_path.replace('\\', '/').lstrip('/')
    is_patient_report = norm_rel.startswith('patient_reports/')
    if not (can_view_clinical(request.user) or (is_patient_report and can_register_patient(request.user))):
        return HttpResponseForbidden("Access Denied: Clinical authorization required to view reports.")

    media_root = Path(settings.MEDIA_ROOT).resolve()
    try:
        target = (media_root / file_path).resolve()
    except (OSError, ValueError):
        raise Http404("Invalid file path.")

    if not target.is_relative_to(media_root) or not target.is_file():
        raise Http404("Requested report file was not found.")

    ext = target.suffix.lower()
    explicit_types = {
        '.pdf': 'application/pdf',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.webp': 'image/webp',
    }
    content_type = explicit_types.get(ext)
    response = FileResponse(open(target, 'rb'), as_attachment=False, filename=target.name, content_type=content_type)
    response['Content-Disposition'] = f'inline; filename="{target.name}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def _parse_optional_pos_int(raw_val):
    s = (raw_val or '').strip()
    if s.isdigit() and int(s) > 0:
        return int(s)
    return None


def _update_field_validation_from_post(cfg, prefix, post_data):
    """Parses validation form inputs for a single field prefix and persists changes."""
    mode = post_data.get(f'{prefix}_validation_mode', 'range')
    if mode not in ('exact', 'range', 'any'):
        mode = 'range'
    cfg.validation_mode = mode

    exact_raw = post_data.get(f'{prefix}_exact_length')
    min_raw = post_data.get(f'{prefix}_min_length')
    max_raw = post_data.get(f'{prefix}_max_length')

    if exact_raw is not None:
        parsed = _parse_optional_pos_int(exact_raw)
        if parsed is not None or mode == 'exact' or not exact_raw.strip():
            cfg.exact_length = parsed

    if min_raw is not None:
        parsed = _parse_optional_pos_int(min_raw)
        if parsed is not None or mode == 'range' or not min_raw.strip():
            cfg.min_length = parsed

    if max_raw is not None:
        parsed = _parse_optional_pos_int(max_raw)
        if parsed is not None or mode == 'range' or not max_raw.strip():
            cfg.max_length = parsed

    if cfg.min_length and cfg.max_length and cfg.min_length > cfg.max_length:
        cfg.min_length, cfg.max_length = cfg.max_length, cfg.min_length

    cfg.numeric_only = post_data.get(f'{prefix}_numeric_only') == '1'
    cfg.allow_blank = post_data.get(f'{prefix}_allow_blank') == '1'
    cfg.is_active = post_data.get(f'{prefix}_is_active', '1') == '1'
    cfg.custom_regex = (post_data.get(f'{prefix}_custom_regex') or '').strip() or None
    cfg.custom_error_message = (post_data.get(f'{prefix}_custom_error_message') or '').strip() or None
    cfg.save()


@login_required
def validation_config_view(request):
    """
    Administrator-only Field Validation Configuration Page for MR Number & Phone Number.
    Matches the Pt Scheduler validation_config workflow.
    """
    if not can_manage_validation_rules(request.user):
        messages.error(request, "Access denied. Only Administrators can configure field validations (SubAdmin restricted).")
        return redirect('dashboard')

    mr_config = get_or_create_field_config('mr_no')
    phone_config = get_or_create_field_config('phone_no')

    if request.method == 'POST':
        _update_field_validation_from_post(mr_config, 'mr', request.POST)
        _update_field_validation_from_post(phone_config, 'ph', request.POST)

        write_audit_log(
            request.user,
            "VALIDATION_CONFIG_UPDATE",
            "mdt_fieldvalidationconfig",
            "mr_no,phone_no",
            (
                f"MR({mr_config.validation_mode}, exact={mr_config.exact_length}, "
                f"range={mr_config.min_length}-{mr_config.max_length}, num={mr_config.numeric_only}, blank={mr_config.allow_blank}); "
                f"Phone({phone_config.validation_mode}, exact={phone_config.exact_length}, "
                f"range={phone_config.min_length}-{phone_config.max_length}, num={phone_config.numeric_only}, blank={phone_config.allow_blank})"
            ),
        )
        messages.success(request, "Field validation rules for MR Number and Phone Number saved successfully.")
        return redirect('validation_config')

    return render(request, 'mdt/validation_config.html', {
        'mr_config': mr_config,
        'phone_config': phone_config,
    })


