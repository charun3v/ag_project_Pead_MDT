from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
import math
import os
import re
from datetime import date, datetime, time, timedelta
from .text_utils import format_title_case


# ==========================================
# 1. Lookup / Reference Models
# ==========================================

class State(models.Model):
    state_id = models.PositiveIntegerField(unique=True)
    state_name = models.CharField(max_length=255)

    class Meta:
        ordering = ['state_name']

    def __str__(self):
        return self.state_name


class District(models.Model):
    district_id = models.PositiveIntegerField(unique=True)
    district_name = models.CharField(max_length=255)
    state = models.ForeignKey(State, on_delete=models.CASCADE, related_name='districts')

    class Meta:
        ordering = ['district_name']

    def __str__(self):
        return f"{self.district_name} ({self.state.state_name})"


class PrimarySite(models.Model):
    site = models.CharField(max_length=255, unique=True, verbose_name="Primary Anatomical Site")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'site']

    def __str__(self):
        return self.site


class BloodSpecimenType(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Specimen / Test Type")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class ImagingType(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Imaging Modality")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class ImagingSite(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Anatomical Site")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class PathologySpecimenType(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Pathology Specimen Type")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class MolecularTestType(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Molecular Test Type")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class ReportType(models.Model):
    """Reference lookup for uploaded patient report categories (Discharge Summary, Blood, Imaging, Pathology, etc.)."""
    name = models.CharField(max_length=120, unique=True, verbose_name="Report Type")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class DiscussionPurpose(models.Model):
    purpose_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=255, unique=True, verbose_name="MDT Discussion Purpose")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "MDT Discussion Purpose"
        verbose_name_plural = "MDT Discussion Purposes"

    def __str__(self):
        return self.name


