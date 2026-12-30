from datetime import date
from django.db import transaction
from django.utils import timezone
from django.urls import reverse
from .text_utils import format_title_case
from .models import (
    MDTYearSequence, AuditLog, Patient, ClinicalDetails,
    MDTConsensus, MDTConsensusVersion, Diagnosis, DiseaseCategory,
    MDTDefaultSchedule
)


def generate_next_mdt_id(year=None):
    """
    Concurrency-safe sequential MDT ID generation using select_for_update().
    Format: PED + YYYY + 00 + 00001 (e.g. PED20260000001)
    """
    cur_year = year or timezone.localdate().year
    with transaction.atomic():
        seq_obj, _ = MDTYearSequence.objects.select_for_update().get_or_create(
            year=cur_year, defaults={'last_seq': 0}
        )
        seq_obj.last_seq += 1
        seq_obj.save()
        return f"PED{cur_year}00{seq_obj.last_seq:05d}"


def write_audit_log(user, action, table_affected, record_ref, notes=""):
    """Writes a record into the AuditLog table."""
    username = "System"
    full_name = "System"

    if user:
        if hasattr(user, 'username'):
            username = user.username
            full_name = getattr(user, 'get_full_name', lambda: '')() or username
            if hasattr(user, 'profile') and user.profile.full_name:
                full_name = user.profile.full_name
        elif isinstance(user, str):
            username = user
            full_name = user

    AuditLog.objects.create(
        timestamp=timezone.now(),
        username=username,
        full_name=full_name,
        action=action,
        table_affected=table_affected,
        record_ref=str(record_ref),
        notes=notes or ""
    )


def _has_curated_structured_fields(diag_obj):
    return any([
        diag_obj.histology,
        diag_obj.histology_other,
        diag_obj.grade,
        diag_obj.stage_text,
        diag_obj.t_status,
        diag_obj.n_status,
        diag_obj.m_status,
        diag_obj.primary_site,
    ])


def cascade_diagnosis(patient_mr, new_diagnosis, user=None, disease_category=None,
                      secondary_diagnoses=None, clinical=None, force_update_primary=False):
    """
    Maintains Diagnosis (tblDiagnosis) as the single structured source of truth.
    - If a curated primary Diagnosis exists with staging/histology metadata, episode free-text
      does not silently overwrite it unless force_update_primary=True (from Diagnosis management).
    - If no primary Diagnosis exists yet and new_diagnosis is provided, creates one and links it.
    - Keeps Patient display fields synchronized from the canonical primary Diagnosis (or initial text).
    """
    if not patient_mr:
        return None

    try:
        patient = Patient.objects.get(mr_no=patient_mr)
        old_diag = patient.diagnosis or ""
        new_diag = format_title_case(new_diagnosis or "")
        if secondary_diagnoses is not None:
            secondary_diagnoses = format_title_case(secondary_diagnoses)

        cat_obj = None
        if disease_category:
            if hasattr(disease_category, 'id'):
                cat_obj = disease_category
            else:
                cat_obj = DiseaseCategory.objects.filter(id=disease_category).first()

        primary_diag = patient.diagnoses.filter(is_current=True, soft_deleted=False).first()
        if not primary_diag and new_diag:
            primary_diag = Diagnosis.objects.create(
                patient=patient,
                diagnosis_sequence=1,
                diagnosis_description=new_diag,
                disease_category=cat_obj or patient.disease_category,
                is_current=True,
                entered_by=user.username if hasattr(user, 'username') else str(user) if user else 'System'
            )
        elif primary_diag and (force_update_primary or not _has_curated_structured_fields(primary_diag)):
            diag_changed = False
            if new_diag and primary_diag.diagnosis_description != new_diag:
                primary_diag.diagnosis_description = new_diag
                diag_changed = True
            if cat_obj and primary_diag.disease_category != cat_obj:
                primary_diag.disease_category = cat_obj
                diag_changed = True
            if diag_changed:
                primary_diag.save()

        if clinical and primary_diag and clinical.diagnosis_ref_id != primary_diag.pk:
            clinical.diagnosis_ref = primary_diag
            clinical.save(update_fields=['diagnosis_ref'])

        canonical_diag_text = primary_diag.diagnosis_description if primary_diag else new_diag
        canonical_cat = primary_diag.disease_category if (primary_diag and primary_diag.disease_category) else cat_obj

        update_fields = []
        if canonical_diag_text and old_diag != canonical_diag_text:
            patient.diagnosis = canonical_diag_text
            update_fields.append('diagnosis')

        if canonical_cat and patient.disease_category != canonical_cat:
            patient.disease_category = canonical_cat
            update_fields.append('disease_category')

        if secondary_diagnoses is not None and patient.secondary_diagnoses != secondary_diagnoses:
            patient.secondary_diagnoses = secondary_diagnoses
            update_fields.append('secondary_diagnoses')

        if update_fields:
            update_fields.append('last_modified_on')
            patient.save(update_fields=update_fields)
            write_audit_log(
                user, "UPDATE_DIAGNOSIS", "tblPtDetails", patient_mr,
                f"From: '{old_diag}' To: '{canonical_diag_text}'"
            )

        return primary_diag
    except Patient.DoesNotExist:
        return None


