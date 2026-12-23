"""Distance and delivery time. ETA = kitchen prep + distance-based travel."""
import math

from .config import get_settings

# Default drop point per city, plus a few well-known areas so a new user gets a realistic ETA
# without a geocoding service. The web page can also send exact coordinates.
CITIES: dict[str, dict[str, tuple[float, float]]] = {
    "Bengaluru": {
        "MG Road": (12.9756, 77.6068), "Koramangala": (12.9352, 77.6245), "Indiranagar": (12.9784, 77.6408),
        "Jayanagar": (12.9250, 77.5938), "Malleshwaram": (13.0031, 77.5643),
    },
    "Mumbai": {
        "Kurla": (19.0726, 72.8845), "Bandra West": (19.0596, 72.8295), "Dadar": (19.0178, 72.8478),
        "Andheri East": (19.1155, 72.8727), "Powai": (19.1176, 72.9060),
    },
    "Delhi": {
        "Connaught Place": (28.6315, 77.2167), "Karol Bagh": (28.6519, 77.1909), "Lajpat Nagar": (28.5677, 77.2433),
        "Hauz Khas": (28.5494, 77.2001), "Civil Lines": (28.6814, 77.2226),
    },
    "Hyderabad": {
        "Abids": (17.3930, 78.4730), "Banjara Hills": (17.4156, 78.4347), "Secunderabad": (17.4399, 78.4983),
        "Charminar": (17.3616, 78.4747), "Uppal": (17.4058, 78.5591),
    },
    "Chennai": {
        "Egmore": (13.0732, 80.2609), "T Nagar": (13.0418, 80.2341), "Mylapore": (13.0368, 80.2676),
        "Anna Nagar": (13.0850, 80.2101), "Perambur": (13.1187, 80.2332),
    },
    "Pune": {
        "Shivajinagar": (18.5308, 73.8475), "Koregaon Park": (18.5362, 73.8940), "Kothrud": (18.5074, 73.8077),
        "Hadapsar": (18.5089, 73.9260), "Swargate": (18.5018, 73.8636),
    },
}
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai", "poona": "Pune"}


def resolve_city(text: str) -> str | None:
    wanted = text.strip().lower()
    if wanted in CITY_ALIASES:
        return CITY_ALIASES[wanted]
    return next((city for city in CITIES if city.lower() == wanted), None)


def default_location(city: str, area: str | None = None) -> tuple[str, float, float]:
    areas = CITIES[city]
    match = next((a for a in areas if area and a.lower() == area.strip().lower()), None) or next(iter(areas))
    lat, lng = areas[match]
    return f"{match}, {city}", lat, lng


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    to_rad = math.radians
    a = (math.sin(to_rad(lat2 - lat1) / 2) ** 2
         + math.cos(to_rad(lat1)) * math.cos(to_rad(lat2)) * math.sin(to_rad(lng2 - lng1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> int:
    s = get_settings()
    return max(1, math.ceil(km * s.road_factor / s.travel_kmph * 60))
