"""Tests for Pead MDT <-> AI-CDIS fail-open integration, split-screen endpoints, and provenance badges."""

import shutil
import tempfile
from datetime import date
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from ai_cdis_client import AICDISUnavailableError
from mdt.models import (
    AuditLog,
    BloodInvestigation,
    BloodSpecimenType,
    ClinicalDetails,
    District,
    Patient,
    PatientReport,
    PrimarySite,
    ReportType,
    State,
    UserProfile,
)


class PeadMDTAICDISBridgeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._tmp_media = tempfile.mkdtemp(prefix='pead_mdt_test_media_')
        cls._media_override = override_settings(MEDIA_ROOT=cls._tmp_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._tmp_media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.consultant = User.objects.create_user(
            username='drpriya', password='Password!123', first_name='Priya',
        )
        UserProfile.objects.create(
            user=self.consultant, role='Consultant', prefix='Dr.', full_name='Priya Nair',
        )
        self.nurse = User.objects.create_user(
            username='nurseasha', password='Password!123', first_name='Asha',
        )
        UserProfile.objects.create(
            user=self.nurse, role='Nursing', full_name='Asha Rani',
        )

        self.state = State.objects.create(state_id=10, state_name='Karnataka')
        self.district = District.objects.create(
            district_id=10, district_name='Bengaluru', state=self.state,
        )
        self.site = PrimarySite.objects.create(site='CNS')
        self.blood_specimen = BloodSpecimenType.objects.create(id=10, name='CBC')
        self.report_type = ReportType.objects.create(name='Blood / Lab Report', display_order=1, is_active=True)

        self.patient = Patient.objects.create(
            mr_no='KMIO-2026-TEST01',
            name='Child Demo',
            sex='M',
            date_of_birth=date(2018, 5, 1),
            diagnosis='Medulloblastoma',
            primary_treatment_site='CNS',
            laterality='Central / Midline',
            state=self.state,
            district=self.district,
        )
        self.clinical = ClinicalDetails.objects.create(
            mdt_id='2026-0001',
            patient=self.patient,
            diagnosis='Medulloblastoma',
            status='Draft',
        )
        self.client = Client()
        self.client.login(username='drpriya', password='Password!123')

    @override_settings(AI_CDIS_ENABLED=False)
    def test_standalone_mode_when_ai_disabled(self):
        """Pead MDT works 100% standalone when AI_CDIS_ENABLED is False."""
        resp = self.client.get(reverse('blood_add', kwargs={'clinical_id': self.clinical.clinical_id}))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'Populate from Documents')

        post_resp = self.client.post(
            reverse('blood_add', kwargs={'clinical_id': self.clinical.clinical_id}),
            {
                'test_date': '2026-12-10',
                'specimen_type': self.blood_specimen.id,
                'details': 'Hb 11.2 g/dL',
                'impression': 'Normal counts',
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        inv = BloodInvestigation.objects.get(clinical_details=self.clinical)
        self.assertEqual(inv.provenance_badge['code'], 'M')
        self.assertIn('drpriya', inv.provenance_badge['tooltip'])

    @override_settings(
        AI_CDIS_ENABLED=True,
        AI_CDIS_BASE_URL='http://127.0.0.1:8001',
        AI_CDIS_APP_ID='pead-mdt',
        AI_CDIS_SECRET='unit-test-secret',
    )
    def test_fail_open_upload_when_ai_cdis_offline(self):
        """If AI-CDIS is offline during upload, PatientReport still saves cleanly in pending status."""
        pdf_bytes = b'%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF'
        upload = SimpleUploadedFile('cbc_report.pdf', pdf_bytes, content_type='application/pdf')

        with patch('mdt.ai_cdis_bridge.AICDISClient') as mock_cls:
            mock_cls.return_value.register_document.side_effect = AICDISUnavailableError('offline')
            resp = self.client.post(
                reverse('uploaded_report_add', kwargs={'mr_no': self.patient.mr_no}),
                {
                    'clinical_id': str(self.clinical.clinical_id),
                    'report_files': upload,
                    'report_titles': 'Baseline CBC',
                    'report_types': 'auto',
                },
            )
        self.assertEqual(resp.status_code, 302)
        rep = PatientReport.objects.get(patient=self.patient, title='Baseline CBC')
        self.assertEqual(rep.ocr_status, 'pending')

        pop_url = reverse(
            'ai_cdis_populate',
            kwargs={'clinical_id': self.clinical.clinical_id, 'modality': 'blood'},
        )
        with patch('mdt.ai_cdis_bridge.AICDISClient') as mock_cls:
            mock_cls.return_value.get_patient_extractions.side_effect = AICDISUnavailableError('offline')
            pop_resp = self.client.get(pop_url)
        self.assertEqual(pop_resp.status_code, 200)
        self.assertTrue(pop_resp.json()['offline'])

    @override_settings(
        AI_CDIS_ENABLED=True,
        AI_CDIS_BASE_URL='http://127.0.0.1:8001',
        AI_CDIS_APP_ID='pead-mdt',
        AI_CDIS_SECRET='unit-test-secret',
    )
    def test_ai_populate_draft_then_human_confirm_flow_and_RBAC(self):
        """AI draft saves as (AI), Resident/Consultant can confirm to (HC) with tooltip, Nursing cannot."""
        fake_pdf = SimpleUploadedFile('lab.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        rep = PatientReport.objects.create(
            patient=self.patient,
            clinical_details=self.clinical,
            report_type=self.report_type,
            title='Outside CBC Dec 2026',
            file=fake_pdf,
            original_filename='lab.pdf',
            file_size_bytes=12,
            mime_type='application/pdf',
            parsed_payload={'ai_cdis': {'document_id': 'doc-uuid-1'}},
            uploaded_by='nurseasha',
        )

        mock_client = MagicMock()
        mock_client.get_document_status.return_value = {'processing_status': 'COMPLETED'}
        mock_client.get_document_extractions.return_value = {
            'document_id': 'doc-uuid-1',
            'identity_status': 'MATCHED',
            'blocked_for_clinical_population': False,
            'observations': [
                {
                    'observation_id': 'obs-1',
                    'schema_code': 'cbc_v1',
                    'concept_code': 'LOINC:718-7',
                    'field_path': 'observations[0].hemoglobin',
                    'presence_state': 'PRESENT',
                    'raw_value': '8.5',
                    'normalized_value': '8.5',
                    'normalized_unit': 'g/dL',
                    'observation_date': '2026-12-10',
                    'reported_reference_range_low': '11.5',
                    'reported_reference_range_high': '15.5',
                    'reported_abnormality_flag': 'LOW',
                    'validation_status': 'VALID',
                    'validation_flags': [],
                    'evidence': [{'page_number': 1, 'exact_quote': 'Hemoglobin: 8.5 g/dL'}],
                }
            ],
        }

        with patch('mdt.ai_cdis_bridge.get_bridge_client', return_value=mock_client):
            pop_url = reverse(
                'ai_cdis_populate',
                kwargs={'clinical_id': self.clinical.clinical_id, 'modality': 'blood'},
            )
            pop_resp = self.client.get(f'{pop_url}?report_id={rep.id}')

        self.assertEqual(pop_resp.status_code, 200)
        payload = pop_resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['fields']['test_date'], '2026-12-10')
        self.assertIn('Hemoglobin: 8.5 g/dL (LOW)', payload['fields']['details'])

        # 1. Save as AI draft (ai_confirm_now=0) -> badge shows (AI)
        with patch('mdt.ai_cdis_bridge.get_bridge_client', return_value=mock_client):
            self.client.post(
                reverse('blood_add', kwargs={'clinical_id': self.clinical.clinical_id}),
                {
                    'test_date': payload['fields']['test_date'],
                    'specimen_type': self.blood_specimen.id,
                    'details': payload['fields']['details'],
                    'impression': payload['fields']['impression'],
                    'ai_data_source': 'ai',
                    'ai_confirm_now': '0',
                    'ai_source_report_id': str(rep.id),
                    'ai_metadata_json': '{"source_report_title": "Outside CBC Dec 2026"}',
                },
            )
        inv = BloodInvestigation.objects.get(clinical_details=self.clinical)
        self.assertEqual(inv.provenance_badge['code'], 'AI')
        self.assertFalse(inv.is_human_confirmed)

        # 2. Nursing cannot confirm AI report -> blocked
        self.client.logout()
        self.client.login(username='nurseasha', password='Password!123')
        self.client.post(reverse('confirm_investigation', kwargs={'inv_type': 'blood', 'inv_id': inv.id}))
        inv.refresh_from_db()
        self.assertFalse(inv.is_human_confirmed)

        # 3. Consultant confirms AI report -> badge becomes (HC) with tooltip containing full name
        self.client.logout()
        self.client.login(username='drpriya', password='Password!123')
        with patch('mdt.ai_cdis_bridge.get_bridge_client', return_value=mock_client):
            self.client.post(reverse('confirm_investigation', kwargs={'inv_type': 'blood', 'inv_id': inv.id}))
        inv.refresh_from_db()
        self.assertTrue(inv.is_human_confirmed)
        self.assertEqual(inv.provenance_badge['code'], 'HC')
        self.assertIn('Dr. Priya Nair (Consultant)', inv.provenance_badge['tooltip'])
        self.assertTrue(AuditLog.objects.filter(action='CONFIRM_AI_BLOOD', record_ref=self.patient.mr_no).exists())

        # 4. In-house provenance renders (IH) badge and hover tooltip cleanly
        ih_inv = BloodInvestigation.objects.create(
            clinical_details=self.clinical,
            test_date=date(2026, 12, 11),
            specimen_type=self.blood_specimen,
            details='WBC 6.1 x10^9/L',
            impression='Within limits',
            data_source='in_house',
            ai_metadata={'accession_no': 'LIS-9921'},
        )
        self.assertEqual(ih_inv.provenance_badge['code'], 'IH')
        self.assertIn('LIS-9921', ih_inv.provenance_badge['tooltip'])

        # 5. Protected media allows SAMEORIGIN framing for split-screen preview
        media_resp = self.client.get(reverse('protected_media', kwargs={'file_path': rep.file.name}))
        self.assertEqual(media_resp.status_code, 200)
        self.assertEqual(media_resp.headers.get('X-Frame-Options'), 'SAMEORIGIN')
        media_resp.close()

    @override_settings(
        AI_CDIS_ENABLED=True,
        AI_CDIS_BASE_URL='http://127.0.0.1:8001',
        AI_CDIS_APP_ID='pead-mdt',
        AI_CDIS_SECRET='unit-test-secret',
    )
    def test_identity_conflict_blocks_ai_population(self):
        """Patient identity conflict from AI-CDIS blocks clinical auto-population safely."""
        fake_pdf = SimpleUploadedFile('wrong_pt.pdf', b'%PDF-1.4 wrong', content_type='application/pdf')
        rep = PatientReport.objects.create(
            patient=self.patient,
            clinical_details=self.clinical,
            report_type=self.report_type,
            title='Mismatch Report',
            file=fake_pdf,
            original_filename='wrong_pt.pdf',
            file_size_bytes=14,
            mime_type='application/pdf',
            parsed_payload={'ai_cdis': {'document_id': 'doc-uuid-mismatch'}},
            uploaded_by='drpriya',
        )
        mock_client = MagicMock()
        mock_client.get_document_status.return_value = {'processing_status': 'COMPLETED'}
        mock_client.get_document_extractions.return_value = {
            'document_id': 'doc-uuid-mismatch',
            'identity_status': 'CONFIRMED_MISMATCH',
            'blocked_for_clinical_population': True,
            'observations': [],
        }
        with patch('mdt.ai_cdis_bridge.get_bridge_client', return_value=mock_client):
            pop_url = reverse(
                'ai_cdis_populate',
                kwargs={'clinical_id': self.clinical.clinical_id, 'modality': 'pathology'},
            )
            pop_resp = self.client.get(f'{pop_url}?report_id={rep.id}')
        self.assertEqual(pop_resp.status_code, 200)
        data = pop_resp.json()
        self.assertFalse(data['ok'])
        self.assertTrue(data['blocked'])
        self.assertIn('Identity Conflict', data['error'])