def reschedule_clinical_episode(clinical, new_date, reason, user):
    """
    Shared reschedule handler used by all reschedule endpoints.
    Requires a mandatory reason, records metadata + audit log, updates date_mdt_planned,
    and ensures MDTConsensus stub stays synced.
    """
    clean_reason = (reason or '').strip()
    if not clean_reason:
        raise ValueError("A mandatory reason is required to re-schedule an MDT presentation.")
    if clinical.is_finalized:
        raise ValueError("Cannot re-schedule a finalized MDT. Please create a Follow-up MDT episode instead.")

    lock_str = MDTDefaultSchedule.get_lock_time().strftime('%H:%M')
    with transaction.atomic():
        old_date = clinical.date_mdt_planned
        clinical.date_mdt_planned = new_date
        clinical.status = 'Scheduled'
        clinical.reschedule_reason = clean_reason
        clinical.last_rescheduled_by = user.username
        clinical.last_rescheduled_on = timezone.now()
        if not clinical.mdt_id:
            clinical.mdt_id = generate_next_mdt_id()
            clinical.approved_by = user.username
            clinical.approved_on = timezone.now()
        clinical.save()

        consensus, _ = MDTConsensus.objects.get_or_create(
            clinical_details=clinical,
            defaults={
                'mdt_id': clinical.mdt_id,
                'date_mdt_conducted': new_date,
                'status': 'Draft',
                'entered_by': user.username,
            }
        )
        if consensus:
            consensus.date_mdt_conducted = new_date
            consensus.save(update_fields=['date_mdt_conducted'])

        write_audit_log(
            user, "RESCHEDULE_MDT", "tblClinicalDetails", clinical.patient.mr_no,
            f"Rescheduled Clinical #{clinical.clinical_id} from {old_date} to {new_date} | Reason: {clean_reason}"
        )

    return lock_str


def snapshot_consensus_state(consensus, clinical):
    """Extracts a serializable snapshot dict of key consensus + episode diagnosis fields."""
    return {
        'date_mdt_conducted': consensus.date_mdt_conducted.isoformat() if consensus.date_mdt_conducted else None,
        'attendees': consensus.attendees or '',
        'attendee_user_ids': list(consensus.attendee_users.values_list('id', flat=True)) if consensus.pk else [],
        'mdt_discussion': consensus.mdt_discussion or '',
        'consensus': consensus.consensus or '',
        'followup_actions': consensus.followup_actions or '',
        'diagnosis': clinical.diagnosis or '',
        'diagnosis_certainty': clinical.diagnosis_certainty or 'Provisional',
        'disease_category': clinical.disease_category.name if clinical.disease_category else '',
        'secondary_diagnoses': clinical.secondary_diagnoses or '',
    }


