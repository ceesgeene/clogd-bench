"""What the comparisons print about the scenarios and the baseline, shared by compare.py and
compare-runs.py."""

# The baseline as each runner times it: one lookup of the channel's level in a map, with the
# scenario's default for a channel the map does not list.
BASELINE_CODE = {
    "Go": "threshold, ok := channels[channel] // map[string]int\nif !ok {\n\tthreshold = fallback\n}\nallowed := level >= threshold",
    "Java": "boolean allowed = level >= channels.getOrDefault(channel, fallback); // HashMap",
    "JavaScript": "const allowed = level >= (channels.get(channel) ?? fallback); // Map",
    "PHP": "$allowed = $level >= ($channels[$channel] ?? $default); // array",
    "Python": "allowed = level >= channels.get(channel, default)  # dict",
    "Rust": "let allowed = level >= *channels.get(channel).unwrap_or(&default); // std HashMap",
}

LANGUAGE_FENCE = {"Go": "go", "Java": "java", "JavaScript": "js", "PHP": "php", "Python": "python", "Rust": "rust"}

# Why a scenario has no baseline.
NO_BASELINE = {
    "wide": "its globs match channel names that a map would have to list in advance",
    "extended": "records with the same channel and level get different decisions, by their fields and messages",
}

_LEVELS = {1: "trace", 5: "debug", 9: "info", 10: "notice", 13: "warning", 17: "error", 18: "critical",
           19: "alert", 21: "emergency", 25: "off"}


def level(severity: int) -> str:
    """A canonical level name, or the severity itself between them."""
    return _LEVELS.get(severity, str(severity))


def baseline_code(language: str) -> list[str]:
    """The baseline of one language as a Markdown code block."""
    code = BASELINE_CODE.get(language)
    if code is None:
        return []
    return [f"```{LANGUAGE_FENCE[language]}", code, "```", ""]


def scenario_details(scenario: dict) -> list[str]:
    """A collapsed block with the scenario's configuration and, when it has one, its baseline."""
    env = "\n".join(f"{name}={value}" for name, value in scenario["env"].items())
    out = ["<details><summary>Configuration and baseline</summary>", "", scenario.get("description", ""), "",
           "```", env, "```", ""]
    baseline = scenario.get("baseline")
    if baseline is None:
        reason = NO_BASELINE.get(scenario["name"], "a map of channel names to levels cannot make its decisions")
        out += [f"No baseline: {reason}.", ""]
    else:
        channels = ", ".join(f"{name} {level(v)}" for name, v in baseline["channels"].items())
        out += ["Baseline, the levels the lookup uses:", "", "```",
                f"default {level(baseline['default'])}" + (f"; {channels}" if channels else ""), "```", ""]
    return out + ["</details>", ""]
