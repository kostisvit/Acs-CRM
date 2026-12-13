import datetime
import io
import json
import os
import re
from decimal import Decimal, InvalidOperation

import pandas as pd
import xlrd
import xlwt
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render

from apps.parameters.models import JobType, OtsSoftware

from .forms import CSVUploadForm
from .models import Employee, Organization, Task

User = get_user_model()


def parse_import_date(value):

    if value is None:
        return None

    if isinstance(value, datetime.datetime):
        return value.date()

    if isinstance(value, datetime.date):
        return value

    if pd.isna(value):
        return None

    value = str(value).strip()

    if not value:
        return None

    try:
        return datetime.datetime.strptime(
            value, "%m/%d/%Y"
        ).date()

    except ValueError as exc:
        raise ValueError(
            f"Invalid date '{value}'. "
            "Required format: MM/DD/YYYY."
        ) from exc




def is_month_day_year_format(number_format):

    if not number_format:
        return False

    fmt = str(number_format).lower().strip()

    # Remove quoted text and Excel formatting instructions
    fmt = re.sub(r'"[^"]*"', '', fmt)
    fmt = re.sub(r'\\.', '', fmt)
    fmt = re.sub(r'\[[^\]]*\]', '', fmt)

    fmt = fmt.split(";")[0].strip()

    return bool(
        re.fullmatch(r"m{1,2}/d{1,2}/y{4}", fmt)
    )


def get_excel_date_formats(file_bytes, filename):

    formats = {}

    if filename.endswith(".xlsx"):

        from openpyxl import load_workbook

        workbook = load_workbook(
            io.BytesIO(file_bytes),
            data_only=True
        )

        ws = workbook.active

        headers = [
            str(cell.value).strip()
            if cell.value is not None else ""
            for cell in ws[1]
        ]

        if "importdate" in headers:

            col = headers.index("importdate") + 1

            for row in range(2, ws.max_row + 1):

                cell = ws.cell(row, col)

                formats[row - 2] = {
                    "value": cell.value,
                    "number_format": cell.number_format,
                    "is_date": cell.is_date,
                }

        workbook.close()

    elif filename.endswith(".xls"):

        workbook = xlrd.open_workbook(
            file_contents=file_bytes,
            formatting_info=True
        )

        ws = workbook.sheet_by_index(0)

        headers = [
            str(ws.cell_value(0, col)).strip()
            for col in range(ws.ncols)
        ]

        if "importdate" in headers:

            col = headers.index("importdate")

            for row in range(1, ws.nrows):

                cell = ws.cell(row, col)

                number_format = ""

                if cell.xf_index is not None:

                    xf = workbook.xf_list[cell.xf_index]

                    fmt = workbook.format_map.get(
                        xf.format_key
                    )

                    if fmt:
                        number_format = fmt.format_str

                formats[row - 1] = {
                    "value": cell.value,
                    "number_format": number_format,
                    "is_date": (
                        cell.ctype == xlrd.XL_CELL_DATE
                    ),
                }

    return formats


@login_required
def download_task_import_template(request):
    response = HttpResponse(
        content_type="application/vnd.ms-excel"
    )

    filename = (
        f"task_import_template_{datetime.date.today()}.xls"
    )

    response["Content-Disposition"] = (
        f'attachment; filename="{filename}"'
    )

    wb = xlwt.Workbook(encoding="utf-8")
    ws = wb.add_sheet("Tasks")

    # ============================================================
    # STYLES
    # ============================================================

    header_style = xlwt.easyxf(
        "font: bold on, color white; "
        "pattern: pattern solid, fore_colour blue; "
        "align: horiz center, vert center; "
        "borders: "
        "left thin, right thin, top thin, bottom thin"
    )

    cell_style = xlwt.easyxf(
        "align: vert center; "
        "borders: "
        "left thin, right thin, top thin, bottom thin"
    )

    # ============================================================
    # COLUMNS
    # ============================================================

    columns = [
        "organization",
        "org_app",
        "job_type_acs",
        "employee",
        "org_employee",
        "importdate",
        "time",
        "info",
        "text",
        "ticketid",
    ]

    for col, name in enumerate(columns):
        ws.write(
            0,
            col,
            name,
            header_style,
        )

    # ============================================================
    # EXAMPLE ROW
    # ============================================================

    example_row = [
        "Δήμος Νεμέας",
        "Μισθοδοσία",
        "Remote",
        "kostasvit@acsservices.gr",
        "Αγραφιώτη Αθανασία",
        "09/29/2026",
        "1.50",
        "Περιγραφή εργασίας",
        "Σημειώσεις",
        "12345",
    ]

    for col, value in enumerate(example_row):
        ws.write(
            1,
            col,
            value,
            cell_style,
        )

    # ============================================================
    # EMPTY ROWS
    # ============================================================

    for row in range(3, 103):
        for col in range(len(columns)):
            ws.write(
                row,
                col,
                "",
                cell_style,
            )

    # ============================================================
    # COLUMN WIDTHS
    # ============================================================

    widths = [
        7500,   # organization
        6500,   # org_app
        7000,   # job_type_acs
        8000,   # employee
        8000,   # org_employee
        4500,   # importdate
        4000,   # time
        12000,  # info
        12000,  # text
        6000,   # ticketid
    ]

    for col, width in enumerate(widths):
        ws.col(col).width = width

    # Freeze title + header
    ws.panes_frozen = True
    ws.horz_split_pos = 2

    wb.save(response)

    return response


