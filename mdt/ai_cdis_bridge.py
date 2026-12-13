"""
Bridge and clinical field-mapping layer between Paediatric Oncology MDT and AI-CDIS.

Design invariants:
1. Fail-open: If AI_CDIS_ENABLED is False or AI-CDIS is offline/slow, Pead MDT continues
   100% normally (registration, uploads, manual entry, and saves never fail).
2. Human-in-the-loop: AI extractions only populate form fields in draft mode alongside
   source document viewer & evidence quotes; data is tagged (AI) until explicitly confirmed
   into (HC) by an authorized clinician.
3. No secret hardcoding: reads URL/app_id/secret via Django settings (.env).
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

import httpx
from django.conf import settings
from django.utils import timezone

from ai_cdis_client import (
    AICDISClient,
    AICDISConfig,
    AICDISUnavailableError,
    register_with_fail_open_outbox,
)

from .permissions import get_user_role

logger = logging.getLogger(__name__)

# Maps Pead MDT investigation tab/modality -> AI-CDIS DocumentType taxonomy codes
MODALITY_DOC_TYPES: dict[str, list[str]] = {
    'blood': [
        'LABORATORY',
        'LAB_CBC',
        'LAB_RENAL_BIOCHEM',
    ],
    'imaging': [
        'IMAGING',
        'IMG_CT_REPORT',
        'IMG_MRI_REPORT',
        'IMG_PET_CT_REPORT',
    ],
    'pathology': [
        'PATHOLOGY',
        'PATH_HISTOPATHOLOGY',
        'PATH_IHC',
    ],
    'molecular': [
        'PATH_MOLECULAR',
        'PATH_IHC',
    ],
}

MODALITY_DATE_FIELD = {
    'blood': 'test_date',
    'imaging': 'imaging_date',
    'pathology': 'path_date',
    'molecular': 'test_date',
}


def map_pead_role_to_aicdis(user) -> str:
    """Translate Pead MDT UserProfile.role into an AI-CDIS RBAC role."""
    role = get_user_role(user)
    mapping = {
        'Admin': 'ADMIN',
        'SubAdmin': 'CONSULTANT',
        'Consultant': 'CONSULTANT',
        'Resident': 'RESIDENT',
        'Nursing': 'NURSING',
        'Physics': 'NURSING',
        'Front Desk': 'FRONT_DESK',
    }
    return mapping.get(role or '', 'READONLY')


def get_clinician_display_name(user) -> str:
    """Human-readable reviewer identity stored in confirmed_by for (HC) tooltips."""
    if not user or not getattr(user, 'is_authenticated', False):
        return 'Clinician'
    profile = getattr(user, 'profile', None)
    full_name = getattr(profile, 'full_name', '') if profile else ''
    prefix = getattr(profile, 'prefix', '') if profile else ''
    role = getattr(profile, 'role', '') if profile else ''
    name = f"{prefix} {full_name}".strip() if full_name else user.username
    return f"{name} ({role})" if role else name


def get_bridge_client() -> AICDISClient | None:
    """Return a configured AICDISClient if integration is enabled and configured."""
    if not bool(getattr(settings, 'AI_CDIS_ENABLED', False)):
        return None
    secret = str(getattr(settings, 'AI_CDIS_SECRET', '')).strip()
    app_id = str(getattr(settings, 'AI_CDIS_APP_ID', '')).strip()
    if not secret or not app_id:
        return None
    cfg = AICDISConfig(
        enabled=True,
        base_url=str(getattr(settings, 'AI_CDIS_BASE_URL', 'http://127.0.0.1:8001')).rstrip('/'),
        app_id=app_id,
        secret=secret,
        jwt_issuer=str(getattr(settings, 'AI_CDIS_JWT_ISSUER', 'ai-cdis.local')),
        jwt_audience=str(getattr(settings, 'AI_CDIS_JWT_AUDIENCE', 'hospital-apps')),
        timeout_seconds=float(getattr(settings, 'AI_CDIS_TIMEOUT_SECONDS', 4.0)),
        circuit_breaker_seconds=int(getattr(settings, 'AI_CDIS_CIRCUIT_BREAKER_SECONDS', 30)),
    )
    return AICDISClient(cfg)


def register_patient_report_with_aicdis(report, user, *, auto_classify: bool = False) -> bool:
    """
    Fail-open registration of a saved PatientReport with AI-CDIS.
    Returns True if AI-CDIS acknowledged registration; False if disabled/offline.
    """
    client = get_bridge_client()
    payload = dict(report.parsed_payload) if isinstance(report.parsed_payload, dict) else {}
    ai_info = dict(payload.get('ai_cdis') or {})
    if auto_classify:
        ai_info['auto_classify'] = True

    if client is None or not report.file:
        if ai_info:
            payload['ai_cdis'] = ai_info
            report.parsed_payload = payload
            report.save(update_fields=['parsed_payload'])
        return False

    try:
        with report.file.open('rb') as fh:
            file_bytes = fh.read()
    except OSError as exc:
        logger.warning("Could not read PatientReport %s for AI-CDIS registration: %s", report.id, exc)
        return False

    patient = report.patient
    patient_ctx = {
        'name': patient.name,
        'sex': patient.sex,
        'dob': patient.date_of_birth.isoformat() if patient.date_of_birth else None,
        'diagnosis': patient.diagnosis,
    }
    try:
        entry = register_with_fail_open_outbox(
            client=client,
            source_doc_id=f"pead-mdt-report-{report.id}",
            master_patient_id=patient.mr_no,
            original_filename=report.original_filename or report.title,
            file_bytes=file_bytes,
            upload_timestamp=(report.uploaded_on or timezone.now()).isoformat(),
            uploader_id=getattr(user, 'username', 'staff'),
            uploader_role=map_pead_role_to_aicdis(user),
            patient_context=patient_ctx,
        )
    except Exception as exc:  # noqa: BLE001 - fail-open guarantee for host uploads
        ai_info.update({'synced': False, 'last_error': str(exc)})
        payload['ai_cdis'] = ai_info
        report.parsed_payload = payload
        report.save(update_fields=['parsed_payload'])
        return False

    if entry.synced and entry.ai_document_id:
        ai_info.update({
            'synced': True,
            'document_id': entry.ai_document_id,
            'status': 'QUEUED',
            'last_error': '',
        })
        payload['ai_cdis'] = ai_info
        report.parsed_payload = payload
        report.ocr_status = 'ready'
        report.save(update_fields=['parsed_payload', 'ocr_status'])
        sync_patient_report_status(report, user=user)
        return True

    ai_info.update({'synced': False, 'last_error': entry.last_error})
    payload['ai_cdis'] = ai_info
    report.parsed_payload = payload
    report.save(update_fields=['parsed_payload'])
    return False


def sync_patient_report_status(report, *, user=None) -> dict[str, Any]:
    """Best-effort refresh of AI-CDIS processing status for one PatientReport."""
    payload = dict(report.parsed_payload) if isinstance(report.parsed_payload, dict) else {}
    ai_info = dict(payload.get('ai_cdis') or {})
    doc_id = ai_info.get('document_id')
    if not doc_id:
        return ai_info

    client = get_bridge_client()
    if client is None:
        return ai_info

    try:
        status_data = client.get_document_status(
            doc_id,
            actor_id=getattr(user, 'username', 'system') if user else 'system',
            actor_role=map_pead_role_to_aicdis(user) if user else 'RESIDENT',
        )
    except (AICDISUnavailableError, httpx.HTTPError, ValueError):
        return ai_info

    proc_status = status_data.get('processing_status', ai_info.get('status', ''))
    segments = status_data.get('segments') or []
    detected_types = [
        seg.get('document_type')
        for seg in segments
        if isinstance(seg, dict) and seg.get('document_type')
    ]
    ai_info.update({
        'status': proc_status,
        'user_label': status_data.get('user_facing_status', ''),
        'identity_status': status_data.get('identity_status', ''),
        'detected_doc_types': detected_types,
    })
    payload['ai_cdis'] = ai_info
    report.parsed_payload = payload

    update_fields = ['parsed_payload']
    if proc_status == 'COMPLETED' and report.ocr_status != 'parsed':
        report.ocr_status = 'parsed'
        update_fields.append('ocr_status')
    elif proc_status in {'PENDING', 'QUEUED', 'PREPROCESSING', 'OCR', 'CLASSIFYING', 'EXTRACTING', 'VALIDATING'}:
        if report.ocr_status == 'pending':
            report.ocr_status = 'ready'
            update_fields.append('ocr_status')
    report.save(update_fields=update_fields)
    return ai_info


def _format_obs_value(obs: dict[str, Any]) -> str:
    """Format an AI-CDIS observation cleanly without inventing missing findings."""
    presence = obs.get('presence_state', 'PRESENT')
    if presence in {'NOT_REPORTED', 'NOT_ASSESSED', 'UNKNOWN', 'UNABLE_TO_EXTRACT'}:
        return f"[{presence.replace('_', ' ').title()}]"
    if presence == 'ABSENT':
        return 'Absent'
    val = obs.get('normalized_value')
    if val is None:
        val = obs.get('raw_value')
    if isinstance(val, dict):
        return _format_structured_dict(val)
    unit = obs.get('normalized_unit') or obs.get('raw_unit') or ''
    flag = obs.get('reported_abnormality_flag') or ''
    base = f"{val} {unit}".strip() if val not in (None, '') else presence
    return f"{base} ({flag})" if flag else base


def _format_structured_dict(data: dict[str, Any]) -> str:
    parts = [f"{k.replace('_', ' ').title()}: {v}" for k, v in data.items() if v not in (None, '', [], {})]
    return "; ".join(parts)


def _human_label(obs: dict[str, Any]) -> str:
    field_path = str(obs.get('field_path') or '')
    if '.' in field_path:
        tail = field_path.split('.')[-1]
        return tail.replace('_', ' ').title()
    concept = str(obs.get('concept_code') or 'Finding')
    return concept.split('.')[-1].replace('_', ' ').title()


def _format_blood_fields(observations: list[dict[str, Any]]) -> dict[str, str]:
    lines: list[str] = []
    abnormal: list[str] = []
    report_date = ''
    for obs in observations:
        if not report_date and obs.get('observation_date'):
            report_date = str(obs['observation_date'])
        label = _human_label(obs)
        formatted = _format_obs_value(obs)
        ref_low = obs.get('reported_reference_range_low')
        ref_high = obs.get('reported_reference_range_high')
        ref = f" [Ref: {ref_low}-{ref_high}]" if ref_low is not None and ref_high is not None else ""
        lines.append(f"• {label}: {formatted}{ref}")
        if obs.get('reported_abnormality_flag'):
            abnormal.append(f"{label}: {formatted}")
    impression = "; ".join(abnormal) if abnormal else (
        "All extracted parameters within reported range." if lines else ""
    )
    return {
        'test_date': report_date,
        'details': "\n".join(lines),
        'impression': impression,
    }


def _format_imaging_fields(observations: list[dict[str, Any]]) -> dict[str, str]:
    lesion_lines: list[str] = []
    impression = ''
    report_date = ''
    for obs in observations:
        if not report_date and obs.get('observation_date'):
            report_date = str(obs['observation_date'])
        concept = obs.get('concept_code', '')
        val = obs.get('normalized_value') or obs.get('raw_value')
        if concept == 'ONCO.IMG.IMPRESSION' and val:
            impression = str(val)
        elif concept == 'ONCO.IMG.LESION':
            lesion_lines.append(f"• {_format_obs_value(obs)}")
        elif val:
            lesion_lines.append(f"• {_human_label(obs)}: {_format_obs_value(obs)}")
    return {
        'imaging_date': report_date,
        'details': "\n".join(lesion_lines),
        'impression': impression,
    }


def _format_pathology_fields(observations: list[dict[str, Any]]) -> dict[str, str]:
    details_lines: list[str] = []
    impression = ''
    site = ''
    report_date = ''
    for obs in observations:
        if not report_date and obs.get('observation_date'):
            report_date = str(obs['observation_date'])
        concept = obs.get('concept_code', '')
        formatted = _format_obs_value(obs)
        if concept == 'ONCO.PATH.FINAL_DIAGNOSIS' and obs.get('presence_state') == 'PRESENT':
            impression = str(obs.get('normalized_value') or obs.get('raw_value') or '')
        elif concept == 'ONCO.PATH.PRIMARY_SITE' and obs.get('presence_state') == 'PRESENT' and not site:
            site = str(obs.get('normalized_value') or obs.get('raw_value') or '')
        else:
            details_lines.append(f"• {_human_label(obs)}: {formatted}")
    return {
        'path_date': report_date,
        'site_of_biopsy': site,
        'details': "\n".join(details_lines),
        'impression': impression,
    }


def _format_molecular_fields(observations: list[dict[str, Any]]) -> dict[str, str]:
    details_lines: list[str] = []
    summaries: list[str] = []
    report_date = ''
    for obs in observations:
        if not report_date and obs.get('observation_date'):
            report_date = str(obs['observation_date'])
        concept = obs.get('concept_code', '')
        formatted = _format_obs_value(obs)
        label = _human_label(obs)
        details_lines.append(f"• {label}: {formatted}")
        if concept in {'ONCO.MOL.CLASSIFICATION', 'ONCO.MOL.MSI', 'ONCO.MOL.MMR'} and formatted:
            summaries.append(f"{label}: {formatted}")
        elif concept.startswith(('ONCO.MOL.', 'ONCO.IHC.')) and 'PRESENT' in str(obs.get('presence_state', '')):
            summaries.append(f"{label}: {formatted}")
    return {
        'test_date': report_date,
        'details': "\n".join(details_lines),
        'impression': "; ".join(summaries[:5]),
    }


def build_investigation_proposal(
    *,
    patient,
    modality: str,
    user,
    report=None,
) -> dict[str, Any]:
    """
    Fetch AI-CDIS extraction results and shape them into draft fields + evidence cards
    for one of Pead MDT's four investigation forms (blood/imaging/pathology/molecular).
    """
    client = get_bridge_client()
    if client is None:
        return {
            'ok': False,
            'offline': True,
            'error': 'AI document service is disabled or not configured. Manual entry remains available.',
        }

    actor_id = getattr(user, 'username', 'clinician')
    actor_role = map_pead_role_to_aicdis(user)

    observations: list[dict[str, Any]] = []
    blocked = False
    identity_status = ''
    doc_id = ''

    try:
        if report is not None:
            ai_info = (report.parsed_payload or {}).get('ai_cdis') or {}
            doc_id = str(ai_info.get('document_id') or '')
            if not doc_id:
                register_patient_report_with_aicdis(report, user)
                ai_info = (report.parsed_payload or {}).get('ai_cdis') or {}
                doc_id = str(ai_info.get('document_id') or '')
            if not doc_id:
                return {
                    'ok': False,
                    'offline': True,
                    'error': 'AI document service is currently unavailable. You can view the file and enter values manually.',
                }
            status_res = sync_patient_report_status(report, user=user)
            proc_status = status_res.get('status', '')
            if proc_status in {'PENDING', 'QUEUED', 'PREPROCESSING', 'OCR', 'CLASSIFYING', 'EXTRACTING', 'VALIDATING'}:
                return {
                    'ok': False,
                    'processing': True,
                    'status': proc_status,
                    'report_id': report.id,
                    'report_title': report.title,
                    'report_url': report.file.url if report.file else '',
                    'report_is_pdf': report.is_pdf,
                    'report_is_image': report.is_image,
                    'error': f"AI is currently processing '{report.title}' ({proc_status}). Please click Populate again in a few seconds.",
                }
            res = client.get_document_extractions(doc_id, include_evidence=True, actor_id=actor_id, actor_role=actor_role)
            blocked = bool(res.get('blocked_for_clinical_population'))
            identity_status = str(res.get('identity_status') or '')
            observations = list(res.get('observations') or [])
        else:
            res = client.get_patient_extractions(
                patient.mr_no,
                doc_types=MODALITY_DOC_TYPES.get(modality, []),
                actor_id=actor_id,
                actor_role=actor_role,
            )
            observations = list(res.get('observations') or [])
    except AICDISUnavailableError:
        return {
            'ok': False,
            'offline': True,
            'error': 'AI document service is temporarily unreachable. All manual investigation fields remain fully operational.',
        }
    except httpx.HTTPError as exc:
        return {
            'ok': False,
            'offline': False,
            'error': f'Could not retrieve AI extractions ({exc}). Manual entry remains available.',
        }

    if blocked:
        return {
            'ok': False,
            'blocked': True,
            'identity_status': identity_status,
            'report_id': report.id if report else None,
            'report_title': report.title if report else '',
            'report_url': report.file.url if (report and report.file) else '',
            'report_is_pdf': report.is_pdf if report else False,
            'report_is_image': report.is_image if report else False,
            'error': (
                f"Patient Identity Conflict ({identity_status}): identifiers on this report "
                f"do not match MR {patient.mr_no}. Auto-population is blocked for patient safety."
            ),
        }

    if not observations:
        return {
            'ok': False,
            'empty': True,
            'report_id': report.id if report else None,
            'report_title': report.title if report else '',
            'report_url': report.file.url if (report and report.file) else '',
            'report_is_pdf': report.is_pdf if report else False,
            'report_is_image': report.is_image if report else False,
            'error': 'No structured observations found yet for this investigation category.',
        }

    formatter = {
        'blood': _format_blood_fields,
        'imaging': _format_imaging_fields,
        'pathology': _format_pathology_fields,
        'molecular': _format_molecular_fields,
    }[modality]
    fields = formatter(observations)

    structured_items = []
    schema_code = ''
    for obs in observations:
        if not schema_code and obs.get('schema_code'):
            schema_code = str(obs['schema_code'])
        ev_list = obs.get('evidence') or []
        first_ev = ev_list[0] if ev_list else {}
        structured_items.append({
            'observation_id': obs.get('observation_id', ''),
            'concept_code': obs.get('concept_code', ''),
            'label': _human_label(obs),
            'value': _format_obs_value(obs),
            'presence_state': obs.get('presence_state', 'PRESENT'),
            'criticality': obs.get('criticality', 'ROUTINE'),
            'validation_status': obs.get('validation_status', 'VALID'),
            'flags': obs.get('validation_flags') or [],
            'page_number': first_ev.get('page_number'),
            'quote': first_ev.get('exact_quote', ''),
        })

    return {
        'ok': True,
        'modality': modality,
        'ai_document_id': doc_id or (observations[0].get('document_id') if observations else ''),
        'schema_code': schema_code,
        'identity_status': identity_status or 'MATCHED',
        'report_id': report.id if report else None,
        'report_title': report.title if report else 'Patient Uploaded Document',
        'report_url': report.file.url if (report and report.file) else '',
        'report_is_pdf': report.is_pdf if report else False,
        'report_is_image': report.is_image if report else False,
        'fields': fields,
        'structured_items': structured_items,
    }


def notify_aicdis_after_save(*, investigation, patient, modality: str, user) -> None:
    """
    Best-effort notification back to AI-CDIS recording integration receipt & review decision.
    Must never fail or roll back a clinical save in Pead MDT.
    """
    client = get_bridge_client()
    if client is None or investigation.data_source != 'ai':
        return
    meta = investigation.ai_metadata if isinstance(investigation.ai_metadata, dict) else {}
    actor_id = getattr(user, 'username', 'clinician')
    actor_role = map_pead_role_to_aicdis(user)

    try:
        client.record_receipt(
            master_patient_id=patient.mr_no,
            target_form=f"pead_mdt.{modality}_form",
            target_model=type(investigation).__name__,
            local_record_ids=[str(investigation.id)],
            persisted_fields=['details', 'impression', MODALITY_DATE_FIELD.get(modality, 'test_date')],
            persisted_at=timezone.now().isoformat(),
            idempotency_key=f"pead-mdt-{modality}-{investigation.id}-{uuid4()}",
            actor_id=actor_id,
            actor_role=actor_role,
        )
    except Exception as exc:  # noqa: BLE001 - non-blocking post-save hook
        logger.debug("AI-CDIS receipt submission skipped: %s", exc)


def apply_provenance_from_post(*, inv, request, default_confirm: bool = False) -> None:
    """Apply provenance & Human-in-the-Loop confirmation fields on investigation form save."""
    source = request.POST.get('ai_data_source', '').strip()
    if source not in {'manual', 'ai', 'in_house'}:
        source = getattr(inv, 'data_source', 'manual') or 'manual'

    confirm_flag = request.POST.get('ai_confirm_now', '').strip()
    rep_id = request.POST.get('ai_source_report_id', '').strip()
    meta_raw = request.POST.get('ai_metadata_json', '').strip()

    inv.data_source = source
    if rep_id.isdigit():
        from .models import PatientReport
        rep = PatientReport.objects.filter(id=int(rep_id), soft_deleted=False).first()
        if rep:
            inv.source_report = rep
            if not inv.attachment and rep.file:
                # Retain link to source_report without duplicating binary files on disk.
                pass

    if meta_raw:
        try:
            parsed_meta = json.loads(meta_raw)
            if isinstance(parsed_meta, dict):
                existing = inv.ai_metadata if isinstance(inv.ai_metadata, dict) else {}
                existing.update(parsed_meta)
                inv.ai_metadata = existing
        except ValueError:
            pass

    if source in {'ai', 'in_house'}:
        if confirm_flag == '1' or default_confirm:
            inv.is_human_confirmed = True
            inv.confirmed_by = get_clinician_display_name(request.user)
            inv.confirmed_on = timezone.now()
        elif confirm_flag == '0':
            inv.is_human_confirmed = False
            inv.confirmed_by = ''
            inv.confirmed_on = None
    else:
        inv.data_source = 'manual'
        inv.is_human_confirmed = False
