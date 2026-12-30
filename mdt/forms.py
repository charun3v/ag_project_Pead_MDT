from django import forms
from django.core.exceptions import ValidationError
from .text_utils import format_title_case
from .validators import validate_field_value
from .models import (
    Patient, ClinicalDetails, MDTConsensus, MDTDefaultSchedule,
    BloodInvestigation, ImagingInvestigation, PathologyInvestigation, MolecularInvestigation,
    State, District, PrimarySite, BloodSpecimenType, ImagingType, ImagingSite,
    PathologySpecimenType, MolecularTestType, UserProfile, DiscussionPurpose,
    DiseaseCategory, Institution
)
from django.contrib.auth.models import User


class PatientForm(forms.ModelForm):
    """
    Front-desk patient demographic and intake form.
    Captures patient identifiers, demographics, and contact details.
    Oncologic diagnostic/staging details are entered by the oncology team in clinical presentations.
    """
    class Meta:
        model = Patient
        fields = [
            'mr_no', 'name', 'sex', 'date_of_birth',
            'phone', 'phone_alternate', 'address',
            'country', 'state', 'district', 'pincode', 'digipin',
            'notes'
        ]
        widgets = {
            'mr_no': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'e.g. MR00123'}),
            'name': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Full Patient Name', 'data-title-case': 'true'}),
            'sex': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'date_of_birth': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date', 'id': 'id_dob'}),
            'phone': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Primary Phone'}),
            'phone_alternate': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Alternate Phone'}),
            'address': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Residential Address'}),
            'country': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'id': 'id_country'}),
            'state': forms.Select(attrs={'class': 'form-select form-select-sm', 'id': 'id_state'}),
            'district': forms.Select(attrs={'class': 'form-select form-select-sm', 'id': 'id_district'}),
            'pincode': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'PIN Code'}),
            'digipin': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Digipin if available'}),
            'notes': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 2, 'placeholder': 'Clinical or demographic notes...'}),
        }

    def clean_name(self):
        return format_title_case(self.cleaned_data.get('name') or '')

    def clean_mr_no(self):
        val = (self.cleaned_data.get('mr_no') or '').strip()
        ok, err = validate_field_value('mr_no', val)
        if not ok:
            raise ValidationError(err)
        return val

    def clean_phone(self):
        val = (self.cleaned_data.get('phone') or '').strip()
        ok, err = validate_field_value('phone_no', val)
        if not ok:
            raise ValidationError(err)
        return val

    def clean_phone_alternate(self):
        val = (self.cleaned_data.get('phone_alternate') or '').strip()
        if not val:
            return val
        ok, err = validate_field_value('phone_no', val, ignore_blank=True)
        if not ok:
            raise ValidationError(err)
        return val