@login_required
def task_excel_import(request):
    form = CSVUploadForm()

    # ============================================================
    # ΠΡΟΕΠΙΣΚΟΠΗΣΗ ΕΓΓΡΑΦΩΝ
    # ============================================================
    if request.method == "POST" and "preview" in request.POST:

        form = CSVUploadForm(
            request.POST,
            request.FILES
        )

        if form.is_valid():

            excel_file = request.FILES["csv_file"]

            try:
                filename = excel_file.name.lower()

                if filename.endswith(".xlsx"):
                    engine = "openpyxl"

                elif filename.endswith(".xls"):
                    engine = "xlrd"

                else:
                    raise ValueError(
                        "Μη υποστηριζόμενος τύπος αρχείου. "
                        "Χρησιμοποιήστε αρχείο .xls ή .xlsx."
                    )

                # Preserve original Excel data
                file_bytes = excel_file.read()

                # Inspect original Excel date formats
                excel_date_cells = get_excel_date_formats(
                    file_bytes,
                    filename
                )

                df = pd.read_excel(
                    io.BytesIO(file_bytes),
                    engine=engine,
                    dtype=object
                )

                df = df.fillna("")


                # ============================================================
                # VALIDATE ALL EXCEL ROWS
                # ============================================================
                validation_errors = []

                for index, row in df.iterrows():

                    excel_row = index + 2

                    # --------------------------------------------------------
                    # CHECK APPLICATION (org_app)
                    # --------------------------------------------------------
                    org_app_value = str(row.get("org_app", "")).strip()

                    if org_app_value and not OtsSoftware.objects.filter(
                        name__iexact=org_app_value
                    ).exists():

                            validation_errors.append({
                                "row": excel_row,
                                "field": "org_app",
                                "value": org_app_value,
                                "error": (
                                    f"Application '{org_app_value}' "
                                    f"does not exist."
                                ),
                            })

                    # --------------------------------------------------------
                    # CHECK JOB TYPE
                    # Supports either Excel header: job_type_acs or job_type
                    # --------------------------------------------------------
                    job_type_value = str(
                        row.get("job_type_acs", row.get("job_type", ""))
                    ).strip()

                    if job_type_value and not JobType.objects.filter(
                        name__iexact=job_type_value
                    ).exists():

                            validation_errors.append({
                                "row": excel_row,
                                "field": "job_type_acs",
                                "value": job_type_value,
                                "error": (
                                    f"Job type '{job_type_value}' "
                                    f"does not exist."
                                ),
                            })

                    # --------------------------------------------------------
                    # ΕΛΕΓΧΟΣ ΗΜΕΡΟΜΗΝΙΑΣ ΕΡΓΑΣΙΑΣ
                    # --------------------------------------------------------
                    if "importdate" in df.columns:

                        value = row.get("importdate", "")
                        cell_info = excel_date_cells.get(index, {})

                        original_value = cell_info.get("value", value)
                        number_format = cell_info.get("number_format", "")
                        is_excel_date = cell_info.get("is_date", False)

                        try:
                            # Check original Excel date cell format
                            if is_excel_date or isinstance(
                                value,
                                (datetime.datetime, datetime.date)
                            ):

                                if not is_month_day_year_format(number_format):
                                    raise ValueError(
                                        f"Invalid Excel date format: "
                                        f"{number_format}. Required: MM/DD/YYYY."
                                    )

                            # Validate date
                            parsed_date = parse_import_date(value)

                            df.at[index, "importdate"] = (
                                parsed_date.strftime("%m/%d/%Y")
                                if parsed_date else ""
                            )

                        except ValueError as date_error:

                            validation_errors.append({
                                "row": excel_row,
                                "field": "importdate",
                                "value": str(original_value),
                                "error": str(date_error),
                            })


                # ============================================================
                # SAVE DATA ONLY IF ALL VALIDATIONS PASS
                # ============================================================
                if validation_errors:

                    request.session.pop("import_data", None)

                else:

                    request.session["import_data"] = df.to_json(
                        orient="records",
                        date_format="iso"
                    )


                # ============================================================
                # SHOW PREVIEW AND ALL VALIDATION ERRORS
                # ============================================================
                return render(
                    request,
                    "data/task_import.html",
                    {
                        "form": form,
                        "preview_data": df.to_dict(orient="records"),
                        "validation_errors": validation_errors,
                        "show_import_button": not bool(validation_errors),
                    },
                )


            except Exception as e:

                messages.error(
                    request,
                    f"❌ Error reading Excel: {type(e).__name__}: {e}"
                )

    # ============================================================
    # IMPORT
    # ============================================================
    elif request.method == "POST" and "import" in request.POST:

        import_data = request.session.get("import_data")

        if not import_data:

            messages.error(
                request,
                "❌ Δεν βρέθηκαν δεδομένα για εισαγωγή. " # noqa: RUF001
                "Κάντε πρώτα Preview του Excel."
            )

        else:

            try:
                data = json.loads(import_data)

                skipped_rows = 0
                skipped_rows_data = []
                import_errors = []

                for row_number, row in enumerate(data, start=2):
                # ==================================================
                # SKIP EMPTY ROW
                # ==================================================

                    if not any(
                        str(value).strip()
                        for value in row.values()
                        if value is not None
                    ):
                        continue


                    try:

                        # ==================================================
                        # ORGANIZATION
                        # ==================================================
                        organization_name = str(
                            row.get("organization", "")
                        ).strip()

                        try:
                            organization_instance = (
                                Organization.objects.get(
                                    org_name=organization_name
                                )
                            )

                        except Organization.DoesNotExist:

                            skipped_rows += 1
                            skipped_rows_data.append(row)

                            import_errors.append(
                                f"Γραμμή {row_number}: "
                                f"Ο οργανισμός '{organization_name}' " # noqa: RUF001
                                f"δεν βρέθηκε."
                            )

                            continue

                        # ==================================================
                        # APPLICATION
                        # ==================================================
                        app_name = str(row.get("org_app", "")).strip()

                        if app_name:
                            try:
                                app_instance = OtsSoftware.objects.get(
                                    name__iexact=app_name
                                )

                            except OtsSoftware.DoesNotExist:
                                raise ValueError(
                                    f"Application '{app_name}' does not exist."
                                ) from None
                        else:
                            app_instance = None

                        # ==================================================
                        # JOB TYPE
                        # ==================================================
                        job_type_name = str(
                            row.get("job_type_acs", row.get("job_type", ""))
                        ).strip()

                        if job_type_name:
                            try:
                                job_type_instance = JobType.objects.get(
                                    name__iexact=job_type_name
                                )

                            except JobType.DoesNotExist:
                                raise ValueError(
                                    f"Job type '{job_type_name}' does not exist."
                                ) from None
                        else:
                            job_type_instance = None

                        # ==================================================
                        # ACS EMPLOYEE
                        # ==================================================
                        employee_email = str(
                            row.get("employee", "")
                        ).strip().lower()

                        if not employee_email and not any(
                            str(value).strip() for value in row.values() if value is not None
                        ):
                            skipped_rows += 1
                            skipped_rows_data.append(row)

                            import_errors.append(
                                f"❌ Γραμμή {row_number}: "
                                f"Το πεδίο υπάλληλος ACS είναι κενό." # noqa: RUF001
                            )

                            continue

                        try:

                            acs_employee_instance = User.objects.get(
                                email__iexact=employee_email
                            )

                        except User.DoesNotExist:

                            skipped_rows += 1
                            skipped_rows_data.append(row)

                            import_errors.append(
                                f"❌ Γραμμή {row_number}: "
                                f"Δεν βρέθηκε CustomUser με email "
                                f"'{employee_email}'."
                            )

                            continue

                        except User.MultipleObjectsReturned:

                            skipped_rows += 1
                            skipped_rows_data.append(row)

                            import_errors.append(
                                f"❌ Γραμμή {row_number}: "
                                f"Υπάρχουν πολλοί χρήστες με email "
                                f"'{employee_email}'."
                            )

                            continue

                        # ==================================================
                        # ORGANIZATION EMPLOYEE
                        # ==================================================
                        org_employee_instance = None

                        org_employee_name = str(
                            row.get("org_employee", "")
                        ).strip()

                        if org_employee_name:

                            try:
                                lastname, firstname = org_employee_name.split(" ", 1)

                                org_employee_instance = Employee.objects.get(
                                    lastname=lastname.strip(),
                                    firstname=firstname.strip(),
                                )

                            except Employee.DoesNotExist:

                                org_employee_instance = None

                            except ValueError:

                                org_employee_instance = None

                        # ==================================================
                        # IMPORT DATE
                        # ==================================================
                        import_date = parse_import_date(
                            row.get("importdate", "")
                        )

                        # ==================================================
                        # TASK TIME
                        # ==================================================
                        task_time_raw = row.get("time", "")

                        if task_time_raw in ("", None):
                            task_time = None
                        else:
                            try:
                                task_time = Decimal(str(task_time_raw))
                            except (InvalidOperation, ValueError, TypeError):
                                task_time = None

                        # ==================================================
                        # OTHER FIELDS
                        # ==================================================
                        task_info = row.get(
                            "info",
                            ""
                        )

                        task_note = row.get(
                            "text",
                            ""
                        )

                        ticketid = row.get(
                            "ticketid",
                            ""
                        )

                        # ==================================================
                        # CREATE TASK
                        # ==================================================
                        Task.objects.create(
                            organization=organization_instance,
                            importdate=import_date,
                            org_app=app_instance,
                            job_type_acs=job_type_instance,
                            task_info=task_info,
                            task_note=task_note,
                            acs_employee=acs_employee_instance,
                            task_time=task_time,
                            org_employee=org_employee_instance,
                            ticketid=ticketid,
                        )

                    # ======================================================
                    # ERROR IN SPECIFIC ROW
                    # ======================================================
                    except Exception as row_error:

                        import_errors.append(
                            f"❌ Γραμμή {row_number}: "
                            f"{type(row_error).__name__}: "
                            f"{row_error}"
                        )

                        skipped_rows += 1
                        skipped_rows_data.append(row)

                        continue

                # ============================================================
                # CLEAR IMPORT DATA
                # ============================================================
                request.session.pop(
                    "import_data",
                    None
                )

                # ============================================================
                # SAVE SKIPPED ROWS
                # ============================================================
                if skipped_rows_data:

                    skipped_df = pd.DataFrame(
                        skipped_rows_data
                    )

                    os.makedirs(
                        settings.MEDIA_ROOT,
                        exist_ok=True
                    )

                    file_path = os.path.join(
                        settings.MEDIA_ROOT,
                        "skipped_rows.xlsx"
                    )

                    skipped_df.to_excel(
                        file_path,
                        index=False
                    )

                    request.session[
                        "skipped_file_path"
                    ] = file_path

                else:

                    request.session.pop(
                        "skipped_file_path",
                        None
                    )

                # ============================================================
                # DISPLAY RESULT
                # ============================================================
                if import_errors:

                    for error in import_errors:

                        messages.error(
                            request,
                            error
                        )

                    messages.warning(
                        request,
                        (
                            f"Η εισαγωγή ολοκληρώθηκε με " # noqa: RUF001
                            f"{skipped_rows} προβληματικές γραμμές. "
                            f"Οι προβληματικές γραμμές μπορούν " # noqa: RUF001
                            f"να κατέβουν από το αρχείο skipped_rows.xlsx." # noqa: RUF001
                        )
                    )

                else:

                    messages.success(
                        request,
                        "Η εισαγωγή ολοκληρώθηκε με επιτυχία." # noqa: RUF001
                    )

                return redirect(
                    "organizations:task_excel_import"
                )

            except Exception as e:

                messages.error(
                    request,
                    (
                        f"❌ Import error: "
                        f"{type(e).__name__}: {e}"
                    )
                )

    # ============================================================
    # DEFAULT
    # ============================================================
    return render(
        request,
        "data/task_import.html",
        {
            "form": form,
            "show_download_skipped": (
                "skipped_file_path" in request.session
            ),
        },
    )
