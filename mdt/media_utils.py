import io
import os
from collections import OrderedDict
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageOps


REPORT_ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.pdf'}
PHOTO_ALLOWED_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
MAX_RAW_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB input guard


def compress_image_upload(
    uploaded_file,
    *,
    max_dimension=1600,
    target_max_bytes=450 * 1024,
    quality_steps=(82, 72, 62, 52),
):
    """
    Re-orients via EXIF, downscales oversized photos, and compresses them to a practical
    JPEG size while keeping text/visual detail crisp for clinical review & future OCR.
    Returns (SimpleUploadedFile, content_type, byte_size).
    """
    uploaded_file.seek(0)
    raw_bytes = uploaded_file.read()
    try:
        img = Image.open(io.BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img)
    except Exception as exc:
        raise ValidationError(f"Invalid or unreadable image file '{uploaded_file.name}': {exc}")

    # Convert alpha / palette images onto white background cleanly
    if img.mode in ('RGBA', 'LA', 'P'):
        bg = Image.new('RGB', img.size, (255, 255, 255))
        if img.mode == 'P':
            img = img.convert('RGBA')
        alpha = img.split()[-1] if 'A' in img.mode else None
        bg.paste(img.convert('RGB'), mask=alpha)
        img = bg
    elif img.mode != 'RGB':
        img = img.convert('RGB')

    # Downscale if larger than max_dimension
    if max(img.size) > max_dimension:
        img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)

    orig_ext = os.path.splitext(uploaded_file.name)[1].lower()
    base_name = os.path.splitext(os.path.basename(uploaded_file.name))[0]

    # Preserve small crisp PNG screenshots (< 350 KB after resize) as optimized PNG;
    # compress large PNGs & all JPEGs/WEBPs to practical JPEG size.
    if orig_ext == '.png':
        png_buf = io.BytesIO()
        img.save(png_buf, format='PNG', optimize=True)
        if png_buf.tell() <= target_max_bytes:
            data = png_buf.getvalue()
            out_file = SimpleUploadedFile(f"{base_name}.png", data, content_type='image/png')
            return out_file, 'image/png', len(data)

    best_bytes = None
    for q in quality_steps:
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=q, optimize=True, progressive=True)
        best_bytes = buf.getvalue()
        if len(best_bytes) <= target_max_bytes:
            break

    out_file = SimpleUploadedFile(f"{base_name}.jpg", best_bytes, content_type='image/jpeg')
    return out_file, 'image/jpeg', len(best_bytes)


def validate_and_process_report_upload(uploaded_file):
    """
    Validates JPG/PNG/PDF uploads and compresses large raster images to a practical size.
    PDF documents are preserved verbatim.
    """
    if not uploaded_file:
        raise ValidationError("No file selected.")
    if uploaded_file.size > MAX_RAW_UPLOAD_BYTES:
        raise ValidationError(f"File '{uploaded_file.name}' exceeds the 25 MB upload limit.")

    ext = os.path.splitext(uploaded_file.name)[1].lower()
    if ext not in REPORT_ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported file type '{ext}'. Allowed formats for patient reports: JPG, PNG, PDF."
        )

    if ext == '.pdf':
        uploaded_file.seek(0)
        pdf_bytes = uploaded_file.read()
        if not pdf_bytes.startswith(b'%PDF'):
            raise ValidationError(f"File '{uploaded_file.name}' does not appear to be a valid PDF document.")
        out = SimpleUploadedFile(
            os.path.basename(uploaded_file.name),
            pdf_bytes,
            content_type='application/pdf',
        )
        return out, 'application/pdf', len(pdf_bytes)

    return compress_image_upload(uploaded_file, max_dimension=1800, target_max_bytes=500 * 1024)


def validate_and_compress_clinical_photo(uploaded_file):
    """Validates JPG/PNG/WEBP clinical examination photographs and compresses them cleanly."""
    if not uploaded_file:
        raise ValidationError("No photograph selected.")
    if uploaded_file.size > MAX_RAW_UPLOAD_BYTES:
        raise ValidationError(f"Photo '{uploaded_file.name}' exceeds the 25 MB upload limit.")

    ext = os.path.splitext(uploaded_file.name)[1].lower()
    if ext not in PHOTO_ALLOWED_EXTENSIONS:
        raise ValidationError(
            f"Unsupported image format '{ext}'. Allowed clinical photo formats: JPG, PNG, WEBP."
        )

    return compress_image_upload(uploaded_file, max_dimension=1400, target_max_bytes=350 * 1024)


def group_patient_reports_by_type(reports_qs):
    """
    Groups non-deleted PatientReport records by ReportType ordered by ReportType.display_order
    so Investigations Hub & Clinical Form render dedicated sections per upload category.
    """
    grouped = OrderedDict()
    for rep in reports_qs:
        rt = rep.report_type
        if rt.id not in grouped:
            grouped[rt.id] = {'report_type': rt, 'reports': []}
        grouped[rt.id]['reports'].append(rep)
    return list(grouped.values())
