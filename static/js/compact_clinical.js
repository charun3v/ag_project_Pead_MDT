// Compact Clinical Interactive Utilities

function toClinicalTitleCase(value) {
  if (value === null || value === undefined) return value;
  return String(value)
    .split(/\r?\n/)
    .map(function (line) {
      const cleaned = line.replace(/[ \t]+/g, ' ').trim();
      if (!cleaned) return '';
      return cleaned.replace(/(^|[^A-Za-z0-9'\u2019])([A-Za-z])([A-Za-z]*)/g, function (_, pre, first, rest) {
        return pre + first.toUpperCase() + rest.toLowerCase();
      });
    })
    .join('\n')
    .trim();
}
window.toClinicalTitleCase = toClinicalTitleCase;

const TITLE_CASE_SELECTOR = [
  '[data-title-case="true"]',
  'input[name="additional_diagnosis_text"]',
  'input[name="first_name"]',
  '#id_diagnosis_description',
  'input[name="updated_diagnosis"]',
  'input[name="updated_secondary_diagnoses"]',
].join(', ');

document.addEventListener('blur', function (e) {
  const target = e.target;
  if (!target || typeof target.matches !== 'function' || target.disabled || target.readOnly) return;
  if (target.matches(TITLE_CASE_SELECTOR) && typeof target.value === 'string' && target.value.trim()) {
    const formatted = toClinicalTitleCase(target.value);
    if (formatted !== target.value) {
      target.value = formatted;
    }
  }
}, true);

document.addEventListener('submit', function (e) {
  const form = e.target;
  if (!form || typeof form.querySelectorAll !== 'function') return;
  form.querySelectorAll(TITLE_CASE_SELECTOR).forEach(function (el) {
    if (!el.disabled && !el.readOnly && typeof el.value === 'string' && el.value.trim()) {
      const formatted = toClinicalTitleCase(el.value);
      if (formatted !== el.value) {
        el.value = formatted;
      }
    }
  });
}, true);

document.addEventListener('DOMContentLoaded', function () {
  // 0. Global Bootstrap Tooltip Initialization
  if (typeof bootstrap !== 'undefined' && bootstrap.Tooltip) {
    const tooltipTriggerList = document.querySelectorAll('[data-bs-toggle="tooltip"]');
    [...tooltipTriggerList].map(tooltipTriggerEl => new bootstrap.Tooltip(tooltipTriggerEl));
  }

  // 1. Live BSA & BMI Calculation
  const heightInput = document.getElementById('id_height');
  const weightInput = document.getElementById('id_weight');
  const bsaDisplay = document.getElementById('calc_bsa');
  const bmiDisplay = document.getElementById('calc_bmi');

  function updateVitals() {
    if (!heightInput || !weightInput) return;
    const h = parseFloat(heightInput.value);
    const w = parseFloat(weightInput.value);

    if (h > 0 && w > 0) {
      // Mosteller formula: sqrt((h * w) / 3600)
      const bsa = Math.sqrt((h * w) / 3600.0).toFixed(2);
      const h_m = h / 100.0;
      const bmi = (w / (h_m * h_m)).toFixed(1);

      if (bsaDisplay) bsaDisplay.textContent = bsa + ' m²';
      if (bmiDisplay) bmiDisplay.textContent = bmi + ' kg/m²';
    } else {
      if (bsaDisplay) bsaDisplay.textContent = '—';
      if (bmiDisplay) bmiDisplay.textContent = '—';
    }
  }

  window.updateVitals = updateVitals;
  window.calcBSA = updateVitals;

  if (heightInput && weightInput) {
    heightInput.addEventListener('input', updateVitals);
    weightInput.addEventListener('input', updateVitals);
    updateVitals();
  }

  // 2. Live Paediatric Age Calculation
  const dobInput = document.getElementById('id_dob');
  const ageDisplay = document.getElementById('calc_age');

  function calculatePaediatricAge(dobString) {
    if (!dobString) return '';
    const dob = new Date(dobString);
    const today = new Date();
    
    // Difference in days
    const diffTime = today - dob;
    const totalDays = Math.floor(diffTime / (1000 * 60 * 60 * 24));
    
    if (totalDays < 0) return '(future date)';
    if (totalDays < 30) return `${totalDays} day${totalDays === 1 ? '' : 's'}`;

    let years = today.getFullYear() - dob.getFullYear();
    let m = today.getMonth() - dob.getMonth();
    if (m < 0 || (m === 0 && today.getDate() < dob.getDate())) {
      years--;
    }

    let months = (today.getFullYear() - dob.getFullYear()) * 12 + (today.getMonth() - dob.getMonth());
    if (today.getDate() < dob.getDate()) {
      months--;
    }
    const remMonths = months % 12;

    if (years === 0) {
      return `${months} month${months === 1 ? '' : 's'}`;
    } else if (years < 5) {
      let str = `${years} yr${years === 1 ? '' : 's'}`;
      if (remMonths > 0) str += ` ${remMonths} mo`;
      return str;
    } else {
      return `${years} years`;
    }
  }

  if (dobInput && ageDisplay) {
    dobInput.addEventListener('change', function () {
      ageDisplay.textContent = calculatePaediatricAge(dobInput.value) || '—';
    });
    if (dobInput.value) {
      ageDisplay.textContent = calculatePaediatricAge(dobInput.value) || '—';
    }
  }

  // 3. Cascading State -> District Selection
  const stateSelect = document.getElementById('id_state');
  const districtSelect = document.getElementById('id_district');
  const countryInput = document.getElementById('id_country');

  if (stateSelect && districtSelect) {
    stateSelect.addEventListener('change', function () {
      const stateId = stateSelect.value;
      if (!stateId) {
        districtSelect.innerHTML = '<option value="">---------</option>';
        return;
      }

      const appBase = (window.APP_BASE_URL || '').replace(/\/+$/, '');
      fetch(`${appBase}/api/districts/?state_id=${stateId}`)
        .then(response => response.json())
        .then(data => {
          let opts = '<option value="">---------</option>';
          data.districts.forEach(d => {
            opts += `<option value="${d.district_id}">${d.district_name}</option>`;
          });
          districtSelect.innerHTML = opts;
        })
        .catch(err => console.error('District fetch error:', err));
    });
  }

  // Country logic
  if (countryInput && stateSelect && districtSelect) {
    countryInput.addEventListener('input', function () {
      const val = countryInput.value.trim().toLowerCase();
      if (val !== 'india' && val !== '') {
        stateSelect.disabled = true;
        districtSelect.disabled = true;
      } else {
        stateSelect.disabled = false;
        districtSelect.disabled = false;
      }
    });
  }

  // 4. Keyboard Navigation & Vitals Auto-Advance (NIST.GCR.15-996 #218, #220)
  let allowClinicalSubmit = false;
  const clinicalForm = document.getElementById('clinicalForm');
  if (clinicalForm) {
    const clearSyntheticAction = (targetForm) => {
      targetForm.querySelectorAll('input[data-synthetic-action="1"]').forEach(el => el.remove());
    };
    document.querySelectorAll('#clinicalForm button[type="submit"], button[type="submit"][form="clinicalForm"]').forEach(btn => {
      btn.addEventListener('click', function () {
        clearSyntheticAction(clinicalForm);
        allowClinicalSubmit = true;
      });
    });

    clinicalForm.addEventListener('invalid', function () {
      clearSyntheticAction(clinicalForm);
      allowClinicalSubmit = false;
    }, true);

    clinicalForm.addEventListener('submit', function (e) {
      if (e.submitter && e.submitter.type === 'submit') {
        allowClinicalSubmit = true;
      }
      if (!allowClinicalSubmit) {
        e.preventDefault();
        e.stopPropagation();
        return false;
      }
      allowClinicalSubmit = false; // Reset for next submit
    });

    clinicalForm.addEventListener('keydown', function (e) {
      if ((e.key === 'Enter' || e.keyCode === 13) && e.target && e.target.tagName === 'INPUT') {
        e.preventDefault();
        e.stopPropagation();
        if (e.target.id === 'id_height') {
          if (weightInput) {
            weightInput.focus();
            weightInput.select();
          }
        } else if (e.target.id === 'id_weight') {
          updateVitals();
          const nextField = document.getElementById('id_presenting_complaints') ||
                            document.querySelector('textarea:not([disabled]):not([readonly])');
          if (nextField) {
            nextField.focus();
          }
        } else {
          const focusables = Array.from(clinicalForm.querySelectorAll('input:not([type="hidden"]):not([disabled]):not([readonly]), select:not([disabled]):not([readonly]), textarea:not([disabled]):not([readonly])'));
          const index = focusables.indexOf(e.target);
          if (index > -1 && index + 1 < focusables.length) {
            focusables[index + 1].focus();
          }
        }
        return false;
      }
    });
  }

  let allowConsensusSubmit = false;
  const consensusForm = document.getElementById('consensusForm');
  if (consensusForm) {
    consensusForm.querySelectorAll('button[type="submit"]').forEach(btn => {
      btn.addEventListener('click', function () {
        allowConsensusSubmit = true;
      });
    });

    consensusForm.addEventListener('submit', function (e) {
      if (!allowConsensusSubmit) {
        e.preventDefault();
        e.stopPropagation();
        return false;
      }
      allowConsensusSubmit = false;
    });

    consensusForm.addEventListener('keydown', function (e) {
      if ((e.key === 'Enter' || e.keyCode === 13) && e.target && e.target.tagName === 'INPUT') {
        e.preventDefault();
        e.stopPropagation();
        const focusables = Array.from(consensusForm.querySelectorAll('input:not([type="hidden"]):not([disabled]):not([readonly]), select:not([disabled]):not([readonly]), textarea:not([disabled]):not([readonly])'));
        const index = focusables.indexOf(e.target);
        if (index > -1 && index + 1 < focusables.length) {
          focusables[index + 1].focus();
        }
        return false;
      }
    });
  }

  // Global Helpers for Form Triggering
  window.triggerSaveForm = function () {
    allowClinicalSubmit = true;
    const form = document.getElementById('clinicalForm');
    if (!form) return;
    const saveBtn = form.querySelector('button[type="submit"][name="action"][value="save_draft"]');
    if (saveBtn && form.requestSubmit) {
      form.requestSubmit(saveBtn);
      return;
    }
    let actionInput = form.querySelector('input[data-synthetic-action="1"]');
    if (!actionInput) {
      actionInput = document.createElement('input');
      actionInput.type = 'hidden';
      actionInput.name = 'action';
      actionInput.setAttribute('data-synthetic-action', '1');
      form.appendChild(actionInput);
    }
    actionInput.value = 'save_draft';
    form.requestSubmit ? form.requestSubmit() : form.submit();
  };

  window.triggerConsensusSave = function () {
    allowConsensusSubmit = true;
    const form = document.getElementById('consensusForm');
    if (!form) return;
    const isOverride = form.querySelector('input[name="admin_override"]');
    let actionInput = form.querySelector('input[data-synthetic-action="1"]');
    if (!actionInput) {
      actionInput = document.createElement('input');
      actionInput.type = 'hidden';
      actionInput.name = 'action';
      actionInput.setAttribute('data-synthetic-action', '1');
      form.appendChild(actionInput);
    }
    actionInput.value = isOverride ? 'admin_override_save' : 'save_draft';
    form.requestSubmit ? form.requestSubmit() : form.submit();
  };

  // 5. Global Keyboard Shortcuts (NIST.GCR.15-996 & GIGW 3.0)
  document.addEventListener('keydown', function (e) {
    // ESC: Dismiss open modal dialogs
    if (e.key === 'Escape') {
      const openModal = document.querySelector('.modal.show');
      if (openModal) {
        const modalInstance = bootstrap.Modal.getInstance(openModal);
        if (modalInstance) modalInstance.hide();
      }
      return;
    }

    // Ctrl+S or Alt+S: Quick Save Active Form
    if ((e.ctrlKey || e.altKey) && (e.key === 's' || e.key === 'S')) {
      const clinicalForm = document.getElementById('clinicalForm');
      const consensusForm = document.getElementById('consensusForm');
      const patientForm = document.getElementById('patientForm');

      if (clinicalForm) {
        e.preventDefault();
        window.triggerSaveForm();
      } else if (consensusForm) {
        e.preventDefault();
        window.triggerConsensusSave();
      } else if (patientForm) {
        e.preventDefault();
        const submitBtn = patientForm.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.click();
      }
    }

    // Alt+B: Back to Patient Directory/Banner
    if (e.altKey && (e.key === 'b' || e.key === 'B')) {
      const backLink = document.querySelector('a.btn-back-patient, a[title*="Back to Patient"], a[href*="patient_search"]');
      if (backLink) {
        e.preventDefault();
        backLink.click();
      }
    }

    // Alt+P: Print / View Report
    if (e.altKey && (e.key === 'p' || e.key === 'P')) {
      const printLink = document.querySelector('a[href*="report_"], button[onclick*="print"]');
      if (printLink) {
        e.preventDefault();
        printLink.click();
      }
    }

    // Alt+L: Live Screen
    if (e.altKey && (e.key === 'l' || e.key === 'L')) {
      const liveLink = document.querySelector('a[href*="live_presentation"]');
      if (liveLink) {
        e.preventDefault();
        liveLink.click();
      }
    }
  });

  // 6. Auto-Logout After 5 Minutes (300s) of Inactivity
  const idleTotalSeconds = Number(window.IDLE_LOGOUT_SECONDS || 0);
  const idleLogoutUrl = window.IDLE_LOGOUT_URL || '';
  if (idleTotalSeconds > 0 && idleLogoutUrl) {
    const STORAGE_KEY = 'pead_mdt_last_activity_ms';
    const LOGOUT_SYNC_KEY = 'pead_mdt_auto_logout_at';
    const KEEPALIVE_INTERVAL_MS = 60000;
    const WARNING_SECONDS = Math.min(30, Math.floor(idleTotalSeconds / 3));

    const modalEl = document.getElementById('modalIdleWarning');
    const countdownEl = document.getElementById('idleCountdownSeconds');
    const stayBtn = document.getElementById('btnIdleStayLoggedIn');
    let warningModal = null;
    let lastActivityMs = Date.now();
    let lastKeepaliveMs = Date.now();
    let isLoggingOut = false;

    const getStoredActivityMs = () => {
      try {
        const raw = Number(localStorage.getItem(STORAGE_KEY) || 0);
        return isNaN(raw) ? 0 : raw;
      } catch (err) {
        return 0;
      }
    };

    const setStoredActivityMs = (ts) => {
      try {
        localStorage.setItem(STORAGE_KEY, String(ts));
      } catch (err) {
        // Ignore storage restrictions
      }
    };

    const pingKeepalive = (forcePing) => {
      if (!window.SESSION_KEEPALIVE_URL || isLoggingOut) return;
      const now = Date.now();
      if (!forcePing && (now - lastKeepaliveMs) < KEEPALIVE_INTERVAL_MS) return;
      lastKeepaliveMs = now;
      fetch(window.SESSION_KEEPALIVE_URL, {
        method: 'GET',
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
      })
        .then((resp) => {
          if (resp.status === 401) {
            triggerAutoLogout();
          }
        })
        .catch(() => {});
    };

    const hideWarning = () => {
      if (warningModal) {
        warningModal.hide();
      }
    };

    const triggerAutoLogout = () => {
      if (isLoggingOut) return;
      isLoggingOut = true;
      try {
        localStorage.setItem(LOGOUT_SYNC_KEY, String(Date.now()));
      } catch (err) {}
      window.location.href = idleLogoutUrl;
    };

    const recordActivity = (forcePing) => {
      if (isLoggingOut) return;
      const now = Date.now();
      lastActivityMs = now;
      setStoredActivityMs(now);
      hideWarning();
      pingKeepalive(Boolean(forcePing));
    };

    setStoredActivityMs(lastActivityMs);

    ['mousemove', 'mousedown', 'keydown', 'scroll', 'touchstart', 'click', 'input'].forEach((evtName) => {
      document.addEventListener(evtName, () => recordActivity(false), { passive: true, capture: true });
    });

    if (stayBtn) {
      stayBtn.addEventListener('click', () => recordActivity(true));
    }

    window.addEventListener('storage', (e) => {
      if (e.key === STORAGE_KEY && e.newValue) {
        const synced = Number(e.newValue);
        if (!isNaN(synced) && synced > lastActivityMs) {
          lastActivityMs = synced;
          hideWarning();
        }
      } else if (e.key === LOGOUT_SYNC_KEY && e.newValue) {
        triggerAutoLogout();
      }
    });

    window.setInterval(() => {
      if (isLoggingOut) return;
      const storedTs = getStoredActivityMs();
      if (storedTs > lastActivityMs) {
        lastActivityMs = storedTs;
      }
      const idleSec = Math.floor((Date.now() - lastActivityMs) / 1000);
      const remaining = idleTotalSeconds - idleSec;

      if (remaining <= 0) {
        triggerAutoLogout();
        return;
      }
      if (remaining <= WARNING_SECONDS && modalEl) {
        if (countdownEl) {
          countdownEl.textContent = String(remaining);
        }
        if (window.bootstrap && bootstrap.Modal) {
          warningModal = warningModal || bootstrap.Modal.getOrCreateInstance(modalEl);
          warningModal.show();
        }
      } else {
        hideWarning();
      }
    }, 1000);
  }
});
