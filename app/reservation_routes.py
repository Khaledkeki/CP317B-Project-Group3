"""Review, confirm, and display customer-owned reservations."""

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse

from app.accounts import optional_user, page, verify_csrf
from app import notifications
from app.payments import TEST_CARD, PaymentError, tokenize_card
from app.reservations import (ReservationError, booking_phase, create_reservation, get_quote,
                              get_receipt, get_reservation, money)
from app.fleet import get_vehicle
from app.search import FILTERS

router = APIRouter(prefix="/reservations")


def _photo(request: Request, vehicle_id: int) -> str | None:
    vehicle = get_vehicle(request.app.state.database_path, vehicle_id)
    return vehicle.photo if vehicle else None


def search_query(params) -> str:
    return urlencode({key: params.get(key, "") for key in FILTERS if params.get(key, "")})


@router.get("/review", include_in_schema=False)
def review(request: Request, vehicle_id: int = Query(ge=1, le=9223372036854775807),
           branch: str = "", pickup: str = "", return_time: str = ""):
    search_params = search_query(request.query_params)
    try:
        quote = get_quote(request.app.state.database_path, vehicle_id, branch, pickup, return_time)
    except ReservationError as error:
        return page(request, "reservation_error.html", message=str(error), search_query=search_params, status_code=409)
    review_url = "/reservations/review?" + urlencode({"vehicle_id": vehicle_id, **dict(request.query_params)})
    return page(request, "reservation_review.html", quote=quote, search_query=search_params,
                review_url=review_url, request_key=secrets.token_urlsafe(32), test_card=TEST_CARD,
                vehicle_photo=_photo(request, vehicle_id))


@router.post("/confirm", include_in_schema=False)
def confirm(request: Request, vehicle_id: int = Form(..., ge=1, le=9223372036854775807),
            branch: str = Form(""), pickup: str = Form(""), return_time: str = Form(""),
            version: str = Form(""), request_key: str = Form(""), csrf_token: str = Form(""),
            search_params: str = Form(""), cardholder: str = Form("", max_length=200),
            card_number: str = Form("", max_length=40), expiry: str = Form("", max_length=10),
            cvc: str = Form("", max_length=10)):
    verify_csrf(request, csrf_token)
    user = optional_user(request)
    if user is None:
        return RedirectResponse("/login?expired=1", status_code=303)
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="Sign in with a customer account to reserve a car.")
    try:
        # The card number and security code are used only here and never stored.
        card = tokenize_card(cardholder, card_number, expiry, cvc)
    except PaymentError as error:
        try:
            quote = get_quote(request.app.state.database_path, vehicle_id, branch, pickup, return_time)
        except ReservationError as quote_error:
            return page(request, "reservation_error.html", message=str(quote_error),
                        search_query=search_params, status_code=409)
        return page(request, "reservation_review.html", quote=quote, search_query=search_params,
                    review_url="", request_key=request_key, test_card=TEST_CARD, errors=error.errors,
                    vehicle_photo=_photo(request, vehicle_id),
                    values={"cardholder": cardholder, "expiry": expiry}, status_code=400)
    try:
        reference = create_reservation(request.app.state.database_path, user.id, vehicle_id, branch,
                                       pickup, return_time, version, request_key, card=card)
    except ReservationError as error:
        return page(request, "reservation_error.html", message=str(error), search_query=search_params, status_code=409)
    return RedirectResponse("/reservations/" + reference, status_code=303)


@router.get("/{reference}", include_in_schema=False)
def confirmation(request: Request, reference: str = Path(max_length=30)):
    user = optional_user(request)
    if user is None:
        return RedirectResponse("/login?expired=1", status_code=303)
    booking = get_reservation(request.app.state.database_path, user.id, reference)
    if booking is None:
        raise HTTPException(status_code=404, detail="Reservation not found.")
    email = notifications.latest_email_for(request.app.state.database_path, booking["id"], "booking_confirmed")
    return page(request, "reservation_confirmation.html", booking=booking, info=booking_phase(booking),
                format_money=money, email=email)


@router.get("/{reference}/receipt", include_in_schema=False)
def receipt(request: Request, reference: str = Path(max_length=30)):
    user = optional_user(request)
    if user is None:
        return RedirectResponse("/login?expired=1", status_code=303)
    booking, payment = get_receipt(request.app.state.database_path, user.id, reference)
    if booking is None:
        raise HTTPException(status_code=404, detail="Reservation not found.")
    return page(request, "receipt.html", booking=booking, payment=payment, format_money=money)
