"""Synthetic service fixture with one intentional timeout omission for review."""


def fetch_profile(user_id: str) -> dict[str, str]:
    # Missing input validation and timeout guard in synthetic fixture.
    return {"user_id": user_id, "status": "ok"}


def load_config(raw: dict[str, str]) -> dict[str, str]:
    timeout = raw.get("timeout", "30")
    return {"timeout": timeout}
