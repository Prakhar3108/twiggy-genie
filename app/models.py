from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(moment: datetime) -> datetime:
    """SQLite drops the timezone on read; everything we store is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def new_id() -> str:
    return uuid4().hex


UtcTime = DateTime(timezone=True)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("diet in ('veg','jain','eggetarian','nonveg')", name="diet_known"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(80), default="")
    city: Mapped[str] = mapped_column(String(40))
    address: Mapped[str] = mapped_column(String(300))
    lat: Mapped[float]
    lng: Mapped[float]
    diet: Mapped[str] = mapped_column(String(12))
    allergens: Mapped[list] = mapped_column(JSON, default=list)
    severe_allergy: Mapped[bool] = mapped_column(default=False)  # also avoid kitchens that cook with the allergen
    budget: Mapped[int] = mapped_column(default=500)
    token_version: Mapped[int] = mapped_column(default=0)  # raise it to log out every device
    created_at: Mapped[datetime] = mapped_column(UtcTime, default=now)


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    city: Mapped[str] = mapped_column(String(40), index=True)
    cuisine: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(Text)  # written by the restaurant: untrusted
    lat: Mapped[float]
    lng: Mapped[float]
    rating: Mapped[float]
    open_hours: Mapped[str] = mapped_column(String(20))
    is_open: Mapped[bool]
    price_band: Mapped[int]
    dishes: Mapped[list["Dish"]] = relationship(back_populates="restaurant", order_by="Dish.id")


class Dish(Base):
    __tablename__ = "dishes"

    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    veg_type: Mapped[str] = mapped_column(String(8))
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    allergens: Mapped[list] = mapped_column(JSON)
    price: Mapped[int]
    prep_minutes: Mapped[int]
    rating: Mapped[float]
    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")


class Cart(Base):
    """One open cart per user, from one restaurant at a time."""

    __tablename__ = "carts"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    # Said for this order only ("no peanuts today"), on top of the profile.
    extra_allergens: Mapped[list] = mapped_column(JSON, default=list)
    extra_diet: Mapped[str | None] = mapped_column(String(12))
    extra_severe: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=0)  # raised by every write; also our lock
    updated_at: Mapped[datetime] = mapped_column(UtcTime, default=now, onupdate=now)
    restaurant: Mapped[Restaurant | None] = relationship()
    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.dish_id"
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity_positive"),)

    user_id: Mapped[str] = mapped_column(ForeignKey("carts.user_id"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    quantity: Mapped[int]
    cart: Mapped[Cart] = relationship(back_populates="items")
    dish: Mapped[Dish] = relationship()


class Confirmation(Base):
    """What the user was shown. place_order needs one, and it only fits that exact order."""

    __tablename__ = "confirmations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    group_code: Mapped[str | None] = mapped_column(ForeignKey("group_orders.code"))  # empty for a normal cart
    fingerprint: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    total: Mapped[int]
    step: Mapped[int] = mapped_column(default=1)  # orders above the high-value limit need step 2
    created_at: Mapped[datetime] = mapped_column(UtcTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(UtcTime)
    used_at: Mapped[datetime | None] = mapped_column(UtcTime)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (Index("ix_orders_user_placed", "user_id", "placed_at"),)

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    # UNIQUE: the database itself refuses a second order for the same yes.
    confirmation_id: Mapped[str] = mapped_column(ForeignKey("confirmations.id"), unique=True)
    group_code: Mapped[str | None] = mapped_column(ForeignKey("group_orders.code"), unique=True)  # one order per group
    status: Mapped[str] = mapped_column(String(20), index=True)
    total: Mapped[int]
    address: Mapped[str] = mapped_column(String(300))
    eta_minutes: Mapped[int]
    placed_at: Mapped[datetime] = mapped_column(UtcTime, default=now)
    restaurant: Mapped[Restaurant] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(cascade="all, delete-orphan", order_by="OrderItem.dish_id")
    events: Mapped[list["OrderEvent"]] = relationship(cascade="all, delete-orphan", order_by="OrderEvent.at")


class OrderItem(Base):
    """A copy of what was bought, so later menu changes never rewrite history."""

    __tablename__ = "order_items"

    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    unit_price: Mapped[int]
    quantity: Mapped[int]
    people: Mapped[list] = mapped_column(JSON, default=list)  # in a group order: who it is for


class OrderEvent(Base):
    __tablename__ = "order_events"

    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), primary_key=True)
    at: Mapped[datetime] = mapped_column(UtcTime)


class GroupOrder(Base):
    """A shared link. People answer privately; the restaurant is chosen last, from what they need."""

    __tablename__ = "group_orders"

    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    host_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(60))
    expected: Mapped[list] = mapped_column(JSON, default=list)  # names the host is waiting for
    budget_per_person: Mapped[int | None]
    total_budget: Mapped[int | None]
    max_eta_minutes: Mapped[int | None]
    plan: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))  # {"restaurant_id", "picks": {member id: {"name", "dish_id", "own_choice", "confirmed"}}}
    created_at: Mapped[datetime] = mapped_column(UtcTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(UtcTime, index=True)
    host: Mapped[User] = relationship()
    members: Mapped[list["GroupMember"]] = relationship(
        back_populates="group", cascade="all, delete-orphan", order_by="GroupMember.joined_at")


class GroupMember(Base):
    __tablename__ = "group_members"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    group_code: Mapped[str] = mapped_column(ForeignKey("group_orders.code"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))  # set for the host only
    key_hash: Mapped[str | None] = mapped_column(String(64))  # lets a guest, and nobody else, change their answer
    name: Mapped[str] = mapped_column(String(30))
    # Diet, allergies and wishes. Only the solver and this person's own page read it. Erased when the order is placed.
    needs: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    joined_at: Mapped[datetime] = mapped_column(UtcTime, default=now)
    group: Mapped[GroupOrder] = relationship(back_populates="members")


class GuardrailEvent(Base):
    """Every time code stopped something: evidence for support, tuning and evals."""

    __tablename__ = "guardrail_events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    code: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(UtcTime, default=now)


class ChatThread(Base):
    __tablename__ = "chat_threads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UtcTime, default=now, onupdate=now)
