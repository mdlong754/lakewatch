"""Made-up weather warnings for test renders (WXALERTS=1 in traffic_shot.py / phone_shot.py)."""
import time

def build(which="tornado,winter"):
    now = time.time()
    out = []
    if "tornado" in which:
        out.append({"key": "KRNK.TO.W.0042", "event": "Tornado Warning", "source": "nws", "kind": "tornado",
            "area": "Franklin and Bedford counties", "here": True, "starts": now - 240, "ends": now + 47 * 60 + 20, "sent": now - 240,
            "what": "Tornado.", "todo": "TAKE COVER NOW! Move to a basement or an interior room on the lowest floor of a sturdy building. Avoid windows.",
            "headline": "Tornado Warning issued by NWS Blacksburg VA",
            "text": "The National Weather Service in Blacksburg has issued a\n* Tornado Warning for...\nNortheastern Franklin County in west central Virginia...\nSouthwestern Bedford County in west central Virginia...\n\n"
                    "* Until 645 PM EST.\n\n* At 558 PM EST, a severe thunderstorm capable of producing a tornado was located near Penhook, moving northeast at 30 mph.\n\n"
                    "HAZARD...Tornado.\n\nSOURCE...Radar indicated rotation.\n\nIMPACT...Flying debris will be dangerous to those caught without shelter. Mobile homes will be damaged or destroyed. Damage to roofs, windows, and vehicles will occur. Tree damage is likely.\n\n"
                    "* Locations impacted include...\nSmith Mountain Lake, Moneta, Hardy, Westlake Corner, Union Hall and Huddleston.",
            "instruction": "TAKE COVER NOW! Move to a basement or an interior room on the lowest floor of a sturdy building. Avoid windows. If you are outdoors, in a mobile home, or in a vehicle, move to the closest substantial shelter and protect yourself from flying debris.",
            "sender": "NWS Blacksburg VA"})
    if "winter" in which:
        out.append({"key": "KRNK.WS.W.0003", "event": "Winter Storm Warning", "source": "nws", "kind": "snow",
            "area": "Franklin and Bedford counties", "here": None, "starts": now - 3600, "ends": now + 26 * 3600, "sent": now - 3600,
            "what": "Heavy snow. Total snow accumulations of 6 to 10 inches.",
            "todo": "If you must travel, keep an extra flashlight, food, and water in your vehicle in case of an emergency.",
            "headline": "Winter Storm Warning", "text": "* WHAT...Heavy snow. Total snow accumulations of 6 to 10 inches.\n\n* WHERE...Franklin and Bedford counties.\n\n* WHEN...Until 7 PM EST Saturday.\n\n* IMPACTS...Travel could be very difficult to impossible.",
            "instruction": "If you must travel, keep an extra flashlight, food, and water in your vehicle in case of an emergency.", "sender": "NWS Blacksburg VA"})
    if "lightning" in which:
        out.append({"key": "lightning-x", "event": "Lightning Nearby", "source": "station", "kind": "lightning",
            "area": "About 6 miles from STB", "here": True, "starts": now - 120, "ends": now + 28 * 60, "sent": now - 120,
            "what": "Last strike about 6 miles away.", "todo": "Get off the lake and go indoors. Stay in for 30 minutes after the last thunder.",
            "headline": "Lightning nearby", "text": "The Tempest weather station picked up a lightning strike about 6 miles from STB.",
            "instruction": "Get off the water.", "sender": "Tempest weather station"})
    return {"alerts": out, "checked": now, "error": None}


def water(which="algae,aep"):
    """Made-up lake water alerts (algae advisory with a sample spot, unusual AEP notice)."""
    now = time.time(); out = []
    if "algae" in which:
        out.append({"key": "hab-IR_HAB_TEST-Advisory", "group": "water", "source": "vdh", "kind": "algae", "event": "Harmful Algae Advisory",
            "area": "Smith Mountain Lake, Blackwater arm", "place": "Blackwater arm", "here": None, "starts": now - 3 * 86400, "ends": None,
            "sent": now - 3 * 86400, "sampled": now - 3 * 86400, "lat": 37.0495, "lon": -79.7178,
            "what": "Algae toxins at unsafe levels.", "todo": "Don\u2019t swim or wade in this part of the lake. Keep dogs out of the water. Rinse off if you touch it.",
            "headline": "Harmful Algae Advisory", "text": "Virginia Department of Health water sampling at Smith Mountain Lake, Blackwater arm:\n\nRESULT...Microcystin above advisory level.\n\nSTATUS...Algae toxins at unsafe levels.",
            "instruction": "VDH advises people and pets to avoid contact with the water in the advisory area.", "sender": "Virginia Dept. of Health"})
    if "aep" in which:
        out.append({"key": "aep-test", "group": "water", "source": "aep", "kind": "aep", "event": "High Water Notice",
            "area": "AEP expects the lake to reach 795.6 ft by Saturday and will run more generation.", "here": None,
            "starts": now - 3600, "ends": now + 47 * 3600, "sent": now - 3600, "posted": now - 3600, "what": "", "todo": "",
            "headline": "High Water Notice", "text": "AEP expects the lake to reach 795.6 ft by Saturday and will run more generation. Boaters should watch for floating debris.",
            "instruction": "", "sender": "AEP Plant Specific Notice"})
    return out
