from datetime import date, timedelta
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.urls import reverse
from mdt.models import (
    Patient, ClinicalDetails, MDTConsensus, MDTConsensusVersion, State, District, PrimarySite,
    BloodSpecimenType, ImagingType, ImagingSite, PathologySpecimenType, MolecularTestType,
    AuditLog, UserProfile, BloodInvestigation, ImagingInvestigation, DiscussionPurpose,
    Diagnosis, MDTDefaultSchedule, DiseaseCategory, get_next_mdt_date,
    PathologyInvestigation, MolecularInvestigation, BackupSetting, ReportType
)
from mdt.services import generate_next_mdt_id, cascade_diagnosis
from mdt.forms import ImagingInvestigationForm, BloodInvestigationForm, PathologyInvestigationForm, MolecularInvestigationForm


class PeadMDTTests(TestCase):
    def setUp(self):
        # Setup test user
        self.user = User.objects.create_user(username='drtest', password='password123', first_name='Dr. Test')
        UserProfile.objects.create(user=self.user, role='Consultant', full_name='Dr. Test Oncologist')
        
        self.admin = User.objects.create_superuser(username='adminuser', password='password123', email='admin@test.com')
        UserProfile.objects.create(user=self.admin, role='Admin', full_name='System Admin')

        self.client = Client()
        self.client.login(username='drtest', password='password123')

        # Reference data
        self.state = State.objects.create(state_id=1, state_name='Karnataka')
        self.district = District.objects.create(district_id=1, district_name='Bengaluru Urban', state=self.state)
        self.site = PrimarySite.objects.create(site='Abdomen')
        self.blood_specimen = BloodSpecimenType.objects.create(id=1, name='Blood')
        self.imaging_type = ImagingType.objects.create(id=1, name='CT')
        self.imaging_site = ImagingSite.objects.create(id=1, name='Abdomen')
        self.path_specimen = PathologySpecimenType.objects.create(id=1, name='Biopsy')
        self.mol_type = MolecularTestType.objects.create(id=1, name='FISH')
        self.purpose = DiscussionPurpose.objects.create(name='Initial Staging & Treatment Planning', display_order=1)

        # Test Patient
        self.patient = Patient.objects.create(
            mr_no='MR_TEST_999',
            name='Baby Jane Doe',
            sex='F',
            date_of_birth=date.today() - timedelta(days=730), # ~2 years old
            diagnosis='Neuroblastoma',
            primary_treatment_site='Abdomen',
            state=self.state,
            district=self.district,
            entered_by='drtest'
        )

    def test_paediatric_age_formatting(self):
        # 10 days old
        p_neonate = Patient(date_of_birth=date.today() - timedelta(days=10))
        self.assertEqual(p_neonate.format_age(), '10 days')

        # 6 months old
        p_infant = Patient(date_of_birth=date.today() - timedelta(days=180))
        self.assertTrue('month' in p_infant.format_age())

        # 2 years old
        self.assertTrue('2 yr' in self.patient.format_age())

        # 8 years old
        p_older = Patient(date_of_birth=date.today() - timedelta(days=365*8 + 10))
        self.assertTrue('8 years' in p_older.format_age())

    def test_bsa_and_bmi_calculations(self):
        # Height 100 cm, Weight 16 kg
        # BSA = sqrt(100 * 16 / 3600) = sqrt(1600/3600) = sqrt(0.4444) = 0.67 m2
        # BMI = 16 / (1.0^2) = 16.0 kg/m2
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=100.0,
            weight=16.0,
            diagnosis='Neuroblastoma',
            status='Draft'
        )
        self.assertEqual(clin.bsa, 0.67)
        self.assertEqual(clin.bmi, 16.0)

    def test_concurrency_safe_mdt_id_generation(self):
        id1 = generate_next_mdt_id(2026)
        id2 = generate_next_mdt_id(2026)
        self.assertTrue(id1.startswith('PED202600'))
        self.assertTrue(id2.startswith('PED202600'))
        seq1 = int(id1[-5:])
        seq2 = int(id2[-5:])
        self.assertEqual(seq2, seq1 + 1)

    def test_diagnosis_cascading(self):
        self.assertEqual(self.patient.diagnosis, 'Neuroblastoma')
        cascade_diagnosis('MR_TEST_999', 'High-Risk Neuroblastoma', 'drtest')
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.diagnosis, 'High-Risk Neuroblastoma')

        # Verify audit log was recorded
        log = AuditLog.objects.filter(action='UPDATE_DIAGNOSIS', record_ref='MR_TEST_999').first()
        self.assertIsNotNone(log)
        self.assertIn('High-Risk Neuroblastoma', log.notes)

    def test_dashboard_and_search_views(self):
        # Dashboard
        resp = self.client.get(reverse('dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Paediatric Oncology MDT Dashboard')

        # Patient Search
        resp = self.client.get(reverse('patient_search') + '?q=Jane')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Baby Jane Doe')
        self.assertContains(resp, 'MR_TEST_999')

    def test_clinical_approval_workflow(self):
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=90.0,
            weight=14.0,
            diagnosis='Neuroblastoma',
            status='Draft',
            entered_by='drtest'
        )
        
        # Approve Clinical presentation
        resp = self.client.post(reverse('clinical_edit', args=[clin.clinical_id]), {
            'action': 'approve',
            'diagnosis': 'Neuroblastoma Stage 4',
            'height': 90.0,
            'weight': 14.0,
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'stage': 'Stage 4',
            'discussion_purpose': self.purpose.purpose_id,
            'prev_tx_history': 'Prior chemo completed cycle 2',
            'date_mdt_planned': date.today() + timedelta(days=3),
            'mdt_discussion_for': 'Surgical resectability'
        })
        self.assertEqual(resp.status_code, 302)

        clin.refresh_from_db()
        self.assertEqual(clin.status, 'Approved')
        self.assertIsNotNone(clin.mdt_id)
        self.assertTrue(clin.mdt_id.startswith('PED'))
        self.assertEqual(clin.approved_by, 'drtest')

        # Check MDTConsensus stub was automatically created
        consensus = MDTConsensus.objects.filter(clinical_details=clin).first()
        self.assertIsNotNone(consensus)
        self.assertEqual(consensus.status, 'Draft')

    def test_reports_rendering(self):
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=100.0,
            weight=16.0,
            diagnosis='Neuroblastoma',
            status='Approved',
            mdt_id='PED20260000099'
        )
        consensus = MDTConsensus.objects.create(
            clinical_details=clin,
            mdt_id='PED20260000099',
            date_mdt_conducted=date.today(),
            mdt_discussion='Multi-specialty deliberations',
            consensus='Proceed with 3 cycles induction chemo',
            followup_actions='CT scan after cycle 3',
            status='Approved'
        )

        # Clinical Summary report
        resp_clin = self.client.get(reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertEqual(resp_clin.status_code, 200)
        self.assertContains(resp_clin, 'KIDWAI MEMORIAL INSTITUTE OF ONCOLOGY')
        self.assertContains(resp_clin, 'Baby Jane Doe')

        # Full MDT report
        resp_mdt = self.client.get(reverse('report_mdt_full', args=[consensus.consensus_id]))
        self.assertEqual(resp_mdt.status_code, 200)
        self.assertContains(resp_mdt, 'PED20260000099')
        self.assertContains(resp_mdt, 'Proceed with 3 cycles induction chemo')

    def test_user_management_by_admin(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        # 1. Access user list
        resp = admin_client.get(reverse('user_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'User Account Management')
        self.assertContains(resp, 'adminuser')

        # 2. Non-admin access should be denied / redirected
        non_admin_client = Client()
        non_admin_client.login(username='drtest', password='password123')
        resp_denied = non_admin_client.get(reverse('user_list'))
        self.assertEqual(resp_denied.status_code, 302)

        # 3. Create new user
        resp_create = admin_client.post(reverse('user_create'), {
            'username': 'newfellow',
            'prefix': 'Dr.',
            'first_name': 'Fellow Oncologist',
            'email': 'fellow@hospital.org',
            'password': 'SafePassword123!',
            'role': 'Resident'
        })
        self.assertEqual(resp_create.status_code, 302)

        created_user = User.objects.filter(username='newfellow').first()
        self.assertIsNotNone(created_user)
        self.assertEqual(created_user.profile.prefix, 'Dr.')
        self.assertEqual(created_user.profile.role, 'Resident')
        self.assertEqual(created_user.profile.full_name, 'Fellow Oncologist')

        # Check audit log for user creation
        log = AuditLog.objects.filter(action='USER_CREATE', record_ref='newfellow').first()
        self.assertIsNotNone(log)

        # 4. Edit user
        resp_edit = admin_client.post(reverse('user_edit', args=[created_user.id]), {
            'prefix': 'Dr.',
            'first_name': 'Senior Fellow',
            'email': 'fellow@hospital.org',
            'role': 'Consultant',
            'password': '',
            'is_active': 'on'
        })
        self.assertEqual(resp_edit.status_code, 302)
        created_user.refresh_from_db()
        self.assertEqual(created_user.profile.role, 'Consultant')
        self.assertEqual(created_user.profile.full_name, 'Senior Fellow')

        # 5. Toggle active (POST required)
        self.assertEqual(admin_client.get(reverse('user_toggle_active', args=[created_user.id])).status_code, 405)
        resp_toggle = admin_client.post(reverse('user_toggle_active', args=[created_user.id]))
        self.assertEqual(resp_toggle.status_code, 302)
        created_user.refresh_from_db()
        self.assertFalse(created_user.is_active)

        # 6. Delete user
        resp_del = admin_client.post(reverse('user_delete', args=[created_user.id]), {
            'confirm_delete': 'on'
        })
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(User.objects.filter(username='newfellow').exists())

    def test_pending_user_registration_reject(self):
        from mdt.models import Department, Designation
        dept = Department.objects.create(name='Radiation Oncology')
        desig = Designation.objects.create(name='Junior Resident')

        # 1. Public user submits self-registration
        anon_client = Client()
        resp_reg = anon_client.post(reverse('register_account'), {
            'prefix': 'Dr.',
            'first_name': 'Pending Resident',
            'username': 'pendingres',
            'department': str(dept.id),
            'designation': str(desig.id),
            'password': 'StrongPassword#2026!',
            'confirm_password': 'StrongPassword#2026!',
        })
        self.assertEqual(resp_reg.status_code, 302)

        pending_user = User.objects.filter(username='pendingres').select_related('profile').first()
        self.assertIsNotNone(pending_user)
        self.assertFalse(pending_user.is_active)
        self.assertFalse(pending_user.profile.is_approved)

        # 2. Admin sees Reject options on both user_list and user_approve pages
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')
        resp_list = admin_client.get(reverse('user_list'))
        self.assertContains(resp_list, reverse('user_reject', args=[pending_user.id]))
        resp_approve_page = admin_client.get(reverse('user_approve', args=[pending_user.id]))
        self.assertContains(resp_approve_page, reverse('user_reject', args=[pending_user.id]))
        self.assertContains(resp_approve_page, 'Reject Request')

        # 3. GET is rejected (405) and non-admin POST cannot reject
        self.assertEqual(admin_client.get(reverse('user_reject', args=[pending_user.id])).status_code, 405)
        non_admin_client = Client()
        non_admin_client.login(username='drtest', password='password123')
        resp_non_admin = non_admin_client.post(reverse('user_reject', args=[pending_user.id]))
        self.assertEqual(resp_non_admin.status_code, 302)
        self.assertTrue(User.objects.filter(username='pendingres').exists())

        # 4. Already-approved/active user cannot be deleted via reject endpoint
        resp_approved_reject = admin_client.post(reverse('user_reject', args=[self.user.id]))
        self.assertEqual(resp_approved_reject.status_code, 302)
        self.assertTrue(User.objects.filter(id=self.user.id).exists())

        # 5. Admin rejects pending user -> removed & audited
        resp_reject = admin_client.post(reverse('user_reject', args=[pending_user.id]))
        self.assertEqual(resp_reject.status_code, 302)
        self.assertFalse(User.objects.filter(username='pendingres').exists())
        log = AuditLog.objects.filter(action='USER_REJECTED', record_ref='pendingres').first()
        self.assertIsNotNone(log)

    def test_admin_deletion_patient_and_cascades(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        # Create patient with clinical presentation and blood test
        del_patient = Patient.objects.create(
            mr_no='MR_DEL_001',
            name='Temporary Patient For Delete',
            sex='M',
            date_of_birth=date.today() - timedelta(days=365*3),
            diagnosis='Wilms Tumor',
            entered_by='adminuser'
        )
        clin = ClinicalDetails.objects.create(
            patient=del_patient,
            diagnosis='Wilms Tumor Stage 1',
            status='Approved',
            mdt_id='PED20260000055'
        )
        MDTConsensus.objects.create(
            clinical_details=clin,
            mdt_id='PED20260000055',
            status='Approved',
            consensus='Upfront Nephrectomy'
        )
        BloodInvestigation.objects.create(
            clinical_details=clin,
            test_date=date.today(),
            specimen_type=self.blood_specimen,
            details='CBC normal'
        )

        # GET confirm delete page
        resp_confirm = admin_client.get(reverse('patient_delete', args=[del_patient.mr_no]))
        self.assertEqual(resp_confirm.status_code, 200)
        self.assertContains(resp_confirm, 'Temporary Patient For Delete')
        self.assertContains(resp_confirm, 'Wilms Tumor')

        # POST without checkbox should fail
        resp_fail = admin_client.post(reverse('patient_delete', args=[del_patient.mr_no]), {})
        self.assertEqual(resp_fail.status_code, 200)
        self.assertTrue(Patient.objects.filter(mr_no='MR_DEL_001').exists())

        # POST with confirmation checkbox soft-deletes patient & child records safely
        resp_success = admin_client.post(reverse('patient_delete', args=[del_patient.mr_no]), {
            'confirm_delete': 'on',
            'deletion_reason': 'Duplicate entry test'
        })
        self.assertEqual(resp_success.status_code, 302)
        del_patient.refresh_from_db()
        self.assertTrue(del_patient.soft_deleted)
        self.assertEqual(del_patient.deleted_by, 'adminuser')
        self.assertTrue(ClinicalDetails.objects.filter(patient=del_patient, soft_deleted=True).exists())
        # First GET consumes flash message; second GET confirms archived patient is hidden from active directory
        admin_client.get(reverse('patient_search'))
        self.assertNotContains(admin_client.get(reverse('patient_search')), 'MR_DEL_001')

        # Check soft-deletion logged in audit trail
        log = AuditLog.objects.filter(action='SOFT_DELETE_PATIENT', record_ref='MR_DEL_001').first()
        self.assertIsNotNone(log)

    def test_admin_deletion_clinical_presentation(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            diagnosis='Neuroblastoma',
            status='Draft'
        )
        MDTConsensus.objects.create(
            clinical_details=clin,
            consensus='Draft consensus'
        )

        resp_get = admin_client.get(reverse('clinical_delete', args=[clin.clinical_id]))
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, 'Permanent MDT Episode Deletion')

        resp_del = admin_client.post(reverse('clinical_delete', args=[clin.clinical_id]), {
            'confirm_delete': 'on',
            'deletion_reason': 'Test archive'
        })
        self.assertEqual(resp_del.status_code, 302)
        clin.refresh_from_db()
        self.assertTrue(clin.soft_deleted)

        # Check audit log
        log = AuditLog.objects.filter(action='SOFT_DELETE_MDT').first()
        self.assertIsNotNone(log)

    def test_data_export_endpoints(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        # 1. Export Hub View
        resp_hub = admin_client.get(reverse('export_hub'))
        self.assertEqual(resp_hub.status_code, 200)
        self.assertContains(resp_hub, 'Clinical Data Export Hub')

        # 2. Patients CSV Export (contains UTF-8 BOM)
        resp_pts = admin_client.get(reverse('export_patients_csv'))
        self.assertEqual(resp_pts.status_code, 200)
        self.assertEqual(resp_pts['Content-Type'], 'text/csv; charset=utf-8')
        content_pts = resp_pts.content.decode('utf-8-sig')
        self.assertIn('Baby Jane Doe', content_pts)
        self.assertIn('MR_TEST_999', content_pts)

        # 3. MDT Presentations CSV Export
        resp_mdt = admin_client.get(reverse('export_mdt_csv'))
        self.assertEqual(resp_mdt.status_code, 200)
        content_mdt = resp_mdt.content.decode('utf-8-sig')
        self.assertIn('Clinical ID', content_mdt)

        # 4. Investigations CSV Export (create real investigation rows to verify lookup .name fields)
        clin_exp = ClinicalDetails.objects.create(
            patient=self.patient, diagnosis='Osteosarcoma', status='Draft'
        )
        b_type, _ = BloodSpecimenType.objects.get_or_create(name='CBC Test')
        img_type, _ = ImagingType.objects.get_or_create(name='MRI Scan')
        img_site, _ = ImagingSite.objects.get_or_create(name='Right Femur')
        p_type, _ = PathologySpecimenType.objects.get_or_create(name='Trucut Biopsy')
        m_type, _ = MolecularTestType.objects.get_or_create(name='NGS Panel')

        BloodInvestigation.objects.create(clinical_details=clin_exp, test_date=date.today(), specimen_type=b_type, details='Hb 11.2')
        ImagingInvestigation.objects.create(clinical_details=clin_exp, imaging_date=date.today(), imaging_type=img_type, site=img_site, details='Lesion 4cm', impression='Consistent')
        PathologyInvestigation.objects.create(clinical_details=clin_exp, path_date=date.today(), specimen_type=p_type, details='Spindle cells')
        MolecularInvestigation.objects.create(clinical_details=clin_exp, test_date=date.today(), test_type=m_type, details='EWSR1 positive')

        resp_inv = admin_client.get(reverse('export_investigations_csv'))
        self.assertEqual(resp_inv.status_code, 200)
        content_inv = resp_inv.content.decode('utf-8-sig')
        self.assertIn('Investigation Type', content_inv)
        self.assertIn('CBC Test', content_inv)
        self.assertIn('MRI Scan', content_inv)
        self.assertIn('Trucut Biopsy', content_inv)
        self.assertIn('NGS Panel', content_inv)

        # 5. Complete ZIP Export
        resp_zip = admin_client.get(reverse('export_all_zip'))
        self.assertEqual(resp_zip.status_code, 200)
        self.assertEqual(resp_zip['Content-Type'], 'application/zip')
        self.assertTrue(len(resp_zip.content) > 100)

    def test_discussion_purpose_lookup_and_api(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        # 1. Access manage purposes page
        resp = admin_client.get(reverse('manage_purposes'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'MDT Discussion Purpose Reference Table')

        # 2. Add new purpose via page POST
        resp_add = admin_client.post(reverse('manage_purposes'), {
            'action': 'add',
            'name': 'Proton Beam Evaluation',
            'display_order': 20
        })
        self.assertEqual(resp_add.status_code, 302)
        p = DiscussionPurpose.objects.filter(name='Proton Beam Evaluation').first()
        self.assertIsNotNone(p)
        self.assertTrue(p.is_active)

        # 3. Toggle purpose
        resp_toggle = admin_client.post(reverse('manage_purposes'), {
            'action': 'toggle',
            'purpose_id': p.purpose_id
        })
        self.assertEqual(resp_toggle.status_code, 302)
        p.refresh_from_db()
        self.assertFalse(p.is_active)

        # 4. Add purpose via JSON API (AJAX inline add on clinical page)
        resp_api = admin_client.post(reverse('api_add_discussion_purpose'), {
            'name': 'Marrow Assessment'
        })
        self.assertEqual(resp_api.status_code, 200)
        data = resp_api.json()
        self.assertEqual(data['name'], 'Marrow Assessment')
        self.assertTrue(DiscussionPurpose.objects.filter(name='Marrow Assessment').exists())

        # 5. Drag-and-drop Reorder Purposes via JSON API
        p1 = DiscussionPurpose.objects.create(name='Alpha Purpose', display_order=1)
        p2 = DiscussionPurpose.objects.create(name='Beta Purpose', display_order=2)
        p3 = DiscussionPurpose.objects.create(name='Gamma Purpose', display_order=3)

        # Non-admin forbidden
        non_admin_client = Client()
        non_admin_client.login(username='drtest', password='password123')
        resp_reorder_denied = non_admin_client.post(
            reverse('api_reorder_discussion_purposes'),
            data={'order': [p3.purpose_id, p1.purpose_id, p2.purpose_id]},
            content_type='application/json'
        )
        self.assertEqual(resp_reorder_denied.status_code, 403)

        # Admin allowed
        resp_reorder = admin_client.post(
            reverse('api_reorder_discussion_purposes'),
            data={'order': [p3.purpose_id, p1.purpose_id, p2.purpose_id]},
            content_type='application/json'
        )
        self.assertEqual(resp_reorder.status_code, 200)
        self.assertEqual(resp_reorder.json().get('status'), 'ok')

        p1.refresh_from_db()
        p2.refresh_from_db()
        p3.refresh_from_db()
        self.assertEqual(p3.display_order, 1)
        self.assertEqual(p1.display_order, 2)
        self.assertEqual(p2.display_order, 3)

    def test_lookup_manager_and_investigations_hub(self):
        admin_client = Client()
        admin_client.login(username='adminuser', password='password123')

        # 1. Lookup Manager View
        resp = admin_client.get(reverse('lookup_manager'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'frmLookupManager')
        self.assertContains(resp, 'Reference Categories')

        # Add Option via Lookup Manager
        resp_add = admin_client.post(reverse('lookup_add', kwargs={'category': 'imaging_type'}), {
            'name_value': 'PET-MRI Hybrid',
            'display_order': 15,
            'is_active': '1'
        })
        self.assertEqual(resp_add.status_code, 302)
        self.assertTrue(ImagingType.objects.filter(name='PET-MRI Hybrid').exists())

        # Toggle Option
        opt = ImagingType.objects.get(name='PET-MRI Hybrid')
        resp_toggle = admin_client.post(reverse('lookup_toggle', kwargs={'category': 'imaging_type', 'item_id': opt.id}))
        self.assertEqual(resp_toggle.status_code, 302)
        opt.refresh_from_db()
        self.assertFalse(opt.is_active)

        # 2. Imaging Study Mandatory Impression Validation
        clin = ClinicalDetails.objects.create(patient=self.patient, status='Draft')
        
        # Missing impression fails validation
        form_invalid = ImagingInvestigationForm(data={
            'imaging_date': date.today(),
            'imaging_type': self.imaging_type.id,
            'site': self.imaging_site.id,
            'details': 'Large pelvic mass',
            'impression': '',  # Empty impression
        })
        self.assertFalse(form_invalid.is_valid())
        self.assertIn('impression', form_invalid.errors)

        # Valid with impression
        form_valid = ImagingInvestigationForm(data={
            'imaging_date': date.today(),
            'imaging_type': self.imaging_type.id,
            'site': self.imaging_site.id,
            'details': 'Large retroperitoneal neuroblastoma',
            'impression': 'Primary retroperitoneal neuroblastoma, encasing renal vessels',
        })
        self.assertTrue(form_valid.is_valid())
        img_study = form_valid.save(commit=False)
        img_study.clinical_details = clin
        img_study.save()
        self.assertIsNotNone(img_study.id)

        # 3. Investigations Hub View
        resp_hub = admin_client.get(reverse('investigations_hub', kwargs={'clinical_id': clin.clinical_id}))
        self.assertEqual(resp_hub.status_code, 200)
        self.assertContains(resp_hub, 'frmInvestigations')
        self.assertContains(resp_hub, 'Diagnostic & Staging Workup')

        # Hub Imaging Tab
        resp_img_tab = admin_client.get(f"{reverse('investigations_hub', kwargs={'clinical_id': clin.clinical_id})}?tab=imaging")
        self.assertEqual(resp_img_tab.status_code, 200)
        self.assertContains(resp_img_tab, 'Primary retroperitoneal neuroblastoma')

    def test_mdt_scheduling_and_1700_lock_rule(self):
        """
        Verify:
        1. Scheduling MDT generates MDT ID and sets date_mdt_planned.
        2. Scheduled episode remains editable before 17:00 on scheduled date.
        3. Past 17:00 on scheduled date, non-admin is locked out of edits.
        4. Re-scheduling MDT to a future date re-opens editing.
        5. Consolidated chronological investigation list works correctly.
        """
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=110.0,
            weight=18.0,
            diagnosis='Ewings Sarcoma',
            status='Draft',
            entered_by='drtest'
        )

        # 1. Schedule MDT via action='schedule_mdt'
        future_date = date.today() + timedelta(days=5)
        resp = self.client.post(reverse('clinical_edit', args=[clin.clinical_id]), {
            'action': 'schedule_mdt',
            'diagnosis': 'Ewings Sarcoma Pelvis',
            'height': 110.0,
            'weight': 18.0,
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'stage': 'Localized',
            'discussion_purpose': self.purpose.purpose_id,
            'prev_tx_history': 'None',
            'date_mdt_planned': future_date,
            'mdt_discussion_for': 'Biopsy & local therapy planning'
        })
        self.assertEqual(resp.status_code, 302)
        clin.refresh_from_db()
        self.assertEqual(clin.status, 'Scheduled')
        self.assertEqual(clin.date_mdt_planned, future_date)
        self.assertIsNotNone(clin.mdt_id)

        # Case is editable because future date > now
        lock_status = clin.get_lock_status(self.user)
        self.assertTrue(lock_status['can_edit'])
        self.assertFalse(lock_status['is_locked'])

        # 2. Simulate past scheduled date (e.g. yesterday)
        clin.date_mdt_planned = date.today() - timedelta(days=1)
        clin.save()

        # Regular user (Doctor) should now be locked out
        lock_status_past = clin.get_lock_status(self.user)
        self.assertFalse(lock_status_past['can_edit'])
        self.assertTrue(lock_status_past['is_locked'])

        # Admin user should still be able to edit (Admin Override)
        admin_user = User.objects.create_user(username='superadmin', password='password123', is_superuser=True)
        lock_status_admin = clin.get_lock_status(admin_user)
        self.assertTrue(lock_status_admin['can_edit'])

        # Attempt to save draft as regular user on locked case -> should be blocked
        resp_blocked = self.client.post(reverse('clinical_edit', args=[clin.clinical_id]), {
            'action': 'save_draft',
            'diagnosis': 'Ewings Sarcoma Modified'
        })
        self.assertEqual(resp_blocked.status_code, 302)
        clin.refresh_from_db()
        self.assertNotEqual(clin.diagnosis, 'Ewings Sarcoma Modified')

        # 3. Re-schedule MDT to a new future date -> requires mandatory reason & unlocks!
        new_future_date = date.today() + timedelta(days=7)
        # Missing reason is rejected
        resp_missing_reason = self.client.post(reverse('clinical_reschedule', args=[clin.clinical_id]), {
            'new_date': new_future_date.strftime('%Y-%m-%d'),
        })
        self.assertEqual(resp_missing_reason.status_code, 302)
        clin.refresh_from_db()
        self.assertNotEqual(clin.date_mdt_planned, new_future_date)

        # Valid reason succeeds
        resp_resched = self.client.post(reverse('clinical_reschedule', args=[clin.clinical_id]), {
            'new_date': new_future_date.strftime('%Y-%m-%d'),
            'reschedule_reason': 'Awaiting contrast MRI review',
        })
        self.assertEqual(resp_resched.status_code, 302)
        clin.refresh_from_db()
        self.assertEqual(clin.date_mdt_planned, new_future_date)
        self.assertEqual(clin.reschedule_reason, 'Awaiting contrast MRI review')

        # Now regular user can edit again!
        lock_status_reopened = clin.get_lock_status(self.user)
        self.assertTrue(lock_status_reopened['can_edit'])
        self.assertFalse(lock_status_reopened['is_locked'])

    def test_quick_add_panel_members(self):
        """
        Verify:
        1. MDTPanelMember creation & configuration in lookups.
        2. api_add_panel_member endpoint adds custom specialist.
        3. Consensus form renders configurable panel members and multi-select user list.
        """
        from .models import MDTPanelMember

        member = MDTPanelMember.objects.create(
            name='Dr. Paediatric Neurosurgeon',
            specialty='Neurosurgery',
            display_order=1
        )
        self.assertEqual(str(member), 'Dr. Paediatric Neurosurgeon (Neurosurgery)')

        # Test API add panel member
        resp_api = self.client.post(reverse('api_add_panel_member'), {
            'name': 'Dr. Visiting Geneticist',
            'specialty': 'Genetics'
        })
        self.assertEqual(resp_api.status_code, 200)
        data = resp_api.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['name'], 'Dr. Visiting Geneticist')

        # Test Consensus view loads panel members and doctors
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=95.0,
            weight=15.0,
            diagnosis='Retinoblastoma',
            status='Scheduled',
            date_mdt_planned=date.today()
        )
        consensus = MDTConsensus.objects.create(
            clinical_details=clin,
            mdt_id='PED20260000088',
            status='Draft'
        )

        resp_cons = self.client.get(reverse('consensus_edit', args=[consensus.consensus_id]))
        self.assertEqual(resp_cons.status_code, 200)
        self.assertContains(resp_cons, 'Dr. Paediatric Neurosurgeon')
        self.assertContains(resp_cons, 'Select Users')
        self.assertContains(resp_cons, 'Custom Name')

    def test_user_department_designation_and_quick_add(self):
        """
        Verify:
        1. Department and Designation lookup models.
        2. UserProfile has department and designation foreign keys, and in_quick_add_panel boolean.
        3. User creation and update with department and designation.
        4. user_toggle_quick_add view toggles quick add status.
        5. Consensus view renders quick-add chips for users (e.g. Dr. Govardhan).
        """
        from .models import Department, Designation

        rad_onc = Department.objects.create(name='Radiation Oncology', display_order=1)
        surg_onc = Department.objects.create(name='Surgical Oncology', display_order=2)
        prof_desig = Designation.objects.create(name='Professor', display_order=1)
        cons_desig = Designation.objects.create(name='Consultant', display_order=2)

        # Create user with department and designation
        doc_user = User.objects.create_user(
            username='dr_govardhan',
            password='password123',
            first_name='Dr. Govardhan'
        )
        profile = UserProfile.objects.create(
            user=doc_user,
            prefix='Dr.',
            full_name='Dr. Govardhan',
            role='Consultant',
            department=rad_onc,
            designation=cons_desig,
            in_quick_add_panel=True
        )
        self.assertEqual(profile.get_display_name(), 'Dr. Govardhan')
        self.assertEqual(profile.department.name, 'Radiation Oncology')
        self.assertEqual(profile.designation.name, 'Consultant')
        self.assertTrue(profile.in_quick_add_panel)

        # Login as Admin to access Reference Lookups and User Management
        self.client.login(username='adminuser', password='password123')

        # Check Department and Designation in Reference Lookups
        resp_dept = self.client.get(reverse('lookup_manager_category', args=['department']))
        self.assertEqual(resp_dept.status_code, 200)
        self.assertContains(resp_dept, 'Radiation Oncology')
        self.assertContains(resp_dept, 'Surgical Oncology')

        resp_desig = self.client.get(reverse('lookup_manager_category', args=['designation']))
        self.assertEqual(resp_desig.status_code, 200)
        self.assertContains(resp_desig, 'Professor')
        self.assertContains(resp_desig, 'Consultant')

        # Check User List contains Department, Designation, and Quick-Add badge
        resp_users = self.client.get(reverse('user_list'))
        self.assertEqual(resp_users.status_code, 200)
        self.assertContains(resp_users, 'Dr. Govardhan')
        self.assertContains(resp_users, 'Radiation Oncology')
        self.assertContains(resp_users, 'In Panel')

        # Test toggle quick-add endpoint (POST required)
        self.assertEqual(self.client.get(reverse('user_toggle_quick_add', args=[doc_user.id])).status_code, 405)
        resp_toggle = self.client.post(reverse('user_toggle_quick_add', args=[doc_user.id]))
        self.assertEqual(resp_toggle.status_code, 302)
        profile.refresh_from_db()
        self.assertFalse(profile.in_quick_add_panel)

        # Toggle back on
        self.client.post(reverse('user_toggle_quick_add', args=[doc_user.id]))
        profile.refresh_from_db()
        self.assertTrue(profile.in_quick_add_panel)

        # Switch back to doctor user for clinical consensus form
        self.client.login(username='drtest', password='password123')

        # Test Consensus view renders + Dr. Govardhan chip
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            height=90.0,
            weight=14.0,
            diagnosis='Neuroblastoma',
            status='Scheduled',
            date_mdt_planned=date.today()
        )
        consensus = MDTConsensus.objects.create(
            clinical_details=clin,
            mdt_id='PED20260000099',
            status='Draft'
        )

        resp_cons = self.client.get(reverse('consensus_edit', args=[consensus.consensus_id]))
        self.assertEqual(resp_cons.status_code, 200)
        self.assertContains(resp_cons, 'Dr. Govardhan')
        self.assertContains(resp_cons, 'Quick-add panel:')

    def test_institution_and_disease_category_features(self):
        from mdt.models import Institution, DiseaseCategory
        # 1. Verify models & lookups
        inst_kmio = Institution.objects.create(name='KMIO', display_order=1)
        inst_igich = Institution.objects.create(name='IGICH', display_order=2)
        cat_cns = DiseaseCategory.objects.create(name='CNS tumors', display_order=1)
        cat_wilms = DiseaseCategory.objects.create(name='Wilms', display_order=2)

        # Admin login
        self.client.login(username='adminuser', password='password123')

        # Check lookup manager for institution and disease_category
        resp_inst = self.client.get(reverse('lookup_manager_category', args=['institution']))
        self.assertEqual(resp_inst.status_code, 200)
        self.assertContains(resp_inst, 'KMIO')
        self.assertContains(resp_inst, 'IGICH')

        resp_cat = self.client.get(reverse('lookup_manager_category', args=['disease_category']))
        self.assertEqual(resp_cat.status_code, 200)
        self.assertContains(resp_cat, 'CNS tumors')
        self.assertContains(resp_cat, 'Wilms')

        # Check lookup edit view
        resp_edit_lookup = self.client.post(
            reverse('lookup_edit', args=['disease_category', cat_cns.id]),
            {'name': 'CNS Tumours (Brain / Spinal)', 'display_order': 1, 'is_active': 'on'}
        )
        self.assertEqual(resp_edit_lookup.status_code, 302)
        cat_cns.refresh_from_db()
        self.assertEqual(cat_cns.name, 'CNS Tumours (Brain / Spinal)')

        # Check panel_members removed from lookup categories
        from mdt.lookup_config import LOOKUP_CONFIG
        self.assertNotIn('panel_members', LOOKUP_CONFIG)
        resp_purpose = self.client.get(reverse('lookup_manager_category', args=['purpose']))
        self.assertNotContains(resp_purpose, 'MDT Quick-Add Panel Members')

        # 2. Test User creation with Institution
        resp_new_user = self.client.post(reverse('user_create'), {
            'username': 'drpedwilms',
            'prefix': 'Dr.',
            'first_name': 'Anita Roy',
            'email': 'anita@kmio.org',
            'password': 'KmioMdtPassword#2026',
            'role': 'Consultant',
            'institution': inst_kmio.id,
            'in_quick_add_panel': 'on'
        })
        self.assertEqual(resp_new_user.status_code, 302)
        user_anita = User.objects.get(username='drpedwilms')
        self.assertEqual(user_anita.profile.institution.name, 'KMIO')

        # Check User List institution filter
        resp_users_filter = self.client.get(reverse('user_list') + f'?institution={inst_kmio.id}')
        self.assertEqual(resp_users_filter.status_code, 200)
        self.assertContains(resp_users_filter, 'Dr. Anita Roy')
        self.assertContains(resp_users_filter, 'KMIO')

        # 3. Test Multi-Diagnosis & Disease Category Cascading
        self.patient.disease_category = cat_cns
        self.patient.secondary_diagnoses = 'Secondary leptomeningeal metastasis'
        self.patient.save()

        cascade_diagnosis(
            self.patient.mr_no,
            'Medulloblastoma (High Risk)',
            self.user,
            disease_category=cat_cns,
            secondary_diagnoses='Secondary leptomeningeal spread'
        )
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.diagnosis, 'Medulloblastoma (High Risk)')
        self.assertEqual(self.patient.disease_category.name, 'CNS Tumours (Brain / Spinal)')
        self.assertEqual(self.patient.secondary_diagnoses, 'Secondary Leptomeningeal Spread')

        # 4. Test Clinical Follow-up MDT and Pre-populate endpoint
        clin1 = ClinicalDetails.objects.create(
            patient=self.patient,
            height=110.0,
            weight=18.0,
            diagnosis='Medulloblastoma',
            disease_category=cat_cns,
            secondary_diagnoses='Secondary leptomeningeal spread',
            presenting_complaints='Headache and vomiting for 2 weeks',
            examination_findings='Ataxia, papilledema on fundoscopy',
            prev_tx_history='Completed induction chemo cycle 1',
            status='Approved',
            date_mdt_planned=date.today() - timedelta(days=5)
        )
        cons1 = MDTConsensus.objects.create(
            clinical_details=clin1,
            mdt_id='PED20260000088',
            attendees='Dr. Govardhan, Dr. Anita Roy',
            mdt_discussion='Discussed craniospinal irradiation vs surgical re-exploration',
            consensus='Proceed with CSI 36 Gy followed by boost',
            followup_actions='MRI spine after 4 weeks',
            status='Approved',
            date_mdt_conducted=date.today() - timedelta(days=5)
        )

        resp_followup = self.client.get(reverse('clinical_create_followup', args=[self.patient.mr_no, clin1.clinical_id]))
        self.assertEqual(resp_followup.status_code, 200)
        self.assertContains(resp_followup, 'Previous MDT (Ep #')
        self.assertContains(resp_followup, 'Pre-populate')
        self.assertContains(resp_followup, 'Headache and vomiting for 2 weeks')
        self.assertContains(resp_followup, 'Proceed with CSI 36 Gy')
        self.assertContains(resp_followup, 'prepopulateFromPreviousMDT')

        # Verify no VariableDoesNotExist crash on default_planned_date
        resp_new_clin = self.client.get(reverse('clinical_create', args=[self.patient.mr_no]))
        self.assertEqual(resp_new_clin.status_code, 200)

        # 5. Test Live Presentation Screen Lock & Admin Override
        # Non-admin viewing approved consensus: edit controls should be locked
        self.client.login(username='drtest', password='password123')
        resp_live_locked = self.client.get(reverse('live_presentation', args=[cons1.consensus_id]))
        self.assertEqual(resp_live_locked.status_code, 200)
        self.assertContains(resp_live_locked, 'Editing is locked')
        self.assertNotContains(resp_live_locked, 'Save Meeting Progress')

        # Admin viewing approved consensus: gets Edit (Admin) button
        self.client.login(username='adminuser', password='password123')
        resp_live_admin = self.client.get(reverse('live_presentation', args=[cons1.consensus_id]))
        self.assertEqual(resp_live_admin.status_code, 200)
        self.assertContains(resp_live_admin, 'Edit (Admin)')

        # Admin entering edit mode (?edit=1)
        resp_live_edit = self.client.get(reverse('live_presentation', args=[cons1.consensus_id]) + '?edit=1')
        self.assertEqual(resp_live_edit.status_code, 200)
        self.assertContains(resp_live_edit, 'Admin Override')
        self.assertContains(resp_live_edit, 'Save Changes (Admin Override)')

        # Admin submitting updated notes with override
        resp_live_save = self.client.post(
            reverse('live_presentation', args=[cons1.consensus_id]),
            {
                'admin_override': '1',
                'attendees': 'Dr. Govardhan, Dr. Anita Roy, Dr. Lokesh',
                'mdt_discussion': 'Updated discussion notes by Admin',
                'consensus': 'Updated consensus by Admin',
                'followup_actions': 'Follow-up actions updated'
            }
        )
        self.assertEqual(resp_live_save.status_code, 302)
        cons1.refresh_from_db()
        self.assertIn('Dr. Lokesh', cons1.attendees)
        self.assertEqual(cons1.consensus, 'Updated consensus by Admin')

        # 6. Test Reports display 'Height / Weight:' instead of 'Anthropometry:'
        resp_full_rpt = self.client.get(reverse('report_mdt_full', args=[cons1.consensus_id]))
        self.assertEqual(resp_full_rpt.status_code, 200)
        self.assertContains(resp_full_rpt, 'Height / Weight:')
        self.assertNotContains(resp_full_rpt, 'Anthropometry:')

    def test_mdt_finalization_lock_and_followup_compact_summary(self):
        """Test finalization locking, height pre-population, and compact follow-up MDT summary."""
        self.client.login(username='adminuser', password='password123')

        # 1. Height pre-population on every encounter
        # Patient already has height recorded in clin1 from previous setup or let's create an encounter
        patient = Patient.objects.create(
            mr_no='MR_HT_TEST',
            name='HeightTest Kid',
            sex='M',
            date_of_birth=date.today() - timedelta(days=365 * 5),
            diagnosis='Neuroblastoma',
            primary_treatment_site='Abdomen',
            state=self.state,
            district=self.district
        )
        self.assertIsNone(patient.get_latest_height())

        # First encounter records height 115.5 cm
        clin_enc1 = ClinicalDetails.objects.create(
            patient=patient,
            diagnosis='Neuroblastoma',
            height=115.5,
            weight=19.2,
            stage='Stage 4',
            status='Approved',
            date_mdt_planned=date.today() + timedelta(days=7)
        )
        self.assertEqual(patient.get_latest_height(), 115.5)

        # Subsequent new clinical presentation shows last height as reference hint, NOT stale value prefilled
        resp_new_clin = self.client.get(reverse('clinical_create', args=[patient.mr_no]))
        self.assertEqual(resp_new_clin.status_code, 200)
        self.assertContains(resp_new_clin, 'Last: 115.5 cm')
        self.assertNotContains(resp_new_clin, 'value="115.5"')

        # Follow-up encounter creation also shows last height hint without prefilling stale value
        resp_followup_clin = self.client.get(reverse('clinical_create_followup', args=[patient.mr_no, clin_enc1.clinical_id]))
        self.assertEqual(resp_followup_clin.status_code, 200)
        self.assertContains(resp_followup_clin, 'Last: 115.5 cm')
        self.assertNotContains(resp_followup_clin, 'value="115.5"')
        # Check compact summary table is rendered
        self.assertContains(resp_followup_clin, 'table-sm')
        self.assertContains(resp_followup_clin, 'Previous MDT (Ep #')
        self.assertContains(resp_followup_clin, 'Pre-populate')

        # 2. MDT Finalized -> Locked: Search page shows Finalized (Locked) and no Re-schedule button
        cons_enc1 = MDTConsensus.objects.create(
            clinical_details=clin_enc1,
            mdt_id='PED20260000099',
            attendees='Dr. Govardhan',
            mdt_discussion='Discussion notes',
            consensus='Consensus text',
            status='Approved',
            date_mdt_conducted=date.today()
        )
        self.assertTrue(clin_enc1.is_finalized)
        lock_status = clin_enc1.get_lock_status()
        self.assertFalse(lock_status['can_edit'])
        self.assertTrue(lock_status['is_locked'])
        self.assertIn('Finalized', lock_status['badge_text'])

        resp_search = self.client.get(reverse('patient_search') + f'?q={patient.mr_no}')
        self.assertEqual(resp_search.status_code, 200)
        self.assertContains(resp_search, 'Finalized')
        # Re-schedule button must NOT be present
        self.assertNotContains(resp_search, 'Re-schedule')

        # 3. MDT Consensus page locking when finalized
        # Viewing consensus when approved: inputs disabled, shows Edit (Admin) button
        resp_cons = self.client.get(reverse('consensus_edit', args=[cons_enc1.consensus_id]))
        self.assertEqual(resp_cons.status_code, 200)
        self.assertContains(resp_cons, 'Approved & Finalized (Locked)')
        self.assertContains(resp_cons, 'Edit (Admin)')
        self.assertContains(resp_cons, 'disabled')

        # Non-admin user cannot edit or override
        self.client.login(username='drtest', password='password123')
        resp_cons_dr = self.client.get(reverse('consensus_edit', args=[cons_enc1.consensus_id]))
        self.assertEqual(resp_cons_dr.status_code, 200)
        self.assertNotContains(resp_cons_dr, 'Edit (Admin)')
        # Dr POST fails/blocks
        resp_post_dr = self.client.post(
            reverse('consensus_edit', args=[cons_enc1.consensus_id]),
            {'consensus': 'Malicious modification'}
        )
        self.assertEqual(resp_post_dr.status_code, 302)
        cons_enc1.refresh_from_db()
        self.assertEqual(cons_enc1.consensus, 'Consensus text')  # Unchanged!

        # Admin override mode (?edit=1)
        self.client.login(username='adminuser', password='password123')
        resp_cons_admin_edit = self.client.get(reverse('consensus_edit', args=[cons_enc1.consensus_id]) + '?edit=1')
        self.assertEqual(resp_cons_admin_edit.status_code, 200)
        self.assertContains(resp_cons_admin_edit, 'Admin Override Mode')
        self.assertContains(resp_cons_admin_edit, 'Save Changes (Admin Override)')

        # Admin saves override
        resp_admin_save = self.client.post(
            reverse('consensus_edit', args=[cons_enc1.consensus_id]),
            {
                'action': 'admin_override_save',
                'admin_override': '1',
                'consensus': 'Updated Consensus by Admin',
                'mdt_discussion': 'Updated Discussion by Admin',
                'attendees': 'Dr. Govardhan',
                'status': 'Approved',
                'date_mdt_conducted': date.today().strftime('%Y-%m-%d'),
            }
        )
        self.assertEqual(resp_admin_save.status_code, 302)
        cons_enc1.refresh_from_db()
        self.assertEqual(cons_enc1.consensus, 'Updated Consensus by Admin')

    def test_gynae_diagnosis_and_mdt_by_date_and_schedule(self):
        # 1. Gynae-style Diagnosis Model & Views
        cat_cns, _ = DiseaseCategory.objects.get_or_create(name='CNS Tumors', defaults={'display_order': 1})
        cat_bone, _ = DiseaseCategory.objects.get_or_create(name='Bone Tumors', defaults={'display_order': 2})

        # Test initial diagnosis creation
        diag1 = Diagnosis.objects.create(
            patient=self.patient,
            diagnosis_description='Medulloblastoma (WNT-activated)',
            disease_category=cat_cns,
            primary_site='Brain',
            histology='Medulloblastoma, classic',
            grade='Grade IV',
            stage_text='M0',
            is_current=True,
            entered_by='drtest'
        )
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.get_primary_diagnosis(), diag1)
        self.assertEqual(self.patient.diagnosis, 'Medulloblastoma (Wnt-Activated)')
        self.assertEqual(self.patient.disease_category, cat_cns)

        # Attach clinical episode with pathology and molecular investigations to verify auto-suggestions
        clin_with_inv = ClinicalDetails.objects.create(
            patient=self.patient,
            diagnosis='Medulloblastoma',
            status='Draft'
        )
        PathologyInvestigation.objects.create(
            clinical_details=clin_with_inv,
            path_date=date.today(),
            specimen_type=self.path_specimen,
            details='Histology shows classic medulloblastoma features',
            impression='Medulloblastoma Grade IV'
        )
        MolecularInvestigation.objects.create(
            clinical_details=clin_with_inv,
            test_date=date.today(),
            test_type=self.mol_type,
            details='WNT pathway activation confirmed via IHC / Sequencing',
            impression='WNT-activated subtype'
        )
        resp_diag_get = self.client.get(reverse('diagnosis_detail', args=[self.patient.mr_no]))
        self.assertEqual(resp_diag_get.status_code, 200)
        self.assertContains(resp_diag_get, 'Medulloblastoma Grade IV')
        self.assertContains(resp_diag_get, 'WNT-activated subtype')

        # Create second diagnosis via diagnosis_detail_view POST
        resp_post_diag2 = self.client.post(
            reverse('diagnosis_detail', args=[self.patient.mr_no]),
            {
                'diagnosis_description': 'Osteosarcoma (Metachronous)',
                'disease_category': str(cat_bone.id),
                'primary_site': 'Femur',
                'laterality': 'Right',
                'histology': 'Osteosarcoma, conventional',
                'grade': 'High Grade',
                'stage_text': 'Stage IIB',
                't_status': 'T2',
                'n_status': 'N0',
                'm_status': 'M0',
                'comments': 'Secondary presentation',
                'is_current': '1'  # Make it primary
            }
        )
        self.assertEqual(resp_post_diag2.status_code, 302)
        diag2 = Diagnosis.objects.filter(patient=self.patient, diagnosis_description__contains='Osteosarcoma').first()
        self.assertIsNotNone(diag2)
        self.assertTrue(diag2.is_current)

        # Diag 1 should now be non-primary
        diag1.refresh_from_db()
        self.assertFalse(diag1.is_current)

        # Patient primary diagnosis should cascade
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.diagnosis, 'Osteosarcoma (Metachronous)')
        self.assertEqual(self.patient.disease_category, cat_bone)

        # Test diagnosis edit view
        resp_edit_get = self.client.get(reverse('diagnosis_edit', args=[self.patient.mr_no, diag2.pk]))
        self.assertEqual(resp_edit_get.status_code, 200)
        self.assertContains(resp_edit_get, 'Osteosarcoma (Metachronous)')

        resp_edit_post = self.client.post(
            reverse('diagnosis_edit', args=[self.patient.mr_no, diag2.pk]),
            {
                'diagnosis_description': 'Osteoblastic Osteosarcoma (Right Femur)',
                'disease_category': str(cat_bone.id),
                'primary_site': 'Femur',
                'laterality': 'Right',
                'histology': 'Osteosarcoma, conventional',
                'grade': 'High Grade',
                'stage_text': 'Stage IIB',
                'is_current': '1'
            }
        )
        self.assertEqual(resp_edit_post.status_code, 302)
        diag2.refresh_from_db()
        self.assertEqual(diag2.diagnosis_description, 'Osteoblastic Osteosarcoma (Right Femur)')

        # Test set primary
        resp_set_primary = self.client.post(reverse('diagnosis_set_primary', args=[self.patient.mr_no, diag1.pk]))
        self.assertEqual(resp_set_primary.status_code, 302)
        diag1.refresh_from_db()
        diag2.refresh_from_db()
        self.assertTrue(diag1.is_current)
        self.assertFalse(diag2.is_current)

        # Test diagnosis delete (soft delete)
        resp_del = self.client.post(reverse('diagnosis_delete', args=[self.patient.mr_no, diag1.pk]))
        self.assertEqual(resp_del.status_code, 302)
        diag1.refresh_from_db()
        self.assertTrue(diag1.soft_deleted)
        # Remaining non-deleted diagnosis (diag2) should be auto-promoted to primary
        diag2.refresh_from_db()
        self.assertTrue(diag2.is_current)

        # 2. MDT Schedule Settings & get_next_mdt_date
        # Default is Thursday (day 3)
        sched = MDTDefaultSchedule.get_solo()
        self.assertEqual(sched.day_of_week, 3)

        next_date = get_next_mdt_date()
        # Today or next occurrence must be Thursday (weekday 3)
        self.assertEqual(next_date.weekday(), 3)
        self.assertTrue(next_date >= date.today())
        if date.today().weekday() == 3:
            self.assertEqual(next_date, date.today())
        else:
            self.assertTrue(next_date > date.today())

        # Test admin modification of schedule settings
        self.client.login(username='adminuser', password='password123')
        resp_sched_post = self.client.post(
            reverse('mdt_schedule_settings'),
            {
                'day_of_week': '4',  # Friday
                'meeting_time': '16:00',
                'lock_time': '16:00',
                'notes': 'Institutional change to Fridays'
            }
        )
        self.assertEqual(resp_sched_post.status_code, 302)
        sched.refresh_from_db()
        self.assertEqual(sched.day_of_week, 4)
        next_friday = get_next_mdt_date()
        self.assertEqual(next_friday.weekday(), 4)

        # Revert back to Thursday
        self.client.post(
            reverse('mdt_schedule_settings'),
            {
                'day_of_week': '3',  # Thursday
                'meeting_time': '17:00',
                'lock_time': '17:00',
                'notes': 'Weekly Thursday MDT'
            }
        )
        sched.refresh_from_db()
        self.assertEqual(sched.day_of_week, 3)

        # 3. MDT Search by Date View
        thursday_target = get_next_mdt_date()
        # Create a planned clinical details episode for this thursday
        clin_date_test = ClinicalDetails.objects.create(
            patient=self.patient,
            date_mdt_planned=thursday_target,
            diagnosis='Osteoblastic Osteosarcoma (Right Femur)',
            status='Scheduled'
        )

        resp_mdt_date = self.client.get(
            reverse('mdt_by_date') + f"?from_date={thursday_target:%Y-%m-%d}&to_date={thursday_target:%Y-%m-%d}"
        )
        self.assertEqual(resp_mdt_date.status_code, 200)
        self.assertContains(resp_mdt_date, thursday_target.strftime('%d-%b-%Y'))
        self.assertContains(resp_mdt_date, self.patient.mr_no)
        self.assertContains(resp_mdt_date, 'Cases in Range')

        # 4. Text box width <= 30% screen constraint & Recorded Diagnosis Selector on Clinical Form
        resp_clin_new = self.client.get(reverse('clinical_create', args=[self.patient.mr_no]))
        self.assertEqual(resp_clin_new.status_code, 200)
        self.assertContains(resp_clin_new, 'select_recorded_diagnosis')
        self.assertContains(resp_clin_new, 'Manage Diagnoses')

        # Check CSS file has strict max-width <= 30% of 15" screen (min(30vw, 420px))
        import os
        from django.conf import settings
        css_path = os.path.join(settings.BASE_DIR, 'static', 'css', 'compact_clinical.css')
        with open(css_path, 'r', encoding='utf-8') as f:
            css_content = f.read()
        self.assertIn('max-width: min(30vw, 420px) !important;', css_content)

    def test_backup_and_restore_system(self):
        import os
        import tempfile
        import zipfile
        from mdt.models import BackupSetting
        from mdt.backup_service import create_backup, list_backups, restore_backup, get_directory_stats

        with tempfile.TemporaryDirectory() as temp_backup_dir:
            # 1. Test BackupSetting model
            setting = BackupSetting.get_settings()
            setting.backup_directory = temp_backup_dir
            setting.save()
            self.assertEqual(setting.get_active_directory(), temp_backup_dir)

            # Test directory stats
            stats = get_directory_stats(temp_backup_dir)
            self.assertIn('free_gb', stats)
            self.assertIn('total_gb', stats)

            # 2. Test create_backup service
            res = create_backup(target_dir=temp_backup_dir, user=self.admin)
            self.assertTrue(res['success'])
            self.assertTrue(os.path.exists(res['filepath']))
            self.assertTrue(zipfile.is_zipfile(res['filepath']))

            with zipfile.ZipFile(res['filepath'], 'r') as zf:
                self.assertIn('db.sqlite3', zf.namelist())
                self.assertIn('manifest.json', zf.namelist())

            # Verify audit log
            bk_log = AuditLog.objects.filter(action='CREATE_BACKUP').first()
            self.assertIsNotNone(bk_log)

            # 3. Test list_backups service
            backups = list_backups(target_dir=temp_backup_dir)
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0]['filename'], res['filename'])
            self.assertTrue(backups[0]['is_valid'])
            self.assertIsNotNone(backups[0]['manifest'])

            # 4. Test Backup Manager View (Admin vs Non-Admin)
            # Non-admin gets redirected
            self.client.login(username='drtest', password='password123')
            resp_nonadmin = self.client.get(reverse('backup_manager'))
            self.assertEqual(resp_nonadmin.status_code, 302)

            # Admin gets 200
            self.client.login(username='adminuser', password='password123')
            resp_admin = self.client.get(reverse('backup_manager'))
            self.assertEqual(resp_admin.status_code, 200)
            self.assertContains(resp_admin, 'Database Backup & Restore Console')
            self.assertContains(resp_admin, res['filename'])

            # Check Backup Manager UI elements & Browse Folder API (Admin-only)
            self.assertContains(resp_admin, 'Browse...')
            self.client.login(username='drtest', password='password123')
            self.assertEqual(self.client.get(reverse('api_browse_backup_dirs')).status_code, 403)
            self.client.login(username='adminuser', password='password123')

            resp_browse = self.client.get(reverse('api_browse_backup_dirs') + f'?path={temp_backup_dir}')
            self.assertEqual(resp_browse.status_code, 200)
            browse_data = resp_browse.json()
            self.assertEqual(browse_data['current_path'], os.path.realpath(temp_backup_dir))
            self.assertTrue(len(browse_data['drives']) >= 1)

            # Creating subfolder via Browse API works & traversal names are blocked
            resp_mkdir_bad = self.client.post(reverse('api_browse_backup_dirs'), {
                'parent_path': temp_backup_dir,
                'folder_name': '../escape',
            })
            self.assertEqual(resp_mkdir_bad.status_code, 400)
            resp_mkdir_ok = self.client.post(reverse('api_browse_backup_dirs'), {
                'parent_path': temp_backup_dir,
                'folder_name': 'DailySnapshots',
            })
            self.assertEqual(resp_mkdir_ok.status_code, 200)
            self.assertTrue(os.path.isdir(os.path.join(temp_backup_dir, 'DailySnapshots')))

            # Test POST create_backup via view
            resp_create_post = self.client.post(
                reverse('backup_manager'),
                {'action': 'create_backup'}
            )
            self.assertEqual(resp_create_post.status_code, 302)
            self.assertEqual(len(list_backups(temp_backup_dir)), 2)

            # Test POST save_settings via view
            resp_settings_post = self.client.post(
                reverse('backup_manager'),
                {
                    'action': 'save_settings',
                    'backup_directory': temp_backup_dir,
                    'include_media': '1',
                    'auto_backup_on_mdt_finalization': '1'
                }
            )
            self.assertEqual(resp_settings_post.status_code, 302)
            setting.refresh_from_db()
            self.assertTrue(setting.auto_backup_on_mdt_finalization)

            # 5. Test restore_backup service & safety snapshot
            initial_backups_count = len(list_backups(temp_backup_dir))
            restore_res = restore_backup(res['filepath'], user=self.admin)
            self.assertTrue(restore_res['success'])
            self.assertIn('PreRestore_SafetySnapshot_', restore_res['safety_snapshot'])

            # Safety snapshot should now exist in the backup directory
            new_backups_count = len(list_backups(temp_backup_dir))
            self.assertEqual(new_backups_count, initial_backups_count + 1)

            # Test restore view requires 'RESTORE' confirmation
            resp_restore_fail = self.client.post(
                reverse('backup_manager'),
                {
                    'action': 'restore_local',
                    'filename': res['filename'],
                    'confirm_restore': 'wrong'
                }
            )
            self.assertEqual(resp_restore_fail.status_code, 302)

            # Test backup download view
            resp_download = self.client.get(reverse('backup_download', args=[res['filename']]))
            self.assertEqual(resp_download.status_code, 200)
            self.assertEqual(resp_download['Content-Type'], 'application/zip')
            resp_download.close()

            # Test delete backup action
            resp_delete = self.client.post(
                reverse('backup_manager'),
                {
                    'action': 'delete_backup',
                    'filename': res['filename']
                }
            )
            self.assertEqual(resp_delete.status_code, 302)
            self.assertFalse(os.path.exists(res['filepath']))

    def test_smart_merge_backup_avoid_duplication_and_update_incomplete(self):
        """
        Verify the Smart Merge system:
        1. Never duplicates patients (matches by mr_no).
        2. Safely updates incomplete/missing fields without clobbering valid data.
        3. Imports new patients, diagnoses, and presentations.
        4. Takes an automatic pre-merge safety snapshot.
        5. Handles 'merge_local' and 'merge_upload' view actions.
        """
        import os
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from mdt.models import BackupSetting, Patient, DiseaseCategory, ClinicalDetails
        from mdt.backup_service import create_backup, merge_backup_into_database, list_backups

        with tempfile.TemporaryDirectory() as temp_backup_dir:
            setting = BackupSetting.get_settings()
            setting.backup_directory = temp_backup_dir
            setting.save()

            category = DiseaseCategory.objects.create(name="Sarcomas", display_order=1)

            # Patient A: Complete details
            pt_a = Patient.objects.create(
                mr_no="MR-MERGE-A",
                name="Patient Alpha",
                sex="M",
                date_of_birth=date(2018, 5, 12),
                phone="9876543210",
                address="100 Medical Enclave",
                primary_treatment_site="Abdomen",
                laterality="Left",
                disease_category=category
            )

            # Patient B: New patient to be merged later
            pt_b = Patient.objects.create(
                mr_no="MR-MERGE-B",
                name="Patient Beta",
                sex="F",
                date_of_birth=date(2019, 8, 20),
                phone="9123456780",
                address="200 Pediatric Lane",
                primary_treatment_site="Brain",
                laterality="Central"
            )

            # Create an initial backup containing Patient A (complete) and Patient B
            bk_res = create_backup(target_dir=temp_backup_dir, user=self.admin)
            self.assertTrue(bk_res['success'])
            backup_file_path = bk_res['filepath']
            backup_filename = bk_res['filename']

            # Now modify active database:
            # 1. Clear Patient A's phone and address (simulating incomplete data in active DB)
            pt_a.phone = ""
            pt_a.address = ""
            pt_a.save()

            # 2. Delete Patient B from active DB (simulating a record present in backup but missing in active DB)
            pt_b.delete()

            self.assertEqual(Patient.objects.filter(mr_no="MR-MERGE-A").count(), 1)
            self.assertEqual(Patient.objects.filter(mr_no="MR-MERGE-B").count(), 0)
            pt_a_before = Patient.objects.get(mr_no="MR-MERGE-A")
            self.assertEqual(pt_a_before.phone, "")
            self.assertEqual(pt_a_before.address, "")

            # Run Smart Merge
            merge_res = merge_backup_into_database(backup_file_path, user=self.admin)
            self.assertTrue(merge_res['success'])
            self.assertEqual(merge_res['patients_added'], 1)  # Patient B was added
            self.assertEqual(merge_res['patients_updated'], 1)  # Patient A was enriched with missing phone & address
            self.assertIn('PreMerge_SafetySnapshot_', merge_res['safety_snapshot'])

            # Verify Patient A: NO DUPLICATE and incomplete fields were filled!
            self.assertEqual(Patient.objects.filter(mr_no="MR-MERGE-A").count(), 1)
            pt_a_after = Patient.objects.get(mr_no="MR-MERGE-A")
            self.assertEqual(pt_a_after.phone, "9876543210")
            self.assertEqual(pt_a_after.address, "100 Medical Enclave")
            self.assertEqual(pt_a_after.name, "Patient Alpha")  # Existing name preserved

            # Verify Patient B: successfully imported
            self.assertEqual(Patient.objects.filter(mr_no="MR-MERGE-B").count(), 1)
            pt_b_after = Patient.objects.get(mr_no="MR-MERGE-B")
            self.assertEqual(pt_b_after.name, "Patient Beta")

            # Test merge_local action via view
            self.client.login(username='adminuser', password='password123')
            resp_merge_local = self.client.post(
                reverse('backup_manager'),
                {
                    'action': 'merge_local',
                    'filename': backup_filename
                }
            )
            self.assertEqual(resp_merge_local.status_code, 302)

            # Test merge_upload action via view
            with open(backup_file_path, 'rb') as f:
                uploaded_zip = SimpleUploadedFile(
                    "uploaded_backup.zip",
                    f.read(),
                    content_type="application/zip"
                )
            resp_merge_upload = self.client.post(
                reverse('backup_manager'),
                {
                    'action': 'merge_upload',
                    'backup_file': uploaded_zip
                }
            )
            self.assertEqual(resp_merge_upload.status_code, 302)

            # Check Backup Manager UI elements
            resp_ui = self.client.get(reverse('backup_manager'))
            self.assertEqual(resp_ui.status_code, 200)
            self.assertContains(resp_ui, "Import & Smart Merge Backup Archive (.zip)")
            self.assertContains(resp_ui, "ZERO DUPLICATES")
            self.assertContains(resp_ui, "Smart Merge")













class PeadMDTSecurityAndRBACTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='sec_admin', password='StrongAdmin#2026!', email='admin@kmio.org')
        UserProfile.objects.create(user=self.admin, role='Admin', full_name='Admin User')

        self.subadmin = User.objects.create_user(username='sec_subadmin', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.subadmin, role='SubAdmin', full_name='Dr. SubAdmin', prefix='Dr.')

        self.consultant = User.objects.create_user(username='sec_consult', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.consultant, role='Consultant', full_name='Dr. Consultant', prefix='Dr.')

        self.resident = User.objects.create_user(username='sec_resident', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.resident, role='Resident', full_name='Dr. Resident', prefix='Dr.')

        self.nurse = User.objects.create_user(username='sec_nurse', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.nurse, role='Nursing', full_name='Sr. Nurse')

        self.frontdesk = User.objects.create_user(username='sec_front', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.frontdesk, role='Front Desk', full_name='Desk Staff')

        self.patient = Patient.objects.create(
            mr_no='MR_SEC_001',
            name='Security Test Child',
            sex='F',
            date_of_birth=date.today() - timedelta(days=1000),
            diagnosis='Osteosarcoma',
            entered_by='sec_admin'
        )
        self.blood_spec = BloodSpecimenType.objects.create(name='Serum Panel')
        self.clinical = ClinicalDetails.objects.create(
            patient=self.patient,
            diagnosis='Osteosarcoma',
            status='Scheduled',
            mdt_id='PED20260000901',
            date_mdt_planned=date.today() + timedelta(days=3),
            entered_by='sec_admin'
        )
        self.consensus = MDTConsensus.objects.create(
            clinical_details=self.clinical,
            mdt_id='PED20260000901',
            status='Draft',
            entered_by='sec_admin'
        )

    def test_subadmin_equals_consultant_no_admin_privileges(self):
        client = Client()
        client.login(username='sec_subadmin', password='StrongUser#2026!')

        # SubAdmin is denied Admin-only consoles
        for url_name, args in [
            ('user_list', []),
            ('lookup_manager', []),
            ('backup_manager', []),
            ('export_hub', []),
            ('audit_log_view', []),
            ('patient_delete', [self.patient.mr_no]),
            ('clinical_delete', [self.clinical.clinical_id]),
        ]:
            resp = client.get(reverse(url_name, args=args))
            self.assertNotEqual(resp.status_code, 200, f"SubAdmin unexpectedly accessed {url_name}")

        # SubAdmin CAN create/edit clinical, reschedule with reason, and approve consensus like Consultant
        resp_resched = client.post(reverse('clinical_reschedule', args=[self.clinical.clinical_id]), {
            'new_date': (date.today() + timedelta(days=5)).strftime('%Y-%m-%d'),
            'reschedule_reason': 'Need PET-CT correlation',
        })
        self.assertEqual(resp_resched.status_code, 302)
        self.clinical.refresh_from_db()
        self.assertEqual(self.clinical.reschedule_reason, 'Need PET-CT correlation')

    def test_role_rbac_boundaries(self):
        # Front Desk cannot create clinical presentation or edit consensus
        fd_client = Client()
        fd_client.login(username='sec_front', password='StrongUser#2026!')
        self.assertEqual(fd_client.get(reverse('clinical_create', args=[self.patient.mr_no])).status_code, 302)
        self.assertEqual(fd_client.get(reverse('consensus_edit', args=[self.consensus.consensus_id])).status_code, 302)
        self.assertEqual(fd_client.get(reverse('patient_create')).status_code, 200)

        # Nursing can view clinical & add investigations, but cannot edit clinical or post consensus edits
        nurse_client = Client()
        nurse_client.login(username='sec_nurse', password='StrongUser#2026!')
        self.assertEqual(nurse_client.get(reverse('clinical_create', args=[self.patient.mr_no])).status_code, 302)
        self.assertEqual(nurse_client.get(reverse('blood_add', args=[self.clinical.clinical_id])).status_code, 200)
        resp_nurse_cons = nurse_client.post(reverse('consensus_edit', args=[self.consensus.consensus_id]), {
            'action': 'save_draft',
            'mdt_discussion': 'Unauthorized Nurse Edit',
        })
        self.assertEqual(resp_nurse_cons.status_code, 302)
        self.consensus.refresh_from_db()
        self.assertNotEqual(self.consensus.mdt_discussion, 'Unauthorized Nurse Edit')

        # Resident can draft consensus & reschedule with reason, but CANNOT approve consensus
        res_client = Client()
        res_client.login(username='sec_resident', password='StrongUser#2026!')
        resp_approve_denied = res_client.post(reverse('consensus_edit', args=[self.consensus.consensus_id]), {
            'action': 'approve',
            'date_mdt_conducted': date.today().strftime('%Y-%m-%d'),
            'attendees': 'Dr. Resident',
            'mdt_discussion': 'Discussed.',
            'consensus': 'Plan A',
        })
        self.assertEqual(resp_approve_denied.status_code, 302)
        self.consensus.refresh_from_db()
        self.assertEqual(self.consensus.status, 'Draft')

    def test_consensus_admin_override_creates_version_snapshot_and_on_commit_safe(self):
        consult_client = Client()
        consult_client.login(username='sec_consult', password='StrongUser#2026!')
        with self.captureOnCommitCallbacks(execute=True):
            resp_app = consult_client.post(reverse('consensus_edit', args=[self.consensus.consensus_id]), {
                'action': 'approve',
                'date_mdt_conducted': date.today().strftime('%Y-%m-%d'),
                'attendees': 'Dr. A (Med Onc), Dr. B (Surg Onc), Dr. C (Radiology)',
                'mdt_discussion': 'Initial panel discussion',
                'consensus': 'Original Approved Consensus',
            })
        self.assertEqual(resp_app.status_code, 302)
        self.consensus.refresh_from_db()
        self.assertEqual(self.consensus.status, 'Approved')

        # SubAdmin / Consultant cannot override after approval
        sub_client = Client()
        sub_client.login(username='sec_subadmin', password='StrongUser#2026!')
        sub_client.post(reverse('consensus_edit', args=[self.consensus.consensus_id]), {
            'action': 'admin_override_save',
            'admin_override': '1',
            'date_mdt_conducted': date.today().strftime('%Y-%m-%d'),
            'attendees': 'Dr. SubAdmin',
            'mdt_discussion': 'Tampered',
            'consensus': 'Tampered Consensus',
        })
        self.consensus.refresh_from_db()
        self.assertEqual(self.consensus.consensus, 'Original Approved Consensus')

        # Admin override succeeds and records immutable MDTConsensusVersion snapshot
        admin_client = Client()
        admin_client.login(username='sec_admin', password='StrongAdmin#2026!')
        admin_client.post(reverse('consensus_edit', args=[self.consensus.consensus_id]), {
            'action': 'admin_override_save',
            'admin_override': '1',
            'admin_edit_reason': 'Corrected pathology addendum',
            'date_mdt_conducted': date.today().strftime('%Y-%m-%d'),
            'attendees': 'Dr. A (Med Onc), Dr. B (Surg Onc), Dr. C (Radiology)',
            'mdt_discussion': 'Initial panel discussion',
            'consensus': 'Revised Approved Consensus',
        })
        self.consensus.refresh_from_db()
        self.assertEqual(self.consensus.consensus, 'Revised Approved Consensus')
        ver = MDTConsensusVersion.objects.filter(consensus=self.consensus).first()
        self.assertIsNotNone(ver)
        self.assertEqual(ver.edit_reason, 'Corrected pathology addendum')
        self.assertEqual(ver.previous_data['consensus'], 'Original Approved Consensus')
        self.assertEqual(ver.new_data['consensus'], 'Revised Approved Consensus')
        self.assertIn('consensus', ver.changed_fields)

    def test_protected_media_and_xss_and_login_hardening(self):
        import os
        from django.conf import settings
        # 1. Protected /media/ download check
        os.makedirs(settings.MEDIA_ROOT, exist_ok=True)
        test_rel = 'test_protected_report.txt'
        test_abs = os.path.join(settings.MEDIA_ROOT, test_rel)
        with open(test_abs, 'wb') as f:
            f.write(b'confidential report')
        try:
            anon = Client()
            resp_anon = anon.get(f'/media/{test_rel}')
            self.assertEqual(resp_anon.status_code, 302)
            self.assertIn('/login', resp_anon.url)

            fd_client = Client()
            fd_client.login(username='sec_front', password='StrongUser#2026!')
            self.assertEqual(fd_client.get(f'/media/{test_rel}').status_code, 403)

            c_client = Client()
            c_client.login(username='sec_consult', password='StrongUser#2026!')
            resp_ok = c_client.get(f'/media/{test_rel}')
            self.assertEqual(resp_ok.status_code, 200)
            self.assertEqual(b''.join(resp_ok.streaming_content), b'confidential report')
            self.assertEqual(c_client.get('/media/../manage.py').status_code, 404)
        finally:
            if os.path.exists(test_abs):
                os.remove(test_abs)

        # 2. Login open redirect + lockout check
        anon = Client()
        for _ in range(5):
            anon.post(reverse('login'), {'username': 'sec_consult', 'password': 'wrongpassword'})
        resp_locked = anon.post(reverse('login'), {'username': 'sec_consult', 'password': 'StrongUser#2026!'})
        self.assertEqual(resp_locked.status_code, 200)
        self.assertContains(resp_locked, 'temporarily locked; please try again later')
        self.assertTrue(AuditLog.objects.filter(action='LOGIN_BLOCKED_LOCKED', record_ref='sec_consult').exists())

        resp_redir = anon.post(
            reverse('login') + '?next=https://evil.example/phish',
            {'username': 'sec_resident', 'password': 'StrongUser#2026!'}
        )
        self.assertEqual(resp_redir.status_code, 302)
        self.assertFalse(resp_redir.url.startswith('https://evil.example'))

        # 3. Follow-up json_script XSS escaping check
        self.clinical.diagnosis = '</script><script>alert("xss")</script>'
        self.clinical.save()
        c_client = Client()
        c_client.login(username='sec_consult', password='StrongUser#2026!')
        resp_fu = c_client.get(reverse('clinical_create_followup', args=[self.patient.mr_no, self.clinical.clinical_id]))
        self.assertEqual(resp_fu.status_code, 200)
        self.assertNotContains(resp_fu, '<script>alert("xss")</script>')

    def test_quorum_word_boundaries_and_zip_slip_rejection(self):
        import io
        import zipfile
        import tempfile
        from mdt.backup_service import restore_backup, merge_backup_into_database

        # Quorum word boundaries: 'radiotherapy' must NOT count as Radiology; 'lab'/'path' inside words must NOT match Pathology
        cons = MDTConsensus(
            clinical_details=self.clinical,
            attendees='Dr. Radiotherapy Planner, Dr. Alabaster, Dr. Empath',
        )
        analysis = cons.get_quorum_analysis()
        self.assertFalse(analysis['specialties']['radiology']['present'])
        self.assertFalse(analysis['specialties']['pathology']['present'])
        self.assertTrue(analysis['specialties']['rad_onc']['present'])

        # Zip Slip protection on restore & merge
        with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as tmp:
            tmp_path = tmp.name
        try:
            with zipfile.ZipFile(tmp_path, 'w') as zf:
                zf.writestr('db.sqlite3', b'dummy')
                zf.writestr('media/../../evil.txt', b'pwned')
            with self.assertRaises(ValueError):
                restore_backup(tmp_path, user=self.admin)
            with self.assertRaises(ValueError):
                merge_backup_into_database(tmp_path, user=self.admin)
        finally:
            import os
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_post_required_for_state_changing_endpoints(self):
        c_client = Client()
        c_client.login(username='sec_admin', password='StrongAdmin#2026!')
        diag = Diagnosis.objects.create(patient=self.patient, diagnosis_description='Ewing Sarcoma')
        blood = BloodInvestigation.objects.create(
            clinical_details=self.clinical,
            test_date=date.today(),
            specimen_type=self.blood_spec,
            details='Hb 11.2'
        )
        self.assertEqual(c_client.get(reverse('diagnosis_set_primary', args=[self.patient.mr_no, diag.diagnosis_id])).status_code, 405)
        self.assertEqual(c_client.get(reverse('diagnosis_delete', args=[self.patient.mr_no, diag.diagnosis_id])).status_code, 405)
        self.assertEqual(c_client.get(reverse('investigation_delete', args=['blood', blood.id])).status_code, 405)


class PeadMDTUploadAndPhotoTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='up_admin', password='StrongAdmin#2026!', email='up_admin@kmio.org')
        UserProfile.objects.create(user=self.admin, role='Admin', full_name='Upload Admin')

        self.frontdesk = User.objects.create_user(username='up_frontdesk', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.frontdesk, role='Front Desk', full_name='Front Desk User')

        self.nurse = User.objects.create_user(username='up_nurse', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.nurse, role='Nursing', full_name='Nurse User')

        self.consultant = User.objects.create_user(username='up_consult', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.consultant, role='Consultant', full_name='Dr. Upload Consultant', prefix='Dr.')

        self.rt_discharge = ReportType.objects.get(name='Discharge Summary')
        self.rt_blood = ReportType.objects.get(name='Blood Report')
        self.rt_imaging = ReportType.objects.get(name='Imaging Report')

    def _make_large_jpeg(self, filename='large_scan.jpg', size=(2800, 2200)):
        import io
        import random
        from PIL import Image, ImageDraw
        from django.core.files.uploadedfile import SimpleUploadedFile

        # Create realistic noisy/detailed high-resolution image (> 800 KB uncompressed JPEG)
        img = Image.new('RGB', size, (245, 245, 245))
        draw = ImageDraw.Draw(img)
        rng = random.Random(42)
        for _ in range(4000):
            x0 = rng.randint(0, size[0] - 20)
            y0 = rng.randint(0, size[1] - 20)
            draw.rectangle(
                [x0, y0, x0 + rng.randint(5, 40), y0 + rng.randint(5, 40)],
                fill=(rng.randint(20, 220), rng.randint(20, 220), rng.randint(20, 220)),
            )
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=98)
        raw = buf.getvalue()
        return SimpleUploadedFile(filename, raw, content_type='image/jpeg'), len(raw)

    def _make_sample_pdf(self, filename='outside_summary.pdf'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(filename, b'%PDF-1.4\n%Sample clinical summary\n%%EOF', content_type='application/pdf')

    def test_registration_report_uploads_compression_and_consultant_section_edit(self):
        from mdt.models import PatientReport
        from django.core.files.uploadedfile import SimpleUploadedFile

        large_jpg, orig_size = self._make_large_jpeg('ct_scan_raw.jpg')
        sample_pdf = self._make_sample_pdf('discharge_note.pdf')

        # 1. Front Desk registers patient with two reports (large JPG + PDF)
        fd_client = Client()
        fd_client.login(username='up_frontdesk', password='StrongUser#2026!')
        resp_reg = fd_client.post(reverse('patient_create'), {
            'mr_no': 'MR_UP_001',
            'name': 'Upload Test Child',
            'sex': 'M',
            'date_of_birth': (date.today() - timedelta(days=1200)).strftime('%Y-%m-%d'),
            'country': 'India',
            'report_files': [large_jpg, sample_pdf],
            'report_titles': ['Outside CT Abdomen', 'Referral Discharge Summary'],
            'report_types': [str(self.rt_imaging.id), str(self.rt_discharge.id)],
        })
        self.assertEqual(resp_reg.status_code, 302)
        patient = Patient.objects.get(mr_no='MR_UP_001')
        reports = PatientReport.objects.filter(patient=patient, soft_deleted=False)
        self.assertEqual(reports.count(), 2)

        img_rep = reports.get(title='Outside CT Abdomen')
        self.assertEqual(img_rep.report_type, self.rt_imaging)
        # Image compressed cleanly below raw high-res JPEG size & <= 500 KB target
        self.assertLess(img_rep.file_size_bytes, orig_size)
        self.assertLessEqual(img_rep.file_size_bytes, 512 * 1024)

        pdf_rep = reports.get(title='Referral Discharge Summary')
        self.assertEqual(pdf_rep.report_type, self.rt_discharge)
        self.assertTrue(pdf_rep.is_pdf)

        # 2. Nursing can also register / upload prior reports (and rejects invalid extension)
        nurse_client = Client()
        nurse_client.login(username='up_nurse', password='StrongUser#2026!')
        self.assertEqual(nurse_client.get(reverse('patient_create')).status_code, 200)
        bad_file = SimpleUploadedFile('malware.exe', b'MZbad', content_type='application/octet-stream')
        good_png, _ = self._make_large_jpeg('cbc_panel.png', size=(900, 700))
        resp_nurse_add = nurse_client.post(reverse('uploaded_report_add', args=[patient.mr_no]), {
            'report_files': [bad_file, good_png],
            'report_titles': ['Bad Upload', 'Initial CBC Report'],
            'report_types': [str(self.rt_blood.id), str(self.rt_blood.id)],
        })
        self.assertEqual(resp_nurse_add.status_code, 302)
        self.assertFalse(PatientReport.objects.filter(patient=patient, title='Bad Upload').exists())
        self.assertTrue(PatientReport.objects.filter(patient=patient, title='Initial CBC Report').exists())

        # 3. Investigations Hub ?tab=uploaded displays grouped sections cleanly
        clin = ClinicalDetails.objects.create(
            patient=patient,
            diagnosis='Neuroblastoma',
            status='Scheduled',
            date_mdt_planned=date.today() + timedelta(days=4),
            entered_by='up_consult'
        )
        c_client = Client()
        c_client.login(username='up_consult', password='StrongUser#2026!')
        resp_hub = c_client.get(reverse('investigations_hub', args=[clin.clinical_id]) + '?tab=uploaded')
        self.assertEqual(resp_hub.status_code, 200)
        self.assertContains(resp_hub, 'Imaging Report')
        self.assertContains(resp_hub, 'Discharge Summary')
        self.assertContains(resp_hub, 'Blood Report')
        self.assertContains(resp_hub, 'Outside CT Abdomen')
        self.assertContains(resp_hub, 'Referral Discharge Summary')

        # 4. Consultant edits & reclassifies uploaded report section; Front Desk is denied
        resp_fd_edit = fd_client.post(reverse('uploaded_report_edit', args=[img_rep.id]), {
            'title': 'FrontDeskTamper',
            'report_type_id': str(self.rt_blood.id),
        })
        self.assertEqual(resp_fd_edit.status_code, 302)
        img_rep.refresh_from_db()
        self.assertEqual(img_rep.title, 'Outside CT Abdomen')

        resp_cons_edit = c_client.post(reverse('uploaded_report_edit', args=[img_rep.id]), {
            'title': 'Contrast CT Abdomen (Revised)',
            'report_type_id': str(self.rt_blood.id),
            'notes': 'Moved to Blood section test',
        })
        self.assertEqual(resp_cons_edit.status_code, 302)
        img_rep.refresh_from_db()
        self.assertEqual(img_rep.title, 'Contrast CT Abdomen (Revised)')
        self.assertEqual(img_rep.report_type, self.rt_blood)
        self.assertEqual(img_rep.notes, 'Moved to Blood section test')

        # 5. Uploaded files & inline tag switcher are visible on clinical_create, clinical_create_followup & clinical_edit,
        # clicking opens inline in new tab (target="_blank", Content-Disposition: inline)
        resp_clin_new = c_client.get(reverse('clinical_create', args=[patient.mr_no]))
        self.assertEqual(resp_clin_new.status_code, 200)
        self.assertContains(resp_clin_new, 'Contrast CT Abdomen (Revised)')
        self.assertContains(resp_clin_new, 'quickChangeReportTag(')
        self.assertContains(resp_clin_new, f'href="{img_rep.file.url}" target="_blank" rel="noopener noreferrer"')

        resp_clin_edit = c_client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertEqual(resp_clin_edit.status_code, 200)
        self.assertContains(resp_clin_edit, 'Contrast CT Abdomen (Revised)')
        self.assertContains(resp_clin_edit, 'quickChangeReportTag(')

        # Inline tag-only update preserves title & notes
        resp_tag_only = c_client.post(reverse('uploaded_report_edit', args=[img_rep.id]), {
            'report_type_id': str(self.rt_discharge.id),
        })
        self.assertEqual(resp_tag_only.status_code, 302)
        img_rep.refresh_from_db()
        self.assertEqual(img_rep.report_type, self.rt_discharge)
        self.assertEqual(img_rep.title, 'Contrast CT Abdomen (Revised)')
        self.assertEqual(img_rep.notes, 'Moved to Blood section test')

        # Protected media serves PDF/image inline (for new tab viewing) & allows Front Desk on patient_reports/
        resp_pdf_fd = fd_client.get(pdf_rep.file.url)
        self.assertEqual(resp_pdf_fd.status_code, 200)
        self.assertTrue(resp_pdf_fd['Content-Disposition'].startswith('inline;'))
        self.assertEqual(resp_pdf_fd['Content-Type'], 'application/pdf')
        resp_pdf_fd.close()

        # Clean up uploaded media files
        for rep in PatientReport.objects.filter(patient=patient):
            if rep.file:
                rep.file.delete(save=False)

    def test_clinical_examination_photos_upload_compression_and_delete(self):
        from mdt.models import ClinicalPhoto

        patient = Patient.objects.create(
            mr_no='MR_PH_001',
            name='Photo Kid',
            sex='F',
            date_of_birth=date.today() - timedelta(days=900),
            diagnosis='Rhabdomyosarcoma',
            entered_by='up_consult'
        )
        c_client = Client()
        c_client.login(username='up_consult', password='StrongUser#2026!')

        exam_photo, raw_size = self._make_large_jpeg('lesion_exam.jpg', size=(2400, 1800))
        resp_create = c_client.post(reverse('clinical_create', args=[patient.mr_no]), {
            'diagnosis': 'Rhabdomyosarcoma',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'examination_findings': 'Left orbital swelling 3cm',
            'date_mdt_planned': (date.today() + timedelta(days=5)).strftime('%Y-%m-%d'),
            'clinical_photos': [exam_photo],
            'clinical_photo_captions': ['Left orbital mass at intake'],
        })
        self.assertEqual(resp_create.status_code, 302)
        clin = ClinicalDetails.objects.filter(patient=patient).first()
        self.assertIsNotNone(clin)

        photos = ClinicalPhoto.objects.filter(clinical_details=clin, soft_deleted=False)
        self.assertEqual(photos.count(), 1)
        ph = photos.first()
        self.assertEqual(ph.caption, 'Left orbital mass at intake')
        self.assertLess(ph.file_size_bytes, raw_size)
        self.assertLessEqual(ph.file_size_bytes, 360 * 1024)

        # Photo renders inside clinical_form, summary report, and protected media requires login
        resp_edit = c_client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertEqual(resp_edit.status_code, 200)
        self.assertContains(resp_edit, 'Left orbital mass at intake')
        self.assertContains(resp_edit, ph.image.url)

        resp_summary = c_client.get(reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertEqual(resp_summary.status_code, 200)
        self.assertContains(resp_summary, ph.image.url)

        anon = Client()
        self.assertEqual(anon.get(ph.image.url).status_code, 302)
        resp_ph = c_client.get(ph.image.url)
        self.assertEqual(resp_ph.status_code, 200)
        resp_ph.close()

        # GET delete denied (405); POST delete soft-deletes
        self.assertEqual(c_client.get(reverse('clinical_photo_delete', args=[ph.id])).status_code, 405)
        resp_del = c_client.post(reverse('clinical_photo_delete', args=[ph.id]))
        self.assertEqual(resp_del.status_code, 302)
        ph.refresh_from_db()
        self.assertTrue(ph.soft_deleted)
        if ph.image:
            ph.image.delete(save=False)

    def test_report_type_registered_in_lookup_manager(self):
        admin_client = Client()
        admin_client.login(username='up_admin', password='StrongAdmin#2026!')
        resp = admin_client.get(reverse('lookup_manager_category', args=['report_type']))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Discharge Summary')
        self.assertContains(resp, 'Uploaded Report Categories')


class DashboardAndStartMDTTests(TestCase):
    def setUp(self):
        self.consultant = User.objects.create_user(username='dash_consult', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.consultant, role='Consultant', full_name='Dr. Dash Consult')

        self.frontdesk = User.objects.create_user(username='dash_fd', password='StrongUser#2026!')
        UserProfile.objects.create(user=self.frontdesk, role='Front Desk', full_name='Front Desk Staff')

        self.purpose = DiscussionPurpose.objects.create(name='Care Plan Discussion', display_order=1)
        self.patient = Patient.objects.create(
            mr_no='MR_DASH_01',
            name='Dashboard Test Child',
            sex='M',
            date_of_birth=date.today() - timedelta(days=1000),
            diagnosis='Ewing Sarcoma',
            entered_by='dash_consult'
        )
        self.client = Client()
        self.client.login(username='dash_consult', password='StrongUser#2026!')

    def test_planned_case_without_consensus_visible_on_mdt_by_date_and_dashboard(self):
        planned = date.today() + timedelta(days=2)
        # Saved Draft with a planned MDT date (matches how clinical_create saves before Schedule MDT)
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            diagnosis='Ewing Sarcoma',
            discussion_purpose=self.purpose,
            date_mdt_planned=planned,
            status='Draft',
            entered_by='dash_consult',
        )

        # Must appear on Dashboard Upcoming MDTs + counts + Start MDT link
        resp_dash = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertEqual(resp_dash.context['stats']['upcoming_count'], 1)
        self.assertEqual(resp_dash.context['stats']['pending_mdt'], 1)
        self.assertContains(resp_dash, 'MR_DASH_01')
        self.assertContains(resp_dash, reverse('start_mdt', args=[clin.clinical_id]))

        # Must also appear on MDT by Date with direct Start MDT link (NOT clinical_edit#scheduleMdtCard)
        week_start = planned - timedelta(days=planned.weekday())
        week_end = week_start + timedelta(days=5)
        resp_by_date = self.client.get(
            f"{reverse('mdt_by_date')}?from_date={week_start:%Y-%m-%d}&to_date={week_end:%Y-%m-%d}"
        )
        self.assertEqual(resp_by_date.status_code, 200)
        self.assertContains(resp_by_date, 'MR_DASH_01')
        self.assertContains(resp_by_date, reverse('start_mdt', args=[clin.clinical_id]))
        self.assertNotContains(resp_by_date, '#scheduleMdtCard')

    def test_start_mdt_view_and_clinical_page_button(self):
        planned = date.today() + timedelta(days=3)
        clin = ClinicalDetails.objects.create(
            patient=self.patient,
            diagnosis='Osteosarcoma',
            discussion_purpose=self.purpose,
            date_mdt_planned=planned,
            status='Scheduled',
            entered_by='dash_consult',
        )

        # Clinical page shows Start MDT button before consensus exists
        resp_form = self.client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertEqual(resp_form.status_code, 200)
        self.assertContains(resp_form, 'Start MDT')

        # Front Desk cannot start MDT discussion
        fd_client = Client()
        fd_client.login(username='dash_fd', password='StrongUser#2026!')
        resp_fd = fd_client.get(reverse('start_mdt', args=[clin.clinical_id]))
        self.assertEqual(resp_fd.status_code, 302)
        self.assertFalse(MDTConsensus.objects.filter(clinical_details=clin).exists())

        # Consultant clicking Start MDT creates MDT ID + MDTConsensus and redirects to consensus_edit
        resp_start = self.client.get(reverse('start_mdt', args=[clin.clinical_id]))
        clin.refresh_from_db()
        consensus = MDTConsensus.objects.get(clinical_details=clin)
        self.assertIsNotNone(clin.mdt_id)
        self.assertRedirects(resp_start, reverse('consensus_edit', args=[consensus.consensus_id]))

    def test_clinical_form_submit_start_mdt_creates_consensus_and_redirects(self):
        planned = (date.today() + timedelta(days=4)).strftime('%Y-%m-%d')
        resp_create = self.client.post(reverse('clinical_create', args=[self.patient.mr_no]), {
            'action': 'start_mdt',
            'diagnosis': 'Wilms Tumor Stage II',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'height': '105.0',
            'weight': '17.0',
            'discussion_purpose': str(self.purpose.purpose_id),
            'date_mdt_planned': planned,
            'mdt_discussion_for': 'Adjuvant chemotherapy plan',
        })
        clin = ClinicalDetails.objects.filter(patient=self.patient, diagnosis='Wilms Tumor Stage Ii').first()
        self.assertIsNotNone(clin)
        self.assertEqual(clin.status, 'Scheduled')
        self.assertIsNotNone(clin.mdt_id)
        consensus = MDTConsensus.objects.get(clinical_details=clin)
        self.assertRedirects(resp_create, reverse('consensus_edit', args=[consensus.consensus_id]))

        # Approved consensus should drop out of Upcoming & Pending counters and move to Recent Conducted
        consensus.status = 'Approved'
        consensus.save()
        clin.status = 'Approved'
        clin.save()
        resp_dash = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_dash.context['stats']['upcoming_count'], 0)
        self.assertEqual(resp_dash.context['stats']['pending_mdt'], 0)
        self.assertEqual(resp_dash.context['stats']['recent_count'], 1)

    def test_diagnosis_certainty_and_multiple_additional_diagnoses(self):
        # 1. Create episode with Provisional primary diagnosis and 2 additional tagged diagnoses
        resp_create = self.client.post(reverse('clinical_create', args=[self.patient.mr_no]), {
            'action': 'save_draft',
            'diagnosis': 'Classic Medulloblastoma',
            'diagnosis_certainty': 'Provisional',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'additional_diagnoses_submitted': '1',
            'additional_diagnosis_text': ['Posterior fossa syndrome', 'Obstructive hydrocephalus'],
            'additional_diagnosis_certainty': ['Provisional', 'Final'],
            'height': '120.0',
            'weight': '22.0',
            'discussion_purpose': str(self.purpose.purpose_id),
        })
        self.assertEqual(resp_create.status_code, 302)
        clin = ClinicalDetails.objects.filter(patient=self.patient, diagnosis='Classic Medulloblastoma').first()
        self.assertIsNotNone(clin)
        self.assertEqual(clin.diagnosis_certainty, 'Provisional')
        self.assertEqual(clin.additional_diagnoses, [
            {'diagnosis': 'Posterior Fossa Syndrome', 'certainty': 'Provisional'},
            {'diagnosis': 'Obstructive Hydrocephalus', 'certainty': 'Final'},
        ])
        self.assertEqual(
            clin.secondary_diagnoses,
            'Posterior Fossa Syndrome (Provisional); Obstructive Hydrocephalus (Final)'
        )

        # 2. Clinical form renders divided sections, + button, and saved tagged rows
        resp_edit = self.client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertEqual(resp_edit.status_code, 200)
        self.assertContains(resp_edit, 'Oncologic Diagnosis &amp; Staging')
        self.assertContains(resp_edit, 'History &amp; Physical Examination')
        self.assertContains(resp_edit, 'btnAddDiagnosisRow')
        self.assertContains(resp_edit, 'Posterior Fossa Syndrome')
        self.assertContains(resp_edit, 'Obstructive Hydrocephalus')

        # 3. Update primary diagnosis to Final and remove one additional diagnosis
        resp_update = self.client.post(reverse('clinical_edit', args=[clin.clinical_id]), {
            'action': 'save_draft',
            'diagnosis': 'Classic Medulloblastoma',
            'diagnosis_certainty': 'Final',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'additional_diagnoses_submitted': '1',
            'additional_diagnosis_text': ['Obstructive hydrocephalus'],
            'additional_diagnosis_certainty': ['Final'],
            'height': '120.0',
            'weight': '22.0',
            'discussion_purpose': str(self.purpose.purpose_id),
        })
        self.assertEqual(resp_update.status_code, 302)
        clin.refresh_from_db()
        self.assertEqual(clin.diagnosis_certainty, 'Final')
        self.assertEqual(clin.additional_diagnoses, [
            {'diagnosis': 'Obstructive Hydrocephalus', 'certainty': 'Final'},
        ])
        self.assertEqual(clin.secondary_diagnoses, 'Obstructive Hydrocephalus (Final)')

        # 4. Legacy secondary_diagnoses text parses cleanly without additional_diagnoses JSON
        legacy_clin = ClinicalDetails(secondary_diagnoses='Lung metastasis (Final); Anemia')
        self.assertEqual(legacy_clin.get_additional_diagnoses_list(), [
            {'diagnosis': 'Lung Metastasis', 'certainty': 'Final'},
            {'diagnosis': 'Anemia', 'certainty': 'Provisional'},
        ])

    def test_exam_date_imaging_context_dblclick_edit_and_save_mdt_purpose(self):
        # 1. GET clinical_create has no default examination_date; POST without it is rejected
        resp_get = self.client.get(reverse('clinical_create', args=[self.patient.mr_no]))
        self.assertEqual(resp_get.status_code, 200)
        self.assertIsNone(resp_get.context['form'].initial.get('examination_date'))
        self.assertContains(resp_get, '#f0fdf4')  # pastel green Diagnosis section
        self.assertContains(resp_get, '#fff7ed')  # pastel orange MDT Purpose section

        resp_missing_exam = self.client.post(reverse('clinical_create', args=[self.patient.mr_no]), {
            'action': 'save_draft',
            'diagnosis': 'Should Not Save Without Exam Date',
            'discussion_purpose': str(self.purpose.purpose_id),
        })
        self.assertEqual(resp_missing_exam.status_code, 200)
        self.assertFalse(ClinicalDetails.objects.filter(diagnosis='Should Not Save Without Exam Date').exists())

        # 2. Valid POST with examination_date succeeds
        exam_day = (date.today() - timedelta(days=1)).strftime('%Y-%m-%d')
        resp_ok = self.client.post(reverse('clinical_create', args=[self.patient.mr_no]), {
            'action': 'save_draft',
            'diagnosis': 'Medulloblastoma',
            'examination_date': exam_day,
            'discussion_purpose': str(self.purpose.purpose_id),
        })
        self.assertEqual(resp_ok.status_code, 302)
        clin = ClinicalDetails.objects.filter(patient=self.patient, diagnosis='Medulloblastoma').first()
        self.assertIsNotNone(clin)
        self.assertEqual(clin.examination_date.strftime('%Y-%m-%d'), exam_day)

        # 3. Add Imaging with Context -> double-click edit renders -> edit updates context -> blocked after approval
        img_type = ImagingType.objects.create(name='MRI')
        img_site = ImagingSite.objects.create(name='Brain')
        resp_add_img = self.client.post(reverse('investigation_add', args=[clin.clinical_id, 'imaging']), {
            'imaging_date': date.today().strftime('%Y-%m-%d'),
            'imaging_type': str(img_type.id),
            'site': str(img_site.id),
            'context': 'Pre Op',
            'details': 'Posterior fossa mass',
            'impression': 'Medulloblastoma',
        })
        self.assertEqual(resp_add_img.status_code, 302)
        img = ImagingInvestigation.objects.get(clinical_details=clin)
        self.assertEqual(img.context, 'Pre Op')

        resp_clin_page = self.client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertContains(resp_clin_page, 'Pre Op')
        self.assertContains(resp_clin_page, 'openEditInvestigationModal(this)')

        resp_edit_img = self.client.post(reverse('investigation_edit', args=['imaging', img.id]), {
            'imaging_date': date.today().strftime('%Y-%m-%d'),
            'imaging_type': str(img_type.id),
            'site': str(img_site.id),
            'context': 'Post-op',
            'details': 'Post-resection cavity',
            'impression': 'No residual tumor',
        })
        self.assertEqual(resp_edit_img.status_code, 302)
        img.refresh_from_db()
        self.assertEqual(img.context, 'Post-op')
        self.assertEqual(img.impression, 'No residual tumor')

        # 4. Dedicated Save MDT Purpose updates Clinical Summary PDF immediately
        alt_purpose = DiscussionPurpose.objects.create(name='Radiology / Imaging Review', display_order=2)
        resp_purpose = self.client.post(reverse('clinical_edit', args=[clin.clinical_id]), {
            'action': 'save_mdt_purpose',
            'discussion_purpose': str(alt_purpose.purpose_id),
            'mdt_discussion_for': 'Check residual disease and spinal mets',
        })
        self.assertEqual(resp_purpose.status_code, 302)
        resp_summary = self.client.get(reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertEqual(resp_summary.status_code, 200)
        self.assertContains(resp_summary, 'Radiology / Imaging Review')
        self.assertContains(resp_summary, 'Check residual disease and spinal mets')
        self.assertContains(resp_summary, 'Post-op')

        # 5. Once MDT is Approved/Finalized, double-click edit is disabled and investigation_edit is blocked
        clin.status = 'Approved'
        clin.save()
        resp_locked_page = self.client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertNotContains(resp_locked_page, 'ondblclick="openEditInvestigationModal(this)"')
        resp_edit_blocked = self.client.post(reverse('investigation_edit', args=['imaging', img.id]), {
            'imaging_date': date.today().strftime('%Y-%m-%d'),
            'imaging_type': str(img_type.id),
            'site': str(img_site.id),
            'context': 'Post chemo',
            'details': 'Should not update',
            'impression': 'Should not update',
        })
        self.assertEqual(resp_edit_blocked.status_code, 302)
        img.refresh_from_db()
        self.assertEqual(img.context, 'Post-op')

    def test_pastel_blue_multi_purpose_calibri_pdf_and_patient_pdf_icon(self):
        p2 = DiscussionPurpose.objects.create(name='Surgical Planning', display_order=2)
        p3 = DiscussionPurpose.objects.create(name='Radiotherapy Planning', display_order=3)

        # 1. Create episode with multiple selected MDT discussion purposes
        resp_create = self.client.post(reverse('clinical_create', args=[self.patient.mr_no]), {
            'action': 'save_draft',
            'diagnosis': 'Ependymoma',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'discussion_purposes_submitted': '1',
            'discussion_purposes': [str(self.purpose.purpose_id), str(p2.purpose_id)],
            'mdt_discussion_for': 'Assess safe maximal resection margins',
        })
        self.assertEqual(resp_create.status_code, 302)
        clin = ClinicalDetails.objects.filter(patient=self.patient, diagnosis='Ependymoma').first()
        self.assertIsNotNone(clin)
        self.assertEqual(
            clin.discussion_purpose_display,
            f"{self.purpose.name}, Surgical Planning"
        )

        # 2. Clinical page has pastel blue History/Exam section and multi-select checkboxes
        resp_edit = self.client.get(reverse('clinical_edit', args=[clin.clinical_id]))
        self.assertEqual(resp_edit.status_code, 200)
        self.assertContains(resp_edit, '#eff6ff')
        self.assertContains(resp_edit, 'purpose-multi-checkbox')
        self.assertContains(resp_edit, 'openClinicalSummaryPdf')

        # 3. AJAX save_mdt_purpose updates multi-select purposes and Clinical Summary PDF uses Calibri 10pt / 1.5
        resp_ajax = self.client.post(
            reverse('clinical_edit', args=[clin.clinical_id]),
            {
                'action': 'save_mdt_purpose',
                'discussion_purposes_submitted': '1',
                'discussion_purposes': [str(p2.purpose_id), str(p3.purpose_id)],
                'mdt_discussion_for': 'Timing of CSI after resection',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_ajax.status_code, 200)
        self.assertTrue(resp_ajax.json().get('ok'))

        BloodInvestigation.objects.create(
            clinical_details=clin,
            test_date=date.today(),
            specimen_type=BloodSpecimenType.objects.get_or_create(name='CBC Test')[0],
            details='Hb 11.4 g/dL, WBC 6200',
        )

        resp_pdf = self.client.get(reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertContains(resp_pdf, 'Calibri')
        self.assertContains(resp_pdf, 'font-size: 10pt;')
        self.assertContains(resp_pdf, 'line-height: 1.5;')
        self.assertContains(resp_pdf, 'Present Age:')
        self.assertNotContains(resp_pdf, 'Age at Presentation:')
        self.assertContains(resp_pdf, '<div class="section-title">MDT Purpose</div>')
        self.assertContains(resp_pdf, 'MDT Discussion Purpose:')
        self.assertContains(resp_pdf, '<div class="ps-3">Surgical Planning</div>')
        self.assertContains(resp_pdf, '<div class="ps-3">Radiotherapy Planning</div>')
        self.assertContains(resp_pdf, 'Specific Clinical Questions for MDT Panel:')
        self.assertContains(resp_pdf, 'Timing of CSI after resection')
        # MDT Purpose appears after Diagnostic Investigations Summary
        pdf_html = resp_pdf.content.decode('utf-8')
        self.assertGreater(
            pdf_html.index('MDT Purpose'),
            pdf_html.index('Diagnostic Investigations Summary')
        )

        # 4. Patient directory and detail history table both expose PDF button
        resp_dir = self.client.get(reverse('patient_search'))
        self.assertEqual(resp_dir.status_code, 200)
        self.assertContains(resp_dir, reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertContains(resp_dir, 'bi-file-earmark-pdf-fill')

        resp_pt = self.client.get(reverse('patient_search') + f'?mr={self.patient.mr_no}')
        self.assertEqual(resp_pt.status_code, 200)
        self.assertContains(resp_pt, reverse('report_clinical_summary', args=[clin.clinical_id]))
        self.assertContains(resp_pt, 'bi-file-earmark-pdf-fill')
        # Patient history table stacks each purpose vertically
        self.assertContains(resp_pt, '<div class="fw-semibold text-primary">Surgical Planning</div>')
        self.assertContains(resp_pt, '<div class="fw-semibold text-primary">Radiotherapy Planning</div>')

        # 5. Scheduled MDT views (MDT By Date, Dashboard, Consensus Form, Live Presentation) also stack all selected purposes
        from django.utils import timezone
        today = timezone.localdate()
        clin.date_mdt_planned = today
        clin.status = 'Scheduled'
        clin.save(update_fields=['date_mdt_planned', 'status'])

        resp_sched = self.client.get(
            reverse('mdt_by_date') + f'?from_date={today.isoformat()}&to_date={today.isoformat()}'
        )
        self.assertEqual(resp_sched.status_code, 200)
        self.assertContains(resp_sched, f'<code class="fw-bold fs-6">{self.patient.mr_no}</code>')
        self.assertNotContains(resp_sched, f'MR: <code>{self.patient.mr_no}</code>')
        self.assertContains(resp_sched, '<div class="fw-semibold text-primary">Surgical Planning</div>')
        self.assertContains(resp_sched, '<div class="fw-semibold text-primary mb-1">Radiotherapy Planning</div>')
        self.assertNotContains(resp_sched, 'Surgical Planning, Radiotherapy Planning')

        resp_dash = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertContains(resp_dash, '<small class="text-muted d-block">Surgical Planning</small>')
        self.assertContains(resp_dash, '<small class="text-muted d-block">Radiotherapy Planning</small>')

        cons = MDTConsensus.objects.create(
            clinical_details=clin,
            mdt_id=f'MDT-MULTI-{clin.clinical_id}',
            status='Draft',
        )
        resp_cons = self.client.get(reverse('consensus_edit', args=[cons.consensus_id]))
        self.assertEqual(resp_cons.status_code, 200)
        self.assertContains(resp_cons, '<div class="fw-bold text-primary" style="font-size: 0.82rem;">Surgical Planning</div>')
        self.assertContains(resp_cons, '<div class="fw-bold text-primary" style="font-size: 0.82rem;">Radiotherapy Planning</div>')

        resp_live = self.client.get(reverse('live_presentation', args=[cons.consensus_id]))
        self.assertEqual(resp_live.status_code, 200)
        self.assertContains(resp_live, '<span class="badge bg-primary">Surgical Planning</span>')
        self.assertContains(resp_live, '<span class="badge bg-primary">Radiotherapy Planning</span>')

    def test_pdf_reports_only_populate_entered_data(self):
        minimal_patient = Patient.objects.create(
            mr_no='MR_PDF_MIN',
            name='Minimal PDF Patient',
            sex='F',
            date_of_birth=date.today() - timedelta(days=900),
        )
        minimal_clin = ClinicalDetails.objects.create(
            patient=minimal_patient,
            diagnosis='Hepatoblastoma',
            status='Draft',
        )
        resp_summary = self.client.get(reverse('report_clinical_summary', args=[minimal_clin.clinical_id]))
        self.assertEqual(resp_summary.status_code, 200)
        self.assertContains(resp_summary, 'Minimal Pdf Patient')
        self.assertContains(resp_summary, 'Hepatoblastoma')
        for forbidden in [
            'Pending Approval',
            'Not specified',
            'Height / Weight &amp; Vitals',
            'Clinical Presentation &amp; History',
            'None entered.',
            'Diagnostic Investigations Summary',
            'No diagnostic investigations',
            'No details recorded.',
            'Initial Staging',
            'General consensus and treatment sequencing.',
            'Medical Officer',
            'Primary Site:',
        ]:
            self.assertNotContains(resp_summary, forbidden)

        minimal_cons = MDTConsensus.objects.create(
            clinical_details=minimal_clin,
            status='Draft',
        )
        resp_full = self.client.get(reverse('report_mdt_full', args=[minimal_cons.consensus_id]))
        self.assertEqual(resp_full.status_code, 200)
        self.assertContains(resp_full, 'Minimal Pdf Patient')
        self.assertContains(resp_full, 'Hepatoblastoma')
        for forbidden in [
            'Not specified',
            'None entered.',
            'No diagnostic investigations',
            'No detailed notes.',
            'Initial Staging',
            'General staging and management.',
            'Dr. Paediatric Oncologist',
            'Multidisciplinary Deliberations',
            'Formal Multidisciplinary Consensus Decision',
            'Clinical Fellow',
            'Approved &amp; Signed by:',
            'Primary Site:',
        ]:
            self.assertNotContains(resp_full, forbidden)

        # Populating real attendees & discussion renders them cleanly without fabrications
        minimal_clin.height = 100.0
        minimal_clin.weight = 16.0
        minimal_clin.presenting_complaints = 'Abdominal distension for 3 weeks'
        minimal_clin.save()
        minimal_cons.attendees = 'Dr. Test Med Onc, Dr. Test Surg Onc'
        minimal_cons.mdt_discussion = 'Review resectability after 2 cycles.'
        minimal_cons.consensus = 'Start PLADO chemotherapy.'
        minimal_cons.save()
        resp_full_pop = self.client.get(reverse('report_mdt_full', args=[minimal_cons.consensus_id]))
        self.assertEqual(resp_full_pop.status_code, 200)
        self.assertContains(resp_full_pop, 'Dr. Test Med Onc, Dr. Test Surg Onc')
        self.assertContains(resp_full_pop, 'Abdominal distension for 3 weeks')
        self.assertContains(resp_full_pop, 'Start PLADO chemotherapy.')
        self.assertNotContains(resp_full_pop, 'Dr. Paediatric Surgical Oncologist, Dr. Radiation Oncologist')

    def test_login_no_cache_and_friendly_csrf_failure_page(self):
        """
        GET /login/ sets no-store/no-cache headers + csrftoken cookie to prevent stale bfcache tabs,
        and CSRF failures render a friendly 403 recovery card instead of Django's DEBUG=True wall.
        """
        from django.conf import settings
        from django.test import Client
        csrf_client = Client(enforce_csrf_checks=True)
        resp_get = csrf_client.get(reverse('login'))
        self.assertEqual(resp_get.status_code, 200)
        cache_header = resp_get.headers.get('Cache-Control', '')
        self.assertIn('no-store', cache_header)
        self.assertIn('no-cache', cache_header)
        self.assertIn(settings.CSRF_COOKIE_NAME, resp_get.cookies)

        # POST without CSRF cookie/token triggers friendly 403 recovery page
        bad_client = Client(enforce_csrf_checks=True)
        resp_403 = bad_client.post(reverse('login'), {'username': 'u', 'password': 'p'})
        self.assertEqual(resp_403.status_code, 403)
        self.assertContains(resp_403, 'Reload Login Page', status_code=403)
        self.assertNotContains(resp_403, 'DEBUG=True', status_code=403)

    def test_subpath_prefix_pead_db_urls_and_static(self):
        """
        With FORCE_SCRIPT_NAME='/pead_db' and STATIC_URL='/pead_db/static/',
        navigation links, Django Admin links, static assets, and JS APP_BASE_URL
        all resolve cleanly under the /pead_db subpath.
        """
        from django.contrib.auth.models import User
        from django.test import Client, override_settings
        from django.urls import set_script_prefix, clear_script_prefix

        admin_user = User.objects.create_superuser('subpath_admin', 'admin@example.com', 'Pass12345!')
        admin_client = Client()
        admin_client.force_login(admin_user)

        set_script_prefix('/pead_db')
        try:
            with override_settings(
                FORCE_SCRIPT_NAME='/pead_db',
                STATIC_URL='/pead_db/static/',
                MEDIA_URL='/pead_db/media/',
            ):
                self.assertEqual(reverse('login'), '/pead_db/login/')
                self.assertEqual(reverse('admin:index'), '/pead_db/admin/')
                self.assertEqual(
                    reverse('admin:mdt_discussionpurpose_changelist'),
                    '/pead_db/admin/mdt/discussionpurpose/',
                )

                resp_dash = admin_client.get('/')
                self.assertEqual(resp_dash.status_code, 200)
                self.assertContains(resp_dash, '/pead_db/static/css/compact_clinical.css')
                self.assertContains(resp_dash, '/pead_db/static/js/compact_clinical.js')
                self.assertContains(resp_dash, 'href="/pead_db/admin/"')
                self.assertContains(resp_dash, 'window.APP_BASE_URL = "/pead_db/".replace')

                resp_lookup = admin_client.get('/lookups/purposes/')
                self.assertEqual(resp_lookup.status_code, 200)
                self.assertContains(resp_lookup, "fetch('/pead_db/lookups/purpose/reorder/'")

                resp_purp = admin_client.get('/lookups/discussion-purposes/')
                self.assertEqual(resp_purp.status_code, 200)
                self.assertContains(resp_purp, 'href="/pead_db/admin/mdt/discussionpurpose/"')
        finally:
            clear_script_prefix()


class FieldValidationConfigTests(TestCase):
    """Tests Administrator-only Field Validation page & enforcement across Patient intake/edit."""

    def setUp(self):
        from django.contrib.auth.models import User
        from .models import UserProfile

        self.admin_user = User.objects.create_superuser('fv_admin', 'fv_admin@test.local', 'StrongPass#2026')
        UserProfile.objects.create(user=self.admin_user, role='Admin', full_name='FV Admin', is_approved=True)

        self.subadmin_user = User.objects.create_user('fv_subadmin', 'fv_sub@test.local', 'StrongPass#2026')
        UserProfile.objects.create(user=self.subadmin_user, role='SubAdmin', full_name='FV SubAdmin', is_approved=True)

        self.frontdesk_user = User.objects.create_user('fv_fd', 'fv_fd@test.local', 'StrongPass#2026')
        UserProfile.objects.create(user=self.frontdesk_user, role='Front Desk', full_name='FV FrontDesk', is_approved=True)

    def test_validation_config_rbac_and_persistence_and_form_enforcement(self):
        from .models import FieldValidationConfig, AuditLog

        admin_client = Client()
        admin_client.force_login(self.admin_user)
        sub_client = Client()
        sub_client.force_login(self.subadmin_user)
        fd_client = Client()
        fd_client.force_login(self.frontdesk_user)

        # SubAdmin and Front Desk cannot access Field Validations page
        self.assertEqual(sub_client.get(reverse('validation_config')).status_code, 302)
        self.assertEqual(fd_client.get(reverse('validation_config')).status_code, 302)
        self.assertNotContains(sub_client.get(reverse('dashboard')), reverse('validation_config'))

        # Admin sees Field Validations button & page
        resp_dash = admin_client.get(reverse('dashboard'))
        self.assertContains(resp_dash, reverse('validation_config'))
        resp_get = admin_client.get(reverse('validation_config'))
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, 'Hospital / MR Number')
        self.assertContains(resp_get, 'Phone / Contact Number')

        # Admin configures exact 11-digit numeric MR and mandatory exact 10-digit numeric Phone
        resp_save = admin_client.post(reverse('validation_config'), {
            'mr_is_active': '1',
            'mr_validation_mode': 'exact',
            'mr_exact_length': '11',
            'mr_min_length': '4',
            'mr_max_length': '20',
            'mr_numeric_only': '1',
            'mr_custom_regex': r'^20\d{9}$',
            'mr_custom_error_message': '',
            'ph_is_active': '1',
            'ph_validation_mode': 'exact',
            'ph_exact_length': '10',
            'ph_min_length': '10',
            'ph_max_length': '15',
            'ph_numeric_only': '1',
            'ph_custom_regex': '',
            'ph_custom_error_message': '',
        })
        self.assertRedirects(resp_save, reverse('validation_config'))

        mr_cfg = FieldValidationConfig.objects.get(field_name='mr_no')
        ph_cfg = FieldValidationConfig.objects.get(field_name='phone_no')
        self.assertEqual(mr_cfg.validation_mode, 'exact')
        self.assertEqual(mr_cfg.exact_length, 11)
        self.assertTrue(mr_cfg.numeric_only)
        self.assertFalse(mr_cfg.allow_blank)
        self.assertEqual(ph_cfg.validation_mode, 'exact')
        self.assertEqual(ph_cfg.exact_length, 10)
        self.assertFalse(ph_cfg.allow_blank)
        self.assertTrue(AuditLog.objects.filter(action='VALIDATION_CONFIG_UPDATE').exists())

        # Invalid MR (non-numeric) and blank phone rejected on patient_create
        resp_bad = fd_client.post(reverse('patient_create'), {
            'mr_no': 'ABC12345678',
            'name': 'Validation Test Patient',
            'sex': 'M',
            'date_of_birth': '2020-01-01',
            'phone': '',
            'country': 'India',
        })
        self.assertEqual(resp_bad.status_code, 200)
        self.assertContains(resp_bad, 'must contain only numbers')
        self.assertContains(resp_bad, 'is required and cannot be blank')

        # Wrong length MR + bad alternate phone rejected
        resp_bad_len = fd_client.post(reverse('patient_create'), {
            'mr_no': '2026001',
            'name': 'Validation Test Patient',
            'sex': 'M',
            'date_of_birth': '2020-01-01',
            'phone': '9876543210',
            'phone_alternate': '12345',
            'country': 'India',
        })
        self.assertEqual(resp_bad_len.status_code, 200)
        self.assertContains(resp_bad_len, 'must be exactly 11 digits')
        self.assertContains(resp_bad_len, 'must be exactly 10 digits')

        # Valid 11-digit MR matching regex and 10-digit phone succeeds
        resp_ok = fd_client.post(reverse('patient_create'), {
            'mr_no': '20260012345',
            'name': 'Validation Passed Patient',
            'sex': 'F',
            'date_of_birth': '2020-05-10',
            'phone': '9876543210',
            'phone_alternate': '',
            'country': 'India',
        })
        self.assertEqual(resp_ok.status_code, 302)
        pt = Patient.objects.get(mr_no='20260012345')

        # Editing patient also enforces configured rules (e.g. bad phone blocked)
        pt.is_locked = False
        pt.save(update_fields=['is_locked'])
        resp_edit_bad = admin_client.post(reverse('patient_edit', args=[pt.mr_no]), {
            'mr_no': '20260012345',
            'name': 'Validation Passed Patient',
            'sex': 'F',
            'date_of_birth': '2020-05-10',
            'phone': '999',
            'country': 'India',
        })
        self.assertEqual(resp_edit_bad.status_code, 200)
        self.assertContains(resp_edit_bad, 'must be exactly 10 digits')


class DualFolderScheduledBackupAndImportTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='bk_admin', password='StrongAdmin#2026!', email='bkadmin@kmio.org')
        UserProfile.objects.create(user=self.admin, role='Admin', full_name='Backup Admin')

        self.consult = User.objects.create_user(username='bk_consult', password='StrongUser#2026!', first_name='Ravi')
        UserProfile.objects.create(user=self.consult, role='Consultant', full_name='Dr. Ravi Shankar', prefix='Dr.')

        self.purpose = DiscussionPurpose.objects.create(name='Initial Staging & Treatment Planning', display_order=1)
        self.client = Client()
        self.client.login(username='bk_admin', password='StrongAdmin#2026!')

    def test_dual_folder_naming_schedule_and_zero_duplicate_import_with_users(self):
        import os
        import re
        import tempfile
        from datetime import datetime, time as dt_time
        from django.utils import timezone
        from django.core.management import call_command
        from mdt.backup_service import create_backup, is_scheduled_backup_due, run_scheduled_backup_if_due, merge_backup_into_database, list_backups

        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            # 1. Admin configures 2 backup folders + Daily schedule via Backup Manager UI
            resp_cfg = self.client.post(reverse('backup_manager'), {
                'action': 'save_settings',
                'backup_directory': dir1,
                'secondary_backup_directory': dir2,
                'schedule_frequency': 'daily',
                'schedule_time': '22:30',
                'schedule_weekday': '6',
                'include_media': '1',
                'auto_backup_on_mdt_finalization': '1',
            })
            self.assertEqual(resp_cfg.status_code, 302)
            setting = BackupSetting.get_settings()
            self.assertEqual(os.path.realpath(setting.get_active_directory()), os.path.realpath(dir1))
            self.assertEqual(os.path.realpath(setting.get_secondary_directory()), os.path.realpath(dir2))
            self.assertEqual(setting.schedule_frequency, 'daily')
            self.assertEqual(setting.schedule_time, dt_time(22, 30))

            # UI renders both folders and schedule controls
            resp_page = self.client.get(reverse('backup_manager'))
            self.assertEqual(resp_page.status_code, 200)
            self.assertContains(resp_page, 'Backup Folder 1')
            self.assertContains(resp_page, 'Backup Folder 2')
            self.assertContains(resp_page, 'dd_mm_yy_mm_hh_xxxx.zip')
            self.assertContains(resp_page, 'Secondary Mirror Folder Archives')

            # 2. Seed Patient, Draft Clinical Details (without mdt_id or date_mdt_planned), Scheduled Clinical + MDT Consensus
            pt = Patient.objects.create(
                mr_no='MR_BK_101',
                name='Backup Import Child',
                sex='M',
                date_of_birth=date(2020, 4, 15),
                diagnosis='Retinoblastoma',
                entered_by='bk_consult',
            )
            clin_draft = ClinicalDetails.objects.create(
                patient=pt,
                diagnosis='Retinoblastoma',
                presenting_complaints='Leukocoria left eye',
                status='Draft',
                entered_by='bk_consult',
            )
            clin_sched = ClinicalDetails.objects.create(
                patient=pt,
                mdt_id='PED20260000777',
                diagnosis='Retinoblastoma Group D',
                date_mdt_planned=date.today() + timedelta(days=3),
                status='Scheduled',
                discussion_purpose=self.purpose,
                entered_by='bk_consult',
            )
            cons = MDTConsensus.objects.create(
                clinical_details=clin_sched,
                mdt_id='PED20260000777',
                attendees='Dr. Ravi Shankar',
                mdt_discussion='Evaluate systemic vs intra-arterial chemotherapy',
                consensus='Start VEC chemotherapy cycles',
                status='Approved',
                entered_by='bk_consult',
            )
            cons.attendee_users.add(self.consult)

            # 3. Scheduled check before 22:30 is False; at 22:35 is True; executes & copies to BOTH folders with dd_mm_yy_mm_hh_xxxx.zip
            tz = timezone.get_current_timezone()
            before_dt = timezone.make_aware(datetime.combine(date.today(), dt_time(22, 15)), tz)
            due_dt = timezone.make_aware(datetime.combine(date.today(), dt_time(22, 35)), tz)
            self.assertFalse(is_scheduled_backup_due(setting, now_local=before_dt))
            self.assertTrue(is_scheduled_backup_due(setting, now_local=due_dt))

            res_sched = run_scheduled_backup_if_due(force=False, now_local=due_dt)
            self.assertIsNotNone(res_sched)
            fname = res_sched['filename']
            self.assertRegex(fname, r'^\d{2}_\d{2}_\d{2}_\d{2}_\d{2}_\d{4}\.zip$')
            self.assertTrue(os.path.exists(os.path.join(dir1, fname)))
            self.assertTrue(os.path.exists(os.path.join(dir2, fname)))
            self.assertGreaterEqual(res_sched['manifest']['db_records']['users'], 2)

            # Should NOT run again for the same day/slot once completed
            setting.refresh_from_db()
            self.assertFalse(is_scheduled_backup_due(setting, now_local=due_dt))

            # Weekly schedule check: only due on configured weekday
            setting.schedule_frequency = 'weekly'
            setting.schedule_weekday = (due_dt.weekday() + 1) % 7
            setting.last_scheduled_backup_at = None
            setting.save()
            self.assertFalse(is_scheduled_backup_due(setting, now_local=due_dt))
            setting.schedule_weekday = due_dt.weekday()
            setting.save()
            self.assertTrue(is_scheduled_backup_due(setting, now_local=due_dt))
            call_command('run_scheduled_backup', '--force')
            self.assertGreaterEqual(len(list_backups(dir1)), 2)
            self.assertGreaterEqual(len(list_backups(dir2)), 2)

            # Download endpoint works for secondary folder too
            resp_dl_sec = self.client.get(reverse('backup_download', args=[fname]) + '?folder=secondary')
            self.assertEqual(resp_dl_sec.status_code, 200)
            resp_dl_sec.close()

            # 4. Simulate data loss (delete patient/episodes/consensus + deleted user), import backup, AND import AGAIN -> ZERO duplicates!
            backup_path = os.path.join(dir2, fname)
            MDTConsensus.objects.all().delete()
            ClinicalDetails.objects.all().delete()
            Patient.objects.all().delete()
            User.objects.filter(username='bk_consult').delete()

            merge1 = merge_backup_into_database(backup_path, user=self.admin)
            self.assertTrue(merge1['success'])
            self.assertEqual(merge1['users_added'], 1)
            self.assertEqual(merge1['patients_added'], 1)
            self.assertEqual(merge1['clinical_added'], 2)
            self.assertEqual(merge1['consensus_added'], 1)
            self.assertTrue(User.objects.filter(username='bk_consult').exists())
            restored_cons = MDTConsensus.objects.get(mdt_id='PED20260000777')
            self.assertEqual(restored_cons.status, 'Draft')
            self.assertTrue(restored_cons.attendee_users.filter(username='bk_consult').exists())

            # Re-importing the exact same backup a second time creates ZERO duplicates at User, Patient, Clinical, and MDT levels!
            merge2 = merge_backup_into_database(backup_path, user=self.admin)
            self.assertEqual(merge2['users_added'], 0)
            self.assertEqual(merge2['patients_added'], 0)
            self.assertEqual(merge2['clinical_added'], 0)
            self.assertEqual(merge2['consensus_added'], 0)
            self.assertEqual(User.objects.filter(username='bk_consult').count(), 1)
            self.assertEqual(Patient.objects.filter(mr_no='MR_BK_101').count(), 1)
            self.assertEqual(ClinicalDetails.objects.filter(patient__mr_no='MR_BK_101').count(), 2)
            self.assertEqual(MDTConsensus.objects.filter(mdt_id='PED20260000777').count(), 1)


class TitleCaseFormattingTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(
            username='tc_admin', password='Password#123', first_name='System Admin', is_staff=True, is_superuser=True
        )
        UserProfile.objects.create(user=self.admin, role='Admin', full_name='System Admin', is_approved=True)
        self.client.force_login(self.admin)
        self.purpose = DiscussionPurpose.objects.create(name='Initial Staging', is_active=True)

    def test_format_title_case_helper_and_end_to_end_flows(self):
        from .text_utils import format_title_case

        self.assertEqual(format_title_case('john doe'), 'John Doe')
        self.assertEqual(format_title_case('RAVI   KUMAR'), 'Ravi Kumar')
        self.assertEqual(format_title_case("ewing's sarcoma"), "Ewing's Sarcoma")
        self.assertEqual(format_title_case('non-hodgkin lymphoma'), 'Non-Hodgkin Lymphoma')

        # 1. Patient creation & edit normalize Patient.name to Title Case
        resp_pt = self.client.post(reverse('patient_create'), {
            'mr_no': 'MRTC9001',
            'name': 'arjun   SHARMA',
            'sex': 'M',
            'date_of_birth': '2019-04-10',
            'country': 'India',
        })
        self.assertEqual(resp_pt.status_code, 302)
        pt = Patient.objects.get(mr_no='MRTC9001')
        self.assertEqual(pt.name, 'Arjun Sharma')

        # 2. User creation & edit normalize User.first_name and UserProfile.full_name (keeping username lowercase)
        resp_u = self.client.post(reverse('user_create'), {
            'username': 'dr_kavitha',
            'prefix': 'Dr.',
            'first_name': 'KAVITHA   nair',
            'email': 'kavitha@example.org',
            'password': 'StrongPass#123',
            'role': 'Consultant',
        })
        self.assertEqual(resp_u.status_code, 302)
        u = User.objects.get(username='dr_kavitha')
        self.assertEqual(u.username, 'dr_kavitha')
        self.assertEqual(u.first_name, 'Kavitha Nair')
        self.assertEqual(u.profile.full_name, 'Kavitha Nair')

        # Panel member name auto-formats too
        resp_pm = self.client.post(reverse('api_add_panel_member'), {
            'name': 'dr. visiting ONCOLOGIST',
            'specialty': 'Medical Oncology',
        })
        self.assertEqual(resp_pm.status_code, 200)
        self.assertEqual(resp_pm.json()['name'], 'Dr. Visiting Oncologist')

        # 3. Diagnosis model, Clinical episode, and Consensus update all enforce Title Case on Diagnosis
        resp_diag = self.client.post(reverse('diagnosis_detail', args=[pt.mr_no]), {
            'diagnosis_description': "ewing's   SARCOMA",
            'is_current': '1',
        })
        self.assertEqual(resp_diag.status_code, 302)
        pt.refresh_from_db()
        self.assertEqual(pt.diagnosis, "Ewing's Sarcoma")
        self.assertEqual(pt.diagnoses.first().diagnosis_description, "Ewing's Sarcoma")

        resp_clin = self.client.post(reverse('clinical_create', args=[pt.mr_no]), {
            'action': 'schedule_mdt',
            'diagnosis': 'acute LYMPHOBLASTIC leukemia',
            'diagnosis_certainty': 'Provisional',
            'examination_date': date.today().strftime('%Y-%m-%d'),
            'additional_diagnoses_submitted': '1',
            'additional_diagnosis_text': ['tumor lysis SYNDROME'],
            'additional_diagnosis_certainty': ['Final'],
            'date_mdt_planned': (date.today() + timedelta(days=2)).strftime('%Y-%m-%d'),
            'discussion_purpose': str(self.purpose.purpose_id),
        })
        self.assertEqual(resp_clin.status_code, 302)
        clin = ClinicalDetails.objects.filter(patient=pt).first()
        self.assertEqual(clin.diagnosis, 'Acute Lymphoblastic Leukemia')
        self.assertEqual(clin.additional_diagnoses, [{'diagnosis': 'Tumor Lysis Syndrome', 'certainty': 'Final'}])
        self.assertEqual(clin.secondary_diagnoses, 'Tumor Lysis Syndrome (Final)')


class InactivityAutoLogoutTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='idle_doc', password='StrongPass#123', first_name='Idle Doctor'
        )
        UserProfile.objects.create(user=self.user, role='Consultant', full_name='Idle Doctor', is_approved=True)
        self.client.force_login(self.user)

    def test_five_minute_inactivity_auto_logout_server_and_client(self):
        import time as pytime
        from django.conf import settings

        self.assertEqual(settings.SESSION_COOKIE_AGE, 300)

        # 1. Dashboard renders 300s idle timer, warning modal, and keepalive endpoint
        resp_dash = self.client.get(reverse('dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        self.assertContains(resp_dash, 'window.IDLE_LOGOUT_SECONDS = 300;')
        self.assertContains(resp_dash, 'modalIdleWarning')
        self.assertContains(resp_dash, 'api/session-keepalive/')

        # 2. Keepalive endpoint works while session is active
        resp_ka = self.client.get(reverse('api_session_keepalive'))
        self.assertEqual(resp_ka.status_code, 200)
        self.assertEqual(resp_ka.json(), {'ok': True, 'timeout_seconds': 300})

        # 3. After >300s of inactivity, HTML navigation logs out and redirects to login
        sess = self.client.session
        sess['_last_activity_ts'] = pytime.time() - 305
        sess.save()

        resp_expired = self.client.get(reverse('dashboard'))
        self.assertRedirects(resp_expired, reverse('login'))
        self.assertFalse(resp_expired.wsgi_request.user.is_authenticated)
        self.assertTrue(
            AuditLog.objects.filter(username='idle_doc', action='AUTO_LOGOUT_INACTIVITY').exists()
        )

        # 4. Expired AJAX request returns 401 session_expired
        self.client.force_login(self.user)
        self.client.get(reverse('dashboard'))
        sess = self.client.session
        sess['_last_activity_ts'] = pytime.time() - 305
        sess.save()
        resp_ajax = self.client.get(
            reverse('api_session_keepalive'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_ajax.status_code, 401)
        self.assertTrue(resp_ajax.json().get('session_expired'))

        # 5. Browser-triggered /logout/?reason=inactivity logs out with audit entry
        self.client.force_login(self.user)
        AuditLog.objects.filter(username='idle_doc', action='AUTO_LOGOUT_INACTIVITY').delete()
        resp_client_idle = self.client.get(reverse('logout') + '?reason=inactivity')
        self.assertRedirects(resp_client_idle, reverse('login'))
        self.assertTrue(
            AuditLog.objects.filter(username='idle_doc', action='AUTO_LOGOUT_INACTIVITY').exists()
        )






