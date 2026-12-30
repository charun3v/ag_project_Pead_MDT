"""
Role-Based Access Control (RBAC) helpers for Paediatric Oncology MDT.

Role policy:
- Admin (and Django superusers): Full administrative, security, backup/restore,
  user management, lookup management, soft-delete, and post-approval edit override rights.
- SubAdmin & Consultant: Identical clinical rights — patient registration, clinical episodes,
  diagnosis, investigations, scheduling/rescheduling (with mandatory reason), MDT draft,
  and finalizing/approving MDT Consensus. No administrative/system rights.
- Resident: Clinical episodes, diagnosis, investigations, scheduling/rescheduling
  (with mandatory reason), and saving MDT Consensus drafts. Cannot finalize/approve MDT.
- Nursing / Physics: View patient clinical records and reports; add/edit relevant investigations.
  Cannot modify clinical episodes, reschedule MDTs, or modify/approve consensus.
- Front Desk: Patient registration, patient search, and viewing MDT schedules by date.
  Cannot access clinical/investigation/consensus modification workflows.
"""

CLINICAL_VIEW_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident', 'Nursing', 'Physics'}
CLINICAL_EDIT_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident'}
RESCHEDULE_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident'}
INVESTIGATION_EDIT_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident', 'Nursing', 'Physics'}
UPLOADED_REPORT_EDIT_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident', 'Nursing'}
CONSENSUS_DRAFT_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident'}
CONSENSUS_APPROVE_ROLES = {'Admin', 'SubAdmin', 'Consultant'}
PATIENT_INTAKE_ROLES = {'Admin', 'SubAdmin', 'Consultant', 'Resident', 'Front Desk', 'Nursing'}


def get_user_role(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    if getattr(user, 'is_superuser', False):
        return 'Admin'
    profile = getattr(user, 'profile', None)
    return profile.role if profile and profile.role else 'User'


def is_admin(user):
    """True strictly for Admin / superuser (SubAdmin has Consultant rights)."""
    return get_user_role(user) == 'Admin'


def can_register_patient(user):
    return get_user_role(user) in PATIENT_INTAKE_ROLES


def can_view_clinical(user):
    return get_user_role(user) in CLINICAL_VIEW_ROLES


def can_edit_clinical(user):
    return get_user_role(user) in CLINICAL_EDIT_ROLES


def can_reschedule_mdt(user):
    return get_user_role(user) in RESCHEDULE_ROLES


def can_edit_investigations(user):
    return get_user_role(user) in INVESTIGATION_EDIT_ROLES


def can_edit_uploaded_reports(user):
    return get_user_role(user) in UPLOADED_REPORT_EDIT_ROLES


def can_edit_consensus(user):
    return get_user_role(user) in CONSENSUS_DRAFT_ROLES


def can_approve_consensus(user):
    return get_user_role(user) in CONSENSUS_APPROVE_ROLES


def can_manage_validation_rules(user):
    """Strictly Administrators may configure patient field validation rules."""
    return is_admin(user)


def get_role_permissions(user):
    role = get_user_role(user)
    admin_flag = (role == 'Admin')
    return {
        'role': role,
        'is_admin': admin_flag,
        'can_register_patient': role in PATIENT_INTAKE_ROLES,
        'can_view_clinical': role in CLINICAL_VIEW_ROLES,
        'can_edit_clinical': role in CLINICAL_EDIT_ROLES,
        'can_reschedule_mdt': role in RESCHEDULE_ROLES,
        'can_edit_investigations': role in INVESTIGATION_EDIT_ROLES,
        'can_edit_uploaded_reports': role in UPLOADED_REPORT_EDIT_ROLES,
        'can_edit_consensus': role in CONSENSUS_DRAFT_ROLES,
        'can_approve_consensus': role in CONSENSUS_APPROVE_ROLES,
        'can_manage_validation_rules': admin_flag,
    }
