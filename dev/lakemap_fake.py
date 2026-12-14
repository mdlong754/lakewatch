"""Made-up lake map data (real SML+ values from Dec 14, 2026) for the test renders."""

def build(on_water=False):
    boats = [
        {"key": "icecream", "name": "The Ice Cream Boat", "lat": 37.114768, "lon": -79.612189, "seen": "2026-09-12T20:32:23",
         "on_water": False, "speed": 0, "battery": "50%"},
        {"key": "hotdog", "name": "Bubba Luvin’ Hot Dogs", "lat": 37.146091, "lon": -79.706992, "seen": "2026-09-09T07:58:33",
         "on_water": False, "speed": 0, "battery": "70%"},
    ]
    if on_water:   # a summer afternoon: both boats out on the main channel
        boats[0].update(lat=37.0870, lon=-79.6050, on_water=True, speed=6)
        boats[1].update(lat=37.1310, lon=-79.6640, on_water=True, speed=0)
    return {"marinas": [
        {"name": "Indian Point Marina", "lat": 37.1461369, "lon": -79.7072597, "updated": "5/22/2026 3:11 PM", "hours": "24x7",
         "prices": [{"grade": "87 Non-Ethanol", "price": 5.79}, {"grade": "89 Non-Ethanol", "price": 5.49}, {"grade": "93 Non-Ethanol", "price": 6.99}]},
        {"name": "Bridgewater Marina", "lat": 37.1428671, "lon": -79.6707108, "updated": "10/22/2026 4:43 PM", "hours": "24x7",
         "prices": [{"grade": "89 10% Ethanol", "price": 5.74}]}],
        "boats": boats, "error": None}
