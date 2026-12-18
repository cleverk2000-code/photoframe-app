"""Validated model-computed subject rectangles in normalized image coordinates."""

def subject_box(value):
    """Return (left, top, right, bottom), or None for invalid data."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in value):
        return None
    left, top, right, bottom = value
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)