class MDTPanelMember(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Panel Member / Specialist Name")
    specialty = models.CharField(max_length=150, blank=True, null=True, verbose_name="Specialty / Role")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "MDT Panel Member"
        verbose_name_plural = "MDT Panel Members"

    def __str__(self):
        if self.specialty:
            return f"{self.name} ({self.specialty})"
        return self.name

    def save(self, *args, **kwargs):
        if self.name:
            self.name = format_title_case(self.name)
        super().save(*args, **kwargs)


class Department(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Department Name")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "Department"
        verbose_name_plural = "Departments"

    def __str__(self):
        return self.name


class Designation(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Designation")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "Designation"
        verbose_name_plural = "Designations"

    def __str__(self):
        return self.name


class Institution(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Institution / Hospital Name")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "Institution / Hospital"
        verbose_name_plural = "Institutions / Hospitals"

    def __str__(self):
        return self.name


class DiseaseCategory(models.Model):
    name = models.CharField(max_length=255, unique=True, verbose_name="Disease Category")
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['display_order', 'name']
        verbose_name = "Disease Category"
        verbose_name_plural = "Disease Categories"

    def __str__(self):
        return self.name


class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('Admin', 'Administrator'),
        ('SubAdmin', 'Sub Administrator'),
        ('Consultant', 'Consultant Oncologist'),
        ('Resident', 'Resident / Fellow'),
        ('Front Desk', 'Front Desk'),
        ('Physics', 'Medical Physics'),
        ('Nursing', 'Nursing Staff'),
        ('User', 'General User'),
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=50, choices=ROLE_CHOICES, default='Consultant')
    user_level = models.CharField(max_length=50, blank=True, null=True)
    prefix = models.CharField(max_length=20, default='Dr.', blank=True, null=True)
    full_name = models.CharField(max_length=150, blank=True, null=True)
    department = models.ForeignKey(Department, on_delete=models.SET_NULL, null=True, blank=True, related_name='users')
    designation = models.ForeignKey(Designation, on_delete=models.SET_NULL, null=True, blank=True, related_name='users')
    institution = models.ForeignKey(Institution, on_delete=models.SET_NULL, null=True, blank=True, related_name='users')
    in_quick_add_panel = models.BooleanField(default=True, verbose_name="Show in MDT Quick-Add Panel")
    is_approved = models.BooleanField(default=True, verbose_name="Account Approved by Admin")
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='approved_user_profiles')
    approved_at = models.DateTimeField(null=True, blank=True)
    failed_login_count = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_failed_login = models.DateTimeField(null=True, blank=True)

    def get_display_name(self):
        name = (self.full_name or self.user.get_full_name() or self.user.username).strip()
        pfx = (self.prefix or '').strip()
        if pfx:
            pfx_clean = pfx.rstrip('.').lower()
            if name.lower().startswith(pfx_clean):
                return name
            return f"{pfx} {name}"
        return name

    def __str__(self):
        dept_str = f" - {self.department.name}" if self.department else ""
        return f"{self.get_display_name()} ({self.role}{dept_str})"

    def save(self, *args, **kwargs):
        if self.full_name:
            self.full_name = format_title_case(self.full_name)
        super().save(*args, **kwargs)



# ==========================================
# 2. Patient Master Entity
# ==========================================

class Patient(models.Model):
    SEX_CHOICES = [
        ('F', 'Female'),
        ('M', 'Male'),
        ('O', 'Others'),
    ]
    LATERALITY_CHOICES = [
        ('Left', 'Left'),
        ('Right', 'Right'),
        ('Central', 'Central / Midline'),
    ]

    mr_no = models.CharField(max_length=100, primary_key=True, verbose_name="Medical Record No (MR No)")
    name = models.CharField(max_length=255, verbose_name="Patient Name")
    sex = models.CharField(max_length=5, choices=SEX_CHOICES, default='M')
    date_of_birth = models.DateField(verbose_name="Date of Birth")
    disease_category = models.ForeignKey(DiseaseCategory, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Disease Category", related_name='patients')
    diagnosis = models.CharField(max_length=255, blank=True, null=True, verbose_name="Registered Diagnosis")
    secondary_diagnoses = models.TextField(blank=True, null=True, verbose_name="Additional / Secondary Diagnoses")
    primary_treatment_site = models.CharField(max_length=255, blank=True, null=True, verbose_name="Primary Site")
    laterality = models.CharField(max_length=50, choices=LATERALITY_CHOICES, blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    phone_alternate = models.CharField(max_length=20, blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    address = models.CharField(max_length=255, blank=True, null=True)
    country = models.CharField(max_length=50, default='India')
    state = models.ForeignKey(State, on_delete=models.SET_NULL, null=True, blank=True)
    district = models.ForeignKey(District, on_delete=models.SET_NULL, null=True, blank=True)
    pincode = models.CharField(max_length=15, blank=True, null=True)
    digipin = models.CharField(max_length=50, blank=True, null=True)
    
    is_locked = models.BooleanField(default=True, verbose_name="Locked for Editing")
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)
    last_modified_by = models.CharField(max_length=100, blank=True, null=True)
    last_modified_on = models.DateTimeField(auto_now=True)
    soft_deleted = models.BooleanField(default=False, db_index=True)
    deleted_by = models.CharField(max_length=100, blank=True, null=True)
    deleted_on = models.DateTimeField(null=True, blank=True)
    deletion_reason = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-entered_on']

    def __str__(self):
        return f"{self.mr_no} - {self.name}"

    def save(self, *args, **kwargs):
        if self.name:
            self.name = format_title_case(self.name)
        if self.diagnosis:
            self.diagnosis = format_title_case(self.diagnosis)
        if self.secondary_diagnoses:
            self.secondary_diagnoses = format_title_case(self.secondary_diagnoses)
        super().save(*args, **kwargs)

    def format_age(self, as_of_date=None):
        """
        Paediatric oncology age calculation conforming to mdlAge rule:
        - < 30 days: 'X days'
        - < 1 year: 'X months'
        - 1 to 4 years: 'X yrs Y mo'
        - 5+ years: 'X years'
        """
        if not self.date_of_birth:
            return ""
        
        ref_date = as_of_date or timezone.localdate()
        dob = self.date_of_birth
        
        total_days = (ref_date - dob).days
        if total_days < 0:
            return "(future date)"
        
        if total_days < 30:
            return f"{total_days} day{'s' if total_days != 1 else ''}"
        
        # Calculate full years
        years = ref_date.year - dob.year
        if (ref_date.month, ref_date.day) < (dob.month, dob.day):
            years -= 1
        
        # Calculate remaining months
        if (ref_date.month, ref_date.day) >= (dob.month, dob.day):
            months = ref_date.month - dob.month
        else:
            months = 12 - (dob.month - ref_date.month)
        if ref_date.day < dob.day:
            months -= 1
        months = max(0, months)
        
        if years == 0:
            return f"{months} month{'s' if months != 1 else ''}"
        elif years < 5:
            res = f"{years} yr{'s' if years != 1 else ''}"
            if months > 0:
                res += f" {months} mo"
            return res
        else:
            return f"{years} years"

    def get_latest_height(self):
        """
        Returns the most recently recorded height (in cm) across non-deleted clinical presentations.
        """
        latest_ep = self.clinical_episodes.filter(soft_deleted=False, height__isnull=False).exclude(height=0).order_by('-clinical_id').first()
        return latest_ep.height if latest_ep else None

    def get_latest_height_record(self):
        """Returns dict with latest height and the date it was recorded for clinical reference."""
        latest_ep = self.clinical_episodes.filter(soft_deleted=False, height__isnull=False).exclude(height=0).order_by('-clinical_id').first()
        if not latest_ep:
            return None
        return {
            'height': latest_ep.height,
            'recorded_on': latest_ep.entered_on,
            'clinical_id': latest_ep.clinical_id,
        }

    def get_primary_diagnosis(self):
        """Returns the primary recorded diagnosis for this patient or None."""
        diag = self.diagnoses.filter(soft_deleted=False, is_current=True).first()
        if not diag:
            diag = self.diagnoses.filter(soft_deleted=False).first()
        return diag

    def all_diagnoses(self):
        """Returns all non-deleted diagnoses for this patient ordered by priority."""
        return self.diagnoses.filter(soft_deleted=False).order_by('-is_current', 'diagnosis_sequence', '-date_of_diagnosis')


# ==========================================
# 2B. Dedicated Oncologic Diagnosis Entity (Gynae Database Architecture)
# ==========================================

class Diagnosis(models.Model):
    """
    Corresponds to tblDiagnosis - Dedicated oncology diagnosis and staging,
    replicated from the Gynae database architecture. Supports multiple diagnoses per patient.
    """
    diagnosis_id = models.BigAutoField(primary_key=True, db_column='DiagnosisID')
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='diagnoses', db_column='MR_No')
    diagnosis_sequence = models.IntegerField(default=1, db_column='Diagnosis_Sequence')
    date_of_diagnosis = models.DateField(default=timezone.localdate, db_column='Date_Of_Diagnosis')
    
    disease_category = models.ForeignKey(DiseaseCategory, on_delete=models.SET_NULL, null=True, blank=True, db_column='DiseaseCategoryID', related_name='diagnoses')
    primary_site = models.CharField(max_length=255, blank=True, null=True, db_column='PrimarySite')
    laterality = models.CharField(max_length=50, choices=Patient.LATERALITY_CHOICES, blank=True, null=True, db_column='Laterality')
    
    # Full Diagnosis (manually entered / auto-assembled)
    diagnosis_description = models.CharField(max_length=255, db_column='Diagnosis_Description', verbose_name="Full Diagnosis")
    
    # Histological type & tumor grade
    histology = models.CharField(max_length=255, blank=True, null=True, db_column='Histology')
    histology_other = models.CharField(max_length=255, blank=True, null=True, db_column='Histology_Other')
    grade = models.CharField(max_length=100, blank=True, null=True, db_column='Grade')
    basis = models.CharField(max_length=100, blank=True, null=True, db_column='Basis')
    
    # Staging / Risk stratification
    stage_text = models.CharField(max_length=100, blank=True, null=True, db_column='Stage_Text', help_text="e.g. Stage III, High Risk, Metastatic, INRG L2")
    t_status = models.CharField(max_length=50, blank=True, null=True, db_column='T_Status')
    n_status = models.CharField(max_length=50, blank=True, null=True, db_column='N_Status')
    m_status = models.CharField(max_length=50, blank=True, null=True, db_column='M_Status')
    
    comments = models.TextField(blank=True, null=True, db_column='Comments')
    is_current = models.BooleanField(default=True, db_column='Is_Current', verbose_name="Primary Diagnosis")
    
    # Audit fields
    entered_by = models.CharField(max_length=100, blank=True, null=True, db_column='EnteredBy')
    entered_on = models.DateTimeField(auto_now_add=True, db_column='EnteredOn')
    last_modified_by = models.CharField(max_length=100, blank=True, null=True, db_column='LastModifiedBy')
    last_modified_on = models.DateTimeField(auto_now=True, db_column='LastModifiedOn')
    soft_deleted = models.BooleanField(default=False, db_column='Soft_Deleted')

    class Meta:
        db_table = 'tblDiagnosis'
        ordering = ['-is_current', 'diagnosis_sequence', '-date_of_diagnosis']

    def __str__(self):
        cat = self.disease_category.name if self.disease_category else "Oncology"
        stage = f" (Stage {self.stage_text})" if self.stage_text else ""
        return f"{self.patient.name} - {self.diagnosis_description or cat}{stage}"

    def save(self, *args, **kwargs):
        if self.diagnosis_description:
            self.diagnosis_description = format_title_case(self.diagnosis_description)
        super().save(*args, **kwargs)
        if self.is_current and not self.soft_deleted:
            # Unset primary flag on other diagnoses for this patient
            Diagnosis.objects.filter(patient=self.patient, soft_deleted=False).exclude(pk=self.pk).update(is_current=False)
            if self.patient_id and self.diagnosis_description:
                Patient.objects.filter(pk=self.patient_id).update(
                    diagnosis=self.diagnosis_description,
                    disease_category=self.disease_category
                )


# ==========================================
# 2C. MDT Default Schedule & Thursday Rule Setting
# ==========================================

class MDTDefaultSchedule(models.Model):
    """
    Configurable default MDT meeting schedule managed by Admin.
    Default day of week: Thursday (weekday 3: Monday=0, Tuesday=1, Wednesday=2, Thursday=3, Friday=4, Saturday=5, Sunday=6)
    Default time: 17:00
    """
    DAY_CHOICES = [
        (0, 'Monday'),
        (1, 'Tuesday'),
        (2, 'Wednesday'),
        (3, 'Thursday'),
        (4, 'Friday'),
        (5, 'Saturday'),
        (6, 'Sunday'),
    ]
    name = models.CharField(max_length=100, default='Standard Weekly MDT')
    day_of_week = models.IntegerField(choices=DAY_CHOICES, default=3, verbose_name="Default MDT Meeting Day")
    meeting_time = models.TimeField(default='17:00', verbose_name="Default Meeting Time")
    lock_time = models.TimeField(default='17:00', verbose_name="Clinical Edit Lock Deadline")
    notes = models.TextField(blank=True, null=True, verbose_name="Schedule Notes")
    is_active = models.BooleanField(default=True)
    last_modified_by = models.CharField(max_length=100, blank=True, null=True)
    last_modified_on = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'tblMDTDefaultSchedule'
        verbose_name = "MDT Default Schedule"

    def __str__(self):
        t_str = self.meeting_time.strftime('%H:%M') if hasattr(self.meeting_time, 'strftime') else str(self.meeting_time)
        return f"{self.get_day_of_week_display()} at {t_str}"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(
            pk=1,
            defaults={'name': 'Standard Weekly MDT', 'day_of_week': 3, 'meeting_time': '17:00', 'lock_time': '17:00'}
        )
        return obj

    @classmethod
    def get_default_day(cls):
        sched = cls.objects.filter(is_active=True).first()
        return sched.day_of_week if sched else 3  # Default to 3 (Thursday)

    @classmethod
    def get_lock_time(cls):
        """Returns configured lock deadline as datetime.time (defaults to 17:00)."""
        sched = cls.objects.filter(is_active=True).first()
        raw = sched.lock_time if sched else None
        if isinstance(raw, time):
            return raw
        if isinstance(raw, str):
            for fmt in ('%H:%M:%S', '%H:%M'):
                try:
                    return datetime.strptime(raw.strip(), fmt).time()
                except ValueError:
                    continue
        return time(17, 0, 0)


def get_next_mdt_date(ref_date=None):
    """
    Computes default MDT date:
    - Default day is next Thursday (or today if today is Thursday).
    - If configured by Admin in MDTDefaultSchedule, uses the admin-configured day of week.
    """
    today = ref_date or timezone.localdate()
    target_day = MDTDefaultSchedule.get_default_day()
    days_ahead = (target_day - today.weekday()) % 7
    return today + timedelta(days=days_ahead)


# ==========================================
# 2D. Database Backup & Archive Configuration
# ==========================================

class BackupSetting(models.Model):
    """
    Stores system backup configuration managed by Administrator.
    Supports dual backup folders (primary + optional secondary) and scheduled daily/weekly backups.
    """
    SCHEDULE_FREQUENCY_CHOICES = [
        ('manual', 'Manual Only'),
        ('daily', 'Daily'),
        ('weekly', 'Weekly'),
    ]
    WEEKDAY_CHOICES = [
        (0, 'Monday'),
        (1, 'Tuesday'),
        (2, 'Wednesday'),
        (3, 'Thursday'),
        (4, 'Friday'),
        (5, 'Saturday'),
        (6, 'Sunday'),
    ]

    backup_directory = models.CharField(
        max_length=500,
        default='',
        blank=True,
        verbose_name="Designated Primary Backup Folder"
    )
    secondary_backup_directory = models.CharField(
        max_length=500,
        default='',
        blank=True,
        verbose_name="Designated Secondary Backup Folder"
    )
    schedule_frequency = models.CharField(
        max_length=20,
        choices=SCHEDULE_FREQUENCY_CHOICES,
        default='manual',
        verbose_name="Automated Backup Frequency"
    )
    schedule_time = models.TimeField(
        default='22:00',
        verbose_name="Scheduled Backup Time"
    )
    schedule_weekday = models.IntegerField(
        choices=WEEKDAY_CHOICES,
        default=6,
        verbose_name="Weekly Backup Day"
    )
    last_scheduled_backup_at = models.DateTimeField(null=True, blank=True)
    include_media = models.BooleanField(
        default=True,
        verbose_name="Include Uploaded Attachments & Scans in Backup"
    )
    auto_backup_on_mdt_finalization = models.BooleanField(
        default=True,
        verbose_name="Automatic Backup when an MDT is Finalized"
    )
    last_backup_at = models.DateTimeField(null=True, blank=True)
    last_backup_file = models.CharField(max_length=500, blank=True, null=True)
    last_backup_size_bytes = models.BigIntegerField(default=0)
    last_modified_by = models.CharField(max_length=100, blank=True, null=True)
    last_modified_on = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'tblBackupSetting'
        verbose_name = "Backup Configuration"

    def __str__(self):
        return f"Backup Directory: {self.get_active_directory()}"

    def get_active_directory(self):
        if self.backup_directory and self.backup_directory.strip():
            return self.backup_directory.strip()
        from django.conf import settings
        return str(settings.BASE_DIR / 'backups')

    def get_secondary_directory(self):
        sec = (self.secondary_backup_directory or '').strip()
        return sec or None

    def get_target_directories(self):
        """Returns deduplicated ordered list of active backup folders (Primary, plus Secondary if set)."""
        dirs = [self.get_active_directory()]
        seen = {os.path.normcase(os.path.realpath(dirs[0]))}
        sec = self.get_secondary_directory()
        if sec:
            norm_sec = os.path.normcase(os.path.realpath(sec))
            if norm_sec not in seen:
                dirs.append(sec)
                seen.add(norm_sec)
        return dirs

    @classmethod
    def get_settings(cls):
        from django.conf import settings
        default_dir = str(settings.BASE_DIR / 'backups')
        obj, created = cls.objects.get_or_create(
            pk=1,
            defaults={'backup_directory': default_dir, 'include_media': True}
        )
        if not obj.backup_directory:
            obj.backup_directory = default_dir
            obj.save(update_fields=['backup_directory'])
        return obj


# ==========================================
# 3. Clinical Presentation / Episode Entity
# ==========================================

class ClinicalDetails(models.Model):
    STATUS_CHOICES = [
        ('Draft', 'Draft'),
        ('Scheduled', 'Scheduled'),
        ('Approved', 'Approved'),
    ]
    DIAGNOSIS_CERTAINTY_CHOICES = [
        ('Provisional', 'Provisional'),
        ('Final', 'Final'),
    ]
    DISCUSSION_CHOICES = [
        ('Initial Staging', 'Initial Staging & Treatment Planning'),
        ('Response Assessment', 'Response Assessment (Post-Neoadjuvant)'),
        ('Surgical Planning', 'Surgical Planning & Resectability'),
        ('Radiotherapy Planning', 'Radiotherapy Planning'),
        ('Recurrence/Progression', 'Disease Recurrence / Progression'),
        ('Palliative/Supportive', 'Palliative & Supportive Care'),
        ('Other', 'Other Discussion'),
    ]

    clinical_id = models.AutoField(primary_key=True)
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='clinical_episodes')
    mdt_id = models.CharField(max_length=50, blank=True, null=True, unique=True, verbose_name="MDT ID")
    
    height = models.FloatField(null=True, blank=True, verbose_name="Height (cm)")
    weight = models.FloatField(null=True, blank=True, verbose_name="Weight (kg)")
    examination_date = models.DateField(null=True, blank=True, verbose_name="Date of Examination")
    stage = models.CharField(max_length=100, blank=True, null=True)
    presenting_complaints = models.TextField(blank=True, null=True, verbose_name="Presenting Complaints")
    examination_findings = models.TextField(blank=True, null=True, verbose_name="Examination Findings")
    prev_tx_history = models.TextField(blank=True, null=True, verbose_name="Previous Treatment Details")
    disease_category = models.ForeignKey(DiseaseCategory, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Disease Category", related_name='clinical_episodes')
    diagnosis = models.CharField(max_length=255, blank=True, null=True, verbose_name="Episode Diagnosis")
    diagnosis_certainty = models.CharField(
        max_length=20, choices=DIAGNOSIS_CERTAINTY_CHOICES, default='Provisional', verbose_name="Diagnosis Status"
    )
    diagnosis_ref = models.ForeignKey(Diagnosis, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Linked Diagnosis", related_name='clinical_episodes')
    secondary_diagnoses = models.TextField(blank=True, null=True, verbose_name="Additional / Secondary Diagnoses")
    additional_diagnoses = models.JSONField(default=list, blank=True, verbose_name="Additional Diagnoses (Structured)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Draft')
    
    discussion_purpose = models.ForeignKey(DiscussionPurpose, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="MDT Discussion Purpose", related_name='clinical_episodes')
    discussion_purposes = models.ManyToManyField(DiscussionPurpose, blank=True, verbose_name="MDT Discussion Purposes", related_name='clinical_episodes_multi')
    discussion_category = models.CharField(max_length=100, blank=True, null=True, verbose_name="Legacy Discussion Category")
    mdt_discussion_for = models.TextField(blank=True, null=True, verbose_name="Specific Clinical Questions for MDT Panel")
    date_mdt_planned = models.DateField(null=True, blank=True, verbose_name="Planned MDT Date")
    
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)
    approved_by = models.CharField(max_length=100, blank=True, null=True)
    approved_on = models.DateTimeField(null=True, blank=True)
    reschedule_reason = models.TextField(blank=True, null=True, verbose_name="Last Reschedule Reason")
    last_rescheduled_by = models.CharField(max_length=100, blank=True, null=True)
    last_rescheduled_on = models.DateTimeField(null=True, blank=True)
    soft_deleted = models.BooleanField(default=False, db_index=True)
    deleted_by = models.CharField(max_length=100, blank=True, null=True)
    deleted_on = models.DateTimeField(null=True, blank=True)
    deletion_reason = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-clinical_id']

    def __str__(self):
        return f"Clinical #{self.clinical_id} - {self.patient.name} ({self.status})"

    def save(self, *args, **kwargs):
        if self.diagnosis:
            self.diagnosis = format_title_case(self.diagnosis)
        if self.secondary_diagnoses:
            self.secondary_diagnoses = format_title_case(self.secondary_diagnoses)
        if isinstance(self.additional_diagnoses, list):
            normalized_add = []
            for entry in self.additional_diagnoses:
                if isinstance(entry, dict):
                    item = dict(entry)
                    if item.get('diagnosis'):
                        item['diagnosis'] = format_title_case(str(item['diagnosis']))
                    normalized_add.append(item)
                else:
                    normalized_add.append(entry)
            self.additional_diagnoses = normalized_add
        super().save(*args, **kwargs)

    @staticmethod
    def _normalize_certainty(value):
        return 'Final' if str(value or '').strip().lower() == 'final' else 'Provisional'

    def get_additional_diagnoses_list(self):
        """
        Returns structured additional diagnoses [{'diagnosis': ..., 'certainty': 'Provisional'|'Final'}].
        Falls back cleanly to legacy semicolon/newline-separated secondary_diagnoses text.
        """
        items = []
        raw_list = self.additional_diagnoses if isinstance(self.additional_diagnoses, list) else []
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            text = str(entry.get('diagnosis') or '').strip()
            if not text:
                continue
            items.append({
                'diagnosis': text,
                'certainty': self._normalize_certainty(entry.get('certainty')),
            })
        if items:
            return items

        legacy = (self.secondary_diagnoses or '').strip()
        if not legacy:
            return []
        for part in [p.strip() for chunk in legacy.splitlines() for p in chunk.split(';') if p.strip()]:
            cert = 'Provisional'
            lower_part = part.lower()
            if lower_part.endswith('(final)'):
                cert = 'Final'
                part = part[:-7].strip()
            elif lower_part.endswith('(provisional)'):
                cert = 'Provisional'
                part = part[:-13].strip()
            if part:
                items.append({'diagnosis': format_title_case(part), 'certainty': cert})
        return items

    def get_selected_purposes(self):
        if self.pk:
            multi = list(self.discussion_purposes.order_by('display_order', 'name'))
            if multi:
                return multi
        if self.discussion_purpose:
            return [self.discussion_purpose]
        return []

    def get_selected_purpose_ids(self):
        return [p.purpose_id for p in self.get_selected_purposes()]

    @property
    def discussion_purpose_display(self):
        selected = self.get_selected_purposes()
        if selected:
            return ", ".join(p.name for p in selected)
        return self.discussion_category or ""

    @property
    def bsa(self):
        """Mosteller Formula for BSA (m2): sqrt((height * weight) / 3600)"""
        if self.height and self.weight and self.height > 0 and self.weight > 0:
            return round(math.sqrt((self.height * self.weight) / 3600.0), 2)
        return None

    @property
    def bmi(self):
        """Body Mass Index (kg/m2)"""
        if self.height and self.weight and self.height > 0 and self.weight > 0:
            h_meters = self.height / 100.0
            return round(self.weight / (h_meters ** 2), 1)
        return None

    @property
    def is_approved(self):
        return self.status in ['Approved', 'Scheduled']

    @property
    def is_scheduled(self):
        return (self.status in ['Scheduled', 'Approved']) and bool(self.date_mdt_planned)

    @property
    def is_locked_1700(self):
        """
        True if date_mdt_planned is scheduled and current local time has passed
        the configured MDTDefaultSchedule.lock_time on that date.
        """
        if not self.date_mdt_planned or self.status == 'Draft':
            return False
        lock_t = MDTDefaultSchedule.get_lock_time()
        tz = timezone.get_current_timezone()
        deadline = timezone.make_aware(
            datetime.combine(self.date_mdt_planned, lock_t),
            tz
        )
        return timezone.localtime() > deadline

    @property
    def is_finalized(self):
        """Returns True if the MDT consensus has been approved/finalized."""
        if self.status == 'Approved':
            return True
        if hasattr(self, 'consensus') and self.consensus and self.consensus.status == 'Approved':
            return True
        return False

    def get_lock_status(self, user=None):
        """
        Institutional MDT Lock Status:
        - If MDT is finalized / approved: Clinical details are non-editable (locked).
        - Once scheduled, clinical details remain editable until MDTDefaultSchedule.lock_time
          on date_mdt_planned.
        - After the deadline, it becomes non-editable for clinical roles (Consultant, SubAdmin, Resident);
          only Admin can edit directly, or Consultant/Resident/SubAdmin may reschedule with a mandatory reason.
        """
        from .permissions import is_admin as check_is_admin
        user_is_admin = check_is_admin(user)
        lock_t = MDTDefaultSchedule.get_lock_time()
        lock_str = lock_t.strftime('%H:%M')

        # 1. Finalized MDT is strictly locked and cannot show as editable
        if self.is_finalized:
            return {
                'is_scheduled': True,
                'is_locked': True,
                'is_finalized': True,
                'is_admin': user_is_admin,
                'can_edit': False,
                'deadline_passed': True,
                'deadline': None,
                'lock_time_str': lock_str,
                'badge_text': 'MDT Finalized (Locked)',
                'badge_class': 'bg-success text-white',
            }

        # 2. Draft cases
        if not self.date_mdt_planned or self.status == 'Draft':
            return {
                'is_scheduled': False,
                'is_locked': False,
                'is_finalized': False,
                'is_admin': user_is_admin,
                'can_edit': True,
                'deadline_passed': False,
                'deadline': None,
                'lock_time_str': lock_str,
                'badge_text': 'Draft',
                'badge_class': 'badge-draft',
            }

        tz = timezone.get_current_timezone()
        deadline = timezone.make_aware(
            datetime.combine(self.date_mdt_planned, lock_t),
            tz
        )
        now = timezone.localtime()
        deadline_passed = now > deadline

        if deadline_passed:
            can_edit = user_is_admin
            is_locked = not user_is_admin
            badge_text = f'Locked ({lock_str} passed)'
            badge_class = 'bg-danger text-white'
        else:
            can_edit = True
            is_locked = False
            badge_text = f'Scheduled (Editable till {self.date_mdt_planned.strftime("%d-%b")} {lock_str})'
            badge_class = 'bg-primary text-white'

        return {
            'is_scheduled': True,
            'is_locked': is_locked,
            'is_finalized': False,
            'is_admin': user_is_admin,
            'can_edit': can_edit,
            'deadline_passed': deadline_passed,
            'deadline': deadline,
            'lock_time_str': lock_str,
            'badge_text': badge_text,
            'badge_class': badge_class,
        }


# ==========================================
# 4. MDT Consensus Entity
# ==========================================

class MDTConsensus(models.Model):
    STATUS_CHOICES = [
        ('Draft', 'Draft'),
        ('Scheduled', 'Scheduled'),
        ('Approved', 'Approved'),
    ]
    DIAGNOSIS_CERTAINTY_CHOICES = [
        ('Provisional', 'Provisional'),
        ('Final', 'Final'),
    ]

    consensus_id = models.AutoField(primary_key=True)
    clinical_details = models.OneToOneField(ClinicalDetails, on_delete=models.CASCADE, related_name='consensus')
    mdt_id = models.CharField(max_length=50, blank=True, null=True, verbose_name="MDT ID")
    
    date_mdt_conducted = models.DateField(null=True, blank=True, verbose_name="Date MDT Conducted")
    mdt_discussion = models.TextField(blank=True, null=True, verbose_name="MDT Discussion")
    consensus = models.TextField(blank=True, null=True, verbose_name="MDT Consensus")
    followup_actions = models.TextField(blank=True, null=True, verbose_name="Follow-up Actions")
    attendees = models.TextField(blank=True, null=True, verbose_name="Participating Specialists / Attendees",
                                 help_text="Specialists present: Med Onc, Surg Onc, Rad Onc, Path, Rad")
    attendee_users = models.ManyToManyField(User, blank=True, related_name='attended_mdts',
                                            verbose_name="Selected Attending Clinicians")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Draft')
    
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)
    approved_by = models.CharField(max_length=100, blank=True, null=True)
    approved_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-consensus_id']

    def __str__(self):
        return f"Consensus for MDT: {self.mdt_id or self.clinical_details.clinical_id} ({self.status})"

    @property
    def is_approved(self):
        return self.status == 'Approved'

    def get_quorum_analysis(self):
        """
        Evaluates representation of core multidisciplinary specialties from structured
        selected attendee_users (using UserProfile.department) and strict word-boundary
        matching on legacy attendees text.
        """
        dept_texts = []
        if self.pk:
            for u in self.attendee_users.select_related('profile__department').all():
                prof = getattr(u, 'profile', None)
                if prof and prof.department and prof.department.name:
                    dept_texts.append(prof.department.name.lower())

        raw_text = (self.attendees or '').lower()
        combined_sources = " | ".join(dept_texts + ([raw_text] if raw_text else []))

        def _has_specialty(patterns):
            return any(re.search(pat, combined_sources) for pat in patterns)

        specialties = {
            'med_onc': {
                'name': 'Medical / Paediatric Oncology',
                'short': 'Med Onc',
                'present': _has_specialty([
                    r'\bmed(?:ical)?\s*onc(?:ology|ologist)?\b',
                    r'\bpa?ed(?:iatric)?\s*onc(?:ology|ologist)?\b',
                    r'\bha?emat(?:ology|o-oncology)\b',
                ]),
                'icon': 'bi-capsule'
            },
            'rad_onc': {
                'name': 'Radiation Oncology',
                'short': 'Rad Onc',
                'present': _has_specialty([
                    r'\brad(?:iation)?\s*onc(?:ology|ologist)?\b',
                    r'\bradiotherapy\b',
                ]),
                'icon': 'bi-radioactive'
            },
            'surg_onc': {
                'name': 'Surgical Oncology / Paediatric Surgery',
                'short': 'Surg Onc',
                'present': _has_specialty([
                    r'\bsurg(?:ical)?\s*onc(?:ology|ologist)?\b',
                    r'\bpa?ed(?:iatric)?\s*surg(?:ery|eon)?\b',
                    r'\bsurgery\b',
                    r'\bsurgeon\b',
                ]),
                'icon': 'bi-scissors'
            },
            'pathology': {
                'name': 'Pathology / Lab Medicine',
                'short': 'Pathology',
                'present': _has_specialty([
                    r'\bpatholog(?:y|ist)\b',
                    r'\bhistopath(?:ology|ologist)?\b',
                    r'\bcytopath(?:ology|ologist)?\b',
                    r'\blab(?:oratory)?\s*medicine\b',
                    r'\((?:path)\)',
                ]),
                'icon': 'bi-eyedropper'
            },
            'radiology': {
                'name': 'Radiology / Imaging',
                'short': 'Radiology',
                'present': _has_specialty([
                    r'\bradiolog(?:y|ist)\b',
                    r'\bdiagnostic\s*imaging\b',
                    r'\binterventional\s*radiology\b',
                    r'\bnuclear\s*medicine\b',
                    r'\((?:rad|radiology)\)',
                ]),
                'icon': 'bi-camera'
            },
        }
        present_count = sum(1 for s in specialties.values() if s['present'])
        quorum_met = present_count >= 3
        present_names = [s['short'] for s in specialties.values() if s['present']]
        missing_names = [s['short'] for s in specialties.values() if not s['present']]
        return {
            'specialties': specialties,
            'present_count': present_count,
            'total_count': len(specialties),
            'quorum_met': quorum_met,
            'present_names': present_names,
            'missing_names': missing_names,
            'status_label': f"Quorum Met ({present_count}/5 Specialties)" if quorum_met else f"Quorum Incomplete ({present_count}/5 Specialties)"
        }


class MDTConsensusVersion(models.Model):
    """
    Immutable revision snapshot captured whenever an Admin modifies an Approved MDTConsensus.
    Stores full before/after payloads and changed fields for medico-legal traceability.
    """
    consensus = models.ForeignKey(MDTConsensus, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveIntegerField(default=1)
    edited_by = models.CharField(max_length=100)
    edited_on = models.DateTimeField(default=timezone.now)
    edit_reason = models.TextField(blank=True, null=True)
    previous_data = models.JSONField(default=dict)
    new_data = models.JSONField(default=dict)
    changed_fields = models.JSONField(default=list)

    class Meta:
        ordering = ['-version_number', '-edited_on']

    def __str__(self):
        return f"Consensus #{self.consensus_id} v{self.version_number} by {self.edited_by}"


# ==========================================
# 5. Diagnostic Investigation Sub-Entities
# ==========================================

class InvestigationProvenanceMixin(models.Model):
    """Shared provenance & Human-in-the-Loop confirmation metadata for investigations."""

    DATA_SOURCE_CHOICES = [
        ('manual', 'Manual Entry (M)'),
        ('ai', 'AI Generated (AI)'),
        ('in_house', 'In-House Lab / HIS (IH)'),
    ]

    data_source = models.CharField(
        max_length=20,
        choices=DATA_SOURCE_CHOICES,
        default='manual',
        verbose_name="Data Provenance Source",
    )
    is_human_confirmed = models.BooleanField(
        default=False,
        verbose_name="Human Confirmed (HC)",
    )
    confirmed_by = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name="Confirmed By",
    )
    confirmed_on = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Confirmed On",
    )
    source_report = models.ForeignKey(
        'PatientReport',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name="Source Uploaded Report",
    )
    ai_metadata = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="AI Provenance & Evidence Metadata",
    )

    class Meta:
        abstract = True

    @property
    def provenance_badge(self):
        """Return badge code (HC, AI, IH, M), variant class, and hover tooltip."""
        meta = self.ai_metadata if isinstance(self.ai_metadata, dict) else {}
        doc_title = meta.get('source_report_title') or (
            self.source_report.title if getattr(self, 'source_report_id', None) else ''
        )
        model_label = meta.get('model_name') or meta.get('schema_code') or ''
        entered_dt = (
            timezone.localtime(self.entered_on).strftime("%d-%b-%Y %H:%M")
            if self.entered_on
            else ""
        )

        if self.is_human_confirmed:
            conf_dt = (
                timezone.localtime(self.confirmed_on).strftime("%d-%b-%Y %H:%M")
                if self.confirmed_on
                else entered_dt
            )
            who = self.confirmed_by or self.entered_by or "Clinician"
            origin = (
                "In-House Lab"
                if self.data_source == 'in_house'
                else ("AI-assisted" if self.data_source == 'ai' else "Clinician")
            )
            parts = [f"Human Confirmed ({origin}) by {who}"]
            if conf_dt:
                parts.append(f"on {conf_dt}")
            if doc_title:
                parts.append(f"• Source: {doc_title}")
            return {
                'code': 'HC',
                'variant': 'hc',
                'label': 'Human Confirmed',
                'tooltip': " ".join(parts),
            }

        if self.data_source == 'ai':
            parts = ["AI Generated (Pending Human Confirmation)"]
            if model_label:
                parts.append(f"via {model_label}")
            if doc_title:
                parts.append(f"from '{doc_title}'")
            if entered_dt:
                parts.append(f"on {entered_dt}")
            parts.append("• Click Confirm to mark Human Confirmed (HC).")
            return {
                'code': 'AI',
                'variant': 'ai',
                'label': 'AI Generated',
                'tooltip': " ".join(parts),
            }

        if self.data_source == 'in_house':
            acc = meta.get('accession_no') or getattr(self, 'lab_reference_no', '') or ''
            parts = ["In-House Lab / HIS Import"]
            if acc:
                parts.append(f"(Ref: {acc})")
            if entered_dt:
                parts.append(f"on {entered_dt}")
            return {
                'code': 'IH',
                'variant': 'ih',
                'label': 'In-House Lab / HIS',
                'tooltip': " ".join(parts),
            }

        who = self.entered_by or "Clinician"
        tip = f"Manually entered by {who}" + (f" on {entered_dt}" if entered_dt else "")
        return {
            'code': 'M',
            'variant': 'm',
            'label': 'Manual Entry',
            'tooltip': tip,
        }


class BloodInvestigation(InvestigationProvenanceMixin, models.Model):
    clinical_details = models.ForeignKey(ClinicalDetails, on_delete=models.CASCADE, related_name='blood_tests')
    test_date = models.DateField(verbose_name="Test Date")
    specimen_type = models.ForeignKey(BloodSpecimenType, on_delete=models.PROTECT, verbose_name="Specimen / Test Type")
    details = models.TextField(verbose_name="Details / Findings")
    impression = models.TextField(blank=True, null=True, verbose_name="Impression / Summary")
    attachment = models.FileField(upload_to='investigations/blood/', null=True, blank=True, verbose_name="Report PDF/File")
    linked_to_mdt = models.BooleanField(default=True)
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['test_date', 'id']

    def __str__(self):
        return f"Blood: {self.specimen_type} ({self.test_date})"


class ImagingInvestigation(InvestigationProvenanceMixin, models.Model):
    clinical_details = models.ForeignKey(ClinicalDetails, on_delete=models.CASCADE, related_name='imaging_tests')
    imaging_date = models.DateField(verbose_name="Imaging Date")
    imaging_type = models.ForeignKey(ImagingType, on_delete=models.PROTECT, verbose_name="Modality")
    site = models.ForeignKey(ImagingSite, on_delete=models.PROTECT, verbose_name="Anatomical Site")
    context = models.CharField(max_length=120, blank=True, default='', verbose_name="Clinical Context")
    details = models.TextField(verbose_name="Radiology Findings")
    impression = models.TextField(default='', verbose_name="Overall Imaging Impression / Conclusion")
    attachment = models.FileField(upload_to='investigations/imaging/', null=True, blank=True, verbose_name="Imaging / Report File")
    linked_to_mdt = models.BooleanField(default=True)
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['imaging_date', 'id']

    def __str__(self):
        return f"Imaging: {self.imaging_type} - {self.site} ({self.imaging_date})"


class PathologyInvestigation(InvestigationProvenanceMixin, models.Model):
    clinical_details = models.ForeignKey(ClinicalDetails, on_delete=models.CASCADE, related_name='pathology_tests')
    path_date = models.DateField(verbose_name="Report Date")
    lab_reference_no = models.CharField(max_length=100, blank=True, null=True, verbose_name="Biopsy / Lab Ref No")
    specimen_type = models.ForeignKey(PathologySpecimenType, on_delete=models.PROTECT, verbose_name="Specimen Type")
    site_of_biopsy = models.CharField(max_length=255, blank=True, null=True, verbose_name="Site of Biopsy")
    details = models.TextField(verbose_name="Microscopic & Gross Findings")
    impression = models.TextField(blank=True, null=True, verbose_name="Histopathological Diagnosis / Impression")
    attachment = models.FileField(upload_to='investigations/pathology/', null=True, blank=True, verbose_name="Pathology Report File")
    linked_to_mdt = models.BooleanField(default=True)
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['path_date', 'id']

    def __str__(self):
        return f"Pathology: {self.specimen_type} ({self.path_date})"


class MolecularInvestigation(InvestigationProvenanceMixin, models.Model):
    clinical_details = models.ForeignKey(ClinicalDetails, on_delete=models.CASCADE, related_name='molecular_tests')
    test_date = models.DateField(verbose_name="Test Date")
    test_type = models.ForeignKey(MolecularTestType, on_delete=models.PROTECT, verbose_name="Molecular Test Type")
    lab_reference_no = models.CharField(max_length=100, blank=True, null=True, verbose_name="Lab Ref No")
    details = models.TextField(verbose_name="Genomic / Molecular Findings")
    impression = models.TextField(blank=True, null=True, verbose_name="Molecular Interpretation / Targetable Alterations")
    attachment = models.FileField(upload_to='investigations/molecular/', null=True, blank=True, verbose_name="Molecular Report File")
    linked_to_mdt = models.BooleanField(default=True)
    entered_by = models.CharField(max_length=100, blank=True, null=True)
    entered_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['test_date', 'id']

    def __str__(self):
        return f"Molecular: {self.test_type} ({self.test_date})"


class PatientReport(models.Model):
    """
    Uploaded prior patient documents (Discharge Summary, Blood, Imaging, Pathology, etc.)
    submitted during registration or inside investigations, with AI OCR/parsing readiness metadata.
    """
    OCR_STATUS_CHOICES = [
        ('pending', 'Pending AI Parsing'),
        ('ready', 'Queued for OCR / AI'),
        ('parsed', 'Parsed to Investigations'),
        ('manual', 'Reviewed Manually'),
    ]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='uploaded_reports')
    clinical_details = models.ForeignKey(
        ClinicalDetails, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='uploaded_reports'
    )
    report_type = models.ForeignKey(
        ReportType, on_delete=models.PROTECT, related_name='reports', verbose_name="Report Type"
    )
    title = models.CharField(max_length=200, verbose_name="Document / File Name")
    file = models.FileField(upload_to='patient_reports/%Y/%m/', verbose_name="Uploaded Report File")
    original_filename = models.CharField(max_length=255, blank=True, default='')
    file_size_bytes = models.PositiveIntegerField(default=0)
    mime_type = models.CharField(max_length=80, blank=True, default='')
    notes = models.TextField(blank=True, default='', verbose_name="Report Notes / Summary")
    ocr_status = models.CharField(max_length=20, choices=OCR_STATUS_CHOICES, default='pending')
    extracted_text = models.TextField(blank=True, default='')
    parsed_payload = models.JSONField(default=dict, blank=True)
    soft_deleted = models.BooleanField(default=False, db_index=True)
    uploaded_by = models.CharField(max_length=100, blank=True, default='')
    uploaded_on = models.DateTimeField(auto_now_add=True)
    last_edited_by = models.CharField(max_length=100, blank=True, default='')
    last_edited_on = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['report_type__display_order', 'report_type__name', '-uploaded_on']

    def __str__(self):
        return f"{self.title} ({self.report_type.name})"

    @property
    def is_image(self):
        return bool(self.file and self.file.name.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')))

    @property
    def is_pdf(self):
        return bool(self.file and self.file.name.lower().endswith('.pdf'))

    @property
    def file_size_display(self):
        if not self.file_size_bytes:
            return "—"
        if self.file_size_bytes >= 1024 * 1024:
            return f"{self.file_size_bytes / (1024 * 1024):.2f} MB"
        return f"{max(1, round(self.file_size_bytes / 1024))} KB"


class ClinicalPhoto(models.Model):
    """Clinical examination photographs attached to a presentation's examination findings."""
    clinical_details = models.ForeignKey(ClinicalDetails, on_delete=models.CASCADE, related_name='clinical_photos')
    image = models.ImageField(upload_to='clinical_photos/%Y/%m/', verbose_name="Clinical Examination Photograph")
    caption = models.CharField(max_length=200, blank=True, default='', verbose_name="Caption / Anatomical Label")
    original_filename = models.CharField(max_length=255, blank=True, default='')
    file_size_bytes = models.PositiveIntegerField(default=0)
    soft_deleted = models.BooleanField(default=False, db_index=True)
    uploaded_by = models.CharField(max_length=100, blank=True, default='')
    uploaded_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-uploaded_on', 'id']

    def __str__(self):
        return self.caption or self.original_filename or f"Clinical Photo #{self.id}"

    @property
    def file_size_display(self):
        if not self.file_size_bytes:
            return "—"
        if self.file_size_bytes >= 1024 * 1024:
            return f"{self.file_size_bytes / (1024 * 1024):.2f} MB"
        return f"{max(1, round(self.file_size_bytes / 1024))} KB"


# ==========================================
# 6. Audit Trail & Sequence Generator
# ==========================================

class AuditLog(models.Model):
    log_id = models.AutoField(primary_key=True)
    timestamp = models.DateTimeField(default=timezone.now)
    username = models.CharField(max_length=50)
    full_name = models.CharField(max_length=100, blank=True, null=True)
    action = models.CharField(max_length=50)
    table_affected = models.CharField(max_length=50)
    record_ref = models.CharField(max_length=255)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"[{self.timestamp.strftime('%Y-%m-%d %H:%M')}] {self.username}: {self.action} on {self.table_affected} ({self.record_ref})"


class MDTYearSequence(models.Model):
    year = models.PositiveIntegerField(unique=True)
    last_seq = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"Year {self.year}: Last Seq {self.last_seq}"


class FieldValidationConfig(models.Model):
    """
    Administrator-configurable character length and format validation rules
    for patient registration fields (e.g. 'mr_no', 'phone_no').
    """
    VALIDATION_MODE_CHOICES = [
        ('exact', 'Exact character length (e.g. exactly 11 digits)'),
        ('range', 'Length range (minimum and maximum characters)'),
        ('any', 'Any length (no character count restriction)'),
    ]

    field_name = models.CharField(max_length=50, unique=True, help_text="Field identifier (e.g. 'mr_no', 'phone_no')")
    field_label = models.CharField(max_length=100)
    validation_mode = models.CharField(max_length=20, choices=VALIDATION_MODE_CHOICES, default='range')
    exact_length = models.PositiveIntegerField(null=True, blank=True, help_text="Required length when mode is 'exact'")
    min_length = models.PositiveIntegerField(null=True, blank=True, default=4, help_text="Minimum length when mode is 'range'")
    max_length = models.PositiveIntegerField(null=True, blank=True, default=20, help_text="Maximum length when mode is 'range'")
    numeric_only = models.BooleanField(default=False, help_text="If True, only digits (0-9) are allowed")
    allow_blank = models.BooleanField(default=False, help_text="Whether this field can be left empty")
    custom_regex = models.CharField(max_length=255, blank=True, null=True, help_text="Optional custom regular expression")
    custom_error_message = models.CharField(max_length=255, blank=True, null=True, help_text="Custom failure message shown to users")
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['field_name']

    def __str__(self):
        return f"Validation: {self.field_label} ({self.validation_mode})"