class ClinicalDetailsForm(forms.ModelForm):
    class Meta:
        model = ClinicalDetails
        fields = [
            'height', 'weight', 'examination_date', 'stage', 'disease_category', 'diagnosis', 'diagnosis_certainty',
            'secondary_diagnoses', 'date_mdt_planned',
            'presenting_complaints', 'examination_findings',
            'prev_tx_history', 'discussion_purpose', 'mdt_discussion_for'
        ]
        widgets = {
            'disease_category': forms.Select(attrs={'class': 'form-select form-select-sm', 'id': 'id_disease_category'}),
            'diagnosis': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Episode Diagnosis (cascades to master on save)', 'data-title-case': 'true'}),
            'diagnosis_certainty': forms.Select(attrs={'class': 'form-select form-select-sm', 'id': 'id_diagnosis_certainty'}),
            'stage': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'e.g. Stage III / High Risk'}),
            'secondary_diagnoses': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 2, 'id': 'id_secondary_diagnoses', 'placeholder': 'Additional or secondary diagnoses (e.g. metastasis, concurrent condition)...', 'data-title-case': 'true'}),
            'height': forms.NumberInput(attrs={'class': 'form-control form-control-sm', 'step': '0.1', 'id': 'id_height', 'placeholder': 'cm'}),
            'weight': forms.NumberInput(attrs={'class': 'form-control form-control-sm', 'step': '0.1', 'id': 'id_weight', 'placeholder': 'kg'}),
            'examination_date': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control form-control-sm', 'type': 'date', 'id': 'id_examination_date'}),
            'presenting_complaints': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Presenting symptoms, duration, clinical course...'}),
            'examination_findings': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'General vitals, systemic examination and local physical findings...'}),
            'prev_tx_history': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Prior chemotherapy protocols, surgical resections, radiotherapy details, and treatment response...'}),
            'discussion_purpose': forms.Select(attrs={'class': 'form-select form-select-sm', 'id': 'id_discussion_purpose'}),
            'mdt_discussion_for': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Specific clinical questions for the multidisciplinary panel to deliberate...'}),
            'date_mdt_planned': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['disease_category'].queryset = DiseaseCategory.objects.filter(is_active=True).order_by('display_order', 'name')
        self.fields['disease_category'].empty_label = "-- Select Disease Category --"
        self.fields['discussion_purpose'].queryset = DiscussionPurpose.objects.filter(is_active=True).order_by('display_order', 'name')
        self.fields['discussion_purpose'].empty_label = "-- Select MDT Discussion Purpose --"
        self.fields['discussion_purpose'].required = False
        self.fields['diagnosis_certainty'].required = False
        self.fields['examination_date'].required = True
        self.fields['examination_date'].error_messages['required'] = 'Date of Examination is mandatory.'

    def clean_diagnosis(self):
        return format_title_case(self.cleaned_data.get('diagnosis') or '')

    def clean_secondary_diagnoses(self):
        val = self.cleaned_data.get('secondary_diagnoses')
        return format_title_case(val) if val else val

    def clean_diagnosis_certainty(self):
        val = (self.cleaned_data.get('diagnosis_certainty') or '').strip()
        return val if val in {'Provisional', 'Final'} else 'Provisional'

    def clean_height(self):
        h = self.cleaned_data.get('height')
        if h is not None and (h < 30.0 or h > 220.0):
            raise ValidationError("Height must be between 30 cm and 220 cm.")
        return h

    def clean_weight(self):
        w = self.cleaned_data.get('weight')
        if w is not None and (w < 0.5 or w > 200.0):
            raise ValidationError("Weight must be between 0.5 kg and 200 kg.")
        return w


class MDTDefaultScheduleForm(forms.ModelForm):
    class Meta:
        model = MDTDefaultSchedule
        fields = ['day_of_week', 'meeting_time', 'lock_time', 'notes']
        widgets = {
            'day_of_week': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'meeting_time': forms.TimeInput(attrs={'class': 'form-control form-control-sm', 'type': 'time'}),
            'lock_time': forms.TimeInput(attrs={'class': 'form-control form-control-sm', 'type': 'time'}),
            'notes': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 2}),
        }



class MDTConsensusForm(forms.ModelForm):
    class Meta:
        model = MDTConsensus
        fields = [
            'date_mdt_conducted', 'attendees', 'mdt_discussion', 'consensus', 'followup_actions'
        ]
        widgets = {
            'date_mdt_conducted': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
            'attendees': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'e.g. Dr. A (Med Onc), Dr. B (Surg Onc), Dr. C (Rad Onc), Dr. D (Path)'}),
            'mdt_discussion': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 4, 'placeholder': 'Multi-specialty discussion points, opinions and deliberations...'}),
            'consensus': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 4, 'placeholder': 'Agreed multidisciplinary consensus decision...'}),
            'followup_actions': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Next chemo cycle, surgery schedule, radiotherapy, follow-up imaging...'}),
        }