def record_consensus_version(consensus, clinical, user, edit_reason, prev_snapshot):
    """Stores an immutable MDTConsensusVersion diff record and detailed AuditLog entry."""
    new_snapshot = snapshot_consensus_state(consensus, clinical)
    changed_fields = [k for k in prev_snapshot if prev_snapshot.get(k) != new_snapshot.get(k)]
    next_ver = (consensus.versions.first().version_number + 1) if consensus.versions.exists() else 1
    MDTConsensusVersion.objects.create(
        consensus=consensus,
        version_number=next_ver,
        edited_by=user.username,
        edit_reason=edit_reason,
        previous_data=prev_snapshot,
        new_data=new_snapshot,
        changed_fields=changed_fields,
    )
    diff_summary = "; ".join(
        f"{f}: '{str(prev_snapshot.get(f, ''))[:60]}' -> '{str(new_snapshot.get(f, ''))[:60]}'"
        for f in changed_fields
    ) or "No field value changes"
    write_audit_log(
        user,
        "ADMIN_EDIT_MDT",
        "tblMDTConsensus",
        consensus.mdt_id or str(consensus.consensus_id),
        f"Admin override v{next_ver} | Reason: {edit_reason} | Diff: {diff_summary}"
    )


def get_consolidated_investigations(clinical_details):
    """
    Returns a unified chronological list of all 4 investigation categories
    for a given ClinicalDetails instance.
    """
    inv_list = []

    for b in clinical_details.blood_tests.select_related('specimen_type').all():
        inv_list.append({
            'id': b.id,
            'date': b.test_date,
            'category': 'Hematology / Biochemistry',
            'category_short': 'Blood',
            'badge_class': 'bg-danger-subtle text-danger border border-danger-subtle',
            'icon': 'bi-droplet-fill',
            'type': b.specimen_type.name,
            'details': b.details,
            'impression': b.impression or '',
            'attachment': b.attachment,
            'obj': b,
            'kind': 'blood',
            'delete_url': reverse('investigation_delete', args=['blood', b.id]),
        })

    for i in clinical_details.imaging_tests.select_related('imaging_type', 'site').all():
        ctx_str = f" [{i.context}]" if i.context else ""
        inv_list.append({
            'id': i.id,
            'date': i.imaging_date,
            'category': 'Imaging / Radiology',
            'category_short': 'Imaging',
            'badge_class': 'bg-primary-subtle text-primary border border-primary-subtle',
            'icon': 'bi-camera-fill',
            'type': f"{i.imaging_type.name} • {i.site.name}{ctx_str}",
            'context': i.context or '',
            'details': i.details,
            'impression': i.impression or '',
            'attachment': i.attachment,
            'obj': i,
            'kind': 'imaging',
            'delete_url': reverse('investigation_delete', args=['imaging', i.id]),
        })

    for p in clinical_details.pathology_tests.select_related('specimen_type').all():
        site_str = f" • {p.site_of_biopsy}" if p.site_of_biopsy else ""
        lab_str = f" [Ref: {p.lab_reference_no}]" if p.lab_reference_no else ""
        inv_list.append({
            'id': p.id,
            'date': p.path_date,
            'category': 'Histopathology',
            'category_short': 'Pathology',
            'badge_class': 'bg-warning-subtle text-dark border border-warning-subtle',
            'icon': 'bi-virus',
            'type': f"{p.specimen_type.name}{site_str}{lab_str}",
            'details': p.details,
            'impression': p.impression or '',
            'attachment': p.attachment,
            'obj': p,
            'kind': 'pathology',
            'delete_url': reverse('investigation_delete', args=['pathology', p.id]),
        })

    for m in clinical_details.molecular_tests.select_related('test_type').all():
        lab_str = f" [Ref: {m.lab_reference_no}]" if m.lab_reference_no else ""
        inv_list.append({
            'id': m.id,
            'date': m.test_date,
            'category': 'Molecular / Genetics',
            'category_short': 'Molecular',
            'badge_class': 'bg-info-subtle text-info-emphasis border border-info-subtle',
            'icon': 'bi-dna',
            'type': f"{m.test_type.name}{lab_str}",
            'details': m.details,
            'impression': m.impression or '',
            'attachment': m.attachment,
            'obj': m,
            'kind': 'molecular',
            'delete_url': reverse('investigation_delete', args=['molecular', m.id]),
        })

    inv_list.sort(key=lambda x: (x['date'] or date.min, x.get('id', 0)))
    return inv_list
