"""Pickup and return inspections with automated damage detection, and photo serving."""

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from app import inspections, media
from app.accounts import optional_user, page, require_staff, verify_csrf
from app.models import User
from app.reservations import ReturnError

router = APIRouter()
REFERENCE = Path(max_length=30, pattern=r"^CR-[0-9A-F]{16}$")


def _report_or_404(request: Request, reference: str, user_id: int | None = None) -> dict:
    found = inspections.report(request.app.state.database_path, reference, user_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Booking not found.")
    return found


def _form(request: Request, stage: str, reference: str, *, errors=None, values=None, status_code=200,
          blocked=False):
    return page(request, "inspection_form.html", stage=stage, report=_report_or_404(request, reference), blocked=blocked,
                angles=inspections.ANGLES, hints=inspections.ANGLE_HINTS, fuel_levels=inspections.FUEL_LEVELS,
                errors=errors or {}, values=values or {}, status_code=status_code)


def _uploads(front, driver_side, passenger_side, rear) -> dict[str, bytes]:
    return {"front": media.read_upload(front), "driver_side": media.read_upload(driver_side),
            "passenger_side": media.read_upload(passenger_side), "rear": media.read_upload(rear)}


def _daily_url(report: dict, **extra) -> str:
    booking = report["booking"]
    return "/staff/daily?" + urlencode({"branch": booking["branch"], **extra})


@router.get("/staff/bookings/{reference}/pickup", include_in_schema=False, dependencies=[Depends(require_staff)])
def pickup_form(request: Request, reference: str = REFERENCE):
    try:
        inspections.pickup_form_check(request.app.state.database_path, reference)
    except ReturnError as error:
        return _form(request, "pickup", reference, errors={"form": str(error)}, status_code=409, blocked=True)
    return _form(request, "pickup", reference)


@router.post("/staff/bookings/{reference}/pickup", include_in_schema=False)
def pickup_submit(request: Request, reference: str = REFERENCE, user: User = Depends(require_staff),
                  csrf_token: str = Form(""), mileage: str = Form("", max_length=20), fuel: str = Form("", max_length=2),
                  front: UploadFile | None = File(None), driver_side: UploadFile | None = File(None),
                  passenger_side: UploadFile | None = File(None), rear: UploadFile | None = File(None)):
    verify_csrf(request, csrf_token)
    values = {"mileage": mileage, "fuel": fuel}
    try:
        inspections.record_pickup_inspection(request.app.state.database_path, reference, user.id, mileage, fuel,
                                             _uploads(front, driver_side, passenger_side, rear))
    except media.UploadTooLarge as error:
        return _form(request, "pickup", reference, errors={"form": str(error)}, values=values, status_code=413)
    except inspections.InspectionError as error:
        return _form(request, "pickup", reference, errors=error.errors, values=values, status_code=error.status_code)
    except ReturnError as error:
        return _form(request, "pickup", reference, errors={"form": str(error)}, values=values, status_code=409)
    return RedirectResponse(_daily_url(_report_or_404(request, reference), picked_up=reference) + "#pickups",
                            status_code=303)


@router.get("/staff/bookings/{reference}/return", include_in_schema=False, dependencies=[Depends(require_staff)])
def return_form(request: Request, reference: str = REFERENCE):
    try:
        inspections.return_form_check(request.app.state.database_path, reference)
    except ReturnError as error:
        return _form(request, "return", reference, errors={"form": str(error)}, status_code=409, blocked=True)
    return _form(request, "return", reference)


@router.post("/staff/bookings/{reference}/return", include_in_schema=False)
def return_submit(request: Request, reference: str = REFERENCE, user: User = Depends(require_staff),
                  csrf_token: str = Form(""), mileage: str = Form("", max_length=20), fuel: str = Form("", max_length=2),
                  front: UploadFile | None = File(None), driver_side: UploadFile | None = File(None),
                  passenger_side: UploadFile | None = File(None), rear: UploadFile | None = File(None)):
    verify_csrf(request, csrf_token)
    values = {"mileage": mileage, "fuel": fuel}
    try:
        inspections.record_return_inspection(request.app.state.database_path, reference, user.id, mileage, fuel,
                                             _uploads(front, driver_side, passenger_side, rear))
    except media.UploadTooLarge as error:
        return _form(request, "return", reference, errors={"form": str(error)}, values=values, status_code=413)
    except inspections.InspectionError as error:
        return _form(request, "return", reference, errors=error.errors, values=values, status_code=error.status_code)
    except ReturnError as error:
        return _form(request, "return", reference, errors={"form": str(error)}, values=values, status_code=409)
    return RedirectResponse(f"/staff/bookings/{reference}/inspection?completed=1", status_code=303)


@router.get("/staff/bookings/{reference}/inspection", include_in_schema=False, dependencies=[Depends(require_staff)])
def staff_report(request: Request, reference: str = REFERENCE):
    return page(request, "inspection_report.html", report=_report_or_404(request, reference), staff_view=True,
                angles=inspections.ANGLES, fuel_levels=inspections.FUEL_LEVELS,
                status_labels=inspections.STATUS_LABELS, result_labels=inspections.RESULT_LABELS)


@router.post("/staff/bookings/{reference}/inspection/review", include_in_schema=False)
def review(request: Request, reference: str = REFERENCE, user: User = Depends(require_staff),
           csrf_token: str = Form(""), decision: str = Form("", max_length=10)):
    verify_csrf(request, csrf_token)
    try:
        inspections.review_damage(request.app.state.database_path, reference, user.id, decision)
    except inspections.InspectionError as error:
        return page(request, "inspection_report.html", report=_report_or_404(request, reference), staff_view=True,
                    angles=inspections.ANGLES, fuel_levels=inspections.FUEL_LEVELS,
                    status_labels=inspections.STATUS_LABELS, result_labels=inspections.RESULT_LABELS,
                    errors=error.errors, status_code=error.status_code)
    return RedirectResponse(f"/staff/bookings/{reference}/inspection?reviewed={decision}", status_code=303)


@router.get("/reservations/{reference}/inspection", include_in_schema=False)
def customer_report(request: Request, reference: str = REFERENCE):
    user = optional_user(request)
    if user is None:
        return RedirectResponse("/login?expired=1", status_code=303)
    return page(request, "inspection_report.html", report=_report_or_404(request, reference, user.id),
                staff_view=False, angles=inspections.ANGLES, fuel_levels=inspections.FUEL_LEVELS,
                status_labels=inspections.STATUS_LABELS, result_labels=inspections.RESULT_LABELS)


@router.get("/media/inspections/{name}", include_in_schema=False)
def inspection_photo(request: Request, name: str = Path(max_length=40)):
    """Inspection photos are private: staff, or the customer whose booking they belong to."""
    database = request.app.state.database_path
    user = optional_user(request)
    path = media.path_for(database, "inspections", name)
    owner = inspections.photo_owner(database, name) if path else None
    if user is None or owner is None or (user.role == "customer" and owner["user_id"] != user.id):
        raise HTTPException(status_code=404, detail="Photo not found.")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/media/vehicles/{name}", include_in_schema=False)
def vehicle_photo(request: Request, name: str = Path(max_length=40)):
    path = media.path_for(request.app.state.database_path, "vehicles", name)
    if path is None:
        raise HTTPException(status_code=404, detail="Photo not found.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
