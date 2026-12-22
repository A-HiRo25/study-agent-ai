"""User profile for LLM prompts (foundation).

Profile values live in the settings table and are exported with the
JSON export. They are local data. When the app calls an LLM, only
the text built here is put in the prompt, and only for tutor /
breakdown / syllabus extraction features. Nothing else about the
user is sent.
"""


def build_profile_prompt(settings: dict) -> str:
    """Make a short instruction block from profile settings.

    Returns an empty string when nothing is set, so prompts stay
    unchanged for users who did not fill in a profile.
    """
    lines: list[str] = []
    call_name = str(settings.get("profile_call_name") or "").strip()
    if call_name:
        lines.append(f"Call the user {call_name}.")
    tone = settings.get("profile_tone")
    if tone == "polite":
        lines.append("Use polite language.")
    elif tone == "casual":
        lines.append("Use casual, friendly language.")
    length = settings.get("profile_length")
    if length == "short":
        lines.append("Keep answers short.")
    elif length == "detailed":
        lines.append("Explain in detail.")
    grade_major = str(settings.get("profile_grade_major") or "").strip()
    if grade_major:
        lines.append(f"User profile: {grade_major}.")
    custom = str(settings.get("profile_custom_instructions") or "").strip()
    if custom:
        lines.append(custom)
    return "\n".join(lines)
