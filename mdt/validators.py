"""
Admin-configurable field validation engine for Patient Demographics (MR Number & Phone Number).
Mirrors the Pt Scheduler FieldValidationConfig architecture so Administrators can adjust
exact length, min/max length range, numeric-only, allow-blank, custom regex, and error text.
"""
import re
from .models import FieldValidationConfig


DEFAULT_VALIDATION_RULES = {
    'mr_no': {
        'field_label': 'Hospital / MR Number',
        'validation_mode': 'range',
        'exact_length': None,
        'min_length': 4,
        'max_length': 20,
        'numeric_only': False,
        'allow_blank': False,
        'custom_regex': None,
        'custom_error_message': None,
        'is_active': True,
    },
    'phone_no': {
        'field_label': 'Phone / Contact Number',
        'validation_mode': 'range',
        'exact_length': None,
        'min_length': 10,
        'max_length': 15,
        'numeric_only': True,
        'allow_blank': True,
        'custom_regex': None,
        'custom_error_message': None,
        'is_active': True,
    },
}


def get_or_create_field_config(field_name: str) -> FieldValidationConfig:
    """Retrieves or auto-initializes the validation rule for a field."""
    cfg = FieldValidationConfig.objects.filter(field_name=field_name).first()
    if not cfg:
        defaults = DEFAULT_VALIDATION_RULES.get(
            field_name,
            {
                'field_label': field_name.replace('_', ' ').title(),
                'validation_mode': 'range',
                'min_length': 1,
                'max_length': 50,
                'numeric_only': False,
                'allow_blank': True,
                'is_active': True,
            },
        )
        cfg = FieldValidationConfig.objects.create(field_name=field_name, **defaults)
    return cfg


def _pick_length_error_message(cfg: FieldValidationConfig, target_num: int, fallback: str) -> str:
    """Uses custom_error_message unless its embedded numbers contradict the configured rule."""
    if cfg.custom_error_message:
        nums_in_msg = [int(n) for n in re.findall(r'\b\d+\b', cfg.custom_error_message)]
        contradicts_exact = cfg.validation_mode == 'exact' and len(nums_in_msg) > 1
        missing_target = bool(nums_in_msg) and target_num not in nums_in_msg
        if not contradicts_exact and not missing_target:
            return cfg.custom_error_message
    return fallback


def validate_field_value(field_name: str, raw_value, *, ignore_blank: bool = False) -> tuple[bool, str | None]:
    """
    Validates raw_value against the admin-configured FieldValidationConfig for field_name.
    Returns (is_valid: bool, error_message: str | None).
    """
    cfg = get_or_create_field_config(field_name)
    if not cfg.is_active:
        return True, None

    val_str = str(raw_value).strip() if raw_value is not None else ""
    unit_name = "digits" if cfg.numeric_only else "characters"

    if not val_str:
        if ignore_blank or cfg.allow_blank:
            return True, None
        return False, cfg.custom_error_message or f"{cfg.field_label} is required and cannot be blank."

    if cfg.numeric_only:
        digits_to_check = val_str[1:] if (field_name == 'phone_no' and val_str.startswith('+')) else val_str
        if not digits_to_check or not digits_to_check.isdigit():
            return False, cfg.custom_error_message or f"{cfg.field_label} must contain only numbers (digits 0-9)."

    val_len = len(val_str)

    if cfg.validation_mode == 'exact' and cfg.exact_length:
        if val_len != cfg.exact_length:
            fallback = f"{cfg.field_label} must be exactly {cfg.exact_length} {unit_name} (currently {val_len} {unit_name})."
            return False, _pick_length_error_message(cfg, cfg.exact_length, fallback)

    elif cfg.validation_mode == 'range':
        if cfg.min_length and val_len < cfg.min_length:
            fallback = f"{cfg.field_label} must be at least {cfg.min_length} {unit_name} (currently {val_len} {unit_name})."
            return False, _pick_length_error_message(cfg, cfg.min_length, fallback)
        if cfg.max_length and val_len > cfg.max_length:
            fallback = f"{cfg.field_label} cannot exceed {cfg.max_length} {unit_name} (currently {val_len} {unit_name})."
            return False, _pick_length_error_message(cfg, cfg.max_length, fallback)

    if cfg.custom_regex:
        try:
            if not re.search(cfg.custom_regex, val_str):
                return False, cfg.custom_error_message or f"{cfg.field_label} format does not match the required pattern."
        except re.error:
            pass

    return True, None
