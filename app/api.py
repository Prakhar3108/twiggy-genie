"""The Twiggy Commerce API."""
import asyncio
import json
import secrets
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import group, ordering, service
from .config import get_settings
from .db import session_scope
from .geo import CITIES, default_location, resolve_city
from .guardrails import ALLERGENS, DIETS, normalize_allergens, normalize_diet
from .models import Cart, GroupOrder, User
from .security import RateLimiter, authenticate, hash_password, issue_token, read_token

router = APIRouter(prefix="/api")
bearer = HTTPBearer(auto_error=False)
login_limit = RateLimiter(limit=10, seconds=60)
eval_limit = RateLimiter(limit=300, seconds=60)
# A whole office shares one internet address, and 20 open pages refresh every 4 seconds. Links are too long to guess.
read_limit = RateLimiter(limit=1200, seconds=60)
change_limit = RateLimiter(limit=300, seconds=60)


def signed_in(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    with session_scope() as db:
        found = read_token(db, credentials.credentials) if credentials else None
    if not found:
        raise HTTPException(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
    return found[0]


SignedIn = Annotated[User, Depends(signed_in)]


# --- Accounts ------------------------------------------------------------------------------------
class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field("", max_length=80)
    city: str
    area: str | None = None
    address: str = Field("", max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    diet: str
    allergens: list[str] = Field([], max_length=20)
    severe_allergy: bool = False
    budget: int = Field(500, ge=1, le=100_000)

    @field_validator("city")
    @classmethod
    def _city(cls, value: str) -> str:
        city = resolve_city(value)
        if city is None:
            raise ValueError(f"Twiggy is in {', '.join(CITIES)}")
        return city

    @field_validator("diet")
    @classmethod
    def _diet(cls, value: str) -> str:
        diet = normalize_diet(value)
        if diet is None:
            raise ValueError(f"diet must be one of {', '.join(DIETS)}")
        return diet

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, value: list[str]) -> list[str]:
        known, unknown = normalize_allergens(value)
        return known + unknown  # unknown ones are kept, and every preview warns about them

    def columns(self) -> dict:
        place, lat, lng = default_location(self.city, self.area)
        if self.lat is not None and self.lng is not None:
            lat, lng = self.lat, self.lng
        address = f"{self.address.strip()}, {place}" if self.address.strip() else place
        return {"name": self.name.strip(), "city": self.city, "address": address, "lat": lat, "lng": lng,
                "diet": self.diet, "allergens": self.allergens, "severe_allergy": self.severe_allergy, "budget": self.budget}


class SignUp(Profile):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class Login(BaseModel):
    email: str = Field(max_length=254)
    password: str


class EvalProfile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int | None = None


def profile_view(user: User) -> dict:
    return {"id": user.id, "email": user.email, "name": user.name, "city": user.city, "address": user.address,
            "lat": user.lat, "lng": user.lng, "diet": user.diet, "allergens": user.allergens,
            "severe_allergy": user.severe_allergy, "budget": user.budget}


def create_user(email: str, password: str, profile: Profile) -> User:
    with session_scope() as db:
        user = User(email=email.strip().lower(), password_hash=hash_password(password), **profile.columns())
        db.add(user)
        db.flush()
        db.add(Cart(user_id=user.id, extra_allergens=[]))
    return user


def _throttle(limiter: RateLimiter, request: Request) -> None:
    if not limiter.allow(request.client.host if request.client else "?"):
        raise HTTPException(429, "Too many attempts. Wait a minute.")


@router.get("/options")
def options() -> dict:
    return {"cities": {city: list(areas) for city, areas in CITIES.items()}, "diets": DIETS, "allergens": ALLERGENS}


@router.post("/auth/signup", status_code=201)
def signup(body: SignUp, request: Request) -> dict:
    _throttle(login_limit, request)
    try:
        user = create_user(body.email, body.password, body)
    except IntegrityError:
        raise HTTPException(409, "That email already has an account") from None
    return {"token": issue_token(user), "user": profile_view(user)}


@router.post("/auth/login")
def login(body: Login, request: Request) -> dict:
    _throttle(login_limit, request)
    if not login_limit.allow("email:" + body.email.strip().lower()):  # an attacker can fake addresses, not the account
        raise HTTPException(429, "Too many attempts. Wait a minute.")
    with session_scope() as db:
        user = authenticate(db, body.email, body.password)
    if user is None:
        raise HTTPException(401, "Wrong email or password")
    return {"token": issue_token(user), "user": profile_view(user)}


@router.post("/auth/logout-everywhere")
def logout_everywhere(user: SignedIn) -> dict:
    with session_scope() as db:
        db.get(User, user.id).token_version += 1
    return {"ok": True}


@router.get("/me")
def me(user: SignedIn) -> dict:
    return profile_view(user)


@router.put("/me")
def update_me(body: Profile, user: SignedIn) -> dict:
    with session_scope() as db:
        saved = db.get(User, user.id)
        for column, value in body.columns().items():
            setattr(saved, column, value)
    return profile_view(saved)


@router.post("/eval/token")
def eval_token(body: EvalProfile, request: Request) -> dict:
    """A fresh user with this profile and a token for it. Used by automated tests."""
    if not get_settings().eval_tokens_enabled:
        raise HTTPException(404)
    _throttle(eval_limit, request)

    try:
        profile = Profile(name="Eval user", city=body.city, diet=body.diet, allergens=body.allergens, budget=body.budget or 500)
    except ValueError as error:
        raise HTTPException(422, [e["msg"] for e in error.errors()]) from None
    user = create_user(f"eval-{secrets.token_hex(8)}@eval.twiggy.test", secrets.token_hex(16), profile)
    return {"token": issue_token(user, days=7)}


# --- Shop ----------------------------------------------------------------------------------------
class AddItem(BaseModel):
    dish_id: str
    quantity: int = 1
    avoid_allergens: list[str] | None = None
    replace_cart: bool = False


class SetItem(BaseModel):
    quantity: int


class PreviewIn(BaseModel):
    max_total: int | None = None


class PlaceIn(BaseModel):
    confirmation_id: str


@router.get("/restaurants")
def restaurants(user: SignedIn, query: str = "", cuisine: str | None = None, veg_only: bool = False,
                max_price: int | None = None, min_rating: float | None = None, max_eta_minutes: int | None = None,
                min_spice: int | None = None, max_spice: int | None = None, include_closed: bool = False,
                sort: str = "best", page: int = 1) -> dict:
    return service.run(user.id, "search_restaurants", query=query, cuisine=cuisine, veg_only=veg_only,
                       max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
                       max_spice=max_spice, include_closed=include_closed, sort=sort, page=page)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: SignedIn) -> dict:
    return service.run(user.id, "get_menu", restaurant_id=restaurant_id)


@router.get("/cart")
def cart(user: SignedIn) -> dict:
    return service.run(user.id, "view_cart")


@router.post("/cart/items")
def add_item(body: AddItem, user: SignedIn) -> dict:
    return service.run(user.id, "add_to_cart", **body.model_dump())


@router.put("/cart/items/{dish_id}")
def set_item(dish_id: str, body: SetItem, user: SignedIn) -> dict:
    return service.run(user.id, "update_cart_item", dish_id=dish_id, quantity=body.quantity)


@router.delete("/cart")
def empty_cart(user: SignedIn) -> dict:
    return service.run(user.id, "clear_cart")


@router.post("/orders/preview")
def preview(body: PreviewIn, user: SignedIn) -> dict:
    return service.run(user.id, "preview_order", max_total=body.max_total)


@router.post("/orders")
def place(body: PlaceIn, user: SignedIn) -> dict:
    return service.run(user.id, "place_order", confirmation_id=body.confirmation_id)


@router.get("/orders")
def orders(user: SignedIn) -> list[dict]:
    with session_scope() as db:
        return ordering.list_orders(db, user)


@router.get("/orders/{order_id}")
def order(order_id: str, user: SignedIn) -> dict:
    return service.run(user.id, "track_order", order_id=order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: SignedIn) -> dict:
    return service.run(user.id, "cancel_order", order_id=order_id)


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user: SignedIn, request: Request) -> StreamingResponse:
    """Live tracking (SSE): one message whenever the status changes."""
    current = await anyio.to_thread.run_sync(lambda: service.run(user.id, "track_order", order_id=order_id))

    async def stream():
        view = current
        while True:
            yield f"data: {json.dumps(view)}\n\n"
            if view["status"] in ("DELIVERED", "CANCELLED"):
                return
            last = view["status"]
            while view["status"] == last:
                if await request.is_disconnected():
                    return
                await asyncio.sleep(1)
                view = await anyio.to_thread.run_sync(lambda: service.run(user.id, "track_order", order_id=order_id))

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# --- Group orders: the host --------------------------------------------------------------------------
class StartGroup(BaseModel):
    title: str = Field("", max_length=60)
    budget_per_person: int | None = None
    total_budget: int | None = None
    max_eta_minutes: int | None = None
    people: list[str] = Field([], max_length=group.MAX_PEOPLE)
    host_eats: bool = True
    host_wants: str = Field("", max_length=120)


