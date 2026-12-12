"""How-to library: why a flag happens, how to practice it, and step targets for the next session.

Targets move halfway from your number toward the reference, so each session asks for a step you can
repeat, not the full gap. The training block re-computes them from each new session.
"""
from __future__ import annotations

import math


def _halfway(me: float, ref: float, step: float, cap: float | None = None) -> float:
    """Halfway from me to ref, rounded to `step`, moved at most `cap`."""
    move = (ref - me) / 2
    if cap is not None:
        move = max(-cap, min(cap, move))
    target = me + move
    return round(target / step) * step


def _peak_target(me_pct: float, ref_pct: float) -> int:
    if ref_pct < me_pct:
        return int(math.floor((me_pct + ref_pct) / 2 / 5) * 5)       # rounded down to 5%
    return int(_halfway(me_pct, ref_pct, 5))


SESSION_PLAN = "Three blocks of 5 laps on this corner. Drive the rest of the lap at about 90% so your attention stays here."

LIBRARY = {
    "overbraking": {
        "why": ("Peak pressure too high, then the pedal comes off in one go. The weight jumps to the rear "
                "while you are already turning, which is why releasing earlier feels like it will spin you."),
        "steps": [
            "Pick one landmark (brake board, curb start, seam or shadow) and brake at it every lap. Do not move it yet.",
            "Cap the peak: squeeze to the target below, not to the floor. Use an input overlay so you can see it.",
            "Bleed it off: let the pedal up smoothly as you add steering, reaching zero at the apex. Count 'one, two' through the release.",
            "Only when that feels boring, raise the minimum speed target. Move the brake point last, 5m per block of 3 laps.",
            "If the rear steps out while trailing, move brake bias 0.5% forward and try again. One change at a time.",
        ],
        "targets": lambda e: [
            f"Peak brake about {_peak_target(e['me_peak_pct'], e['ref_peak_pct'])}% (now {e['me_peak_pct']}%, reference {e['ref_peak_pct']}%)",
            f"Minimum speed {int(_halfway(e['me_min_kph'], e['ref_min_kph'], 1, cap=10))} km/h (now {e['me_min_kph']}, reference {e['ref_min_kph']})",
        ],
    },
    "overdriving_entry": {
        "why": ("Braking late feels fast, but it forces a harder stop and a slower apex, so the exit and the "
                "next straight are slower. Time is made on exit, not on the brakes."),
        "steps": [
            "Brake a little earlier than now (the target below), at a fixed landmark.",
            "Use that extra room to brake lighter and trail the pressure off into the apex.",
            "Aim for the apex speed target, then get flat early. The exit is the reward.",
            "Once the apex speed is consistent, move the brake point later in 5m steps until it goes wrong, then back one step.",
        ],
        "targets": lambda e: [
            f"Brake about {max(e.get('brake_later_m', 5) // 2, 3)}m earlier than now",
            f"Apex at {int(_halfway(e['me_min_kph'], e['ref_min_kph'], 1, cap=10))} km/h (now {e['me_min_kph']}, reference {e['ref_min_kph']})",
            f"Full throttle about {max(e.get('throttle_late_m', 10) // 2, 5)}m sooner than now",
        ],
    },
    "coasting": {
        "why": "Time with neither pedal pressed is time the car is neither slowing nor accelerating on purpose.",
        "steps": [
            "Find where you come off the brake and where you get back on throttle. The gap between them is the coast.",
            "Trail the brake a little longer so it overlaps with turn-in.",
            "Start a light maintenance throttle (10 to 20%) as soon as the car is rotated, before full throttle.",
        ],
        "targets": lambda e: [f"Coast under {max(int((e['me_coast_m'] + e['ref_coast_m']) / 2 / 5) * 5, 10)}m here (now {e['me_coast_m']}m, reference {e['ref_coast_m']}m)"],
    },
    "late_throttle": {
        "why": "Late full throttle usually means the car is not pointed at the exit yet: the line or rotation is off, not your right foot.",
        "steps": [
            "Turn in a touch later so the apex is later and the exit straighter.",
            "Squeeze throttle progressively from the apex; full throttle once the wheel starts unwinding.",
            "If the rear slides on exit, raise traction control one step and repeat.",
        ],
        "targets": lambda e: [f"Full throttle about {max(e['throttle_late_m'] // 2, 5)}m sooner than now"],
    },
    "ref_curb_use": {
        "why": "The reference goes over the curbs or uses track limits here, so part of its speed is line, not braking.",
        "steps": [
            "Load the reference lap's ghost in Garage 61 and follow it through this corner only, at your own pace.",
            "Copy the line first: where the reference turns in and which curbs it uses.",
            "Only then work on braking with the drills above.",
        ],
        # reference is your own PB: nothing to load in Garage 61
        "own_steps": [
            "Watch your PB lap's line through this corner in the replay, or follow your own best line.",
            "Copy the line first: where the reference turns in and which curbs it uses.",
            "Only then work on braking with the drills above.",
        ],
        "targets": lambda e: ["Match the reference line through this corner before changing braking"],
    },
    "lockup": {
        "why": "Too much pressure for the grip available, often right at the start of the stop or while turning.",
        "steps": ["Squeeze to peak over a short moment instead of stabbing the pedal.",
                  "Lower the peak 5% at this corner.", "Raise ABS one step if available and repeat."],
        "targets": lambda e: ["No lockup at this corner for a full 5 lap block"],
    },
    "wheelspin": {
        "why": "Throttle arrives faster than the rear tires can take it.",
        "steps": ["Roll onto the throttle over about half a second from the apex.",
                  "Raise traction control one step and repeat.", "Shift up a touch earlier on exit if the car is in a low gear."],
        "targets": lambda e: ["No wheelspin flag at this corner for a full 5 lap block"],
    },
    "low_gear": {
        "why": ("An extra downshift adds engine braking on the rear wheels exactly when you turn in. The car gets "
                "nervous, so you brake harder to compensate and the apex speed drops."),
        "steps": [
            "Do one fewer downshift into this corner. Nothing else changes for the first 3 laps.",
            "Expect the car to feel lazy at the apex. That is the higher gear carrying speed, not a mistake.",
            "Once it feels normal, ease the brake peak and aim for a higher apex speed.",
        ],
        "targets": lambda e: [f"Gear {e['ref_gear']} at the apex (now gear {e['me_gear']})"],
    },
    "instability": {
        "why": "The rear stepped out and you had to catch it. Usually the brake came off too fast, a downshift was too early, or throttle came before the car finished rotating.",
        "steps": ["Release the brake over a count of two instead of all at once.",
                  "Delay the last downshift until the car is straight or nearly straight.",
                  "Wait for the wheel to start unwinding before going to throttle.",
                  "If it keeps happening on entry, move brake bias 0.5% forward."],
        "targets": lambda e: [f"No moment at {e['corner']} for a full 5 lap block"],
    },
    "inconsistent_sector": {
        "why": "Your best and typical laps differ most here. Consistency is free time.",
        "steps": ["Pick one brake marker and one turn-in marker in this sector and hit them every lap.",
                  "Drive this sector at 95% for a block of 5 laps and watch the spread shrink."],
        "targets": lambda e: [f"Sector spread under {max(round(e['sigma_s'] / 2, 2), 0.1)}s (now {e['sigma_s']}s)"],
    },
}


def how_to(flag_id: str, evidence: dict, own_ref: bool = False) -> dict | None:
    item = LIBRARY.get(flag_id)
    if not item:
        return None
    try:
        targets = item["targets"](evidence)
    except (KeyError, TypeError):
        targets = []
    return {"why": item["why"], "steps": item["own_steps"] if own_ref and "own_steps" in item else item["steps"], "targets": targets, "plan": SESSION_PLAN}
