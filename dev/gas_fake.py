"""Made-up gas stations in the shape Google's Places API sends them, for the test renders: install(L)."""
import time

ROWS = [  # name, address, lat, lon, regular price (None = Google has none), hours old
    ("Lakeside Fuel", "100 Example Hwy, Hardy", 37.1196, -79.7138, 3.199, 5), ("Corner Store", "101 Example Hwy, Hardy", 37.1198, -79.7139, 3.199, 5),
    ("Chimney Gas", "200 Example Hwy, Wirtz", 37.1046, -79.8165, 3.099, 3), ("Bridge Mart", "300 Sample Rd, Moneta", 37.1660, -79.6347, 3.099, 30),
    ("Red Barn Store With a Rather Long Name", "400 Sample Rd, Moneta", 37.1528, -79.6615, 3.159, 80), ("Hilltop", "500 Test Rd, Hardy", 37.1943, -79.6856, 3.249, 12),
    ("Old Price Gas", "600 Test Rd, Hardy", 37.1703, -79.8703, 1.999, 400), ("Kroger Fuel Center", "12788 Booker T Washington Hwy, Hardy", 37.11948, -79.71965, None, 0),
    ("Kroger Fuel Center", "915 Hardy Rd, Vinton", 37.27283, -79.88759, 2.979, 26), ("City Gas", "1 Main St, Roanoke", 37.3022, -79.9604, 2.879, 4),
    ("Star Fuel", "2 Main St, Roanoke", 37.2828, -79.9228, 2.899, 6), ("Mountain Mart", "3 Main St, Rocky Mount", 37.0148, -79.8650, 2.999, 9),
    ("Valley Stop", "4 Main St, Roanoke", 37.2740, -79.9101, 2.949, 2), ("Far Away Gas", "5 Elsewhere", 37.60, -79.20, 1.50, 1),
]


def place(name, addr, lat, lon, price, hours):
    p = {"displayName": {"text": name}, "location": {"latitude": lat, "longitude": lon}, "shortFormattedAddress": addr,
         "businessStatus": "OPERATIONAL"}
    if price:
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
        p["fuelOptions"] = {"fuelPrices": [
            {"type": "DIESEL", "price": {"units": "1", "nanos": 0}, "updateTime": when},
            {"type": "REGULAR_UNLEADED", "price": {"currencyCode": "USD", "units": str(int(price)), "nanos": round(price % 1 * 1e9)}, "updateTime": when}]}
    return p


def install(L, rows=ROWS):
    L.GOOGLE_MAPS_KEY = "test"
    L._gas_usage = lambda add=0: {"calls": 0, "today": 0}
    L._gas_search = lambda circle: [place(*r) for r in rows]