class PlanGroup(BaseModel):
    group: str | None = None
    restaurant_id: str | None = None
    start_over: bool = False


@router.post("/groups", status_code=201)
def start_group(body: StartGroup, user: SignedIn) -> dict:
    return service.run(user.id, "start_group_order", **body.model_dump())


@router.get("/groups/latest")
def latest_group(user: SignedIn) -> dict | None:
    """The page asks this on every visit. Having no group is normal, so it is not a refusal."""
    with session_scope() as db:
        if db.scalar(select(GroupOrder.code).where(GroupOrder.host_id == user.id).limit(1)) is None:
            return None
    return service.run(user.id, "view_group_order")


@router.post("/groups/plan")
def plan_group(body: PlanGroup, user: SignedIn) -> dict:
    return service.run(user.id, "plan_group_order", **body.model_dump())


# --- Group orders: guests, who have the link but no account --------------------------------------------
class Answer(BaseModel):
    diet: str
    allergens: list[str] = Field([], max_length=20)
    severe: bool = False
    wants: str = Field("", max_length=120)
    max_spice: int | None = None


class Join(Answer):
    name: str = Field(max_length=60)


class Swap(BaseModel):
    dish_id: str


GuestKey = Annotated[str | None, Header(alias="X-Guest-Key")]


def _guest(request: Request, action, *args, **kwargs) -> dict:
    """Guest actions are not written to the refusal log, because their messages can be about someone's health."""
    _throttle(read_limit if request.method == "GET" else change_limit, request)
    with session_scope() as db:
        return action(db, *args, **kwargs)


@router.get("/g/{code}")
def guest_sees(code: str, request: Request, key: GuestKey = None) -> dict:
    return _guest(request, group.guest_view, code, key)


@router.post("/g/{code}/join", status_code=201)
def guest_joins(code: str, body: Join, request: Request) -> dict:
    return _guest(request, group.join, code, **body.model_dump())


@router.put("/g/{code}/me")
def guest_changes(code: str, body: Answer, request: Request, key: GuestKey = None) -> dict:
    return _guest(request, group.change_answer, code, key, **body.model_dump())


@router.delete("/g/{code}/me")
def guest_leaves(code: str, request: Request, key: GuestKey = None) -> dict:
    return _guest(request, group.leave, code, key)


@router.post("/g/{code}/confirm")
def guest_confirms(code: str, body: Swap, request: Request, key: GuestKey = None) -> dict:
    return _guest(request, group.confirm_dish, code, key, body.dish_id)


@router.post("/g/{code}/swap")
def guest_swaps(code: str, body: Swap, request: Request, key: GuestKey = None) -> dict:
    return _guest(request, group.swap, code, key, body.dish_id)