class BloodInvestigationForm(forms.ModelForm):
    class Meta:
        model = BloodInvestigation
        fields = ['test_date', 'specimen_type', 'details', 'impression', 'attachment', 'linked_to_mdt']
        widgets = {
            'test_date': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
            'specimen_type': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'details': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'CBC, LFT, KFT, Tumor markers, Cytology...'}),
            'impression': forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 2, 'placeholder': 'Summary / Impression'}),
            'attachment': forms.FileInput(attrs={'class': 'form-control form-control-sm'}),
            'linked_to_mdt': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['specimen_type'].queryset = BloodSpecimenType.objects.filter(is_active=True).order_by('display_order', 'name')


class ImagingInvestigationForm(forms.ModelForm):
    impression = forms.CharField(
        required=True,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Overall Imaging Impression / Conclusion (Mandatory)'}),
        label="Overall Imaging Impression *"
    )
    details = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Radiology findings, organ-by-organ evaluation, measurements...'}),
        label="Radiology Findings"
    )

    class Meta:
        model = ImagingInvestigation
        fields = ['imaging_date', 'imaging_type', 'site', 'context', 'details', 'impression', 'attachment', 'linked_to_mdt']
        widgets = {
            'imaging_date': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
            'imaging_type': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'site': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'context': forms.TextInput(attrs={
                'class': 'form-control form-control-sm',
                'list': 'imagingContextOptions',
                'placeholder': 'Pre Op, Post-op, Post chemo',
            }),
            'attachment': forms.FileInput(attrs={'class': 'form-control form-control-sm'}),
            'linked_to_mdt': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['imaging_type'].queryset = ImagingType.objects.filter(is_active=True).order_by('display_order', 'name')
        self.fields['site'].queryset = ImagingSite.objects.filter(is_active=True).order_by('display_order', 'name')


class PathologyInvestigationForm(forms.ModelForm):
    impression = forms.CharField(
        required=True,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Histopathological Diagnosis / Overall Impression (Mandatory)'}),
        label="Histopathological Diagnosis *"
    )
    details = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Microscopic examination, IHC markers, margins, gross details...'}),
        label="Microscopic & Gross Findings"
    )

    class Meta:
        model = PathologyInvestigation
        fields = ['path_date', 'lab_reference_no', 'specimen_type', 'site_of_biopsy', 'details', 'impression', 'attachment', 'linked_to_mdt']
        widgets = {
            'path_date': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
            'lab_reference_no': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Biopsy / Block No'}),
            'specimen_type': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'site_of_biopsy': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Biopsy Anatomical Site'}),
            'attachment': forms.FileInput(attrs={'class': 'form-control form-control-sm'}),
            'linked_to_mdt': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['specimen_type'].queryset = PathologySpecimenType.objects.filter(is_active=True).order_by('display_order', 'name')


class MolecularInvestigationForm(forms.ModelForm):
    impression = forms.CharField(
        required=True,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Biomarker Impression / Targetable Alterations (Mandatory)'}),
        label="Molecular Interpretation *"
    )
    details = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control form-control-sm', 'rows': 3, 'placeholder': 'Specific translocations (EWSR1, MYCN, ALK), NGS mutations, cytogenetics...'}),
        label="Genomic / Molecular Findings"
    )

    class Meta:
        model = MolecularInvestigation
        fields = ['test_date', 'test_type', 'lab_reference_no', 'details', 'impression', 'attachment', 'linked_to_mdt']
        widgets = {
            'test_date': forms.DateInput(attrs={'class': 'form-control form-control-sm', 'type': 'date'}),
            'test_type': forms.Select(attrs={'class': 'form-select form-select-sm'}),
            'lab_reference_no': forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Lab / Panel Ref No'}),
            'attachment': forms.FileInput(attrs={'class': 'form-control form-control-sm'}),
            'linked_to_mdt': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['test_type'].queryset = MolecularTestType.objects.filter(is_active=True).order_by('display_order', 'name')
