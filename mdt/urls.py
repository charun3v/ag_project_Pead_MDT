from django.urls import path
from . import views

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('api/session-keepalive/', views.session_keepalive_view, name='api_session_keepalive'),
    path('accounts/register/', views.register_account_view, name='register_account'),
    
    # Patient URLs
    path('patients/search/', views.patient_search, name='patient_search'),
    path('patients/new/', views.patient_create, name='patient_create'),
    path('patients/<str:mr_no>/edit/', views.patient_edit, name='patient_edit'),
    path('patients/<str:mr_no>/delete/', views.patient_delete_view, name='patient_delete'),
    path('patients/<str:mr_no>/diagnosis/', views.diagnosis_detail_view, name='diagnosis_detail'),
    path('patients/<str:mr_no>/diagnosis/<int:diagnosis_id>/', views.diagnosis_detail_view, name='diagnosis_edit'),
    path('patients/<str:mr_no>/diagnosis/delete/<int:diagnosis_id>/', views.diagnosis_delete_view, name='diagnosis_delete'),
    path('patients/<str:mr_no>/diagnosis/set-primary/<int:diagnosis_id>/', views.diagnosis_set_primary_view, name='diagnosis_set_primary'),
    path('patients/<str:mr_no>/reports/upload/', views.uploaded_report_add_view, name='uploaded_report_add'),
    path('reports/uploaded/<int:report_id>/edit/', views.uploaded_report_edit_view, name='uploaded_report_edit'),
    path('reports/uploaded/<int:report_id>/delete/', views.uploaded_report_delete_view, name='uploaded_report_delete'),
    path('clinical/photo/<int:photo_id>/delete/', views.clinical_photo_delete_view, name='clinical_photo_delete'),
    path('api/districts/', views.api_districts, name='api_districts'),
    path('api/patients/check-duplicates/', views.api_check_duplicate_patient, name='api_check_duplicate_patient'),
    
    # MDT by Date Search & Schedule Management
    path('mdt/by-date/', views.mdt_by_date_view, name='mdt_by_date'),
    path('mdt/schedule-settings/', views.mdt_schedule_settings_view, name='mdt_schedule_settings'),
    
    # Clinical Presentation URLs
    path('clinical/new/<str:mr_no>/', views.clinical_create, name='clinical_create'),
    path('clinical/followup/<str:mr_no>/<int:prev_clinical_id>/', views.clinical_create_followup, name='clinical_create_followup'),
    path('clinical/<int:clinical_id>/', views.clinical_edit, name='clinical_edit'),
    path('clinical/<int:clinical_id>/start-mdt/', views.start_mdt_view, name='start_mdt'),
    path('clinical/<int:clinical_id>/reschedule/', views.clinical_reschedule, name='clinical_reschedule'),
    path('clinical/<int:clinical_id>/delete/', views.clinical_delete_view, name='clinical_delete'),
    path('clinical/<int:clinical_id>/inv/add/<str:inv_type>/', views.investigation_add, name='investigation_add'),
    path('investigation/edit/<str:inv_type>/<int:inv_id>/', views.investigation_edit, name='investigation_edit'),
    path('investigation/delete/<str:inv_type>/<int:inv_id>/', views.investigation_delete, name='investigation_delete'),
    
    # MDT Consensus URLs
    path('consensus/<int:consensus_id>/', views.consensus_edit, name='consensus_edit'),
    path('consensus/<int:consensus_id>/live/', views.live_presentation, name='live_presentation'),
    
    # Reports
    path('reports/clinical/<int:clinical_id>/', views.report_clinical_summary, name='report_clinical_summary'),
    path('reports/mdt/<int:consensus_id>/', views.report_mdt_full, name='report_mdt_full'),
    
    # User Account Management (Admin / SubAdmin)
    path('users/', views.user_list_view, name='user_list'),
    path('users/new/', views.user_create_view, name='user_create'),
    path('users/<int:user_id>/approve/', views.user_approve_view, name='user_approve'),
    path('users/<int:user_id>/reject/', views.user_reject_view, name='user_reject'),
    path('users/<int:user_id>/edit/', views.user_edit_view, name='user_edit'),
    path('users/<int:user_id>/toggle-active/', views.user_toggle_active_view, name='user_toggle_active'),
    path('users/<int:user_id>/toggle-quick-add/', views.user_toggle_quick_add_view, name='user_toggle_quick_add'),
    path('users/<int:user_id>/delete/', views.user_delete_view, name='user_delete'),
    
    # Data Export (Admin / SubAdmin)
    path('export/', views.export_hub_view, name='export_hub'),
    path('export/patients/', views.export_patients_csv_view, name='export_patients_csv'),
    path('export/mdt/', views.export_mdt_csv_view, name='export_mdt_csv'),
    path('export/investigations/', views.export_investigations_csv_view, name='export_investigations_csv'),
    path('export/audit-logs/', views.export_audit_logs_csv_view, name='export_audit_logs_csv'),
    path('export/all-zip/', views.export_all_zip_view, name='export_all_zip'),

    # Reference Lookups Management (Scheduler Database Design)
    path('lookups/', views.lookup_manager_view, name='lookup_manager'),
    path('validations/', views.validation_config_view, name='validation_config'),
    path('lookups/discussion-purposes/', views.manage_purposes_view, name='manage_purposes'),
    path('lookups/<str:category>/', views.lookup_manager_view, name='lookup_manager_category'),
    path('lookups/<str:category>/add/', views.lookup_add_view, name='lookup_add'),
    path('lookups/<str:category>/<int:item_id>/edit/', views.lookup_edit_view, name='lookup_edit'),
    path('lookups/<str:category>/<int:item_id>/toggle/', views.lookup_toggle_view, name='lookup_toggle'),
    path('lookups/<str:category>/<int:item_id>/delete/', views.lookup_delete_view, name='lookup_delete'),
    path('lookups/<str:category>/reorder/', views.lookup_reorder_view, name='lookup_reorder'),
    path('api/discussion-purposes/add/', views.api_add_discussion_purpose, name='api_add_discussion_purpose'),
    path('api/discussion-purposes/reorder/', views.api_reorder_discussion_purposes, name='api_reorder_discussion_purposes'),
    path('api/panel-members/add/', views.api_add_panel_member, name='api_add_panel_member'),

    # Dedicated Gynae-Style Multi-Modality Investigation Pages
    path('clinical/<int:clinical_id>/investigations/', views.investigations_hub_view, name='investigations_hub'),
    path('clinical/<int:clinical_id>/investigations/blood/add/', views.blood_form_view, name='blood_add'),
    path('clinical/<int:clinical_id>/investigations/blood/<int:inv_id>/edit/', views.blood_form_view, name='blood_edit'),
    path('clinical/<int:clinical_id>/investigations/imaging/add/', views.imaging_form_view, name='imaging_add'),
    path('clinical/<int:clinical_id>/investigations/imaging/<int:inv_id>/edit/', views.imaging_form_view, name='imaging_edit'),
    path('clinical/<int:clinical_id>/investigations/pathology/add/', views.pathology_form_view, name='pathology_add'),
    path('clinical/<int:clinical_id>/investigations/pathology/<int:inv_id>/edit/', views.pathology_form_view, name='pathology_edit'),
    path('clinical/<int:clinical_id>/investigations/molecular/add/', views.molecular_form_view, name='molecular_add'),
    path('clinical/<int:clinical_id>/investigations/molecular/<int:inv_id>/edit/', views.molecular_form_view, name='molecular_edit'),
    path('clinical/<int:clinical_id>/investigations/<str:modality>/ai-populate/', views.ai_cdis_populate_view, name='ai_cdis_populate'),
    path('clinical/<int:clinical_id>/investigations/<str:modality>/ai-upload-populate/', views.ai_cdis_upload_and_populate_view, name='ai_cdis_upload_and_populate'),
    path('investigations/<str:inv_type>/<int:inv_id>/confirm/', views.confirm_investigation_view, name='confirm_investigation'),

    # Audit Logs
    path('audit-log/', views.audit_log_view, name='audit_log_view'),

    # Database Backup & Restore Console
    path('backup/', views.backup_manager_view, name='backup_manager'),
    path('backup/browse-dirs/', views.api_browse_backup_dirs, name='api_browse_backup_dirs'),
    path('backup/download/<str:filename>/', views.backup_download_view, name='backup_download'),

    # Authenticated Protected Media Download
    path('media/<path:file_path>', views.protected_media_view, name='protected_media'),
]
